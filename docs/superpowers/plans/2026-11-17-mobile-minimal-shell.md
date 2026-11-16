# 移动端极简首屏改造（对话优先 + 位置聚合 + 指代续接）

- 日期：2026-11-17
- 状态：P0 后端 + P1 前端壳 + P2 语音手势/推送深链/评估基线已落地（2026-11-17）；审批页卡片高亮与真机验收待做
- 关联原型：`ui/prototypes/mobile-minimal-v2.html`（18 屏）
- 关联设计：`docs/superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md`（设备显式选择、手机不直连设备）

## 1. 目标

把现有移动端（`/m` 四 tab）改造成「极简对话壳 + 二级页」，并落地配套后端能力：

| 编号 | 能力 | 验收 |
|---|---|---|
| M1 | 主界面说话/打字默认新建会话；续接旧会话必须精确 | 指代场景自动续接；不确定时反问；普通新话题零额外延迟 |
| M2 | 新会话自动命名且标题可检索 | 每条新会话首轮后有可读标题；路由检索能命中标题/最近消息/段摘要 |
| M3 | 新会话先选执行位置（云端 / 电脑；手机置灰） | 续接不弹窗；离线设备置灰；取消不丢草稿 |
| M4 | 会话记录与会话管理都按位置聚合，组内按时间 | 云端置顶；某位置清零后自动消失 |
| M5 | 语音三态：按住 / 右滑锁定 / 左滑实时 | 锁定后松手继续；实时模式可打断 |
| M6 | 首次进入：选主题 + 4 步教程 | 教程覆盖 说 / 语音手势 / 会话 / 提醒与我的 |
| M7 | 推送直达（锁屏 → 确认卡） | 依赖移动端推送通道（当前缺失，见 §6） |

## 2. 关键机制：主页路由 + 自动标题索引

### 2.1 自动标题索引（用户明确要求，必须进真实代码）

现状：`ConversationService.generate_conversation_name(query)` 在首轮有回答后触发，仅用首条 query。问题：首条若是「帮我看看这个」，标题不具备指代性。

改造：
1. **触发保证**：`save_agent_thoughts` 已有 `is_new or name == "New Conversation"` 分支；`is_new` 已改为 `message_seq` 优先（A 提交），首轮必然触发一次。
2. **输入增强**：命名输入 = 首条 query + 首轮回答摘要（截断 300 字），让标题包含对象/结果（如「合同总结」「秋日穿搭视频」）。prompt 不改模板，拼接进 `query` 变量。
3. **检索索引**：`HomeSessionRouter` 的候选检索使用「标题 + 最近 2 条消息 + 最新段摘要」；标题权重最高。
4. **边界**：标题仍只生成一次（不逐轮刷新，避免 LLM 成本与标题抖动）；话题漂移留待后续评估。

### 2.2 主页路由（HomeSessionRouter，精度优先）

| 阶段 | 输入 | 输出 | 延迟 |
|---|---|---|---|
| 0 显式指令 | 「打开/继续 X」且标题精确/强匹配 | resume | ≈0 |
| 1 规则 + 检索 | 指代词表 + 最近 30 条会话（标题/最近消息/段摘要）词面打分 top3 | 候选 | 50–100ms |
| 2 LLM 精判 | query + top3 候选摘要 | `{resume/new/clarify, conversation_id, confidence}` | 0.5–2s，上限 2.5s |

规则：
- 无指代且无强命中 → `new`（不调 LLM）。
- 指代 + 强命中且 `confidence ≥ 阈值(0.85)` 且候选唯一 → `resume`。
- 指代但低置信/超时/多候选 → `clarify`（返回候选卡数据）。
- 无指代但有强命中 → `new` + 提示「要接着 X 吗」。
- 任何异常 → 不猜：有指代则 clarify，无指代则 new。

落点：`api/internal/service/home_session_router.py`；接口 `POST /assistant-agent/home-route`（只读，不建会话）。配置新增 `home_routing` section（enabled / confidence_threshold / llm_timeout_ms / max_candidates），admin 可编辑。

## 3. 会话位置聚合

- 接口：`GET /conversations/locations`（账号内，复用最近会话过滤口径：assistant_agent 会话、非子会话、未删除、有有效消息）。
- 返回：`{items: [{scope: cloud|device, device_id?, name, conversation_count, online?}]}`；云端置顶。
- 设备名取 `desktop_device.name`（无则 device_id）；在线态沿用设备租约。
- 组内列表：复用现有最近会话/消息分页接口，加 `scope` + `device_id` 过滤参数。

## 4. 移动端前端

| 原型屏 | 页面/组件 | 复用 |
|---|---|---|
| 1 选主题 | `MobileOnboardingTheme.vue` | `ThemePicker` / theme token |
| 2–5 教程 4 步 | `MobileTour.vue` | 遮罩挖洞 + 卡片；状态存账号 |
| 6 主界面 | `MobileHome.vue`（新壳） | `MobileChat` 消息流、语音通道 |
| 7–9 语音三态 | 录入手势层 | 现有实时语音 + ASR/TTS |
| 10 设备选择 | `ExecutionLocationSheet.vue` | `ExecutionTarget` / `desktop_device` |
| 11 新对话 | 对话页 | 现有 `/m/session/:id` |
| 12 会话记录 | `MobileSessions`（位置聚合） | 新接口 |
| 13 组内管理 | `MobileSessionManage`（多选删除/重命名） | `batchDeleteConversations` / `updateConversationName` |
| 14 指代续接 | 对话页 + 顶部轻提示 | SSE 首帧 conversation_id |
| 15 反问卡片 | 对话内候选卡 | 路由 clarify 返回 |
| 16 待你处理 | `MobileApprovals`（二级） | 现有页面 |
| 17 我的 | 底部抽屉 | 设备/会话管理/教程/外观/会员 |
| 18 锁屏推送 | 系统推送 | §6 缺口 |

路由：`/m/chat` 重定向到新壳；旧 `/m/sessions`、`/m/approvals`、`/m/devices`、`/m/mine` 保留深链，逐步降级为二级。

## 5. 语音三态

- **按住**：press → 录音 → release 发送；上滑取消（现有）。
- **右滑锁定**：位移阈值（如 60px）+ 方向判定 → 锁定，release 不停止；「结束」/「停」结束。
- **左滑实时**：进入全双工；用户说话时停止 TTS（打断）；挂断退出。
- 手势判定为纯函数（阈值/方向/锁定态），单测覆盖。
- 依赖：移动端 ASR 流式 + TTS 播报打断（现有实时语音通道需确认）。

## 6. 缺口与风险

- **移动端推送通道缺失**（设计规格明确：socket.io 是账号级，移动端无推送）。真机锁屏通知需要 APNs/FCM（Capacitor 插件）或 Web Push；需要服务端定向推送凭证。本期先做「应用内通知 + 深链」，锁屏推送标注未实现。
- **「这台手机」执行位置**：缺移动端本地执行能力，UI 置灰；不在本期。
- **路由精度**：依赖标题质量与 LLM 精判；上线前用 50–100 条指代句评估，以「不是这个」撤销率为负向指标。
- **实时语音打断**：需确认 TTS 可中断与回声消除，否则左滑实时会互相盖话。

## 7. 任务分解（顺序）

| # | 任务 | 层 | 状态 |
|---|---|---|---|
| P0-1 | 位置聚合：**复用既有** `GET /conversations/placements`（云端置顶/计数/最后活跃；`/conversations/recent` 支持 `device_id` 过滤） | 后端 | 已存在（无需新接口） |
| P0-2 | 自动标题增强（query + 首轮回答摘要） | 后端 | 已完成 |
| P0-3 | `HomeSessionRouter` 两阶段 + `POST /assistant-agent/home-route` | 后端 | 已完成 |
| P0-4 | `home_routing` admin 配置 + i18n | 后端/前端 | 已完成 |
| P1-1 | 移动端新壳（`/m/home` + 会话记录按位置 + 我的入口） | 前端 | 已完成 |
| P1-2 | 设备选择弹窗 + 执行位置写入（复用 MobilePlacePicker + `?device_id=`） | 前端/后端 | 已完成 |
| P1-3 | 首次主题 + 4 步教程（MobileOnboarding 重写） | 前端 | 已完成 |
| P1-4 | 组内会话管理（`/m/sessions/manage`，多选删除/重命名） | 前端 | 已完成 |
| P2-1 | 语音三态手势（右滑锁定 / 左滑实时，复用 RealtimeVoiceDock） | 前端 | 已完成 |
| P2-2 | 推送深链：审批/定时任务推送带 `click_url`，SW notificationclick 打开 `/m/approvals…` | 前端/后端 | 已完成（审批卡高亮待做） |
| P3 | 指代路由离线评估（`scripts/home_route_eval.py`，合成 37 条） | 测试 | 已完成（真实语料待做） |

## 8. 实施记录（2026-11-17）

- 提交 `885050c7`：HomeSessionRouter（纯函数 + 服务层 + `POST /assistant-agent/home-route`）、自动标题输入增强、`home_routing` 配置分区与 admin 表单、i18n、17+3 项测试。
- 并行提交 `433dcbb9` 曾把 `/assistant-agent/home-route` 路由带入 HEAD 但缺少 `home_session_router` 模块（import 断链）；本提交已补齐，HEAD 恢复一致。
- 位置聚合与 `device_id` 过滤**已存在**（`get_conversation_placements` / `get_recent_conversations(device_scope)`），前端直接复用，不再新增接口。

## 9. P1 实施记录（2026-11-17，提交 ea96d354）

- 新增 `MobileHome.vue`（首屏）：按住说话/打字 → `home-route`；resume 经 `?draft=` 交给 `MobileChat` 自动发送；new 走 `MobilePlacePicker`；clarify 内联候选卡。
- 会话记录：`MobileSessions` 改为位置聚合（首层位置、组内时间），位置视图加「管理」；新增 `MobileSessionManage.vue`（多选删除/重命名）。
- 我的：新增「会话管理」入口（汇总会话数）；重播教程复用 `MobileOnboarding`。
- 引导重写：选主题 + 4 步教程；移除旧导航形态步骤与死键。
- 路由：`/m` → `/m/home`；首屏隐藏底栏；新增 `/m/sessions/manage`。
- 验证：`vue-tsc --noEmit` 通过；i18n parity 7 项通过；移动端单测 12 项通过；UI 生产构建成功（产物含新文案）。
- 推送说明修正：Web Push 已于 2026-11-14 落地（iOS 16.4+ / 海外 Android）；国内 Android Chrome 通常不可达，原生推送仍待做（见模块文档 §4）。

## 10. P2 落地记录（2026-11-17）

- 语音手势：`MobileHome` 增加三态（录音 / 锁定 / 实时），按住后右滑锁定、左滑打开 `RealtimeVoiceDock` 全屏层、上滑取消；手势判定抽为纯函数 `voice-gesture.ts`（5 项单测）。
- 自动化验证：headless + fake mic 下锁定手势通过（`.mh__lock-hint` / 结束按钮出现）；左滑实时层因 headless 麦克风并发限制未跑通自动化，代码路径与锁定同源（纯函数覆盖）。
- 推送深链：`tool_confirmation_service` 推送 `click_url=/m/approvals?confirmation_id=…`；定时任务 `click_url=/m/approvals`；`push-sw.js` 已在 notificationclick 中打开该路径。
- 指代路由评估：`api/scripts/home_route_eval.py`（合成 12 会话 / 37 用例）——明确 25 条 top1 96% / top3 100% / 高置信 resume 100%；歧义 6 条 clarify 100%；无关 6 条 new 100%；编造 id 防护通过。指代词表补「完了吗/好了吗/进度」等省略式完成态疑问。

## 11. 验收

- 后端单测：位置聚合口径、标题生成输入、路由决策矩阵（new/resume/clarify/降级）、超时降级。
- 移动端真机/浏览器：新会话默认 + 指代续接 + 反问；设备弹窗取消不丢消息；会话记录按位置；组内多选删除进回收站。
- 语音：锁定后松手继续；实时模式可打断。
- 指标：指代误路由率（「不是这个」占比）、路由 P95 延迟（目标 < 2.5s）。
