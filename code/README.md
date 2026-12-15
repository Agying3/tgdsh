# Telegram Public-Group Observer

Windows gotd runtime for collecting configured Telegram group messages, scoring them with JEV, reviewing qualified leads through a configurable HTTP model API, and reporting confirmed leads to the verified operator account. The runtime does not require DSH.

当前需求和运行验收见 [项目文档](../docs/README.md)。

## Windows gotd runtime

The QR-authenticated gotd/cli session and configured group allowlist are expected under `%LOCALAPPDATA%\DSHTargetBot\gotd-cli`. The allowlist file is `groups.json`. The runtime stores its SQLite database, review queue, notification outbox, and logs under `%LOCALAPPDATA%\DSHTargetBot\web-runtime`.

The runtime reads `%LOCALAPPDATA%\DSHTargetBot` by default. If the launching app redirects `LOCALAPPDATA` (as Codex Desktop does on some Windows installs), set `DSHTARGETBOT_HOME` to the folder that already contains `gotd-cli`, so the worker reuses the existing login and group allowlist. Create `gotd-cli\runtime.json` there with local, non-secret endpoint/model settings.

```json
{
  "interval": 1020,
  "threshold": 0.5,
  "context": 20,
  "message_limit": 200,
  "target_profile": "CCmax 中转 API 的潜在采购或使用者",
  "jev_endpoint": "https://api.typesafe.ai/v1/systemone",
  "jev_model": "jev-latest",
  "tg_config": "C:\\Users\\Admin\\AppData\\Local\\DSHTargetBot\\gotd-cli\\gotd.cli.yaml",
  "tg_proxy": "socks5://127.0.0.1:10808",
  "model_review_endpoint": "https://api.tccxy.top/v1",
  "model_review_model": "deepseek-v4.1-flash",
  "model_review_target_profile": "CCmax 中转 API 的潜在采购或使用者",
  "model_review_api_key_env": "MODEL_REVIEW_API_KEY"
}
```

JEV 与复核 API 密钥保存在当前 Windows 用户环境变量中，不写入 `runtime.json` 或 Git。启动脚本会在需要时从当前用户环境读取密钥。JEV key 曾出现在聊天中，使用前应轮换。

```powershell
cd code
$env:DSHTARGETBOT_HOME = "$env:USERPROFILE\AppData\Local\DSHTargetBot"
$env:TYPESAFE_API_KEY = Read-Host 'JEV API key'
$env:MODEL_REVIEW_API_KEY = Read-Host 'Review API key'
.\web-runtime.ps1 start
.\web-runtime.ps1 status
```

`web-runtime.ps1 stop` requests a clean stop. One watcher filters group messages by the configured peer IDs before saving them locally. A batch runs after two minutes of quiet or when the oldest queued message reaches 17 minutes, with at most 50 messages per batch. Startup and periodic recovery read recent group history. The CLI history limit defaults to 200 messages per group and can be raised in `runtime.json`. Set `jev_proxy` to an HTTP proxy URL if the JEV endpoint requires one.

The operator chat is fixed to the verified account `@Agying3` (peer `7378507277`). Incoming commands are deduplicated by Telegram message ID. Reports and command replies go only to that peer. Group messages are never sent. Run `python -m unittest -v test_gotd_collector test_web_runtime test_observer_pipeline test_dsh_review test_model_review_adapter test_review_integration` for the offline pipeline tests.

The old Telethon setup below is retained as reference material for the earlier prototype. It is not used by the current Windows gotd runtime.

### Web model configuration

An administrator can open **Model configuration** near the runtime controls in the Web workbench and set the JEV and review API endpoints, model names, and keys. Endpoints and model names are saved to %LOCALAPPDATA%\DSHTargetBot\gotd-cli\runtime.json; keys are stored separately in %LOCALAPPDATA%\DSHTargetBot\runtime-secrets.json. The API never returns full keys, only whether each key is configured and its last four characters. Only administrators can read or change these settings. Restart the bot after saving. Leaving a key field blank keeps its current value; the clear option removes both saved keys. A key saved in the Web workbench takes precedence over inherited environment variables when the bot starts.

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

### Windows Telegram Web entry

Run code/start-telegram-web.ps1 to open Telegram Web in an independent Edge
profile at %LOCALAPPDATA%\\DSHTargetBot\\telegram-web-profile. It does not copy,
open, or modify the desktop browser profile. The script uses loopback CDP on
127.0.0.1:9333 and refuses to launch when that port already has a listener.
Sign in manually in the new Edge profile; the collector remains read-only and
is run separately after the session is ready.

Use -WhatIf first to inspect the resolved browser and profile paths:

    pwsh -NoProfile -File .\\start-telegram-web.ps1 -WhatIf
    pwsh -NoProfile -File .\\start-telegram-web.ps1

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

此处的 `review_round.py run` 是旧的离线队列入口，默认没有可用复核器；Windows 常驻运行器使用
`model_review_adapter.py` 直接调用配置的 HTTP 模型 API，不启动或依赖 DSH。任务进程中断后，先确认没有审核进程运行，再执行 `recover` 将中断任务恢复为 `pending`；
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

运营账号可以直接用自然语言询问机器人或追问线索。对话使用已配置的复核模型、最近 4 轮私聊历史和最多 6 条严格确认线索的姓名、账号、群名与需求类别摘要；不会把原始群消息发给对话模型。该入口只回答，不扫描、不切换群、不改状态，也没有任意工具调用。上述操作仍需使用下面列出的固定指令。模型超时或回复无效时，机器人会返回简短提示。对话历史保存在本机 SQLite，最多 4 轮、文本总量不超过 1 MB，超限会清除最早记录。

`lead-states.sqlite3` 里的 `lead_states` 表按 `candidate_key = "<群号>:<消息号>"` 唯一记录每条候选的状态：

- `reported`：已报给操作人；`contacted`：操作人说已联系；`ignored`：操作人说不要这条。
- 目标报告只列 `contacted`/`ignored` 之外的候选；全都被联系过时固定回「当前没有新目标。」。
- 运行中的 Web 服务会在本轮模型复核确认后，立即把新目标发给固定运营账号；同一账号多条命中合并成一条。只发送本轮新完成的确认结果，旧版待发队列不会自动回放。
- 联系状态按目标账号 ID 扩展到该账号已收集的其他命中；可回复「已联系 @用户名」或「已联系 123456789」，一次多个账号用顿号/逗号分隔。之后这些目标不会重复汇报。
- 同一候选在 24 小时内最多重复报 3 次（`REPORT_CAP`/`REPORT_WINDOW_HOURS`），超了先压掉，避免刷屏。

私聊里说「已联系 / 都已联系 / 联系过了 / 都联系了 / 已经私聊了 / 处理过了 / 这三个都联系了」
会被识别为 `mark_contacted`：先回固定回执 `1`，再回「已标记 N 条为已联系，之后不再重复报。」；
带点名的（如「Aliang 已联系」）只标那一条。命令行等价物：

```bash
python3 command_entry.py mark            # 标记最近一次报告里的那批
python3 command_entry.py mark --who Aliang   # 只标点名的那个
python3 command_entry.py leads           # 查看每条候选当前状态
```
