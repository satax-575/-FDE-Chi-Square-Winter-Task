import types
import asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from app.db.database import Base, build_engine
from app.pipeline.limiter import InteractiveFirstRpmLimiter, ProviderCooldown
from app.pipeline.orchestrator import process_lead
from tests.conftest import FakeDnsClient, FakeLlmProvider, FakeWebsiteClient


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, dt: float) -> None:
        self.now += dt
        await asyncio.sleep(0)


async def test_sliding_window_12_immediate_13th_waits_60s():
    clock = FakeClock()
    limiter = InteractiveFirstRpmLimiter(rpm=12, clock=clock, sleeper=clock.sleep)

    for _ in range(12):
        ok, wait_ms = await limiter.acquire("interactive")
        assert ok is True and wait_ms == 0
    assert clock.now == 0.0

    ok13, wait_ms13 = await limiter.acquire("interactive")
    assert ok13 is True
    assert clock.now >= 60.0
    assert wait_ms13 >= 60_000
    assert len(limiter._timestamps) <= 12


async def test_sliding_window_batch_acquires_when_idle():
    clock = FakeClock()
    limiter = InteractiveFirstRpmLimiter(rpm=12, clock=clock, sleeper=clock.sleep)
    for _ in range(5):
        ok, _ = await limiter.acquire("batch")
        assert ok is True


async def test_sliding_window_interactive_precedes_waiting_batch():
    clock = FakeClock()
    limiter = InteractiveFirstRpmLimiter(rpm=1, clock=clock, sleeper=clock.sleep)
    ok, _ = await limiter.acquire("interactive")
    assert ok is True

    order: list[str] = []

    async def run_batch():
        await limiter.acquire("batch")
        order.append("batch")

    async def run_interactive():
        await limiter.acquire("interactive")
        order.append("interactive")

    t_batch = asyncio.create_task(run_batch())
    t_inter = asyncio.create_task(run_interactive())
    await asyncio.gather(t_batch, t_inter)
    assert order == ["interactive", "batch"]


async def test_eight_concurrent_interactive_leads_all_extract_with_rpm_12(tmp_path):
    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'concurrent_rpm.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    limiter = InteractiveFirstRpmLimiter(rpm=12)
    cooldown = ProviderCooldown()
    llm = FakeLlmProvider()
    dns_client = FakeDnsClient()
    web_client = FakeWebsiteClient()

    async def run_one(idx: int):
        async with factory() as session:
            return await process_lead(
                session,
                source="email",
                raw_text=f"Lead number {idx} from Acme Logistics looking for automation",
                llm_provider=llm,
                dns_client=dns_client,
                website_client=web_client,
                limiter=limiter,
                cooldown=cooldown,
            )

    try:
        results = await asyncio.gather(*[run_one(i) for i in range(8)])
    finally:
        await eng.dispose()

    assert all(r.status_code == 201 for r in results)
    assert llm.calls == 8
    assert all(r.response.extracted.intent == "SALES" for r in results)
    assert all("Rule 1" not in r.response.routing_reason for r in results)


async def test_fourteen_batch_rows_with_rpm_12_all_extract_on_fake_clock(tmp_path, monkeypatch):
    import app.pipeline.extract as extract_mod
    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch14.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    clock = FakeClock()
    monkeypatch.setattr(extract_mod, "time", types.SimpleNamespace(monotonic=clock, time=clock))
    limiter = InteractiveFirstRpmLimiter(rpm=12, clock=clock, sleeper=clock.sleep)
    cooldown = ProviderCooldown(clock=clock)
    llm = FakeLlmProvider()
    dns_client = FakeDnsClient()
    web_client = FakeWebsiteClient()

    async def run_one(idx: int):
        async with factory() as s:
            return await process_lead(
                s,
                source="email",
                raw_text=f"Batch lead {idx} from Acme Logistics",
                priority="batch",
                llm_provider=llm,
                dns_client=dns_client,
                website_client=web_client,
                limiter=limiter,
                cooldown=cooldown,
                overall_deadline_s=300.0,
            )

    try:
        results = await asyncio.gather(*[run_one(i) for i in range(14)])
    finally:
        await eng.dispose()

    assert all(r.status_code == 201 for r in results)
    assert llm.calls == 14
    assert all("Rule 1" not in r.response.routing_reason for r in results)
