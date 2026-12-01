import re
from app.config import get_settings

_SECRET_PATTERNS = [
    re.compile(r"""postgres(?:ql)?(?:\+\w+)?://[^\s"']+""", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"gsk_[0-9A-Za-z_\-]{20,}"),
]


def redact_secrets(text: str | None) -> str:
    if not text:
        return ""
    cleaned = str(text)
    settings = get_settings()
    for secret in (settings.gemini_api_key, settings.groq_api_key, settings.database_url):
        if secret and len(secret) >= 8:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned
