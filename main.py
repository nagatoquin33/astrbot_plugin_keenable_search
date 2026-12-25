"""AstrBot Keenable Search & Fetch 插件入口。

接入 https://app.keenable.ai/ (api.keenable.ai) 独立搜索引擎，提供：
- LLM 工具 ``keenable_search``（网页搜索）与 ``keenable_fetch``（网页正文读取/提取）
- 聊天指令 ``/keenable``、``/kfetch``、``/kstatus``
- 免 API Key 开箱即用（``/public`` 接口）与配置 API Key（每月 10 万次免费额度）自动切换
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.command import GreedyStr

from .agent.tools import KeenableFetchTool, KeenableSearchTool
from .keenable.client import KeenableApiError, KeenableClient
from .keenable.config import KeenableConfig, parse_config
from .keenable.types import AccountStatus, FetchReport, SearchReport

SEARCH_USAGE = (
    "用法：/keenable [--realtime|--pro] [--site=域名] [--after=7d] [--n=5] <关键词>\n"
    "示例：/keenable AstrBot 插件开发\n"
    "示例：/keenable --realtime --after=7d --site=github.com AstrBot\n"
    "其他指令：/kfetch [--live] <URL> [提取问题]　｜　/kstatus 查看配置与额度"
)

FETCH_USAGE = (
    "用法：/kfetch [--live] <URL> [提取问题]\n"
    "示例：/kfetch https://astrbot.app\n"
    "示例：/kfetch --live https://astrbot.app 用三句话总结核心功能"
)


@dataclass(slots=True)
class ParsedSearchCommand:
    """Parsed arguments from the ``/keenable`` chat command."""

    query: str
    mode: str | None = None
    site: str | None = None
    published_after: str | None = None
    published_before: str | None = None
    max_results: int | None = None


@dataclass(slots=True)
class ParsedFetchCommand:
    """Parsed arguments from the ``/kfetch`` chat command."""

    url: str
    prompt: str | None = None
    live: bool = False


def parse_search_command(raw: str) -> ParsedSearchCommand:
    """Parse optional leading flags from ``/keenable`` without breaking queries."""
    text = str(raw or "").strip()
    if not text:
        return ParsedSearchCommand(query="")

    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()

    mode: str | None = None
    site: str | None = None
    published_after: str | None = None
    published_before: str | None = None
    max_results: int | None = None

    idx = 0
    while idx < len(tokens):
        token = tokens[idx]
        if token == "--realtime":
            mode = "realtime"
            idx += 1
        elif token == "--pro":
            mode = "pro"
            idx += 1
        elif token.startswith("--mode="):
            val = token.split("=", 1)[1].strip().lower()
            if val in {"pro", "realtime"}:
                mode = val
            idx += 1
        elif token.startswith("--site="):
            site = token.split("=", 1)[1].strip() or None
            idx += 1
        elif token.startswith("--after="):
            published_after = token.split("=", 1)[1].strip() or None
            idx += 1
        elif token.startswith("--before="):
            published_before = token.split("=", 1)[1].strip() or None
            idx += 1
        elif token.startswith("--n="):
            try:
                max_results = max(1, min(50, int(token.split("=", 1)[1].strip())))
            except ValueError:
                pass
            idx += 1
        else:
            break

    remaining = " ".join(tokens[idx:]).strip()
    return ParsedSearchCommand(
        query=remaining,
        mode=mode,
        site=site,
        published_after=published_after,
        published_before=published_before,
        max_results=max_results,
    )


def parse_fetch_command(raw: str) -> ParsedFetchCommand:
    """Parse ``/kfetch [--live] <URL> [prompt]``."""
    text = str(raw or "").strip()
    if not text:
        return ParsedFetchCommand(url="")

    parts = text.split()
    live = False
    idx = 0
    while idx < len(parts) and parts[idx] in {"--live", "-l"}:
        live = True
        idx += 1

    if idx >= len(parts):
        return ParsedFetchCommand(url="", live=live)

    url = parts[idx].strip()
    if url and not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    prompt = " ".join(parts[idx + 1 :]).strip() or None
    return ParsedFetchCommand(url=url, prompt=prompt, live=live)


def format_search_report(report: SearchReport) -> str:
    """Render a ``SearchReport`` into readable chat text."""
    auth_tag = "匿名免 Key" if report.keyless else "API Key"
    lines: list[str] = [
        f"🔎 Keenable 搜索：{report.query}",
        f"模式：{report.mode}（{auth_tag}） · {len(report.results)} 条结果 · {report.elapsed_ms} ms",
    ]

    if report.usage is not None and report.usage.credits_remaining is not None:
        lines.append(
            f"本次消耗：{report.usage.credits:g} credits · 剩余约 {report.usage.credits_remaining:g} credits"
        )
    if report.warning:
        lines.append(f"⚠️ 提示：{report.warning}")

    lines.append("")
    if not report.results:
        lines.append("没有找到匹配的结果。可以尝试更换关键词或放宽过滤条件。")
    else:
        for index, hit in enumerate(report.results, 1):
            date_suffix = f" ({hit.published_at[:10]})" if hit.published_at else ""
            lines.append(f"{index}. {hit.title}{date_suffix}")
            lines.append(hit.url)
            if hit.snippet:
                lines.append(hit.snippet)
            lines.append("")

    return "\n".join(lines).strip()


def format_fetch_report(report: FetchReport, *, max_display_chars: int) -> str:
    """Render a ``FetchReport`` into readable chat text."""
    auth_tag = "匿名免 Key" if report.keyless else "API Key"
    lines: list[str] = [
        f"📄 Keenable 网页读取（{auth_tag} · {report.elapsed_ms} ms）",
        "",
    ]

    if not report.results:
        lines.append("未返回任何页面内容。")
        return "\n".join(lines).strip()

    for page in report.results:
        if page.ok:
            header = page.title or page.url
            lines.append(f"标题：{header}")
            lines.append(f"链接：{page.url}")
            meta: list[str] = []
            if page.author:
                meta.append(f"作者：{page.author}")
            if page.published_at:
                meta.append(f"发布：{page.published_at[:10]}")
            if page.total_chars:
                meta.append(f"原文约 {page.total_chars} 字符")
            if page.stale:
                meta.append("缓存副本")
            if meta:
                lines.append(" · ".join(meta))
            lines.append("")

            content = page.content.strip()
            if len(content) > max_display_chars:
                content = content[:max_display_chars].rstrip() + "\n...(内容较长，已在聊天展示中截断)"
            elif page.truncated:
                content += "\n...(服务端已按字符上限截断)"
            lines.append(content or "（页面未提取到正文）")
            lines.append("")
        else:
            code = page.error_code or page.status
            msg = page.error_message or "页面无法读取"
            lines.append(f"❌ {page.url}")
            lines.append(f"失败原因（{code}）：{msg}")
            lines.append("")

    return "\n".join(lines).strip()


def format_status_report(
    config: KeenableConfig,
    status: AccountStatus,
    registered_tools: list[str],
) -> str:
    """Render current plugin config and live Keenable account/billing status."""
    mode_label = (
        f"API Key（已配置 {len(config.api_keys)} 个）"
        if config.has_api_key
        else "免 Key 匿名模式（/public，按 IP 限流）"
    )
    lines: list[str] = [
        "🧭 Keenable 搜索插件状态",
        f"认证方式：{mode_label}",
        f"默认模式：{config.default_mode} ｜ 默认条数：{config.max_results} ｜ 摘要上限：{config.snippet_max_length}",
        f"LLM 工具：{', '.join(registered_tools) if registered_tools else '未注册'}",
        f"API 地址：{config.api_base_url}",
    ]

    if config.default_site:
        lines.append(f"默认限定站点：{config.default_site}")
    if config.exclude_domains:
        lines.append(f"默认排除域名：{', '.join(config.exclude_domains[:8])}")

    lines.append("")
    if not status.keyless:
        if status.authenticated:
            who = status.display_name or status.email or status.user_id or "已认证"
            org = status.org_name or status.org_id or "-"
            lines.append(f"✅ 密钥校验通过：{who}（组织：{org}）")
        elif status.auth_error:
            lines.append(f"⚠️ 密钥校验失败：{status.auth_error}")

        if status.balance_usd is not None:
            lines.append(
                f"💰 可用余额（含免费额度估算）：${status.balance_usd:.4f} {status.balance_currency.upper()}"
            )
    else:
        lines.append("💡 当前处于免 Key 模式，无需注册即可直接使用。")
        lines.append("如需独立速率限制与每月 100,000 次免费额度，可前往 https://app.keenable.ai/signup 获取 API Key。")

    if status.billing_error:
        lines.append(f"⚠️ 计费信息查询失败：{status.billing_error}")
    elif status.prices:
        key_skus = [
            p
            for p in status.prices
            if p.get("sku") in {"search.pro", "search.realtime", "fetch", "fetch.live"}
        ]
        if key_skus:
            price_parts: list[str] = []
            for p in key_skus:
                unit_price = p.get("unit_price") or {}
                amt = unit_price.get("amount_decimal") or unit_price.get("amount")
                if amt is not None:
                    price_parts.append(f"{p['sku']}=${amt}/{p.get('unit', 'req')}")
            if price_parts:
                lines.append("公开计费参考：" + " · ".join(price_parts))

    lines.append("")
    lines.append(SEARCH_USAGE)
    return "\n".join(lines).strip()


class KeenableSearchPlugin(Star):
    """AstrBot plugin integrating Keenable Search & Fetch."""

    def __init__(self, context: Context, config: dict | None = None) -> None:
        super().__init__(context, config)
        self.plugin_config = config if config is not None else {}
        self.client = KeenableClient(self.get_runtime_config)
        self._registered_tool_names: list[str] = []

        runtime_cfg = self.get_runtime_config()
        tools_to_add = []
        if runtime_cfg.register_search_tool:
            tools_to_add.append(KeenableSearchTool(plugin=self))
        if runtime_cfg.register_fetch_tool:
            tools_to_add.append(KeenableFetchTool(plugin=self))

        if tools_to_add:
            self.context.add_llm_tools(*tools_to_add)
            self._registered_tool_names = [tool.name for tool in tools_to_add]
            logger.info(
                "Keenable LLM 工具已注册：%s（%s）",
                ", ".join(self._registered_tool_names),
                "API Key 模式" if runtime_cfg.has_api_key else "免 Key 匿名模式",
            )
        else:
            logger.info("Keenable LLM 工具均已关闭，仅保留聊天指令入口")

    def get_runtime_config(self) -> KeenableConfig:
        """Read and normalize the latest plugin configuration."""
        return parse_config(self.plugin_config)

    async def _respond(self, event: AstrMessageEvent, text: str):
        """Return text as an image when configured, falling back to plain text."""
        if self.get_runtime_config().command_render_image:
            try:
                image = await self.text_to_image(text, umo=event.unified_msg_origin)
                return event.image_result(image)
            except TypeError:
                try:
                    image = await self.text_to_image(text)
                    return event.image_result(image)
                except Exception:
                    logger.warning("Keenable 文转图失败，回退为纯文本", exc_info=True)
            except Exception:
                logger.warning("Keenable 文转图失败，回退为纯文本", exc_info=True)
        return event.plain_result(text)

    @filter.command("keenable", alias={"ks", "ksearch", "keenable搜索"})
    async def keenable_search_cmd(self, event: AstrMessageEvent, query: GreedyStr):
        """使用 Keenable 搜索引擎检索网页。

        Args:
            event: 消息事件。
            query: 搜索关键词，可选前置参数 --realtime/--pro/--site=/--after=/--n=。
        """
        parsed = parse_search_command(str(query or ""))
        if not parsed.query:
            yield event.plain_result(SEARCH_USAGE)
            return

        try:
            report = await self.client.search(
                parsed.query,
                mode=parsed.mode,
                site=parsed.site,
                published_after=parsed.published_after,
                published_before=parsed.published_before,
                max_results=parsed.max_results,
                umo=event.unified_msg_origin,
            )
        except KeenableApiError as exc:
            logger.warning("Keenable 指令搜索失败: %s", exc.user_hint())
            yield event.plain_result(f"Keenable 搜索失败：{exc.user_hint()}")
            return
        except Exception as exc:
            logger.exception("Keenable 指令搜索异常")
            yield event.plain_result(f"Keenable 搜索异常：{exc}")
            return

        yield await self._respond(event, format_search_report(report))

    @filter.command("kfetch", alias={"keenable_fetch", "k抓取", "读网页"})
    async def keenable_fetch_cmd(self, event: AstrMessageEvent, args: GreedyStr):
        """使用 Keenable Fetch 将网页读取为干净的 Markdown 或按问题提取信息。

        Args:
            event: 消息事件。
            args: 目标 URL 及可选提取问题，可前置 --live 强制实时抓取。
        """
        parsed = parse_fetch_command(str(args or ""))
        if not parsed.url:
            yield event.plain_result(FETCH_USAGE)
            return

        runtime_cfg = self.get_runtime_config()
        try:
            report = await self.client.fetch(
                [parsed.url],
                prompt=parsed.prompt,
                max_chars=max(runtime_cfg.command_fetch_max_chars + 500, 4000),
                max_age_hours=0 if parsed.live else None,
                umo=event.unified_msg_origin,
            )
        except KeenableApiError as exc:
            logger.warning("Keenable 网页读取失败: %s", exc.user_hint())
            yield event.plain_result(f"Keenable 网页读取失败：{exc.user_hint()}")
            return
        except Exception as exc:
            logger.exception("Keenable 网页读取异常")
            yield event.plain_result(f"Keenable 网页读取异常：{exc}")
            return

        yield await self._respond(
            event,
            format_fetch_report(
                report, max_display_chars=runtime_cfg.command_fetch_max_chars
            ),
        )

    @filter.command("kstatus", alias={"keenable_status", "keenable状态"})
    async def keenable_status_cmd(self, event: AstrMessageEvent):
        """查看 Keenable 插件配置、认证状态与公开计费/额度信息。"""
        runtime_cfg = self.get_runtime_config()
        status = await self.client.get_status()
        text = format_status_report(runtime_cfg, status, self._registered_tool_names)
        yield await self._respond(event, text)

    async def terminate(self) -> None:
        """卸载或重载插件时关闭 HTTP 连接并清理工具引用。"""
        if self._registered_tool_names and hasattr(self.context, "get_llm_tool_manager"):
            try:
                tool_mgr = self.context.get_llm_tool_manager()
                if tool_mgr is not None and hasattr(tool_mgr, "remove_func"):
                    for name in self._registered_tool_names:
                        tool_mgr.remove_func(name)
            except Exception:
                logger.debug("清理 Keenable LLM 工具时忽略异常", exc_info=True)
        await self.client.close()
        logger.info("Keenable 搜索插件已卸载")
