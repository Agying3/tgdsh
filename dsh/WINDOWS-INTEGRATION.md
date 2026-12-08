# Windows Foundation 集成接口

分支：`feature/windows-foundation`。Windows 用户目录默认为
`%LOCALAPPDATA%\DSHTargetBot`。入口将常驻生命周期委托给 `telethon_runtime.py`；
runtime 尚未合入当前 checkout 时，`start`/`stop` 明确返回退出码 2，不回退到旧 collector。

## Windows 安装与首次登录

在 PowerShell 中进入仓库 `code` 目录，并在首次登录、start 和后续同一会话操作时
保留这些环境变量：

```powershell
cd D:\path\to\repository\code
py -3 -m pip install -r requirements.txt
$env:TELEGRAM_API_ID = '从 my.telegram.org 获取的 API ID'
$env:TELEGRAM_API_HASH = '从 my.telegram.org 获取的 API hash'
# 可选代理
# $env:TELEGRAM_PROXY = 'socks5://127.0.0.1:1080'

py -3 .\windows_runtime.py init
py -3 .\windows_runtime.py status
py -3 .\windows_runtime.py login
```

`login` 是一次性的前台交互步骤：Telethon 在当前终端询问 Telegram 手机号与登录
验证码；账号启用了两步验证时，还会在终端询问 Telegram 两步验证密码。不要把
验证码或两步验证密码放进命令行、环境变量、配置文件或仓库。程序不保存这些输入；
Telethon 只把授权 session 保存到 `%LOCALAPPDATA%\DSHTargetBot\data\telethon.session`。
该 session 等同账号凭据，应限制访问并避免外传。API ID/hash 只通过当前 PowerShell
进程环境传递，不写入 JSON 配置。

初始化会在 `%LOCALAPPDATA%\DSHTargetBot` 和 `data` 上关闭 ACL 继承并授予当前用户
完全控制。配置中的数据库、审计库、outbox、运行状态库、session、锁、PID 与 stop
标记均须留在这个私有目录下；运行器拒绝越界的私有路径。`groups.json` 是只读仓库
配置，不含账号凭据。

登录成功后，在**仍保留上述环境变量的 PowerShell 会话**中运行：

```powershell
.\windows-runtime.ps1 start
.\windows-runtime.ps1 status
.\windows-runtime.ps1 stop
```

`start` 启动同一个 resident Telethon runtime；其扫描默认每 1020 秒（17 分钟）执行，
运营私聊事件处理和 outbox flush 与扫描共用同一 Telethon client。`stop` 是协作停止；
`status` 返回运行 PID、停止请求和配置路径。若先运行 `status` 而未初始化，会显示
`configured=false` 与 init 提示，不会访问 Telegram 或产生 traceback。电脑重启后需在
设置好 Telegram API 环境变量的 PowerShell 中再次执行 start；此流程不安装计划任务或
Windows 服务。

`TYPESAFE_API_KEY` 仅在启用 TypeSafe 分类时需要。DSH 审核 session 接口仍未核实，
不得将 `TCCXY2_API_KEY` 等模型 provider 凭据冒充 DSH 会话凭据；DSH 审核继续明确
不可用，直到有可验证的 DSH session API。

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
  前缀；`windows_runtime.py login` 做前台交互授权，后续 resident runtime 必须非交互复用 session。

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

## gotd/cli 与 v2rayN Windows 试验入口

这是 ADR-0001 的隔离试验入口；不替代 Telethon resident runtime，也不改动 Web/CDP
采集代码。gotd/cli 官方 Windows 二进制必须已放在
%LOCALAPPDATA%\DSHTargetBot\gotd-cli\tg.exe。试验配置、账号 session、watch PID 和
JSONL 消息日志都保存在 %LOCALAPPDATA%\DSHTargetBot\gotd，并对当前用户设置 ACL；
不会读取或迁移已有的根目录 gotd session。

先确认 v2rayN 在 loopback 提供 TCP 监听。默认候选端口为 ADR 中记录的 10808，可用
-ProxyPort 显式指定。validate/status 只做 TCP 连通性观察；这不证明端口确实是 SOCKS5，
也不证明 Telegram 可达。脚本不会读取 v2rayN 配置或服务器密码，也不负责启动、停止
或改写 v2rayN。

    cd code
    pwsh -NoProfile -File .\gotd-windows.ps1 validate -WhatIf
    pwsh -NoProfile -File .\gotd-windows.ps1 init
    pwsh -NoProfile -File .\gotd-windows.ps1 login
    pwsh -NoProfile -File .\gotd-windows.ps1 whoami
    pwsh -NoProfile -File .\gotd-windows.ps1 folders
    pwsh -NoProfile -File .\gotd-windows.ps1 chats
    pwsh -NoProfile -File .\gotd-windows.ps1 start
    pwsh -NoProfile -File .\gotd-windows.ps1 status
    pwsh -NoProfile -File .\gotd-windows.ps1 stop

login 使用独立配置在前台显示 QR；检测到同一 gotd 可执行文件已有进程时拒绝再开登录
流程，不会重启或接管现有 QR 窗口。start 必须提供并校验一个显式 -Peer，只启动该 peer
的白名单只读命令 tg watch [peer] --output json，不开放账号范围的无界监听。stop 只终止
脚本通过 PID 标记且可验证为本机 watch 的进程。history 必须显式给 -Peer，且只读。
wrapper 不接受任意 gotd 参数，没有 send、reply、delete、群管理或任意命令透传入口。
消息 JSONL 属于敏感用户数据，留在私有目录，不应复制或提交。

离线静态和入口 dry-run 检查：

    cd code
    pwsh -NoProfile -File .\test_gotd_windows.ps1

-WhatIf 不运行 tg 子命令或连代理；真实 validate/status 也不会输出配置内容、session
内容或 token。v2rayN 只记录为本机 TCP 代理前置条件，其协议兼容和 Telegram 会话仍需
用户在独立配置下单独验收。仓库没有验证过的 v2rayN CLI 控制接口，所以代理启停继续
通过用户现有的 v2rayN UI 操作；wrapper 不猜测 GUI/配置路径，也不读取服务器密码。
