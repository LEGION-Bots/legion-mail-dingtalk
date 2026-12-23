# legion-mail-dingtalk

**Connect a DingTalk (钉钉) enterprise internal-app bot to legion as a mail channel — over MCP.**

English | [中文](README.zh-CN.md)

[![Install in legion](https://img.shields.io/badge/Install%20in%20legion-blue)](legion://mcp/install?json=%7B%22mcpServers%22%3A%7B%22dingtalk%22%3A%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22legion-mail-dingtalk%22%5D%2C%22env%22%3A%7B%22DINGTALK_CLIENT_ID%22%3A%22ding_xxx%22%2C%22DINGTALK_CLIENT_SECRET%22%3A%22your-client-secret%22%7D%7D%7D%7D)

`legion-mail-dingtalk` is a small MCP server (stdio). Installed in legion's MCP settings with a
DingTalk enterprise app's Client ID / Client Secret, it shows up in legion as a `dingtalk` channel:
messages people send to your bot arrive as incoming mail, and replies go back out through the same
bot.

It needs **no changes to legion itself**: it implements the four fixed tools legion expects from any
mail-channel MCP server — `mail_status`, `mail_identity`, `mail_poll`, `mail_send`.

## What is legion?

legion is an agent platform. Its mail system exchanges messages with the outside world through
*channels*, and a channel can be an MCP server offering four tools with fixed names. This package is
such a server for DingTalk. The contract itself — the four tool names and the guarantees listed
below — lives in the legion repository at `docs/plans/1229-mcp-mail-channel.md`.

## Install

You need [uv](https://docs.astral.sh/uv/) on the machine. The first start downloads the package.

### 1. Create a DingTalk enterprise internal app with a Stream-mode bot

On [open.dingtalk.com](https://open.dingtalk.com/) → developer console → **应用开发 → 企业内部应用 →
创建应用**. In **基础信息 / 凭证与基础信息** copy the **Client ID** (AppKey) and the **Client Secret**
(AppSecret).

Then, on the app's page:

1. **应用能力 → 添加应用能力 → 机器人** — add the bot capability and publish the bot.
   In the bot's settings set **消息接收模式 = Stream 模式** (not HTTP callback; Stream is an
   outbound WebSocket, so no public URL is needed).
2. **权限管理 → 添加接口调用权限** — add at least:
   - `qyapi_base` (calling enterprise APIs — basic permission)
   - `qyapi_robot_sendmsg` (企业内机器人发消息权限 — sending bot messages, and downloading files
     that users send to the bot)
3. **应用发布 → 版本管理与发布** — create a version and publish it. Permissions take effect after
   the version is published.
4. (Optional) **安全设置** — if you configure a server IP whitelist there, add the public IP of the
   machine running this server, or DingTalk will reject the token requests.

### 2. Add the MCP server

Generic JSON form:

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

In legion's MCP panel, install with the same three fields: command `uvx`, argument
`legion-mail-dingtalk`, environment `DINGTALK_CLIENT_ID=...` and `DINGTALK_CLIENT_SECRET=...`. To
keep the secret out of the config file, put it in a secrets file (one line, the value only) and
reference it as `DINGTALK_CLIENT_SECRET=${secret:dingtalk_client_secret}` — the same way legion's
other private MCP servers are configured.

### 3. Start it and talk to the bot

Run `DINGTALK_CLIENT_ID=ding_xxx DINGTALK_CLIENT_SECRET=... uvx legion-mail-dingtalk` once — it
opens the Stream long connection right away.

After the server is running, find the bot in DingTalk and send it a message (direct chat, or @ it in
a group). It should show up in legion as incoming mail from `<staffId>@user.dingtalk.local` (or
`<conversationId>@group.dingtalk.local`), and a reply from legion should arrive in the same chat.

> The Client Secret is your app's password: it belongs in the MCP server's environment, never in
> tool arguments. If it leaks, reset it in the developer console (凭证与基础信息 → Client Secret →
> 重置) and update the environment.

### Configuration

| Environment variable | Required | Meaning |
|---|---|---|
| `DINGTALK_CLIENT_ID` | yes | Client ID (AppKey) of the internal app — also the bot's `robotCode`. |
| `DINGTALK_CLIENT_SECRET` | yes | Client Secret (AppSecret) of the internal app. |
| `LEGION_MAIL_DINGTALK_STATE` | no | Path of the state file (local queue, cursor, send receipts). Default `~/.legion-mail-dingtalk/state.json`. |
| `LEGION_MAIL_DINGTALK_API_BASE` | no | Override for `https://api.dingtalk.com`; only used by tests (points at a local stub). |
| `LEGION_MAIL_DINGTALK_OAPI_BASE` | no | Override for `https://oapi.dingtalk.com` (media upload); only used by tests. |

## The four tools

| Tool | Arguments | Returns |
|---|---|---|
| `mail_status` | none | `{"ready", "channel", "detail", "need"?}` — can we send and receive right now? `channel` is always `"dingtalk"`. |
| `mail_identity` | none | `{"identity"}` — the stable account id, `bot<robotCode>` (robotCode = the app's Client ID). |
| `mail_poll` | `{"cursor"}` (`""` the first time) | `{"items": [InboundItem, ...], "next_cursor"}` |
| `mail_send` | `{"message_id", "to", "subject"?, "text"?, "reply_to_ext"?, "attachments"?}` | `{"external_id", "sent_at"}` — the delivery receipt |

On success, `content[0].text` is the JSON shown above. On failure, the tool returns
`isError: true` and `content[0].text` is `{"kind": "not_ready" | "retryable" | "fatal", "detail", "need"?}`.

`mail_status.ready` is true only when **both** hold: the app credentials work (an `accessToken` can
be obtained), **and** the Stream WebSocket long connection is online. If credentials are fine but
the connection is down, it reports `ready: false` with `need: "config"` and the last connection
error in `detail`.

### Inbound item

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
  "raw": {"...": "the original DingTalk bot message payload"}
}
```

An attachment whose bytes could not be fetched (too large, download failed) is still listed, as
`"bytes": {"kind": "unavailable", "reason": "...", "upstream": {"download_code": "..."}}` — the whole
message is never dropped because one file failed.

Message types: `text` and `richText` are flattened into `text` (a picture inside `richText` becomes
`[图片]` plus an attachment); `picture`, `file`, `audio` and `video` become attachments (with empty
`text`). `from_name` is the sender's nickname (`senderNick`).

### Sending

- `to` is one of two shapes — the local part is the **conversation**, not a display name:
  - `<staffId>@user.dingtalk.local` → direct chat with that user (`oToMessages/batchSend`)
  - `<conversationId>@group.dingtalk.local` → that group (`groupMessages/send`, `openConversationId`)
- `reply_to_ext` is accepted and **ignored** — the DingTalk bot OpenAPI has no "reply to message"
  endpoint.
- `attachments` is a list of `{"path": "/abs/path", "name": "optional filename"}`. Files must exist on
  the machine running the server. Images (`.png` `.jpg` `.jpeg` `.gif` `.bmp`) are uploaded with
  `oapi/media/upload?type=image` and sent as `sampleImageMsg`; everything else is uploaded with
  `type=file` and sent as `sampleFile` (`mediaId` / `fileName` / `fileType`).
- *DingTalk's file message only accepts `xlsx` `pdf` `zip` `rar` `doc` `docx`* — other extensions are
  uploaded but rejected by DingTalk when sending (`fatal` with the upstream code in `detail`).
- If both `text` and `attachments` are given, the text goes first as one message, then one message
  per attachment. The receipt (`external_id`, `sent_at`) points at the first message sent.
- The result is **idempotent per `message_id`**: sending the same `message_id` again returns the
  stored receipt and does not call DingTalk.

## Addresses and ids

| Thing | Shape |
|---|---|
| Inbound `from` (direct chat) | `<staffId>@user.dingtalk.local` |
| Inbound `from` (group) | `<conversationId>@group.dingtalk.local` |
| `external_id` (inbound) | `dt:<conversationId>:<msgId>` |
| `external_id` (outbound receipt) | `dt:<local>:<processQueryKey>` |
| `mail_identity` | `bot<robotCode>` — robotCode is the app's Client ID (e.g. `botdingh0vsq...`) |

The `user.` / `group.` subdomain is how the address says "a person" vs "a group": DingTalk staff ids
and conversation ids have no reliable prefix to guess from, so we don't guess.

## How it works

```
DingTalk Stream gateway
   │  WebSocket long connection (dingtalk-stream SDK) — a background thread inside the server
   ▼
bot message callback (/v1.0/im/bot/messages/get) → inbound item (attachments downloaded right away)
   │  deduplicated on msgId
   ▼
state.json: local queue (items numbered with seq = 1, 2, 3 …) + seen ids + send receipts
   │
   │  mail_poll(cursor)  — pure memory + file, never touches the network
   ▼
legion — stores items, deduplicating on (channel, external_id)
   │
   │  next call passes back the cursor it has stored
   ▼
queue prunes everything with seq <= cursor
```

### Why the cursor is a local number

The cursor is **not** any DingTalk id. It is the `seq` of the last item you have stored locally, as a
decimal string.

- The long connection receives messages and writes them to the local queue first. If legion crashes
  or restarts, calling `mail_poll` with the same cursor replays the same items.
- `mail_poll` never deletes anything. Only when legion passes back a cursor — meaning "I have this
  stored" — are items at or below that cursor pruned.
- `mail_poll` returns at most 50 items per call; `next_cursor` is the seq of the last item of that
  batch (so a truncated batch continues from where it stopped).
- If the queue is empty it answers immediately with `{"items": [], "next_cursor": <unchanged>}` —
  it never blocks waiting for new mail.

### State file

`~/.legion-mail-dingtalk/state.json` (override with `LEGION_MAIL_DINGTALK_STATE`):

| Field | Meaning |
|---|---|
| `next_seq` | Last seq handed to a queued item |
| `queue` | Items not yet confirmed stored by legion |
| `sent` | `message_id → {external_id, sent_at}` receipts (last 2000 kept) |
| `seen` | Recently received DingTalk `msgId`s (last 2000 kept; guards against redelivery) |
| `last_error` | Last connection / ingest error, `null` when healthy |

Written atomically (temp file + rename). A corrupt file is moved aside to `state.json.corrupt`
rather than being silently treated as empty.

### Error mapping

| DingTalk reply | `kind` | `need` |
|---|---|---|
| token request rejected (`invalidClientIdOrSecret`) | `not_ready` | `reauth` |
| `InvalidAuthentication` invalid token — after one refresh retry | `not_ready` | `reauth` |
| `90002` rate limit / HTTP 429 / 5xx / network error / timeout | `retryable` | — |
| other 4xx (`staffId.notExisted`, bad params, …) | `fatal` | — |

Anything unrecognised becomes `fatal` (never silently `retryable`). If `DINGTALK_CLIENT_ID` /
`DINGTALK_CLIENT_SECRET` is missing, `mail_status` reports `ready: false` with `need: "config"`, and
`mail_poll` / `mail_send` answer `not_ready`.

## Known limitations

- **`subject` is ignored** — DingTalk bot messages have no subject concept.
- **`reply_to_ext` is accepted and ignored** — no reply-to endpoint on the bot OpenAPI.
- **Group chats only deliver messages that @ the bot**, and per DingTalk's docs a bot in a group
  cannot receive `audio` / `file` / `video` messages (a direct chat can). `richText` pictures still
  arrive.
- **Outgoing multi-part sends are at-least-once** — one logical message is a text message plus N
  attachment messages sent one after another. If the server dies midway, the already-sent parts may
  be sent again on retry. Plain text messages are strictly idempotent.
- **Incoming attachments are fetched at ingest time** and capped at 4 MiB of base64 per inbound
  item. Over the cap, or a failed download, marks that attachment `unavailable` (never the whole
  message).
- **Ack first, persist right after** — the Stream callback is acknowledged immediately and the
  item is built/downloaded in a worker thread, so a slow attachment cannot stall the connection's
  heartbeat. If the process dies in that window, that one message is lost (DingTalk redelivery is
  guarded by `seen`).
- **One long connection per app**: run one server process per app.
- **Not verified on a real tenant yet**: group chat send/receive (`group.dingtalk.local`) and
  inbound `file` / `audio` / `video` / `richText` messages; direct-chat text + image/file outbound
  and direct-chat inbound text/picture/file were verified against a real app.

## Development

```bash
uv sync --dev
uv run pytest -q            # unit tests + a real-HTTP stub e2e
DINGTALK_CLIENT_ID=ding_xxx DINGTALK_CLIENT_SECRET=... uv run legion-mail-dingtalk   # run the stdio MCP server
```

Source layout:

| File | Responsibility |
|---|---|
| `src/legion_mail_dingtalk/server.py` | The four tools, argument validation, MCP wiring |
| `src/legion_mail_dingtalk/poller.py` | Long-connection thread, callback → inbound item, attachment download |
| `src/legion_mail_dingtalk/store.py` | `state.json`: queue, cursor, send receipt table, seen ids |
| `src/legion_mail_dingtalk/dingtalk.py` | Minimal DingTalk Open API client and error classification |
| `src/legion_mail_dingtalk/__main__.py` | Entry point: start long connection, run the stdio MCP server |
| `tests/` | Unit tests, plus `tests/test_e2e_stub.py` (real HTTP against a local fake DingTalk API) |

## Publishing (PyPI)

The version number has **one source of truth: `pyproject.toml`**. Bump it with `uv version`
(which updates `uv.lock` too — do not edit by hand):

```bash
uv version 0.2.0
git commit -am "chore: 0.2.0" && git push
git tag v0.2.0 && git push origin v0.2.0
```

Two workflows handle the rest:

| Workflow | Trigger | What it does |
|---|---|---|
| `release.yaml` | push tag `v*` (and manual `workflow_dispatch`) | tests → build → `uv publish --dry-run`, **does not publish** |
| `publish.yaml` | Gitea release `published` (the only trigger) | version gate → build → `uv publish` |

Order: **push the tag (dry run goes green) → create and publish a Gitea release → the package is
published**. `publish.yaml` has a hard gate: the release tag (without the leading `v`) must equal
the version in `pyproject.toml`, or the job fails before building. Version numbers on PyPI cannot be
taken back, so a typo must never reach a publish.

Credential: organization secret `PIPY_TOKEN`.

## License

MIT — see [LICENSE](LICENSE).
