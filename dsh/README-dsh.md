# DSH 运行环境说明（脱敏）

## 版本与启动
- DSH（DeepSeek Harness）Web GUI，自 `/data/dsh-runtime/node_modules/@deepseek-ai/dsh` 的 `lib/bin.js` 启动：
  ```
  node /data/dsh-runtime/node_modules/@deepseek-ai/dsh/lib/bin.js web --no-open
  ```
- 本机监听 `127.0.0.1:3082`；前置 nginx 监听 `127.0.0.1:3080` 反代到 3082。
- 未使用 systemd；如需常驻，可参考：
  ```
  [Unit]
  Description=DSH web
  After=network.target
  [Service]
  WorkingDirectory=/data/dsh-runtime
  ExecStart=/usr/bin/node /data/dsh-runtime/node_modules/@deepseek-ai/dsh/lib/bin.js web --no-open
  Restart=on-failure
  Environment=HOME=/data/home
  [Install]
  WantedBy=default.target
  ```

## nginx 要点
- `proxy_pass http://127.0.0.1:3082;`
- 必须转发 `Upgrade`/`Connection` 头以支持 WebSocket（HMR 与流式输出）。
- 只绑 `127.0.0.1`，不对外暴露端口。

## 配置
- `dsh/cordis.patch.yml`：已把 `apiKey` / `baseURL?key=` 全部替换为 `${PROVIDER_API_KEY}`，结构保留。
- `dsh/credentials-keys.txt`：仅列凭据键名（值为 `<set-me>`）。

## 本机需要的环境变量（仅名称）
| 变量 | 用途 |
|---|---|
| `TCCXY2_API_KEY` | 复核模型 OpenAI 兼容接口的 key |
| `TYPESAFE_API_KEY`（如用） | JEV 分类调用的 key |
| `TELEGRAM_PROXY`（如用） | 采集浏览器的代理 |
