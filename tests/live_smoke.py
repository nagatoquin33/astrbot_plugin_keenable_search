"""Live smoke test against Keenable's real keyless public endpoints.

Run with:
    python astrbot_plugin_keenable_search/tests/live_smoke.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))
_SIBLING_ASTRBOT = PLUGIN_ROOT.parent / "AstrBot"
if _SIBLING_ASTRBOT.is_dir() and str(_SIBLING_ASTRBOT) not in sys.path:
    sys.path.insert(0, str(_SIBLING_ASTRBOT))

os.environ.setdefault("ASTRBOT_ROOT", tempfile.mkdtemp(prefix="astrbot-keenable-live-"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from astrbot_plugin_keenable_search.main import (  # noqa: E402
    KeenableSearchPlugin,
    format_fetch_report,
    format_search_report,
    format_status_report,
)


class _Event:
    unified_msg_origin = "live:smoke:1"

    def plain_result(self, text: str):
        return text


class _Context:
    def __init__(self) -> None:
        self.tools = []

    def add_llm_tools(self, *tools) -> None:
        self.tools.extend(tools)


class _AgentCallContext:
    class _Inner:
        event = _Event()

    context = _Inner()


async def main() -> int:
    ctx = _Context()
    plugin = KeenableSearchPlugin(ctx, {"max_results": 3, "snippet_max_length": 250})
    try:
        search_tool, fetch_tool = ctx.tools
        print("=== 1. Live LLM keenable_search ===")
        raw_search = await search_tool.call(
            _AgentCallContext(),
            query="AstrBot chatbot",
            objective="Find the official AstrBot repository and documentation website.",
            max_results=3,
        )
        parsed_search = json.loads(raw_search)
        assert parsed_search.get("results"), f"No results returned: {parsed_search}"
        print(f"Found {len(parsed_search['results'])} results in {parsed_search['elapsed_ms']} ms")
        for r in parsed_search["results"]:
            print(f"  [{r['index']}] {r['title']} -> {r['url']}")

        print("\n=== 2. Live LLM keenable_fetch ===")
        first_url = parsed_search["results"][0]["url"]
        raw_fetch = await fetch_tool.call(
            _AgentCallContext(),
            urls=[first_url],
            max_chars=400,
        )
        parsed_fetch = json.loads(raw_fetch)
        assert parsed_fetch.get("results"), f"No fetch results: {parsed_fetch}"
        page0 = parsed_fetch["results"][0]
        print(f"Fetch status={page0['status']} title={page0.get('title')!r} chars={page0.get('total_chars')}")

        print("\n=== 3. Live /kstatus ===")
        status = await plugin.client.get_status()
        print(
            format_status_report(
                plugin.get_runtime_config(),
                status,
                [t.name for t in ctx.tools],
            )
        )

        print("\n=== 4. Formatted /keenable & /kfetch sample ===")
        report = await plugin.client.search("AstrBot", max_results=2, snippet_max_length=200)
        print(format_search_report(report))
        fetch_report = await plugin.client.fetch([first_url], max_chars=300)
        print("\n" + format_fetch_report(fetch_report, max_display_chars=300))
        print("\nLIVE SMOKE OK")
        return 0
    finally:
        await plugin.terminate()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
