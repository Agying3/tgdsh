# Windows DSH npm 部署证据

本文只记录本机已安装的 @deepseek-ai/dsh@0.2.2-rc.5 包和 Windows 部署边界。安装目录、DSH_HOME、profile、session、日志和 API key 都属于当前 Windows 用户私有数据，不提交到仓库。

## 当前 adapter 状态（2026-12-07）

文档后面的“未实现 transport”结论反映 adapter 开发前的检查结果，现已部分过时。开发分支 `feature/telegram-runtime` 新增了 `code/dsh_npm_adapter.py`：通过 SDK profile 的 stdio JSON-RPC 启动 npm DSH，复用 `telegram-review` session，校验结构化复核结果，并保留候选前后文。该 adapter 的 13 项离线测试曾通过。

这不代表线上 DSH 调用已经验收：没有执行真实模型请求，尚未确认用户配置的 provider 凭据、登录状态或真实 session 握手。且常驻运行器仍未合入主分支，须查看[当前实现与验收状态](../docs/实现与验收状态.md)。

## 已核实的包

- 包版本：@deepseek-ai/dsh@0.2.2-rc.5
- Node 要求：>=24.9.0
- CLI：node_modules\@deepseek-ai\dsh\lib\bin.js
- bin：dsh -> lib/bin.js
- --version 输出 0.2.2-rc.5
- CLI help 支持 --profile、--from-default-profile、--patch、--dump-config、--dump-config-schema、--dump-default-config
- 发行版 profile：web、headless、sdk、sdk-minimal、acp

本机已运行且不需要 API key 的只读检查：

    $env:DSH_HOME = "$env:LOCALAPPDATA\DSHTargetBot\dsh-home"
    $dsh = "$env:LOCALAPPDATA\DSHTargetBot\dsh-npm\node_modules\@deepseek-ai\dsh\lib\bin.js"
    node $dsh --version
    node $dsh --profile web --dump-default-config
    node $dsh --profile headless --help
    node $dsh --profile sdk --help
    node $dsh --profile sdk --dump-default-config

sdk help 说明它通过 stdio JSON-RPC 服务 SDK client，直到 client 断开；它不是 HTTP endpoint。headless help 支持 --json、--session-id 和 --permission-mode，可执行一次任务，但不能把它当作本项目 Python dsh_review 的会话适配器。

## 用户私有目录

    %LOCALAPPDATA%\DSHTargetBot\
    ├─ dsh-npm\                         npm 安装根，不进 git
    │  └─ node_modules\@deepseek-ai\dsh\
    └─ dsh-home\                        DSH_HOME，不进 git
       ├─ profiles\web\                 DSH 管理的 web profile
       │  ├─ package.json
       │  ├─ cordis.yml
       │  └─ cordis.patch.yml           用户配置，不得覆盖
       └─ overlays\
          └─ windows-foundation-web.yml 项目提供的显式 --patch overlay

包内 @deepseek-ai/dsh-home-paths 文档确认路径优先级：显式配置、环境变量 DSH_HOME、最后回退用户目录下的 .dsh。本项目将 DSH_HOME 设为 %LOCALAPPDATA%\DSHTargetBot\dsh-home，避免写源码目录。

## 安装与初始化

Node.js 24.9 或更高版本就绪后，在仓库根目录运行：

    $installRoot = "$env:LOCALAPPDATA\DSHTargetBot\dsh-npm"
    New-Item -ItemType Directory -Force $installRoot | Out-Null
    npm install --prefix $installRoot --save-exact --no-audit --no-fund "@deepseek-ai/dsh@0.2.2-rc.5"
    pwsh -NoProfile -File .\resources\Initialize-DSHHome.ps1

初始化脚本校验包版本和 lib\bin.js，创建 web profile，并把 dsh\cordis.patch.yml 复制到 dsh-home\overlays\windows-foundation-web.yml。该复制不覆盖已有文件；不会覆盖 DSH 管理的 profile，也不会改动 profile 自己的 cordis.patch.yml。启动时显式引用 overlay：

    $env:DSH_HOME = "$env:LOCALAPPDATA\DSHTargetBot\dsh-home"
    $dsh = "$env:LOCALAPPDATA\DSHTargetBot\dsh-npm\node_modules\@deepseek-ai\dsh\lib\bin.js"
    node $dsh --profile web --patch "$env:DSH_HOME\overlays\windows-foundation-web.yml"

初始化脚本只在其子进程内设置 DSH_HOME，避免未经确认修改用户环境变量。通过 -DshHome 可指定其他目录，但必须在 LOCALAPPDATA\DSHTargetBot 内。后续启动前请在当前 PowerShell 会话显式设置 DSH_HOME。源码版本仅作为将来开发选项；当前部署固定使用 npm 包。

## Provider 与 SDK 复用边界

Web 和后续 SDK adapter 必须使用同一个 DSH_HOME，SDK 启动也要显式传入对应 home。Web UI 保存的模型/provider 选择只属于对应 profile/session 设置；不能推断 UI 选择会自动应用到 SDK session。SDK client 还必须用兼容的 provider/model 参数初始化，并完成其自己的 session/create 或 session/prompt 协议。具体初始化字段应以集成 adapter 的 SDK client 文档和实际 RPC 握手为准。

本仓库 cordis.patch.yml 中 provider 键只引用 TCCXY2_API_KEY、GZGM_API_KEY、GPT_API_KEY、GPP_API_KEY 环境变量；模板没有秘密值。不要读取、打印、复制或使用 TYPESAFE_API_KEY，也不要为了验证而调用模型。首次真实 provider 调用需由用户另行配置并授权。

## Profile 与 session API 证据

本机 --profile sdk --help 证明 sdk profile 是 stdio JSON-RPC server。已安装包还含 @deepseek-ai/dsh-api-session-controller；该包内 README 描述 Host ctx.sessionController、Client session Remote namespace 和 API Gateway 的 Session lifecycle/history 方法。这属于包内组件证据，不等同于本项目存在可用 DSH transport。

未执行模型请求或有效 session 的 headless 任务；没有验证 provider credentials，也没有验证真实部署下的 SDK JSON-RPC 握手。`--dump-config-schema` 检查曾以退出码 1 失败并报告 Loader tree carrier 错误，因此不能据此声称所有 profile/schema 检查通过。当前 adapter 走 SDK stdio JSON-RPC，不使用猜测的 HTTP 路由；实际运行仍须验证认证、请求/响应和复核结果。
