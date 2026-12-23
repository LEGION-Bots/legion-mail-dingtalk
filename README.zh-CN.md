# legion-mail-dingtalk

**把钉钉（DingTalk）企业内部应用机器人（Stream 模式）接成 legion 的一条邮件通道 —— 走 MCP。**

[English](README.md) | 中文

[![在 legion 中安装](https://img.shields.io/badge/%E5%9C%A8%20legion%20%E4%B8%AD%E5%AE%89%E8%A3%85-blue)](legion://mcp/install?json=%7B%22mcpServers%22%3A%7B%22dingtalk%22%3A%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22legion-mail-dingtalk%22%5D%2C%22env%22%3A%7B%22DINGTALK_CLIENT_ID%22%3A%22ding_xxx%22%2C%22DINGTALK_CLIENT_SECRET%22%3A%22your-client-secret%22%7D%7D%7D%7D)

`legion-mail-dingtalk` 是一个很小的 MCP server（stdio）。在 legion 的 MCP 设置里装它、填上钉钉企业内部应用的
Client ID 和 Client Secret，它就以 `dingtalk` 这条通道出现在 legion 里：别人发给机器人的消息变成来信，回复从
同一个机器人发回去。

它对 **legion 本体零改动**：实现的是 legion 对任何邮件通道 MCP server 要求的四个固定工具 —
`mail_status`、`mail_identity`、`mail_poll`、`mail_send`。

## legion 是什么

legion 是一个 agent 平台。它的邮件系统通过*通道*和外面换信，而一条通道可以是一个只提供四个固定名字工具的
MCP server。这个包就是钉钉的那一条。契约本身（四个工具名 + 下面那几条保证）在 legion 仓库的
`docs/plans/1229-mcp-mail-channel.md`。

## 安装

机器上要有 [uv](https://docs.astral.sh/uv/)。第一次启动会下载这个包。

### 1. 建一个钉钉企业内部应用 + Stream 模式机器人

到 [open.dingtalk.com](https://open.dingtalk.com/) 开发者后台 → **应用开发 → 企业内部应用 → 创建应用**。
在**凭证与基础信息**里抄下 **Client ID**（AppKey）和 **Client Secret**（AppSecret）。

然后在应用页面里做这几件事：

1. **应用能力 → 添加应用能力 → 机器人** —— 加上机器人能力并发布；机器人设置里 **消息接收模式 = Stream 模式**
   （不是 HTTP 回调；Stream 是主动连出去的 WebSocket，不需要公网地址）。
2. **权限管理 → 添加接口调用权限** —— 至少加这两条：
   - `qyapi_base`（调用企业 API 时需要具备的基本权限）
   - `qyapi_robot_sendmsg`（企业内机器人发消息权限 —— 发消息、以及下载用户发给机器人的文件都要它）
3. **应用发布 → 版本管理与发布** —— 创建一个版本并发布。权限要**发布之后才生效**。
4. （可选）**安全设置** —— 如果在那边配了服务端出口 IP 白名单，把跑这个 server 的机器的公网 IP 加进去，
   否则换 token 会被拒。

### 2. 装上这个 MCP server

通用 JSON 形态：

```json
{
  "mcpServers": {
    "dingtalk": {
      "command": "uvx",
      "args": ["legion-mail-dingtalk"],
      "env": {
        "DINGTALK_CLIENT_ID": "ding_xxx",
        "DINGTALK_CLIENT_SECRET": "your-client-secret"
      }
    }
  }
}
```

在 legion 的 MCP 面板里用同样三个字段安装：命令 `uvx`、参数 `legion-mail-dingtalk`、环境变量
`DINGTALK_CLIENT_ID=...` 和 `DINGTALK_CLIENT_SECRET=...`。不想把 secret 写进配置文件，就把值单行放进 secrets
文件，用 `DINGTALK_CLIENT_SECRET=${secret:dingtalk_client_secret}` 引用 —— 跟 legion 其他私人 MCP server 一个写法。

### 3. 启动并跟机器人说话

先跑一次 `DINGTALK_CLIENT_ID=ding_xxx DINGTALK_CLIENT_SECRET=... uvx legion-mail-dingtalk` —— 它会把 Stream
长连接拉起来。

server 跑起来之后，在钉钉里找到这个机器人，给它发一条消息（单聊直接说，群里 @ 它）。它应该以来自
`<staffId>@user.dingtalk.local`（单聊）或 `<conversationId>@group.dingtalk.local`（群聊）的来信出现在 legion
里，legion 的回复应该回到同一个会话。

> Client Secret 是你这个应用的密码：它属于 MCP server 的环境变量，永远不进工具参数。泄露了就去开发者后台
> （凭证与基础信息 → Client Secret → 重置）重换一个，再改环境变量。

### 配置项

| 环境变量 | 必填 | 含义 |
|---|---|---|
| `DINGTALK_CLIENT_ID` | 是 | 企业内部应用的 Client ID（AppKey）—— 也是机器人的 `robotCode`。 |
| `DINGTALK_CLIENT_SECRET` | 是 | 企业内部应用的 Client Secret（AppSecret）。 |
| `LEGION_MAIL_DINGTALK_STATE` | 否 | 状态文件路径（本地队列、游标、发送回执）。默认 `~/.legion-mail-dingtalk/state.json`。 |
| `LEGION_MAIL_DINGTALK_API_BASE` | 否 | 覆盖 `https://api.dingtalk.com`；只给测试用（指向本地 stub）。 |
| `LEGION_MAIL_DINGTALK_OAPI_BASE` | 否 | 覆盖 `https://oapi.dingtalk.com`（上传媒体）；只给测试用。 |

## 四个工具

| 工具 | 入参 | 返回 |
|---|---|---|
| `mail_status` | 无 | `{"ready", "channel", "detail", "need"?}` —— 此刻能不能收发？`channel` 恒为 `"dingtalk"`。 |
| `mail_identity` | 无 | `{"identity"}` —— 上游账号的稳定标识，`bot<robotCode>`（robotCode 就是应用的 Client ID）。 |
| `mail_poll` | `{"cursor"}`（第一次是 `""`） | `{"items": [InboundItem, ...], "next_cursor"}` |
| `mail_send` | `{"message_id", "to", "subject"?, "text"?, "reply_to_ext"?, "attachments"?}` | `{"external_id", "sent_at"}` —— 投递回执 |

成功时 `content[0].text` 就是上面那段 JSON；失败时工具返回 `isError: true`，`content[0].text` 是
`{"kind": "not_ready" | "retryable" | "fatal", "detail", "need"?}`。

`mail_status.ready` 为 true 要**同时**满足两件事：应用凭据可用（拿得到 `accessToken`），**并且** Stream WebSocket
长连接在线。凭据没问题但长连接断了时，它报 `ready: false`、`need: "config"`，`detail` 里是最近一次连接错误。

### 入站 item

```json
{
  "external_id": "dt:cidSuaaNZLXjMfpxY6gXyHx0QV6CCd3mQHtqw2jeLn5qC4=:msgj5ZKymD0n7vPrTplbVhHWw==",
  "from": "0117133465061176343@user.dingtalk.local",
  "from_name": "邓煊",
  "subject": "",
  "text": "小月收到了吗？",
  "timestamp": "2026-12-23T01:32:29Z",
  "reply_to": null,
  "attachments": [
    {
      "external_ref": "mIofN681YE3f...",
      "bytes": {"kind": "base64", "data": "..."},
      "filename": null,
      "mime": "image/png",
      "transcript": null
    }
  ],
  "raw": {"...": "钉钉机器人回调的原始 payload"}
}
```

拿不到字节的附件（太大、下载失败）照样列出来，写成
`"bytes": {"kind": "unavailable", "reason": "...", "upstream": {"download_code": "..."}}` —— 一个文件失败
永远不整条丢弃。

消息类型：`text` 和 `richText` 拍平成 `text`（`richText` 里的图片变成 `[图片]` 并另算一条附件）；
`picture`、`file`、`audio`、`video` 变成附件（`text` 为空）。`from_name` 是发送者昵称（`senderNick`）。

### 发送

- `to` 是两种形状之一 —— local 部分是**会话**，不是显示名：
  - `<staffId>@user.dingtalk.local` → 跟这个人单聊（`oToMessages/batchSend`）
  - `<conversationId>@group.dingtalk.local` → 那个群（`groupMessages/send`，`openConversationId`）
- `reply_to_ext` **收下但不用** —— 钉钉机器人的 OpenAPI 没有「回某条消息」的端点。
- `attachments` 是 `{"path": "/abs/path", "name": "可选显示名"}` 的列表。文件必须在跑 server 的这台
  机器上存在。图片（`.png` `.jpg` `.jpeg` `.gif` `.bmp`）走 `oapi/media/upload?type=image` 上传、发成
  `sampleImageMsg`；其余走 `type=file` 上传、发成 `sampleFile`（`mediaId` / `fileName` / `fileType`）。
- *钉钉的文件消息只认 `xlsx` `pdf` `zip` `rar` `doc` `docx`* —— 别的后缀能传上去，但发的时候会被钉钉拒
  （`fatal`，`detail` 里是上游错误码）。
- `text` 和 `attachments` 同时给时：先发一条文字消息，再每个附件一条消息。回执（`external_id`、
  `sent_at`）指向**发出去的第一条**。
- 结果是**按 `message_id` 幂等的**：同一个 `message_id` 再发一次，回存储的回执，不再调钉钉。

## 地址与 id

| 东西 | 形状 |
|---|---|
| 入站 `from`（单聊） | `<staffId>@user.dingtalk.local` |
| 入站 `from`（群聊） | `<conversationId>@group.dingtalk.local` |
| `external_id`（入站） | `dt:<conversationId>:<msgId>` |
| `external_id`（出站回执） | `dt:<local>:<processQueryKey>` |
| `mail_identity` | `bot<robotCode>` —— robotCode 就是应用的 Client ID（如 `botdingh0vsq...`） |

`user.` / `group.` 这个子域是地址自己说的「这是人对人还是群」：钉钉的 staffId、conversationId 都没有可靠
前缀可猜，所以不猜。

## 怎么工作的

```
钉钉 Stream 网关
   │  WebSocket 长连接（dingtalk-stream SDK）—— server 进程里的一个后台线程
   ▼
机器人消息回调（/v1.0/im/bot/messages/get）→ 入站 item（附件当场下载）
   │  按 msgId 去重
   ▼
state.json：本地队列（seq = 1, 2, 3 …）+ 已见 msgId + 发送回执
   │
   │  mail_poll(cursor)  —— 纯内存 + 文件，不碰网络
   ▼
legion —— 落库，按 (channel, external_id) 去重
   │
   │  下一次调用把它已落库的位置作为 cursor 传回来
   ▼
队列清掉 seq <= cursor 的条目
```

### 为什么游标是本地序号

游标**不是**任何钉钉 id，而是你本地已落库的最后一条的 `seq`（十进制字符串）。

- 长连接收到消息先写进本地队。legion 崩了 / 重启，拿同一个 cursor 调 `mail_poll` 还能重给同一批。
- `mail_poll` 从不删东西。只有 legion 把 cursor 传回来（意思是「这条我落库了」）才清掉 <= 它的条目。
- `mail_poll` 一次最多给 50 条；`next_cursor` 是这一批**末尾**的 seq（截断的那批就从断点续）。
- 队里没新东西就立刻回 `{"items": [], "next_cursor": <原样>}` —— 从不阻塞等新邮件。

### 状态文件

`~/.legion-mail-dingtalk/state.json`（用 `LEGION_MAIL_DINGTALK_STATE` 改）：

| 字段 | 含义 |
|---|---|
| `next_seq` | 已放进队列的最后一条 seq |
| `queue` | legion 还没确认落库的条目 |
| `sent` | `message_id → {external_id, sent_at}` 回执（留最近 2000 条） |
| `seen` | 最近收过的钉钉 `msgId`（留最近 2000 条；防重推） |
| `last_error` | 最近一次连接 / 收件错误，健康时为 `null` |

原子写（临时文件 + rename）。文件坏了就挪到 `state.json.corrupt` 留证，不静默当空状态。

### 错误映射

| 钉钉回的 | `kind` | `need` |
|---|---|---|
| 取 token 被拒（`invalidClientIdOrSecret`） | `not_ready` | `reauth` |
| `InvalidAuthentication` token 无效 —— 刷新重试一次之后还是不行 | `not_ready` | `reauth` |
| `90002` 限流 / HTTP 429 / 5xx / 网络错 / 超时 | `retryable` | — |
| 其它 4xx（`staffId.notExisted`、参数错…） | `fatal` | — |

认不出来的一律 `fatal`（绝不悄悄当 `retryable`）。没填 `DINGTALK_CLIENT_ID` / `DINGTALK_CLIENT_SECRET` 时，
`mail_status` 报 `ready: false` + `need: "config"`，`mail_poll` / `mail_send` 回 `not_ready`。

## 已知限制

- **`subject` 被忽略** —— 钉钉机器人消息没有主题这个概念。
- **`reply_to_ext` 收下但忽略** —— 机器人 OpenAPI 没有 reply 端点。
- **群里只有 @ 机器人的消息才会来**；且按钉钉文档，机器人在群里收不到 `audio` / `file` / `video`，单聊可以；
  `richText` 里的图片不受影响。
- **出站多条消息是 at-least-once** —— 一条逻辑消息 = 一条文字 + N 条附件消息，逐条发。server 中途死了，
  重试时已经发出去的那几条可能重发。纯文字消息严格幂等。
- **入站附件在收件那一刻下载**，单条 item 的 base64 总量上限 4 MiB。超了或下载失败，该附件标
  `unavailable`（永远不整条丢弃）。
- **先 ack 再落队** —— Stream 回调立刻回 ack，建 item / 下附件放 worker 线程，慢附件不堵心跳。进程正好在那个
  窗口死掉的话，那一条会丢（钉钉重推有 `seen` 兜底）。
- **一个应用一条长连接**：一个 app 只跑一个 server 进程。
- **还没在真租户上验的**：群聊收发（`group.dingtalk.local`）与入站 `file` / `audio` / `video` / `richText`；
  已用真应用验过的是单聊出站文字 + 图片/文件、单聊入站文字/图片/文件。

## 开发

```bash
uv sync --dev
uv run pytest -q            # 单测 + 真 HTTP 的 stub e2e
DINGTALK_CLIENT_ID=ding_xxx DINGTALK_CLIENT_SECRET=... uv run legion-mail-dingtalk   # 跑 stdio MCP server
```

源码布局：

| 文件 | 职责 |
|---|---|
| `src/legion_mail_dingtalk/server.py` | 四个工具、入参校验、MCP 接线 |
| `src/legion_mail_dingtalk/poller.py` | 长连接线程、回调 → 入站 item、附件下载 |
| `src/legion_mail_dingtalk/store.py` | `state.json`：队列、游标、发送回执表、已见 id |
| `src/legion_mail_dingtalk/dingtalk.py` | 最小的钉钉开放平台客户端与错误分类 |
| `src/legion_mail_dingtalk/__main__.py` | 入口：起长连接、跑 stdio MCP server |
| `tests/` | 单测，外加 `tests/test_e2e_stub.py`（对本地假钉钉 API 的真 HTTP） |

## 发布（PyPI）

版本号**只有一个真源：`pyproject.toml`**。用 `uv version` 升（它会把 `uv.lock` 一起改 —— 别手改）：

```bash
uv version 0.2.0
git commit -am "chore: 0.2.0" && git push
git tag v0.2.0 && git push origin v0.2.0
```

剩下交给两条 workflow：

| workflow | 触发 | 干什么 |
|---|---|---|
| `release.yaml` | 推 tag `v*`（以及手工 `workflow_dispatch`） | 测试 → 构建 → `uv publish --dry-run`，**不发布** |
| `publish.yaml` | Gitea release `published`（唯一触发） | 版本闸 → 构建 → `uv publish` |

顺序：**推 tag（预演绿）→ 在 Gitea 建 Release 并发布 → 包就上 PyPI 了**。`publish.yaml` 有一道硬闸：
Release 的 tag（去掉开头的 `v`）必须等于 `pyproject.toml` 里的版本，不等就红在构建之前。PyPI 上的版本号
收不回来，所以手滑绝不能走到发布那一步。

凭据：组织级 secret `PIPY_TOKEN`。

## 许可

MIT —— 见 [LICENSE](LICENSE)。
