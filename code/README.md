# Telegram Public-Group Observer

Read-only public-group collection for Claude/CCmax/API procurement signals. The collector does not open private chats or send messages.

## Windows user runtime

The Windows entry point delegates `start`, `stop`, and `status` to the single resident
`telethon_runtime.py` process. It never starts the retired periodic collector. Until the
Telegram runtime branch is merged into this checkout, `start`/`stop` return exit code 2 with
an explicit missing-runtime message. It does not start DSH or access a DSH conversation/session API.

```powershell
cd code
.\windows-runtime.ps1 init
$env:TELEGRAM_API_ID = 'your-api-id'
$env:TELEGRAM_API_HASH = 'your-api-hash'
# Set model keys only when the corresponding classifier/reviewer is configured.
$env:TYPESAFE_API_KEY = 'your-typesafe-key'
.\windows-runtime.ps1 start
.\windows-runtime.ps1 status
.\windows-runtime.ps1 stop
```

`init` creates `%LOCALAPPDATA%\DSHTargetBot\config.json`; on Windows it removes inherited
ACL entries and grants the current account access to the app directory. The default
database, Telethon session, temporary captures, process marker, stop marker, and log live
under `%LOCALAPPDATA%\DSHTargetBot\data` or its parent, never in the checkout. Credentials
will be read from the process environment and are not written by `init`. The session file is an
account credential; protect and back it up accordingly.
`config.json` matches the resident runtime configuration and defaults to a 1020-second
(17-minute) scan interval. It may be edited for the group file, message limit, and user-data
paths. Do not point runtime paths into the repository.
The resident runtime owns one Telethon client, scans groups and handles verified operator
messages in the same process; the Windows entry only supplies its config path and lifecycle
delegation.

Offline Windows runtime tests: `python -m unittest -v test_windows_runtime.py`.

## Components

- `telethon_collector.py`: resolves configured public usernames, verifies peer IDs, reads the newest messages, and prints the existing JSONL protocol.
- `telegram_store.py`: SQLite index for `(group_peer, message_id, sender_peer)` deduplication, contacts, run history, group health, JEV cache/results, and sender profiles.
- `observer.py`: local candidate filter and TypeSafe JEV pipeline with separate priority (`>=0.70`) and verification (`0.50-0.69`) queues, plus aggregation by sender peer.
- `run_telethon_observer.sh`: collect public messages into a durable SQLite queue, then classify pending candidates; single-instance lock, mode-0600 temporary capture, and no messaging command.
- `collector.py` and `run_observer.sh` are retired CDP/Telegram-Web entry points and exit with a migration message. `dm_transport.py` is a retired transport stub; it cannot send messages.

## Setup

1. Create Telegram API credentials at `https://my.telegram.org`. For scheduled runs, store them in the user-private config file `~/.config/telegram-observation/env` (mode `0600`), outside this repository:

   ```sh
   install -d -m 700 ~/.config/telegram-observation
   install -m 600 /dev/null ~/.config/telegram-observation/env
   ${EDITOR:-vi} ~/.config/telegram-observation/env
   ```

   Add `TELEGRAM_API_ID=...` and `TELEGRAM_API_HASH=...`; optionally add `TELEGRAM_PROXY=http://127.0.0.1:2080`. The collector loads only these named keys, checks ownership and file permissions, and never overrides values already supplied by the environment. Do not put secrets in this repository or command history.

2. Start a first interactive, user-operated login. Telegram sends a login code to the account; enter it only in the local terminal prompt. If two-step verification is enabled, Telethon may request its password interactively. No code or password is logged by this application.

   ```sh
   ./telethon_collector.py --limit 1
   ```

   The session is stored outside this repository at `~/.local/state/telegram-observation/telethon.session` by default. Treat it as an account credential. It is never committed.

3. For subsequent read-only scans, load the API credentials into the environment and run:

   ```sh
   ./run_telethon_observer.sh
   ```

   `TELEGRAM_SCAN_LIMIT` defaults to 200 messages per group. The classifier worker count defaults to 12 and can be changed with `JEV_WORKERS`.

## Health and storage

```sh
./telethon_collector.py --health
./telethon_collector.py --health --db /path/to/observer.sqlite3
```

The default database is `telegram-observation.sqlite3` beside the scripts and is git-ignored. Group health includes last success, newest message ID/time, last message count, last status, and consecutive failures. A collection error marks that group failed and does not count as an empty successful scan.

Collected text messages enter a SQLite pending queue. Classifier failures use exponential retry backoff and remain visible in `jev_errors`; after five attempts they move to a visible dead-letter count and need operator intervention. Successful classification and clear local exclusions are marked complete only after the durable result outbox is exported. On the first run, the collector establishes a recent-message baseline of at most `TELEGRAM_SCAN_LIMIT` messages per group; it does not backfill older history from before that baseline. On later runs, if new messages exceed the limit, it fetches subsequent pages from the saved cursor. JEV results are cached by model name, cache epoch, redacted sender label, public text, and nearby public context; identical inputs share one API request. The recommendation threshold stays at `>=0.70`; relevant buyers from `0.50` to `<0.70` appear separately as `verification_candidates`. Cross-run `sender_aggregates` are reconstructed from SQLite sender posts. This pipeline does not expose message sending.

The classifier sends redacted public-message text and nearby public context to TypeSafe (`api.typesafe.ai`) using `TYPESAFE_API_KEY`; provider terms, retention, and request charges apply. Common email addresses, Chinese mobile numbers, and Telegram handles are masked before classification. Redaction is pattern-based and may miss identifiers in other formats. SQLite, cache, message text, logs, and exported candidate files contain public message content and sender identifiers; store the working directory and backups accordingly. The default session, database, temporary capture, and atomic JSONL exports are restricted to the current user where supported. Configure `TYPESAFE_MODEL`, `TYPESAFE_CACHE_EPOCH`, `TYPESAFE_PROXY`, and `TYPESAFE_API_KEY` explicitly for the deployment. A nonzero runner exit indicates collection or classification failures; inspect its JSON summary, group health, and dead-letter count before considering the run complete.

Configured groups are loaded from `groups.json`. Only entries with a public username/handle and a peer ID are scanned; duplicate peer IDs are scanned once.

## Tests

```sh
python3 -m unittest -v test_telegram_store.py test_telethon_config.py test_telethon_collector.py test_observer_pipeline.py test_runner.py
python3 -m py_compile telegram_store.py telethon_collector.py observer.py jev_classify.py runtime_lock.py
bash -n run_telethon_observer.sh run_observer.sh
git diff --check
```

## Windows Telethon resident runtime

`telethon_runtime.py` is the Windows resident entry point. It owns one Telethon
client for both event handling and group scans; the default scan interval is
17 minutes (`1020` seconds). It accepts only incoming private messages from
operator peer `7378507277` (`@Agying3`) and only the command whitelist already
defined by `command_entry.py`. The operator cursor is persisted in
`runtime-state.sqlite3`, so reconnects backfill messages after the saved ID;
`command-entry.sqlite3` makes replays idempotent.

```powershell
python telethon_runtime.py init
python telethon_runtime.py start
python telethon_runtime.py status
python telethon_runtime.py stop
```

Required runtime inputs are `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, and a
Telethon session created by the first interactive login. `TELEGRAM_PROXY` is
optional. The runtime sends only rows addressed to `@Agying3` from the
`__ack__`, `__cmd__`, and `__lead__` outbox scopes. A transport exception marks
the row `unknown`; it is never retried automatically. `runtime.lock`, `runtime.pid`,
and `runtime.stop` provide single-instance and graceful-stop behavior.

### DSH npm SDK adapter

The optional `dsh_npm_adapter.py` talks only to the installed `dsh --profile sdk`
newline-delimited JSON-RPC stdio process. It initializes once, reuses the stable
`telegram-review` session, resumes that session after restart, and waits for the
session's durable assistant event before returning a verdict. It has no HTTP
fallback. DSH startup, protocol, provider, timeout, and response errors leave the
review queue pending. The default Windows home is shared with Web DSH at
`%LOCALAPPDATA%\DSHTargetBot\dsh-home`; pass `dsh_home` explicitly only when
both DSH frontends are intentionally meant to use another home.

Set the non-secret route names explicitly in deployment configuration:
`DSH_REVIEW_PROVIDER` and `DSH_REVIEW_MODEL`. Call
`create_configured_adapter(resume=..., workspace=..., dsh_home=...)` to build
the adapter. When either setting is missing or blank it returns `None`; the
runtime should then keep its unavailable adapter and leave review rows pending.
When both are present it creates one long-lived `telegram-review` session with
the shared Windows DSH_HOME and a 120-second request timeout. The factory does
not start DSH, call a model, select a fallback route, or read provider keys.
DSH resolves its existing credentials and profile configuration from the shared
`DSH_HOME`; complete account/key configuration in DSH itself.

The review payload may provide `context_before` and `context_after` separately;
the adapter keeps up to 20 entries from each side in their original order. The
older single `context` list remains supported and keeps its own 20-entry limit.
The adapter does not reconstruct missing messages or invent the requested
before/after context; collector/review integration must supply both sides.
The review prompt treats the product as a CCmax relay API service accessed by
API key or proxy interface. It targets prospective buyers or users; relay
service sellers, advertising, recruiting, and bare CCmax mentions are not
purchase intent. The verdict must cite actual purchase or usage intent and
must not invent pricing, packages, quotas, or other product details.

Run the protocol smoke without making a model request:

```powershell
python smoke_dsh_npm.py --provider <configured-route> --model <configured-model>
```

It uses a temporary DSH home, verifies the `initialize` server identity, sends
`shutdown`, and deletes the temporary profile after exit. It does not issue
`session/query` or contact Telegram. `test_dsh_npm_adapter.py` exercises initialize,
resume, query receipt, `session/wait`, assistant event parsing, JSON-RPC errors,
the missing-route gate, and the shared Windows DSH home using a mock stdio server.

## Telegram Web read-only path (isolated profile copy)

When no Telegram API credentials or Telethon session exist, the same pipeline can read
public groups from a logged-in Telegram Web session instead. The desktop session is left
untouched: the scan runs from a copy of the browser profile in its own directory, with its
own headless browser and a DevTools port bound to loopback only.

```sh
# one-time: copy the logged-in profile (the original keeps running)
cp -a ~/tg-login-2026-profile ~/tg-scan-profile && rm -f ~/tg-scan-profile/Singleton*

# start the scan browser: headless, separate profile, loopback-only DevTools
DISPLAY=:1 setsid nohup /usr/lib/chromium/chromium --headless=new --no-sandbox \
  --disable-dev-shm-usage --disable-gpu --no-first-run --disable-background-networking \
  --user-data-dir=$HOME/tg-scan-profile \
  --remote-debugging-port=9333 --remote-debugging-address=127.0.0.1 \
  --app=https://web.telegram.org/k/ >/tmp/tg-scan-chrome.log 2>&1 &

python3 web_collector.py --out /tmp/round.jsonl      # read-only; persists to SQLite
python3 observer.py --workers 4 /tmp/round.jsonl     # JEV first pass
python3 review_round.py export --out /tmp/packet.jsonl   # purchase score > 0.5 only
python3 review_round.py apply --in /tmp/verdicts.jsonl   # validated verdicts -> llm_reviews
python3 notify_round.py verify                            # recipient proof, clicks nothing
python3 notify_round.py enqueue --round <id>              # idempotent queue, status pending
```

`web_collector.py` verifies group identity from each message's `data-peer-id` against the
configured peer before accepting the page, skips message IDs at or below the stored cursor
per group, reports `duplicates`, and sets `gap_suspected` when the newest visible message is
older than the stored cursor instead of claiming the group was covered. Browser steps retry
on a dropped DevTools socket. It only opens groups and scrolls; it never opens a private chat,
types into a message box, or sends anything.

`review_round.py` exports only candidates whose JEV `purchase_intent_score` is strictly above
0.5; `apply` re-validates every verdict (schema, decision vocabulary, and evidence that must be
a literal excerpt of the stored message) and rejects the rest.

审核队列使用同一 SQLite 数据库的 `review_queue` 表持久化，支持 `queue`、`run`、`status`：

```sh
python3 review_round.py queue --db telegram-observation.sqlite3
python3 review_round.py run --db telegram-observation.sqlite3
python3 review_round.py status --db telegram-observation.sqlite3
python3 review_round.py report --db telegram-observation.sqlite3
python3 review_round.py recover --db telegram-observation.sqlite3  # 仅确认审核进程已退出后执行
```

`run` 只接受显式标记已验证的 DSH session adapter。当前默认 adapter 会明确报告
“DSH 接口未验证”，任务保持 `pending`，不调用任何 OpenAI-compatible API，也不把兼容 API
冒充 DSH。任务进程中断后，先确认没有审核进程运行，再执行 `recover` 将中断任务恢复为 `pending`；
查看队列状态不会重置仍在运行的任务。
`report` 会把已复核目标分成 `lead` 与 `uncertain`：仅 `ccmax_fit=yes` 的 lead 进入 lead 汇报，
适配度不明确的 lead 降为 uncertain；uncertain 仅供人工核实，不进入 lead 推送。

`notify_round.py` proves the destination from the live search row (exact `@handle`, numeric
user peer, not a bot/group/channel) before queueing. Queue rows are unique per
`(destination, round)`, so re-running enqueue is a no-op. `send` refuses unless both `--yes`
and `DSH_NOTIFY_SEND_ALLOWED=1` are present, and this build has no transport configured, so it
cannot send.

## Private-chat command entry (operator only)

`command_entry.py` turns the verified operator chat into a small command surface.
It only ever touches peer `7378507277` (`@Agying3` / 圡泬); every other peer is
refused and recorded in the audit table.

```sh
python3 command_entry.py parse --text "有什么目标"      # intent only, no side effects
python3 command_entry.py handle --text "目标" --dry-run  # render a reply, write nothing
python3 command_entry.py poll --dry-run                  # one read-only pass over the chat
python3 command_entry.py poll                            # queue replies into the outbox
python3 command_entry.py flush                           # dry-run: show what would be sent
python3 command_entry.py flush --send                     # really send, operator chat only
python3 command_entry.py status                          # enabled flag, candidates, queue depth
python3 command_entry.py enable                          # run the offline suite, then flip the marker
python3 command_entry.py audit                           # who sent what, and how it was handled
python3 command_entry.py instructions                    # queued DSH work (scan/review/report)
```

Supported requests (synonyms are matched on the first hit):

| input | effect |
| --- | --- |
| 目标 / 有什么目标 / 下游 / 新目标 / 汇报目标 | render current `lead` + `uncertain` candidates |
| 扫描一次 / 重新扫描 | queue a DSH `scan` instruction |
| 复核待处理 | queue a DSH `review` instruction |
| 生成目标报告 | queue a DSH `report` instruction |
| 检查状态 | counts of messages, groups, reviews |
| 发送给我 / 通知我 | same summary, pinned to the operator chat |
| 帮助 / 命令 | usage |

Every *new* instruction from the verified peer gets one fixed acknowledgement first:
the text `1`, queued in scope `__ack__` under key `ack:<peer>:<message_id>`. Because that
key is unique, re-polling the same message never queues a second acknowledgement, and
`flush` sends it ahead of the result reply (ordering is `created_at, rowid`). Unrecognised
chatter gets no acknowledgement.

Enablement gate: `poll` (without `--dry-run`) and `flush --send` refuse to run
until `command-entry.enabled` exists. `enable` runs `test_command_entry.py` itself
and writes that marker only when every test passes, so the live entry cannot be
switched on with a failing suite.

Safety properties:

* `GROUP_SEND_ENABLED` is `False` and `send_group_message()` always raises — there is
  no code path that posts into a group.
* Chat text is data: it is collapsed to one line, control characters are stripped, it
  is capped at 200 characters, and prompt-injection-shaped text is recorded instead of
  executed. Group messages never reach the router at all; they are only rendered.
* Audit rows are unique per `(peer, message_id, direction)`, and replies are unique per
  `(destination, '__cmd__', cmd:<peer>:<mid>)`, so re-polling the same message is a no-op.
* `flush` without `--send` only previews. A reply whose delivery could not be confirmed
  stays `unknown` and is never retried automatically.
* Replies are capped at 3800 characters (Telegram's limit is 4096).

## Automatic lead notification

After a read-only collect + JEV triage + DSV4.1F review, queue one notification per
newly reviewed lead:

```sh
python3 auto_notify.py plan    --db telegram-observation.sqlite3 --outbox private-notify.sqlite3  # dry-run
python3 auto_notify.py enqueue                                                                     # write records
python3 auto_notify.py state                                                                       # queue snapshot
./run_round.sh --verdicts verdicts.jsonl --enqueue   # the whole round, wired end to end
```

Rules, each covered by `test_auto_notify.py`:

* destination is always the verified operator chat (`@Agying3`, peer `7378507277`);
* one queue record per `lead:<group_peer>:<message_id>`, in scope `__lead__`, so
  repeated scans, repeated rounds and repeated `enqueue` calls never add a second
  record for the same lead;
* a lead whose message already has a queue record under *any* scope is skipped;
* `uncertain` / `not_lead` are never queued, and a round with no new lead writes nothing;
* `status='unknown'` rows are never reset, retried or touched;
* nothing here sends: records are created as `pending` and sending stays with
  `command_entry.py flush`, which only ever reads scopes `__cmd__` and `__lead__`.
  Round summaries in `__round__` are deliberately excluded, so existing pending
  summaries are never re-sent.

## 限时轮询窗口（poll_loop.py）

手动 `poll` 的毛病是“发了不回”，因为没人去读。`poll_loop.py` 提供一段**有时限**的连续轮询：

```bash
python3 poll_loop.py start --max-seconds 3600   # 最长 60 分钟，到点自退
python3 poll_loop.py status                     # pid / 存活 / 待发条数 / 日志尾部
python3 poll_loop.py stop                       # 只置退出标志，不 kill 任何进程
```

- 整个窗口复用同一个只读 CDP 副本（`127.0.0.1:9333`，headless，复用扫描 profile），启动前请先
  运行 `./start_scan_browser.sh` 或在窗口内由 `start` 自行拉起；每轮 **不重开浏览器**。
- 循环体：`command_entry.py poll` → 仅当队列里有 ack/cmd/lead 的 pending 行才 `flush --send` → 随机
  sleep 15–20 秒。
- 窗口从启动时刻算，最长 60 分钟，到点退出并**关闭扫描浏览器**、删除 `poll-loop.lock`、
  `poll-loop.pid`、`poll-loop.stop`。
- 单实例：`flock` + pid 文件；已有实例时第二个 `start` 拒绝并打印现有 pid。
- 日志：`poll-loop.log`，每行带时间戳，记录每轮读到的条数、每条已发消息的 scope/mid/remote_id、
  未发原因与错误栈。
- 不发外部保活、不绕 Instabox 空闲暂停、不写 crontab/systemd；机器停/重启后循环自然消失。
- 发送范围不变：仅 `7378507277`；`__round__` 与 `unknown` 永不发；回执 `1` 按 message_id 幂等。

## 线索状态（lead_states）与「已联系」指令

`lead-states.sqlite3` 里的 `lead_states` 表按 `candidate_key = "<群号>:<消息号>"` 唯一记录每条候选的状态：

- `reported`：已报给操作人；`contacted`：操作人说已联系；`ignored`：操作人说不要这条。
- 目标报告只列 `contacted`/`ignored` 之外的候选；全都被联系过时固定回「当前没有新目标。」。
- 同一候选在 24 小时内最多重复报 3 次（`REPORT_CAP`/`REPORT_WINDOW_HOURS`），超了先压掉，避免刷屏。

私聊里说「已联系 / 都已联系 / 联系过了 / 都联系了 / 已经私聊了 / 处理过了 / 这三个都联系了」
会被识别为 `mark_contacted`：先回固定回执 `1`，再回「已标记 N 条为已联系，之后不再重复报。」；
带点名的（如「Aliang 已联系」）只标那一条。命令行等价物：

```bash
python3 command_entry.py mark            # 标记最近一次报告里的那批
python3 command_entry.py mark --who Aliang   # 只标点名的那个
python3 command_entry.py leads           # 查看每条候选当前状态
```
