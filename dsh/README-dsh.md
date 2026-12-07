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

## DSH 会话 API 只读核查（2026-12-07）

本仓库可见的 DSH 证据只有上文记录的 Web GUI 启动命令、监听地址、nginx 反向代理
和 `cordis.patch.yml` 的 provider/model 配置；没有 DSH 服务端源码、安装包、API
路由清单、会话端点或认证约定。当前 Windows 主机只读检查 `127.0.0.1:3082`、
`127.0.0.1:3080` 和 `127.0.0.1:9333`，没有对应监听端口，HTTP 请求均被拒绝。

结论：**当前环境无法验证或调用 DSH 会话 API；API 是否存在仍未知**。拒绝连接只
证明本机当前没有这些监听服务，不能证明 DSH 没有会话 API。要确认可用性，需要
在实际 DSH 运行主机取得对应版本的安装包/源码或官方 API 文档，并在服务运行时
对其已记录的会话接口做只读验证。此 Windows 运行器不猜测路由、不读取 Web GUI
内部存储，也不把模型 provider 的 OpenAI 兼容端点误称为会话 API。

## Windows npm 包证据（2026-12-07）

本机用户私有 npm 安装已核实 @deepseek-ai/dsh@0.2.2-rc.5，CLI 入口为 lib/bin.js。sdk help 明确是 stdio JSON-RPC server；包内也有 @deepseek-ai/dsh-api-session-controller，文档描述 API Gateway 下的 Session lifecycle/history Remote namespace。包内组件存在不证明本项目已有可用 transport。当前 Python runtime 没有 DSH JSON-RPC/Gateway client，所以 dsh_review 仍明确 unavailable。部署细节见 WINDOWS-DSH-NPM.md。
