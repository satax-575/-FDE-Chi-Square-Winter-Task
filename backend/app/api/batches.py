import asyncio
import logging
from typing import Any
from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import asc, desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.database import AsyncSessionLocal, get_db
from app.db.models import Batch, BatchRow, Lead, utcnow
from app.pipeline.orchestrator import process_lead
from app.pipeline.webhook import (
    deliver_webhook_for_lead,
    schedule_webhook_delivery,
    track_background_task,
)
from app.schemas.lead import EnrichmentResult, iso_utc
from app.utils.csv_utils import (
    MAX_CSV_BYTES,
    CsvParseError,
    ParsedCsvRow,
    parse_batch_csv,
)
from app.utils.redact import redact_secrets

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/batches", tags=["batches"])

BATCH_CONCURRENCY = 3
BATCH_ROW_DEADLINE_S = 300.0


async def _finalize_batch(
    session_factory: async_sessionmaker[AsyncSession],
    batch_id: str,
) -> None:
    async with session_factory() as session:
        await session.execute(
            update(BatchRow)
            .where(
                BatchRow.batch_id == batch_id,
                BatchRow.status.in_(["PENDING", "PROCESSING"]),
            )
            .values(status="FAILED", error="Worker error before row completed")
        )
        counts_rows = (
            await session.execute(
                select(BatchRow.status, func.count(BatchRow.id))
                .where(BatchRow.batch_id == batch_id)
                .group_by(BatchRow.status)
            )
        ).all()
        cmap = {st: cnt for st, cnt in counts_rows}
        succeeded = cmap.get("DONE", 0)
        failed = cmap.get("FAILED", 0)
        duplicates = cmap.get("DUPLICATE", 0)
        processed = succeeded + failed + duplicates

        if failed > 0 and succeeded == 0 and duplicates == 0:
            final_status = "FAILED"
        elif failed > 0:
            final_status = "COMPLETED_WITH_ERRORS"
        else:
            final_status = "COMPLETED"

        await session.execute(
            update(Batch)
            .where(Batch.id == batch_id)
            .values(
                succeeded_rows=succeeded,
                failed_rows=failed,
                duplicate_rows=duplicates,
                processed_rows=processed,
                status=final_status,
                completed_at=utcnow(),
            )
        )
        await session.commit()


async def run_batch_worker(
    batch_id: str,
    rows: list[ParsedCsvRow],
    *,
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
    llm_provider: Any = None,
    dns_client: Any = None,
    website_client: Any = None,
    limiter: Any = None,
    cooldown: Any = None,
    webhook_http_client: Any = None,
    ssrf_resolver: Any = None,
) -> None:
    sem = asyncio.Semaphore(BATCH_CONCURRENCY)
    domain_cache: dict[str, EnrichmentResult] = {}

    async with session_factory() as s:
        await s.execute(update(Batch).where(Batch.id == batch_id).values(status="PROCESSING"))
        await s.commit()

    async def process_one(row: ParsedCsvRow) -> None:
        async with sem:
            async with session_factory() as session:
                if row.pre_error is not None:
                    await session.execute(
                        update(BatchRow)
                        .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                        .values(status="FAILED", error=row.pre_error)
                    )
                    await session.execute(
                        update(Batch)
                        .where(Batch.id == batch_id)
                        .values(
                            processed_rows=Batch.processed_rows + 1,
                            failed_rows=Batch.failed_rows + 1,
                        )
                    )
                    await session.commit()
                    return

                if row.is_file_duplicate:
                    await session.execute(
                        update(BatchRow)
                        .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                        .values(status="DUPLICATE", error="Duplicate row within CSV file")
                    )
                    await session.execute(
                        update(Batch)
                        .where(Batch.id == batch_id)
                        .values(
                            processed_rows=Batch.processed_rows + 1,
                            duplicate_rows=Batch.duplicate_rows + 1,
                        )
                    )
                    await session.commit()
                    return

                await session.execute(
                    update(BatchRow)
                    .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                    .values(status="PROCESSING")
                )
                await session.commit()

                qualified_id: str | None = None
                try:
                    result = await process_lead(
                        session,
                        source=row.source,
                        raw_text=row.raw_text,
                        external_id=row.external_id,
                        batch_id=batch_id,
                        priority="batch",
                        llm_provider=llm_provider,
                        dns_client=dns_client,
                        website_client=website_client,
                        limiter=limiter,
                        cooldown=cooldown,
                        domain_cache=domain_cache,
                        overall_deadline_s=BATCH_ROW_DEADLINE_S,
                    )
                    if result.is_duplicate:
                        await session.execute(
                            update(BatchRow)
                            .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                            .values(status="DUPLICATE", lead_id=result.response.lead_id)
                        )
                        await session.execute(
                            update(Batch)
                            .where(Batch.id == batch_id)
                            .values(
                                processed_rows=Batch.processed_rows + 1,
                                duplicate_rows=Batch.duplicate_rows + 1,
                            )
                        )
                        await session.commit()
                    else:
                        await session.execute(
                            update(BatchRow)
                            .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                            .values(status="DONE", lead_id=result.response.lead_id)
                        )
                        await session.execute(
                            update(Batch)
                            .where(Batch.id == batch_id)
                            .values(
                                processed_rows=Batch.processed_rows + 1,
                                succeeded_rows=Batch.succeeded_rows + 1,
                            )
                        )
                        await session.commit()
                        if result.response.status == "AUTO_QUALIFIED":
                            qualified_id = result.response.lead_id
                except Exception as exc:  # noqa: BLE001
                    await session.rollback()
                    err_msg = redact_secrets(f"{type(exc).__name__}: {exc}")[:500]
                    await session.execute(
                        update(BatchRow)
                        .where(BatchRow.batch_id == batch_id, BatchRow.row_index == row.row_index)
                        .values(status="FAILED", error=err_msg)
                    )
                    await session.execute(
                        update(Batch)
                        .where(Batch.id == batch_id)
                        .values(
                            processed_rows=Batch.processed_rows + 1,
                            failed_rows=Batch.failed_rows + 1,
                        )
                    )
                    await session.commit()

                if qualified_id is not None:
                    try:
                        if webhook_http_client is not None:
                            await deliver_webhook_for_lead(
                                session,
                                qualified_id,
                                trigger="auto",
                                http_client=webhook_http_client,
                                ssrf_resolver=ssrf_resolver,
                                backoff_base_s=0.0,
                            )
                        else:
                            schedule_webhook_delivery(qualified_id, trigger="auto")
                    except Exception as exc:  # noqa: BLE001
                        logger.error("Webhook trigger failed for lead %s: %s", qualified_id, type(exc).__name__)

    results = await asyncio.gather(*(process_one(r) for r in rows), return_exceptions=True)
    for res in results:
        if isinstance(res, BaseException):
            logger.error("Batch %s worker task raised %s", batch_id, type(res).__name__)

    await _finalize_batch(session_factory, batch_id)


@router.post("", status_code=202)
async def create_batch(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    buf = bytearray()
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_CSV_BYTES:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "code": "CSV_TOO_LARGE",
                        "message": "CSV file exceeds the 1 MB maximum size.",
                        "field": "file",
                    }
                },
            )

    try:
        parsed_rows = parse_batch_csv(bytes(buf))
    except CsvParseError as exc:
        return JSONResponse(
            status_code=400,
            content={"error": {"code": exc.code, "message": exc.message, "field": exc.field}},
        )

    batch = Batch(
        filename=(file.filename or "upload.csv")[:255],
        total_rows=len(parsed_rows),
        processed_rows=0,
        succeeded_rows=0,
        failed_rows=0,
        duplicate_rows=0,
        status="PENDING",
    )
    db.add(batch)
    await db.flush()

    for row in parsed_rows:
        db.add(
            BatchRow(
                batch_id=batch.id,
                row_index=row.row_index,
                external_id=row.external_id,
                status="PENDING",
            )
        )
    await db.commit()
    await db.refresh(batch)

    session_factory = getattr(request.app.state, "batch_session_factory", None) or AsyncSessionLocal
    task = asyncio.create_task(
        run_batch_worker(
            batch.id,
            parsed_rows,
            session_factory=session_factory,
            llm_provider=getattr(request.app.state, "llm_provider", None),
            dns_client=getattr(request.app.state, "dns_client", None),
            website_client=getattr(request.app.state, "website_client", None),
            webhook_http_client=getattr(request.app.state, "webhook_http_client", None),
            ssrf_resolver=getattr(request.app.state, "ssrf_resolver", None),
        )
    )
    track_background_task(task)
    request.app.state.last_batch_task = task

    return JSONResponse(
        status_code=202,
        content={
            "batch_id": batch.id,
            "total_rows": batch.total_rows,
            "status": batch.status,
        },
    )


@router.get("")
async def list_batches(db: AsyncSession = Depends(get_db)):
    items = (
        await db.execute(select(Batch).order_by(desc(Batch.created_at)).limit(20))
    ).scalars().all()
    return {
        "items": [
            {
                "batch_id": b.id,
                "filename": b.filename,
                "total_rows": b.total_rows,
                "processed_rows": b.processed_rows,
                "succeeded_rows": b.succeeded_rows,
                "failed_rows": b.failed_rows,
                "duplicate_rows": b.duplicate_rows,
                "status": b.status,
                "created_at": iso_utc(b.created_at),
                "completed_at": iso_utc(b.completed_at) if b.completed_at else None,
            }
            for b in items
        ]
    }


@router.get("/{batch_id}")
async def get_batch_detail(batch_id: str, db: AsyncSession = Depends(get_db)):
    batch = (await db.execute(select(Batch).where(Batch.id == batch_id))).scalar_one_or_none()
    if batch is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "NOT_FOUND", "message": "Batch not found.", "field": "batch_id"}},
        )

    rows = (
        await db.execute(
            select(BatchRow, Lead.status)
            .outerjoin(Lead, BatchRow.lead_id == Lead.id)
            .where(BatchRow.batch_id == batch.id)
            .order_by(asc(BatchRow.row_index))
        )
    ).all()

    return {
        "batch_id": batch.id,
        "filename": batch.filename,
        "total_rows": batch.total_rows,
        "processed_rows": batch.processed_rows,
        "succeeded_rows": batch.succeeded_rows,
        "failed_rows": batch.failed_rows,
        "duplicate_rows": batch.duplicate_rows,
        "status": batch.status,
        "created_at": iso_utc(batch.created_at),
        "completed_at": iso_utc(batch.completed_at) if batch.completed_at else None,
        "rows": [
            {
                "row_index": br.row_index,
                "external_id": br.external_id,
                "status": br.status,
                "lead_id": br.lead_id,
                "lead_status": lead_status,
                "error": br.error,
            }
            for br, lead_status in rows
        ],
    }
