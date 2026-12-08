# 项目文档

## 当前开发状态

- [实现与验收状态](实现与验收状态.md)：当前分支、已完成部分、未通过或尚未执行的验证。
- [需求基线](需求基线.md)：确认后的范围和行为边界。
- [机器人需求说明](TG群潜在客户识别机器人-需求说明.md)：面向开发人员的完整需求。
- [ADR-0001：Telegram 采集客户端](decisions/0001-telegram-client.md)：gotd/cli 事件监听、断线补读与批次防抖的待验证方案。
- [ADR-0002：模型复核服务](decisions/0002-model-review.md)：不依赖 DSH、直接调用可替换模型服务的待验证方案。

## 技术与部署资料

- [代码与运行说明](../code/README.md)：现有代码目录说明。该文件包含旧原型信息，使用前请先看实现状态。
- [Windows DSH npm 部署记录](../dsh/WINDOWS-DSH-NPM.md)：本机 npm 版 DSH 与 Python 适配器的验证边界。
- [Windows foundation 集成记录](../dsh/WINDOWS-INTEGRATION.md)：早期 Telethon 方案的接口记录；当前需求已确定使用 Telegram Web，不能作为现行采集操作手册。
- [旧版交付说明](../README-交付说明.md)：历史原型已由当前状态说明取代。
