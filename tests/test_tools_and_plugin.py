"""Tests for AstrBot plugin integration, LLM tools, and chat commands."""

from __future__ import annotations

import asyncio
import json

from astrbot_plugin_keenable_search.main import (
    KeenableSearchPlugin,
    parse_fetch_command,
    parse_search_command,
)
from astrbot_plugin_keenable_search.keenable.types import (
    AccountStatus,
    FetchPageResult,
    FetchReport,
    SearchHit,
    SearchReport,
)


class _Result:
    def __init__(self, text: str) -> None:
        self.text = text


class _Event:
    unified_msg_origin = "test:private:42"

    def plain_result(self, text: str) -> _Result:
        return _Result(text)

    def image_result(self, img: str) -> _Result:
        return _Result(f"[img]{img}")


class _ToolManager:
    def __init__(self) -> None:
        self.removed: list[str] = []

    def remove_func(self, name: str) -> None:
        self.removed.append(name)


class _Context:
    def __init__(self) -> None:
        self.tools: list = []
        self.tool_manager = _ToolManager()

    def add_llm_tools(self, *tools) -> None:
        self.tools.extend(tools)

    def get_llm_tool_manager(self) -> _ToolManager:
        return self.tool_manager


class _AgentCallContext:
    class _Inner:
        event = _Event()

    context = _Inner()


def test_parse_search_and_fetch_commands():
    parsed = parse_search_command(
        "--realtime --site=github.com --after=7d --n=5 AstrBot plugin"
    )
    assert parsed.mode == "realtime"
    assert parsed.site == "github.com"
    assert parsed.published_after == "7d"
    assert parsed.max_results == 5
    assert parsed.query == "AstrBot plugin"

    plain = parse_search_command("ordinary query without flags")
    assert plain.mode is None
    assert plain.query == "ordinary query without flags"

    f1 = parse_fetch_command("--live astrbot.app 总结主要特性")
    assert f1.live is True
    assert f1.url == "https://astrbot.app"
    assert f1.prompt == "总结主要特性"

    f2 = parse_fetch_command("https://example.com/doc")
    assert f2.live is False
    assert f2.url == "https://example.com/doc"
    assert f2.prompt is None


def test_plugin_registers_tools_and_runs_commands_and_terminates():
    async def _run():
        ctx = _Context()
        plugin = KeenableSearchPlugin(ctx, {"register_search_tool": True, "register_fetch_tool": True})
        assert [t.name for t in ctx.tools] == ["keenable_search", "keenable_fetch"]

        # Stub client methods
        async def fake_search(query, **kwargs):
            return SearchReport(
                id="srh_1",
                query=query,
                mode=kwargs.get("mode") or "pro",
                results=[
                    SearchHit(
                        id="srh_1.1",
                        title="AstrBot Docs",
                        url="https://docs.astrbot.app",
                        snippet="Official docs",
                        published_at="2026-12-01T00:00:00Z",
                    )
                ],
                elapsed_ms=88,
                keyless=True,
            )

        async def fake_fetch(urls, **kwargs):
            return FetchReport(
                id="fch_1",
                status="ok",
                results=[
                    FetchPageResult(
                        id="fch_1.1",
                        url=list(urls)[0],
                        status="ok",
                        title="AstrBot",
                        content="Clean markdown body",
                        truncated=False,
                        total_chars=19,
                    )
                ],
                elapsed_ms=110,
                keyless=True,
            )

        async def fake_status():
            return AccountStatus(
                keyless=True,
                prices=[
                    {
                        "sku": "search.pro",
                        "unit": "search",
                        "unit_price": {"amount_decimal": "0.004"},
                    }
                ],
            )

        plugin.client.search = fake_search  # type: ignore[method-assign]
        plugin.client.fetch = fake_fetch  # type: ignore[method-assign]
        plugin.client.get_status = fake_status  # type: ignore[method-assign]

        # Test LLM tools
        search_tool, fetch_tool = ctx.tools
        search_json = json.loads(
            await search_tool.call(_AgentCallContext(), query="AstrBot", mode="realtime")
        )
        assert search_json["mode"] == "realtime"
        assert search_json["results"][0]["url"] == "https://docs.astrbot.app"

        fetch_json = json.loads(
            await fetch_tool.call(_AgentCallContext(), urls=["https://astrbot.app"])
        )
        assert fetch_json["status"] == "ok"
        assert fetch_json["results"][0]["content"] == "Clean markdown body"

        # Test chat commands
        event = _Event()
        search_out = [r async for r in plugin.keenable_search_cmd(event, "--realtime AstrBot")]
        assert "Keenable 搜索" in search_out[0].text
        assert "https://docs.astrbot.app" in search_out[0].text

        fetch_out = [r async for r in plugin.keenable_fetch_cmd(event, "https://astrbot.app")]
        assert "Clean markdown body" in fetch_out[0].text

        status_out = [r async for r in plugin.keenable_status_cmd(event)]
        assert "免 Key 模式" in status_out[0].text
        assert "search.pro=$0.004/search" in status_out[0].text

        # Test terminate cleans up tools
        await plugin.terminate()
        assert ctx.tool_manager.removed == ["keenable_search", "keenable_fetch"]

    asyncio.run(_run())
