"""测试用的假钉钉客户端 + 消息工厂 —— 跟 `DingTalkClient` 同一套方法名，不打网络。"""

from __future__ import annotations

from typing import Any

from legion_mail_dingtalk.dingtalk import DingTalkError


class FakeDingTalk:
    def __init__(self, client_id: str = "ding_fake") -> None:
        self.client_id = client_id
        self.client_secret = "sec_fake"
        self.sent: list[dict[str, Any]] = []
        self.uploads_image: list[str] = []
        self.uploads_file: list[str] = []
        self.resources: dict[str, tuple[bytes, str | None]] = {}
        self.fail_token: DingTalkError | None = None
        self.fail_send: DingTalkError | None = None
        self.fail_download: DingTalkError | None = None
        self._next = 5000

    @property
    def robot_code(self) -> str:
        return self.client_id

    # ───── 读 ─────

    def access_token(self) -> str:
        if self.fail_token is not None:
            raise self.fail_token
        return "t-ok"

    def download_media(self, download_code: str) -> tuple[bytes, str | None]:
        if self.fail_download is not None:
            raise self.fail_download
        if download_code not in self.resources:
            raise DingTalkError(f"资源 {download_code} 不存在", kind="retryable")
        return self.resources[download_code]

    # ───── 写 ─────

    def send_robot_message(
        self, target: tuple[str, str], msg_key: str, msg_param: dict[str, Any]
    ) -> dict[str, Any]:
        if self.fail_send is not None:
            raise self.fail_send
        self._next += 1
        m = {
            "target": target,
            "msg_key": msg_key,
            "msg_param": msg_param,
            "processQueryKey": f"qk_out_{self._next}",
        }
        self.sent.append(m)
        return m

    def send_text(self, target: tuple[str, str], text: str) -> dict[str, Any]:
        return self.send_robot_message(target, "sampleText", {"content": text})

    def send_image(self, target: tuple[str, str], media_id: str) -> dict[str, Any]:
        return self.send_robot_message(target, "sampleImageMsg", {"photoURL": media_id})

    def send_file(
        self, target: tuple[str, str], media_id: str, *, file_name: str, file_type: str
    ) -> dict[str, Any]:
        return self.send_robot_message(
            target, "sampleFile", {"mediaId": media_id, "fileName": file_name, "fileType": file_type}
        )

    def upload_media(self, path: str, *, media_type: str = "file") -> str:
        if media_type == "image":
            self.uploads_image.append(path)
            return f"@img_media_{len(self.uploads_image)}"
        self.uploads_file.append(path)
        return f"@file_media_{len(self.uploads_file)}"


def make_message(
    *,
    msg_id: str = "msg_1",
    conversation_id: str = "cid_chat1",
    conversation_type: str = "1",
    sender_staff_id: str = "staff_1",
    sender_id: str = "$:LWCP_v1:$sender1",
    sender_nick: str = "测试用户",
    text: str = "hello",
    msgtype: str = "text",
    content: dict[str, Any] | None = None,
    create_at: int = 1734955200000,
    robot_code: str = "ding_fake",
) -> dict[str, Any]:
    """一条机器人 Stream 回调的 `data`，跟钉钉推过来那个 dict 同形。"""
    data: dict[str, Any] = {
        "msgId": msg_id,
        "msgtype": msgtype,
        "senderId": sender_id,
        "senderStaffId": sender_staff_id,
        "senderNick": sender_nick,
        "conversationType": conversation_type,
        "conversationId": conversation_id,
        "robotCode": robot_code,
        "createAt": create_at,
        "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=x",
        "sessionWebhookExpiredTime": create_at + 5400000,
    }
    if msgtype == "text":
        data["text"] = {"content": text}
    if content is not None:
        data["content"] = content
    return data
