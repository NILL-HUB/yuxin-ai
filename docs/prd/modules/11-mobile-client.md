# 移动端客户端（APP 标准与落地状态）

> 更新日期：2026-10-31
> 定位：**云端优先的对话入口 + 设备按需**（**H5 与 App 同源同功能**：免装即可跨 iOS/Android 使用）——手机打开即对话（搜索/文档/生成/剪辑等云端能力全可达），涉及本机操作时按需切到某台设备，不做完整管理面移植。
> 主文档：[architecture-design.md](../architecture-design.md)
> 相关模块：[09-desktop-client.md](./09-desktop-client.md)（设备宿主与网关）｜ 设计规格：[2026-10-03-mobile-remote-control-multi-device-design.md](../../superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md) ｜ 落地计划：[mobile-app-landing.md](../../superpowers/plans/mobile-app-landing.md)

## 1. 形态标准（2026-10-14 定稿）

### 1.1 新手引导（首次进入）
两步，均可事后在「我的」修改：① **选导航形态**（抽屉式 / 底部标签，带小预览；两套都已实现）② **选主题**（芭比粉 / 芭比暗夜 / 商务经典 / 商务暗夜，与网页端同一套 `THEME_OPTIONS`），点底部「开始使用」完成引导并进入 `/m/chat`。

### 1.2 会话列表（对话标签的主界面，`/m/chat`）
- **云端 + 所有设备的会话统一排列**（跨设备/云端，区别于 ZCode 手机端的单设备排列）；
- **时间分区**：今天 / 昨天 / 本周 / 更早；组内按所选字段倒序；
- **卡片**：标题（最多两行）+ 副标题「位置 · 相对时间」（如「云端 · 6分」）+ 右侧**状态徽标**；
- **状态徽标**：运行中（蓝色 + 旋转指示）/ 已完成（绿色 + 对勾），由服务端执行态驱动；
- **排序切换**：默认按**更新时间**，一键切换**创建时间**；
- **新建会话**在右上角 **+**：先弹「选择执行环境」（云端 / 任意已绑定设备，离线标注、已吊销不可选），选定后进入新会话；
- **定时任务会话**：新版会话结构把定时任务按任务聚合（桌面侧栏 `ScheduleGroupCard`），移动端新增「定时任务」区块，点任务看运行记录，点某次运行进入对应会话；
- `?place=cloud|<device_id>` 时只看该位置（「我的 → 会话」板块入口，同一组件筛选，不留第二套列表）。

### 1.3 消息流（`/m/session/:id`；`new` = 空白新会话）
移动端专属页面（不再跳桌面 `/home`）：顶栏（返回 / 会话名 / 新建会话）+ **执行位置条**（云端 / 在 XX 上执行，运行中显示徽标）+ 任务进度卡 + 消息流 + 输入区。历史加载与流式处理**全部复用共享实现**（`useGetConversationMessagesWithPage`、`applyChatStreamEvent`、`useStopAssistantAgentChat`），与桌面 HomeView 同源。

输入区已接：**图片上传**（与桌面同一 `useChatImageUpload`，按模型 `image_input` 能力禁用）、**语音输入**（`js-audio-recorder` → `/audio/audio-to-text`，录音即打断当前回答）、**产物预览**（移动端弹窗复用 `FilePreviewPanel`，不再依赖桌面右侧工作台）。任务进度卡里的「任务详情」抽屉在移动端按 `100vw` 展开，能看到 `task_session` 的 trace 与 detached 子会话消息。

任务化对话下，SSE 断开不会中断任务：移动端从首帧 ping 的 `data.run_id` 拿到 run_id 后，断线/回前台会轮询 `GET /assistant-agent/chat/runs/<run_id>`，终态再重拉历史；不会只看到半截气泡，任务也不会因页面挂起被取消。

**执行位置语义（2026-11-01）**：云端会话未选设备时只允许云端能力（浏览器走容器 worker）；本机文件/终端/电脑控制必须显式选择设备，后端不再隐式挑默认设备。移动端的位置选择器（云端/设备）与 `?device_id=` 契约不变，只是后端开始严格执行。

### 1.4 「我的」（`/m/mine`）
用户卡 + **会话板块**（按执行位置分区的入口）+ 偏好（主题与外观 / 导航形态 / 我的设备 / 重看新手引导）。
**会话板块规则**：只有产生过会话的位置才出现（自动绑定但没用过的设备不出现）；清空某位置全部会话后自动消失；**云端默认置顶**。

### 1.5 设备（`/m/devices`）与审批（`/m/approvals`）
- 设备：状态 + 「会话」入口（**仅对有会话的设备出现**，与位置聚合同源）+ 绑定说明；设备绑定/重命名/解绑仍在桌面端或网页端完成；
- **审批中心**（原「通知」页签升级）：
  - **待处理**：普通工具确认卡（风险等级、执行摘要、可展开参数/目标/影响/回滚、记住授权、确认/取消、来源会话）＋ **小钰需要你决定**（决策内核 `confirm` 类动态，可直接「去处理」或「知道了」）；
  - **小钰动态**：未处理/已处理、详情、有用/没用、知道了、全部已读；与桌面审批页共用同一批 `/proactive-feed` 接口与 kind 映射（`shared/views/proactive-feed-display.ts` 单一权威）；
  - **未读角标**：导航「审批」显示「待确认数 + 未读动态数」，由 `useMobileApprovalsLive` 单例统一维护（30s 轮询兜底 + 主动动态 WS 实时增量），页面与壳共享同一份状态，不重复建连接。
- 主动性设置、行动授权、长期目标管理仍只在桌面审批页维护，移动端只承接「需要你现在决定/知道」的部分。

## 2. 技术形态

- **路由**：独立 `/m/*`（布局壳 `MobileShell`，与桌面 `DefaultLayout` 互不影响）。
- **三种入口**（路由守卫按优先级判定）：① **手机/平板浏览器 UA → H5 免装直达**
  （用户不装 App，安卓/iOS 打开网址即用同一套界面与功能；含 iPadOS 13+ 的
  Macintosh 伪装识别）；② Capacitor 原生壳；③ 显式 `?shell=mobile`；
  `?shell=desktop` 可强制留在桌面端。**H5 与 App 加载同一份前端**，因此内容与
  功能完全一致（App 仅为容器）。
- **复用**（逻辑层 100% 共用）：`services/`、`models/`、`i18n`、组件基座（AppButton/AppCard/…）、**对话组件层**（AiMessage/HumanMessage/ChatComposer/ChatProgressCards…）、共享流处理 `views/shared/chat-stream.ts`；主动动态的 WebSocket 与未读状态已上移到 `shared/hooks/`，桌面侧栏与移动端共用同一实现。
- **两套导航**：`drawer`（左上角 ☰ 唤出抽屉）/ `tabs`（底部常驻四入口：对话 / 审批 / 设备 / 我的），偏好持久化于 `localStorage`；主题复用 `useTheme`（`barbie` / `barbie-dark`，与网页端同键持久化）。
- **执行位置**：`useMobileShell().place` 单一状态——会话列表按 `place` 筛选；新会话的环境选择（`MobilePlacePicker`，列表与会话内共用）决定 `device_id`（云端=不绑设备）；打开已有会话时列表把 `desktop_device_id` 作为 `?device_id=` 带过去，会话页据此展示位置并在后续请求中保持绑定。

## 3. 服务端支撑（本模块新增/扩展）

| 能力 | 入口 | 说明 |
|---|---|---|
| 会话位置聚合 | `GET /conversations/placements` | 只返回产生过会话的位置（云端置顶、设备按最近活跃），计数与列表口径一致 |
| 会话位置过滤 | `GET /conversations/recent?device_id=cloud\|<id>` | 缺省为既有混排（桌面端行为不变） |
| 列表字段 | `recent` 返回 `desktop_device_id` + `is_running` | 移动端位置标识与运行徽标的数据源 |
| 执行态标记 | Redis `agent:conv-running:<id>`（TTL 600s） | 写入/清除由 **Celery 对话任务**负责（任务拿到 conversation_id 后 mark，finally unmark）；不再由 SSE 生命周期控制 |
| 对话 run | `POST /assistant-agent/chat`、`POST /assistant-agent/chat/background`、`GET /assistant-agent/chat/runs/<run_id>`、`GET .../runs/<run_id>/stream?after=N`、`POST .../runs/<run_id>/stop` | 创建 run + Celery 执行 + Redis 事件日志；SSE 只是订阅，断线不取消；`after` 支持回放 |
| 审批与动态 | `GET /tool-confirmations`、`GET /proactive-feed`、`POST /proactive-feed/<id>/{read,dismiss,feedback}`、`GET /proactive-feed/unread-count` | 移动审批页与桌面审批页同一批接口；正常工具审批与「小钰需要你决定」同屏 |
| 任务会话 | `GET /conversations/<id>/tasks`、`GET .../tasks/<task_session_id>`、`POST .../detach` | 移动端进度卡的任务详情抽屉直接复用，子会话消息按需展示 |
| 动态实时 | Socket.IO `proactive_feed_notification`（房间 `proactive:<account_id>`） | 移动壳与审批页共享单例连接；断线时 30s 轮询兜底角标 |

**已知边界**：全新会话的**首轮**对话，服务端要到流的中后段才下发会话 id，首轮「运行中」标记窗口较短（第二轮起即时准确）。

## 4. 未完成 / 后续

- **终端形态决策（2026-11-14）**：**不做 iOS 原生产品**。iOS 没有 Android 无障碍的等价能力（第三方 App 不能读取/点击其他 App，XCUITest 仅限开发测试环境），且侧载需 App Store 审核或欧盟受控市场（运营者门槛极高），投入产出不成立。iOS 用户走 **H5/PWA 遥控端**（现有移动 Web 已覆盖对话/任务/审批/产物/设备列表）。
- **浏览器通知（Web Push）已落地（2026-11-14）**：`web_push_subscription` 订阅表 + VAPID 密钥（admin 推送配置页生成/轮换）+ `/push/vapid-public-key|web-subscribe|web-unsubscribe|web-status|web-test` + `WebPushService`（410/404 立即停用、连续失败 5 次停用）；与原生推送（个推/友盟）在 `PushGatewayService.notify_account` 合并，任一通道成功即视为送达。**覆盖范围**：iOS 16.4+ Safari（需添加到主屏幕，走 APNs）与海外 Android/Firefox（Mozilla autopush）；**国内 Android 的 Chrome 走 FCM 通常不可达**，由 Android 被控端 App 的原生推送承接。
- **Capacitor 原生壳的定位收窄为「Android 被控端」**：只在需要本机 GUI 自动化（无障碍/截图/前台服务）时打包，UI 复用同一套 Vue；**遥控端不需要壳**。推送 SDK / 厂商通道资质（离屏通知）、原生文件保存/分享、深链仍待做，见落地计划阶段 3–4；当前移动审批/动态只在**应用内前台**实时（WS + 轮询），页面关闭后没有系统推送（Android Chrome/PWA 可用 Web Push；iOS 需 16.4+ 且添加到主屏幕）。
- **设备网关长连接**（P1：离线派发、断网续传、审批挂起-复活）仍未实现；当前手机驱动电脑依赖设备在线 + 服务端按 `device_id` 解析 bridge 的短连接链路；
- 更多主动事件类型按需接入动态流（动态流本身已是统一收件箱，不需要另建通知表）；
- 真机（Android 各版本/ROM、iOS Safari）整体验收；重点覆盖登录、任务化对话、切后台恢复、断线重连、图片上传、语音、产物预览、审批确认/取消、键盘与安全区。

## 5. 任务化对话与断线语义（2026-10-31 落地）

交互式对话已从「SSE 生成器直接执行」改为 **任务化执行 + SSE 订阅**：

1. `POST /assistant-agent/chat` 创建 run（`queued`），立即投递 Celery；
2. worker 消费 `AssistantAgentService.chat` 到终态，逐帧写 Redis 事件日志，运行态写 `assistant:chat:run:<id>:status`；
3. HTTP SSE 只是订阅者：客户端断开只关闭订阅生成器，**worker 继续执行**；
4. 只有显式 stop（`POST /assistant-agent/chat/runs/<id>/stop` 或旧 `chat/<message_id>/stop`）才取消；
5. 终态后 answer / thoughts / billing / memory 由 worker 消费生成器时完成落库；
6. 移动端 SSE 断开后按 `run_id` 轮询 `/chat/runs/<id>`，终态重拉历史；回到前台也会补一次状态；`/runs/<id>/stream?after=N` 支持事件回放；
7. **停止后不立即清空/重拉**：点停止只发 `stop`（跨进程 Redis 停止标记让 Celery 内的 Agent/工具在 0.5s 内收口），保留 `run_id` 与轮询，等 run 进入 `cancelled` 终态、worker 落库完成后再重拉历史；停止瞬间保留已展示内容，避免「点了停止内容全消失」。

**边界与治理**：

- 事件/状态保留 24h；`/runs/<id>/stream` 的 `after` 是已消费原始帧数；
- worker 崩溃/消息丢失由 `cleanup_stale_chat_runs`（每 10 分钟）扫描活动 run，按 `updated_at` 超过 30 分钟标记 `failed`；
- 任务执行期间每 30s `touch` 一次运行态，长任务不会被误判僵尸；
- 用户提交后可以离开页面/关掉 App，任务继续；回到会话看结果即可。费用治理改为「run 状态 + 显式取消 + 僵尸清理」，不再用「断线即取消」；按用户/会话的预算与并发上限仍由现有 Agent/Celery 治理，后续可继续收敛。
