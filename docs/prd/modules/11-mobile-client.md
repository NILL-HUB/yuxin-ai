# 移动端客户端（APP 标准与落地状态）

> 更新日期：2026-10-14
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
- `?place=cloud|<device_id>` 时只看该位置（「我的 → 会话」板块入口，同一组件筛选，不留第二套列表）。

### 1.3 消息流（`/m/session/:id`；`new` = 空白新会话）
移动端专属页面（不再跳桌面 `/home`）：顶栏（返回 / 会话名 / 新建会话）+ 消息流 + 输入区。历史加载与流式处理**全部复用共享实现**（`useGetConversationMessagesWithPage`、`applyChatStreamEvent`、`useStopAssistantAgentChat`），与桌面 HomeView 同源。

### 1.4 「我的」（`/m/mine`）
用户卡 + **会话板块**（按执行位置分区的入口）+ 偏好（主题与外观 / 导航形态 / 我的设备 / 重看新手引导）。
**会话板块规则**：只有产生过会话的位置才出现（自动绑定但没用过的设备不出现）；清空某位置全部会话后自动消失；**云端默认置顶**。

### 1.5 设备（`/m/devices`）与通知（`/m/notifications`）
- 设备：状态 + 「会话」入口（**仅对有会话的设备出现**，与位置聚合同源）+ 绑定说明；
- 通知（首期）：聚合「待确认的审批」（现成待办源），点击深链审批中心；成品/定时/文件等更多事件类型的完整聚合待评估（需服务端事件落库）。

## 2. 技术形态

- **路由**：独立 `/m/*`（布局壳 `MobileShell`，与桌面 `DefaultLayout` 互不影响）。
- **三种入口**（路由守卫按优先级判定）：① **手机/平板浏览器 UA → H5 免装直达**
  （用户不装 App，安卓/iOS 打开网址即用同一套界面与功能；含 iPadOS 13+ 的
  Macintosh 伪装识别）；② Capacitor 原生壳；③ 显式 `?shell=mobile`；
  `?shell=desktop` 可强制留在桌面端。**H5 与 App 加载同一份前端**，因此内容与
  功能完全一致（App 仅为容器）。
- **复用**（逻辑层 100% 共用）：`services/`、`models/`、`i18n`、组件基座（AppButton/AppCard/…）、**对话组件层**（AiMessage/HumanMessage/ChatComposer/ChatProgressCards…）、共享流处理 `views/shared/chat-stream.ts`。
- **两套导航**：`drawer`（左上角 ☰ 唤出抽屉）/ `tabs`（底部常驻四入口），偏好持久化于 `localStorage`；主题复用 `useTheme`（`barbie` / `barbie-dark`，与网页端同键持久化）。
- **执行位置**：`useMobileShell().place` 单一状态——会话列表按 `place` 筛选；新会话的环境选择（`MobilePlacePicker`，列表与会话内共用）决定 `device_id`（云端=不绑设备）。

## 3. 服务端支撑（本模块新增/扩展）

| 能力 | 入口 | 说明 |
|---|---|---|
| 会话位置聚合 | `GET /conversations/placements` | 只返回产生过会话的位置（云端置顶、设备按最近活跃），计数与列表口径一致 |
| 会话位置过滤 | `GET /conversations/recent?device_id=cloud\|<id>` | 缺省为既有混排（桌面端行为不变） |
| 列表字段 | `recent` 返回 `desktop_device_id` + `is_running` | 移动端位置标识与运行徽标的数据源 |
| 执行态标记 | Redis `agent:conv-running:<id>`（TTL 600s） | 写入/清除由 `/assistant-agent/chat` 的 SSE 包装器负责（覆盖全部分支）；键前缀常量单一权威 |

**已知边界**：全新会话的**首轮**对话，服务端要到流的中后段才下发会话 id，首轮「运行中」标记窗口较短（第二轮起即时准确）。

## 4. 未完成 / 后续

- **通知中心完整聚合**（成品完成 / 定时任务 / 文件落库）——需先评估服务端事件落库；
- **Capacitor 原生能力**（推送 SDK / 厂商通道资质）与 iOS 出包，见落地计划阶段 3–4；
- 真机（Android）整体验收。
