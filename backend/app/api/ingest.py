import hashlib
import json
import re
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import Lead, LeadTrace
from app.schemas.lead import (
    EnrichmentResult,
    ExtractedLead,
    IngestResponse,
    VALID_SOURCES,
    iso_utc,
)

router = APIRouter(tags=["ingest"])

MAX_RAW_TEXT_BYTES = 20 * 1024  # 20 KB
MAX_BODY_BYTES = 512 * 1024  # hard cap on request body (JSON escapes can inflate raw_text)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def error_response(status_code: int, code: str, message: str, field: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "field": field}},
    )


def sanitize_text(text: str) -> str:
    # Drop lone surrogates (valid in JSON "\\ud800", but un-encodable to UTF-8) then control chars/NUL.
    text = text.encode("utf-8", "ignore").decode("utf-8")
    return _CONTROL_CHARS_RE.sub("", text)


def compute_dedupe_hash(source: str, raw_text: str) -> str:
    normalized = " ".join(raw_text.strip().lower().split())
    return hashlib.sha256(f"{source}:{normalized}".encode("utf-8")).hexdigest()


def _duplicate_response(existing: Lead) -> JSONResponse:
    resp = IngestResponse(
        lead_id=existing.id,
        status=existing.status,
        created_at=iso_utc(existing.created_at),
        extracted=ExtractedLead.model_validate(existing.extracted_json),
        enrichment=EnrichmentResult.model_validate(existing.enrichment_json),
        routing_reason=existing.routing_reason,
        is_duplicate=True,
    )
    return JSONResponse(status_code=200, content=resp.model_dump())


async def _handle_ingest(request: Request, db: AsyncSession):
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" not in content_type:
        return error_response(
            400,
            "INVALID_CONTENT_TYPE",
            "Content-Type must be application/json.",
            "content-type",
        )

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return error_response(400, "RAW_TEXT_TOO_LARGE", "Request body is too large.", "raw_text")
    body_bytes = await request.body()
    if len(body_bytes) > MAX_BODY_BYTES:
        return error_response(400, "RAW_TEXT_TOO_LARGE", "Request body is too large.", "raw_text")
    try:
        payload = json.loads(body_bytes.decode("utf-8"))
    except Exception:
        return error_response(400, "MALFORMED_JSON", "Request body must be valid JSON.", None)

    if not isinstance(payload, dict):
        return error_response(400, "INVALID_BODY", "JSON body must be an object.", None)

    raw_text = payload.get("raw_text")
    if raw_text is None or not isinstance(raw_text, str):
        return error_response(400, "INVALID_RAW_TEXT", "raw_text must be a non-empty string.", "raw_text")

    cleaned_text = sanitize_text(raw_text)
    if not cleaned_text.strip():
        return error_response(400, "EMPTY_RAW_TEXT", "raw_text cannot be empty or whitespace.", "raw_text")

    if len(cleaned_text.encode("utf-8")) > MAX_RAW_TEXT_BYTES:
        return error_response(
            400,
            "RAW_TEXT_TOO_LARGE",
            "raw_text exceeds the 20 KB maximum limit.",
            "raw_text",
        )

    source = payload.get("source")
    if source is None:
        source = "form"
    elif not isinstance(source, str):
        return error_response(400, "INVALID_SOURCE", "source must be a string.", "source")
    else:
        source = source.strip().lower()
        if source not in VALID_SOURCES:
            return error_response(
                400,
                "INVALID_SOURCE",
                f"source must be one of: {', '.join(sorted(VALID_SOURCES))}.",
                "source",
            )

    dedupe_hash = compute_dedupe_hash(source, cleaned_text)
    existing = (await db.execute(select(Lead).where(Lead.dedupe_hash == dedupe_hash))).scalar_one_or_none()
    if existing is not None:
        return _duplicate_response(existing)

    # Day 1 walking-skeleton stub (replaced by real LLM + live enrichment + triage on Day 2)
    extracted = ExtractedLead(
        summary=cleaned_text.strip()[:140],
        intent="UNKNOWN",
        urgency="LOW",
        confidence_score=0.0,
    ).recompute_missing_fields()
    enrichment = EnrichmentResult()
    status = "NEEDS_REVIEW"
    routing_reason = "Day 1 walking-skeleton stub: routed to NEEDS_REVIEW pending Day 2 LLM and enrichment pipeline."

    lead = Lead(
        dedupe_hash=dedupe_hash,
        source=source,
        raw_text=cleaned_text,
        status=status,
        extracted_json=extracted.model_dump(),
        enrichment_json=enrichment.model_dump(),
        routing_reason=routing_reason,
        extraction_failed=False,
        injection_flagged=False,
        webhook_state="NONE",
    )
    db.add(lead)
    try:
        await db.flush()
    except IntegrityError:
        # Concurrent identical submission won the race on the UNIQUE dedupe_hash.
        await db.rollback()
        winner = (await db.execute(select(Lead).where(Lead.dedupe_hash == dedupe_hash))).scalar_one_or_none()
        if winner is not None:
            return _duplicate_response(winner)
        raise
    db.add(
        LeadTrace(
            lead_id=lead.id,
            stage="INGEST",
            status="OK",
            payload_json={"source": source, "length_bytes": len(cleaned_text.encode("utf-8"))},
            duration_ms=0,
        )
    )
    await db.commit()
    await db.refresh(lead)

    resp = IngestResponse(
        lead_id=lead.id,
        status=lead.status,
        created_at=iso_utc(lead.created_at),
        extracted=extracted,
        enrichment=enrichment,
        routing_reason=lead.routing_reason,
    )
    return JSONResponse(status_code=201, content=resp.model_dump(exclude_none=False, exclude={"is_duplicate"}))


@router.post("/api/ingest")
async def ingest_no_slash(request: Request, db: AsyncSession = Depends(get_db)):
    return await _handle_ingest(request, db)


@router.post("/api/ingest/")
async def ingest_with_slash(request: Request, db: AsyncSession = Depends(get_db)):
    return await _handle_ingest(request, db)
