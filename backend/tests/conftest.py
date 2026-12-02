import json
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import Base, build_engine, get_db
from app.main import app
from app.pipeline.extract import LlmRawResult


class FakeLlmProvider:
    name = "fake-gemini"
    model = "gemini-3.5-flash-lite"

    def __init__(self, response_dict: dict | None = None) -> None:
        self.calls = 0
        self.response_dict = response_dict

    async def generate_json(self, prompt: str, schema: dict, timeout_s: float) -> LlmRawResult:
        self.calls += 1
        data = self.response_dict or {
            "contact_name": None,
            "email": None,
            "company_name": "Acme Logistics",
            "company_domain": None,
            "intent": "SALES",
            "urgency": "MEDIUM",
            "budget": None,
            "summary": "Inbound inquiry from Acme Logistics.",
            "confidence_score": 0.65,
            "phone": None,
            "job_title": None,
        }
        return LlmRawResult(ok=True, text=json.dumps(data), http_status=200)


class FakeDnsClient:
    def __init__(self, valid: bool = True, mx: bool = True, errors: list[str] | None = None) -> None:
        self.calls = 0
        self.valid = valid
        self.mx = mx
        self.errors = errors or []

    async def check_domain(self, domain: str):
        self.calls += 1
        return self.valid, self.mx, list(self.errors)


class FakeWebsiteClient:
    def __init__(
        self,
        live: bool = True,
        status_code: int | None = 200,
        title: str | None = "Example Site",
        errors: list[str] | None = None,
    ) -> None:
        self.calls = 0
        self.live = live
        self.status_code = status_code
        self.title = title
        self.errors = errors or []

    async def check_website(self, domain: str):
        self.calls += 1
        return self.live, self.status_code, self.title, list(self.errors)


@pytest.fixture
async def db_session():
    test_engine = build_engine("sqlite+aiosqlite:///:memory:")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False, class_=AsyncSession)
    async with session_factory() as session:
        yield session
    await test_engine.dispose()


@pytest.fixture
async def client(db_session: AsyncSession):
    async def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    app.state.llm_provider = FakeLlmProvider()
    app.state.dns_client = FakeDnsClient()
    app.state.website_client = FakeWebsiteClient()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
    app.state.llm_provider = None
    app.state.dns_client = None
    app.state.website_client = None
    app.state.webhook_http_client = None
    app.state.ssrf_resolver = None


@pytest.fixture(autouse=True)
def fast_shared_limiter(monkeypatch):
    import app.pipeline.orchestrator as orch
    from app.pipeline.limiter import InteractiveFirstRpmLimiter, ProviderCooldown

    monkeypatch.setattr(orch, "_shared_limiter", InteractiveFirstRpmLimiter(rpm=6000))
    monkeypatch.setattr(orch, "_shared_cooldown", ProviderCooldown(failure_threshold=3, cooldown_seconds=60.0))
