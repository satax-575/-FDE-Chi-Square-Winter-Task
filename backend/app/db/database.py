import logging
import asyncio
from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import StaticPool

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def normalize_database_url(raw_url: str) -> tuple[str, dict]:
    """Convert raw Neon/Postgres URLs into asyncpg-compatible URL + connect_args."""
    url = (raw_url or "").strip()
    if not url:
        return "sqlite+aiosqlite:///./dev.db", {}

    if url.startswith("sqlite"):
        return url, {}

    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://"):]

    parts = urlsplit(url)
    query_items = parse_qsl(parts.query, keep_blank_values=True)
    require_ssl = False
    filtered_query = []
    for k, v in query_items:
        lk = k.lower()
        if lk == "sslmode":
            if v.lower() in {"require", "verify-ca", "verify-full", "prefer"}:
                require_ssl = True
            continue
        if lk == "channel_binding":
            # asyncpg rejects channel_binding as a URL query param
            continue
        filtered_query.append((k, v))

    clean_url = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(filtered_query), parts.fragment)
    )
    connect_args: dict = {"timeout": 10}
    if require_ssl or "neon.tech" in parts.netloc.lower():
        connect_args["ssl"] = "require"
    if "-pooler." in parts.netloc.lower():
        # Required for PgBouncer transaction pooling on Neon
        connect_args["statement_cache_size"] = 0
    return clean_url, connect_args


def build_engine(database_url: str | None = None) -> AsyncEngine:
    raw = database_url if database_url is not None else get_settings().database_url
    clean_url, connect_args = normalize_database_url(raw)
    kwargs: dict = {"pool_pre_ping": True}
    if clean_url.startswith("sqlite"):
        if ":memory:" in clean_url:
            kwargs["poolclass"] = StaticPool
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
    else:
        kwargs["connect_args"] = connect_args
    return create_async_engine(clean_url, **kwargs)


engine: AsyncEngine = build_engine()
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


logger = logging.getLogger(__name__)


async def init_db(target_engine: AsyncEngine | None = None) -> bool:
    from app.db import models  # noqa: F401
    eng = target_engine or engine
    last_exc: Exception | None = None
    for attempt in range(4):
        try:
            async with eng.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            return True
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            await asyncio.sleep(2 * (attempt + 1))
    logger.error("Database initialization failed after retries: %s", type(last_exc).__name__)
    return False


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
