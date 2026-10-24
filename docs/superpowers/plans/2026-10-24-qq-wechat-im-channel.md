# QQ/微信作为小钰收发窗口：实施计划

> 状态：**待审核（2026-10-24）**。调研依据见 [2026-10-23 通道全景调研](../../research/2026-10-23-social-im-agent-integration-survey.md) 与 2026-10-24 补充核实（本文 §1 已内嵌结论与来源）。
>
> 一句话：用户在产品里**扫码绑定自己的 QQ 机器人 / 微信 ClawBot**，之后在 QQ/微信里 1 对 1 给小钰发消息安排任务，小钰执行并把结果（含后台任务终态、主动动态）回报到同一会话。**两条主通道都是官方形态、零企业认证、无需公网回调。**

---

## 0. 目标与非目标

**目标**

1. 用户可在产品内绑定 QQ / 微信两个可选收发通道（account 维度，每通道一条绑定）。
2. 收信：IM 消息 → 小钰（assistant agent）会话，走与站内一致的对话链路（含工具、后台任务、语音/图片多模态）。
3. 回报：小钰的回复、后台任务终态、主动动态（notify/strong 级）投递到用户绑定的 IM 通道；受平台窗口限制时**显式降级**（落库 + 站内提醒），绝不静默丢。
4. 通道是**可选项**：不绑定的用户体验零变化；绑定失效（解绑/窗口关闭/平台调整）不影响站内主链路。

**非目标（明确不做）**

- 群聊（QQ 群机器人、微信群里的小钰）——ClawBot 官方仅私聊；QQ 群聊留待后续评估。
- 平台方统一公众号/客服矩阵（`wechat_service.py` 既有公众号链路是 app 维度、服务最终用户，与本计划 account 维度的个人助理通道**并存不合并**，避免两套语义互相污染）。
- 服务号订阅通知兜底长尾（>24h 任务推送）——留作 P4 可选项，涉及 300 元/年认证，先不做。
- 审批决议回流（IM 里回复 Y/N 决议）——P4 评估，复用短信审批通道（B1–B3）的四重门控架构。

---

## 1. 通道选型（2026-10-24 核实结论）

| 维度 | QQ：龙虾 Bot 快速通道 | 微信：ClawBot（iLink） | 微信客服（企微） | 公众号 |
|---|---|---|---|---|
| 形态 | 用户扫码**创建自己的 Bot**，免审核 | 用户扫码**绑定**，微信内出现「微信ClawBot」联系人 | 客服窗口 | 公众号会话 |
| 官方性 | 官方（bot.qq.com/wiki/agent-qqbot，2026-10-20 更新） | **官方**（微信 2026-03 实验性插件；开发者文档已收录 clawbot 接口；Tencent 官方 org 维护 openclaw-weixin） | 官方 | 官方 |
| 主动消息 | **1000 条/天/用户**、20 条/分钟 | 用户发 1 条后可回 **10 条**；**24h 无互动即失效**（超期静默丢弃） | 5 条/48 小时 | 5 条/48 小时 |
| 被动回复 | 60 分钟窗口 / 每条消息 4 次 | 无窗口概念（额度制） | — | 5 秒超时 |
| 消息类型 | 文本/Markdown/Ark 卡片/富媒体 | 文本（约 200 字符需分片）/图片/语音/文件/视频 | 全 | 受限 |
| 接入方式 | WebSocket（`wss://api.bot.qq.com/websocket/`，**无需公网**，支持 Resume） | 长轮询（`getupdates` 90s，无需公网） | 公网回调 + 企业认证 300 元/年 | 公网回调 |
| 认证成本 | 零（内部体验 20 人；个人认证上限 5 个 Bot） | 零 | 300 元/年 + 企微认证 | 服务号认证 300 元/年 |
| 关键约束 | 用户可在客户端关闭「允许主动发送」；个人认证不可公开商用 | **一号只能绑一个 ClawBot 后端**（互斥）；灰度放量中；条款可随时终止 | 48h 跨天任务必丢 | 同左 |

**选型结论**：

- **QQ = 龙虾 Bot 快速通道**（主动额度全场景最大、WebSocket 稳定、官方为 AI agent 设计）。
- **微信 = ClawBot**（唯一「原生好友式 1 对 1 私聊」形态；CowAgent `channel/weixin/weixin_api.py`、PushPlus、openclaw-weixin 已验证协议可用）。
- **否决微信客服/公众号矩阵**：48h/5 条对异步任务天然不友好、双认证年费、客服窗口心智不符。既有公众号链路（`wechat_service.py`）不动。

**窗口语义（实现必须遵守）**：

- ClawBot：`用户最后一条主动消息时间 = last_inbound_at`；之后可发 10 条（计数 `outbound_since_inbound`）；`now - last_inbound_at > 24h` → 发送会被平台**静默丢弃**（issue #202 确认），所以**必须本地预判**：超窗/超额度 → 不发、记 `skipped` 原因、走站内降级。
- QQ：无需窗口管理，只需 20 条/分钟频控（回报合并成一条长消息，不刷屏）。

---

## 2. 总体架构：三条链路

```
┌─ 绑定链路 ──────────────────────────────────────────────┐
│ 设置页「消息通道」→ QQ：扫码创建 Bot + 粘贴 AppID/Secret  │
│                     微信：展示二维码(服务端取码) → 扫码确认 │
│ → im_channel_binding 落库（凭证经 tool_credential_encryptor）│
│ → 通道网关注册该绑定（QQ WS 连接 / ClawBot 长轮询）        │
└──────────────────────────────────────────────────────────┘
┌─ 收信链路 ──────────────────────────────────────────────┐
│ QQ WS 事件 / ClawBot getupdates                          │
│ → 网关进程按 (channel, external_user_id) 查绑定 → account │
│ → 会话解析：绑定级 conversation（1对1场景每绑定一个）       │
│ → assistant_agent_service.chat(...)（与站内同链路）        │
│ → 回复经网关发回通道（QQ 可同步等结果；ClawBot 按额度发）   │
└──────────────────────────────────────────────────────────┘
┌─ 回报链路 ──────────────────────────────────────────────┐
│ ① 对话回复（收信链路内联）                                │
│ ② 后台任务终态（agent_task_executor 终态写库处挂钩）        │
│ ③ 主动动态 notify/strong（ProactiveDeliveryService 加通道）│
│ → 统一走 IM 发送服务：窗口/额度预检 → 发送 → 结果记 payload │
│ → 不可发时降级：已有 feed 落库 + WS 站内提醒（不新增机制）   │
└──────────────────────────────────────────────────────────┘
```

**进程形态**：新增独立通道网关进程（compose 服务 `llmops-im-gateway`，entrypoint.sh 加 `MODE=im_gateway` 分发，复用 DEV_RELOAD 机制）。理由：QQ WS 与 ClawBot 长轮询都是**每绑定一条常驻连接**，放 API 进程会随重启丢连接、放 Celery 会话不保；独立进程与既有 `MODE=asgi/celery/celery-beat` 分发同构。P1 绑定量小（内部体验 20 人级），单进程 asyncio 足够；Redis 记连接心跳供观测。

**复用清单（不新造的东西）**：

| 复用点 | 用途 |
|---|---|
| `WechatEndUser` 的映射先例 | 外部 IM 用户 → 平台实体的设计参照（但本计划是 account 维度，新表独立） |
| `assistant_agent_service.chat()` | 收信统一入口，站内/IM 同链路（含工具、进度、后台任务派发） |
| `ProactiveDeliveryService` | 回报投递单一权威；新通道作为 channel 分支加入，`skipped` 降级机制现成 |
| `tool_credential_encryptor` | AppSecret / bot_token 加密落库（单一权威，不另造加密） |
| `im_voice_service` | ClawBot/QQ 语音消息转写（ClawBot 语音格式接入该入口） |
| `resolve_assistant_agent_app_id` | 小钰 app 解析（收信固定路由到小钰，不路由到用户自建 app） |
| 短信审批通道（B1–B3）的架构 | P4 审批回流的设计参照（四重门控/频控） |

---

## 3. 数据模型与迁移

新表 `im_channel_binding`（一个账号每通道一条绑定）：

| 字段 | 类型 | 说明 |
|---|---|---|
| id | UUID pk | |
| account_id | UUID not null | 归属账号 |
| channel | varchar not null | `qq_bot` / `wechat_clawbot` |
| credentials_encrypted | text not null | QQ: appId+appSecret；微信: bot_token + ilink_bot_id 等（加密后整体） |
| external_user_id | varchar null | 对端用户标识（QQ openid / 微信 ilink_user_id）；扫码时未知，**首条入站消息回填**（来源可信：QQ 从 WS 事件、微信从长轮询取，非客户端提交） |
| conversation_id | UUID null | 绑定级会话（首条消息创建；可「重置会话」置 null 再建） |
| status | varchar not null | `active` / `expired`（token 失效/超窗未恢复）/ `revoked`（用户解绑） |
| last_inbound_at | datetime null | ClawBot 窗口计算基准 |
| outbound_since_inbound | int default 0 | ClawBot 10 条额度计数 |
| 约束 | | unique(account_id, channel)；Index(channel, external_user_id) |

迁移一枚（`down_revision` 指向当前 head，跑 `graph_guard` 四项检测；单 head）。

**会话映射决策**：绑定级单一会话（不做 per-message 会话树）。1 对 1 助理场景下用户心智是「跟小钰的一个连续对话」；「新起任务」用站内或重置会话解决。`invoke_from` 新增枚举值（对齐既有 `InvokeFrom.SERVICE_API` 先例，新增 `IM_CHANNEL`），便于审计与 UI 标识来源。

---

## 4. 分期任务

### P1：QQ 通道 MVP（收发闭环）

1. 迁移 + `im_channel_binding` 模型 + 绑定服务（验证：AppID/Secret 换 access_token 成功才落库）。
2. 网关进程骨架：entrypoint.sh `MODE=im_gateway` 分发 + compose 服务 + QQ WebSocket 客户端（鉴权、Resume、事件解析）。
3. 收信→小钰：事件 → 绑定/会话解析 → `assistant_agent_service.chat()` → 回复（同步等待结果，60 分钟窗口足够；长回复按平台限制分片合并，遵守 20 条/分钟）。
4. 回报①内联完成；设置页「消息通道」QQ 绑定卡（扫码创建引导 + Secret 表单 + 状态展示）。
5. i18n zh/en 同步 + parity 测试。
- **验收**：真机——绑定自己 QQ → 发「帮我查XX并整理」→ 收到小钰结果；解绑后站内无感知。
- **接线自检**：网关入口=compose `llmops-im-gateway`（MODE 分发）；绑定写入=设置页 API、读取=网关收信 + 投递查询；无孤儿。

### P2：微信 ClawBot 通道

1. ClawBot 客户端（取码 → 扫码状态长轮询 → bot_token 持有 → getupdates 长轮询 → sendmessage；参考 CowAgent `channel/weixin/weixin_api.py` 与 openclaw-weixin 协议解析，**自研实现**，不引入其代码）。
2. 窗口/额度管理：入站更新 `last_inbound_at` + 清零计数；发送前预检（超 24h / 超 10 条 → 拒发并记原因）。
3. 多模态：语音（接入 `im_voice_service` 统一转写入口）、图片（进小钰视觉链路）；文本按 ~200 字符分片。
4. 绑定互斥提示（一号一 Bot：绑定失败时给出「你的微信已绑定其他机器人」解释文案）。
- **验收**：真机——扫码绑定 → 发消息 → 回复；10 条额度用尽后第 11 条被本地拦下并提示；24h 超窗任务回报走站内降级且用户可在动态流看到。

### P3：主动回报（两条通道共用）

1. `ProactiveDeliveryService` 加 `im_binding` 通道：notify/strong 级尝试 IM 推送（摘要 + 回站链接语义），失败/跳过写 `payload["delivery"].skipped`（机制现成）。
2. 后台任务终态挂钩：`agent_task_executor` 终态写库处 → 若账号有 active 绑定 → 推送「任务完成/失败：摘要」。
3. 频控与合并：多事件合并为一条（QQ 20 条/分钟；ClawBot 额度珍贵，只推 strong 级）。
- **验收**：站内发起的长任务（如出片）完成后，QQ 收到结果摘要；微信额度不足时动态流可见且标注「未送达原因」。

### P4（评估后做，本期不承诺）

- 审批决议回流（IM 回复 Y/N/意见 → 复用短信通道的决议入口与四重门控）。
- 服务号一次性订阅通知兜 >24h 长尾（涉及认证费用，单独拍板）。
- QQ 群聊形态评估。

---

## 5. 风险与边界（如实告知用户）

| 风险 | 影响 | 对策 |
|---|---|---|
| ClawBot 灰度中、条款 7.2 可随时终止 | 微信通道可能整体下线 | 通道是可选项+显式降级；条款变更监控（官方文档/仓库 issue） |
| ClawBot 24h 窗口 + 10 条额度 | 跨天任务回报必丢（本地预判不发） | P3 站内降级兜底；文案明确「回微信说句话可恢复推送」 |
| 一号绑一 Bot 互斥 | 用户已绑竞品则无法绑定 | 绑定失败明确解释 + 解绑引导 |
| QQ 用户可关闭「允许主动发送」 | 主动回报失败 | 绑定成功页引导保持开启；失败记 `skipped` |
| 每绑定一条常驻连接 | 规模化后网关连接数增长 | P1/P2 规模（内部体验级）单进程足够；>百级绑定再评估分片 |
| IM 输入是外部输入 | prompt injection 面 | 与站内同链路（小钰既有工具确认/审批门控不因通道放宽）；通道内不新增高危工具入口 |

**边界声明**：本计划全部走官方通道（QQ 开放平台 API、微信 ClawBot 官方接口），**不涉及协议逆向、hook、外挂**；不触碰「AI 读取微信聊天记录」类能力（2025-04-30 微信专项打击对象）。

---

## 6. 待拍板问题（审核时定）

1. **绑定入口放哪**：设置页新增「消息通道」独立板块（建议），还是塞进现有「账号设置」？
2. **P1/P2 是否合并推进**：QQ 与微信客户端互不依赖，可并行；若串行建议 QQ 先（额度宽、无窗口管理，验证链路最快）。
3. **对话历史是否在站内可见**：建议是（绑定级 conversation 就在会话列表，标注来源徽标），否则 IM 里聊的内容在产品里「消失」会造成记忆割裂——小钰的长期记忆本来跨会话，但用户查看历史需要入口。
4. **多模态优先级**：P2 里语音/图片是否必须（ClawBot 发语音很自然，但转写链路要接格式转换）——还是 P2 只做文本、语音 P2.5？

---

## 7. 主要来源（2026-10-24 核实）

- QQ Agent 接入（龙虾 Bot 快速通道）：bot.qq.com/wiki/agent-qqbot（2026-10-20）
- QQ 消息收发概述：bot.q.qq.com/wiki/develop/api-v2/server-inter/message/overview.html（2026-07-21）
- QQ 发送单聊消息 API：bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html（2026-09-03）
- 微信 ClawBot 官方文档收录：developers.weixin.qq.com/doc/aispeech/knowledge/openapi/Clawbotrelated.html
- CowAgent 官方公告 Issue #2717（2026-03-22）与 `channel/weixin/weixin_api.py` 源码核验
- Tencent/openclaw-weixin（官方 org）及协议解析文档；限制确认 Issue #202（2026-06-15）
- PushPlus ClawBot 渠道限制总结（2026-07-07）
- 微信客服 API（kf.weixin.qq.com/api/doc/path/94744）；服务号订阅通知（2026-03-05）——**已否决为兜底外的主通道**
