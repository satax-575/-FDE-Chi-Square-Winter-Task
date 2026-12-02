FREE_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "yahoo.co.in",
    "yahoo.co.uk",
    "ymail.com",
    "outlook.com",
    "hotmail.com",
    "hotmail.co.uk",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "aol.com",
    "proton.me",
    "protonmail.com",
    "pm.me",
    "zoho.com",
    "mail.com",
    "gmx.com",
    "gmx.net",
    "yandex.com",
    "yandex.ru",
    "rediffmail.com",
    "fastmail.com",
    "tutanota.com",
    "tuta.io",
})


def is_free_email_domain(domain: str | None) -> bool:
    if not domain:
        return False
    return domain.strip().lower().removeprefix("www.") in FREE_EMAIL_DOMAINS
