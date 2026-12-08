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

在仓库根目录先执行 `code\windows-runtime.ps1 init`，并在当前 PowerShell 会话
设置 `TELEGRAM_API_ID`、`TELEGRAM_API_HASH`（需要代理时设置 `TELEGRAM_PROXY`）。
当前 Windows 包装入口只有 `init`、`start`、`stop`、`status` 四个命令。首次授权
应在前台运行实际 resident runtime，让 Telethon 完成交互登录：

```powershell
py -3 code\telethon_runtime.py run --config "$env:LOCALAPPDATA\DSHTargetBot\config.json"
```

该命令会使用进程环境中的 `TELEGRAM_API_ID`、`TELEGRAM_API_HASH` 和可选
`TELEGRAM_PROXY`，在终端询问手机号、验证码及二步验证密码；凭据不会写入配置。
授权后该前台进程会立即执行群扫描并处理运营消息；确认 session 已保存后，可用
`Ctrl+C` 结束前台进程，再通过 `code\windows-runtime.ps1` 执行后续 `start`、
`status`、`stop`。不要把 `run` 与旧 collector 的定时启动混用。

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

## 离线验收

不连接 Telegram 的配置与进程入口联调可运行：

```powershell
cd code
py -3 -m unittest -v test_windows_runtime.py test_windows_runtime_integration.py
py -3 -m unittest -v test_telethon_runtime.py
```

集成测试只验证 Windows 生成的配置能被 resident runtime 解析，并能完成
`status`/`stop`；它不会输入凭据、建立 Telegram 连接或调用 DSH 会话 API。

DSH 会话 API 不是上述 runner 接口的一部分；其可用性见 [README-dsh.md](README-dsh.md)。
Windows npm 包的安装、`DSH_HOME`、profile、SDK stdio 边界和只读证据见
[WINDOWS-DSH-NPM.md](WINDOWS-DSH-NPM.md)。该部署仍不会把 DSH 会话 API 接入
Python 审核队列。
