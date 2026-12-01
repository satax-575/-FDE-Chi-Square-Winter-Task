from fastapi import APIRouter, Depends, Query
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import Lead
from app.schemas.lead import StatsResponse, iso_utc

router = APIRouter(prefix="/api", tags=["leads"])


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


@router.get("/leads")
async def list_leads(
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Lead)
    if status and status.upper() != "ALL":
        stmt = stmt.where(Lead.status == status.upper())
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
                "created_at": iso_utc(lead.created_at),
            }
            for lead in items
        ],
    }
