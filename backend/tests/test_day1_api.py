import asyncio
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import Base, build_engine, get_db, normalize_database_url
from app.main import app
from tests.conftest import FakeDnsClient, FakeLlmProvider, FakeWebsiteClient


def test_neon_url_normalization_strips_sslmode_and_channel_binding():
    raw = (
        "postgresql://neondb_owner:secret@ep-test-pooler.ap-southeast-1.aws.neon.tech/"
        "neondb?sslmode=require&channel_binding=require"
    )
    clean_url, connect_args = normalize_database_url(raw)
    assert clean_url.startswith("postgresql+asyncpg://")
    assert "sslmode" not in clean_url
    assert "channel_binding" not in clean_url
    assert connect_args["ssl"] == "require"
    assert connect_args["statement_cache_size"] == 0


async def test_health_endpoints(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}

    r_deep = await client.get("/api/health?deep=1")
    assert r_deep.status_code == 200
    assert r_deep.json()["db"] == "connected"

    r_deep_bool = await client.get("/api/health?deep=true")
    assert r_deep_bool.status_code == 200
    assert r_deep_bool.json()["db"] == "connected"

    r_head = await client.head("/api/health")
    assert r_head.status_code == 200


async def test_ingest_created_and_duplicate(client):
    payload = {"source": "email", "raw_text": "Hi, I am Rohan from Acme Logistics."}
    r1 = await client.post("/api/ingest", json=payload)
    assert r1.status_code == 201
    body1 = r1.json()
    assert body1["status"] == "NEEDS_REVIEW"
    assert "lead_id" in body1
    assert "missing_fields" in body1["extracted"]

    r2 = await client.post("/api/ingest/", json=payload)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["lead_id"] == body1["lead_id"]
    assert body2["is_duplicate"] is True


async def test_ingest_nul_byte_stripped(client):
    r = await client.post("/api/ingest", json={"source": "dm", "raw_text": "hello\x00world"})
    assert r.status_code == 201
    assert "\x00" not in r.json()["extracted"]["summary"]


@pytest.mark.parametrize(
    "body,headers,expected_field",
    [
        ({}, {"Content-Type": "application/json"}, "raw_text"),
        ({"raw_text": ""}, {"Content-Type": "application/json"}, "raw_text"),
        ({"raw_text": "   "}, {"Content-Type": "application/json"}, "raw_text"),
        ({"raw_text": 123}, {"Content-Type": "application/json"}, "raw_text"),
        ({"raw_text": "a" * 20481}, {"Content-Type": "application/json"}, "raw_text"),
        ({"raw_text": "hi", "source": 99}, {"Content-Type": "application/json"}, "source"),
        ({"raw_text": "hi", "source": "fax"}, {"Content-Type": "application/json"}, "source"),
    ],
)
async def test_ingest_400_validation_errors(client, body, headers, expected_field):
    r = await client.post("/api/ingest", json=body, headers=headers)
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["field"] == expected_field
    assert err["code"] and err["message"]


async def test_ingest_non_object_malformed_and_wrong_method(client):
    r_arr = await client.post("/api/ingest", content="[1,2,3]", headers={"Content-Type": "application/json"})
    assert r_arr.status_code == 400

    r_bad = await client.post("/api/ingest", content="{bad", headers={"Content-Type": "application/json"})
    assert r_bad.status_code == 400

    r_bad_txt = await client.post("/api/ingest", content="raw_text=hi", headers={"Content-Type": "text/plain"})
    assert r_bad_txt.status_code == 400 and r_bad_txt.json()["error"]["code"] == "MALFORMED_JSON"

    r_no_ct = await client.post("/api/ingest", content=b'{"raw_text":"no content-type header"}')
    assert r_no_ct.status_code == 201

    r_txt_json = await client.post("/api/ingest", content=b'{"raw_text":"text plain valid json"}', headers={"Content-Type": "text/plain"})
    assert r_txt_json.status_code == 201

    r_ext_long = await client.post("/api/ingest", json={"raw_text": "hello", "external_id": "x" * 256})
    assert r_ext_long.status_code == 400 and r_ext_long.json()["error"]["field"] == "external_id"

    r_405 = await client.get("/api/ingest")
    assert r_405.status_code == 405
    assert r_405.json()["error"]["code"] == "METHOD_NOT_ALLOWED"

    r_404 = await client.get("/api/does-not-exist")
    assert r_404.status_code == 404
    assert r_404.json()["error"]["code"] == "NOT_FOUND"


async def test_ingest_lone_surrogate_does_not_500(client):
    r = await client.post(
        "/api/ingest", content=rb'{"raw_text":"hi \ud800 there"}', headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 201


async def test_ingest_oversized_body_rejected(client):
    r = await client.post("/api/ingest", json={"raw_text": "a" * 600_000})
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "raw_text"


async def test_ingest_concurrent_identical_returns_one_lead_and_one_llm_call(tmp_path):
    eng = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'race.db'}")
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False, class_=AsyncSession)

    async def per_request_db():
        async with factory() as session:
            yield session

    fake_llm = FakeLlmProvider()
    app.dependency_overrides[get_db] = per_request_db
    app.state.llm_provider = fake_llm
    app.state.dns_client = FakeDnsClient()
    app.state.website_client = FakeWebsiteClient()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            payload = {"source": "dm", "raw_text": "same lead text submitted at once"}
            results = await asyncio.gather(*[ac.post("/api/ingest", json=payload) for _ in range(8)])
    finally:
        app.dependency_overrides.clear()
        app.state.llm_provider = None
        app.state.dns_client = None
        app.state.website_client = None
        await eng.dispose()

    codes = sorted(r.status_code for r in results)
    assert set(codes) <= {200, 201}, codes
    assert codes.count(201) == 1, codes
    assert len({r.json()["lead_id"] for r in results}) == 1
    assert fake_llm.calls == 1


async def test_created_at_is_utc_z(client):
    r = await client.post("/api/ingest", json={"raw_text": "timestamp check lead"})
    assert r.json()["created_at"].endswith("Z")


@pytest.fixture
def fake_dist(tmp_path, monkeypatch):
    import app.main as main

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>SPA</html>")
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path)
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("TOP-SECRET")
    return tmp_path


async def test_spa_served_and_api_405_404_stay_json(client, fake_dist):
    assert "SPA" in (await client.get("/")).text
    assert "SPA" in (await client.get("/some/deep/link")).text
    r405 = await client.get("/api/ingest")
    assert r405.status_code == 405 and r405.json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    r404 = await client.get("/api/nope")
    assert r404.status_code == 404 and r404.json()["error"]["code"] == "NOT_FOUND"


async def test_spa_path_traversal_blocked(client, fake_dist):
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        r = await client.get(path)
        assert "TOP-SECRET" not in r.text
