import json
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.pipeline.dedupe import sanitize_text
from app.pipeline.orchestrator import process_lead
from app.pipeline.webhook import deliver_webhook_for_lead, schedule_webhook_delivery
from app.schemas.lead import VALID_SOURCES

router = APIRouter(tags=["ingest"])

MAX_RAW_TEXT_BYTES = 20 * 1024
MAX_BODY_BYTES = 512 * 1024
MAX_EXTERNAL_ID_CHARS = 255


def error_response(status_code: int, code: str, message: str, field: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "field": field}},
    )


async def _handle_ingest(request: Request, db: AsyncSession):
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

    external_id = payload.get("external_id")
    if external_id is not None:
        if not isinstance(external_id, str):
            return error_response(400, "INVALID_EXTERNAL_ID", "external_id must be a string.", "external_id")
        external_id = external_id.strip()
        if len(external_id) > MAX_EXTERNAL_ID_CHARS:
            return error_response(
                400,
                "INVALID_EXTERNAL_ID",
                f"external_id exceeds {MAX_EXTERNAL_ID_CHARS} characters.",
                "external_id",
            )

    result = await process_lead(
        db,
        source=source,
        raw_text=cleaned_text,
        external_id=external_id or None,
        priority="interactive",
        llm_provider=getattr(request.app.state, "llm_provider", None),
        dns_client=getattr(request.app.state, "dns_client", None),
        website_client=getattr(request.app.state, "website_client", None),
    )

    if not result.is_duplicate and result.response.status == "AUTO_QUALIFIED":
        wh_client = getattr(request.app.state, "webhook_http_client", None)
        if wh_client is not None:
            await deliver_webhook_for_lead(
                db,
                result.response.lead_id,
                trigger="auto",
                http_client=wh_client,
                ssrf_resolver=getattr(request.app.state, "ssrf_resolver", None),
                backoff_base_s=0.0,
            )
        else:
            schedule_webhook_delivery(result.response.lead_id, trigger="auto")

    content = (
        result.response.model_dump()
        if result.is_duplicate
        else result.response.model_dump(exclude={"is_duplicate"})
    )
    return JSONResponse(status_code=result.status_code, content=content)


@router.post("/api/ingest")
async def ingest_no_slash(request: Request, db: AsyncSession = Depends(get_db)):
    return await _handle_ingest(request, db)


@router.post("/api/ingest/")
async def ingest_with_slash(request: Request, db: AsyncSession = Depends(get_db)):
    return await _handle_ingest(request, db)
