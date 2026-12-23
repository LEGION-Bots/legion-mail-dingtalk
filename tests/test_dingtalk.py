"""`dingtalk.py` —— 协议层的错误分类与请求形状（httpx.MockTransport，不打网络）。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from legion_mail_dingtalk.dingtalk import DingTalkClient, DingTalkError

API = "https://api.dingtalk.com"
OAPI = "https://oapi.dingtalk.com"


class Recorder:
    """一个最小的钉钉路由：记下每次请求，按 path 回不同 payload。"""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.token_calls = 0
        self.token_responses: list[httpx.Response] = []
        self.handlers: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        path = request.url.path
        if path.endswith("/v1.0/oauth2/accessToken"):
            self.token_calls += 1
            if self.token_responses:
                return self.token_responses.pop(0)
            return httpx.Response(200, json={"accessToken": "t-ok", "expireIn": 7200})
        fn = self.handlers.get(path)
        if fn is None:
            return httpx.Response(404, json={"code": "NotFound", "message": "no route"})
        return fn(request)


def _client(rec: Recorder) -> DingTalkClient:
    http = httpx.Client(transport=httpx.MockTransport(rec))
    return DingTalkClient("ding_x", "sec_x", api_base=API, oapi_base=OAPI, http=http)


# ───────────────────────── token ─────────────────────────


def test_token_is_cached_between_calls():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        200, json={"processQueryKey": "qk_1"}
    )
    c = _client(rec)
    c.send_text(("user", "staff_1"), "a")
    c.send_text(("user", "staff_1"), "b")
    assert rec.token_calls == 1


def test_token_rejected_is_not_ready_reauth():
    rec = Recorder()
    rec.token_responses = [
        httpx.Response(
            400, json={"code": "invalidClientIdOrSecret", "message": "无效的clientId或者clientSecret"}
        )
    ]
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.access_token()
    assert ei.value.kind == "not_ready"
    assert ei.value.need == "reauth"
    assert ei.value.code == "invalidClientIdOrSecret"


def test_token_network_error_is_retryable():
    def boom(request):
        raise httpx.ConnectError("no route", request=request)

    http = httpx.Client(transport=httpx.MockTransport(boom))
    c = DingTalkClient("ding_x", "sec_x", api_base=API, oapi_base=OAPI, http=http)
    with pytest.raises(DingTalkError) as ei:
        c.access_token()
    assert ei.value.kind == "retryable"


def test_token_500_is_retryable():
    rec = Recorder()
    rec.token_responses = [httpx.Response(502, text="bad gateway")]
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.access_token()
    assert ei.value.kind == "retryable"


# ───────────────────────── 发消息 ─────────────────────────


def test_send_text_to_user_posts_to_batch_send():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        200, json={"processQueryKey": "qk_9", "invalidStaffIdList": []}
    )
    c = _client(rec)
    out = c.send_text(("user", "staff_1"), "你好")
    assert out["processQueryKey"] == "qk_9"
    req = rec.calls[-1]
    assert req.url.host == "api.dingtalk.com"
    assert req.headers["x-acs-dingtalk-access-token"] == "t-ok"
    body = json.loads(req.content)
    assert body["robotCode"] == "ding_x"
    assert body["userIds"] == ["staff_1"]
    assert body["msgKey"] == "sampleText"
    assert json.loads(body["msgParam"]) == {"content": "你好"}


def test_send_text_to_group_posts_to_group_messages_send():
    rec = Recorder()
    rec.handlers["/v1.0/robot/groupMessages/send"] = lambda r: httpx.Response(
        200, json={"processQueryKey": "qk_group"}
    )
    c = _client(rec)
    c.send_text(("group", "cid_abc"), "群里好")
    body = json.loads(rec.calls[-1].content)
    assert body["openConversationId"] == "cid_abc"
    assert "userIds" not in body
    assert body["msgKey"] == "sampleText"


def test_token_invalid_refreshes_once_and_retries():
    rec = Recorder()
    state = {"sent": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["sent"] += 1
        if state["sent"] == 1:
            return httpx.Response(
                400, json={"code": "InvalidAuthentication", "message": "不合法的access_token"}
            )
        return httpx.Response(200, json={"processQueryKey": "qk_ok"})

    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = handler
    c = _client(rec)
    out = c.send_text(("user", "staff_1"), "hi")
    assert out["processQueryKey"] == "qk_ok"
    assert state["sent"] == 2
    assert rec.token_calls == 2  # 第一次记得的 token 被作废，重取了一次


def test_token_invalid_twice_is_not_ready():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        400, json={"code": "InvalidAuthentication", "message": "不合法的access_token"}
    )
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.send_text(("user", "staff_1"), "hi")
    assert ei.value.kind == "not_ready"
    assert ei.value.need == "reauth"


def test_bad_staff_id_is_fatal():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        400, json={"code": "staffId.notExisted", "message": "staff 不存在"}
    )
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.send_text(("user", "nope"), "hi")
    assert ei.value.kind == "fatal"
    assert ei.value.code == "staffId.notExisted"


def test_rate_limited_is_retryable():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        400, json={"code": "90002", "message": "rate limited"}
    )
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.send_text(("user", "staff_1"), "hi")
    assert ei.value.kind == "retryable"


def test_429_is_retryable():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(429, text="too many")
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.send_text(("user", "staff_1"), "hi")
    assert ei.value.kind == "retryable"


def test_500_is_retryable():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(503, text="busy")
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.send_text(("user", "staff_1"), "hi")
    assert ei.value.kind == "retryable"


# ───────────────────────── 附件 ─────────────────────────


def test_upload_media_posts_multipart_to_oapi_and_returns_media_id():
    rec = Recorder()
    rec.handlers["/media/upload"] = lambda r: httpx.Response(
        200, json={"errcode": 0, "errmsg": "ok", "media_id": "@lADP_abc"}
    )
    c = _client(rec)
    mid = c.upload_media(__file__, media_type="file")
    assert mid == "@lADP_abc"
    req = rec.calls[-1]
    assert req.url.host == "oapi.dingtalk.com"
    assert req.url.params["type"] == "file"
    assert req.url.params["access_token"] == "t-ok"
    assert b"media" in req.content


def test_upload_media_error_is_fatal():
    rec = Recorder()
    rec.handlers["/media/upload"] = lambda r: httpx.Response(
        200, json={"errcode": 40004, "errmsg": "media type invalid"}
    )
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.upload_media(__file__, media_type="file")
    assert ei.value.kind == "fatal"
    assert ei.value.code == 40004


def test_upload_media_invalid_token_refreshes_and_retries():
    rec = Recorder()
    state = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(200, json={"errcode": 40014, "errmsg": "invalid token"})
        return httpx.Response(200, json={"errcode": 0, "media_id": "@m_ok"})

    rec.handlers["/media/upload"] = handler
    c = _client(rec)
    assert c.upload_media(__file__, media_type="image") == "@m_ok"
    assert state["n"] == 2
    assert rec.token_calls == 2


def test_send_image_uses_sample_image_msg_with_photo_url():
    rec = Recorder()
    rec.handlers["/v1.0/robot/oToMessages/batchSend"] = lambda r: httpx.Response(
        200, json={"processQueryKey": "qk_img"}
    )
    c = _client(rec)
    c.send_image(("user", "staff_1"), "@lADP_abc")
    body = json.loads(rec.calls[-1].content)
    assert body["msgKey"] == "sampleImageMsg"
    assert json.loads(body["msgParam"]) == {"photoURL": "@lADP_abc"}


def test_send_file_uses_sample_file_with_media_id_name_type():
    rec = Recorder()
    rec.handlers["/v1.0/robot/groupMessages/send"] = lambda r: httpx.Response(
        200, json={"processQueryKey": "qk_file"}
    )
    c = _client(rec)
    c.send_file(("group", "cid_1"), "@m_1", file_name="报告.pdf", file_type="pdf")
    body = json.loads(rec.calls[-1].content)
    assert body["msgKey"] == "sampleFile"
    assert json.loads(body["msgParam"]) == {"mediaId": "@m_1", "fileName": "报告.pdf", "fileType": "pdf"}


def test_download_media_resolves_url_then_gets_bytes():
    rec = Recorder()
    rec.handlers["/v1.0/robot/messageFiles/download"] = lambda r: httpx.Response(
        200, json={"downloadUrl": "https://dl.example/x.bin"}
    )
    rec.handlers["/x.bin"] = lambda r: httpx.Response(
        200, content=b"hello bytes", headers={"content-type": "text/plain"}
    )
    c = _client(rec)
    data, ctype = c.download_media("code_1")
    assert data == b"hello bytes"
    assert ctype == "text/plain"
    # 第一次 POST 带的是 robotCode + downloadCode
    post = [r for r in rec.calls if r.url.path == "/v1.0/robot/messageFiles/download"][0]
    body = json.loads(post.content)
    assert body == {"robotCode": "ding_x", "downloadCode": "code_1"}


def test_download_media_missing_url_is_fatal():
    rec = Recorder()
    rec.handlers["/v1.0/robot/messageFiles/download"] = lambda r: httpx.Response(200, json={})
    c = _client(rec)
    with pytest.raises(DingTalkError) as ei:
        c.download_media("code_1")
    assert ei.value.kind == "fatal"
