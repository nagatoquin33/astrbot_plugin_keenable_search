"""Tests for plugin configuration parsing, schema validity, and metadata."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from astrbot_plugin_keenable_search.keenable.config import (
    DEFAULT_APP_TITLE,
    DEFAULT_BASE_URL,
    parse_config,
    split_lines_or_commas,
)

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
VALID_SCHEMA_TYPES = {
    "string",
    "text",
    "int",
    "float",
    "bool",
    "object",
    "list",
    "template_list",
    "file",
}


def test_parse_defaults_keyless(monkeypatch):
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    cfg = parse_config({})
    assert cfg.has_api_key is False
    assert cfg.api_base_url == DEFAULT_BASE_URL
    assert cfg.app_title == DEFAULT_APP_TITLE
    assert cfg.default_mode == "pro"
    assert cfg.max_results == 8
    assert cfg.snippet_max_length == 500
    assert cfg.register_search_tool is True
    assert cfg.register_fetch_tool is True
    assert cfg.fallback_to_keyless is False


def test_env_api_key_fallback(monkeypatch):
    monkeypatch.setenv("KEENABLE_API_KEY", "keen_env_test_123")
    cfg = parse_config({"allow_env_api_key": True})
    assert cfg.api_keys == ["keen_env_test_123"]
    assert cfg.has_api_key is True

    cfg_disabled = parse_config({"allow_env_api_key": False})
    assert cfg_disabled.api_keys == []
    assert cfg_disabled.has_api_key is False


def test_multi_key_and_clamping(monkeypatch):
    monkeypatch.delenv("KEENABLE_API_KEY", raising=False)
    cfg = parse_config(
        {
            "api_keys": "keen_1\n keen_2 , keen_1\n",
            "default_mode": "invalid",
            "max_results": 999,
            "snippet_max_length": 10,
            "moderation": "strict",
            "exclude_domains": "a.com, b.com\na.com",
            "api_base_url": "https://proxy.example.com/",
        }
    )
    assert cfg.api_keys == ["keen_1", "keen_2"]
    assert cfg.default_mode == "pro"
    assert cfg.max_results == 50
    assert cfg.snippet_max_length == 180
    assert cfg.moderation == "strict"
    assert cfg.exclude_domains == ["a.com", "b.com"]
    assert cfg.api_base_url == "https://proxy.example.com"


def test_split_lines_or_commas():
    assert split_lines_or_commas("a.com，b.com\nc.com, a.com") == [
        "a.com",
        "b.com",
        "c.com",
    ]
    assert split_lines_or_commas([" x ", "y", "x"]) == ["x", "y"]


def test_conf_schema_and_metadata_valid():
    schema = json.loads((PLUGIN_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert isinstance(schema, dict) and schema
    for key, spec in schema.items():
        assert isinstance(spec, dict), f"{key} schema must be an object"
        assert spec.get("type") in VALID_SCHEMA_TYPES, f"invalid type for {key}: {spec.get('type')}"
        assert "default" in spec, f"missing default for {key}"

    meta = yaml.safe_load((PLUGIN_ROOT / "metadata.yaml").read_text(encoding="utf-8"))
    for field in ("name", "display_name", "desc", "version", "author", "repo"):
        assert meta.get(field), f"missing metadata field: {field}"
    assert meta["name"] == "astrbot_plugin_keenable_search"
