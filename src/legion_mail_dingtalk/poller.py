"""收进站：钉钉 Stream 长连接（`dingtalk_stream`）收到机器人消息 → InboundItem → 落本地队。

为什么要「后台线程 + 本地队」而不是在 `mail_poll` 里现拉 —— 跟 `legion-mail-telegram` / `legion-mail-feishu`
同一条口径：

- 契约的时延约束：`mail_poll` **不许长轮询阻塞**（`tools/call` 上限 120s，而 legion 那边
  的 ingress 线程只有一条 —— 卡住就整条通道停摆）。所以 `mail_poll` 只从队里拿。
- 推送型通道的「推」由 server 进程自己收：钉钉是 Stream 模式长连接（WS，server 主动连出去）。
- 落盘队列 + legion 的游标（本地 seq）解出契约义务 4：legion 崩溃后拿同一个 cursor
  重拉，我们还能给同一批。

⚠️ 长连接那层的 SDK 只做协议（鉴权、心跳、重连、分片）；**消息 JSON 到 InboundItem
的映射全在我们手里**（直接读 `callback_message.data` 那个 dict，不走 SDK 的 `ChatbotMessage`
类型模型）—— 少一层映射，也好测。

⚠️ 回调里 ack 要先回：`process()` 把 `ingest_event` 丢进线程池（`asyncio.to_thread`）就立刻
返回 `AckMessage.STATUS_OK`，不在回调里等附件下载 —— 否则一个慢附件就把这条连接的心跳堵住、
让钉钉以为没收到而重推（重推我们也有 `seen` 去重兜底）。
"""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import threading
from datetime import UTC, datetime
from typing import Any

from .dingtalk import DingTalkClient, DingTalkError
from .store import State

#: 契约：单条 item 的附件总字节 ≤ 4 MiB（**base64 之后**）—— 超了走 unavailable。
MAX_ATTACHMENT_B64_TOTAL = 4 * 1024 * 1024

#: 单聊（人与机器人）的 `conversationType` 是 "1"；群聊是 "2"。
CONV_TYPE_SINGLE = "1"
CONV_TYPE_GROUP = "2"


def rfc3339_from_ms(ms: Any) -> str:
    """钉钉的 `createAt` 是**毫秒**的整数 → RFC3339（UTC）。"""
    try:
        secs = int(str(ms)) / 1000.0
    except (TypeError, ValueError):
        secs = 0.0
    return datetime.fromtimestamp(secs, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _content_dict(data: dict[str, Any]) -> dict[str, Any]:
    c = data.get("content")
    return c if isinstance(c, dict) else {}


# ───────────────────────── 文本 ─────────────────────────


def extract_text(msgtype: str, data: dict[str, Any]) -> str:
    """从一条机器人消息里抠出正文。富文本按顺序拼接，图片位置记成 `[图片]`。"""
    if msgtype == "text":
        t = data.get("text")
        if isinstance(t, dict):
            return str(t.get("content") or "")
        return ""
    if msgtype == "richText":
        items = _content_dict(data).get("richText")
        if not isinstance(items, list):
            return ""
        parts: list[str] = []
        for it in items:
            if not isinstance(it, dict):
                continue
            if it.get("text"):
                parts.append(str(it["text"]))
            elif it.get("downloadCode"):
                parts.append("[图片]")
        return "".join(parts)
    return ""


# ───────────────────────── 附件 ─────────────────────────


def _media_sources(msgtype: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    """一条消息里带的资源（每个都有 `download_code` 用来换取临时下载链接）。"""
    content = _content_dict(data)
    out: list[dict[str, Any]] = []
    if msgtype == "picture":
        code = content.get("downloadCode")
        if code:
            out.append({"download_code": str(code), "filename": None})
    elif msgtype == "file":
        code = content.get("downloadCode")
        if code:
            out.append({"download_code": str(code), "filename": content.get("fileName")})
    elif msgtype == "audio":
        code = content.get("downloadCode")
        if code:
            out.append({"download_code": str(code), "filename": "audio"})
    elif msgtype == "video":
        code = content.get("downloadCode")
        if code:
            out.append({"download_code": str(code), "filename": content.get("fileName") or "video"})
    elif msgtype == "richText":
        items = content.get("richText")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("downloadCode"):
                    out.append({"download_code": str(it["downloadCode"]), "filename": None})
    return out


def _unavailable(
    download_code: str,
    reason: str,
    *,
    filename: str | None,
    mime: str | None,
) -> dict[str, Any]:
    return {
        "external_ref": download_code,
        "bytes": {"kind": "unavailable", "reason": reason, "upstream": {"download_code": download_code}},
        "filename": filename,
        "mime": mime,
        "transcript": None,
    }


def _collect_attachments(
    data: dict[str, Any], msgtype: str, client: DingTalkClient | None
) -> list[dict[str, Any]]:
    """把消息里的资源逐个换出字节（poll 那一刻换 —— 钉钉的 downloadCode 会过期）。

    失败 / 超限 ⇒ `unavailable`，**不整批失败、不静默丢**。
    """
    out: list[dict[str, Any]] = []
    budget = MAX_ATTACHMENT_B64_TOTAL

    for src in _media_sources(msgtype, data):
        code = src["download_code"]
        filename = src.get("filename")
        mime = mimetypes.guess_type(filename)[0] if filename else None

        if client is None:
            out.append(_unavailable(code, "没装钉钉客户端（离线建 item）", filename=filename, mime=mime))
            continue

        try:
            raw, ctype = client.download_media(code)
        except DingTalkError as e:
            out.append(_unavailable(code, f"拿不到资源：{e.detail}", filename=filename, mime=mime))
            continue

        b64 = base64.b64encode(raw).decode("ascii")
        if len(b64) > budget:
            out.append(
                _unavailable(
                    code,
                    f"附件太大：{len(raw)} 字节（base64 后 {len(b64)} > 4 MiB 上限）",
                    filename=filename,
                    mime=mime,
                )
            )
            continue
        budget -= len(b64)
        out.append(
            {
                "external_ref": code,
                "bytes": {"kind": "base64", "data": b64},
                "filename": filename,
                # 钉钉的下载链接走 OSS，content-type 常常只是 application/octet-stream ——
                # 文件名猜得出来就先用文件名（`.txt` → text/plain），猜不出来才用服务端的
                "mime": mime or ctype,
                "transcript": None,
            }
        )
    return out


# ───────────────────────── 消息 → item ─────────────────────────


def from_address(data: dict[str, Any]) -> str | None:
    """入站消息的 `from` 地址 —— 地址的 local 部分是「回到哪儿去」。

    - 单聊（conversationType="1"）：`<senderStaffId>@user.dingtalk.local`（发回去用 `oToMessages/batchSend`）
    - 群聊（conversationType="2"）：`<conversationId>@group.dingtalk.local`（发回去用 `groupMessages/send`）

    用**子域**（`user.` / `group.`）区分，不靠猜 local 长什么样 —— staffId / conversationId 都没有
    硬性前缀能当判据。
    """
    conv_type = str(data.get("conversationType") or "")
    conv_id = str(data.get("conversationId") or "")
    if conv_type == CONV_TYPE_GROUP:
        return f"{conv_id}@group.dingtalk.local" if conv_id else None
    who = str(data.get("senderStaffId") or data.get("senderId") or "")
    return f"{who}@user.dingtalk.local" if who else None


def build_item(data: dict[str, Any], client: DingTalkClient | None) -> dict[str, Any] | None:
    """一条机器人回调的 `data` → 契约里的 `InboundItem`；缺字段 ⇒ `None`。"""
    msg_id = data.get("msgId")
    conv_id = data.get("conversationId")
    if not msg_id or not conv_id:
        return None
    from_addr = from_address(data)
    if not from_addr:
        return None

    msgtype = str(data.get("msgtype") or "")
    text = extract_text(msgtype, data)
    attachments = _collect_attachments(data, msgtype, client)

    return {
        # 上游稳定 id：同一条消息重投时不变（钉钉 msgId 是全局唯一值）
        "external_id": f"dt:{conv_id}:{msg_id}",
        "from": from_addr,
        "from_name": data.get("senderNick") or None,
        "subject": "",
        "text": text,
        "timestamp": rfc3339_from_ms(data.get("createAt")),
        "reply_to": None,  # 钉钉机器人回调里没有「在回哪条」的字段
        "attachments": attachments,
        "raw": data,
    }


class DingTalkSink:
    """Stream 回调 → 本地队。只做「收下来」：映射、去重、落队、记错。"""

    def __init__(self, client: DingTalkClient | None, state: State, *, logger: Any = None) -> None:
        self.client = client
        self.state = state
        self._logger = logger

    def _log(self, msg: str) -> None:
        if self._logger is not None:
            self._logger(msg)

    # ───── 长连接状态（`build_stream_client` 的钩子调） ─────

    def mark_connected(self) -> None:
        self.state.set_connected(True)
        self.state.set_last_error(None)

    def mark_disconnected(self) -> None:
        self.state.set_connected(False)

    # ───── 回调 ─────

    def ingest_event(self, data: dict[str, Any]) -> None:
        """一条机器人消息的 `data`（`callback_message.data`）→ 必要时落队并记去重。"""
        if not isinstance(data, dict):
            return
        msg_id = data.get("msgId")
        if not msg_id:
            return
        if self.state.seen_message(str(msg_id)):
            return
        try:
            item = build_item(data, self.client)
        except Exception as e:  # noqa: BLE001 - 一条坏消息不能卡死后面
            self.state.set_last_error(f"build_item 失败：{e!r}")
            return
        if item is not None:
            self.state.append_item(item)
        self.state.mark_seen(str(msg_id))
        self.state.set_last_error(None)


def build_stream_client(client_id: str, client_secret: str, sink: DingTalkSink) -> Any:
    """构造 dingtalk-stream 的长连接客户端 —— 唯一碰 SDK 的地方。

    - 订阅 `ChatbotMessage.TOPIC`（`/v1.0/im/bot/messages/get`，机器人的单聊 / 群 @ 消息都走它）。
    - `open_connection()` 成功 ⇒ `sink.mark_connected()`（第一次连上就走这里，跟飞书 SDK 那个
      `_connect` 钩子同义）；`start()` 退出 ⇒ `mark_disconnected()`。
    - `process()` 立刻 ack，真正的 ingest 丢到线程里跑（不堵心跳、不堵 ack）。
    """
    from dingtalk_stream import AckMessage, Credential, DingTalkStreamClient
    from dingtalk_stream.chatbot import ChatbotHandler, ChatbotMessage

    class _SinkHandler(ChatbotHandler):
        def __init__(self) -> None:
            super().__init__()
            self._tasks: set[Any] = set()

        async def process(self, callback_message: Any):  # noqa: ANN401 - SDK 给的是它自己的对象
            data = getattr(callback_message, "data", None)
            if isinstance(data, dict):
                task = asyncio.create_task(asyncio.to_thread(sink.ingest_event, data))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            return AckMessage.STATUS_OK, "ok"

    class _TrackedClient(DingTalkStreamClient):
        async def start(self) -> None:
            try:
                await super().start()
            finally:
                sink.mark_disconnected()

        def open_connection(self):  # type: ignore[no-untyped-def]
            conn = super().open_connection()
            if conn:
                sink.mark_connected()
            else:
                sink.mark_disconnected()
            return conn

    client = _TrackedClient(Credential(client_id, client_secret))
    client.register_callback_handler(ChatbotMessage.TOPIC, _SinkHandler())
    return client


class Poller(threading.Thread):
    """后台长连接线程。只负责收进本地队 —— 不碰 `mail_poll` 那条路。"""

    def __init__(
        self,
        client: DingTalkClient,
        state: State,
        *,
        logger: Any = None,
        stream_factory: Any = None,
    ) -> None:
        super().__init__(name="legion-mail-dingtalk-poller", daemon=True)
        self.client = client
        self.state = state
        self._logger = logger
        self._stream_factory = stream_factory
        self._stop = threading.Event()
        self._stream: Any = None
        self.sink = DingTalkSink(client, state, logger=logger)

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:  # pragma: no cover - 线程，靠测试里的 fake 覆盖
        self.state.set_connected(False)
        factory = self._stream_factory or build_stream_client
        try:
            stream = factory(self.client.client_id, self.client.client_secret, self.sink)
            self._stream = stream
            asyncio.run(stream.start())  # 长连接：连上就一直阻塞在 SDK 的主循环里
        except Exception as e:  # noqa: BLE001 - 线程不能死
            self.state.set_last_error(f"长连接退出：{e!r}")
        finally:
            self.state.set_connected(False)
