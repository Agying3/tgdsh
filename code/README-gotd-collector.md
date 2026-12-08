# gotd/cli 受限采集适配层

`gotd_collector.py` 是 gotd/cli v0.12.1 的只读适配层。运行器用 `chats list` 将群白名单解析成 Telegram 聊天类型与数字 ID，再用单个 `watch` 接收更新。只有匹配白名单的群消息进入本地分析队列。运营账号通过独立的私聊入口核验，汇报只发送给该账号。

配置读取 `groups.json` 的 `groups` 列表，`enabled: false` 的群会被过滤，按 `(group_peer, message_id, sender_peer)` 写入现有 SQLite。批次先读取已存群游标，再请求 `history`；只有整组解析和写入成功后才推进 `groups.last_message_id`。外部进程失败、JSONL 格式不明或消息缺少必要 ID/文本时，该群报告失败且游标不推进。

历史命令实际返回 `schema`/`data` 包装的 JSON，其中消息位于 `data.messages`，适配层会展开该格式以及 JSONL 消息。监听事件只接受配置群 peer，消息必须包含 ID 与文本；未经识别的事件不会进入分析队列。实时事件行格式仍需用实际新消息验收。

启动时和每五分钟补读群历史，SQLite 复合键用于去重。历史补读、运营私聊读写与 `watch` 串行使用同一份登录。历史补读受 `message_limit` 限制，长时间离线后应检查是否超出该窗口。

Windows 常驻运行器、模型设置和启动方式见 [`README.md`](README.md) 的“Windows gotd runtime”部分。账号 session、监控群配置和模型 key 均在本机用户目录或进程环境中。

离线验证：

```powershell
python -m unittest -v test_gotd_collector
python -m py_compile gotd_collector.py web_runtime.py
```
