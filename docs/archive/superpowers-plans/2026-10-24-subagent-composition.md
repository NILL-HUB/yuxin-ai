# 子代理组合能力（工具/知识库/工作流）实施计划

- 日期：2026-10-24
- 状态：已完成（2026-10-24）
- 前置：子代理执行身份已落地（`SubAgentIdentityService` + 角色/模型实例化）。

## 1. 目标

让子代理带上「这个 Agent 自己的」工具、知识库与工作流，而不只是换 prompt。
这是「垂类 Agent」真正有边界的部分，也为后续指挥官创建/编辑 Agent 打基础。

## 2. 范围

### 本期

- `SubAgentIdentity` 增加 `runtime_tools`：按 AppConfig 构建的 LangChain 工具列表。
- 构建复用唯一入口 `AppRuntimeService.build_runtime_tools_for_config`，**只放开**
  `tools`（builtin/api）+ `knowledge_base_ids` + `workflows`；
  `mcp_bindings` / `skills` / `agent_bindings` 显式置空（P1 再逐项放开：
  MCP 需要快照、skills 需要 runtime_context、agent_bindings 调用期会递归建 Agent）。
- 执行侧：identity 有 `runtime_tools` 时，子代理工具 = 该列表（严格边界）；
  为空或 identity 不存在时回退现有子任务自检索（零回归）。
- 同轮同 Agent 只构建一次（resolver 内缓存）。

### 非目标

- 指挥官创建/编辑 Agent、应用、工作流。
- 工具白名单的精细治理（治理门在 `build_runtime_tools_for_config` 内已有，透传 None
  表示不额外写治理日志）。

## 3. 设计

### 3.1 构建

```
SubAgentIdentityService.resolve(agent_id, account, flask_app,
                                app_config_service, retrieval_service)
  ├─ App 校验（published + public + enabled）
  ├─ config = app_config_service.get_app_config(app, persist_changes=False)  # 展示态
  ├─ truncated = {tools, workflows, knowledge_base_ids, 其余空}
  └─ AppRuntimeService.build_runtime_tools_for_config(
         app_config_service, retrieval_service, skill_service=None, app_service=None,
         account, app_id, draft_app_config=truncated, flask_app,
         runtime_context={"app_id","account_id"}, governance_gate=None)
```

- `persist_changes=False`：解析身份不能有写库副作用。
- 任一依赖缺失（service 为 None / 无 app context）→ `runtime_tools=[]`，仅角色/模型生效。
- 构建异常静默降级，不阻断子任务。

### 3.2 执行侧

- `MultiAgentExecutor`：
  - `identity` 有 `runtime_tools` → `resolved_tools = identity.runtime_tools`；
  - 否则走现有 `_resolve_tools_for_item(item)`（自检索 + 宿主基线）。
- `AgentTaskExecutor._resolve_agent_config`：
  - 有 `identity.runtime_tools` → `agent_config.model_copy(update={"tools": tools, "preset_prompt": ...})`；
  - 无 → 保持现有 `item.tools` 名称过滤。
- `item.tools` 写回实际工具名（SSE 展示与执行一致）。

### 3.3 缓存

resolver 闭包内 `dict[agent_id, identity]`，同一轮多个子任务指向同一 Agent 只构建一次。

## 4. 实施步骤

| # | 内容 | 验收 |
|---|---|---|
| 1 | identity 增加 runtime_tools + 构建逻辑 | 单测：配置裁剪、依赖缺失降级、异常降级 |
| 2 | 执行器覆盖 tools | 单测：有 tools 用 identity、无 tools 回退 |
| 3 | 多代理 resolver 缓存 + 传 service | 单测：同 id 只解析一次 |
| 4 | 文档同步 + 提交 | 03 模块文档补「子代理组合」 |

## 5. 验收

- App 配了 builtin 工具/知识库/工作流时，子代理实际可用这些工具（工具名出现在执行上下文）。
- App 未配工具时，子代理行为与上一版完全一致（自检索）。
- 身份解析失败不产生写库副作用、不阻断子任务。
- 同一轮重复指向同一 Agent 只构建一次工具。

## 6. 落地结果（2026-10-24）

提交 `6f4970eb`。入口：`SubAgentIdentityService._build_runtime_tools()`（唯一构建点）→
`AppRuntimeService.build_runtime_tools_for_config`；执行侧
`MultiAgentExecutor.execute()` 选择工具边界，`AgentTaskExecutor._resolve_agent_config()`
覆盖 `agent_config.tools`；`AssistantAgentService._build_subagent_identity_resolver()`
透传 account/service 并按 agent_id 缓存。

测试：组合能力 11 条新增，编排回归 103 条通过。

已知限制（**已于 2026-10-25 全部收口**，见 `docs/prd/modules/03-orchestration-infra.md`
§13.0.2）：MCP / skills / agent_bindings 当时未接入；身份解析每次只在该轮首次构建，
跨轮不缓存（缓存范围维持不变，属设计选择）。
