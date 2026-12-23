"""钉钉开放平台的最小 HTTP 客户端（只碰协议层，不碰编排）。

凭据：`DINGTALK_CLIENT_ID` / `DINGTALK_CLIENT_SECRET` 从环境变量来（MCP 配置里 `${secret:...}` 展开的），
**不进任何工具参数** —— 契约里「凭据不进契约」那条。

两套 host / 两种 token（其实是同一个串，但「这叫法」别混）：

- `api.dingtalk.com`（新版 OpenAPI）—— 换 token、发机器人消息、换附件下载链接；
  请求头 `x-acs-dingtalk-access-token`。
- `oapi.dingtalk.com`（旧版）—— 传本地媒体（`/media/upload`），`access_token` 走 query。
  实测两边的 token 串是同一个，都从 `POST /v1.0/oauth2/accessToken` 拿。

错误分三档，跟契约的错误形状对齐（`kind ∈ {not_ready, retryable, fatal}`）：

| 上游 | kind | need |
|---|---|---|
| `invalidClientIdOrSecret`（Client ID / Secret 错） | not_ready | reauth |
| `InvalidAuthentication`（token 无效 —— 刷一次还是不行） | not_ready | reauth |
| 限流 429 / 90002 / 5xx / 网络错 / 超时 | retryable | — |
| 其它 4xx（`staffId.notExisted`、参数错…） | fatal | — |
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

import httpx

API_BASE = "https://api.dingtalk.com"
OAPI_BASE = "https://oapi.dingtalk.com"

CODE_TOKEN_INVALID = "InvalidAuthentication"
CODE_BAD_CREDENTIAL = "invalidClientIdOrSecret"
CODE_RATE_LIMITED = "90002"


class DingTalkError(Exception):
    """一次钉钉 API 调用的失败。`kind` 直接对应契约里的三档。"""

    def __init__(
        self,
        detail: str,
        *,
        kind: str = "retryable",
        need: str = "reauth",
        code: Any = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.kind = kind
        self.need = need
        self.code = code

    def contract_payload(self) -> dict[str, Any]:
        """契约里 `isError` 的那段 JSON。"""
        out: dict[str, Any] = {"kind": self.kind, "detail": self.detail}
        if self.kind == "not_ready":
            out["need"] = self.need
        return out


class DingTalkClient:
    """钉钉开放平台的同步薄封装：accessToken 缓存 + 发机器人消息 + 传/下附件。"""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        api_base: str | None = None,
        oapi_base: str | None = None,
        timeout: float = 30.0,
        http: httpx.Client | None = None,
    ) -> None:
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.api = (api_base or os.environ.get("LEGION_MAIL_DINGTALK_API_BASE") or API_BASE).rstrip("/")
        self.oapi = (oapi_base or os.environ.get("LEGION_MAIL_DINGTALK_OAPI_BASE") or OAPI_BASE).rstrip("/")
        self._timeout = timeout
        self._http = http or httpx.Client(timeout=timeout)
        self._lock = threading.RLock()
        self._token: str | None = None
        self._token_exp: float = 0.0

    @property
    def robot_code(self) -> str:
        """机器人编码 —— 企业自建应用的 robotCode 就是它的 Client ID（入站回调里的 `robotCode` 也是它）。"""
        return self.client_id

    # ───────────────────────── token ─────────────────────────

    def invalidate_token(self) -> None:
        with self._lock:
            self._token = None
            self._token_exp = 0.0

    def access_token(self) -> str:
        """`POST /v1.0/oauth2/accessToken` —— 缓存到过期前（钉钉给 expireIn 秒，提前两成换新的）。"""
        with self._lock:
            now = time.monotonic()
            if self._token and now < self._token_exp:
                return self._token
            try:
                resp = self._http.post(
                    f"{self.api}/v1.0/oauth2/accessToken",
                    json={"appKey": self.client_id, "appSecret": self.client_secret},
                    timeout=self._timeout,
                )
            except httpx.HTTPError as e:
                raise DingTalkError(f"accessToken 网络错误：{e}", kind="retryable") from e
            if resp.status_code >= 500:
                raise DingTalkError(f"accessToken 钉钉 {resp.status_code}", kind="retryable")
            if resp.status_code == 429:
                raise DingTalkError("accessToken 钉钉 429 限流", kind="retryable")
            try:
                data = resp.json()
            except ValueError as e:
                raise DingTalkError(f"accessToken 回了非 JSON（HTTP {resp.status_code}）") from e
            if not isinstance(data, dict):
                raise DingTalkError("accessToken 回了非对象的 JSON")
            token = data.get("accessToken")
            if not token:
                code = data.get("code")
                msg = str(data.get("message") or "")
                if code in (CODE_BAD_CREDENTIAL, CODE_TOKEN_INVALID):
                    raise DingTalkError(
                        f"钉钉拒了应用凭据（{code}）：{msg} —— 去开发者后台核对 Client ID / Client Secret，"
                        "并把机器人的「消息接收模式」设成 Stream 模式",
                        kind="not_ready",
                        need="reauth",
                        code=code,
                    )
                raise DingTalkError(
                    f"accessToken 被拒（{code}）：{msg}",
                    kind="fatal" if resp.status_code == 400 else "retryable",
                    code=code,
                )
            try:
                expire = int(data.get("expireIn") or 7200)
            except (TypeError, ValueError):
                expire = 7200
            self._token = str(token)
            self._token_exp = now + max(60.0, expire * 0.8)
            return self._token

    # ───────────────────────── 底层 ─────────────────────────

    @staticmethod
    def _error_from(code: Any, msg: str, what: str) -> DingTalkError:
        if code == CODE_RATE_LIMITED or str(code) == CODE_RATE_LIMITED:
            return DingTalkError(f"{what} 限流（{code}）：{msg}", kind="retryable", code=code)
        if code in (CODE_TOKEN_INVALID, CODE_BAD_CREDENTIAL):
            return DingTalkError(
                f"{what} token 无效（{code}）：{msg} —— 应用凭据可能被撤了",
                kind="not_ready",
                need="reauth",
                code=code,
            )
        return DingTalkError(f"{what} 被拒（{code}）：{msg}", kind="fatal", code=code)

    def _parse(self, what: str, resp: httpx.Response) -> dict[str, Any]:
        if resp.status_code >= 500:
            raise DingTalkError(f"{what} 钉钉 {resp.status_code}：{resp.text[:200]}", kind="retryable")
        if resp.status_code == 429:
            raise DingTalkError(f"{what} 钉钉 429 限流", kind="retryable")
        try:
            data = resp.json()
        except ValueError as e:
            raise DingTalkError(f"{what} 回了非 JSON（HTTP {resp.status_code}）") from e
        if not isinstance(data, dict):
            raise DingTalkError(f"{what} 回了非对象的 JSON")
        code = data.get("code")
        msg = str(data.get("message") or "")
        if resp.status_code < 400 and not code:
            return data
        raise self._error_from(code, msg, what)

    def _api(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """带 `x-acs-dingtalk-access-token` 的一次调用。InvalidAuthentication ⇒ 刷 token 重试一次（且只一次）。"""
        for attempt in (0, 1):
            token = self.access_token()
            try:
                resp = self._http.request(
                    method,
                    f"{self.api}{path}",
                    json=body,
                    headers={"x-acs-dingtalk-access-token": token},
                    timeout=timeout or self._timeout,
                )
            except httpx.HTTPError as e:
                raise DingTalkError(f"{path} 网络错误：{e}", kind="retryable") from e
            try:
                return self._parse(path, resp)
            except DingTalkError as e:
                if e.code == CODE_TOKEN_INVALID and attempt == 0:
                    self.invalidate_token()
                    continue
                raise
        raise DingTalkError(
            f"{path} token 重试之后仍然失败", kind="not_ready", need="reauth"
        )  # pragma: no cover

    # ───────────────────────── 读 ─────────────────────────

    def download_media(self, download_code: str) -> tuple[bytes, str | None]:
        """`downloadCode` → 临时下载链接 → 字节。返回 (内容, content-type)。"""
        data = self._api(
            "POST",
            "/v1.0/robot/messageFiles/download",
            body={"robotCode": self.client_id, "downloadCode": download_code},
        )
        url = data.get("downloadUrl")
        if not url:
            raise DingTalkError("messageFiles/download 回了但没有 downloadUrl", kind="fatal")
        try:
            resp = self._http.get(str(url), timeout=120.0)
        except httpx.HTTPError as e:
            raise DingTalkError(f"下载附件网络错误：{e}", kind="retryable") from e
        if resp.status_code >= 500 or resp.status_code == 429:
            raise DingTalkError(f"下载附件 HTTP {resp.status_code}", kind="retryable")
        if resp.status_code >= 400:
            raise DingTalkError(f"下载附件 HTTP {resp.status_code}", kind="fatal")
        return resp.content, resp.headers.get("content-type")

    # ───────────────────────── 写 ─────────────────────────

    def send_robot_message(
        self,
        target: tuple[str, str],
        msg_key: str,
        msg_param: dict[str, Any],
    ) -> dict[str, Any]:
        """发一条机器人消息 → 钉钉的响应（含 `processQueryKey`，就是那张回执）。

        `target` 是 `("user", staffId)` 或 `("group", openConversationId)`：
        单聊走 `oToMessages/batchSend`，群聊走 `groupMessages/send`。
        """
        kind, ident = target
        body: dict[str, Any] = {
            "robotCode": self.client_id,
            "msgKey": msg_key,
            "msgParam": json.dumps(msg_param, ensure_ascii=False),
        }
        if kind == "group":
            path = "/v1.0/robot/groupMessages/send"
            body["openConversationId"] = ident
        elif kind == "user":
            path = "/v1.0/robot/oToMessages/batchSend"
            body["userIds"] = [ident]
        else:
            raise DingTalkError(f"不认识的目标类型 {kind!r}", kind="fatal")
        return self._api("POST", path, body=body)

    def send_text(self, target: tuple[str, str], text: str) -> dict[str, Any]:
        return self.send_robot_message(target, "sampleText", {"content": text})

    def send_image(self, target: tuple[str, str], media_id: str) -> dict[str, Any]:
        return self.send_robot_message(target, "sampleImageMsg", {"photoURL": media_id})

    def send_file(
        self, target: tuple[str, str], media_id: str, *, file_name: str, file_type: str
    ) -> dict[str, Any]:
        return self.send_robot_message(
            target,
            "sampleFile",
            {"mediaId": media_id, "fileName": file_name, "fileType": file_type},
        )

    def upload_media(self, path: str, *, media_type: str = "file") -> str:
        """`oapi /media/upload`（`type=image|file`）→ `media_id`（形如 `@lADP...`，那个 `@` 要留着）。"""
        name = os.path.basename(path)
        for attempt in (0, 1):
            token = self.access_token()
            try:
                with open(path, "rb") as fh:
                    resp = self._http.post(
                        f"{self.oapi}/media/upload",
                        params={"access_token": token, "type": media_type},
                        files={"media": (name, fh)},
                        timeout=120.0,
                    )
            except httpx.HTTPError as e:
                raise DingTalkError(f"上传媒体 {name} 网络错误：{e}", kind="retryable") from e
            except OSError as e:
                raise DingTalkError(f"上传媒体 {name} 读文件失败：{e}", kind="fatal") from e
            if resp.status_code >= 500 or resp.status_code == 429:
                raise DingTalkError(f"上传媒体 {name} 钉钉 {resp.status_code}", kind="retryable")
            try:
                data = resp.json()
            except ValueError as e:
                raise DingTalkError(f"上传媒体 {name} 回了非 JSON（HTTP {resp.status_code}）") from e
            if not isinstance(data, dict):
                raise DingTalkError(f"上传媒体 {name} 回了非对象的 JSON")
            errcode = data.get("errcode")
            if errcode in (0, "0") and data.get("media_id"):
                return str(data["media_id"])
            if errcode in (40014, "40014") and attempt == 0:
                self.invalidate_token()
                continue
            if errcode in (40014, "40014"):
                raise DingTalkError(
                    f"上传媒体 {name} token 无效（{errcode}）—— 应用凭据可能被撤了",
                    kind="not_ready",
                    need="reauth",
                    code=errcode,
                )
            raise DingTalkError(
                f"上传媒体 {name} 被拒（errcode {errcode}）：{data.get('errmsg') or ''}",
                kind="fatal",
                code=errcode,
            )
        raise DingTalkError(
            f"上传媒体 {name} token 重试之后仍然失败", kind="not_ready", need="reauth"
        )  # pragma: no cover
