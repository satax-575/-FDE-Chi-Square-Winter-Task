"""Regression tests for Day 3 review findings. Each fails on the Day 3 zip and should pass after the fixes."""
import json
import types

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import Base, build_engine
from app.db.models import Batch, BatchRow
from app.pipeline.extract import LlmRawResult, extract_lead
from app.pipeline.limiter import InteractiveFirstRpmLimiter, ProviderCooldown
from app.pipeline.webhook import mask_webhook_url
from app.utils.csv_utils import parse_batch_csv
from tests.conftest import FakeDnsClient, FakeLlmProvider, FakeWebsiteClient
from tests.test_limiter import FakeClock

GOOD_JSON = {
    "contact_name": None, "email": "a@acme.io", "company_name": "Acme", "company_domain": "acme.io",
    "intent": "SALES", "urgency": "HIGH", "budget": None, "summary": "s",
    "confidence_score": 0.9, "phone": None, "job_title": None,
}


def test_blank_source_rows_still_get_row_validation():
    rows = parse_batch_csv(b'source,raw_text,external_id\n,"",X1\n,"' + b"a" * 25000 + b'",X2\n')
    assert rows[0].pre_error is not None
    assert rows[1].pre_error is not None


async def test_webhook_scheduling_failure_does_not_double_count_row(tmp_path, monkeypatch):
    import app.api.batches as batches

    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'dc.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)
    async with factory() as s:
        b = Batch(filename="x.csv", total_rows=1, status="PENDING")
        s.add(b)
        await s.flush()
        s.add(BatchRow(batch_id=b.id, row_index=1, status="PENDING"))
        await s.commit()
        bid = b.id

    def boom(*_a, **_k):
        raise RuntimeError("scheduler exploded")

    monkeypatch.setattr(batches, "schedule_webhook_delivery", boom)
    rows = parse_batch_csv(b"source,raw_text\nemail,hello from Acme a@acme.io\n")
    await batches.run_batch_worker(
        bid, rows, session_factory=factory, llm_provider=FakeLlmProvider(GOOD_JSON),
        dns_client=FakeDnsClient(), website_client=FakeWebsiteClient(),
        limiter=InteractiveFirstRpmLimiter(rpm=6000), cooldown=ProviderCooldown(),
    )
    async with factory() as s:
        b = (await s.execute(select(Batch).where(Batch.id == bid))).scalar_one()
    await eng.dispose()
    assert b.processed_rows == b.total_rows == 1
    assert b.succeeded_rows + b.failed_rows + b.duplicate_rows == 1


async def test_interactive_gets_a_token_while_batch_is_running():
    clock = FakeClock()
    lim = InteractiveFirstRpmLimiter(rpm=12, clock=clock, sleeper=clock.sleep)
    for _ in range(20):
        ok, _ = await lim.acquire("batch", deadline_monotonic=clock.now + 1.0)
        if not ok:
            break
    clock.now += 10.0
    ok, _ = await lim.acquire("interactive", deadline_monotonic=clock.now + 20.0)
    assert ok, "batch must not consume the interactive reserve (plan: 70% batch / 30% reserved)"


async def test_batch_repair_retry_gets_fresh_llm_budget_after_limiter_wait(monkeypatch):
    import app.pipeline.extract as extract_mod

    clock = FakeClock()
    monkeypatch.setattr(extract_mod, "time", types.SimpleNamespace(monotonic=clock, time=clock))
    lim = InteractiveFirstRpmLimiter(rpm=1, clock=clock, sleeper=clock.sleep)

    class Flaky:
        name, model, calls = "flaky", "m", 0

        async def generate_json(self, prompt, schema, timeout_s):
            Flaky.calls += 1
            if Flaky.calls == 1:
                return LlmRawResult(ok=True, text="not json", http_status=200)
            return LlmRawResult(ok=True, text=json.dumps(GOOD_JSON), http_status=200)

    out = await extract_lead(
        "email", "hi from Acme", provider=Flaky(), limiter=lim,
        cooldown=ProviderCooldown(clock=clock), priority="batch", deadline_monotonic=clock.now + 290,
    )
    assert out.extraction_failed is False
    assert Flaky.calls == 2


def test_webhook_mask_never_includes_userinfo_or_query():
    m = mask_webhook_url("https://bot:SUPERSECRET@hooks.example.com/services/T0/B0/abcd1234?token=zzz")
    assert "SUPERSECRET" not in m and "bot" not in m and "token" not in m
    assert m == "https://hooks.example.com/...1234"
