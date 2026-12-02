import asyncio
import csv
import io
import json
import os
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import Base, build_engine, get_db
from app.main import app
from app.pipeline.extract import LlmRawResult
from tests.conftest import FakeDnsClient, FakeWebsiteClient

pytestmark = pytest.mark.postgres


class _EchoSalesLlm:
    name = "fake-gemini-pg"
    model = "gemini-3.5-flash-lite"

    async def generate_json(self, prompt: str, schema: dict, timeout_s: float) -> LlmRawResult:
        data = {
            "contact_name": "Maya Patel",
            "email": "maya@stripe.com",
            "company_name": "Stripe",
            "company_domain": "stripe.com",
            "intent": "SALES",
            "urgency": "HIGH",
            "budget": "$50k",
            "summary": "Enterprise demo inquiry from Stripe.",
            "confidence_score": 0.9,
            "phone": None,
            "job_title": "VP Ops",
        }
        return LlmRawResult(ok=True, text=json.dumps(data), http_status=200)


@pytest.fixture
async def pg_client():
    url = os.environ.get("POSTGRES_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("Set POSTGRES_TEST_DATABASE_URL to run Postgres smoke tests.")

    from sqlalchemy.engine import make_url
    from app.config import get_settings

    def _db_identity(u: str) -> tuple[str, str]:
        p = make_url(u)
        return ((p.host or "").lower(), (p.database or "").lower())

    live = [u for u in (os.environ.get("DATABASE_URL", ""), get_settings().database_url) if u]
    if any(_db_identity(url) == _db_identity(u) for u in live):
        pytest.fail("POSTGRES_TEST_DATABASE_URL equals DATABASE_URL; tests TRUNCATE tables. Use a separate Neon branch.")

    engine = build_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text("TRUNCATE leads, lead_traces, webhook_deliveries, batch_rows, batches CASCADE;")
        )

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    prev_factory = getattr(app.state, "session_factory", None)
    app.dependency_overrides[get_db] = override_get_db
    app.state.session_factory = session_factory
    app.state.llm_provider = _EchoSalesLlm()
    app.state.dns_client = FakeDnsClient(valid=True, mx=True)
    app.state.website_client = FakeWebsiteClient(live=True, status_code=200, title="Stripe")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://pgtest") as ac:
        yield ac

    app.dependency_overrides.clear()
    app.state.session_factory = prev_factory
    app.state.llm_provider = None
    app.state.dns_client = None
    app.state.website_client = None
    await engine.dispose()


async def test_pg_nul_byte_ingest(pg_client: AsyncClient):
    resp = await pg_client.post(
        "/api/ingest",
        json={"source": "email", "raw_text": "Hi\x00from Maya Patel at Stripe (maya@stripe.com)."},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["lead_id"]


async def test_pg_concurrent_identical_ingests_create_one_lead(pg_client: AsyncClient):
    payload = {
        "source": "email",
        "raw_text": "Maya Patel at Stripe (maya@stripe.com) wants an enterprise quote.",
    }
    r1, r2 = await asyncio.gather(
        pg_client.post("/api/ingest", json=payload),
        pg_client.post("/api/ingest", json=payload),
    )
    codes = sorted([r1.status_code, r2.status_code])
    assert codes == [200, 201]
    assert r1.json()["lead_id"] == r2.json()["lead_id"]

    listed = await pg_client.get("/api/leads")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1


async def test_pg_patch_search_export_and_conflict(pg_client: AsyncClient):
    created = await pg_client.post(
        "/api/ingest",
        json={"source": "form", "raw_text": "Need info for our logistics team, no email yet."},
    )
    assert created.status_code == 201
    lead_id = created.json()["lead_id"]

    patched = await pg_client.patch(
        f"/api/leads/{lead_id}",
        json={"status": "APPROVED", "company_name": "Northstar Freight Co"},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "APPROVED"

    # Second PATCH on already finalized lead must return 409 Conflict
    second = await pg_client.patch(f"/api/leads/{lead_id}", json={"status": "REJECTED"})
    assert second.status_code == 409

    # Search by edited company_name
    found = await pg_client.get("/api/leads", params={"q": "Northstar"})
    assert found.status_code == 200
    assert any(item["lead_id"] == lead_id for item in found.json()["items"])

    # Export honors ?q= filter and omits raw_text
    exported = await pg_client.get("/api/leads/export", params={"q": "Northstar"})
    assert exported.status_code == 200
    reader = csv.DictReader(io.StringIO(exported.text))
    assert "raw_text" not in (reader.fieldnames or [])
    exported_ids = [row["lead_id"] for row in reader]
    assert lead_id in exported_ids


async def test_pg_three_row_batch(pg_client: AsyncClient):
    csv_body = (
        "source,raw_text,external_id\n"
        'email,"Maya Patel at Stripe (maya@stripe.com) needs 50 seats.",pg-1\n'
        'form,"Quick inquiry about annual pricing from stripe.com.",pg-2\n'
        'dm,"Interested in enterprise onboarding next month.",pg-3\n'
    ).encode("utf-8")
    resp = await pg_client.post(
        "/api/batches",
        files={"file": ("pg_smoke.csv", csv_body, "text/csv")},
    )
    assert resp.status_code == 202
    batch_id = resp.json()["batch_id"]

    detail = None
    for _ in range(40):
        poll = await pg_client.get(f"/api/batches/{batch_id}")
        assert poll.status_code == 200
        detail = poll.json()
        if detail["status"] in ("COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED"):
            break
        await asyncio.sleep(0.1)

    assert detail is not None
    assert detail["status"] == "COMPLETED"
    assert detail["total_rows"] == 3
    assert detail["processed_rows"] == 3
    assert detail["succeeded_rows"] == 3
    assert detail["failed_rows"] == 0
