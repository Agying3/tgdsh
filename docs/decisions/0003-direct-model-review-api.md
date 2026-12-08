# ADR-0003：复核阶段直接调用可配置模型 API

- 状态：Accepted（用户于 2026-12-08 明确确认）
- 记录日期：2026-12-08
- 取代：[ADR-0002](0002-model-review.md)
- 关联记录：[机器人需求说明](../TG群潜在客户识别机器人-需求说明.md)

## 背景

机器人先用 JEV 评估群消息，再对采购意向分数超过阈值的候选复核。用户明确指出首期复核应直接调用模型 API；机器人不需要启动或依赖 DSH。用户提供了兼容 API endpoint、API key 和期望的 Flash 模型。密钥不得写入源码、文档、日志、运行配置 JSON 或 Git。

## 决策

JEV 的 `purchase_intent_score` 严格大于配置阈值（默认 `0.50`）后，候选进入持久化复核队列。复核器以可替换 adapter 直接调用 OpenAI-compatible Chat Completions API。endpoint、model、target profile 和 API key 环境变量名均可配置；HTTP 凭据仅从 Windows 当前用户环境变量读取。

复核输入包含目标画像、候选原文、发送者/来源信息及候选前后各最多 20 条同群文字上下文。模型必须返回 JSON：`decision` 为 `lead|uncertain|not_lead`，`target_fit` 为 `yes|no|unclear`，并提供理由及来自候选原文的逐字证据。API 超时、可重试 HTTP 错误或短暂连接错误按有限重试策略处理；持续失败、结构无效或证据不属于原文时，不得生成确认线索通知，队列保留可恢复状态。

## 后果

- 机器人不需要安装或运行 DSH；复核模型由配置选择，便于换 endpoint/provider/model。
- 直接 API 调用会把候选消息和同群上下文发送给配置的服务，调用方负责确认服务条款、数据处理方式和费用。
- 用户指定的模型别名需与服务端实际模型 ID 一致。`api.tccxy.top/v1/models` 返回的模型列表不含 `deepseekv4flash`；验收使用列表提供的 `deepseek-v4.1-flash`。
- 输出仍经过本地决策、适配度和原文证据校验；模型输出不得单独触发对潜在客户的私聊或群内发言。

## 验收

1. fake HTTP 测试覆盖请求格式、目标画像、有限重试、错误 fail-closed 和证据验证。
2. 真实模型列表可读取，并使用列表中的模型完成一条真实复核请求。
3. 机器人在没有 DSH 安装或 session 的环境下可启动；真实 Telegram 流程仍需继续验收。

## 变更记录

- 2026-12-08：依据用户最新确认，采用直接 API 复核；ADR-0002 标记为已过时并保留历史内容。
