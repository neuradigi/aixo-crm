"""SSRF-hardened HTTP client for outbound calls to user-supplied URLs.

First built for the chatbot API Request node (``tasks/chatbot-builder``
Step 9 / Decision §16 / Case H5); moved to ``shared/http`` so every
feature that calls a URL a user typed — the chatbot node, the workflow
``call_webhook`` step (``tasks/workflow-safety``) — goes through the
same gates instead of a raw ``httpx`` client.

Rules enforced BEFORE any request leaves the process:

  * **HTTPS only** at runtime; ``http://`` URLs are rejected at
    save-time by the node's validator + here as belt-and-braces.
  * **Only globally routable addresses** (:func:`is_disallowed_ip`).
    Every ``AF_INET`` / ``AF_INET6`` answer for the target host must
    be global unicast — an allowlist, so loopback, private, link-local,
    CGNAT (``100.64/10``, where some clouds keep metadata), unspecified
    and reserved ranges are all out. IPv4 hidden inside IPv6
    (mapped, NAT64, 6to4, Teredo) is unwrapped and checked too.
  * **The connection goes to the checked address.** The request is
    sent to the vetted IP with the original ``Host`` header and TLS SNI
    (so the certificate is still verified for the hostname); a second
    DNS answer can't swap in an internal address (DNS rebinding).
  * **Redirects are re-validated** — the httpx client is called
    with ``follow_redirects=False``; we walk each 3xx manually,
    re-running every gate on every hop, or return the 3xx as-is when
    the caller passes ``follow_redirects=False``.
  * **Response body streamed and capped** (1 MB default; 0 = not read).
  * **Timeouts** — connect 5s, read <= 30s, write 5s, plus an overall
    deadline per hop so a slow-drip server can't hold the worker.

Cases the raw ``httpx.AsyncClient`` would let through and we do not:
  ``https://169.254.169.254/`` (cloud metadata), ``https://localhost``,
  ``https://127.0.0.1``, ``https://10.0.0.5``, ``https://100.100.100.200``,
  ``https://[fd00::1]`` (IPv6 ULA), ``https://[::1]/``,
  ``https://[64:ff9b::7f00:1]`` (NAT64 → 127.0.0.1).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)


# --- Configuration --------------------------------------------------------

_ALLOWED_SCHEMES: frozenset[str] = frozenset({"https"})
_MAX_REDIRECTS = 3
_MAX_RESPONSE_BYTES = 1 * 1024 * 1024  # 1 MB
_CONNECT_TIMEOUT_SECONDS = 5.0
_MAX_READ_TIMEOUT_SECONDS = 30.0
_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")


class UnsafeUrl(ValueError):
    """Raised when a URL fails the pre-flight SSRF gate. Router
    translates this to 422."""


@dataclass(slots=True)
class SafeResponse:
    """What :func:`request` returns on success. Handler wraps this
    into the step_run's transcript."""

    status_code: int
    headers: dict[str, str]
    text: str
    json: Any = None
    truncated: bool = False
    final_url: str = ""


# --- SSRF pre-flight ------------------------------------------------------


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    """IPv4 addresses an IPv6 address carries: IPv4-mapped
    (``::ffff:a.b.c.d``), NAT64 (``64:ff9b::/96``), 6to4 (``2002::/16``)
    and Teredo (server + client)."""
    embedded: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        embedded.append(ip.ipv4_mapped)
    if ip in _NAT64_PREFIX:
        embedded.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip.sixtofour is not None:
        embedded.append(ip.sixtofour)
    if ip.teredo is not None:
        embedded.extend(ip.teredo)
    return embedded


def is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True unless ``ip`` is a globally routable unicast address (and,
    for IPv6, every IPv4 address embedded in it is too). An allowlist:
    any range Python doesn't consider global — loopback, private,
    link-local, CGNAT, unspecified, reserved, documentation — is out."""
    if not ip.is_global or ip.is_multicast:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        return any(is_disallowed_ip(v4) for v4 in _embedded_ipv4(ip))
    return False


def _resolve_and_gate(host: str, port: int) -> list[str]:
    """Resolve ``host`` to every IPv4/IPv6 address via ``getaddrinfo``
    and refuse the whole set if ANY resolved address is private.
    Returns the safe IP list for the caller's logging."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeUrl(f"could not resolve host {host!r}: {exc}") from exc

    resolved: list[str] = []
    for info in infos:
        raw_ip = info[4][0]
        # getaddrinfo may return scope-suffixed IPv6 addresses
        # ("fe80::1%eth0"); strip the scope for the ipaddress parser.
        clean = raw_ip.split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(clean)
        except ValueError:
            raise UnsafeUrl(f"unparseable address {raw_ip!r} for host {host!r}") from None
        if is_disallowed_ip(ip_obj):
            raise UnsafeUrl(f"host {host!r} resolves to private/reserved address {clean} — refused")
        resolved.append(clean)

    if not resolved:
        raise UnsafeUrl(f"host {host!r} resolved to no addresses")

    return resolved


def _validate_url(url: str) -> tuple[str, str, int]:
    """Parse + gate a URL. Returns ``(scheme, host, port)`` on
    success; raises :class:`UnsafeUrl` otherwise. Does NOT touch DNS
    — call :func:`_resolve_and_gate` right after."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UnsafeUrl(f"URL scheme {scheme!r} not allowed — HTTPS only (got {url!r})")
    host = parsed.hostname
    if not host:
        raise UnsafeUrl(f"URL missing host: {url!r}")

    # Reject raw-IP URLs pointing at private ranges even before DNS.
    # (Prevents "https://127.0.0.1/..." from being sent to
    # getaddrinfo which would return the same private IP.)
    try:
        maybe_ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if is_disallowed_ip(maybe_ip):
            raise UnsafeUrl(f"URL host is a private/reserved IP: {host}")

    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


# --- Request ---------------------------------------------------------------


def _pinned_target(url: str, host: str, port: int) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Gate ``host`` and point the request at the vetted address.

    Returns ``(url, extra_headers, extensions)``. For a hostname the URL
    is rewritten to its first vetted IP, with the original ``Host``
    header and TLS SNI so the certificate is still checked for the
    hostname. An IP-literal URL was already gated by
    :func:`_validate_url` and is sent unchanged."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return url, {}, {}
    vetted = _resolve_and_gate(host, port)
    host_header = host if port == 443 else f"{host}:{port}"
    pinned = str(httpx.URL(url).copy_with(host=vetted[0]))
    return pinned, {"Host": host_header}, {"sni_hostname": host}


async def _read_capped(resp: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    """Stream at most ``max_bytes`` of the body. ``(body, truncated)``."""
    if max_bytes <= 0:
        return b"", False
    body = bytearray()
    async for chunk in resp.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_bytes:
            return bytes(body[:max_bytes]), True
    return bytes(body), False


async def request(
    *,
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    content: str | bytes | None = None,
    timeout_seconds: float = 10.0,
    max_response_bytes: int = _MAX_RESPONSE_BYTES,
    follow_redirects: bool = True,
) -> SafeResponse:
    """Send one HTTP request under all SSRF + size + timeout gates.

    Send either ``json_body`` (serialised by httpx) or a raw
    ``content`` body, not both. ``max_response_bytes=0`` skips reading
    the body. ``follow_redirects=False`` returns a 3xx as the response
    instead of following it.

    Raises :class:`UnsafeUrl` on any pre-flight failure, and
    :class:`httpx.HTTPError` subclasses on transport failure (an
    exceeded overall deadline is :class:`httpx.TimeoutException`).
    Callers catch both.
    """
    if json_body is not None and content is not None:
        raise ValueError("pass json_body or content, not both")
    method_upper = (method or "GET").upper()
    if method_upper not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise UnsafeUrl(f"method {method_upper!r} not allowed")

    read_timeout = min(float(timeout_seconds), _MAX_READ_TIMEOUT_SECONDS)
    timeout = httpx.Timeout(
        connect=_CONNECT_TIMEOUT_SECONDS,
        read=read_timeout,
        write=_CONNECT_TIMEOUT_SECONDS,
        pool=_CONNECT_TIMEOUT_SECONDS,
    )

    # Whole-hop deadline on top of httpx's per-phase timeouts: a server
    # that drips one byte per read window can't hold the worker.
    hop_deadline = _CONNECT_TIMEOUT_SECONDS * 2 + read_timeout

    current_url = url
    async with httpx.AsyncClient(
        follow_redirects=False,
        timeout=timeout,
        max_redirects=0,
        limits=httpx.Limits(max_keepalive_connections=0),
    ) as client:
        for hop in range(_MAX_REDIRECTS + 1):
            _scheme, host, port = _validate_url(current_url)
            target_url, pin_headers, extensions = _pinned_target(current_url, host, port)

            logger.info(
                "safe_request method=%s url=%s hop=%s",
                method_upper,
                current_url,
                hop,
            )

            try:
                async with asyncio.timeout(hop_deadline):
                    async with client.stream(
                        method_upper,
                        target_url,
                        headers={**(headers or {}), **pin_headers},
                        json=json_body,
                        content=content,
                        extensions=extensions,
                    ) as resp:
                        location = resp.headers.get("location")
                        is_redirect = 300 <= resp.status_code < 400 and location
                        if is_redirect and follow_redirects:
                            if hop >= _MAX_REDIRECTS:
                                raise UnsafeUrl(f"redirect chain exceeded {_MAX_REDIRECTS} hops")
                            # Resolve a relative Location against the
                            # hostname URL (not the pinned IP). The
                            # method is kept — matches Meta's API
                            # behaviour + is easier to reason about.
                            current_url = str(httpx.URL(current_url).join(location))
                            continue
                        body_bytes, truncated = await _read_capped(resp, max_response_bytes)
                        encoding = resp.encoding
                        status_code = resp.status_code
                        response_headers = dict(resp.headers.items())
            except TimeoutError as exc:
                raise httpx.TimeoutException(
                    f"no complete response within {hop_deadline:.0f}s"
                ) from exc

            text = body_bytes.decode(encoding or "utf-8", errors="replace")
            json_data: Any = None
            content_type = (response_headers.get("content-type") or "").split(";")[0].strip()
            if content_type in {"application/json", "text/json"} and not truncated:
                try:
                    import json as _json

                    json_data = _json.loads(text)
                except (ValueError, TypeError):
                    json_data = None

            return SafeResponse(
                status_code=status_code,
                headers=response_headers,
                text=text,
                json=json_data,
                truncated=truncated,
                final_url=str(current_url),
            )

    raise UnsafeUrl("redirect walk exhausted without a terminal response")


__all__ = [
    "SafeResponse",
    "UnsafeUrl",
    "is_disallowed_ip",
    "request",
]
