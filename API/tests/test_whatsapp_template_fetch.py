"""templates-page-refresh Step 7 — the bounded Meta template reader
(``integrations.whatsapp.templates.fetch_waba_templates``).

Pure: a fake httpx client serves the pages; no DB, no network.
"""

from __future__ import annotations

import httpx
import pytest

from src.app.core.integrations.whatsapp import templates as wa_templates
from src.app.core.integrations.whatsapp.exceptions import MetaUnavailable

pytestmark = pytest.mark.asyncio

_GRAPH_NEXT = "https://graph.facebook.com/v19.0/waba/message_templates?after=CURSOR"


def _factory(pages: list[httpx.Response], calls: list[str]):
    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

        async def get(self, url, headers=None):
            calls.append(url)
            return pages[min(len(calls), len(pages)) - 1]

    return lambda: _Client()


async def _fetch(pages: list[httpx.Response], calls: list[str] | None = None):
    return await wa_templates.fetch_waba_templates(
        waba_id="waba",
        access_token="token",
        api_version="v19.0",
        http_client_factory=_factory(pages, calls if calls is not None else []),
    )


async def test_reads_every_page_and_asks_for_quality():
    calls: list[str] = []
    pages = [
        httpx.Response(200, json={"data": [{"id": "1"}], "paging": {"next": _GRAPH_NEXT}}),
        httpx.Response(200, json={"data": [{"id": "2"}]}),
    ]
    rows = await _fetch(pages, calls)

    assert [r["id"] for r in rows] == ["1", "2"]
    assert "quality_score" in calls[0] and "rejected_reason" in calls[0]


async def test_refuses_a_cursor_on_another_host():
    calls: list[str] = []
    pages = [
        httpx.Response(
            200,
            json={"data": [{"id": "1"}], "paging": {"next": "https://evil.example/steal?x=1"}},
        )
    ]
    with pytest.raises(MetaUnavailable):
        await _fetch(pages, calls)
    assert all("evil.example" not in url for url in calls)


async def test_stops_after_the_page_cap(monkeypatch):
    monkeypatch.setattr(wa_templates, "_MAX_TEMPLATE_PAGES", 3)
    calls: list[str] = []
    endless = [httpx.Response(200, json={"data": [], "paging": {"next": _GRAPH_NEXT}})]
    with pytest.raises(MetaUnavailable):
        await _fetch(endless, calls)
    assert len(calls) == 3


async def test_http_error_is_meta_unavailable():
    with pytest.raises(MetaUnavailable):
        await _fetch([httpx.Response(500, json={"error": {"message": "internal"}})])


async def test_non_json_body_is_meta_unavailable():
    with pytest.raises(MetaUnavailable):
        await _fetch([httpx.Response(200, text="<html>gateway</html>")])


async def test_deadline_is_meta_unavailable(monkeypatch):
    monkeypatch.setattr(wa_templates, "_FETCH_DEADLINE_SECONDS", 0)
    with pytest.raises(MetaUnavailable):
        await _fetch([httpx.Response(200, json={"data": []})])
