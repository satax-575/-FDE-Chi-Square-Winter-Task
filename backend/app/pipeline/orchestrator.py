import asyncio
from dataclasses import dataclass
import json
import time
from typing import Any
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Lead, LeadTrace
from app.pipeline.dedupe import compute_dedupe_hash, dedupe_lock_manager, sanitize_text
from app.pipeline.enrich import DnsClient, WebsiteClient, enrich_lead
from app.pipeline.extract import (
    GeminiProvider,
    GroqProvider,
    LlmProvider,
    build_fallback_entity,
    extract_lead,
)
from app.pipeline.limiter import InteractiveFirstRpmLimiter, Priority, ProviderCooldown
from app.pipeline.triage import route_lead
from app.schemas.lead import EnrichmentResult, ExtractedLead, IngestResponse, iso_utc
from app.utils.redact import redact_secrets

INGEST_OVERALL_DEADLINE_S = 28.0
MAX_TRACE_PAYLOAD_BYTES = 8 * 1024

_shared_limiter = InteractiveFirstRpmLimiter(rpm=get_settings().llm_rpm)
_shared_cooldown = ProviderCooldown(failure_threshold=3, cooldown_seconds=60.0)


def cap_and_redact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    raw = redact_secrets(json.dumps(payload, default=str))
    if len(raw.encode("utf-8")) <= MAX_TRACE_PAYLOAD_BYTES:
        return json.loads(raw)
    return {"truncated": True, "preview": raw[: MAX_TRACE_PAYLOAD_BYTES - 128]}


@dataclass
class PipelineResult:
    status_code: int
    response: IngestResponse
    is_duplicate: bool


def _lead_to_response(lead: Lead, *, is_duplicate: bool = False) -> IngestResponse:
    return IngestResponse(
        lead_id=lead.id,
        status=lead.status,
        created_at=iso_utc(lead.created_at),
        extracted=ExtractedLead.model_validate(lead.extracted_json),
        enrichment=EnrichmentResult.model_validate(lead.enrichment_json),
        routing_reason=lead.routing_reason,
        is_duplicate=True if is_duplicate else None,
    )


async def process_lead(
    db: AsyncSession,
    *,
    source: str,
    raw_text: str,
    external_id: str | None = None,
    batch_id: str | None = None,
    priority: Priority = "interactive",
    llm_provider: LlmProvider | None = None,
    dns_client: DnsClient | None = None,
    website_client: WebsiteClient | None = None,
    limiter: InteractiveFirstRpmLimiter | None = None,
    cooldown: ProviderCooldown | None = None,
    domain_cache: dict[str, EnrichmentResult] | None = None,
    overall_deadline_s: float = INGEST_OVERALL_DEADLINE_S,
) -> PipelineResult:
    start = time.monotonic()
    deadline = start + overall_deadline_s
    cleaned_text = sanitize_text(raw_text)
    dedupe_hash = compute_dedupe_hash(source, cleaned_text)

    provider = llm_provider or GeminiProvider()
    backup_provider = GroqProvider() if (llm_provider is None and get_settings().groq_api_key) else None
    active_limiter = limiter or _shared_limiter
    active_cooldown = cooldown or _shared_cooldown

    async with dedupe_lock_manager.acquire(dedupe_hash):
        existing = (
            await db.execute(select(Lead).where(Lead.dedupe_hash == dedupe_hash))
        ).scalar_one_or_none()
        if existing is not None:
            return PipelineResult(
                status_code=200,
                response=_lead_to_response(existing, is_duplicate=True),
                is_duplicate=True,
            )

        # Conflict-only external_id detector (E2)
        external_id_conflict: str | None = None
        if external_id:
            conflict_lead = (
                await db.execute(
                    select(Lead.id).where(
                        Lead.source == source,
                        Lead.external_id == external_id,
                    )
                )
            ).scalars().first()
            if conflict_lead is not None:
                external_id_conflict = conflict_lead
        await db.rollback()

        traces: list[tuple[str, str, dict[str, Any], int]] = [
            ("INGEST", "OK", {"source": source, "length_bytes": len(cleaned_text.encode("utf-8"))}, 0)
        ]
        if external_id_conflict is not None:
            traces.append(
                (
                    "DEDUPE",
                    "WARN",
                    {
                        "message": "Same (source, external_id) seen with different text; treated as distinct lead.",
                        "external_id": external_id,
                        "existing_lead_id": external_id_conflict,
                    },
                    0,
                )
            )

        extracted: ExtractedLead
        enrichment: EnrichmentResult
        extraction_failed = False
        injection_flagged = False

        try:
            ext_deadline = (
                active_limiter._clock() + max(1.0, overall_deadline_s - 10.0)
                if priority == "batch"
                else deadline - 5.0
            )
            ext_outcome = await asyncio.wait_for(
                extract_lead(
                    source,
                    cleaned_text,
                    provider=provider,
                    limiter=active_limiter,
                    cooldown=active_cooldown,
                    priority=priority,
                    deadline_monotonic=ext_deadline,
                    backup_provider=backup_provider,
                ),
                timeout=max(1.0, deadline - time.monotonic() - 5.0),
            )
            extracted = ext_outcome.extracted
            extraction_failed = ext_outcome.extraction_failed
            injection_flagged = ext_outcome.injection_flagged
            traces.append(("EXTRACT", ext_outcome.trace_status, ext_outcome.trace_payload, ext_outcome.duration_ms))
        except asyncio.TimeoutError:
            extracted = build_fallback_entity(cleaned_text)
            extraction_failed = True
            traces.append(
                (
                    "EXTRACT",
                    "WARN",
                    {"error": "Overall ingest deadline reached during extraction", "fallback_used": True},
                    int((time.monotonic() - start) * 1000),
                )
            )

        remaining_for_enrich = deadline - time.monotonic() - 2.0
        if remaining_for_enrich > 0.5:
            try:
                enr_outcome = await asyncio.wait_for(
                    enrich_lead(
                        extracted,
                        dns_client=dns_client,
                        website_client=website_client,
                        domain_cache=domain_cache,
                    ),
                    timeout=remaining_for_enrich,
                )
                enrichment = enr_outcome.enrichment
                traces.append(("ENRICH", enr_outcome.trace_status, enr_outcome.trace_payload, enr_outcome.duration_ms))
            except asyncio.TimeoutError:
                enrichment = EnrichmentResult(enrichment_errors=["Timeout: overall ingest deadline reached during enrichment"])
                traces.append(("ENRICH", "WARN", {"error": "Overall ingest deadline reached during enrichment"}, 0))
        else:
            enrichment = EnrichmentResult(enrichment_errors=["Timeout: skipped enrichment to meet 25s ingest deadline"])
            traces.append(("ENRICH", "WARN", {"skipped": True, "reason": "Ingest deadline margin"}, 0))

        triage_start = time.monotonic()
        status, routing_reason = route_lead(
            extracted,
            enrichment,
            cleaned_text,
            extraction_failed=extraction_failed,
            injection_flagged=injection_flagged,
        )
        traces.append(
            (
                "TRIAGE",
                "OK",
                {"status": status, "routing_reason": routing_reason},
                int((time.monotonic() - triage_start) * 1000),
            )
        )

        lead = Lead(
            dedupe_hash=dedupe_hash,
            external_id=external_id,
            source=source,
            raw_text=cleaned_text,
            status=status,
            extracted_json=extracted.model_dump(),
            enrichment_json=enrichment.model_dump(),
            routing_reason=routing_reason,
            extraction_failed=extraction_failed,
            injection_flagged=injection_flagged,
            webhook_state="NONE",
            batch_id=batch_id,
        )
        db.add(lead)
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            winner = (
                await db.execute(select(Lead).where(Lead.dedupe_hash == dedupe_hash))
            ).scalar_one_or_none()
            if winner is not None:
                return PipelineResult(
                    status_code=200,
                    response=_lead_to_response(winner, is_duplicate=True),
                    is_duplicate=True,
                )
            raise

        for stage, st, payload, dur in traces:
            db.add(
                LeadTrace(
                    lead_id=lead.id,
                    stage=stage,
                    status=st,
                    payload_json=cap_and_redact_payload(payload),
                    duration_ms=dur,
                )
            )
        await db.commit()
        await db.refresh(lead)

        return PipelineResult(
            status_code=201,
            response=_lead_to_response(lead, is_duplicate=False),
            is_duplicate=False,
        )
