# 审批中心与挂起-复活（P1）Implementation Plan —— 阶段 1：审批可看可决可通知

> 依据：[手机端遥控与多设备协作设计（spec）](../specs/2026-10-03-mobile-remote-control-multi-device-design.md) §4.6。
> 用户要求（2026-10-04）：**绝不"超时自动继续"**；缺的地方先预留好位置接口。

## 阶段 1（本批，已实现）

现状（已核实）：审批后端链路本就可用——`GET /tool-confirmations?status=pending`、
`POST /tool-confirmations/<id>/confirm|cancel` 已存在；Agent 的
`function_call_agent._wait_for_confirmation` 就是**轮询该表 status**（pending→confirmed/cancelled）。
真正缺的是：创建时的通知、来源上下文、兜底扫描、独立审批中心入口。

- **模型**：`ToolConfirmation` 增 `conversation_id` / `message_id` / `expires_at` + 复合索引
  （迁移 `f5a6b7c8d9e0`，父级 `e1f2a3b4c5d6`）。
- **创建即通知**（`tool_confirmation_service.notify_confirmation_required`）：WS 事件
  `tool_confirmation_required`（按账号）+ 系统推送（个推主/友盟辅，深链
  `/approvals?confirmation_id=<id>`，不依赖会话上下文）；Agent 直建路径与 service 路径
  共用同一函数（单点）。
- **决议通知** `notify_confirmation_resolved`（仅 WS）：多端收起确认卡、刷新审批中心。
- **兜底扫描**：`scan_stale_confirmations`（beat 每小时 20 分）→ 到期未决 pending 置
  `cancelled`（reason 追加"审批超时自动取消"）；**只取消、不自动继续**。
- **前端入口**：`/approvals` 审批中心页（待审批列表 + 确认/取消 + 跳转会话），
  复用既有 `ui/src/services/tool-confirmation.ts`；手机壳与 Web 壳同一套页面。

## 阶段 2 进展

- **阶段 2a 已落地（2026-10-04，`eda1daf9`）**：复活轨道全量接线、**默认惰性**——
  `AgentConfig.conversation_id/pre_authorized_tools` + base_agent 预授权合并（`merge_authorized_tools`）；
  `resume_context {suspended, thread_id, user_query}` 落库（迁移 `0f1e2d3c4b5a`，suspended 恒 False）；
  `ApprovalResumeService`（双保险：开关 + suspended）在 `confirm()` 后触发续跑，后台线程重入
  `chat()` 带内部续跑指令与预授权工具；`approval_suspend_resume.enabled` 默认关（env 兜底）。
- **剩余（阶段 2b）**：已完成（2026-10-10）——挂起实现见下节「阶段 2b 落地记录」。
- 建议：启用开关时同时开启 `agent_checkpoint`（全局控制配置）以获得"不重放已完成工具"的续跑语义。

## 阶段 2b 落地记录（2026-10-10）

**行为变更（仅开关开启时生效）**：`_wait_for_confirmation` 的阻塞窗口收窄为 30s 短宽限
（`_CONFIRMATION_SUSPEND_GRACE_SECONDS`）；宽限内用户就地确认 → 照旧就地执行（快速路径不变）；
宽限耗尽仍未决 → 登记 `resume_context.suspended=True` 并**结束本轮**（不再等满 600s 后按安全默认
取消并继续）；用户确认后由 2a 的复活轨道以预授权续跑。**开关关闭时逐字节保持原行为**
（600s 阻塞 + 超时安全默认取消）。

落地要点（单点改造，无平行机制）：

1. `tool_confirmation_service.mark_confirmation_suspended`：末次竞态收口——登记时重读状态，
   仍 pending 才置 `suspended=True`（已确认/取消则返回该决议，调用方就地继续，**不会出现
   「用户已确认又被挂起」**）；DB 异常返回空串 → 调用方回退既有 timeout 语义并记日志
   （绝不留下"卡片还在但点了没反应"的悬空确认）。
2. `FunctionCallAgent._tools_node` 挂起分支：不执行工具、不发授权（`authorized_tools` 不登记）、
   为当前 + 本批全部剩余未决 `tool_calls` 闭合 `ToolMessage`（避免悬空 tool_calls 被复活轮
   或严格供应商拒收）、进度行 `pending/reason=suspended`（前端文案"等待你确认，Agent 已暂停"）、
   用户可见暂停说明（AGENT_MESSAGE）+ AGENT_END 收尾。
3. 图结构：`tools → llm` 固定边改为条件边 `_tools_after_condition`（`approval_suspended`
   为真 → `END`）；节点正常返回时显式复位该标记（checkpoint 会把标记带回后续轮）。
4. 预授权按轮次作用域：`merge_authorized_tools(..., task_marker="@<task_id>")` 让预授权项以
   「工具名@本轮task」登记——与工具节点本轮授权判定同口径，复活轮直接执行不再弹卡，
   且授权不跨轮残留（`AgentConfig.pre_authorized_tools` 仅由复活分发器注入，无 HTTP 入口）。
5. `AgentState.approval_suspended` 为唯一新增状态字段；测试
   `test/internal/core/agent/test_approval_suspend_flow.py`（10 例）+
   `test_tool_confirmation_suspend.py`（4 例新增）覆盖开关两态、竞态、登记失败回退与
   结束本轮全部副作用。

**启用清单（原子推进）**：① **无需再动 DB**——审批线全部迁移已应用
（实测 `alembic current` = `0f1e2d3c4b5a` = `(head)`，`tool_confirmation` 表已含
`conversation_id/message_id/expires_at/resume_context` 四列）；② 在 admin
`/admin/global-control-config` 的「审批挂起-复活」卡片打开开关（该 section 已注册进
`GlobalControlConfigService` 白名单，保存即时生效、无需重启——挂起判定与复活判定
都是每次请求实时读配置）；③ 建议同开「会话 Checkpoint」
（不重放已完成工具；不开也能续跑，靠 ToolMessage 闭合 + 续跑指令重规划）。
开关本身**不需要数据库迁移**：它存在 `global_control_config` 单行 JSONB 里，加键即用；
阶段 2b 挂起实现也未新增任何列。env 兜底 `APPROVAL_SUSPEND_RESUME_ENABLED` 仍可用
（仅作应急，常规走 admin）。

## 阶段 2（原始接口契约预留，已全部落地）

目标：弹窗出现后 Agent **断活**（释放 worker/流），用户确认后从检查点**复活**，上下文与
任务进度无损；无超时自动继续（spec §4.6）。预留契约（实现时按此落地，不新建平行机制）：

1. **挂起载体**：复用 `tool_confirmation`（扩展挂起检查点引用字段，如 `suspension_ref`），不另建表；
2. **状态机**：turn `running → suspended`（持久化：消息历史、已完成工具结果、待确认工具调用）
   `→ running`；`expires_at` 到期只取消（复用本批扫描）；
3. **复活入口**：`POST /tool-confirmations/<id>/confirm` 触发 resume（新增 dispatcher：
   按 `conversation_id`/`message_id` 重建 agent 上下文并继续）——**因此阶段 2 依赖本批字段**；
4. **释放点**：`function_call_agent._wait_for_confirmation` 的阻塞轮询改为「挂起注册 + 让出执行」
   （同文件单一改造点，含 `midturn_redirect` 语义收敛）；
5. **通知与深链**：沿用本批事件与 `deep_link`。

**落地对照（2026-10-10）**：契约逐条对照实现——① 挂起载体复用 `tool_confirmation`
（用 `resume_context` JSONB 承载，未新建表/字段）；② 状态机由「confirmation 行本身」
承载（pending 保持 + `resume_context.suspended` 标记），`expires_at` 到期只取消（阶段 1 扫描）；
③ 复活入口 = `confirm()` → `ApprovalResumeService.maybe_resume`（阶段 2a）→ 重入 `chat()`；
④ 释放点 = `_wait_for_confirmation` 挂起分支（阶段 2b，见上节）；⑤ 通知/深链沿用阶段 1。
`midturn_redirect` 交互：redirect 判定先于挂起判定（窗口内收到纠正即取消本次调用并重规划，
与挂起互斥，测试覆盖）。

**已关闭的缺口**：Agent 直建路径的会话上下文已由并行工作补齐——`_create_tool_confirmation`
经 `_resolve_tool_session_context` 写入 `conversation_id`；`message_id` 取自 `task_id`（助手链路
task_id 即 message.id），复活分发所需的定位信息完整。

**剩余风险/待验证**：真机全链路（挂起 → 推送 → 手机确认 → 复活续跑）需在开关开启后实测；
`agent_checkpoint` 未开启时续跑为「弱续跑」（靠 ToolMessage 闭合 + 续跑指令重规划，
已完成的非工具步骤不重放但 LLM 轮会重跑一次）。
