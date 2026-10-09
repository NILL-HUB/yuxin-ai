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
- **剩余（阶段 2b）**：挂起实现本身——把 `_wait_for_confirmation` 的「阻塞等待 + 到期按安全默认取消并继续」
  改为「登记挂起（`resume_context.suspended=True`）→ 结束本轮（释放 worker/流）」；完成后开启开关即获得
  完整的「断活-复活」。**开关与挂起必须原子推进**（只开开关不实现挂起不会触发续跑，安全但无效果）。
- 建议：实现 2b 时同时开启 `agent_checkpoint`（全局控制配置）以获得"不重放已完成工具"的续跑语义。

## 阶段 2（接口契约预留，**未实现**）：Agent 真正挂起-复活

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

**已知缺口（阶段 2 必须补）**：Agent 直建路径（`_create_tool_confirmation`）当前
**拿不到会话上下文**（`AgentState`/`AgentConfig` 无 conversation_id/message_id），本批该两列为
NULL；阶段 2 需把会话上下文贯穿到创建点（或改由 service 统一创建）。

**风险**：阶段 2 属执行模型级改造，需单独立项、独立回归（含确认等待窗口与
`midturn_redirect` 的交互）。
