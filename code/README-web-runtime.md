# Windows 常驻运行

启动前，在本机完成 gotd/cli v0.12.1 扫码登录，并配置监控群、JEV 和复核模型。配置路径、字段和启动步骤见 [README](README.md#windows-gotd-runtime)。

在本目录执行：

~~~powershell
.\web-runtime.ps1 start
.\web-runtime.ps1 status
.\web-runtime.ps1 stop
~~~

状态中的 `watch_groups` 显示群监听情况，`recovery` 显示历史补读结果，`operator_identity_ok` 表示运营私聊身份是否核验成功。采集状态为 `connecting` 时，程序正等待首条匹配的群事件。出现 `Telegram login required` 时先停止运行器，再重新扫码。

Telegram 连接由运行器独占，现场诊断须先停止运行器再执行 gotd 命令。历史补读和运营私聊读写会短暂暂停监听。每五分钟补读最近消息，按已落盘的消息键去重。群暂停后仍可接收运营指令。

复核直接调用配置的模型 API。候选只在 JEV 分数超过阈值后进入审核，临时失败的待审项每分钟重试。后台继续筛选，gotd 运行器仅回复固定运营账号的私聊指令。发「有什么目标」查当前结果，发「筛选复查」处理一批待筛消息后取得一份汇总。汇总要求初筛判为明确买家且接受中转、模型复核确认并有原文证据，按发言人去重，每次最多 8 条。
