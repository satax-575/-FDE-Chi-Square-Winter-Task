import asyncio
from dataclasses import dataclass, field
import ssl
import time
from typing import Any, Protocol
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx

from app.schemas.lead import EnrichmentResult, ExtractedLead
from app.utils.free_emails import is_free_email_domain
from app.utils.normalize import extract_email_domain, normalize_domain
from app.utils.redact import redact_secrets
from app.utils.ssrf import HostResolver, validate_url_ssrf

DNS_LIFETIME_S = 3.0
HTTP_PER_ATTEMPT_TIMEOUT_S = 5.0
ENRICHMENT_OVERALL_CEILING_S = 8.0
MAX_REDIRECTS = 3
MAX_HTML_BYTES = 64 * 1024
MAX_TITLE_CHARS = 200
USER_AGENT = "LeadTriageBot/1.0"


def is_website_live_status(status_code: int | None) -> bool:
    if status_code is None:
        return False
    return (200 <= status_code < 400) or status_code in {401, 403, 429}


def _decode_bytes(raw: bytes, encoding: str | None) -> str:
    enc = encoding or "utf-8"
    try:
        return raw.decode(enc, errors="ignore")
    except LookupError:
        return raw.decode("utf-8", errors="ignore")


class DnsClient(Protocol):
    async def check_domain(self, domain: str) -> tuple[bool, bool, list[str]]: ...


class LiveDnsClient:
    def __init__(self, resolver: Any | None = None) -> None:
        self._resolver = resolver

    def _get_resolver(self) -> Any:
        if self._resolver is not None:
            return self._resolver
        r = dns.asyncresolver.Resolver()
        r.lifetime = DNS_LIFETIME_S
        return r

    async def check_domain(self, domain: str) -> tuple[bool, bool, list[str]]:
        resolver = self._get_resolver()
        errors: list[str] = []
        try:
            mx_ans = await resolver.resolve(domain, "MX")
            if len(mx_ans) > 0:
                return True, True, []
        except dns.resolver.NXDOMAIN:
            return False, False, [f"NXDOMAIN: domain '{domain}' does not exist"]
        except dns.resolver.NoAnswer:
            errors.append(f"NoAnswer: no MX records for '{domain}'")
        except dns.exception.Timeout:
            return False, False, [f"Timeout: DNS MX lookup timed out for '{domain}'"]
        except Exception as exc:
            errors.append(f"DNS error: {type(exc).__name__} on MX for '{domain}'")

        for rtype in ("A", "AAAA"):
            try:
                ans = await resolver.resolve(domain, rtype)
                if len(ans) > 0:
                    return True, False, errors
            except dns.resolver.NXDOMAIN:
                return False, False, [f"NXDOMAIN: domain '{domain}' does not exist"]
            except dns.resolver.NoAnswer:
                continue
            except dns.exception.Timeout:
                errors.append(f"Timeout: DNS {rtype} lookup timed out for '{domain}'")
                return False, False, errors
            except Exception as exc:
                errors.append(f"DNS error: {type(exc).__name__} on {rtype} for '{domain}'")
        return False, False, errors or [f"NoAnswer: no MX/A/AAAA records for '{domain}'"]


def extract_html_title(html_text: str) -> str | None:
    if not html_text:
        return None
    soup = BeautifulSoup(html_text, "html.parser")
    if soup.title and soup.title.string:
        cleaned = " ".join(soup.title.string.split()).strip()
        if cleaned:
            return cleaned[:MAX_TITLE_CHARS]
    return None


class WebsiteClient(Protocol):
    async def check_website(self, domain: str) -> tuple[bool, int | None, str | None, list[str]]: ...


class LiveWebsiteClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        ssrf_resolver: HostResolver | None = None,
        allow_private: bool | None = None,
    ) -> None:
        self._http_client = http_client
        self._ssrf_resolver = ssrf_resolver
        self._allow_private = allow_private

    async def _fetch_with_manual_redirects(
        self, client: httpx.AsyncClient, start_url: str
    ) -> tuple[int | None, str | None, list[str]]:
        current_url = start_url
        for _hop in range(MAX_REDIRECTS + 1):
            ok, ssrf_err = await validate_url_ssrf(
                current_url,
                allow_private=self._allow_private,
                resolver=self._ssrf_resolver,
            )
            if not ok:
                return None, None, [ssrf_err or "SSRF-blocked"]

            try:
                async with client.stream(
                    "GET",
                    current_url,
                    headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.8"},
                    follow_redirects=False,
                    timeout=HTTP_PER_ATTEMPT_TIMEOUT_S,
                ) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        loc = resp.headers.get("location")
                        if loc and _hop < MAX_REDIRECTS:
                            current_url = urljoin(current_url, loc)
                            continue
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        remaining = MAX_HTML_BYTES - len(buf)
                        if remaining <= 0:
                            break
                        buf.extend(chunk[:remaining])
                    decoded = _decode_bytes(bytes(buf), resp.encoding)
                    title = extract_html_title(decoded)
                    return resp.status_code, title, []
            except httpx.TimeoutException:
                return None, None, [f"Timeout: HTTP request to '{current_url}' exceeded {HTTP_PER_ATTEMPT_TIMEOUT_S:.0f}s"]
            except (ssl.SSLError, httpx.ConnectError) as exc:
                msg = str(exc).lower()
                if isinstance(exc, ssl.SSLError) or "ssl" in msg or "tls" in msg or "certificate" in msg:
                    return None, None, [f"TLS: certificate/handshake error for '{current_url}'"]
                return None, None, [redact_secrets(f"HTTP error: connection failed for '{current_url}'")]
            except Exception as exc:
                return None, None, [redact_secrets(f"HTTP error: {type(exc).__name__} for '{current_url}'")]
        return None, None, [f"HTTP error: too many redirects for '{start_url}'"]

    async def check_website(self, domain: str) -> tuple[bool, int | None, str | None, list[str]]:
        candidates = [f"https://{domain}", f"http://{domain}", f"https://www.{domain}"]
        errors: list[str] = []

        async def _run(client: httpx.AsyncClient):
            for url in candidates:
                status, title, errs = await self._fetch_with_manual_redirects(client, url)
                if errs:
                    errors.extend(errs)
                    if any("SSRF-blocked" in e for e in errs):
                        return False, None, None, errors
                    continue
                live = is_website_live_status(status)
                if not live and status is not None:
                    errors.append(f"HTTP error: site returned HTTP {status}")
                return live, status, title, errors
            return False, None, None, errors

        if self._http_client is not None:
            return await _run(self._http_client)
        async with httpx.AsyncClient() as client:
            return await _run(client)


@dataclass
class EnrichmentOutcome:
    enrichment: EnrichmentResult
    trace_status: str
    trace_payload: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0


async def enrich_lead(
    extracted: ExtractedLead,
    *,
    dns_client: DnsClient | None = None,
    website_client: WebsiteClient | None = None,
    domain_cache: dict[str, EnrichmentResult] | None = None,
    dns_timeout_s: float = DNS_LIFETIME_S,
    website_timeout_s: float = ENRICHMENT_OVERALL_CEILING_S,
) -> EnrichmentOutcome:
    start = time.monotonic()
    email_dom = extract_email_domain(extracted.email)
    is_free = is_free_email_domain(email_dom)

    company_dom = normalize_domain(extracted.company_domain)
    if is_free_email_domain(company_dom):
        company_dom = None
        extracted.company_domain = None
        extracted.recompute_missing_fields()

    if company_dom is None and email_dom and not is_free:
        company_dom = email_dom
        extracted.company_domain = company_dom
        extracted.recompute_missing_fields()

    dns_target = email_dom or company_dom
    web_target = company_dom

    if not dns_target and not web_target:
        return EnrichmentOutcome(
            enrichment=EnrichmentResult(is_free_email=is_free),
            trace_status="OK",
            trace_payload={"skipped": True, "reason": "No email or company domain to enrich"},
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    cache_key = f"{dns_target or ''}|{web_target or ''}"
    if domain_cache is not None and cache_key in domain_cache:
        cached = domain_cache[cache_key].model_copy(deep=True)
        cached.is_free_email = is_free
        return EnrichmentOutcome(
            enrichment=cached,
            trace_status="OK",
            trace_payload={"dns_target": dns_target, "web_target": web_target, "reused": True},
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    dns_impl = dns_client or LiveDnsClient()
    web_impl = website_client or LiveWebsiteClient()

    async def _run_dns() -> tuple[bool, bool, list[str]]:
        if not dns_target:
            return False, False, []
        try:
            return await asyncio.wait_for(dns_impl.check_domain(dns_target), timeout=dns_timeout_s)
        except asyncio.TimeoutError:
            return False, False, [f"Timeout: DNS lookup exceeded {dns_timeout_s:.0f}s for '{dns_target}'"]

    async def _run_web() -> tuple[bool, int | None, str | None, list[str]]:
        if not web_target:
            return False, None, None, []
        try:
            return await asyncio.wait_for(web_impl.check_website(web_target), timeout=website_timeout_s)
        except asyncio.TimeoutError:
            return False, None, None, [f"Timeout: website check exceeded {website_timeout_s:.0f}s for '{web_target}'"]

    dns_task = asyncio.create_task(_run_dns())
    web_task = asyncio.create_task(_run_web())
    (domain_valid, mx_found, dns_errs), (website_live, status_code, title, web_errs) = await asyncio.gather(
        dns_task, web_task
    )

    errors = [*dns_errs, *web_errs]
    result = EnrichmentResult(
        domain_valid=domain_valid,
        is_free_email=is_free,
        website_live=website_live,
        website_status_code=status_code,
        website_title=title,
        enrichment_errors=errors,
        mx_records_found=mx_found,
    )
    if domain_cache is not None:
        domain_cache[cache_key] = result.model_copy(deep=True)

    trace_status = "WARN" if errors else "OK"
    return EnrichmentOutcome(
        enrichment=result,
        trace_status=trace_status,
        trace_payload={
            "dns_target": dns_target,
            "web_target": web_target,
            "reused": False,
            "domain_valid": domain_valid,
            "mx_records_found": mx_found,
            "website_live": website_live,
            "website_status_code": status_code,
            "enrichment_errors": errors,
        },
        duration_ms=int((time.monotonic() - start) * 1000),
    )
