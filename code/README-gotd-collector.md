# gotd/cli 受限采集适配层

`gotd_collector.py` 是对本地 gotd/cli v0.12.1 `tg.exe` 的窄适配层，依据 `docs/decisions/0001-telegram-client.md` 保留试验性质。已按本机 `tg.exe --help` 和子命令 help 校准参数：全局使用 `--output json`，目录使用 `folders list`、`chats list`，历史使用 `history <peer> --limit N`，监听使用 `watch <peer>`。它只构造并执行这些读取操作；参数使用数组传递，`shell=False`；业务层无法传入任意命令、发送命令、群管理命令或删除命令。

配置读取 `groups.json` 的 `groups` 列表，`enabled: false` 的群会被过滤，按 `(group_peer, message_id, sender_peer)` 写入现有 SQLite。批次先读取已存群游标，再请求 `history`；只有整组解析和写入成功后才推进 `groups.last_message_id`。外部进程失败、JSONL 格式不明或消息缺少必要 ID/文本时，该群报告失败且游标不推进。

CLI 参数协议已按 v0.12.1 help 校准，但账号尚未联机验证；JSON 输出字段在不同版本仍未实测统一，因此协议解码隔离在适配层，当前仅接受 `message_id/messageId/mid/id`、`text/message/body`、`sender_peer/senderPeer/sender_id/senderId`、`time/date/timestamp` 这些候选字段。未知字段保留在解析层之外，不直接进入业务判断。

当前适配层不启动账号登录、不访问 Telegram、不自动配置代理，也不连接 `tg.exe`；生产接线必须由 Windows 运行器显式提供已验证的 `tg.exe` 路径和登录/session 环境。`watch` 只返回事件行，实时事件如何持久化和恢复仍需后续接线。

离线验证：

```powershell
python -m unittest -v test_gotd_collector test_web_collector
python -m py_compile gotd_collector.py test_gotd_collector.py
```
