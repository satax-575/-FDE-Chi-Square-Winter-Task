from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import AppSetting, utcnow
from app.pipeline.webhook import OUTBOUND_WEBHOOK_KEY
from app.schemas.lead import iso_utc
from app.schemas.webhook import WebhookSettingResponse, WebhookSettingUpdate
from app.utils.ssrf import validate_url_ssrf

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/webhook", response_model=WebhookSettingResponse)
async def get_webhook_setting(db: AsyncSession = Depends(get_db)):
    row = (await db.execute(select(AppSetting).where(AppSetting.key == OUTBOUND_WEBHOOK_KEY))).scalar_one_or_none()
    if row is None:
        return WebhookSettingResponse(outbound_webhook_url="", updated_at=None)
    return WebhookSettingResponse(
        outbound_webhook_url=row.value,
        updated_at=iso_utc(row.updated_at),
    )


@router.put("/webhook", response_model=WebhookSettingResponse)
async def update_webhook_setting(
    body: WebhookSettingUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    url = body.outbound_webhook_url.strip()
    if url:
        ok, err = await validate_url_ssrf(
            url,
            resolver=getattr(request.app.state, "ssrf_resolver", None),
        )
        if not ok:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "code": "INVALID_WEBHOOK_URL",
                        "message": err or "Webhook URL failed SSRF validation.",
                        "field": "outbound_webhook_url",
                    }
                },
            )

    row = (await db.execute(select(AppSetting).where(AppSetting.key == OUTBOUND_WEBHOOK_KEY))).scalar_one_or_none()
    if row is None:
        row = AppSetting(key=OUTBOUND_WEBHOOK_KEY, value=url, updated_at=utcnow())
        db.add(row)
    else:
        row.value = url
        row.updated_at = utcnow()
    await db.commit()
    await db.refresh(row)
    return WebhookSettingResponse(
        outbound_webhook_url=row.value,
        updated_at=iso_utc(row.updated_at),
    )
