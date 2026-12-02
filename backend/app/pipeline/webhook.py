import asyncio
import logging
import time
from typing import Any
from urllib.parse import urlsplit
import uuid
import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import AsyncSessionLocal
from app.db.models import AppSetting, Lead, LeadTrace, WebhookDelivery, utcnow
from app.schemas.lead import iso_utc
from app.utils.redact import redact_secrets
from app.utils.ssrf import HostResolver, validate_url_ssrf

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_S = 10.0
WEBHOOK_MAX_ATTEMPTS = 3
WEBHOOK_BACKOFF_BASE_S = 1.0
MAX_SUMMARY_CHARS = 1900
MAX_RESPONSE_BODY_CHARS = 4000
OUTBOUND_WEBHOOK_KEY = "outbound_webhook_url"

_background_tasks: set[asyncio.Task[Any]] = set()


def mask_webhook_url(url: str) -> str:
    try:
        parsed = urlsplit((url or "").strip())
        scheme = parsed.scheme
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return "[REDACTED]"
    if not scheme or not host:
        return "[REDACTED]"
    host_part = f"[{host}]" if ":" in host else host
    port_part = f":{port}" if port is not None else ""
    path = parsed.path or ""
    tail = path[-4:] if len(path) >= 4 else path
    return f"{scheme}://{host_part}{port_part}/...{tail}"


def track_background_task(task: asyncio.Task[Any]) -> None:
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def build_webhook_payload(lead: Lead) -> dict[str, Any]:
    ext = lead.extracted_json or {}
    enr = lead.enrichment_json or {}
    summary_text = (
        f"[{lead.status}] {ext.get('company_name') or 'Unknown Company'} "
        f"({ext.get('intent', 'UNKNOWN')} / {ext.get('urgency', 'LOW')})\n"
        f"Contact: {ext.get('contact_name') or 'N/A'} | Email: {ext.get('email') or 'N/A'} | "
        f"Budget: {ext.get('budget') or 'N/A'}\n"
        f"Summary: {ext.get('summary') or ''}\n"
        f"Routing: {lead.routing_reason}"
    )[:MAX_SUMMARY_CHARS]

    return {
        "lead_id": lead.id,
        "status": lead.status,
        "source": lead.source,
        "created_at": iso_utc(lead.created_at),
        "text": summary_text,
        "content": summary_text,
        "extracted": ext,
        "enrichment": enr,
        "routing_reason": lead.routing_reason,
    }


async def deliver_webhook_for_lead(
    db: AsyncSession,
    lead_id: str,
    *,
    trigger: str = "auto",
    http_client: httpx.AsyncClient | None = None,
    ssrf_resolver: HostResolver | None = None,
    allow_private: bool | None = None,
    backoff_base_s: float = WEBHOOK_BACKOFF_BASE_S,
) -> dict[str, Any]:
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        return {"succeeded": False, "error": "Lead not found"}

    setting = (
        await db.execute(select(AppSetting).where(AppSetting.key == OUTBOUND_WEBHOOK_KEY))
    ).scalar_one_or_none()
    target_url = (setting.value or "").strip() if setting else ""

    if not target_url:
        db.add(
            LeadTrace(
                lead_id=lead.id,
                stage="WEBHOOK",
                status="WARN",
                payload_json={"skipped": True, "trigger": trigger, "reason": "No outbound webhook URL configured"},
                duration_ms=0,
            )
        )
        await db.execute(update(Lead).where(Lead.id == lead.id).values(webhook_state="NONE", updated_at=utcnow()))
        await db.commit()
        return {"succeeded": False, "skipped": True, "reason": "No outbound webhook URL configured"}

    payload = build_webhook_payload(lead)
    # Release DB transaction before external DNS/HTTP calls
    await db.rollback()

    ok, ssrf_err = await validate_url_ssrf(
        target_url,
        allow_private=allow_private,
        resolver=ssrf_resolver,
    )
    if not ok:
        err_msg = redact_secrets(ssrf_err or "SSRF-blocked")
        db.add(
            WebhookDelivery(
                lead_id=lead_id,
                trigger=trigger,
                target_url=mask_webhook_url(target_url),
                http_status=None,
                error_message=err_msg,
                succeeded=False,
                attempt_number=1,
            )
        )
        db.add(
            LeadTrace(
                lead_id=lead_id,
                stage="WEBHOOK",
                status="WARN",
                payload_json={"trigger": trigger, "blocked": True, "error": err_msg},
                duration_ms=0,
            )
        )
        await db.execute(update(Lead).where(Lead.id == lead_id).values(webhook_state="FAILED", updated_at=utcnow()))
        await db.commit()
        return {"succeeded": False, "error": err_msg, "webhook_state": "FAILED"}

    idempotency_key = (
        f"{lead_id}:manual_retry:{uuid.uuid4().hex[:8]}"
        if trigger == "manual_retry"
        else f"{lead_id}:{trigger}"
    )
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key,
    }

    start = time.monotonic()
    attempts_log: list[dict[str, Any]] = []
    last_status: int | None = None
    last_err: str | None = None
    succeeded = False

    async def _send(client: httpx.AsyncClient) -> None:
        nonlocal last_status, last_err, succeeded
        for attempt in range(1, WEBHOOK_MAX_ATTEMPTS + 1):
            resp_body: str | None = None
            attempt_err: str | None = None
            status_code: int | None = None
            ok_attempt = False
            try:
                resp = await client.post(
                    target_url,
                    json=payload,
                    headers=headers,
                    follow_redirects=False,
                    timeout=WEBHOOK_TIMEOUT_S,
                )
                status_code = resp.status_code
                resp_body = redact_secrets(resp.text[:MAX_RESPONSE_BODY_CHARS])
                ok_attempt = 200 <= status_code < 300
                if not ok_attempt:
                    attempt_err = f"HTTP {status_code}"
            except httpx.TimeoutException:
                attempt_err = f"Timeout after {WEBHOOK_TIMEOUT_S:.0f}s"
            except Exception as exc:
                attempt_err = redact_secrets(f"{type(exc).__name__}: {exc}")

            last_status = status_code
            last_err = attempt_err
            attempts_log.append(
                {
                    "attempt_number": attempt,
                    "http_status": status_code,
                    "response_body": resp_body,
                    "error_message": attempt_err,
                    "succeeded": ok_attempt,
                }
            )
            if ok_attempt:
                succeeded = True
                break
            if attempt < WEBHOOK_MAX_ATTEMPTS and backoff_base_s > 0:
                await asyncio.sleep(backoff_base_s * (2 ** (attempt - 1)))

    if http_client is not None:
        await _send(http_client)
    else:
        async with httpx.AsyncClient() as client:
            await _send(client)

    masked_url = mask_webhook_url(target_url)
    for item in attempts_log:
        db.add(
            WebhookDelivery(
                lead_id=lead_id,
                trigger=trigger,
                target_url=masked_url,
                http_status=item["http_status"],
                response_body=item["response_body"],
                error_message=item["error_message"],
                succeeded=item["succeeded"],
                attempt_number=item["attempt_number"],
            )
        )

    new_state = "SENT" if succeeded else "FAILED"
    await db.execute(update(Lead).where(Lead.id == lead_id).values(webhook_state=new_state, updated_at=utcnow()))
    db.add(
        LeadTrace(
            lead_id=lead_id,
            stage="WEBHOOK",
            status="OK" if succeeded else "ERROR",
            payload_json={
                "trigger": trigger,
                "succeeded": succeeded,
                "http_status": last_status,
                "error": last_err,
                "idempotency_key": idempotency_key,
                "attempts": len(attempts_log),
            },
            duration_ms=int((time.monotonic() - start) * 1000),
        )
    )
    await db.commit()
    return {"succeeded": succeeded, "http_status": last_status, "error": last_err, "webhook_state": new_state}


def schedule_webhook_delivery(lead_id: str, *, trigger: str = "auto") -> None:
    async def _runner() -> None:
        try:
            async with AsyncSessionLocal() as session:
                await deliver_webhook_for_lead(session, lead_id, trigger=trigger)
        except Exception as exc:  # noqa: BLE001
            logger.error("Background webhook delivery failed for %s: %s", lead_id, type(exc).__name__)

    task = asyncio.create_task(_runner())
    track_background_task(task)
