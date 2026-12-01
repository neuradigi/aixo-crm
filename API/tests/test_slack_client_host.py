"""Slack incoming-webhook client only talks to Slack
(`tasks/workflow-safety/` step 1)."""

from __future__ import annotations

import httpx
import pytest

from src.app.core.integrations.slack import client as slack_client
from src.app.core.integrations.slack.client import SlackError, post_message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/hook",
        "https://10.0.0.5/hook",
        "https://hooks.slack.com.evil.example/services/x",
        "https://hooks.slack.com@evil.example/services/x",
    ],
)
async def test_non_slack_hosts_are_refused(url):
    with pytest.raises(SlackError):
        await post_message(url, "hello")


@pytest.mark.asyncio
async def test_slack_host_is_posted(monkeypatch):
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text="ok")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(_handler), **kw),
    )

    await post_message("https://hooks.slack.com/services/T0/B0/xyz", "hello")

    assert seen == ["https://hooks.slack.com/services/T0/B0/xyz"]
    assert slack_client._SLACK_WEBHOOK_HOST == "hooks.slack.com"
