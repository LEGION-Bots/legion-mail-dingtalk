"""`poller.py` —— 消息 → InboundItem、去重、长连接线程接线。"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from legion_mail_dingtalk.dingtalk import DingTalkError
from legion_mail_dingtalk.poller import (
    DingTalkSink,
    Poller,
    build_item,
    build_stream_client,
    extract_text,
    rfc3339_from_ms,
)
from legion_mail_dingtalk.store import State
from tests.fake_dingtalk import FakeDingTalk, make_message

# ───────────────────────── build_item ─────────────────────────


def test_build_item_text_single_chat():
    data = make_message(msg_id="msg_1", conversation_id="cid_c1", text="你好")
    item = build_item(data, FakeDingTalk())
    assert item is not None
    assert item["external_id"] == "dt:cid_c1:msg_1"
    assert item["from"] == "staff_1@user.dingtalk.local"
    assert item["from_name"] == "测试用户"
    assert item["text"] == "你好"
    assert item["attachments"] == []
    assert item["timestamp"] == "2024-12-23T12:00:00Z"  # 1734955200000ms
    assert item["subject"] == ""
    assert item["reply_to"] is None


def test_build_item_group_chat_uses_conversation_id():
    data = make_message(msg_id="msg_2", conversation_id="cid_group1", conversation_type="2")
    item = build_item(data, FakeDingTalk())
    assert item is not None
    assert item["from"] == "cid_group1@group.dingtalk.local"
    assert item["external_id"] == "dt:cid_group1:msg_2"


def test_build_item_single_without_staff_id_falls_back_to_sender_id():
    data = make_message()
    data["senderStaffId"] = ""
    item = build_item(data, FakeDingTalk())
    assert item is not None
    assert item["from"] == "$:LWCP_v1:$sender1@user.dingtalk.local"


def test_rich_text_is_flattened_and_marks_pictures():
    content = {
        "richText": [
            {"text": "看这个"},
            {"downloadCode": "dc_1", "type": "picture"},
            {"text": " 还有这个"},
        ]
    }
    data = make_message(msgtype="richText", content=content)
    assert extract_text("richText", data) == "看这个[图片] 还有这个"


def test_picture_message_downloads_and_base64s():
    fake = FakeDingTalk()
    fake.resources["dc_img1"] = (b"PNGDATA", "image/png")
    data = make_message(msgtype="picture", content={"downloadCode": "dc_img1"})
    item = build_item(data, fake)
    assert item is not None
    assert item["text"] == ""
    assert len(item["attachments"]) == 1
    a = item["attachments"][0]
    assert a["external_ref"] == "dc_img1"
    assert a["bytes"]["kind"] == "base64"
    assert base64.b64decode(a["bytes"]["data"]) == b"PNGDATA"
    assert a["mime"] == "image/png"


def test_file_message_keeps_filename_and_mime():
    fake = FakeDingTalk()
    fake.resources["dc_file1"] = (b"PDFBYTES", "application/pdf")
    data = make_message(msgtype="file", content={"downloadCode": "dc_file1", "fileName": "报告.pdf"})
    item = build_item(data, fake)
    assert item is not None
    a = item["attachments"][0]
    assert a["filename"] == "报告.pdf"
    assert a["mime"] == "application/pdf"


def test_file_mime_prefers_filename_over_oss_content_type():
    fake = FakeDingTalk()
    fake.resources["dc_txt1"] = (b"hello", "application/octet-stream")
    data = make_message(msgtype="file", content={"downloadCode": "dc_txt1", "fileName": "searchRes.txt"})
    item = build_item(data, fake)
    assert item is not None
    assert item["attachments"][0]["mime"] == "text/plain"


def test_picture_without_filename_keeps_upstream_content_type():
    fake = FakeDingTalk()
    fake.resources["dc_p1"] = (b"PNG", "image/png")
    data = make_message(msgtype="picture", content={"downloadCode": "dc_p1"})
    item = build_item(data, fake)
    assert item is not None
    assert item["attachments"][0]["mime"] == "image/png"


def test_download_failure_is_unavailable_not_batch_failure():
    fake = FakeDingTalk()
    fake.fail_download = DingTalkError("boom", kind="retryable")
    data = make_message(msgtype="picture", content={"downloadCode": "dc_img1"})
    item = build_item(data, fake)
    assert item is not None
    a = item["attachments"][0]
    assert a["bytes"]["kind"] == "unavailable"
    assert "boom" in a["bytes"]["reason"]
    assert a["bytes"]["upstream"] == {"download_code": "dc_img1"}


def test_oversized_attachment_is_unavailable():
    fake = FakeDingTalk()
    big = b"x" * (3 * 1024 * 1024 + 100)  # base64 后 > 4 MiB
    fake.resources["dc_big"] = (big, "image/png")
    data = make_message(msgtype="picture", content={"downloadCode": "dc_big"})
    item = build_item(data, fake)
    assert item is not None
    a = item["attachments"][0]
    assert a["bytes"]["kind"] == "unavailable"
    assert "太大" in a["bytes"]["reason"]


def test_offline_client_marks_attachment_unavailable():
    data = make_message(msgtype="picture", content={"downloadCode": "dc_img1"})
    item = build_item(data, None)
    assert item is not None
    assert item["attachments"][0]["bytes"]["kind"] == "unavailable"


def test_build_item_without_msg_id_is_none():
    assert build_item({}, FakeDingTalk()) is None
    assert build_item({"conversationId": "cid_1"}, FakeDingTalk()) is None
    assert build_item({"msgId": "m1"}, FakeDingTalk()) is None


def test_rfc3339_from_ms_edge_cases():
    assert rfc3339_from_ms(0) == "1970-01-01T00:00:00Z"
    assert rfc3339_from_ms(None) == "1970-01-01T00:00:00Z"


# ───────────────────────── DingTalkSink ─────────────────────────


def _sink(tmp_path: Path, fake: FakeDingTalk | None = None) -> tuple[DingTalkSink, State]:
    state = State(tmp_path / "state.json")
    return DingTalkSink(fake or FakeDingTalk(), state), state


def test_sink_ingests_message_into_queue(tmp_path: Path):
    sink, state = _sink(tmp_path)
    sink.ingest_event(make_message(msg_id="msg_1", text="hi"))
    batch = state.poll("")
    assert len(batch["items"]) == 1 and batch["items"][0]["text"] == "hi"


def test_sink_ignores_events_without_msg_id(tmp_path: Path):
    sink, state = _sink(tmp_path)
    sink.ingest_event({"msgtype": "text"})
    assert state.poll("")["items"] == []


def test_sink_dedupes_same_msg_id(tmp_path: Path):
    sink, state = _sink(tmp_path)
    data = make_message(msg_id="msg_same")
    sink.ingest_event(data)
    sink.ingest_event(data)
    assert len(state.poll("")["items"]) == 1


def test_sink_marks_connected_and_clears_last_error(tmp_path: Path):
    sink, state = _sink(tmp_path)
    state.set_last_error("旧的错")
    sink.mark_connected()
    assert state.connected is True
    assert state.last_error is None
    sink.mark_disconnected()
    assert state.connected is False


# ───────────────────────── Poller（假 stream factory） ─────────────────────────


class FakeStream:
    def __init__(
        self, events: list[dict[str, Any]], sink: DingTalkSink, state: State, fail: Exception | None = None
    ) -> None:
        self.events = events
        self.sink = sink
        self.state = state
        self.fail = fail
        self.connected_during_start = False

    async def start(self) -> None:
        self.sink.mark_connected()
        self.connected_during_start = self.state.connected
        for ev in self.events:
            self.sink.ingest_event(ev)
        if self.fail is not None:
            raise self.fail
        self.sink.mark_disconnected()


def test_poller_runs_stream_and_ingests(tmp_path: Path):
    state = State(tmp_path / "state.json")
    fake = FakeDingTalk()
    holder: dict[str, Any] = {}

    def factory(client_id, client_secret, sink):
        stream = FakeStream([make_message(msg_id="msg_9")], sink, state)
        holder["stream"] = stream
        return stream

    p = Poller(fake, state, stream_factory=factory)
    p.start()
    p.join(5)
    assert holder["stream"].connected_during_start is True
    assert state.connected is False  # start() 返回 ⇒ 断开
    assert state.poll("")["items"][0]["external_id"] == "dt:cid_chat1:msg_9"


def test_poller_stream_exception_sets_last_error_and_disconnected(tmp_path: Path):
    state = State(tmp_path / "state.json")
    p = Poller(
        FakeDingTalk(),
        state,
        stream_factory=lambda a, b, sink: FakeStream([], sink, state, fail=RuntimeError("连不上")),
    )
    p.start()
    p.join(5)
    assert state.connected is False
    assert state.last_error and "连不上" in state.last_error


def test_build_stream_client_registers_topic_handler_without_network(tmp_path: Path):
    from dingtalk_stream.chatbot import ChatbotHandler, ChatbotMessage

    state = State(tmp_path / "state.json")
    sink = DingTalkSink(FakeDingTalk(), state)
    client = build_stream_client("ding_x", "sec_x", sink)
    assert hasattr(client, "start")
    handler = client.callback_handler_map.get(ChatbotMessage.TOPIC)
    assert handler is not None and isinstance(handler, ChatbotHandler)
