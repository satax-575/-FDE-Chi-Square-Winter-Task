from app.schemas.lead import EnrichmentResult, ExtractedLead, LeadStatus
from app.utils.normalize import (
    extract_email_domain,
    has_valid_phone,
    is_valid_email_format,
    normalize_domain,
    normalize_for_containment,
)


def _enrichment_summary(enrichment: EnrichmentResult, email_dom: str | None, company_dom: str | None) -> str:
    notes: list[str] = []
    errs = enrichment.enrichment_errors
    if any("NXDOMAIN" in e for e in errs):
        notes.append("domain does not exist (NXDOMAIN)")
    elif any("Timeout" in e for e in errs):
        notes.append("DNS/HTTP timeout")
    if any("SSRF-blocked" in e for e in errs):
        notes.append("SSRF-blocked")
    if enrichment.website_live:
        notes.append(f"live website (HTTP {enrichment.website_status_code})")
    elif enrichment.website_status_code is not None:
        notes.append(f"site returned HTTP {enrichment.website_status_code}")
    elif company_dom:
        notes.append("site unreachable")

    if enrichment.domain_valid and not enrichment.is_free_email:
        notes.append("verified business domain")
    elif enrichment.is_free_email:
        notes.append("free email provider")

    if email_dom and company_dom and email_dom != company_dom:
        notes.append(f"email domain ({email_dom}) differs from company_domain ({company_dom})")

    return "; ".join(notes) if notes else "no enrichment signals"


def route_lead(
    extracted: ExtractedLead,
    enrichment: EnrichmentResult,
    raw_text: str,
    *,
    extraction_failed: bool = False,
    injection_flagged: bool = False,
) -> tuple[LeadStatus, str]:
    """Pure deterministic 7-step triage router (never delegated to the LLM)."""
    email_dom = extract_email_domain(extracted.email)
    company_dom = normalize_domain(extracted.company_domain)
    enrich_note = _enrichment_summary(enrichment, email_dom, company_dom)

    # Valid email: regex-valid AND present in raw_text (containment-normalized)
    valid_email = bool(
        extracted.email
        and is_valid_email_format(extracted.email)
        and normalize_for_containment(extracted.email) in normalize_for_containment(raw_text)
    )
    valid_phone = has_valid_phone(extracted.phone)
    has_contact = valid_email or valid_phone

    # Rule 1: extraction_failed -> NEEDS_REVIEW (prevents fallback entity from hitting REJECTED)
    if extraction_failed:
        return (
            "NEEDS_REVIEW",
            f"Rule 1 (NEEDS_REVIEW): LLM extraction failed or timed out; safe fallback preserved ({enrich_note}).",
        )

    # Rule 2: SPAM -> REJECTED
    if extracted.intent == "SPAM":
        return (
            "REJECTED",
            f"Rule 2 (REJECTED): intent classified as SPAM ({enrich_note}).",
        )

    # Rule 3: UNKNOWN with no email and no phone -> REJECTED
    if extracted.intent == "UNKNOWN" and not has_contact:
        return (
            "REJECTED",
            f"Rule 3 (REJECTED): intent is UNKNOWN with no valid email or phone ({enrich_note}).",
        )

    # Rule 4: UNKNOWN with confidence < 0.3 and no actionable business request (gibberish) -> REJECTED
    if extracted.intent == "UNKNOWN" and extracted.confidence_score < 0.3 and not extracted.company_name and not extracted.budget:
        return (
            "REJECTED",
            f"Rule 4 (REJECTED): intent is UNKNOWN with low confidence ({extracted.confidence_score:.2f} < 0.30) and no actionable request ({enrich_note}).",
        )

    # Rule 5: injection_flagged -> NEEDS_REVIEW
    if injection_flagged:
        return (
            "NEEDS_REVIEW",
            f"Rule 5 (NEEDS_REVIEW): prompt-injection pattern detected in input; held for human review ({enrich_note}).",
        )

    # Rule 6: AUTO_QUALIFIED
    if (
        extracted.intent in {"SALES", "PARTNERSHIP"}
        and extracted.confidence_score >= 0.75
        and has_contact
        and ((enrichment.domain_valid and not enrichment.is_free_email) or enrichment.website_live)
    ):
        return (
            "AUTO_QUALIFIED",
            f"Rule 6 (AUTO_QUALIFIED): {extracted.intent} intent, confidence {extracted.confidence_score:.2f} >= 0.75, contact verified ({enrich_note}).",
        )

    # Rule 7: Default catch-all (SUPPORT is never REJECTED; UNKNOWN with contact, free email w/o site, low conf, failed enrich)
    reasons: list[str] = []
    if extracted.intent == "SUPPORT":
        reasons.append("SUPPORT inquiry requires human routing")
    elif extracted.intent == "UNKNOWN":
        reasons.append("UNKNOWN intent with contact info present")
    if extracted.confidence_score < 0.75:
        reasons.append(f"confidence {extracted.confidence_score:.2f} < 0.75")
    if not has_contact:
        reasons.append("missing valid contact info")
    if not ((enrichment.domain_valid and not enrichment.is_free_email) or enrichment.website_live):
        reasons.append("no verified non-free business email or live company website")

    detail = ", ".join(reasons) if reasons else "did not meet auto-qualification criteria"
    return (
        "NEEDS_REVIEW",
        f"Rule 7 (NEEDS_REVIEW): {detail} ({enrich_note}).",
    )
