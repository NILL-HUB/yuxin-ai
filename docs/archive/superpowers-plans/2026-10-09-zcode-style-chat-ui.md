# 对话 UI 对齐 ZCode：统一交互逻辑与组件抽象

> 日期：2026-10-09 ・ 状态：**已落地**（对话 UI 组件层 + AiMessage/HumanMessage/ChatComposer 重构 + 各入口停止接线；现状见 [03 模块 §15.10](../../prd/modules/03-orchestration-infra.md)，本文件为当时的实施计划留档）

## 1. 目标

把 ZCode 的对话交互逻辑与视觉层次复刻进**所有**人机交互对话框，并抽象为统一可复用组件。

- **交互逻辑**（对齐 ZCode）：思考/工具/子代理以**内联可折叠卡片**呈现（默认折叠、一行摘要、点击展开）；助手回复**无气泡**直出 markdown；用户消息为中性色气泡；输入区**底部固定、按钮内嵌底行**；流式中发送按钮变**停止**。
- **视觉层次**（对齐 ZCode）：中性灰阶为主、1px 描边圆角卡、无渐变/玻璃/重阴影、紧凑密度、克制动效。
- **颜色/圆角/字体一律走主题 token**（`--aicss-*` / `--tw-*` / Arco 语义 token），不照搬 ZCode 色值——遵守 AGENTS.md「颜色只用主题 token」与多主题一致性。历史硬编码（`HumanMessage` 的 `rgba(233,30,99,…)` 玻璃拟态）随本次改造清除。

## 2. 现状（改造前）

| 组件 | 现状 | 问题 |
|---|---|---|
| `AiMessage.vue` | 玻璃拟态气泡（渐变+blur+重阴影）；技术细节由 `show_technical_details` 门控 | 与 ZCode 差距大；气泡包裹 markdown 显得厚重 |
| `HumanMessage.vue` | 玻璃拟态粉色气泡 + **硬编码 rgba 色值** | 违反主题规范；粉色系与 ZCode 中性风冲突 |
| `ChatComposer.vue` | 清空按钮在最左侧**外挂**、上传按钮内嵌左侧、发送在右侧；玻璃样式 | ZCode 是「textarea + 底行按钮（左 + / 右发送）」；停止按钮不在输入区 |
| `AgentThought.vue` / `DeepAgentTimeline.vue` | 技术细节面板（英文工具名/参数/原始结果） | 属管理端面；用户面需要的是**中文口语化折叠卡** |
| `TaskProgressTimeline.vue` | 上一轮新增的任务进度时间线（步骤清单 + 智能体卡片） | 结构可复用，但需改为 ZCode 的折叠卡形态与视觉 |
| 入口 | 6 处：`HomeView`、`PreviewDebugChat`、`MyAppChatPanel`、`PublicPreviewDebugChat`、`IndexView`(web-apps)、`AdminAppPromptCompareView`（+ `RecentConversationsGlobalPopover` 预览） | 全部复用上述三个组件 → **改造组件即全站统一** |

## 3. 组件抽象设计

新增 `ui/src/components/chat/` 对话 UI 组件层（被 `AiMessage` 组装，入口零改动）：

| 组件 | 职责 | 关键 props |
|---|---|---|
| `ChatCollapsibleCard.vue` | **折叠卡基座**：标题行（图标 + 标题 + 摘要 + 状态点 + 耗时 + chevron）+ 展开区（默认折叠；`defaultOpen` 支持运行时自动展开） | `icon/title/summary/status/durationMs/defaultOpen/tone` |
| `ChatToolCallCard.vue` | 工具调用卡：中文工具名（后端 `resolve_tool_label` 解析）+ 口语化状态 + 展开参数/结果（仅管理端面传 `technical`） | `payload: TaskProgressPayload`、`technical` |
| `ChatAgentCard.vue` | 子代理卡：任务名 + 状态标签 + 卡内实时明细列表 + 完成摘要 | `card: {id,name,status,text,details}` |
| `ChatTodoCard.vue` | 任务清单卡：步骤勾选态（待执行/进行中/已完成） | `steps` |
| `ChatThoughtBlock.vue` | 思考块：折叠推理内容（用户面默认只显示"思考中/已思考 Xs"一行） | `thought/loading/durationMs` |
| `ChatProgressCards.vue` | **装配器**：把 `agent_progress` 事件流按 stage 归组为上述卡片（plan→Todo、tool→ToolCall、agent→AgentCard、memory→一行） | `thoughts/loading` |

- 视觉与动效集中在基座（`ChatCollapsibleCard`）内部，业务卡只填内容 → 满足「统一抽象与封装」。
- 全部走 `--aicss-*` token；图标用已注册的 Arco 图标（缺失则注册）。

## 4. 改造点

1. **`AiMessage.vue`**：去掉玻璃气泡；结构改为「身份行（小头像+名称）→ 思考块 → 进度卡片 → 正文 markdown → 操作行（hover 显示：复制/耗时/算力/播放）」。`show_technical_details` 保留（管理端调试面继续显示 `AgentThought`/`DeepAgentTimeline` 技术细节）。
2. **`HumanMessage.vue`**：中性色气泡（token 化，去硬编码 rgba/渐变/blur）、图片缩略图、hover 复制、右对齐。
3. **`ChatComposer.vue`**：改为 ZCode 布局——容器内自上而下：附件/图片 chips 行 → textarea → 底行（左：上传/语音；右：发送按钮；`streaming` 时变停止按钮）。清空会话按钮移出输入框（放输入区上方工具行或保留外挂但中性化）。新增 props：`streaming`、`showStopButton`；新增事件：`stop`。
4. **停止入口前移**：`HomeView` 等入口把「停止」能力交给 composer（`streaming` + `@stop`），移除页面级"停止调试会话"按钮块。
5. **`TaskProgressTimeline.vue`**：保留数据装配逻辑，渲染改由 `ChatProgressCards` 承担（避免两套卡片实现）。

## 5. 阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 | 组件层：`ChatCollapsibleCard` + 4 张卡 + 装配器 | 组件 spec 通过；无硬编码色值 |
| P2 | `AiMessage` / `HumanMessage` 重构接入 | `AiMessage.spec` / 视觉用例通过；6 个入口自动统一 |
| P3 | `ChatComposer` 重构 + 停止前移 | composer spec 通过；首页流式中可停止 |
| P4 | 文档（`docs/prd/architecture-design.md` 前端组件表 + 03 模块）+ 计划归档 + 提交 | docs 同步、`python -m graphify update .` |

## 6. 不做（本轮边界）

- 不引入 ZCode 的像素级色值/字体（走主题 token，多主题一致）。
- 不改消息数据契约（继续吃 `ChatThought` + `tool_input.progress`）。
- 不重写虚拟滚动与滚动吸底逻辑（`ChatMessageTimeline` 现有实现保留）。
