# Windows Foundation 集成接口

分支：`feature/windows-foundation`。本文给 `feature/telegram-runtime` 与
`feature/analysis-pipeline` 的合并集成使用。当前代码只实现 `%LOCALAPPDATA%\DSHTargetBot`
配置/数据目录，并将 `start`/`stop`/`status` 委托给同一进程的 `telethon_runtime.py`。
在 Telegram runtime 尚未合入本分支时，入口返回退出码 2 并指出缺失文件。

## Telegram runtime 分支接口

- 入口接受本分支生成的 `config.json`：字段与 `RuntimeConfig` 一致，扫描默认
  `interval_seconds=1020`；不得另起旧 collector 的定时进程。
- 用一个常驻 Telethon client 同时承载公开群扫描和运营私聊 `NewMessage` 事件，
  event handler 只处理已验证 operator peer；启动时做历史 catch-up，防止离线漏消息。
- 单实例锁、PID 与 stop 文件全部使用配置里的用户目录路径；Windows 启停和状态
  查询可通过 `telethon_runtime.py {run,start,stop,status} --config PATH` 完成。
- API 凭据从进程环境读取：`TELEGRAM_API_ID`、`TELEGRAM_API_HASH`、可选
  `TELEGRAM_PROXY`。不要把秘密放进 JSON 配置或命令行参数。
- Windows 上安全创建 Telethon session，并采用 `%LOCALAPPDATA%\DSHTargetBot\data\telethon`
  前缀；首次交互登录后，后续常驻运行必须能非交互复用该 session。

## Analysis pipeline 分支接口

- 提供可由 resident runtime 的单轮扫描直接调用的分析函数；由同一个 runtime 定时
  调用，不启动第二个调度器、collector/observer subprocess 或互相抢锁的服务。
- 函数显式接受消息批次、主 SQLite 路径、worker/API 配置及数据目录；所有 state、
  cache、审计、结果与临时文件都在 `%LOCALAPPDATA%\DSHTargetBot\data`，不写源码目录。
- 明确单轮结果和异常契约，由 runtime 记录扫描/分类成功、部分失败或致命失败，并
  继续保持 group-send 禁止、运营私聊回复仅发往固定 operator peer 的边界。

## Runner 接线顺序

1. 读取用户目录配置并确认 Telethon session 已授权；首次授权由用户在前台执行一次。
2. 调用常驻 `telethon_runtime.py start --config <用户目录 config.json>`；不得定期启动旧 collector。
3. resident runtime 自己持有 Windows 单实例锁、复用一个 Telethon client，并每 1020 秒调用一次群扫描与分析函数。
4. 运营私聊 `NewMessage` 事件和历史 catch-up 由同一 resident runtime 处理；回复仍走现有幂等 outbox。
5. `stop` 委托 resident runtime 写入协作停止请求；runtime 清理 PID、锁与 stop 标记。
6. `status` 委托 resident runtime 报告进程和配置状态；不得读取 DSH Web 私有存储。

DSH 会话 API 不是上述 runner 接口的一部分；其可用性见 [README-dsh.md](README-dsh.md)。
