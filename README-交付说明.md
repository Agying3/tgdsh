# TG 找目标机器人 · 交付说明

## 1. 这套系统在做什么
只读采集 Telegram 公开群 → 规则抓买家 → 模型只做排序/标签 → 通过 Telegram Web 私聊把候选推给**固定一个账号**（peer 7378507277）。不群发、不发言、不私聊群成员。

## 2. 架构与数据流
```
poll_loop.py                 17 分钟一轮的窗口（flock 单实例，exit 3 = 已在运行）
 └─ auto_scan.py             一轮流水线
     ├─ web_collector.py     只读采集：点文件夹/搜索 → 打开群 → 读 DOM 气泡 → 写 sqlite
     ├─ buyer_extract.py     纯规则买家提取（动词组 × 资源组，负词排除）
     ├─ buyer_push.py        去重（同一人同一文本 24h 一次）→ 排序 → 拼人话 → 入 __lead__ 发件箱
     ├─ keyword_gate.py      关键词直通，强制进复核（低分也送）
     ├─ observer.py          JEV 初审（阈值 0.35），产出候选
     ├─ auto_review.py       DSV4.1F 复核：decision + ccmax_fit + evidence（必须原文子串）
     ├─ review_round.py      export/apply：把 verdict 写回 llm_reviews
     ├─ command_entry.py     push-new / flush --send / confirm-pushed / 私聊命令入口
     └─ emit_heartbeat       每轮一条人话摘要
```
- 每轮：采集 → 规则提取推送 → 关键词直通 → JEV → 模型复核（只排序）→ 心跳。
- 私聊侧另有 `poll_loop` 每 15–20 秒读一次固定 peer，先回 `1`（幂等）再给答案。

## 3. 依赖与环境变量（只列名称）
- Python 3.13；`websockets`（CDP）、`zstandard` 可选。
- `TCCXY2_API_KEY`：复核模型（`https://api.tccxy.top/v1`，model `deepseek-v4.1-flash`）的 key。
- `TYPESAFE_API_KEY`（可选）：JEV 分类。
- `TELEGRAM_PROXY`（可选）：采集浏览器代理。
- 需 Chromium + 一份**已登录 Telegram Web 的 profile**（不进包）。

## 4. 本机怎么跑
```
cd code
bash start_scan_browser.sh                 # 起 headless Chromium + CDP 9333
python3 poll_loop.py start --max-seconds 28800 --auto-scan-minutes 17
```
- 采集浏览器用独立 profile 副本 `tg-scan-profile`，桌面登录态不受影响。
- 停止：`python3 poll_loop.py stop`（下一轮检查点退出并关浏览器）。

## 5. 安全边界
- 只向固定 peer `7378507277` 发送；`GROUP_SEND_ENABLED=False`，无群发路径。
- 采集严格只读（DOM 读取），不发群消息、不私聊群成员。
- 发件箱状态机：`pending|sending|sent|unknown|failed`；`unknown` 永不自动重发。
- 「只推一次」：`REPORT_CAP=1` + `lead_states`（reported/contacted/ignored 不再出现）+ 24h 去重表。

## 6. 已知问题与待办
1. 词表误伤：`出/cc/max` 曾误判，已收紧；仍需样本回归。
2. 去重：跨群刷屏已按「sender + 前 40 字」合并，仍可能漏掉改写版本。
3. 文件夹点击：`groups` 标签在合并文本 `AllUnread11Personalgr oups9` 中，尚未稳定命中，目前退化为总列表滚动。
4. 心跳重复：曾每轮两条，已删重复调用；需持续观察。
5. `ccmax_fit` 判据：只要官 key 且未拒中转 → `unclear`（试探推）；明确拒中转/一手源头 → `no`。
6. 群覆盖率：`enabled` 过滤未完全生效，`failed_groups` 仍含已禁用 peer。
7. `review_round.apply` 对无 JEV 记录的关键词直通行做兜底（score 0.5）。

## 7. 绝不含
真实密钥、cookie、Telegram 登录态、`.sqlite3` 生产库、日志与锁文件。`groups.json` 仅保留 peer 与群名。样例数据已脱敏。
