"""Async HTTP client for the Keenable Search & Fetch API.

Supports both authenticated requests (``/v1/search``, ``/v1/fetch`` with
``X-API-Key``) and zero-config keyless requests (``/v1/search/public``,
``/v1/fetch/public`` with ``X-Keenable-Title``).
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any, Callable, Iterable

import aiohttp

from .config import KeenableConfig
from .types import (
    AccountStatus,
    FetchPageResult,
    FetchReport,
    SearchHit,
    SearchReport,
    UsageInfo,
)

KEYED_MAX_FETCH_URLS = 20
KEYLESS_MAX_FETCH_URLS = 10
MAX_OBJECTIVE_CHARS = 1000
MAX_PROMPT_CHARS = 2000
MAX_RETRY_SLEEP_SECONDS = 5.0

NON_RETRYABLE_429_CODES = {"public_domain_requires_api_key"}
KEY_FAILOVER_STATUSES = {401, 402, 429}
KEY_FAILOVER_CODES = {
    "invalid_api_key",
    "missing_api_key",
    "credentials_forbidden",
    "insufficient_credits",
    "payment_required",
    "rate_limit_per_second",
    "rate_limited",
}


class KeenableApiError(RuntimeError):
    """Structured error raised when a Keenable API request fails."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 0,
        code: str = "",
        error_type: str = "",
        fix: str = "",
        retryable: bool = False,
        retry_after: float | None = None,
        request_id: str | None = None,
        docs_url: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.error_type = error_type
        self.fix = fix
        self.retryable = retryable
        self.retry_after = retry_after
        self.request_id = request_id
        self.docs_url = docs_url

    def user_hint(self) -> str:
        """Render a concise, human-friendly error explanation."""
        parts = [self.message]
        if self.code == "insufficient_credits" or self.status == 402:
            parts.append("账号余额或月度免费额度已用完，请前往 https://app.keenable.ai 充值或等待额度重置。")
        elif self.code in {"invalid_api_key", "missing_api_key", "credentials_forbidden"} or self.status == 401:
            parts.append("请检查插件配置中的 Keenable API Key 是否有效（https://docs.keenable.ai/api-keys）。")
        elif self.code == "public_domain_requires_api_key":
            parts.append("该站点在匿名模式下受限，请配置免费 Keenable API Key（每月 10 万次免费额度）。")
        elif self.status == 429:
            wait_tip = f"建议等待约 {int(self.retry_after)} 秒后重试" if self.retry_after else "请稍后重试"
            parts.append(f"已触发速率限制（{wait_tip}）；配置免费 API Key 可获得独立配额。")
        elif self.fix:
            parts.append(self.fix)
        return " ".join(part for part in parts if part)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "error": self.message,
            "status": self.status,
        }
        if self.code:
            payload["code"] = self.code
        if self.error_type:
            payload["type"] = self.error_type
        if self.fix:
            payload["fix"] = self.fix
        if self.retryable:
            payload["retryable"] = True
        if self.retry_after is not None:
            payload["retry_after_seconds"] = self.retry_after
        if self.request_id:
            payload["request_id"] = self.request_id
        if self.docs_url:
            payload["docs_url"] = self.docs_url
        return payload


def make_session_id(umo: str | None) -> str | None:
    """Hash an AstrBot UMO into a privacy-safe Keenable session identifier."""
    if not umo:
        return None
    digest = hashlib.sha256(umo.encode("utf-8")).hexdigest()[:24]
    return f"astrbot_{digest}"


def _dedupe_urls(urls: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in urls:
        cleaned = str(raw or "").strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _merge_exclude_domains(
    defaults: list[str], extra: Iterable[str] | None
) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for source in (defaults, extra or ()):
        for item in source:
            cleaned = str(item or "").strip()
            key = cleaned.lower()
            if cleaned and key not in seen:
                seen.add(key)
                merged.append(cleaned)
    return merged


def _parse_retry_after(header_value: str | None, body: dict[str, Any]) -> float | None:
    for key in ("retry_after_seconds", "retryAfter"):
        val = body.get(key)
        if val is not None:
            try:
                parsed = float(val)
                if parsed > 0:
                    return parsed
            except (TypeError, ValueError):
                pass
    if header_value:
        try:
            parsed = float(header_value.strip())
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return None


def _build_api_error(
    status: int,
    body: Any,
    headers: MappingLike | None = None,
) -> KeenableApiError:
    headers = headers or {}
    payload = body if isinstance(body, dict) else {}
    code = str(payload.get("code") or "")
    error_type = str(payload.get("type") or "")
    message = str(
        payload.get("message")
        or payload.get("error")
        or (body if isinstance(body, str) and body.strip() else f"HTTP {status}")
    ).strip()
    fix = str(payload.get("fix") or "").strip()
    request_id = (
        str(payload.get("request_id") or headers.get("X-Request-Id") or "").strip()
        or None
    )
    docs_url = str(payload.get("docs_url") or "").strip() or None
    retry_after = _parse_retry_after(headers.get("Retry-After"), payload)

    if "retryable" in payload:
        retryable = bool(payload["retryable"])
    elif status == 429:
        retryable = code not in NON_RETRYABLE_429_CODES
    elif status in {500, 502, 503, 504}:
        retryable = True
    else:
        retryable = False

    if code in NON_RETRYABLE_429_CODES or status in {400, 401, 402, 403, 404}:
        retryable = False

    return KeenableApiError(
        message,
        status=status,
        code=code,
        error_type=error_type,
        fix=fix,
        retryable=retryable,
        retry_after=retry_after,
        request_id=request_id,
        docs_url=docs_url,
    )


MappingLike = Any


class KeenableClient:
    """Async client wrapping Keenable Search, Fetch, Auth, and Billing APIs."""

    def __init__(
        self,
        config_provider: Callable[[], KeenableConfig] | KeenableConfig,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        if callable(config_provider):
            self._get_config = config_provider
        else:
            self._get_config = lambda: config_provider
        self._session = session
        self._owns_session = session is None
        self._key_cursor = 0

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def close(self) -> None:
        """Close the owned aiohttp session."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        if self._owns_session:
            self._session = None

    def _ordered_keys(self, config: KeenableConfig) -> list[str]:
        keys = config.api_keys
        if not keys:
            return []
        start = self._key_cursor % len(keys)
        self._key_cursor = (self._key_cursor + 1) % len(keys)
        return keys[start:] + keys[:start]

    async def _request_json(
        self,
        method: str,
        *,
        keyed_path: str,
        keyless_path: str | None,
        json_body: dict[str, Any] | None = None,
        session_id: str | None = None,
        force_keyless: bool = False,
    ) -> tuple[dict[str, Any], bool, str | None]:
        """Execute a request with key rotation, optional keyless fallback, and retries."""
        config = self._get_config()
        keys = [] if force_keyless else self._ordered_keys(config)

        if keys:
            last_error: KeenableApiError | None = None
            for index, api_key in enumerate(keys):
                try:
                    data, req_id = await self._send_with_retries(
                        method,
                        f"{config.api_base_url}{keyed_path}",
                        headers=self._build_headers(
                            config, api_key=api_key, session_id=session_id
                        ),
                        json_body=json_body,
                        config=config,
                    )
                    return data, False, req_id
                except KeenableApiError as exc:
                    last_error = exc
                    should_try_next = (
                        index + 1 < len(keys)
                        and (
                            exc.status in KEY_FAILOVER_STATUSES
                            or exc.code in KEY_FAILOVER_CODES
                        )
                    )
                    if should_try_next:
                        continue
                    if (
                        config.fallback_to_keyless
                        and keyless_path is not None
                        and (
                            exc.status in KEY_FAILOVER_STATUSES
                            or exc.code in KEY_FAILOVER_CODES
                        )
                    ):
                        break
                    raise

            if keyless_path is not None and config.fallback_to_keyless:
                fallback_body = json_body
                if (
                    isinstance(json_body, dict)
                    and keyless_path == "/v1/fetch/public"
                    and isinstance(json_body.get("urls"), list)
                    and len(json_body["urls"]) > KEYLESS_MAX_FETCH_URLS
                ):
                    fallback_body = {
                        **json_body,
                        "urls": json_body["urls"][:KEYLESS_MAX_FETCH_URLS],
                    }
                data, req_id = await self._send_with_retries(
                    method,
                    f"{config.api_base_url}{keyless_path}",
                    headers=self._build_headers(
                        config, api_key=None, session_id=session_id
                    ),
                    json_body=fallback_body,
                    config=config,
                )
                return data, True, req_id

            assert last_error is not None
            raise last_error

        if keyless_path is None:
            raise KeenableApiError(
                "此接口需要配置 Keenable API Key",
                status=401,
                code="missing_api_key",
                error_type="authentication_error",
            )

        data, req_id = await self._send_with_retries(
            method,
            f"{config.api_base_url}{keyless_path}",
            headers=self._build_headers(config, api_key=None, session_id=session_id),
            json_body=json_body,
            config=config,
        )
        return data, True, req_id

    @staticmethod
    def _build_headers(
        config: KeenableConfig,
        *,
        api_key: str | None,
        session_id: str | None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": "astrbot-plugin-keenable-search/0.1.0",
        }
        if api_key:
            headers["X-API-Key"] = api_key
        else:
            headers["X-Keenable-Title"] = config.app_title
        if session_id:
            headers["X-Keenable-Session-Id"] = session_id[:128]
        return headers

    async def _send_with_retries(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json_body: dict[str, Any] | None,
        config: KeenableConfig,
    ) -> tuple[dict[str, Any], str | None]:
        session = await self._ensure_session()
        timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
        proxy = config.proxy_url or None

        attempt = 0
        while True:
            try:
                async with session.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    timeout=timeout,
                    proxy=proxy,
                ) as resp:
                    req_id = resp.headers.get("X-Request-Id")
                    try:
                        body: Any = await resp.json(content_type=None)
                    except Exception:
                        body = await resp.text()

                    if 200 <= resp.status < 300:
                        if not isinstance(body, dict):
                            raise KeenableApiError(
                                "Keenable API 返回了非预期的响应格式",
                                status=resp.status,
                                request_id=req_id,
                            )
                        return body, req_id

                    err = _build_api_error(resp.status, body, resp.headers)
                    if err.retryable and attempt < config.max_retries:
                        wait_s = err.retry_after if err.retry_after is not None else (0.6 * (2**attempt))
                        if wait_s <= MAX_RETRY_SLEEP_SECONDS:
                            attempt += 1
                            await asyncio.sleep(wait_s)
                            continue
                    raise err
            except KeenableApiError:
                raise
            except asyncio.TimeoutError as exc:
                if attempt < config.max_retries:
                    attempt += 1
                    await asyncio.sleep(0.5 * attempt)
                    continue
                raise KeenableApiError(
                    f"请求 Keenable API 超时（>{config.timeout_seconds}s）",
                    status=504,
                    code="timeout",
                    error_type="api_error",
                    retryable=True,
                ) from exc
            except aiohttp.ClientError as exc:
                if attempt < config.max_retries:
                    attempt += 1
                    await asyncio.sleep(0.5 * attempt)
                    continue
                raise KeenableApiError(
                    f"网络请求失败：{exc}",
                    status=0,
                    code="network_error",
                    error_type="api_error",
                    retryable=True,
                ) from exc

    async def search(
        self,
        query: str,
        *,
        mode: str | None = None,
        max_results: int | None = None,
        snippet_max_length: int | None = None,
        site: str | None = None,
        exclude_domains: Iterable[str] | None = None,
        published_after: str | None = None,
        published_before: str | None = None,
        acquired_after: str | None = None,
        acquired_before: str | None = None,
        query_time: str | None = None,
        objective: str | None = None,
        disable_cards: bool | None = None,
        moderation: str | None = None,
        umo: str | None = None,
    ) -> SearchReport:
        """Search the web via ``POST /v1/search`` (or ``/v1/search/public``)."""
        cleaned_query = str(query or "").strip()
        if not cleaned_query:
            raise ValueError("query 不能为空")

        config = self._get_config()
        resolved_mode = (mode or config.default_mode or "pro").strip().lower()
        if resolved_mode not in {"pro", "realtime"}:
            resolved_mode = config.default_mode

        resolved_max = (
            max(1, min(50, int(max_results)))
            if max_results is not None
            else config.max_results
        )
        resolved_snippet = (
            max(180, min(10000, int(snippet_max_length)))
            if snippet_max_length is not None
            else config.snippet_max_length
        )

        payload: dict[str, Any] = {
            "query": cleaned_query,
            "mode": resolved_mode,
            "max_results": resolved_max,
            "snippet_max_length": resolved_snippet,
        }

        effective_site = (site if site is not None else config.default_site).strip()
        if effective_site:
            payload["site"] = effective_site

        merged_excludes = _merge_exclude_domains(
            config.exclude_domains, exclude_domains
        )
        if merged_excludes:
            payload["exclude_domains"] = merged_excludes

        for field_name, field_value in (
            ("published_after", published_after),
            ("published_before", published_before),
            ("acquired_after", acquired_after),
            ("acquired_before", acquired_before),
            ("query_time", query_time),
        ):
            text = str(field_value or "").strip()
            if text:
                payload[field_name] = text

        obj_text = str(objective or "").strip()
        if obj_text:
            payload["objective"] = obj_text[:MAX_OBJECTIVE_CHARS]

        effective_disable_cards = (
            config.disable_cards if disable_cards is None else bool(disable_cards)
        )
        if effective_disable_cards:
            payload["disable_cards"] = True

        effective_moderation = (
            config.moderation if moderation is None else str(moderation).strip().lower()
        )
        if effective_moderation in {"moderate", "strict"}:
            payload["moderation"] = effective_moderation

        session_id = make_session_id(umo)
        started = time.perf_counter()
        data, keyless, req_id = await self._request_json(
            "POST",
            keyed_path="/v1/search",
            keyless_path="/v1/search/public",
            json_body=payload,
            session_id=session_id,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        raw_results = data.get("results")
        hits = [
            SearchHit.from_api(item)
            for item in (raw_results if isinstance(raw_results, list) else [])
            if isinstance(item, dict)
        ]

        return SearchReport(
            id=str(data.get("id") or ""),
            query=str(data.get("query") or cleaned_query),
            mode=str(data.get("mode") or resolved_mode),
            results=hits,
            elapsed_ms=elapsed_ms,
            keyless=keyless,
            warning=str(data["warning"]).strip() if data.get("warning") else None,
            warnings=(
                data.get("warnings") if isinstance(data.get("warnings"), list) else []
            ),
            usage=UsageInfo.from_api(data.get("usage")),
            request_id=req_id,
        )

    async def fetch(
        self,
        urls: Iterable[str],
        *,
        prompt: str | None = None,
        max_chars: int | None = None,
        max_age_hours: float | None = None,
        links: int | None = None,
        images: int | None = None,
        umo: str | None = None,
    ) -> FetchReport:
        """Read one or more URLs as clean Markdown or prompt-extracted answers."""
        deduped = _dedupe_urls(urls)
        if not deduped:
            raise ValueError("至少需要提供一个有效的 URL")

        config = self._get_config()
        url_limit = KEYED_MAX_FETCH_URLS if config.has_api_key else KEYLESS_MAX_FETCH_URLS
        target_urls = deduped[:url_limit]

        content_opts: dict[str, Any] = {}
        resolved_max_chars = (
            max(1, int(max_chars)) if max_chars is not None else config.fetch_max_chars
        )
        content_opts["max_chars"] = resolved_max_chars

        prompt_text = str(prompt or "").strip()
        if prompt_text:
            content_opts["prompt"] = prompt_text[:MAX_PROMPT_CHARS]

        if links is not None:
            links_int = int(links)
            if links_int >= 1:
                content_opts["links"] = min(1000, links_int)

        if images is not None:
            images_int = int(images)
            if images_int >= 0:
                content_opts["images"] = min(25, images_int)

        payload: dict[str, Any] = {
            "urls": target_urls,
            "content": content_opts,
        }

        if max_age_hours is not None:
            age = float(max_age_hours)
            if age == -1.0:
                payload["retrieval"] = {"max_age_hours": -1}
            elif 0.0 <= age <= 720.0:
                payload["retrieval"] = {"max_age_hours": age}
            else:
                raise ValueError("max_age_hours 必须为 -1 或 0 到 720 之间的数值")

        session_id = make_session_id(umo)
        started = time.perf_counter()
        data, keyless, req_id = await self._request_json(
            "POST",
            keyed_path="/v1/fetch",
            keyless_path="/v1/fetch/public",
            json_body=payload,
            session_id=session_id,
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        raw_results = data.get("results")
        pages = [
            FetchPageResult.from_api(item)
            for item in (raw_results if isinstance(raw_results, list) else [])
            if isinstance(item, dict)
        ]

        return FetchReport(
            id=str(data.get("id") or ""),
            status=str(data.get("status") or "ok"),
            results=pages,
            elapsed_ms=elapsed_ms,
            keyless=keyless,
            request_id=req_id,
        )

    async def get_status(self) -> AccountStatus:
        """Inspect API key identity (if configured) and billing/pricing info."""
        config = self._get_config()
        status = AccountStatus(keyless=not config.has_api_key)

        if config.has_api_key:
            try:
                user_data, _, _ = await self._request_json(
                    "GET",
                    keyed_path="/v1/auth/user",
                    keyless_path=None,
                )
                status.authenticated = True
                status.user_id = str(user_data.get("user_id") or "") or None
                status.display_name = user_data.get("display_name")
                status.email = user_data.get("email")
                status.org_id = str(user_data.get("org_id") or "") or None
                status.org_name = user_data.get("org_name")
            except KeenableApiError as exc:
                status.auth_error = exc.user_hint()

        try:
            billing_data, _, _ = await self._request_json(
                "GET",
                keyed_path="/v1/billing",
                keyless_path="/v1/billing",
            )
            prices = billing_data.get("prices")
            if isinstance(prices, list):
                status.prices = [item for item in prices if isinstance(item, dict)]
            account = billing_data.get("account")
            if isinstance(account, dict):
                status.billing_url = account.get("billing_url")
                balance = account.get("balance")
                if isinstance(balance, dict):
                    available = balance.get("available")
                    if isinstance(available, dict) and available.get("amount") is not None:
                        status.balance_usd = float(available["amount"])
                        status.balance_currency = str(available.get("currency") or "usd")
        except KeenableApiError as exc:
            status.billing_error = exc.user_hint()

        return status
