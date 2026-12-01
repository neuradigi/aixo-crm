"""Hardened outbound client `shared.http.safe_request`
(`tasks/workflow-safety/` step 1)."""

from __future__ import annotations

import socket

import httpx
import pytest

from src.app.shared.http import safe_request as module
from src.app.shared.http.safe_request import UnsafeUrl, request

_PUBLIC_IP = "93.184.216.34"


def _resolve_to(monkeypatch, *answers: str) -> None:
    """Every getaddrinfo call returns the next answer (the last one repeats)."""
    queue = list(answers)

    def _fake(*_a, **_kw):
        ip = queue.pop(0) if len(queue) > 1 else queue[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    monkeypatch.setattr(module.socket, "getaddrinfo", _fake)


def _transport(monkeypatch, handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def _record(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(_record), **kw),
    )
    return seen


@pytest.mark.asyncio
async def test_connects_to_the_vetted_address_with_host_and_sni(monkeypatch):
    _resolve_to(monkeypatch, _PUBLIC_IP, "10.0.0.5")
    seen = _transport(monkeypatch, lambda req: httpx.Response(200, text="ok"))

    resp = await request(method="GET", url="https://api.example.com/v1/x")

    assert resp.status_code == 200
    assert str(seen[0].url) == f"https://{_PUBLIC_IP}/v1/x"
    assert seen[0].headers["host"] == "api.example.com"
    assert seen[0].extensions["sni_hostname"] == "api.example.com"


@pytest.mark.asyncio
async def test_followed_redirect_to_a_private_address_is_refused(monkeypatch):
    _resolve_to(monkeypatch, _PUBLIC_IP)
    seen = _transport(
        monkeypatch,
        lambda req: httpx.Response(302, headers={"location": "https://169.254.169.254/"}),
    )

    with pytest.raises(UnsafeUrl):
        await request(method="GET", url="https://api.example.com/start")

    assert len(seen) == 1


@pytest.mark.asyncio
async def test_relative_redirect_resolves_against_the_hostname(monkeypatch):
    _resolve_to(monkeypatch, _PUBLIC_IP)

    def _handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/start":
            return httpx.Response(302, headers={"location": "/next"})
        return httpx.Response(200, text="done")

    seen = _transport(monkeypatch, _handler)

    resp = await request(method="GET", url="https://api.example.com/start")

    assert resp.text == "done"
    assert resp.final_url == "https://api.example.com/next"
    assert seen[1].headers["host"] == "api.example.com"


@pytest.mark.asyncio
async def test_redirect_is_returned_when_not_following(monkeypatch):
    _resolve_to(monkeypatch, _PUBLIC_IP)
    seen = _transport(
        monkeypatch,
        lambda req: httpx.Response(302, headers={"location": "https://elsewhere.example/"}),
    )

    resp = await request(method="POST", url="https://api.example.com/hook", follow_redirects=False)

    assert resp.status_code == 302
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_body_is_capped_and_can_be_skipped(monkeypatch):
    _resolve_to(monkeypatch, _PUBLIC_IP)
    _transport(monkeypatch, lambda req: httpx.Response(200, content=b"x" * 5000))

    capped = await request(method="GET", url="https://api.example.com/", max_response_bytes=1000)
    skipped = await request(method="GET", url="https://api.example.com/", max_response_bytes=0)

    assert capped.truncated is True
    assert len(capped.text) == 1000
    assert skipped.text == ""


@pytest.mark.asyncio
async def test_json_and_content_are_mutually_exclusive():
    with pytest.raises(ValueError):
        await request(method="POST", url="https://api.example.com/", json_body={}, content="x")
