import asyncio
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.db.database import Base, build_engine, get_db
from app.main import app
from tests.conftest import FakeDnsClient, FakeLlmProvider, FakeWebsiteClient


async def test_unknown_uuid_returns_404_envelope(client):
    r = await client.get("/api/leads/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"


async def test_patch_review_diff_re_enrichment_and_409_double_approve(client, db_session, monkeypatch):
    import app.utils.ssrf as ssrf

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf, "default_async_resolve", pub_res)
    await client.put("/api/settings/webhook", json={"outbound_webhook_url": "https://hooks.example.com/ok"})

    r_ing = await client.post("/api/ingest", json={"source": "email", "raw_text": "Need AI help, reach me later"})
    lead_id = r_ing.json()["lead_id"]
    assert r_ing.json()["status"] == "NEEDS_REVIEW"

    wh_calls = 0

    def wh_handler(req: httpx.Request) -> httpx.Response:
        nonlocal wh_calls
        wh_calls += 1
        return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(wh_handler)) as wh_client:
        app.state.webhook_http_client = wh_client
        r_patch = await client.patch(
            f"/api/leads/{lead_id}",
            json={"status": "APPROVED", "email": "ops@acme.io", "company_domain": "acme.io"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["status"] == "APPROVED"
        assert wh_calls == 1

        # Second approve must return 409 and NOT fire webhook again
        r_dup = await client.patch(f"/api/leads/{lead_id}", json={"status": "APPROVED"})
        assert r_dup.status_code == 409
        assert wh_calls == 1
        app.state.webhook_http_client = None

    r_det = await client.get(f"/api/leads/{lead_id}")
    assert r_det.status_code == 200
    stages = [t["stage"] for t in r_det.json()["traces"]]
    assert "REVIEW" in stages and "WEBHOOK" in stages


async def test_simultaneous_double_approve_fires_webhook_once(tmp_path, monkeypatch):
    import app.utils.ssrf as ssrf

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf, "default_async_resolve", pub_res)

    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'approve_race.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    async def per_req_db():
        async with factory() as s:
            yield s

    wh_calls = 0

    def wh_handler(req: httpx.Request) -> httpx.Response:
        nonlocal wh_calls
        wh_calls += 1
        return httpx.Response(200, text="ok")

    app.dependency_overrides[get_db] = per_req_db
    app.state.llm_provider = FakeLlmProvider()
    app.state.dns_client = FakeDnsClient()
    app.state.website_client = FakeWebsiteClient()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(wh_handler)) as wh_client:
            app.state.webhook_http_client = wh_client
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
                await ac.put("/api/settings/webhook", json={"outbound_webhook_url": "https://hooks.example.com/ok"})
                r_ing = await ac.post("/api/ingest", json={"source": "dm", "raw_text": "double approve race test"})
                lead_id = r_ing.json()["lead_id"]
                results = await asyncio.gather(
                    ac.patch(f"/api/leads/{lead_id}", json={"status": "APPROVED"}),
                    ac.patch(f"/api/leads/{lead_id}", json={"status": "APPROVED"}),
                )
    finally:
        app.dependency_overrides.clear()
        app.state.llm_provider = None
        app.state.dns_client = None
        app.state.website_client = None
        app.state.webhook_http_client = None
        await eng.dispose()

    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409]
    assert wh_calls == 1
