# 移动端客户端（APP 标准与落地状态）

> 更新日期：2026-10-31
> 定位：**云端优先的对话入口 + 设备按需**（**H5 与 App 同源同功能**：免装即可跨 iOS/Android 使用）——手机打开即对话（搜索/文档/生成/剪辑等云端能力全可达），涉及本机操作时按需切到某台设备，不做完整管理面移植。
> 主文档：[architecture-design.md](../architecture-design.md)
> 相关模块：[09-desktop-client.md](./09-desktop-client.md)（设备宿主与网关）｜ 设计规格：[2026-10-03-mobile-remote-control-multi-device-design.md](../../superpowers/specs/2026-10-03-mobile-remote-control-multi-device-design.md) ｜ 落地计划：[mobile-app-landing.md](../../superpowers/plans/mobile-app-landing.md)

## 1. 形态标准（2026-10-14 定稿）

### 1.1 新手引导（首次进入）
两步，均可事后在「我的」修改：① **选导航形态**（抽屉式 / 底部标签，带小预览；两套都已实现）② **选主题**（浅色 / 暗色 + 「更多皮肤」入口，与网页端同一套 `THEME_OPTIONS`）。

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

回到前台时（`visibilitychange`）会自动重拉一次历史：移动浏览器可能挂起页面导致 SSE 断开，服务端会把已生成内容落库，重拉后用户不会只看到半截气泡。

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
| 执行态标记 | Redis `agent:conv-running:<id>`（TTL 600s） | 写入/清除由 `/assistant-agent/chat` 的 SSE 包装器负责（覆盖全部分支）；键前缀常量单一权威 |
| 审批与动态 | `GET /tool-confirmations`、`GET /proactive-feed`、`POST /proactive-feed/<id>/{read,dismiss,feedback}`、`GET /proactive-feed/unread-count` | 移动审批页与桌面审批页同一批接口；正常工具审批与「小钰需要你决定」同屏 |
| 任务会话 | `GET /conversations/<id>/tasks`、`GET .../tasks/<task_session_id>`、`POST .../detach` | 移动端进度卡的任务详情抽屉直接复用，子会话消息按需展示 |
| 动态实时 | Socket.IO `proactive_feed_notification`（房间 `proactive:<account_id>`） | 移动壳与审批页共享单例连接；断线时 30s 轮询兜底角标 |

**已知边界**：全新会话的**首轮**对话，服务端要到流的中后段才下发会话 id，首轮「运行中」标记窗口较短（第二轮起即时准确）。

## 4. 未完成 / 后续

- **Capacitor 原生能力**：推送 SDK / 厂商通道资质（离屏通知）、原生文件保存/分享、深链、iOS 出包，见落地计划阶段 3–4；当前移动审批/动态只在**应用内前台**实时（WS + 轮询），关掉 App 后没有系统推送；
- **设备网关长连接**（P1：离线派发、断网续传、审批挂起-复活）仍未实现；当前手机驱动电脑依赖设备在线 + 服务端按 `device_id` 解析 bridge 的短连接链路；
- 更多主动事件类型按需接入动态流（动态流本身已是统一收件箱，不需要另建通知表）；
- 真机（Android 各版本/ROM、iOS Safari）整体验收；重点覆盖登录、流式对话、切后台恢复、图片上传、语音、产物预览、审批确认/取消、键盘与安全区。

## 5. 断流语义与远程工作边界（2026-10-31 补充）

**为什么关掉浏览器/App 后这一轮会断？** 当前交互式对话不是「提交后转后台任务」，而是**与 HTTP SSE 连接同生命周期的流式生成**：

1. 移动端 `handleAssistantAgentChat` 通过 `fetch` 读取 `/assistant-agent/chat` 的 SSE；
2. 页面被关闭/切后台挂起时，浏览器会中止请求，服务端生成器收到 `GeneratorExit`；
3. `assistant_agent_service` 在 `finally` 中调用 `_terminate_agent_if_running`：设置 `AgentQueueManager` stop flag 并取消 `CancelToken`，同时把已生成的部分 `answer` 落库（`client_disconnected=True`）；
4. 设计目的是**避免客户端已经离开后还继续烧模型 token**；已派发到 Celery 的渲染/剪辑/定时任务不受影响，会继续执行并落库，但结果不会主动推送到已关闭的 App。

因此：

- **「已提交的云端长任务继续跑」成立**（Celery 任务）；
- **「Agent 在后台继续思考完整一轮」目前不成立**（交互式 SSE 会随连接终止）；
- 移动端回到前台会重拉历史，能看到已落库的部分/终态；
- 真正的后台执行需要把交互轮次改成「提交 → 云端队列消费 → 事件持久化 → 客户端重连/轮询」的 detached 模式（当前只在工具级后台任务上有类似能力），属于后续架构项，不在本次移动端接入范围内。
