# gotd 常驻采集与本地审核

运行脚本暂保留 `web_runtime.py` 文件名，但已切换为 gotd/cli 只读采集，不使用 Telegram Web/CDP、Telethon 或 DSH。消息库、审核队列、通知队列、命令审计、状态及锁默认放在 `%LOCALAPPDATA%\DSHTargetBot\web-runtime`。

先在项目专用 Python 虚拟环境安装 `requirements.txt`。gotd/cli v0.12.1 必须已安装并登录，且 `tg.exe` 可从运行环境的 PATH 找到。runner 不执行登录，也不需要 CDP。

使用已写入的 `%LOCALAPPDATA%\DSHTargetBot\gotd-cli\groups.json` 白名单（runner 不复制、不覆盖）。另配置同目录的 `runtime.json`：

```json
{
  "interval": 1020,
  "threshold": 0.5,
  "context": 20,
  "target_profile": "本机配置的目标画像",
  "jev_endpoint": "本机已确认的服务地址",
  "jev_model": "本机配置的模型名",
  "review_endpoint": "本机已确认的复核服务地址",
  "review_model": "本机配置的复核模型名",
  "review_profile": "本机配置的复核画像",
  "review_adapter_module": "本机适配器模块名"
}
```

白名单格式为 `{ "groups": [{"peer":"@username","name":"群名","enabled":true}] }`。已确认的 13 个 username 由部署方写入该本地文件；文件不存在或没有启用群时启动失败，不会扫所有聊天。进程环境须提供新签发的 `TYPESAFE_API_KEY`；不会读取旧 key 文件。JEV 或复核 endpoint/model/profile/adapter 任一缺失时 run 失败关闭。adapter 模块必须导出 `create_adapter(endpoint, model, profile)` 并返回 `review(candidate)` 对象。

从 `code` 目录运行：

```powershell
python web_runtime.py run
python web_runtime.py status
python web_runtime.py stop
```

`run` 是前台常驻入口，`web-runtime.ps1 start|stop|status` 提供 Windows 控制。`runtime.json` 配置 interval（秒，默认 1020）、threshold（范围 `[0.50,1)`，候选必须严格大于该值）、context（默认 20）、target_profile、jev_endpoint 与 jev_model。单实例锁防止双开。

每批完成后等待 17 分钟再执行下一批。运营账号命令正常情况下约每 17 秒轮询；采集或模型调用执行期间会延迟轮询。恢复时把中断审核还原为待审，把发送状态不明的通知标记为 unknown 而不自动重发，并重新处理本地未完成消息。

JEV 使用既有 `jev_classify.py` 配置。复核模型通过 `WebRuntime(..., adapter=...)` 注入，可返回通用 `target_fit`，runner 在本地映射为旧字段 `ccmax_fit`；未注入或未验证模型时保留 pending。gotd v0.12.1 只使用 `--output json folders list`、`chats list`、`history <peer> --limit N` 等只读参数；不启动无界 `watch`，不调用发送或管理命令。复核上下文为同群现有相邻文本，前后各最多 20 条。

自动汇报仅发送到既有固定运营账号，且只对已完成、`lead`、`ccmax_fit=yes` 的记录按 sender 去重。群消息和目标私聊没有发送路径。命令入口将 `scan`、`review`、`report` 记录到持久队列：`scan` 执行一次采集批次并重置下一批计时，`review` 只处理待审核队列，`report` 生成目标汇报。重复命令消息不重复入队。中断中的指令在重启后重新执行；采集和 outbox 写入按持久键去重，但进程在扫描执行中崩溃时无法保证外部 JEV 调用仅发生一次。

离线测试：`python -m unittest -v test_web_runtime test_gotd_collector test_review_round`。CLI 参数形状按本机 v0.12.1 help 校准；JSON 字段与真实群 history peer 格式仍需验证。自动运行前必须由操作者确认每个配置 peer，绝不从 `chats list` 自动扩展白名单。
