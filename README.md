# astrbot_plugin_keenable_search

为 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 接入 [Keenable](https://app.keenable.ai/)（`api.keenable.ai`）独立 AI 搜索引擎与网页正文提取 API 的插件。

## 特性

- **零配置免 Key 开箱即用**：未填写 API Key 时，自动调用 Keenable 官方免 Key 公共接口（`/v1/search/public`、`/v1/fetch/public`），装完即可搜。
- **支持免费 / 付费 API Key（每月 10 万次免费额度）**：在配置中填入 `keen_...` API Key（支持多 Key 轮询与失败切换，也支持环境变量 `KEENABLE_API_KEY`），即可使用独立组织配额、单次最多 20 URL 批量抓取与余额查询。
- **双 LLM 函数工具**：
  - `keenable_search`：支持 `pro` / `realtime` 模式、Ranking `objective`、`site` 限定、`exclude_domains` 排除、`published_after` / `published_before` 时间窗口、`query_time` 历史时点检索与搜索运算符（`"精确短语"`、`site:a.com OR site:b.com`、`-site:x.com`）。
  - `keenable_fetch`：批量将网页读取为干净 Markdown，支持 `prompt` 定向提取答案、`max_age_hours=0` 强制实时抓取、`max_age_hours=-1` 仅读索引缓存，以及可选提取页面链接与图片列表。
- **聊天指令**：
  - `/keenable`（别名 `/ks`、`/ksearch`、`/keenable搜索`）：直接搜索网页，支持前置参数 `--realtime` / `--pro` / `--site=` / `--after=` / `--before=` / `--n=`。
  - `/kfetch`（别名 `/keenable_fetch`、`/k抓取`、`/读网页`）：读取指定网页正文，支持 `--live` 实时抓取及附带提取问题。
  - `/kstatus`（别名 `/keenable_status`、`/keenable状态`）：检查认证状态、组织信息、余额估算与公开价格。

## 安装

将本插件目录放到 AstrBot 的 `data/plugins/astrbot_plugin_keenable_search` 下，或在 AstrBot WebUI 插件市场通过仓库地址安装后重启/重载即可。

## 指令示例

```text
/keenable AstrBot 插件开发
/keenable --realtime --after=7d --site=github.com AstrBot
/kfetch https://astrbot.app
/kfetch --live https://astrbot.app 用三句话总结它的核心特性
/kstatus
```

## 获取 API Key（可选）

免 Key 模式按 IP 共享速率限制。如需更高的稳定性、单次 20 条 URL 抓取以及每月 100,000 次免费额度：

1. 前往 <https://app.keenable.ai/signup> 创建免费账号。
2. 参考 <https://docs.keenable.ai/api-keys> 生成 `keen_...` API Key。
3. 在 AstrBot 插件配置的「Keenable API Key」中填入保存并重载插件。

## 测试

在仓库根目录执行：

```bash
pytest astrbot_plugin_keenable_search/tests
python astrbot_plugin_keenable_search/tests/live_smoke.py
```
