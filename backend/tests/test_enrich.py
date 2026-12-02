import asyncio
import ssl
import dns.resolver
import httpx
from app.pipeline.enrich import (
    LiveDnsClient,
    LiveWebsiteClient,
    enrich_lead,
    is_website_live_status,
)
from app.schemas.lead import EnrichmentResult, ExtractedLead
from app.utils.free_emails import is_free_email_domain
from tests.conftest import FakeDnsClient, FakeWebsiteClient


def test_free_email_removeprefix_not_lstrip():
    assert is_free_email_domain("wmail.com") is False
    assert is_free_email_domain("wgmx.net") is False
    assert is_free_email_domain("www.gmail.com") is True


def test_website_live_404_vs_403_and_429():
    assert is_website_live_status(200) is True
    assert is_website_live_status(301) is True
    assert is_website_live_status(401) is True
    assert is_website_live_status(403) is True
    assert is_website_live_status(429) is True
    assert is_website_live_status(404) is False
    assert is_website_live_status(502) is False


async def test_gmail_never_probed_as_company_domain():
    ext = ExtractedLead(
        email="doc.rahul99@gmail.com",
        company_domain="gmail.com",
        intent="SALES",
        urgency="MEDIUM",
        summary="Clinic AI inquiry",
        confidence_score=0.85,
    )
    dns_client = FakeDnsClient(valid=True, mx=True)
    web_client = FakeWebsiteClient(live=True, status_code=200)
    out = await enrich_lead(ext, dns_client=dns_client, website_client=web_client)
    assert out.enrichment.is_free_email is True
    assert ext.company_domain is None
    assert web_client.calls == 0
    assert out.enrichment.website_live is False


async def test_per_batch_domain_cache_reuses_lookup():
    cache: dict[str, EnrichmentResult] = {}
    dns_client = FakeDnsClient(valid=True, mx=True)
    web_client = FakeWebsiteClient(live=True, status_code=200, title="Acme")
    ext1 = ExtractedLead(email="a@acme.io", intent="SALES", urgency="HIGH", summary="1", confidence_score=0.9)
    ext2 = ExtractedLead(email="b@acme.io", intent="SALES", urgency="HIGH", summary="2", confidence_score=0.9)

    out1 = await enrich_lead(ext1, dns_client=dns_client, website_client=web_client, domain_cache=cache)
    out2 = await enrich_lead(ext2, dns_client=dns_client, website_client=web_client, domain_cache=cache)
    assert out1.trace_payload["reused"] is False
    assert out2.trace_payload["reused"] is True
    assert dns_client.calls == 1
    assert web_client.calls == 1


async def test_website_timeout_preserves_fast_dns_result():
    class SlowWebClient:
        async def check_website(self, domain: str):
            await asyncio.sleep(30)
            return True, 200, "Never", []

    ext = ExtractedLead(email="a@acme.io", intent="SALES", urgency="HIGH", summary="x", confidence_score=0.9)
    out = await enrich_lead(
        ext,
        dns_client=FakeDnsClient(valid=True, mx=True),
        website_client=SlowWebClient(),
        website_timeout_s=0.05,
    )
    assert out.enrichment.domain_valid is True
    assert out.enrichment.mx_records_found is True
    assert out.enrichment.website_live is False
    assert any("Timeout" in e for e in out.enrichment.enrichment_errors)


async def test_live_dns_client_with_fake_resolver():
    class FakeResolver:
        async def resolve(self, domain: str, rtype: str):
            if domain == "mx-ok.example" and rtype == "MX":
                return ["10 mail.mx-ok.example."]
            if domain == "a-only.example" and rtype == "MX":
                raise dns.resolver.NoAnswer()
            if domain == "a-only.example" and rtype == "A":
                return ["93.184.216.34"]
            raise dns.resolver.NXDOMAIN()

    client = LiveDnsClient(resolver=FakeResolver())
    valid, mx, errs = await client.check_domain("mx-ok.example")
    assert valid is True and mx is True and errs == []

    valid2, mx2, _ = await client.check_domain("a-only.example")
    assert valid2 is True and mx2 is False

    valid3, mx3, errs3 = await client.check_domain("dead.example")
    assert valid3 is False and mx3 is False and any("NXDOMAIN" in e for e in errs3)


async def test_live_website_client_mock_transport_scenarios():
    async def public_resolver(host: str, port: int):
        if host == "internal.evil":
            return ["169.254.169.254"]
        return ["93.184.216.34"]

    def handler(req: httpx.Request) -> httpx.Response:
        host = (req.url.host or "").removeprefix("www.")
        if host == "redir.example":
            return httpx.Response(302, headers={"location": "http://internal.evil/secret"})
        if host == "notfound.example":
            return httpx.Response(404, text="<title>Missing</title>")
        if host == "waf.example":
            return httpx.Response(403, text="<title>Protected</title>")
        if host == "big.example":
            body = ("<title>Acme Corp</title>" + ("A" * 100_000)).encode("utf-8")
            return httpx.Response(200, content=body, headers={"content-type": "text/html; charset=bogus-charset"})
        if host == "tls.example":
            raise ssl.SSLError("certificate verify failed")
        if host == "slow.example":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(200, text="<html><head><title>OK</title></head></html>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        wc = LiveWebsiteClient(http_client=hc, ssrf_resolver=public_resolver, allow_private=False)

        live, code, _, errs = await wc.check_website("redir.example")
        assert live is False and code is None and any("SSRF-blocked" in e for e in errs)

        live, code, _, _ = await wc.check_website("notfound.example")
        assert live is False and code == 404

        live, code, title, _ = await wc.check_website("waf.example")
        assert live is True and code == 403 and title == "Protected"

        live, code, title, errs = await wc.check_website("big.example")
        assert live is True and code == 200 and title == "Acme Corp" and errs == []

        live, _, _, errs = await wc.check_website("tls.example")
        assert live is False and any("TLS:" in e for e in errs)

        live, _, _, errs = await wc.check_website("slow.example")
        assert live is False and any("Timeout:" in e for e in errs)


async def test_ssrf_regression_public_vs_private_enrich_lead():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><head><title>FreightPulse</title></head></html>")

    async def pub_res(host: str, port: int):
        return ["93.184.216.34"]

    async def priv_res(host: str, port: int):
        return ["127.0.0.1"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
        ext_pub = ExtractedLead(company_domain="freightpulse.example", intent="SALES", urgency="HIGH", summary="s", confidence_score=0.9)
        out_pub = await enrich_lead(
            ext_pub,
            dns_client=FakeDnsClient(valid=True, mx=True),
            website_client=LiveWebsiteClient(http_client=hc, ssrf_resolver=pub_res, allow_private=False),
        )
        assert out_pub.enrichment.website_live is True
        assert out_pub.enrichment.website_status_code == 200
        assert out_pub.enrichment.website_title == "FreightPulse"
        assert not any("SSRF-blocked" in e for e in out_pub.enrichment.enrichment_errors)

        ext_priv = ExtractedLead(company_domain="internal.example", intent="SALES", urgency="HIGH", summary="s", confidence_score=0.9)
        out_priv = await enrich_lead(
            ext_priv,
            dns_client=FakeDnsClient(valid=True, mx=True),
            website_client=LiveWebsiteClient(http_client=hc, ssrf_resolver=priv_res, allow_private=False),
        )
        assert out_priv.enrichment.website_live is False
        assert any("SSRF-blocked" in e for e in out_priv.enrichment.enrichment_errors)
