import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from app.config import get_settings

ALLOWED_SCHEMES = {"http", "https"}
ALLOWED_PORTS = {80, 443}

HostResolver = Callable[[str, int], Awaitable[list[str]]]


def is_blocked_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def default_async_resolve(hostname: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in ips:
            ips.append(sockaddr[0])
    return ips


async def validate_url_ssrf(
    url: str,
    *,
    allow_private: bool | None = None,
    resolver: HostResolver | None = None,
) -> tuple[bool, str | None]:
    parsed = urlsplit((url or "").strip())
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        return False, f"SSRF-blocked: disallowed scheme '{scheme or 'none'}'"

    hostname = parsed.hostname
    if not hostname:
        return False, "SSRF-blocked: missing hostname"

    try:
        port = parsed.port
    except ValueError:
        return False, "SSRF-blocked: invalid port"
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if effective_port not in ALLOWED_PORTS:
        return False, f"SSRF-blocked: disallowed port {effective_port}"

    allow_priv = (
        get_settings().allow_private_targets if allow_private is None else allow_private
    )
    if allow_priv:
        return True, None

    # Treat host as IP literal only if ipaddress.ip_address parses it
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        if is_blocked_ip(hostname):
            return False, f"SSRF-blocked: private or reserved IP '{hostname}'"
        return True, None

    resolve_fn = resolver or default_async_resolve
    try:
        ips = await asyncio.wait_for(resolve_fn(hostname, effective_port), timeout=3.0)
    except asyncio.TimeoutError:
        return False, "Timeout: DNS resolution timed out during SSRF check"
    except socket.gaierror:
        return False, f"NXDOMAIN: could not resolve host '{hostname}'"
    except Exception as exc:
        return False, f"DNS error: {type(exc).__name__}"

    if not ips:
        return False, f"NXDOMAIN: no IP addresses returned for '{hostname}'"

    for ip_str in ips:
        if is_blocked_ip(ip_str):
            return False, f"SSRF-blocked: host '{hostname}' resolved to blocked IP '{ip_str}'"

    return True, None
