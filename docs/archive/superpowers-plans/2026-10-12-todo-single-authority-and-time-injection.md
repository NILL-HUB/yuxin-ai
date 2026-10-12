# 待办单一权威 + 时间注入修复计划（2026-10-12）

## 背景（缺陷与证据）

**缺陷 1：任务拆解卡恒为「已完成 0/N」**
- plan 卡数据源只有两个生产者：路由计划快照（`single_agent_executor.py:87` → `build_plan_progress_from_routing`，步骤无状态 → 全 `pending`，只发一次、之后无更新入口）；deepagents 内置 `write_todos` 镜像（`deep_timeline_middleware.py` 5 处 + `user_progress.py:393` 判断，全按 `write_todos` 匹配）。
- 但仓库实际注册的待办工具名是 `todo`（`todo.yaml: name: todo`，挂载点 `assistant_agent_service.py:1364`），模型实测调用 `todo` 34 次、`write_todos` 0 次 → 镜像永不触发。
- DB 铁证：全库 91 条 plan 事件，**0 条** steps 含 `success`；`todo` 结果（含 completed 状态）只产出 `stage:"tool"` 事件，永远进不了 plan 卡。
- 平行机制：deepagents 库的 `create_deep_agent` 无条件注入 `TodoListMiddleware`（`deepagents/graph.py:657`），与仓库 `todo` 工具并存 → 模型看到两个待办工具。

**缺陷 2：用户端日期幻觉**
- 用户端助手链路（`function_call_agent` / `react_agent` / `deep_thinking_agent`）的系统提示词模板无时间注入，模型凭训练知识臆测当前日期（实测把定时任务答成 2026-10-07）。
- admin agent 对话已有 `{current_time}` 注入（`AdminAgentPromptService._format_now`），用户端缺失 → 两端机制不一致。

## 方案

### A. 待办单一权威（唯一工具 = 仓库 `todo`）

1. **排除 deepagents 内置 `TodoListMiddleware`**（官方 HarnessProfile 机制，`TodoListMiddleware` 不在 `_REQUIRED_MIDDLEWARE`）：
   - 在 `deep_thinking_agent` 构建 deep agent 前，按模型解析出的 provider 注册 `HarnessProfile(excluded_middleware={"TodoListMiddleware"})`；
   - provider 取 `model._get_ls_params()["ls_provider"]`（与库 `get_model_provider` 同源）；取不到则记 warning（此时库自身也无法解析 profile）。
2. **名字收敛**：`write_todos` → `todo`（中间件 5 处 + `user_progress.py:393` + `system_prompts.yaml:100/116` + `DeepAgentTimeline.vue:254`）；删除死映射 `_INTERNAL_TOOL_LABELS["write_todos"]`。
3. **plan 卡事件 id 稳定化**：`resolve_plan_event_id(task_id) = uuid5(NAMESPACE_URL, f"plan:{task_id}")`，路由快照 / 深度镜像 / 非深度镜像共用 → 前端按 event_id 原地合并为**一张卡**（现有合并语义即为此设计）。
4. **镜像源改为工具结果（权威全量）**：`todo` 工具返回 `{"ok":true,"todos":[{id,content,status}],"summary":{...}}`，merge 语义下**参数只含增量**，按参数镜像会丢项 → 统一按**结果**镜像。
   - deep 路径：中间件对 `todo` 成功调用把结果解析出的全量 todos 写入步骤载荷并记入 `_latest_todos`；
   - 非深度路径：`function_call_agent._tools_node` 工具成功执行的**单一收口点**（第 1043 行附近）镜像 plan；
   - 收尾快照：`finalize_todo_items`（error 保留、其余→completed）由两路共用，与深度路径既有「最终快照」语义一致。
5. **空步骤不发布**：plan 卡共享稳定 event_id，空载荷会清空卡片 → `build_deep_step_progress_thought` plan 分支 steps 为空时返回 None。
6. 取消项（cancelled）不进卡片（`normalize_plan_steps` 跳过），避免显示成「待执行」。

### B. 时间注入（单一 formatter）

1. 新增 `internal/core/agent/business_time.py`：`format_current_time()`（业务时区，复用 `schedule_task_service._app_timezone`，失败回退 UTC 并标注）。
2. admin 端 `AdminAgentPromptService._format_now` 改为委托该 formatter（删除重复实现）。
3. 用户端 4 个身份模板（`agent_system_prompt_template` / `_no_tools` / `react_agent_system_prompt_template` / `deep_thinking_system_prompt`）加 `{current_time}` 段，运行时 `.format(current_time=...)` 填充（4 个调用点）。
4. 模板是 admin 可管理的系统提示词库文档 → 时间注入文案同样可被管理员编辑。

## 影响面 / 接线自检

- 改名符号 `write_todos`：全仓 9 处（中间件 5 + user_progress 2 + 提示词 2 + 前端 1）逐一收敛；测试夹具同步。
- 新符号入口：`resolve_plan_event_id`（两路镜像 + 路由快照）、`build_plan_progress_from_todo_result`（非深度镜像）、`finalize_todo_items`（两路收尾）、`format_current_time`（admin + 用户端 4 调用点）。
- 死代码：`_INTERNAL_TOOL_LABELS["write_todos"]`（排除库中间件后不可达）删除。
- 无套娃兼容：不写「新名空则回退旧名」的别名层；库内置工具整体移除，不是再包一层。
- 文档同步：`docs/prd/modules/01-*.md`（工具/进度）、`docs/prd/architecture-design.md`（如涉及）。

## 验证

1. 单测：plan 稳定 id 合并、结果解析镜像、merge 场景不丢项、空 steps 不发布、最终快照语义、HarnessProfile 排除生效、时间 formatter 格式/时区、模板变量填充。
2. 真机：发一条多步任务 → 任务拆解卡出现并随 todo 更新 → 收尾显示「已完成 N/N」；deep 模式同样验证；刷新页面后（DB 回放）仍为一张卡。
3. 全量回归（后端 + 前端）+ 重建 UI 后浏览器复核。
