import os
import pytest
from app.pipeline.enrich import LiveDnsClient, LiveWebsiteClient
from app.pipeline.extract import GeminiProvider, extract_lead
from app.pipeline.limiter import InteractiveFirstRpmLimiter, ProviderCooldown


@pytest.mark.live
async def test_live_dns_and_http_example_com():
    valid, _mx, _errs = await LiveDnsClient().check_domain("example.com")
    assert valid is True
    live, status, title, _ = await LiveWebsiteClient().check_website("example.com")
    assert live is True and status == 200 and title is not None


@pytest.mark.live
async def test_live_gemini_extraction():
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        pytest.skip("GEMINI_API_KEY is empty")
    out = await extract_lead(
        "email",
        "Hi, I am Rohan from Acme Logistics (rohan@acmelogistics.io). Budget $8k, need automation next month.",
        provider=GeminiProvider(api_key=api_key),
        limiter=InteractiveFirstRpmLimiter(rpm=12),
        cooldown=ProviderCooldown(),
    )
    assert out.extraction_failed is False
    assert out.extracted.intent == "SALES"
