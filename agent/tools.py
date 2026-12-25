"""LLM function tools exposing Keenable Search and Page Fetch to AstrBot agents."""

from __future__ import annotations

import json
import re
from typing import Any

from astrbot.api import FunctionTool, logger
from pydantic import Field
from pydantic.dataclasses import dataclass

from ..keenable.client import KeenableApiError
from ..keenable.types import FetchReport, SearchReport


def _extract_umo(context: Any) -> str | None:
    agent_context = getattr(context, "context", None)
    event = getattr(agent_context, "event", None)
    if event is not None:
        return getattr(event, "unified_msg_origin", None)
    return None


def _parse_string_list(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        parts = [part.strip() for part in re.split(r"[\r\n,，]+", value) if part.strip()]
        return parts or None
    if isinstance(value, list):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return parts or None
    return None


def format_search_tool_payload(report: SearchReport) -> dict[str, Any]:
    """Serialize a ``SearchReport`` into compact JSON for the LLM."""
    results: list[dict[str, Any]] = []
    for position, hit in enumerate(report.results, 1):
        item: dict[str, Any] = {
            "index": position,
            "id": hit.id,
            "title": hit.title,
            "url": hit.url,
            "snippet": hit.snippet,
        }
        if hit.published_at:
            item["published_at"] = hit.published_at
        if hit.acquired_at:
            item["acquired_at"] = hit.acquired_at
        results.append(item)

    payload: dict[str, Any] = {
        "id": report.id,
        "query": report.query,
        "mode": report.mode,
        "keyless": report.keyless,
        "elapsed_ms": report.elapsed_ms,
        "results": results,
    }
    if report.warning:
        payload["warning"] = report.warning
    if report.warnings:
        payload["warnings"] = report.warnings
    if report.usage is not None:
        payload["usage"] = report.usage.to_dict()
    if not results:
        payload["message"] = (
            "Keenable 没有找到匹配结果，可以尝试放宽时间/站点过滤条件或更换关键词。"
        )
    return payload


def format_fetch_tool_payload(report: FetchReport) -> dict[str, Any]:
    """Serialize a ``FetchReport`` into compact JSON for the LLM."""
    pages: list[dict[str, Any]] = []
    for page in report.results:
        if page.ok:
            item: dict[str, Any] = {
                "id": page.id,
                "url": page.url,
                "status": page.status,
                "title": page.title,
                "content": page.content,
                "truncated": page.truncated,
                "total_chars": page.total_chars,
            }
            if page.author:
                item["author"] = page.author
            if page.published_at:
                item["published_at"] = page.published_at
            if page.stale is not None:
                item["stale"] = page.stale
            if page.links is not None:
                item["links"] = page.links
            if page.images is not None:
                item["images"] = page.images
            if page.warnings:
                item["warnings"] = page.warnings
            pages.append(item)
        else:
            err_obj: dict[str, Any] = {
                "code": page.error_code or "fetch_failed",
                "message": page.error_message or "页面读取失败",
            }
            if page.error_status is not None:
                err_obj["status"] = page.error_status
            if page.error_retryable is not None:
                err_obj["retryable"] = page.error_retryable
            pages.append(
                {
                    "id": page.id,
                    "url": page.url,
                    "status": page.status,
                    "error": err_obj,
                }
            )

    return {
        "id": report.id,
        "status": report.status,
        "keyless": report.keyless,
        "elapsed_ms": report.elapsed_ms,
        "results": pages,
    }


@dataclass
class KeenableSearchTool(FunctionTool):
    """Web search tool powered by Keenable's independent search index."""

    plugin: Any = None
    name: str = "keenable_search"
    description: str = (
        "Search the live web using Keenable's independent search engine (app.keenable.ai). "
        "Returns ranked web pages with titles, URLs, query-focused snippets, and publish dates. "
        "Strongly recommended: provide a concise 2-3 sentence `objective` explaining what facts "
        "or sources are needed so Keenable's ranker prioritizes the most useful pages. "
        "Supports operators in `query` (\"exact phrase\", site:a.com OR site:b.com, -site:a.com), "
        "date windows (`published_after` like \"7d\" or \"2026-01-01\"), site restriction, "
        "and `mode` (\"pro\" for deeper retrieval, \"realtime\" for lowest latency). "
        "Cite result URLs in your answer; call `keenable_fetch` when snippets are not enough."
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Required. Search query in plain language or with operators "
                        "(e.g. \"exact phrase\", site:arxiv.org, -site:pinterest.com)."
                    ),
                },
                "objective": {
                    "type": "string",
                    "description": (
                        "Recommended. 2-3 plain sentences (no line breaks, <=1000 chars) describing "
                        "what facts, context, or source types make a page useful for ranking."
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["pro", "realtime"],
                    "description": (
                        'Optional. "pro" for higher-quality retrieval (default), '
                        '"realtime" for fastest response.'
                    ),
                },
                "max_results": {
                    "type": "integer",
                    "description": "Optional. Number of results to return (1-50).",
                },
                "snippet_max_length": {
                    "type": "integer",
                    "description": "Optional. Maximum snippet characters per result (180-10000).",
                },
                "site": {
                    "type": "string",
                    "description": 'Optional. Restrict results to one site or path (e.g. "arxiv.org" or "github.com/AstrBotDevs").',
                },
                "exclude_domains": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": 'Optional. List of hostnames to exclude (e.g. ["reddit.com", "quora.com"]).',
                },
                "published_after": {
                    "type": "string",
                    "description": 'Optional. Only keep pages published at/after this time (YYYY-MM-DD, ISO 8601, or relative like "7d", "30d", "1y").',
                },
                "published_before": {
                    "type": "string",
                    "description": "Optional. Only keep pages published at/before this time (YYYY-MM-DD, ISO 8601, or relative).",
                },
                "query_time": {
                    "type": "string",
                    "description": "Optional. Point-in-time upper bound (search the web as of this past date/time; do not use for recency—use published_after instead).",
                },
                "disable_cards": {
                    "type": "boolean",
                    "description": "Optional. Set true to exclude Keenable summary cards and return ordinary web pages only.",
                },
            },
            "required": ["query"],
        }
    )

    async def call(self, context, **kwargs) -> str:
        if self.plugin is None:
            return json.dumps({"error": "Keenable 插件未初始化"}, ensure_ascii=False)

        query = str(kwargs.get("query") or "").strip()
        if not query:
            return json.dumps({"error": "query 不能为空"}, ensure_ascii=False)

        max_results = _optional_int(kwargs.get("max_results"))
        snippet_max_length = _optional_int(kwargs.get("snippet_max_length"))
        disable_cards = (
            bool(kwargs["disable_cards"]) if "disable_cards" in kwargs and kwargs["disable_cards"] is not None else None
        )

        try:
            report = await self.plugin.client.search(
                query,
                mode=kwargs.get("mode"),
                max_results=max_results,
                snippet_max_length=snippet_max_length,
                site=kwargs.get("site"),
                exclude_domains=_parse_string_list(kwargs.get("exclude_domains")),
                published_after=kwargs.get("published_after"),
                published_before=kwargs.get("published_before"),
                query_time=kwargs.get("query_time"),
                objective=kwargs.get("objective"),
                disable_cards=disable_cards,
                umo=_extract_umo(context),
            )
        except KeenableApiError as exc:
            logger.warning("Keenable 搜索工具 API 错误: %s", exc.user_hint())
            return json.dumps(exc.to_dict(), ensure_ascii=False)
        except Exception as exc:
            logger.exception("Keenable 搜索工具执行失败")
            return json.dumps({"error": f"Keenable 搜索失败: {exc}"}, ensure_ascii=False)

        return json.dumps(format_search_tool_payload(report), ensure_ascii=False)


@dataclass
class KeenableFetchTool(FunctionTool):
    """Web page reader tool powered by Keenable POST /v1/fetch."""

    plugin: Any = None
    name: str = "keenable_fetch"
    description: str = (
        "Read one or more web page URLs as clean Markdown using Keenable Fetch "
        "(up to 20 URLs per call with an API key, or up to 10 in keyless mode). "
        "Optionally pass `prompt` (<=2000 chars) to have Keenable extract only the specific "
        "facts or answer from each page instead of returning full markdown. "
        "Pass `max_age_hours: 0` to force a live fetch from the source site when the page "
        "is not indexed or changes frequently, or `-1` to read only Keenable's stored index."
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Required. 1 to 20 absolute http:// or https:// URLs to fetch (max 10 in keyless mode).",
                },
                "prompt": {
                    "type": "string",
                    "description": "Optional. Extraction instruction (<=2000 chars). Returns only the extracted answer per page.",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Optional. Maximum characters of content per page.",
                },
                "max_age_hours": {
                    "type": "number",
                    "description": "Optional. Maximum stored copy age in hours (0..720), 0 for live fetch, or -1 for index-only.",
                },
                "include_links": {
                    "type": "integer",
                    "description": "Optional. Return up to this many links from each page (1-1000).",
                },
                "include_images": {
                    "type": "integer",
                    "description": "Optional. Return up to this many images from each page (0-25).",
                },
            },
            "required": ["urls"],
        }
    )

    async def call(self, context, **kwargs) -> str:
        if self.plugin is None:
            return json.dumps({"error": "Keenable 插件未初始化"}, ensure_ascii=False)

        raw_urls = kwargs.get("urls")
        if raw_urls is None and kwargs.get("url"):
            raw_urls = [kwargs.get("url")]
        urls = _parse_string_list(raw_urls)
        if not urls:
            return json.dumps({"error": "urls 不能为空，请提供至少一个 http(s) URL"}, ensure_ascii=False)

        max_chars = _optional_int(kwargs.get("max_chars"))
        include_links = _optional_int(kwargs.get("include_links"))
        include_images = _optional_int(kwargs.get("include_images"))
        max_age_hours = _optional_float(kwargs.get("max_age_hours"))

        try:
            report = await self.plugin.client.fetch(
                urls,
                prompt=kwargs.get("prompt"),
                max_chars=max_chars,
                max_age_hours=max_age_hours,
                links=include_links,
                images=include_images,
                umo=_extract_umo(context),
            )
        except KeenableApiError as exc:
            logger.warning("Keenable Fetch 工具 API 错误: %s", exc.user_hint())
            return json.dumps(exc.to_dict(), ensure_ascii=False)
        except Exception as exc:
            logger.exception("Keenable Fetch 工具执行失败")
            return json.dumps({"error": f"Keenable 抓取失败: {exc}"}, ensure_ascii=False)

        return json.dumps(format_fetch_tool_payload(report), ensure_ascii=False)


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
