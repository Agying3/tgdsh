# ADR-0001：以 gotd/cli 作为 Telegram 采集客户端试验方案

- 状态：Proposed
- 记录日期：2026-12-08
- 决策依据：用户希望使用普通 Telegram 账号扫码登录，并在 Telegram API 凭据不易申请时评估 gotd/cli；当前仅授权试验，生产方案尚未验收。
- 实施情况：Windows x64 官方发布包已通过发布校验文件中的 SHA-256 校验；使用本机 V2Ray SOCKS5 入站可显示 QR 登录码。账号登录、群文件夹解析、事件格式、断线补读和长时间稳定性尚未验收。
- 关联记录：[机器人需求说明](../TG群潜在客户识别机器人-需求说明.md)

## 背景与证据

机器人需要以普通用户账号读取指定群聊，长期接收新消息，再按可配置批次提交给筛选流程。Telegram Web 方案依赖页面结构和登录态；用户提出评估 gotd/cli，以减少页面自动化依赖。官方项目 README 说明，预编译发布版内置 Telegram app 凭据，`tg login` 默认使用 QR 登录；从源码构建则需自行提供 app ID/hash。项目文档还说明 `tg watch` 可输出 JSON Lines，`tg folders` 可列出并维护群文件夹。参考：<https://github.com/gotd/cli>、<https://github.com/gotd/cli/releases>。

本机 2026-12-08 检查到 v2rayN/xray 进程在 `127.0.0.1:10808` 监听，gotd/cli 支持 SOCKS5 代理参数；端口协议和 Telegram 连通性尚未验证。该事实仅描述当前机器，不构成固定端口承诺。

## 决策

提议先试验官方 Windows x64 预编译版 gotd/cli，以 QR 方式登录普通用户账号；登录资料和 session 仅保存在 `%LOCALAPPDATA%\DSHTargetBot`。若本机 V2Ray 提供可用 SOCKS5 入站，通过 loopback 地址连接 Telegram。使用 `watch` 接收消息事件，断线后按保存的消息游标补读，再恢复监听；事件交由机器人本地队列，按已确认的 2 分钟防抖、17 分钟最长等待和每批最多 50 条规则处理。

试验阶段仅调用账号身份、文件夹/群列表、历史读取和实时监听等必要能力。不得把任意 CLI 参数或群管理、删除、发送等命令暴露给消息处理流程。运营汇报应由固定接收账号的受限路径处理，不得向潜在客户或群聊发送。

## 备选方案

- Telegram Web：现有 demo 有相关代码，但依赖页面 DOM 和滚动状态；页面改版可能造成采集失效。保留为可回滚备选，直到 gotd 登录、权限范围和恢复能力通过试验。
- 自行构建 MTProto 客户端：需要自行取得 Telegram app ID/hash；用户反馈当前申请不便。
- Telethon：能实现 MTProto 采集，但同样依赖 app ID/hash，不符合当前试验的凭据约束。

## 后果与风险

- 预编译包可避免当前阶段自行申请 app ID/hash，但仍然通过 Telegram MTProto 连接；这不是绕过 Telegram 接口。
- 必须信任并验证第三方客户端发布包；本次下载通过 GitHub 官方 release `checksums.txt` 校验，但尚未完成账号登录与行为验证。
- V2Ray 必须提供本机可达且协议兼容的 SOCKS5 入站；仅有代理客户端进程不代表 gotd/cli 可用。
- `tg` CLI 具备发送和群管理能力，集成必须使用命令白名单、固定接收方和只读采集策略。
- QR 登录或只读群范围无法验证、CLI 缺少可用事件游标导致不能可靠补读、或事件协议不稳定时，应重新评估采集方式；本提案不自动取代既有方案，也不等于生产验收。

## 受影响代码

- `code/web_collector.py`：现有 Telegram Web 采集路径，迁移前需保留可回滚性。
- `code/web_runtime.py`：现有常驻任务参考；gotd 接入应使用窄接口，不将 CLI 任意执行能力传入业务层。
- `%LOCALAPPDATA%\DSHTargetBot`：本机私有 CLI、账号配置和 session 的候选存储位置，不进入仓库。

## 变更记录

- 2026-12-08：建立提案。gotd/cli 登录和 V2Ray SOCKS5 连通性仍待实测。
- 2026-12-09：原始对话过滤器响应已确认包含共享文件夹，而 v0.12.1 的普通列表跳过该类型。开发版通过固定只读命令读取共享文件夹并按聊天类型与数字 ID 核验成员。成员变化与失败路径使用模拟响应验证，实际群名单同步待联调。
