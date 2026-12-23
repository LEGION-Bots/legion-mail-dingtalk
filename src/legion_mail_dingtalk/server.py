"""`legion-mail-dingtalk` —— 钉钉（DingTalk）企业内部应用机器人（Stream 模式）作为 legion 的一条 MCP 投递通道。

契约：`legion` 仓 `docs/plans/1229-mcp-mail-channel.md`。
同一个 MCP server 上四个固定名字的工具：

| 工具 | 干什么 |
|---|---|
| `mail_status` | 此刻能不能收发（`ready` / `channel` / `detail` / `need`） |
| `mail_identity` | 上游账号的稳定标识（`bot<robotCode>`，robotCode 就是应用 Client ID） |
| `mail_poll` | 从本地队里拉一批（`cursor` → `items` + `next_cursor`） |
| `mail_send` | 发一条（按 `message_id` 幂等） |

⚠️ 返回必须**原样**是契约里那段 JSON：成功时 `content[0].text` = JSON；
失败时 `isError: true` 且 `content[0].text` = `{"kind","detail","need"?}`。
所以这里直接返回 `CallToolResult`，**不走** SDK 的异常包装
（SDK 会给 ToolError 的文本加 `Error executing tool <name>: ` 前缀 —— 那样就不是 JSON 了）。

⚠️ 地址的形状（`parse_to` 读的就是它）：

- 单聊（`conversationType="1"`）：`<staffId>@user.dingtalk.local` → 走 `oToMessages/batchSend`
- 群聊（`conversationType="2"`）：`<conversationId>@group.dingtalk.local` → 走 `groupMessages/send`

用子域区分人和群，**不猜 local 的长度/前缀**（staffId、conversationId 都没有硬性前缀可当判据）。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from .dingtalk import DingTalkClient, DingTalkError
from .poller import Poller
from .store import CursorError, State

CHANNEL = "dingtalk"
SINGLE_DOMAIN = "user.dingtalk.local"
GROUP_DOMAIN = "group.dingtalk.local"
CLIENT_ID_ENV = "DINGTALK_CLIENT_ID"
CLIENT_SECRET_ENV = "DINGTALK_CLIENT_SECRET"

#: 这些后缀的附件走「图片」消息（能直接看），其余走「文件」消息。
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp"}


# ───────────────────────── 契约里的两种返回 ─────────────────────────


def _ok(payload: dict[str, Any]) -> CallToolResult:
    text = json.dumps(payload, ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=False)


def _err(kind: str, detail: str, *, need: str | None = None) -> CallToolResult:
    payload: dict[str, Any] = {"kind": kind, "detail": detail}
    if kind == "not_ready":
        payload["need"] = need or "reauth"
    text = json.dumps(payload, ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


# ───────────────────────── 编排 ─────────────────────────


class App:
    """四个工具的全部逻辑。测试注入 `client`（假的 DingTalkClient）就能跑。"""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        state: State,
        client: DingTalkClient | None = None,
    ) -> None:
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.state = state
        self.client = (
            client
            if client is not None
            else (
                DingTalkClient(self.client_id, self.client_secret)
                if self.client_id and self.client_secret
                else None
            )
        )
        self.poller: Poller | None = None

    # ───── 就绪 ─────

    def status_payload(self) -> dict[str, Any]:
        """`mail_status` 的返回（契约表）。**不抛异常** —— 失败也要有那一格。"""
        if not self.client_id or not self.client_secret or self.client is None:
            return {
                "ready": False,
                "channel": CHANNEL,
                "detail": (
                    f"没有 {CLIENT_ID_ENV} / {CLIENT_SECRET_ENV} —— 在 MCP 面板装这个 server 时"
                    "填钉钉企业内部应用的 Client ID 和 Client Secret"
                ),
                "need": "config",
            }
        try:
            self.client.access_token()
        except DingTalkError as e:
            if e.kind == "not_ready":
                return {
                    "ready": False,
                    "channel": CHANNEL,
                    "detail": e.detail,
                    "need": e.need,
                }
            return {
                "ready": False,
                "channel": CHANNEL,
                "detail": f"连不上钉钉：{e.detail}",
                "need": "config",
            }
        if not self.state.connected:
            last = self.state.last_error
            detail = f"钉钉凭据可用（robot {self.client_id}），但长连接未建立"
            detail += f" —— {last}" if last else " —— 正在连接"
            return {"ready": False, "channel": CHANNEL, "detail": detail, "need": "config"}
        return {
            "ready": True,
            "channel": CHANNEL,
            "detail": f"已连上钉钉机器人（robot {self.client_id}）；长连接在线",
        }

    def _require_ready(self) -> None:
        status = self.status_payload()
        if not status["ready"]:
            raise DingTalkError(
                status["detail"],
                kind="not_ready",
                need=status.get("need") or "reauth",
            )

    # ───── 身份 ─────

    def identity_payload(self) -> dict[str, Any]:
        if not self.client_id or not self.client_secret or self.client is None:
            return {"identity": None}
        try:
            self.client.access_token()
        except DingTalkError:
            return {"identity": None}
        return {"identity": f"bot{self.client_id}"}

    # ───── 入站 ─────

    def poll_payload(self, cursor: str) -> dict[str, Any]:
        self._require_ready()
        try:
            return self.state.poll(cursor)
        except CursorError as e:
            raise DingTalkError(str(e), kind="fatal") from e

    # ───── 出站 ─────

    def send_payload(
        self,
        *,
        message_id: str,
        to: str,
        subject: str = "",
        text: str = "",
        reply_to_ext: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """发一条。`reply_to_ext` 收下但**不用** —— 钉钉机器人 OpenAPI 没有「回某条消息」的端点。"""
        # 契约义务 1：按 message_id 幂等 —— 发了的再投，回同一个回执
        if not message_id:
            raise DingTalkError("message_id 是空的 —— 没有幂等键就不许发", kind="fatal")

        cached = self.state.get_sent(message_id)
        if cached is not None:
            return cached

        self._require_ready()
        assert self.client is not None

        target, ident = parse_to(to)
        atts = list(attachments or [])
        body = text or ""
        if not body.strip() and not atts:
            raise DingTalkError("text 和 attachments 都是空的 —— 没什么可发的", kind="fatal")

        first_msg: dict[str, Any] | None = None

        if body.strip():
            first_msg = self.client.send_text(target, body)

        for a in atts:
            path = a.get("path")
            name = a.get("name") or (os.path.basename(path) if path else "")
            if not path:
                raise DingTalkError("附件缺 path", kind="fatal")
            if not Path(path).is_file():
                raise DingTalkError(f"附件不存在：{path}", kind="fatal")
            suffix = Path(name or path).suffix.lower()
            if suffix in IMAGE_SUFFIXES:
                media_id = self.client.upload_media(path, media_type="image")
                msg = self.client.send_image(target, media_id)
            else:
                # 钉钉文件消息只认 xlsx / pdf / zip / rar / doc / docx —— 别的让钉钉拒（fatal）不比瞎猜强
                media_id = self.client.upload_media(path, media_type="file")
                msg = self.client.send_file(
                    target,
                    media_id,
                    file_name=name or os.path.basename(path),
                    file_type=suffix.lstrip(".") or "file",
                )
            if first_msg is None:
                first_msg = msg

        assert first_msg is not None
        qk = first_msg.get("processQueryKey")
        if not qk:
            raise DingTalkError("钉钉回了消息但没有 processQueryKey", kind="fatal")
        receipt = {
            "external_id": f"dt:{ident}:{qk}",
            "sent_at": datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.state.remember_sent(message_id, receipt)
        return receipt

    # ───── 后台长连接 ─────

    def start_poller(self) -> None:
        if self.client is None or self.poller is not None:
            return
        self.poller = Poller(self.client, self.state)
        self.poller.start()

    def stop_poller(self) -> None:
        if self.poller is not None:
            self.poller.stop()
            self.poller = None


# ───────────────────────── 地址 ─────────────────────────


def parse_to(to: str) -> tuple[tuple[str, str], str]:
    """`<staffId>@user.dingtalk.local` / `<conversationId>@group.dingtalk.local` → `(("user"|"group", id), id)`。

    不是这两样中的一种，或有空 local ⇒ fatal。
    """
    local, sep, domain = (to or "").partition("@")
    if not sep or not local:
        raise DingTalkError(
            f"to {to!r} 不是合法地址（要 <staffId>@user.dingtalk.local 或 <conversationId>@group.dingtalk.local）",
            kind="fatal",
        )
    d = domain.lower()
    if d == SINGLE_DOMAIN:
        return ("user", local), local
    if d == GROUP_DOMAIN:
        return ("group", local), local
    raise DingTalkError(
        f"to {to!r} 的域是 {domain!r}，不是 {SINGLE_DOMAIN} / {GROUP_DOMAIN} —— 这封信不该这条通道发",
        kind="fatal",
    )


# ───────────────────────── MCP 接线 ─────────────────────────


def _call(fn: Callable[[], CallToolResult]) -> CallToolResult:
    """把 `DingTalkError` 翻成契约的错误 JSON；别的异常不许变成 `retryable`。"""
    try:
        return fn()
    except DingTalkError as e:
        return _err(e.kind, e.detail, need=e.need)
    except Exception as e:  # noqa: BLE001
        # 认不出来的错 ⇒ fatal（跟 McpAdapter 对「认不出来」的处理一致）
        return _err("fatal", f"legion-mail-dingtalk 内部错误：{type(e).__name__}: {e}")


def build_server(app: App) -> MCPServer:
    mcp = MCPServer(
        name="legion-mail-dingtalk",
        instructions=(
            "钉钉（DingTalk）企业内部应用机器人（Stream 模式）作为 legion 的一条 MCP 投递通道。"
            "四个工具：mail_status / mail_identity / mail_poll / mail_send。"
        ),
    )

    @mcp.tool(structured_output=False)
    def mail_status() -> CallToolResult:
        """此刻能不能收发：{ready, channel, detail, need?}"""
        return _call(lambda: _ok(app.status_payload()))

    @mcp.tool(structured_output=False)
    def mail_identity() -> CallToolResult:
        """上游账号的稳定标识：{identity}（钉钉机器人的 robotCode，换应用会变）"""
        return _call(lambda: _ok(app.identity_payload()))

    @mcp.tool(structured_output=False)
    def mail_poll(cursor: str = "") -> CallToolResult:
        """从本地队里拉一批：入参 {cursor}（第一次是空串），返回 {items, next_cursor}"""
        return _call(lambda: _ok(app.poll_payload(cursor)))

    @mcp.tool(structured_output=False)
    def mail_send(
        message_id: str,
        to: str,
        subject: str = "",
        text: str = "",
        reply_to_ext: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> CallToolResult:
        """发一条（按 message_id 幂等）：返回 {external_id, sent_at}"""
        return _call(
            lambda: _ok(
                app.send_payload(
                    message_id=message_id,
                    to=to,
                    subject=subject,
                    text=text,
                    reply_to_ext=reply_to_ext,
                    attachments=attachments,
                )
            )
        )

    return mcp


def app_from_env() -> App:
    return App(
        client_id=os.environ.get(CLIENT_ID_ENV, ""),
        client_secret=os.environ.get(CLIENT_SECRET_ENV, ""),
        state=State(),
    )
