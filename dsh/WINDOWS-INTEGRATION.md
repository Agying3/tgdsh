# Windows Foundation 集成接口

分支：`feature/windows-foundation`。本文给 `feature/telegram-runtime` 与
`feature/analysis-pipeline` 的合并集成使用。当前代码只实现 `%LOCALAPPDATA%\DSHTargetBot`
配置/数据目录，并将 `start`/`stop`/`status` 委托给同一进程的 `telethon_runtime.py`。
在 Telegram runtime 尚未合入本分支时，入口返回退出码 2 并指出缺失文件。

## Telegram runtime 分支需提供

- Windows 可用的 collector 入口，保留现有参数：`--groups PATH --db PATH --session PATH --limit N`。
- API 凭据继续只从进程环境读取：`TELEGRAM_API_ID`、`TELEGRAM_API_HASH`、可选
  `TELEGRAM_PROXY`；不要把秘密放入 JSON 配置或命令行参数。
- 将 Linux 专用 `fcntl` 锁改成平台无关的单实例协调，或允许 Windows runner 持有锁时
  collector 以显式参数跳过内层锁。
- Windows 上安全创建 Telethon session，并采用 `%LOCALAPPDATA%\DSHTargetBot\data\telethon`
  前缀；首次交互登录后，后续服务循环必须能非交互地复用该 session。
- 不改变 collector 的 stdout JSONL 协议及退出约定：0 成功、1 部分群失败、2 配置/启动失败。

## Analysis pipeline 分支需提供

- observer 接受 collector 捕获文件，以及 `--db PATH --workers N`；增加显式的
  `--state-dir PATH`（或等价配置），将 state、推荐/结果 JSONL、round history、audit
  全部放入 `%LOCALAPPDATA%\DSHTargetBot\data`。不能默认写源码目录或 `/tmp`。
- 保持 SQLite 表结构与 collector 的 `--db` 路径兼容，使两个阶段使用同一数据库。
- 提供适用于 Windows 的进程锁接入方式，并明确成功、部分失败和致命失败的退出码。
- 临时 JSONL 应在私有数据目录中以原子/安全方式创建，阶段结束后删除。

## Runner 接线顺序

1. 读取用户目录配置并确认 Telethon session 已授权；首次授权由用户在前台执行一次。
2. 调用常驻 `telethon_runtime.py start --config <用户目录 config.json>`；不得定期启动旧 collector。
3. resident runtime 自己持有 Windows 单实例锁、复用一个 Telethon client，并以 `interval_seconds=1020` 扫描。
4. 运营私聊 `NewMessage` 事件与历史 catch-up 由 resident runtime 处理，回复仍走现有幂等 outbox。
5. `stop` 委托 resident runtime 写入协作停止请求；runtime 清理 PID、锁与 stop 标记。
6. `status` 委托 resident runtime 报告进程和配置状态；不得读取 DSH Web 私有存储。

DSH 会话 API 不是上述 runner 接口的一部分；其可用性见 [README-dsh.md](README-dsh.md)。
