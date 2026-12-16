# tgdsh

tgdsh 用一个 Telegram 普通账号读取指定群，帮你找两类 CCmax 中转线索。**上游**包括直接供货方、转售代理和渠道引荐人。**下游**是可能购买中转的客户。机器人只向指定运营账号私聊汇报，由你决定是否联系对方。运行不需要 DSH。

<p align="center">
  <a href="docs/screenshots/inbox-desktop.png"><img src="docs/screenshots/inbox-desktop.png" width="72%" alt="电脑版筛选名单、查看线索重点和群聊原话"></a>
  <a href="docs/screenshots/inbox-mobile.png"><img src="docs/screenshots/inbox-mobile.png" width="25.76%" alt="手机版查看详情、切换下一位或标为已联系"></a>
</p>
<p align="center">线索收件箱 · 左侧为电脑版，右侧为手机版。所有截图均使用演示数据，点击可查看原图。</p>

<details>
<summary>午夜紫 · 深色模式下查看名单和线索原话</summary>

<p align="center">
  <a href="docs/screenshots/inbox-night-desktop.png"><img src="docs/screenshots/inbox-night-desktop.png" width="72%" alt="午夜紫电脑版收件箱，左侧是未联系名单，右侧是所选线索的原话"></a>
  <a href="docs/screenshots/inbox-night-mobile.png"><img src="docs/screenshots/inbox-night-mobile.png" width="25.76%" alt="午夜紫手机版线索详情，可切换下一位或标为已联系"></a>
</p>

</details>

<details>
<summary>机器人控制台 · 同时找上下游，查看心跳、队列和最近活动</summary>

<p align="center">
  <a href="docs/screenshots/status-desktop.png"><img src="docs/screenshots/status-desktop.png" width="72%" alt="运行中的电脑版控制台，展示监听群数、上下游队列及运营私聊积压"></a>
  <a href="docs/screenshots/status-mobile.png"><img src="docs/screenshots/status-mobile.png" width="25.76%" alt="运行中的手机版控制台，可切换筛选方向或停止机器人"></a>
</p>

</details>

<details>
<summary>来源群聊 · 按群查看未联系人数</summary>

<p align="center">
  <a href="docs/screenshots/groups-desktop.png"><img src="docs/screenshots/groups-desktop.png" width="72%" alt="电脑版按未联系人数排列来源群"></a>
  <a href="docs/screenshots/groups-mobile.png"><img src="docs/screenshots/groups-mobile.png" width="25.76%" alt="手机版选择来源群筛选名单"></a>
</p>

</details>

<details>
<summary>智能搜索 · 组合时间、现签和价格条件</summary>

<p align="center">
  <a href="docs/screenshots/search-desktop.png"><img src="docs/screenshots/search-desktop.png" width="72%" alt="电脑版输入查询并选择筛选条件"></a>
  <a href="docs/screenshots/search-mobile.png"><img src="docs/screenshots/search-mobile.png" width="25.76%" alt="手机版点选标签组合多个条件"></a>
</p>

</details>

<details>
<summary>上游对比 · 核对报价、RPM 和供货原话</summary>

<p align="center">
  <a href="docs/screenshots/compare-desktop.png"><img src="docs/screenshots/compare-desktop.png" width="72%" alt="电脑版并排比较两家上游的供货条件"></a>
  <a href="docs/screenshots/compare-mobile.png"><img src="docs/screenshots/compare-mobile.png" width="25.76%" alt="手机版点选价格查看原话和出处"></a>
</p>

</details>

<details>
<summary>数据统计 · 查看近 7 天、近 30 天或全部记录和来源群排名</summary>

<p align="center">
  <a href="docs/screenshots/statistics-desktop.png"><img src="docs/screenshots/statistics-desktop.png" width="72%" alt="电脑版七天内新增上下游和联系进度"></a>
  <a href="docs/screenshots/statistics-mobile.png"><img src="docs/screenshots/statistics-mobile.png" width="25.76%" alt="手机版每日新增线索柱状图和群排名"></a>
</p>

</details>

<details>
<summary>通知中心 · 设置汇总频率、查看已读记录</summary>

<p align="center">
  <a href="docs/screenshots/notifications-desktop.png"><img src="docs/screenshots/notifications-desktop.png" width="72%" alt="电脑版选择提醒方式并查看管理员已读记录"></a>
  <a href="docs/screenshots/notifications-mobile.png"><img src="docs/screenshots/notifications-mobile.png" width="25.76%" alt="手机版勾选通知并批量标记已读"></a>
</p>

</details>

## 网页联系名单

在已运行过机器人的电脑上，从仓库根目录启动独立工作台。只启动网页时，机器人可以保持停止。

```powershell
python -m pip install -r code/requirements.txt
python code/operator_web.py
```

第一次启动前先初始化三个本机账号；命令会安全地提示输入密码，只在 `%LOCALAPPDATA%\DSHTargetBot\web-panel\users.json` 保存 PBKDF2 加盐哈希：

```powershell
python code/operator_auth.py --init "$env:LOCALAPPDATA\DSHTargetBot\web-panel\users.json"
```

`root` 和 `admin` 是管理员，`i` 是只读账号。登录时选择账号卡片并输入密码。管理员可标记联系状态、调整通知方式并查看访问记录；只读账号可以浏览线索和通知，能看到昵称，目标用户名、来源群名和 Telegram 跳转链接会隐藏。通知已读状态分别按账号保存，管理员在通知中心能看到另一位管理员是否已读；管理员访问线索详情和群聊上下文也会记下账号与时间。若使用 `DSHTARGETBOT_HOME` 或 `--data` 指向自定义数据目录，请把 `users.json` 放到对应数据根目录的 `web-panel` 下。按 Ctrl+C 关闭前台启动的网页，重启网页后需要重新登录。

- 收件箱默认显示未联系的人。可筛选有 Telegram 用户名或仅有昵称的目标，按上游、下游筛选，或搜昵称、账号和群名。名单提供多选和批量标记/恢复已联系；通知中心也支持多选标为已读，且已读回执按登录账号保存。「群聊」列出当前联系状态下有线索的来源群。同一账号在总数里只计一次。
- 已知代发号“港澳台-盗刷官key”“亿鸿发”“芒星广告代发”及符号/编号变体会从名单隐藏，不会合并不同账号或删除证据；页面会显示隐藏数量，代发源头识别暂不包含在本阶段。
- 管理员选中一人，点账号或群名即可复制。可查看原话全文、切换来源、打开 Telegram 原消息，或查看本地留存的同群前后各最多 20 条消息。手机点「返回名单」切回列表。
- 点「标为已联系」自动切到下一位。可以立即撤销，或在「已联系」中恢复。网页与 Telegram `#list` 共用联系记录。名单每 30 秒同步一次，工具栏可手动刷新。
- 在「设置」中开启「午夜紫深色模式」，或让名单只显示昵称。最小化窗口会保留登录，关闭窗口会退出登录。
- 网页只监听本机。公网使用需要另配 HTTPS 入口，见 [网页部署说明](docs/decisions/0007-operator-web-panel.md)。

#### 交互与动效方向

以下是[已确认的设计目标](docs/decisions/0007-operator-web-panel.md)，各项通过桌面和手机的浅色、深色模式验收后再列为已上线功能。

- **查看线索**：用字号、字重和颜色区分昵称、原话与来源。新线索合并提示，查看上下文时突出原话，返回后保留阅读位置。
- **处理线索**：搜索条件可逐个移除；复制后在原处提示；标为已联系时盖上像素印章，并保留撤销入口。
- **判断运行状态**：像素猫和处理流水线展示真实运行状态与队列数据。数据不可用时明确标注，避免把未知显示为零。
- **减少打扰**：菜单、主题切换、数字变化、加载和空列表只用短动画，遵循系统的「减少动态效果」设置。手机支持手势的操作也保留可见按钮。

### 机器人控制台

点「助手」、像素猫或底栏状态，打开[机器人控制台](http://127.0.0.1:8765/#status)。打开网页不会自动启动机器人。

「服务状态」分开显示 Telegram 收信、JEV 初筛和 LLM 复核。点卡片查看上下游最近成功时间、近期失败记录与手动检查耗时。超过 30 分钟没有新样本时会提示待确认。队列积压单独显示，检查通过后旧消息仍会按原流程处理。

管理员可以单独点「检查」或点「立即检查全部」。Telegram 核对监听进程、心跳和收信记录，模型用已保存的配置发送一条固定测试短句，主备分别测试，会产生少量用量。修改模型配置后，运行中的机器人仍需重启才能使用新配置。每项检查间隔 15 秒，最近 10 次手动检查的通过次数在面板重启或重新保存配置后清空。

**只有管理员可以操作以下控件。**

<p align="center">
  <a href="docs/screenshots/status-night-desktop.png"><img src="docs/screenshots/status-night-desktop.png" width="72%" alt="午夜紫电脑版控制台，机器人已停止，已勾选只找上游，下方展示上次运行记录"></a>
  <a href="docs/screenshots/status-night-mobile.png"><img src="docs/screenshots/status-night-mobile.png" width="25.76%" alt="午夜紫手机版控制台，扫码登录和启动机器人是两个独立入口"></a>
</p>

| 想做什么 | 操作和结果 |
| --- | --- |
| 只登录 Telegram | 停机时点「扫码登录」。已有登录会先核验，成功后仍保持停机。 |
| 开始找线索 | 勾选「找上游」「找下游」或两项全选，点「启动机器人」并确认。若需要登录，扫码通过后会按刚才确认的方向继续启动。 |
| 切换筛选方向 | 例如只想找供货方，保留「找上游」、取消「找下游」，再点「应用方向」。运行中无需重启；停机时也可提前保存。面板自动刷新会保留尚未应用的勾选。 |
| 停止监听 | 点「停止机器人」并确认。当前任务收尾后退出，网页仍可查名单和上次运行记录。 |

控制台每 10 秒刷新。启动、停止或切换方向后，网页会在一分钟内每 2 秒核对一次。勾选框表示保存的配置，任务概览显示机器人最近回报的方向。看到「等待机器人确认」说明操作还没有得到回报。停机时保存的方向会在下次启动时使用。

策略说明单独加载，加载失败仍可操作控制台。状态连接中断时，网页标记上次记录并提供「重新连接」。出现「JEV 初筛密钥已过期」时，监听仍可能正常，但新消息会积压。更新运行机器上的 `TYPESAFE_API_KEY` 后停止并重新启动机器人，再检查初筛是否恢复。

<details>
<summary>Telegram 扫码步骤与弹窗预览 · 午夜紫（演示图案，不能用于登录）</summary>

在手机 Telegram 打开「设置 → 设备 → 连接桌面设备」，扫描控制台弹窗中的二维码。登录窗口有效期为 2 分钟，期间二维码会自动刷新。关窗即取消等待，超时可点「重新获取」。如果账号要求两步验证，请在运行机器人的电脑上完成登录。

<p align="center">
  <a href="docs/screenshots/telegram-demo-night-desktop.png"><img src="docs/screenshots/telegram-demo-night-desktop.png" width="72%" alt="电脑版 Telegram 扫码弹窗，显示剩余时间及仅登录提示，图案为模拟数据"></a>
  <a href="docs/screenshots/telegram-demo-night-mobile.png"><img src="docs/screenshots/telegram-demo-night-mobile.png" width="25.76%" alt="手机版 Telegram 登录弹窗，展示扫码路径和取消按钮，图案为模拟数据"></a>
</p>

</details>

**怎么确认正在找线索？** 「已登录」只表示 Telegram 账号可用。启动后看「运行正常」、最近心跳和「群消息采集」，再看上下游待处理数量和最近活动。页面可见时每 10 秒刷新一次。进程仍在但心跳超过 15 分钟未更新时，面板会提示疑似卡住。停机后显示的是「最后一次运行记录」。

### 选择主模型和兜底模型

管理员打开「助手 → 模型配置」，分别配置主模型和可选兜底模型各自的 API 地址、Key 和模型名，并分别从对应供应商拉取模型列表。地址通常以 `/v1` 结尾，服务需支持 `GET /models`；不支持时可直接填写模型名。更改任一 API 地址时，请重新填写对应的 Key。拉取列表不会保存改动。配置完成后保存并重启机器人。

复核和聊天共用主模型与兜底模型，JEV 初筛独立。**主模型和兜底模型可以使用相同的 API 地址和模型名，但必须使用不同的 API Key。** 要关闭兜底，点「清空兜底」并保存。主模型连续两次请求失败（含重试、超时或返回空内容），触发切换的请求会立即由兜底模型接手，鉴权错误也按失败计入切换。10 分钟后的下一次请求会试用主模型，成功就恢复，失败则继续使用兜底并等待下一次探测。共用地址时，如果服务整体不可用，换 Key 也无法恢复。密钥保存在本机私密配置中，网页只显示配置状态和末四位。

### 工作台工具

| 功能 | 从哪里打开 | 怎么用 |
| --- | --- | --- |
| 上游对比 | 工具栏「对比」 | 选择 2–4 家上游，查看高亮差异。点数值查看原话、出处和时间，点名字返回详情。缺少证据的条件显示「未知」。 |
| 智能搜索 | 名单搜索框或旁边的漏斗 | 输入 `价格低于0.9的上游`，也可组合「最近三天」「现签」「RPM≥2000」等条件。预设条件在浏览器本地解析，退出登录会清空本页搜索历史。 |
| 数据统计 | 工具栏「统计」 | 切换近 7 天、近 30 天或全部。查看入库量、新增上下游、去重人数、用户名覆盖、联系进度、来源群排名和模型用量。点柱状图查看该日或该月数据。 |
| 通知中心 | 工具栏铃铛 | 查看最近 100 条通知，可选中多条或全部标为已读。管理员可设置 Telegram 逐条提醒（默认）、仅重点、每小时整点汇总、每天 09:00 汇总或仅网页显示。 |

统计按运行机器的本地日期计算，近 7 天和近 30 天均含今天。「全部」从最早留存记录开始，超过 60 天按月展示。上下游按各自首次命中计数，新增人数跨方向去重。「其中已联系」表示这批新增名单当前的联系状态。来源群按区间内有命中的人数排名，包含之前已发现的人，每群内去重。

搜索按记录的价格数值比较，不换算币种和计费单位。统计中的 JEV 金额为估算，复核只统计结果条数。选择「仅网页显示」后，仍可在 Telegram 私聊使用 `#list` 等指令。

升级时需要让网页和机器人都加载新版。保存提醒设置后，从下一条新线索生效。切换模式会取消尚未生成的汇总，已经排队的 Telegram 消息仍会发送。汇总按机器人所在电脑的时间计算。重点提醒包括单渠道单模型达到 2000 RPM 的明确上游，以及采购意向分至少 0.80 的已确认买家。这个分数只影响提醒。

## 在运营私聊里使用

| 发给机器人 | 作用 |
| --- | --- |
| `你能找上游吗` 或 `检查状态` | 查看上下游开关、上游实际运行情况、近 24 小时初筛和复核量、失败待重试数 |
| `查上游` | 查看供货和待判断线索，包括账号、来源群、理由和原话 |
| `#list` | 查看未联系的上游、待判断潜在上游和下游客户；可加 `上游` 或 `下游` |
| `#list 已联系` / `#list 全部` | 查询历史联系对象，或查看所有已发现对象 |
| `下一页`、`详情 03`、`01 03 已联系`、`恢复 03` | 分页查看、查看完整证据、批量标记联系状态或恢复未联系状态；编号固定不随排序变化 |
| `上游补充 03 对方说可以先用后付` | 使用名单编号或 `@用户名`。补充内容默认按对方自述记录，明确说明“我已测试”才记为用户验证 |
| `开启上游` / `关闭上游` | 单独控制供货筛选 |
| `开启下游` / `关闭下游` | 单独控制采购筛选。只想找供货方时，开启上游并关闭下游 |
| `有什么目标` / `筛选复查` | 查询下游线索，或处理一批积压消息 |
| `已联系 @用户名` | 标记已跟进的下游账号，避免重复汇报；也可使用名单编号 `03 已联系` |
| `#群` | 列出可用的 Telegram 文件夹，再回复编号切换监听范围 |

`#list` 按联系价值排序，每页最多 10 人。同一账号跨群只占一个编号，兼有上下游身份时可用 `详情 03` 看两边的证据。翻页沿用上次查询顺序，重新发 `#list` 刷新。没有公开用户名时显示昵称和“无用户名”。

把示例编号换成实际编号，发 `01 03 05 已联系` 可一次标记多人。只要有一个编号不存在，整批都不会修改。标记后该账号从未联系名单隐藏；降价、新能力等上游变化仍可提醒，不会自动恢复。发 `恢复 03` 撤销标记，历史证据保留。

## 怎么筛

群消息在本机存一份。上下游默认看同一批群，各自排队、评分、复核和去重。每批最多处理 50 条。上游凑满 50 条即可开始，未满时等群消息静默 2 分钟，最迟等 17 分钟。上游从最近 7 天的消息中优先补读最新内容。关闭其中一路不影响另一路和群消息采集。

上下游在调用 JEV 前，各自扫完当前范围内尚未预筛的积压，分批保存进度。纯表情、简单寒暄和明显无关的推广保留作上下文，跳过模型。短询价、报价和「收」「出」「+1」仍保留。已完成的消息不重跑。

同一天、同一已知账号的相同长文案（至少 30 字符），在同群、同模型、同策略、同上下文时可复用本方向成功的初筛结果。无上下文的长供求文案还可跨群复用，忽略首尾装饰和空白差异。改价、换账号、含遮挡联系方式时重新判断。复用发生在取批评分时，每条消息仍保留独立来源和复核机会。

在「助手 → 筛选流水线」查看各方向待预筛、待 JEV、待复核，以及升级后本地保留记录中的已过滤和已复用数量。同一消息可进入两条队列，不能相加当作消息总数。按最近最多 10 分钟的积压净减少量估算清空时间，至少采样 2 分钟。上游估算包含复核，下游只估算到初筛结束。积压没有下降时不显示预计时间。

上下游分别计算可以立即初筛的积压。达到 500 条时，优先处理最近入队的采购、供货、询价等消息，降至 200 条时恢复按顺序处理。优先模式每批先保留原有的上游重试名额，其余名额最多 70% 用于近期业务消息，剩余按排队顺序处理。没有关键词的消息也会筛选。

JEV 分别判断供货和采购意向，分数**严格大于 0.50** 才送给复核模型。模型参考同群前后各最多 20 条消息。报告中的供货条件来自对方自述，仍需核实。只提渠道或技术、供货关系不清的账号会单列为“待判断”。接口失败或原话无法核对时保留重试。

如果一直没收到上游线索，先发 `检查状态`。初筛有进度、复核为零，可能是还没有消息超过阈值。初筛长期为零时，检查是否暂停、群里有没有新消息、上游是否已加载，以及是否有异常提示。

## Windows 运行

先准备 Python、gotd/cli 登录会话、JEV 和复核模型 API，再配好监控群和运营账号。扫码、配置、排错步骤看[运行手册](code/README-web-runtime.md)和[配置说明](code/README.md#windows-gotd-runtime)。

在仓库根目录进入 `code`，按需执行启动、查询或停止命令。

```powershell
cd code
.\web-runtime.ps1 start
.\web-runtime.ps1 status
```

更新代码后需要重启。先运行 `.\web-runtime.ps1 stop`，等 `status` 显示 `running=false` 再运行 `start`。通过 `upstream_loaded` 确认上游任务已加载，再看 `upstream_queue` 中的初筛、复核计数是否增长。仅看到开关开启不能说明已有消息通过筛选。

Telegram 登录文件、模型密钥和消息数据库保存在本机私有目录，不要提交到 GitHub。

## 当前状态

已用真实群消息验证上游初筛、模型复核和运营私聊发送。长时间断线恢复和持续运行稳定性还需要进一步验证。

群聊学习功能仍待开发。计划是从近 7 天消息中寻找新的需求表达，回放比较后，再通过运营私聊讨论规则草案。新规则只有在运营人员同意后才会生效。

详细需求和设计见[文档目录](docs/README.md)。已完成及待验证事项见[实现与验收记录](docs/实现与验收状态.md)。


### 启动控制区的筛选策略（只读）

网页「助手 / 启动机器人」区域会显示当前实际生效的策略版本、上游/下游开关、JEV 阈值、上下文条数、纳入/排除规则、模型复核要求和疑似代发规则。该区域只读，不显示 API 密钥或模型内部推理。

上游线索必须同时有 CCmax/Claude/兼容 Claude API 产品证据和中转、号池、供货、现签、转售或代理等服务证据；只有 AWS、AZ、GPT/Gemini、普通官 Key、成品账号或泛称 API 的内容会被排除。疑似代发仅隐藏上游展示，保留原账号、证据及管理员核查能力，不影响同账号的下游线索。
