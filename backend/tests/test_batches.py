import json
import re
import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import Base, build_engine, get_db
from app.db.models import Batch, BatchRow, Lead
from app.main import app, sweep_stale_batches
from app.pipeline.extract import LlmRawResult
from tests.conftest import FakeDnsClient, FakeWebsiteClient


async def test_batch_20_rows_1_bad_duplicates_and_auto_qualified_webhook(tmp_path):
    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch20.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    async def per_req_db():
        async with factory() as s:
            yield s

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    wh_calls = 0

    def wh_handler(req: httpx.Request) -> httpx.Response:
        nonlocal wh_calls
        wh_calls += 1
        return httpx.Response(200, text="ok")

    lines = ["source,raw_text,external_id"]
    for i in range(19):
        lines.append(f'email,"Lead {i} from FreightPulse neha{i}@freightpulse.com",ID-{i}')
    lines.append('email,"",BAD-ROW')
    csv_bytes = "\n".join(lines).encode("utf-8")

    class DynamicLlm:
        name = "dyn"
        model = "test"

        async def generate_json(self, prompt: str, schema: dict, timeout_s: float):
            m = re.search(r"neha(\d+)@freightpulse\.com", prompt)
            idx = m.group(1) if m else "0"
            return LlmRawResult(
                ok=True,
                text=json.dumps(
                    {
                        "contact_name": None,
                        "email": f"neha{idx}@freightpulse.com",
                        "company_name": "FreightPulse",
                        "company_domain": "freightpulse.com",
                        "intent": "SALES",
                        "urgency": "HIGH",
                        "budget": "$10k",
                        "summary": f"Lead {idx}",
                        "confidence_score": 0.9,
                        "phone": None,
                        "job_title": None,
                    }
                ),
            )

    app.dependency_overrides[get_db] = per_req_db
    app.state.batch_session_factory = factory
    app.state.llm_provider = DynamicLlm()
    app.state.dns_client = FakeDnsClient(valid=True, mx=True)
    app.state.website_client = FakeWebsiteClient(live=True, status_code=200)
    app.state.ssrf_resolver = pub_res
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(wh_handler)) as wh_client:
            app.state.webhook_http_client = wh_client
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
                await ac.put("/api/settings/webhook", json={"outbound_webhook_url": "https://hooks.example.com/secret1234"})
                r_post = await ac.post("/api/batches", files={"file": ("leads.csv", csv_bytes, "text/csv")})
                assert r_post.status_code == 202
                batch_id = r_post.json()["batch_id"]
                await app.state.last_batch_task

                r_det = await ac.get(f"/api/batches/{batch_id}")
                assert r_det.status_code == 200
                det = r_det.json()
                assert det["total_rows"] == 20
                assert det["succeeded_rows"] == 19
                assert det["failed_rows"] == 1
                assert det["duplicate_rows"] == 0
                assert det["processed_rows"] == 20
                assert det["status"] == "COMPLETED_WITH_ERRORS"
                assert len(det["rows"]) == 20
                for row_info in det["rows"][:19]:
                    assert row_info["status"] == "DONE"
                    assert row_info["lead_status"] == "AUTO_QUALIFIED"
                assert det["rows"][19]["status"] == "FAILED"
                assert det["rows"][19]["error"] == "raw_text is empty"
                assert wh_calls == 19

                dup_csv = (
                    "source,raw_text\n"
                    'email,"Lead 0 from FreightPulse neha0@freightpulse.com"\n'
                    'email,"Lead 0 from FreightPulse neha0@freightpulse.com"\n'
                    'email,"Lead 99 from FreightPulse neha99@freightpulse.com"\n'
                ).encode("utf-8")
                r_post2 = await ac.post("/api/batches", files={"file": ("dups.csv", dup_csv, "text/csv")})
                assert r_post2.status_code == 202
                b2_id = r_post2.json()["batch_id"]
                await app.state.last_batch_task

                det2 = (await ac.get(f"/api/batches/{b2_id}")).json()
                assert det2["total_rows"] == 3
                assert det2["duplicate_rows"] == 2
                assert det2["succeeded_rows"] == 1
                assert det2["processed_rows"] == 3

                r_list = await ac.get("/api/batches")
                assert r_list.status_code == 200 and len(r_list.json()["items"]) == 2

                r_404 = await ac.get("/api/batches/00000000-0000-0000-0000-000000000000")
                assert r_404.status_code == 404 and r_404.json()["error"]["code"] == "NOT_FOUND"
    finally:
        app.dependency_overrides.clear()
        app.state.batch_session_factory = None
        app.state.llm_provider = None
        app.state.dns_client = None
        app.state.website_client = None
        app.state.webhook_http_client = None
        app.state.ssrf_resolver = None
        await eng.dispose()


async def test_startup_sweep_marks_pending_and_processing_failed_and_keeps_done(tmp_path):
    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'sweep.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    async with factory() as s:
        lead = Lead(
            dedupe_hash="abc123",
            source="email",
            raw_text="Done lead",
            status="NEEDS_REVIEW",
            extracted_json={"summary": "ok"},
            enrichment_json={},
            routing_reason="ok",
        )
        s.add(lead)
        await s.flush()

        b_proc = Batch(filename="p.csv", total_rows=3, status="PROCESSING")
        b_pend = Batch(filename="q.csv", total_rows=1, status="PENDING")
        s.add_all([b_proc, b_pend])
        await s.flush()

        s.add_all([
            BatchRow(batch_id=b_proc.id, row_index=1, status="DONE", lead_id=lead.id),
            BatchRow(batch_id=b_proc.id, row_index=2, status="PROCESSING"),
            BatchRow(batch_id=b_proc.id, row_index=3, status="PENDING"),
            BatchRow(batch_id=b_pend.id, row_index=1, status="PENDING"),
        ])
        await s.commit()
        b_proc_id, b_pend_id = b_proc.id, b_pend.id

    swept = await sweep_stale_batches(session_factory=factory)
    assert swept == 2

    async with factory() as s:
        bp = (await s.execute(select(Batch).where(Batch.id == b_proc_id))).scalar_one()
        bq = (await s.execute(select(Batch).where(Batch.id == b_pend_id))).scalar_one()
        assert bp.status == "FAILED"
        assert bp.succeeded_rows == 1 and bp.failed_rows == 2 and bp.processed_rows == 3
        assert bq.status == "FAILED" and bq.failed_rows == 1 and bq.processed_rows == 1

        rows = (await s.execute(select(BatchRow).where(BatchRow.batch_id == b_proc_id))).scalars().all()
        done_rows = [r for r in rows if r.status == "DONE"]
        failed_rows = [r for r in rows if r.status == "FAILED"]
        assert len(done_rows) == 1 and done_rows[0].lead_id == lead.id
        assert len(failed_rows) == 2 and all(r.error == "Interrupted by server restart" for r in failed_rows)

    await eng.dispose()
