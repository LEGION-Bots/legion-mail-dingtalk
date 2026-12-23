"""`server.py` —— 四个工具的契约形状（经 MCPServer 真走一遍 `call_tool`）。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from legion_mail_dingtalk.dingtalk import DingTalkError
from legion_mail_dingtalk.server import App, build_server
from legion_mail_dingtalk.store import State
from tests.fake_dingtalk import FakeDingTalk


def _call(mcp, name: str, args: dict | None = None) -> tuple[bool, dict[str, Any]]:
    res = asyncio.run(mcp.call_tool(name, args or {}))
    assert len(res.content) == 1
    block = res.content[0]
    assert block.type == "text"
    return bool(res.is_error), json.loads(block.text)


def _app(
    tmp_path: Path,
    *,
    fake: FakeDingTalk | None = None,
    client_id: str = "ding_x",
    client_secret: str = "sec_x",
    connected: bool = True,
) -> App:
    state = State(tmp_path / "state.json")
    state.set_connected(connected)
    return App(
        client_id=client_id,
        client_secret=client_secret,
        state=state,
        client=fake if fake is not None else FakeDingTalk(),
    )


def _item(i: int = 1) -> dict[str, Any]:
    return {
        "external_id": f"dt:cid_chat1:msg_{i}",
        "from": "staff_1@user.dingtalk.local",
        "from_name": "测试用户",
        "subject": "",
        "text": f"m{i}",
        "timestamp": "2026-12-22T12:00:00Z",
        "reply_to": None,
        "attachments": [],
        "raw": None,
    }


# ───────────────────────── 工具面 ─────────────────────────


def test_exactly_four_contract_tool_names(tmp_path: Path):
    mcp = build_server(_app(tmp_path))
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == {
        "mail_status",
        "mail_identity",
        "mail_poll",
        "mail_send",
    }


# ───────────────────────── mail_status ─────────────────────────


def test_status_without_credentials_is_not_ready_config(tmp_path: Path):
    app = App(client_id="", client_secret="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_status")
    assert is_err is False  # mail_status 本身成功 —— 它就是在报「没就绪」
    assert payload["ready"] is False
    assert payload["channel"] == "dingtalk"
    assert payload["need"] == "config"
    assert payload["detail"]


def test_status_ready_when_credentials_ok_and_stream_connected(tmp_path: Path):
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_status")
    assert is_err is False
    assert payload["ready"] is True
    assert payload["channel"] == "dingtalk"
    assert "ding_x" in payload["detail"]
    assert "长连接在线" in payload["detail"]


def test_status_stream_not_connected_is_not_ready_config(tmp_path: Path):
    app = _app(tmp_path, connected=False)
    is_err, payload = _call(build_server(app), "mail_status")
    assert is_err is False
    assert payload["ready"] is False
    assert payload["need"] == "config"
    assert "长连接" in payload["detail"]


def test_status_invalid_credential_needs_reauth(tmp_path: Path):
    fake = FakeDingTalk()
    fake.fail_token = DingTalkError(
        "钉钉拒了应用凭据（invalidClientIdOrSecret）", kind="not_ready", need="reauth"
    )
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_status")
    assert is_err is False
    assert payload["ready"] is False
    assert payload["need"] == "reauth"


def test_status_network_error_is_config(tmp_path: Path):
    fake = FakeDingTalk()
    fake.fail_token = DingTalkError("连不上", kind="retryable")
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_status")
    assert is_err is False
    assert payload["ready"] is False
    assert payload["need"] == "config"
    assert "连不上钉钉" in payload["detail"]


# ───────────────────────── mail_identity ─────────────────────────


def test_identity_is_bot_robot_code(tmp_path: Path):
    is_err, payload = _call(build_server(_app(tmp_path)), "mail_identity")
    assert is_err is False
    assert payload == {"identity": "botding_x"}


def test_identity_without_credentials_is_null(tmp_path: Path):
    app = App(client_id="", client_secret="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_identity")
    assert is_err is False
    assert payload == {"identity": None}


def test_identity_on_error_is_null(tmp_path: Path):
    fake = FakeDingTalk()
    fake.fail_token = DingTalkError("boom", kind="retryable")
    is_err, payload = _call(build_server(_app(tmp_path, fake=fake)), "mail_identity")
    assert is_err is False
    assert payload == {"identity": None}


# ───────────────────────── mail_poll ─────────────────────────


def test_poll_not_ready_is_error_not_empty_batch(tmp_path: Path):
    """义务 2：未就绪时必须 isError（`not_ready`），不许回空 items。"""
    app = App(client_id="", client_secret="", state=State(tmp_path / "state.json"), client=None)
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert is_err is True
    assert payload["kind"] == "not_ready"
    assert payload["need"] == "config"


def test_poll_stream_down_is_error_not_empty_batch(tmp_path: Path):
    app = _app(tmp_path, connected=False)
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert is_err is True
    assert payload["kind"] == "not_ready"


def test_poll_returns_items_and_cursor(tmp_path: Path):
    app = _app(tmp_path)
    app.state.append_item(_item(1))
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert is_err is False
    assert payload["next_cursor"] == "1"
    item = payload["items"][0]
    assert item["external_id"] == "dt:cid_chat1:msg_1"
    assert item["from"] == "staff_1@user.dingtalk.local"
    assert item["attachments"] == []


def test_poll_same_cursor_twice_same_batch(tmp_path: Path):
    app = _app(tmp_path)
    app.state.append_item(_item(1))
    _, a = _call(build_server(app), "mail_poll", {"cursor": ""})
    _, b = _call(build_server(app), "mail_poll", {"cursor": ""})
    assert a == b


def test_poll_cursor_ack_clears_queue(tmp_path: Path):
    app = _app(tmp_path)
    app.state.append_item(_item(1))
    _, first = _call(build_server(app), "mail_poll", {"cursor": ""})
    _, second = _call(build_server(app), "mail_poll", {"cursor": first["next_cursor"]})
    assert second["items"] == []


def test_poll_bad_cursor_is_fatal(tmp_path: Path):
    app = _app(tmp_path)
    is_err, payload = _call(build_server(app), "mail_poll", {"cursor": "not-a-number"})
    assert is_err is True
    assert payload["kind"] == "fatal"


# ───────────────────────── mail_send ─────────────────────────


def test_send_requires_message_id(tmp_path: Path):
    is_err, payload = _call(
        build_server(_app(tmp_path)),
        "mail_send",
        {"message_id": "", "to": "staff_1@user.dingtalk.local", "text": "hi"},
    )
    assert is_err is True
    assert payload["kind"] == "fatal"


def test_send_bad_domain_is_fatal(tmp_path: Path):
    is_err, payload = _call(
        build_server(_app(tmp_path)),
        "mail_send",
        {"message_id": "m1", "to": "staff_1@telegram.local", "text": "hi"},
    )
    assert is_err is True and payload["kind"] == "fatal"


def test_send_bare_domain_without_user_or_group_is_fatal(tmp_path: Path):
    is_err, payload = _call(
        build_server(_app(tmp_path)),
        "mail_send",
        {"message_id": "m1", "to": "staff_1@dingtalk.local", "text": "hi"},
    )
    assert is_err is True and payload["kind"] == "fatal"
    assert "user.dingtalk.local" in payload["detail"]


def test_send_empty_text_and_attachments_is_fatal(tmp_path: Path):
    is_err, payload = _call(
        build_server(_app(tmp_path)),
        "mail_send",
        {"message_id": "m1", "to": "staff_1@user.dingtalk.local", "text": "", "attachments": []},
    )
    assert is_err is True and payload["kind"] == "fatal"


def test_send_text_to_user_returns_receipt_and_hits_fake(tmp_path: Path):
    fake = FakeDingTalk()
    is_err, receipt = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {"message_id": "m_1", "to": "staff_1@user.dingtalk.local", "text": "你好"},
    )
    assert is_err is False
    assert receipt["external_id"] == "dt:staff_1:qk_out_5001"
    assert receipt["sent_at"]
    assert fake.sent[0]["target"] == ("user", "staff_1")
    assert fake.sent[0]["msg_key"] == "sampleText"
    assert fake.sent[0]["msg_param"] == {"content": "你好"}


def test_send_text_to_group_targets_conversation(tmp_path: Path):
    fake = FakeDingTalk()
    is_err, _ = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {"message_id": "m_g", "to": "cid_group1@group.dingtalk.local", "text": "群里好"},
    )
    assert is_err is False
    assert fake.sent[0]["target"] == ("group", "cid_group1")


def test_send_is_idempotent_by_message_id(tmp_path: Path):
    fake = FakeDingTalk()
    mcp = build_server(_app(tmp_path, fake=fake))
    args = {"message_id": "m_1", "to": "staff_1@user.dingtalk.local", "text": "只发一次"}
    _, a = _call(mcp, "mail_send", args)
    _, b = _call(mcp, "mail_send", args)
    assert a == b
    assert len(fake.sent) == 1


def test_send_reply_to_ext_is_accepted_and_ignored(tmp_path: Path):
    fake = FakeDingTalk()
    is_err, _ = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {
            "message_id": "m_2",
            "to": "staff_1@user.dingtalk.local",
            "text": "回你",
            "reply_to_ext": "msg_parent",
        },
    )
    assert is_err is False
    assert fake.sent[0]["msg_param"] == {"content": "回你"}


def test_send_file_attachment_uploads_and_sends_file_message(tmp_path: Path):
    fake = FakeDingTalk()
    f = tmp_path / "a.zip"
    f.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    is_err, receipt = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {
            "message_id": "m_3",
            "to": "staff_1@user.dingtalk.local",
            "text": "",
            "attachments": [{"name": "报告.zip", "path": str(f)}],
        },
    )
    assert is_err is False
    assert receipt["external_id"]
    assert fake.uploads_file == [str(f)]
    assert fake.sent[0]["msg_key"] == "sampleFile"
    assert fake.sent[0]["msg_param"] == {
        "mediaId": "@file_media_1",
        "fileName": "报告.zip",
        "fileType": "zip",
    }


def test_send_image_attachment_uses_image_message(tmp_path: Path):
    fake = FakeDingTalk()
    f = tmp_path / "pic.png"
    f.write_bytes(b"\x89PNG")
    is_err, _ = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {
            "message_id": "m_4",
            "to": "staff_1@user.dingtalk.local",
            "text": "看图",
            "attachments": [{"name": "pic.png", "path": str(f)}],
        },
    )
    assert is_err is False
    assert fake.uploads_image == [str(f)]
    assert [m["msg_key"] for m in fake.sent] == ["sampleText", "sampleImageMsg"]
    assert fake.sent[1]["msg_param"] == {"photoURL": "@img_media_1"}


def test_send_missing_attachment_path_is_fatal(tmp_path: Path):
    fake = FakeDingTalk()
    is_err, payload = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {
            "message_id": "m_5",
            "to": "staff_1@user.dingtalk.local",
            "text": "",
            "attachments": [{"name": "gone.zip", "path": str(tmp_path / "nope.zip")}],
        },
    )
    assert is_err is True and payload["kind"] == "fatal"
    assert fake.sent == []


def test_send_not_ready_is_error(tmp_path: Path):
    app = _app(tmp_path, connected=False)
    is_err, payload = _call(
        build_server(app),
        "mail_send",
        {"message_id": "m_6", "to": "staff_1@user.dingtalk.local", "text": "hi"},
    )
    assert is_err is True
    assert payload["kind"] == "not_ready"


def test_send_upstream_failure_is_passed_through(tmp_path: Path):
    fake = FakeDingTalk()
    fake.fail_send = DingTalkError(
        "被拒（staffId.notExisted）：staff 不存在", kind="fatal", code="staffId.notExisted"
    )
    is_err, payload = _call(
        build_server(_app(tmp_path, fake=fake)),
        "mail_send",
        {"message_id": "m_7", "to": "nope@user.dingtalk.local", "text": "hi"},
    )
    assert is_err is True
    assert payload["kind"] == "fatal"
    assert "staffId.notExisted" in payload["detail"]
