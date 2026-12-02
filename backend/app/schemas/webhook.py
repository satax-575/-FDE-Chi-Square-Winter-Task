from pydantic import BaseModel, Field


class WebhookSettingUpdate(BaseModel):
    outbound_webhook_url: str = Field(default="")


class WebhookSettingResponse(BaseModel):
    outbound_webhook_url: str
    updated_at: str | None = None
