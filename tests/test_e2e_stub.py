"""真 HTTP 的冒烟：本地起一个假钉钉开放平台（http.server），走 DingTalkClient 全链路。

不是替代 MockTransport 单测 —— 是证明「真 httpx → 真 JSON → 真解析」的那一段没写歪。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import pytest

from legion_mail_dingtalk.dingtalk import DingTalkClient
from legion_mail_dingtalk.poller import DingTalkSink
from legion_mail_dingtalk.server import App, build_server
from legion_mail_dingtalk.store import State
from tests.fake_dingtalk import make_message
from tests.test_server import _call


class StubDingTalk(BaseHTTPRequestHandler):
    sent: list[dict[str, Any]] = []
    resources: dict[str, bytes] = {}
    base = ""
    next_id = 900

    def log_message(self, *args):  # 静音
        pass

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            data = {}
        path = urlparse(self.path).path
        if path == "/v1.0/oauth2/accessToken":
            return self._json(200, {"accessToken": "t-stub", "expireIn": 7200})
        if path in ("/v1.0/robot/oToMessages/batchSend", "/v1.0/robot/groupMessages/send"):
            StubDingTalk.next_id += 1
            StubDingTalk.sent.append({"path": path, "body": data})
            return self._json(200, {"processQueryKey": f"qk_stub_{StubDingTalk.next_id}"})
        if path == "/v1.0/robot/messageFiles/download":
            code = data.get("downloadCode", "")
            return self._json(200, {"downloadUrl": f"{StubDingTalk.base}/download/{code}"})
        return self._json(400, {"code": "NotFound", "message": "no route"})

    def do_GET(self):
        path = urlparse(self.path).path
        if path.startswith("/download/"):
            code = path.rsplit("/", 1)[-1]
            body = StubDingTalk.resources.get(code)
            if body is None:
                return self._json(404, {"code": "NotFound"})
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return self._json(404, {"code": "NotFound"})


@pytest.fixture()
def stub_server():
    StubDingTalk.sent = []
    StubDingTalk.resources = {"dc_stub": b"IMGDATA"}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), StubDingTalk)
    StubDingTalk.base = f"http://127.0.0.1:{srv.server_address[1]}"
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield StubDingTalk.base
    srv.shutdown()
    srv.server_close()


def test_full_path_over_real_http(tmp_path, stub_server):
    client = DingTalkClient("ding_x", "sec_x", api_base=stub_server, oapi_base=stub_server)
    state = State(tmp_path / "state.json")
    state.set_connected(True)
    app = App(client_id="ding_x", client_secret="sec_x", state=state, client=client)
    mcp = build_server(app)

    err, st = _call(mcp, "mail_status")
    assert err is False and st["ready"] is True and "ding_x" in st["detail"]

    err, ident = _call(mcp, "mail_identity")
    assert err is False and ident == {"identity": "botding_x"}

    # 「上游」推了一条消息 → sink 落进本地队
    sink = DingTalkSink(client, state)
    sink.ingest_event(
        make_message(
            msg_id="msg_in_1",
            conversation_id="cid_chat7",
            msgtype="picture",
            content={"downloadCode": "dc_stub"},
        )
    )
    sink.ingest_event(make_message(msg_id="msg_in_2", conversation_id="cid_chat7", text="ping"))

    err, batch = _call(mcp, "mail_poll", {"cursor": ""})
    assert err is False
    assert len(batch["items"]) == 2
    first = batch["items"][0]
    assert first["from"] == "staff_1@user.dingtalk.local"
    assert first["attachments"][0]["bytes"]["kind"] == "base64"
    assert batch["items"][1]["text"] == "ping"
    assert batch["next_cursor"] == "2"

    err, receipt = _call(
        mcp,
        "mail_send",
        {"message_id": "m_7", "to": "staff_1@user.dingtalk.local", "subject": "", "text": "pong"},
    )
    assert err is False
    assert receipt["external_id"].startswith("dt:staff_1:qk_stub_")
    assert StubDingTalk.sent[0]["path"] == "/v1.0/robot/oToMessages/batchSend"
    assert StubDingTalk.sent[0]["body"]["userIds"] == ["staff_1"]
    assert json.loads(StubDingTalk.sent[0]["body"]["msgParam"]) == {"content": "pong"}
