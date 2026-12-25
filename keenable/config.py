"""Configuration parsing and normalization for Keenable plugin."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

DEFAULT_BASE_URL = "https://api.keenable.ai"
DEFAULT_APP_TITLE = "AstrBot Keenable Search"
VALID_MODES = ("pro", "realtime")
VALID_MODERATIONS = ("", "moderate", "strict")


def as_bool(value: Any, default: bool) -> bool:
    """Coerce a loose config value into bool."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on", "y"}:
            return True
        if lowered in {"0", "false", "no", "off", "n", ""}:
            return False
    return default


def as_int(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    """Coerce a config value into a clamped integer."""
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def split_lines_or_commas(value: Any) -> list[str]:
    """Split newline/comma-separated config text or lists into unique stripped items."""
    items: list[str] = []
    if isinstance(value, str):
        raw = re.split(r"[\r\n,，]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = []

    seen: set[str] = set()
    for part in raw:
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return items


@dataclass(slots=True)
class KeenableConfig:
    """Normalized runtime settings for the Keenable plugin."""

    api_keys: list[str] = field(default_factory=list)
    allow_env_api_key: bool = True
    fallback_to_keyless: bool = False
    app_title: str = DEFAULT_APP_TITLE
    api_base_url: str = DEFAULT_BASE_URL
    proxy_url: str = ""

    register_search_tool: bool = True
    register_fetch_tool: bool = True

    default_mode: str = "pro"
    max_results: int = 8
    snippet_max_length: int = 500
    fetch_max_chars: int = 12000
    command_fetch_max_chars: int = 3000

    default_site: str = ""
    exclude_domains: list[str] = field(default_factory=list)
    disable_cards: bool = False
    moderation: str = ""

    timeout_seconds: int = 25
    max_retries: int = 1
    command_render_image: bool = False

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_keys)


def parse_config(raw: Mapping[str, Any] | None) -> KeenableConfig:
    """Parse AstrBot plugin config dict into a validated ``KeenableConfig``."""
    data = raw if isinstance(raw, Mapping) else {}

    allow_env = as_bool(data.get("allow_env_api_key"), True)
    keys = split_lines_or_commas(data.get("api_keys"))
    if not keys and allow_env:
        env_key = os.environ.get("KEENABLE_API_KEY", "").strip()
        if env_key:
            keys = [env_key]

    base_url = str(data.get("api_base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    if not base_url:
        base_url = DEFAULT_BASE_URL

    app_title = str(data.get("app_title") or DEFAULT_APP_TITLE).strip()
    if not app_title:
        app_title = DEFAULT_APP_TITLE

    mode = str(data.get("default_mode") or "pro").strip().lower()
    if mode not in VALID_MODES:
        mode = "pro"

    moderation = str(data.get("moderation") or "").strip().lower()
    if moderation not in VALID_MODERATIONS:
        moderation = ""

    return KeenableConfig(
        api_keys=keys,
        allow_env_api_key=allow_env,
        fallback_to_keyless=as_bool(data.get("fallback_to_keyless"), False),
        app_title=app_title,
        api_base_url=base_url,
        proxy_url=str(data.get("proxy_url") or "").strip(),
        register_search_tool=as_bool(data.get("register_search_tool"), True),
        register_fetch_tool=as_bool(data.get("register_fetch_tool"), True),
        default_mode=mode,
        max_results=as_int(data.get("max_results"), 8, minimum=1, maximum=50),
        snippet_max_length=as_int(
            data.get("snippet_max_length"), 500, minimum=180, maximum=10000
        ),
        fetch_max_chars=as_int(
            data.get("fetch_max_chars"), 12000, minimum=500, maximum=200000
        ),
        command_fetch_max_chars=as_int(
            data.get("command_fetch_max_chars"), 3000, minimum=300, maximum=50000
        ),
        default_site=str(data.get("default_site") or "").strip(),
        exclude_domains=split_lines_or_commas(data.get("exclude_domains")),
        disable_cards=as_bool(data.get("disable_cards"), False),
        moderation=moderation,
        timeout_seconds=as_int(data.get("timeout_seconds"), 25, minimum=3, maximum=120),
        max_retries=as_int(data.get("max_retries"), 1, minimum=0, maximum=3),
        command_render_image=as_bool(data.get("command_render_image"), False),
    )
