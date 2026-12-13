# 项目文档

## 当前开发状态

- [实现与验收状态](实现与验收状态.md)：当前分支、已完成部分、未通过或尚未执行的验证。
- [需求基线](需求基线.md)：确认后的范围和行为边界。
- [机器人需求说明](TG群潜在客户识别机器人-需求说明.md)：面向开发人员的完整需求。
- [详细设计](详细设计.md)：按当前已确认方向描述组件、批次、复核、存储、运营命令、故障恢复和验收方案。
- [ADR-0001：Telegram 采集客户端](decisions/0001-telegram-client.md)：gotd/cli 事件监听、断线补读与批次防抖的待验证方案。
- [ADR-0002：旧 DSH 复核提案](decisions/0002-model-review.md)：已被 ADR-0003 取代，保留为历史记录。
- [ADR-0003：直接模型 API 复核](decisions/0003-direct-model-review-api.md)：首期实际模型复核方案。
- [ADR-0004：持续运营私聊助手与记忆审批](decisions/0004-operator-chat-assistant.md)：共享复核模型、持久私聊队列、上下文压缩和用户确认记忆的设计。
- [ADR-0005：筛选健康状态与异常提醒](decisions/0005-runtime-health-alerts.md)：区分正常无命中、部分/严重异常及恢复通知，并说明进程崩溃告警边界。
- [ADR-0006：独立的 CCmax 上游发现管线](decisions/0006-independent-upstream-pipeline.md)：共享采集数据，上下游队列、状态和通知分别隔离。
- [ADR-0007：独立网页联系名单](decisions/0007-operator-web-panel.md) 说明与 Telegram 共用名单的方式和 HTTPS 部署条件。

## 技术与部署资料

- [代码与运行说明](../code/README.md)：现有代码目录说明。该文件包含旧原型信息，使用前请先看实现状态。
- [Windows DSH npm 部署记录](../dsh/WINDOWS-DSH-NPM.md)：本机 npm 版 DSH 与 Python 适配器的验证边界。
- [Windows foundation 集成记录](../dsh/WINDOWS-INTEGRATION.md)：早期 Telethon 方案的接口记录；当前需求已确定使用 Telegram Web，不能作为现行采集操作手册。
- [旧版交付说明](../README-交付说明.md)：历史原型已由当前状态说明取代。
