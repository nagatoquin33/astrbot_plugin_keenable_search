"""Data models for Keenable Search, Fetch, and Account responses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class UsageInfo:
    """Billing and credit usage metadata returned on keyed Keenable calls."""

    sku: str = ""
    amount: int = 0
    credits: float = 0.0
    paid: bool = False
    credits_remaining: float | None = None
    cost_usd: float | None = None
    balance_usd: float | None = None

    @classmethod
    def from_api(cls, payload: dict[str, Any] | None) -> UsageInfo | None:
        if not isinstance(payload, dict):
            return None
        cost = payload.get("cost")
        balance = payload.get("balance")
        cost_usd = _as_float(cost.get("amount")) if isinstance(cost, dict) else None
        balance_usd = (
            _as_float(balance.get("amount")) if isinstance(balance, dict) else None
        )
        return cls(
            sku=str(payload.get("sku") or ""),
            amount=int(payload.get("amount") or 0),
            credits=float(payload.get("credits") or 0.0),
            paid=bool(payload.get("paid", False)),
            credits_remaining=_as_float(payload.get("credits_remaining")),
            cost_usd=cost_usd,
            balance_usd=balance_usd,
        )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "sku": self.sku,
            "credits": self.credits,
            "paid": self.paid,
        }
        if self.credits_remaining is not None:
            data["credits_remaining"] = self.credits_remaining
        if self.cost_usd is not None:
            data["cost_usd"] = self.cost_usd
        if self.balance_usd is not None:
            data["balance_usd"] = self.balance_usd
        return data


@dataclass(slots=True)
class SearchHit:
    """A single ranked web page returned by Keenable Search."""

    id: str
    title: str
    url: str
    snippet: str = ""
    published_at: str | None = None
    acquired_at: str | None = None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> SearchHit:
        return cls(
            id=str(payload.get("id") or ""),
            title=str(payload.get("title") or payload.get("url") or "").strip(),
            url=str(payload.get("url") or "").strip(),
            snippet=str(payload.get("snippet") or "").strip(),
            published_at=_optional_str(payload.get("published_at")),
            acquired_at=_optional_str(payload.get("acquired_at")),
        )


@dataclass(slots=True)
class SearchReport:
    """Structured result of a Keenable Search API call."""

    id: str
    query: str
    mode: str
    results: list[SearchHit]
    elapsed_ms: int
    keyless: bool
    warning: str | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    usage: UsageInfo | None = None
    request_id: str | None = None


@dataclass(slots=True)
class FetchPageResult:
    """Result for a single URL inside a Keenable Fetch batch response."""

    id: str
    url: str
    status: str  # "ok", "invalid_url", "no_content", "failed"
    title: str = ""
    content: str = ""
    truncated: bool = False
    total_chars: int = 0
    author: str | None = None
    published_at: str | None = None
    image: str | None = None
    favicon: str | None = None
    stale: bool | None = None
    links: list[dict[str, Any]] | None = None
    images: list[dict[str, Any]] | None = None
    structured: Any = None
    answer_error: dict[str, Any] | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    usage: UsageInfo | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_status: int | None = None
    error_retryable: bool | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> FetchPageResult:
        status = str(payload.get("status") or ("failed" if payload.get("error") else "ok"))
        err = payload.get("error")
        if isinstance(err, dict):
            return cls(
                id=str(payload.get("id") or ""),
                url=str(payload.get("url") or "").strip(),
                status=status,
                error_code=_optional_str(err.get("code")),
                error_message=_optional_str(err.get("message") or err.get("error")),
                error_status=_as_int(err.get("status")),
                error_retryable=(
                    bool(err["retryable"]) if "retryable" in err else None
                ),
            )

        published_raw = payload.get("published_at")
        published_at = (
            str(published_raw) if published_raw is not None and published_raw != "" else None
        )
        return cls(
            id=str(payload.get("id") or ""),
            url=str(payload.get("url") or "").strip(),
            status=status,
            title=str(payload.get("title") or "").strip(),
            content=str(payload.get("content") or ""),
            truncated=bool(payload.get("truncated", False)),
            total_chars=int(payload.get("total_chars") or 0),
            author=_optional_str(payload.get("author")),
            published_at=published_at,
            image=_optional_str(payload.get("image")),
            favicon=_optional_str(payload.get("favicon")),
            stale=bool(payload["stale"]) if "stale" in payload else None,
            links=payload.get("links") if isinstance(payload.get("links"), list) else None,
            images=payload.get("images") if isinstance(payload.get("images"), list) else None,
            structured=payload.get("structured"),
            answer_error=(
                payload.get("answer_error")
                if isinstance(payload.get("answer_error"), dict)
                else None
            ),
            warnings=(
                payload.get("warnings")
                if isinstance(payload.get("warnings"), list)
                else []
            ),
            usage=UsageInfo.from_api(payload.get("usage")),
        )


@dataclass(slots=True)
class FetchReport:
    """Structured result of a Keenable POST Fetch call."""

    id: str
    status: str  # "ok", "partial", "failed"
    results: list[FetchPageResult]
    elapsed_ms: int
    keyless: bool
    request_id: str | None = None


@dataclass(slots=True)
class AccountStatus:
    """Identity and billing snapshot returned by /v1/auth/user and /v1/billing."""

    keyless: bool
    authenticated: bool = False
    user_id: str | None = None
    display_name: str | None = None
    email: str | None = None
    org_id: str | None = None
    org_name: str | None = None
    balance_usd: float | None = None
    balance_currency: str = "usd"
    billing_url: str | None = None
    prices: list[dict[str, Any]] = field(default_factory=list)
    auth_error: str | None = None
    billing_error: str | None = None


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
