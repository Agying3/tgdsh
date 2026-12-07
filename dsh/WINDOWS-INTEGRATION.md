# Windows Foundation 集成接口

分支：`feature/windows-foundation`。本文给 `feature/telegram-runtime` 与
`feature/analysis-pipeline` 的合并集成使用。当前代码只实现 `%LOCALAPPDATA%\DSHTargetBot`
配置/数据目录、`init` 与 `status`；运行器 `start`/`stop` 保守返回退出码 2，直到下列
接口接入。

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
2. 获取 Windows 单实例锁并记录可验证的进程身份。
3. collector 输出到用户目录临时 JSONL，传入同一个 `--db`、groups 与 session 路径。
4. collector 退出码为 0 或 1 时处理有效捕获；2 时停止本轮并报告配置/启动错误。
5. 将捕获交给 observer，并传入相同 `--db` 与私有 `--state-dir`。
6. `stop` 写入协作停止请求；每轮/等待阶段检查它，退出时清理 PID、锁与 stop 标记。
7. `status` 报告存活状态、数据库/session/data 路径和日志尾部；不得读取 DSH Web 私有存储。

DSH 会话 API 不是上述 runner 接口的一部分；其可用性见 [README-dsh.md](README-dsh.md)。
