import pytest
from app.utils.ssrf import is_blocked_ip, validate_url_ssrf


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "0.0.0.0",
    ],
)
def test_private_and_mapped_ips_blocked(ip):
    assert is_blocked_ip(ip) is True


def test_public_ip_allowed():
    assert is_blocked_ip("93.184.216.34") is False


async def test_ssrf_hostname_and_literal_ip_resolution():
    async def public_resolver(host: str, port: int):
        return ["93.184.216.34"]

    async def private_resolver(host: str, port: int):
        return ["169.254.169.254"]

    ok, err = await validate_url_ssrf("https://example.com", allow_private=False, resolver=public_resolver)
    assert ok is True and err is None

    ok, err = await validate_url_ssrf("https://evil.example.com", allow_private=False, resolver=private_resolver)
    assert ok is False and "SSRF-blocked" in (err or "")

    ok, err = await validate_url_ssrf("http://127.0.0.1/", allow_private=False)
    assert ok is False and "SSRF-blocked" in (err or "")

    ok, err = await validate_url_ssrf("http://93.184.216.34/", allow_private=False)
    assert ok is True and err is None

    ok, err = await validate_url_ssrf("file:///etc/passwd", allow_private=False)
    assert not ok and "SSRF-blocked" in (err or "")

    ok, err = await validate_url_ssrf("http://example.com:8080/", allow_private=False)
    assert not ok and "disallowed port" in (err or "")
