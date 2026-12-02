from datetime import datetime, timezone
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator

LeadSource = Literal["email", "form", "dm", "transcript"]
LeadIntent = Literal["SALES", "PARTNERSHIP", "SUPPORT", "SPAM", "UNKNOWN"]
LeadUrgency = Literal["HIGH", "MEDIUM", "LOW"]
LeadStatus = Literal["AUTO_QUALIFIED", "NEEDS_REVIEW", "APPROVED", "REJECTED"]

VALID_SOURCES = {"email", "form", "dm", "transcript"}
NULL_SENTINELS = {"", "n/a", "none", "null", "unknown", "-"}
TRACKED_MISSING_FIELDS = ("contact_name", "email", "company_name", "company_domain", "budget")


def iso_utc(dt: datetime) -> str:
    """ISO-8601 UTC with trailing Z (SQLite returns naive datetimes; treat them as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_nullable_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        value = str(value)
    stripped = value.strip()
    if stripped.lower() in NULL_SENTINELS:
        return None
    return stripped


def compute_missing_fields(data: dict[str, Any]) -> list[str]:
    return [field for field in TRACKED_MISSING_FIELDS if data.get(field) is None]


class ExtractedLead(BaseModel):
    contact_name: str | None = None
    email: str | None = None
    company_name: str | None = None
    company_domain: str | None = None
    intent: LeadIntent = "UNKNOWN"
    urgency: LeadUrgency = "LOW"
    budget: str | None = None
    summary: str
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_fields: list[str] = Field(default_factory=list)
    phone: str | None = None
    job_title: str | None = None

    @field_validator(
        "contact_name",
        "email",
        "company_name",
        "company_domain",
        "budget",
        "phone",
        "job_title",
        mode="before",
    )
    @classmethod
    def _clean_nullable_strings(cls, v: Any) -> str | None:
        return normalize_nullable_str(v)

    @field_validator("summary", mode="before")
    @classmethod
    def _clean_summary(cls, v: Any) -> str:
        if v is None or not str(v).strip():
            return "No summary provided."
        return str(v).strip()

    @field_validator("confidence_score", mode="before")
    @classmethod
    def _clamp_confidence(cls, v: Any) -> float:
        try:
            val = float(v)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(1.0, val))

    def recompute_missing_fields(self) -> "ExtractedLead":
        self.missing_fields = compute_missing_fields(self.model_dump())
        return self


class EnrichmentResult(BaseModel):
    domain_valid: bool = False
    is_free_email: bool = False
    website_live: bool = False
    website_status_code: int | None = None
    website_title: str | None = None
    enrichment_errors: list[str] = Field(default_factory=list)
    mx_records_found: bool = False


class IngestResponse(BaseModel):
    lead_id: str
    status: LeadStatus
    created_at: str
    extracted: ExtractedLead
    enrichment: EnrichmentResult
    routing_reason: str
    is_duplicate: bool | None = None


class StatsResponse(BaseModel):
    total: int
    auto_qualified: int
    needs_review: int
    approved: int
    rejected: int


class ReviewUpdateRequest(BaseModel):
    status: Literal["APPROVED", "REJECTED"]
    contact_name: str | None = None
    email: str | None = None
    company_name: str | None = None
    company_domain: str | None = None
    intent: LeadIntent | None = None
    urgency: LeadUrgency | None = None
    budget: str | None = None
    summary: str | None = None
    phone: str | None = None
    job_title: str | None = None

    @field_validator("status", "intent", "urgency", mode="before")
    @classmethod
    def _upper_enums(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().upper()
        return v
