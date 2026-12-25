"""Unit tests for KeenableClient (search, fetch, status, retries, failover)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from astrbot_plugin_keenable_search.keenable.client import (
    KeenableApiError,
    KeenableClient,
)
from astrbot_plugin_keenable_search.keenable.config import KeenableConfig


class _FakeResponse:
    def __init__(
        self,
        status: int,
        payload: Any,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self._payload = payload
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self, content_type=None):
        if isinstance(self._payload, Exception):
            raise self._payload
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload

    async def text(self):
        return str(self._payload)


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: Any = None,
        timeout: Any = None,
        proxy: str | None = None,
    ):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "json": json,
                "proxy": proxy,
            }
        )
        if not self._responses:
            raise AssertionError("Unexpected extra HTTP request")
        return self._responses.pop(0)

    async def close(self) -> None:
        self.closed = True


def test_keyless_search_routes_to_public_with_title_header():
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "id": "srh_test",
                    "query": "AstrBot",
                    "mode": "pro",
                    "results": [
                        {
                            "id": "srh_test.1",
                            "title": "AstrBot",
                            "url": "https://astrbot.app",
                            "snippet": "Agentic chatbot platform",
                            "published_at": "2026-10-01T00:00:00Z",
                        }
                    ],
                },
                headers={"X-Request-Id": "req_1"},
            )
        ]
    )
    client = KeenableClient(
        KeenableConfig(app_title="My AstrBot", exclude_domains=["spam.example"]),
        session=session,
    )

    report = asyncio.run(
        client.search(
            "AstrBot",
            site="astrbot.app",
            published_after="7d",
            objective="Find official AstrBot docs.",
            exclude_domains=["ads.example", "spam.example"],
            umo="qq:group:123",
        )
    )

    assert report.keyless is True
    assert report.id == "srh_test"
    assert report.request_id == "req_1"
    assert len(report.results) == 1
    assert report.results[0].url == "https://astrbot.app"

    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.keenable.ai/v1/search/public"
    assert call["headers"]["X-Keenable-Title"] == "My AstrBot"
    assert "X-API-Key" not in call["headers"]
    assert call["headers"]["X-Keenable-Session-Id"].startswith("astrbot_")
    assert call["json"]["site"] == "astrbot.app"
    assert call["json"]["published_after"] == "7d"
    assert call["json"]["objective"] == "Find official AstrBot docs."
    assert call["json"]["exclude_domains"] == ["spam.example", "ads.example"]


def test_keyed_search_parses_usage_and_rotates_on_rate_limit():
    session = _FakeSession(
        [
            _FakeResponse(
                429,
                {
                    "error": "Rate limit exceeded",
                    "code": "rate_limit_per_second",
                    "message": "Too many requests",
                    "retryable": True,
                    "retry_after_seconds": 10,  # > MAX_RETRY_SLEEP_SECONDS so immediate failover
                },
            ),
            _FakeResponse(
                200,
                {
                    "id": "srh_ok",
                    "query": "rust async",
                    "mode": "realtime",
                    "results": [],
                    "usage": {
                        "sku": "search.realtime",
                        "amount": 1,
                        "credits": 1,
                        "paid": False,
                        "credits_remaining": 99500,
                        "cost": {"amount": 0.004, "currency": "usd"},
                        "balance": {"amount": 398.0, "currency": "usd"},
                    },
                },
            ),
        ]
    )
    client = KeenableClient(
        KeenableConfig(api_keys=["keen_a", "keen_b"], max_retries=1),
        session=session,
    )

    report = asyncio.run(client.search("rust async", mode="realtime"))

    assert report.keyless is False
    assert report.mode == "realtime"
    assert report.usage is not None
    assert report.usage.credits_remaining == 99500
    assert report.usage.balance_usd == 398.0
    assert len(session.calls) == 2
    assert session.calls[0]["headers"]["X-API-Key"] == "keen_a"
    assert session.calls[1]["headers"]["X-API-Key"] == "keen_b"
    assert session.calls[1]["url"] == "https://api.keenable.ai/v1/search"


def test_non_retryable_402_and_public_domain_requires_api_key():
    session_402 = _FakeSession(
        [
            _FakeResponse(
                402,
                {
                    "error": "Insufficient credits",
                    "code": "insufficient_credits",
                    "message": "Out of credits",
                    "retryable": False,
                },
            )
        ]
    )
    client_402 = KeenableClient(
        KeenableConfig(api_keys=["keen_empty"], max_retries=3),
        session=session_402,
    )
    with pytest.raises(KeenableApiError) as exc_info:
        asyncio.run(client_402.search("test"))
    assert exc_info.value.status == 402
    assert exc_info.value.code == "insufficient_credits"
    assert len(session_402.calls) == 1  # Never retried

    session_restricted = _FakeSession(
        [
            _FakeResponse(
                429,
                {
                    "error": "Restricted",
                    "code": "public_domain_requires_api_key",
                    "message": "Requires API key",
                },
            )
        ]
    )
    client_restricted = KeenableClient(
        KeenableConfig(max_retries=3),
        session=session_restricted,
    )
    with pytest.raises(KeenableApiError) as exc_info2:
        asyncio.run(client_restricted.search("site:restricted.example query"))
    assert exc_info2.value.code == "public_domain_requires_api_key"
    assert exc_info2.value.retryable is False
    assert len(session_restricted.calls) == 1


def test_fetch_batch_partial_and_fallback_url_cap():
    urls = [f"https://example.com/{i}" for i in range(15)]
    session = _FakeSession(
        [
            _FakeResponse(
                401,
                {"code": "invalid_api_key", "message": "Invalid key"},
            ),
            _FakeResponse(
                200,
                {
                    "id": "fch_1",
                    "status": "partial",
                    "results": [
                        {
                            "id": "fch_1.1",
                            "url": "https://example.com/0",
                            "status": "ok",
                            "title": "Page 0",
                            "content": "# Hello",
                            "truncated": False,
                            "total_chars": 7,
                            "stale": False,
                        },
                        {
                            "id": "fch_1.2",
                            "url": "https://example.com/1",
                            "status": "no_content",
                            "error": {
                                "status": 422,
                                "code": "target_paywalled",
                                "message": "Paywalled",
                                "retryable": False,
                            },
                        },
                    ],
                },
            ),
        ]
    )
    client = KeenableClient(
        KeenableConfig(api_keys=["keen_bad"], fallback_to_keyless=True),
        session=session,
    )

    report = asyncio.run(
        client.fetch(
            urls,
            prompt="Summarize",
            max_chars=2000,
            max_age_hours=0,
            links=10,
            images=3,
        )
    )

    assert report.keyless is True
    assert report.status == "partial"
    assert report.results[0].ok is True
    assert report.results[1].ok is False
    assert report.results[1].error_code == "target_paywalled"

    # Keyed call attempted all 15 URLs; keyless fallback capped to 10 URLs
    assert len(session.calls[0]["json"]["urls"]) == 15
    assert session.calls[1]["url"] == "https://api.keenable.ai/v1/fetch/public"
    assert len(session.calls[1]["json"]["urls"]) == 10
    assert session.calls[1]["json"]["retrieval"] == {"max_age_hours": 0.0}
    assert session.calls[1]["json"]["content"]["prompt"] == "Summarize"
    assert session.calls[1]["json"]["content"]["links"] == 10
    assert session.calls[1]["json"]["content"]["images"] == 3


def test_fetch_invalid_max_age_hours():
    client = KeenableClient(KeenableConfig(), session=_FakeSession([]))
    with pytest.raises(ValueError):
        asyncio.run(client.fetch(["https://example.com"], max_age_hours=-2))
    with pytest.raises(ValueError):
        asyncio.run(client.fetch(["https://example.com"], max_age_hours=800))


def test_get_status_keyed():
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "user_id": "u_1",
                    "email": "dev@example.com",
                    "display_name": "Dev",
                    "org_id": "org_1",
                    "org_name": "Acme",
                },
            ),
            _FakeResponse(
                200,
                {
                    "object": "billing",
                    "prices": [
                        {
                            "sku": "search.pro",
                            "unit": "search",
                            "unit_price": {"amount": 0.004, "amount_decimal": "0.004", "currency": "usd"},
                        }
                    ],
                    "account": {
                        "balance": {"available": {"amount": 400.0, "currency": "usd"}},
                        "billing_url": "https://app.keenable.ai/billing",
                        "as_of": "2026-12-25T00:00:00Z",
                    },
                },
            ),
        ]
    )
    client = KeenableClient(KeenableConfig(api_keys=["keen_ok"]), session=session)
    status = asyncio.run(client.get_status())
    assert status.keyless is False
    assert status.authenticated is True
    assert status.org_name == "Acme"
    assert status.balance_usd == 400.0
    assert len(status.prices) == 1
