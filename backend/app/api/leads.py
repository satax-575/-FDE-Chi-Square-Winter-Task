from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import String, asc, cast, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import Lead, LeadTrace, WebhookDelivery, utcnow
from app.pipeline.enrich import enrich_lead
from app.pipeline.webhook import deliver_webhook_for_lead, schedule_webhook_delivery
from app.schemas.lead import (
    ExtractedLead,
    ReviewUpdateRequest,
    StatsResponse,
    iso_utc,
)
from app.utils.csv_utils import export_leads_to_csv

router = APIRouter(prefix="/api", tags=["leads"])


def _apply_lead_filters(stmt, status: str | None, q: str | None):
    if status and status.upper() != "ALL":
        stmt = stmt.where(Lead.status == status.upper())
    if q and q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Lead.raw_text.ilike(term),
                Lead.routing_reason.ilike(term),
                Lead.source.ilike(term),
                cast(Lead.extracted_json, String).ilike(term),
            )
        )
    return stmt


@router.get("/stats", response_model=StatsResponse)
async def get_stats(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(Lead.status, func.count(Lead.id)).group_by(Lead.status))).all()
    counts = {status: count for status, count in rows}
    total = sum(counts.values())
    return StatsResponse(
        total=total,
        auto_qualified=counts.get("AUTO_QUALIFIED", 0),
        needs_review=counts.get("NEEDS_REVIEW", 0),
        approved=counts.get("APPROVED", 0),
        rejected=counts.get("REJECTED", 0),
    )


@router.get("/leads/export")
async def export_leads(
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    stmt = _apply_lead_filters(select(Lead), status, q).order_by(desc(Lead.created_at))
    leads = (await db.execute(stmt)).scalars().all()
    csv_data = export_leads_to_csv(leads)
    return StreamingResponse(
        iter([csv_data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="leads_export.csv"'},
    )


@router.get("/leads")
async def list_leads(
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    stmt = _apply_lead_filters(select(Lead), status, q)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    items = (
        await db.execute(
            stmt.order_by(desc(Lead.created_at)).offset((page - 1) * page_size).limit(page_size)
        )
    ).scalars().all()
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "items": [
            {
                "lead_id": lead.id,
                "source": lead.source,
                "status": lead.status,
                "webhook_state": lead.webhook_state,
                "extracted": lead.extracted_json,
                "enrichment": lead.enrichment_json,
                "routing_reason": lead.routing_reason,
                "extraction_failed": lead.extraction_failed,
                "injection_flagged": lead.injection_flagged,
                "created_at": iso_utc(lead.created_at),
            }
            for lead in items
        ],
    }


@router.get("/leads/{lead_id}")
async def get_lead_detail(lead_id: str, db: AsyncSession = Depends(get_db)):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "NOT_FOUND", "message": "Lead not found.", "field": "lead_id"}},
        )

    traces = (
        await db.execute(
            select(LeadTrace).where(LeadTrace.lead_id == lead.id).order_by(asc(LeadTrace.created_at))
        )
    ).scalars().all()
    deliveries = (
        await db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.lead_id == lead.id)
            .order_by(desc(WebhookDelivery.created_at))
        )
    ).scalars().all()

    return {
        "lead_id": lead.id,
        "external_id": lead.external_id,
        "source": lead.source,
        "raw_text": lead.raw_text,
        "status": lead.status,
        "webhook_state": lead.webhook_state,
        "extracted": lead.extracted_json,
        "enrichment": lead.enrichment_json,
        "routing_reason": lead.routing_reason,
        "extraction_failed": lead.extraction_failed,
        "injection_flagged": lead.injection_flagged,
        "created_at": iso_utc(lead.created_at),
        "updated_at": iso_utc(lead.updated_at),
        "traces": [
            {
                "id": t.id,
                "stage": t.stage,
                "status": t.status,
                "payload": t.payload_json,
                "duration_ms": t.duration_ms,
                "created_at": iso_utc(t.created_at),
            }
            for t in traces
        ],
        "webhook_deliveries": [
            {
                "id": d.id,
                "trigger": d.trigger,
                "target_url": d.target_url,
                "http_status": d.http_status,
                "response_body": d.response_body,
                "error_message": d.error_message,
                "succeeded": d.succeeded,
                "attempt_number": d.attempt_number,
                "created_at": iso_utc(d.created_at),
            }
            for d in deliveries
        ],
    }


@router.patch("/leads/{lead_id}")
async def review_lead(
    lead_id: str,
    body: ReviewUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "NOT_FOUND", "message": "Lead not found.", "field": "lead_id"}},
        )
    if lead.status != "NEEDS_REVIEW":
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "INVALID_STATUS_TRANSITION",
                    "message": f"Cannot transition lead from {lead.status} to {body.status}.",
                    "field": "status",
                }
            },
        )

    old_ext_dict = dict(lead.extracted_json or {})
    enrichment_dict = dict(lead.enrichment_json or {})
    prev_reason = lead.routing_reason
    prev_webhook_state = lead.webhook_state

    merged_dict = dict(old_ext_dict)
    editable_fields = (
        "contact_name",
        "email",
        "company_name",
        "company_domain",
        "intent",
        "urgency",
        "budget",
        "summary",
        "phone",
        "job_title",
    )
    payload_data = body.model_dump(exclude_unset=True)
    for field in editable_fields:
        if field in payload_data:
            merged_dict[field] = payload_data[field]

    updated_extracted = ExtractedLead.model_validate(merged_dict).recompute_missing_fields()
    new_ext_dict = updated_extracted.model_dump()

    diff: dict[str, dict[str, object]] = {}
    for field in editable_fields:
        if old_ext_dict.get(field) != new_ext_dict.get(field):
            diff[field] = {"old": old_ext_dict.get(field), "new": new_ext_dict.get(field)}

    email_or_domain_changed = (
        old_ext_dict.get("email") != new_ext_dict.get("email")
        or old_ext_dict.get("company_domain") != new_ext_dict.get("company_domain")
    )
    if email_or_domain_changed:
        # Release DB read transaction before external DNS/HTTP enrichment
        await db.rollback()
        enr_outcome = await enrich_lead(
            updated_extracted,
            dns_client=getattr(request.app.state, "dns_client", None),
            website_client=getattr(request.app.state, "website_client", None),
        )
        enrichment_dict = enr_outcome.enrichment.model_dump()
        new_ext_dict = updated_extracted.model_dump()

    new_reason = f"Human review: manually {body.status} (previous: {prev_reason})"
    next_webhook_state = "PENDING" if body.status == "APPROVED" else prev_webhook_state

    res = await db.execute(
        update(Lead)
        .where(Lead.id == lead_id, Lead.status == "NEEDS_REVIEW")
        .values(
            status=body.status,
            extracted_json=new_ext_dict,
            enrichment_json=enrichment_dict,
            routing_reason=new_reason,
            webhook_state=next_webhook_state,
            updated_at=utcnow(),
        )
    )
    if res.rowcount != 1:
        await db.rollback()
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "INVALID_STATUS_TRANSITION",
                    "message": "Lead was already reviewed concurrently.",
                    "field": "status",
                }
            },
        )

    db.add(
        LeadTrace(
            lead_id=lead_id,
            stage="REVIEW",
            status="OK",
            payload_json={
                "old_status": "NEEDS_REVIEW",
                "new_status": body.status,
                "field_diff": diff,
                "re_enriched": email_or_domain_changed,
            },
            duration_ms=0,
        )
    )
    await db.commit()

    if body.status == "APPROVED":
        wh_client = getattr(request.app.state, "webhook_http_client", None)
        ssrf_res = getattr(request.app.state, "ssrf_resolver", None)
        if wh_client is not None:
            await deliver_webhook_for_lead(
                db,
                lead_id,
                trigger="approve",
                http_client=wh_client,
                ssrf_resolver=ssrf_res,
                backoff_base_s=0.0,
            )
        else:
            schedule_webhook_delivery(lead_id, trigger="approve")

    updated = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one()
    return {
        "lead_id": updated.id,
        "status": updated.status,
        "webhook_state": updated.webhook_state,
        "extracted": updated.extracted_json,
        "enrichment": updated.enrichment_json,
        "routing_reason": updated.routing_reason,
    }


@router.post("/leads/{lead_id}/retry-webhook")
async def retry_webhook(
    lead_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    lead = (await db.execute(select(Lead).where(Lead.id == lead_id))).scalar_one_or_none()
    if lead is None:
        return JSONResponse(
            status_code=404,
            content={"error": {"code": "NOT_FOUND", "message": "Lead not found.", "field": "lead_id"}},
        )
    if lead.status not in {"AUTO_QUALIFIED", "APPROVED"}:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "code": "WEBHOOK_NOT_ELIGIBLE",
                    "message": f"Cannot send webhook for lead with status {lead.status}.",
                    "field": "status",
                }
            },
        )

    wh_client = getattr(request.app.state, "webhook_http_client", None)
    ssrf_res = getattr(request.app.state, "ssrf_resolver", None)
    return await deliver_webhook_for_lead(
        db,
        lead_id,
        trigger="manual_retry",
        http_client=wh_client,
        ssrf_resolver=ssrf_res,
        backoff_base_s=0.0 if wh_client is not None else 1.0,
    )
