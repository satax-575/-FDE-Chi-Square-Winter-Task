import re
from urllib.parse import urlsplit

_AT_OBFUSCATION_RE = re.compile(r"\s*(?:\[at\]|\(at\))\s*", re.IGNORECASE)
_DOT_OBFUSCATION_RE = re.compile(r"\s*(?:\[dot\]|\(dot\))\s*", re.IGNORECASE)
_AROUND_AT_DOT_WS_RE = re.compile(r"\s*([@.])\s*")
_EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_DOMAIN_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?$")


def normalize_for_containment(text: str) -> str:
    """Containment-only normalizer: preserves word boundaries while normalizing @ and . spacing."""
    s = text.lower()
    s = _AT_OBFUSCATION_RE.sub("@", s)
    s = _DOT_OBFUSCATION_RE.sub(".", s)
    s = _AROUND_AT_DOT_WS_RE.sub(r"\1", s)
    return s


def digits_only(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def is_valid_email_format(email: str | None) -> bool:
    if not email:
        return False
    return bool(_EMAIL_REGEX.match(email.strip()))


def has_valid_phone(phone: str | None) -> bool:
    return len(digits_only(phone or "")) >= 7


def extract_email_domain(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return normalize_domain(email.rsplit("@", 1)[1])


def normalize_domain(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip().lower()
    if not raw:
        return None
    if "://" in raw:
        parsed = urlsplit(raw)
        host = parsed.hostname or ""
    else:
        host = raw.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split(":", 1)[0]
    host = host.strip().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return None
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    labels = ascii_host.split(".")
    if len(labels) < 2 or any(not _DOMAIN_LABEL_RE.match(lbl) for lbl in labels):
        return None
    return ascii_host
