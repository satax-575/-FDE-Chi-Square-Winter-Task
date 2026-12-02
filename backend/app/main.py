import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, update
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import batches, health, ingest, leads, settings
from app.db.database import AsyncSessionLocal, init_db
from app.db.models import Batch, BatchRow, utcnow
from app.utils.redact import redact_secrets


async def sweep_stale_batches(session_factory=None) -> int:
    """Mark PENDING/PROCESSING batches and unfinished rows FAILED and recompute counters."""
    factory = session_factory or AsyncSessionLocal
    async with factory() as session:
        stale_ids = (
            await session.execute(
                select(Batch.id).where(Batch.status.in_(["PENDING", "PROCESSING"]))
            )
        ).scalars().all()
        if not stale_ids:
            return 0

        await session.execute(
            update(BatchRow)
            .where(
                BatchRow.batch_id.in_(stale_ids),
                BatchRow.status.in_(["PENDING", "PROCESSING"]),
            )
            .values(status="FAILED", error="Interrupted by server restart")
        )

        for bid in stale_ids:
            counts_rows = (
                await session.execute(
                    select(BatchRow.status, func.count(BatchRow.id))
                    .where(BatchRow.batch_id == bid)
                    .group_by(BatchRow.status)
                )
            ).all()
            cmap = {st: cnt for st, cnt in counts_rows}
            succeeded = cmap.get("DONE", 0)
            failed = cmap.get("FAILED", 0)
            dups = cmap.get("DUPLICATE", 0)
            processed = succeeded + failed + dups
            await session.execute(
                update(Batch)
                .where(Batch.id == bid)
                .values(
                    status="FAILED",
                    succeeded_rows=succeeded,
                    failed_rows=failed,
                    duplicate_rows=dups,
                    processed_rows=processed,
                    completed_at=utcnow(),
                )
            )
        await session.commit()
        return len(stale_ids)


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db_ok = await init_db()
    if db_ok:
        try:
            await sweep_stale_batches()
        except Exception as exc:  # noqa: BLE001
            logger.error("Startup batch sweep failed: %s", type(exc).__name__)
    yield


app = FastAPI(
    title="Messy Lead Intake & Triage Pipeline",
    redirect_slashes=False,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, exc: RequestValidationError):
    first = exc.errors()[0] if exc.errors() else {}
    loc = first.get("loc") or []
    field = str(loc[-1]) if loc else None
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": redact_secrets(first.get("msg", "Invalid request input.")),
                "field": field,
            }
        },
    )


def _spa_response(path: str) -> FileResponse | None:
    """Serve a file from frontend/dist (path-traversal safe) or fall back to index.html."""
    dist = FRONTEND_DIST.resolve()
    index = dist / "index.html"
    if not index.is_file():
        return None
    rel = path.lstrip("/")
    if rel:
        candidate = (dist / rel).resolve()
        if candidate.is_relative_to(dist) and candidate.is_file():
            return FileResponse(str(candidate))
    return FileResponse(str(index))


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    path = request.url.path
    is_api = path == "/api" or path.startswith("/api/")
    if (
        exc.status_code == 404
        and request.method == "GET"
        and not is_api
        and not path.startswith("/assets/")
    ):
        spa = _spa_response(path)
        if spa is not None:
            return spa
    if exc.status_code == 405:
        code = "METHOD_NOT_ALLOWED"
    elif exc.status_code == 404:
        code = "NOT_FOUND"
    else:
        code = f"HTTP_{exc.status_code}"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": code,
                "message": redact_secrets(str(exc.detail)),
                "field": None,
            }
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, _exc: Exception):
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected internal error occurred.",
                "field": None,
            }
        },
    )


# Mount API routers BEFORE static files
app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(leads.router)
app.include_router(settings.router)
app.include_router(batches.router)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_assets_dir = FRONTEND_DIST / "assets"
if _assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")
