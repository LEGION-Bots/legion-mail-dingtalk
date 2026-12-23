"""legion-mail-dingtalk —— 钉钉（DingTalk）企业机器人（Stream 模式）作为 legion 的一条 MCP 投递通道。

契约：`legion` 仓 `docs/plans/1229-mcp-mail-channel.md`（#1229）。
启动：`legion-mail-dingtalk`（stdio MCP server）。
凭据：环境变量 `DINGTALK_CLIENT_ID` / `DINGTALK_CLIENT_SECRET`（MCP 配置里填，不进工具参数）。
状态：默认 `~/.legion-mail-dingtalk/state.json`，可用 `LEGION_MAIL_DINGTALK_STATE` 改。
"""

from .server import CHANNEL, App, app_from_env, build_server

__all__ = ["CHANNEL", "App", "build_server", "app_from_env"]
