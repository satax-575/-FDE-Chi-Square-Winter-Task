import re
from app.utils.free_emails import is_free_email_domain
from app.utils.normalize import (
    digits_only,
    extract_email_domain,
    normalize_domain,
    normalize_for_containment,
)

_EMAIL_FIND_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_SPACED_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+\-]+)\s*(?:@|\[at\]|\(at\))\s*([A-Za-z0-9\-]+(?:\s*(?:\.|\[dot\]|\(dot\))\s*[A-Za-z0-9\-]+)+)\b",
    re.IGNORECASE,
)
_URL_FIND_RE = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'()]+", re.IGNORECASE)
_DOMAIN_FIND_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,15}\b", re.IGNORECASE)
_PHONE_FIND_RE = re.compile(r"(?:\+?\d[\d\s\-().]{6,}\d)")
_DATE_LIKE_RE = re.compile(
    r"^(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})$"
)


def pre_extract_fields(raw_text: str) -> dict[str, str | None]:
    # 1. Search original raw_text first so sentence punctuation never merges with email
    email_match = _EMAIL_FIND_RE.search(raw_text)
    if email_match:
        email: str | None = email_match.group(0).lower()
    else:
        spaced = _SPACED_EMAIL_RE.search(raw_text)
        if spaced:
            cand = normalize_for_containment(spaced.group(0))
            m2 = _EMAIL_FIND_RE.search(cand)
            email = m2.group(0) if m2 else None
        else:
            email = None

    # 2. Phone: reject date-like patterns (YYYY-MM-DD, DD/MM/YYYY, etc.)
    phone: str | None = None
    for pm in _PHONE_FIND_RE.finditer(raw_text):
        cand = pm.group(0).strip()
        if _DATE_LIKE_RE.match(cand):
            continue
        if 7 <= len(digits_only(cand)) <= 15:
            phone = cand
            break

    # 3. Company domain
    company_domain: str | None = None
    url_match = _URL_FIND_RE.search(raw_text)
    if url_match:
        cand = normalize_domain(url_match.group(0).rstrip(".,;:!)"))
        if cand and not is_free_email_domain(cand):
            company_domain = cand

    if company_domain is None and email:
        edom = extract_email_domain(email)
        if edom and not is_free_email_domain(edom):
            company_domain = edom

    if company_domain is None:
        for dm in _DOMAIN_FIND_RE.finditer(raw_text):
            cand = normalize_domain(dm.group(0))
            if cand and not is_free_email_domain(cand):
                company_domain = cand
                break

    return {
        "email": email,
        "phone": phone,
        "company_domain": company_domain,
    }
