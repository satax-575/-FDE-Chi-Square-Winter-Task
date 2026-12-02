import httpx
from sqlalchemy import select
from app.db.models import LeadTrace, WebhookDelivery
from app.pipeline.webhook import build_webhook_payload, deliver_webhook_for_lead


async def test_webhook_unconfigured_logs_warn_skipped(client, db_session):
    r = await client.post("/api/ingest", json={"source": "email", "raw_text": "Hello Acme"})
    lead_id = r.json()["lead_id"]
    out = await deliver_webhook_for_lead(db_session, lead_id, trigger="auto")
    assert out["skipped"] is True

    traces = (
        await db_session.execute(
            select(LeadTrace).where(LeadTrace.lead_id == lead_id, LeadTrace.stage == "WEBHOOK")
        )
    ).scalars().all()
    assert len(traces) == 1 and traces[0].status == "WARN"


async def test_webhook_put_rejects_private_ip(client):
    r = await client.put("/api/settings/webhook", json={"outbound_webhook_url": "http://169.254.169.254/hook"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "INVALID_WEBHOOK_URL"


async def test_webhook_payload_slack_discord_keys_and_1900_cap(db_session, client):
    r = await client.post("/api/ingest", json={"source": "email", "raw_text": "x " * 1500})
    lead_id = r.json()["lead_id"]
    from app.db.models import Lead

    lead = (await db_session.execute(select(Lead).where(Lead.id == lead_id))).scalar_one()
    payload = build_webhook_payload(lead)
    assert payload["lead_id"] == lead_id
    assert isinstance(payload["text"], str) and len(payload["text"]) <= 1900
    assert isinstance(payload["content"], str) and len(payload["content"]) <= 1900


async def test_webhook_failure_and_manual_retry(client, db_session, monkeypatch):
    import app.utils.ssrf as ssrf

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf, "default_async_resolve", pub_res)

    r_put = await client.put("/api/settings/webhook", json={"outbound_webhook_url": "https://hooks.example.com/test"})
    assert r_put.status_code == 200

    # Create AUTO_QUALIFIED lead
    from tests.conftest import FakeLlmProvider
    from app.main import app

    app.state.llm_provider = FakeLlmProvider(
        {
            "contact_name": "Neha",
            "email": "neha@freightpulse.com",
            "company_name": "FreightPulse",
            "company_domain": "freightpulse.com",
            "intent": "SALES",
            "urgency": "HIGH",
            "budget": "$8k",
            "summary": "Automation inquiry",
            "confidence_score": 0.92,
            "phone": None,
            "job_title": None,
        }
    )

    fail_mode = {"fail": True}

    def wh_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("Idempotency-Key")
        if fail_mode["fail"]:
            return httpx.Response(500, text="upstream error")
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(wh_handler)) as wh_client:
        app.state.webhook_http_client = wh_client
        r_ing = await client.post(
            "/api/ingest",
            json={"source": "email", "raw_text": "Hi I am Neha from FreightPulse neha@freightpulse.com"},
        )
        assert r_ing.status_code == 201 and r_ing.json()["status"] == "AUTO_QUALIFIED"
        lead_id = r_ing.json()["lead_id"]

        # Verify failed attempts logged
        deliveries = (
            await db_session.execute(select(WebhookDelivery).where(WebhookDelivery.lead_id == lead_id))
        ).scalars().all()
        assert len(deliveries) == 3 and all(not d.succeeded for d in deliveries)

        # Flip to success and test manual retry
        fail_mode["fail"] = False
        r_retry = await client.post(f"/api/leads/{lead_id}/retry-webhook")
        assert r_retry.status_code == 200 and r_retry.json()["succeeded"] is True
        app.state.webhook_http_client = None


async def test_webhook_delivery_stores_masked_target_url(client, db_session, monkeypatch):
    import app.utils.ssrf as ssrf
    from app.pipeline.webhook import mask_webhook_url

    assert mask_webhook_url("https://discord.com/api/webhooks/12345/SUPERSECRET9876") == "https://discord.com/...9876"

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf, "default_async_resolve", pub_res)
    secret_url = "https://hooks.slack.com/services/T000/B000/SECRETTOKENABCD"
    await client.put("/api/settings/webhook", json={"outbound_webhook_url": secret_url})

    r = await client.post("/api/ingest", json={"source": "email", "raw_text": "Mask url test"})
    lead_id = r.json()["lead_id"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))) as hc:
        out = await deliver_webhook_for_lead(db_session, lead_id, trigger="auto", http_client=hc, backoff_base_s=0.0)
        assert out["succeeded"] is True

    d = (await db_session.execute(select(WebhookDelivery).where(WebhookDelivery.lead_id == lead_id))).scalar_one()
    assert d.target_url == "https://hooks.slack.com/...ABCD"
    assert "SECRETTOKEN" not in d.target_url
