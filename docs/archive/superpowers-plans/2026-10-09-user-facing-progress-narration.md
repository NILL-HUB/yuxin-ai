# 用户面任务进度叙述（隐藏思维链/工具技术细节 + 多智能体 Agent 卡片）

> 日期：2026-10-09 ・ 状态：**已落地**（后端 `agent_progress` + 前端 `TaskProgressTimeline`；实现现状见 [03 模块 §15.7](../../prd/modules/03-orchestration-infra.md)，本文件为当时的实施计划留档）

## 1. 需求

用户在流式对话中只需要看到「任务执行步骤」，且必须是口语化中文：

1. **不显示思维链**（reasoning/CoT、原始 tool_calls JSON）。
2. **不显示工具调用的技术细节**（英文工具名、参数 JSON、原始返回）。
3. **显示**：小钰正在思考 → 任务拆解步骤 → 「我正在用 XX 工具干 XX」的实时进度。
4. **多智能体派发**：显示派发了几个 AGENT；每个 AGENT 一张卡片，卡片内是该 AGENT 干活的实时明细（参考 ZCode 子智能体卡片）。

## 2. 现状（改动前）

| 层级 | 现状 | 问题 |
|---|---|---|
| 事件 | `agent_thought`(CoT/tool_calls JSON)、`agent_action`(英文工具名+参数+原始结果)、`deep_step`(中文 title/detail + technical_detail) | 原始技术事件直达前端 |
| 前端 | `AiMessage` 的 `show_technical_details` **默认 true**；用户面渲染 `AgentThought.vue`（原始卡片）与 `DeepAgentTimeline`（含 technical_detail） | 用户直接看到 CoT 与工具技术细节 |
| 多智能体 | `subtask_*` 事件 → `SubtaskProgressPanel`（仅标题+状态，无子代理实时明细） | 子代理内部事件转发到主流但**丢失归属**；且子代理流式文本混入主答案气泡 |
| 工具中文名 | 仅 `deep_timeline_middleware._classify_tool` 有 4 条硬编码映射 | 无统一「工具名→中文名」权威入口 |

用户面断链实例（本计划修复）：
- `agent_message`（子代理 token 流）被转发进主气泡，最终气泡 = 各子代理原文 + 合成答案。
- 子代理事件转发无 `task_id` 归属，前端无法把明细放进对应卡片。

## 3. 设计

### 3.1 单一权威：`agent_progress` 事件（用户可见进度）

新增 `QueueEvent.AGENT_PROGRESS = "agent_progress"`。**这是用户面进度的唯一权威事件**；技术事件（`agent_thought` / `agent_action` / `deep_step` / `subtask_*`）保持不变，仅管理端/调试面消费。

载荷约定（全部复用已有字段，**不改模型、不写迁移、不动 5 处 SSE 白名单**）：

```json
{
  "event": "agent_progress",
  "id": "<步骤稳定 id，running→success 原地更新>",
  "thought": "",                     // 不用文本硬编码，前端按 i18n 模板渲染
  "observation": "",
  "tool": "google_serper",           // 原始名（仅调试，用户面不渲染）
  "tool_input": {
    "progress": {
      "stage": "plan | dispatch | tool | agent",
      "status": "pending | running | success | error",
      "tool_label": "谷歌Serper搜索",   // 中文名（权威解析）
      "agent_id": "task-1",            // 多智能体归属
      "agent_name": "资料检索",
      "steps": [{"text": "查资料", "status": "pending"}],   // stage=plan
      "agents": [{"id": "task-1", "name": "资料检索"}],      // stage=dispatch
      "duration_ms": 1200,
      "text": "可选补充内容"
    }
  }
}
```

### 3.2 工具中文名解析（单一权威）

新增 `internal/core/agent/user_progress_narrator.py::ToolDisplayResolver.resolve(tool_name, tool_obj)`：

1. `tool_obj.metadata["display_label"]`（skill 工具在构建点写入）
2. `metadata["tool_title"]` / `metadata["binding_label"]`（MCP / CLI，既有 metadata）
3. 内置工具反查：`BuiltinProviderManager` 各 provider 的 `tool_entity_map[name].label`
4. 知识库检索别名（`search_knowledge_base` / `dataset_retrieval` / `recall_dataset` → 知识库检索）
5. deepagents 内部工具（`write_todos`/`task`/`execute`/`write_file`/`save_file` 等）
6. 名称含中文 → 原样；否则兜底「外部工具」（**不回退英文原名**）

### 3.3 事件发射点（接线清单）

| 发射点 | 内容 |
|---|---|
| `FunctionCallAgent._tools_node` | 工具执行前 running、执行后 success/error（同一 id 原地更新）；危险工具拦截/取消/超时 → error |
| `FunctionCallAgent._long_term_memory_recall_node` | 记忆召回 running |
| `DeepTimelineMiddleware.publish_step` | 把 deep 步骤镜像为用户进度（plan→checklist；tool/subagent→工具步骤；含 `state_backend`/artifact/reflection 跳过） |
| `MultiAgentExecutor` | 派发计划（dispatch，含 roster）→ 各子任务 running/success/error（agent 归属） |
| `MultiAgentExecutor._SubtaskTaskExecutor` | 子代理的 `agent_progress` 打上 `agent_id/agent_name` 后转发；**其余子代理原始事件不再转发**（含 agent_message，避免污染主气泡） |
| `DirectAnswerExecutor._execute_tool_calls` | 知识库检索等工具步骤 running/success |

### 3.4 持久化与回放

- `conversation_service.save_agent_thoughts` 与 `public_agent_a2a_service._save_public_agent_thoughts` 白名单加入 `AGENT_PROGRESS` → 刷新后进度时间线可还原。
- `agent_progress.latency = 0`（时长放 payload.duration_ms），不参与计费/耗时聚合。

### 3.5 前端

- `AiMessage.show_technical_details` **默认 false**（用户面）；管理面显式 true（`PreviewDebugChat` 已是 `adminMode`；`AdminAppPromptCompareView` 补 true）。
- 用户面渲染新增 `TaskProgressTimeline.vue`（仅消费 `agent_progress`）：状态点 + i18n 模板文案；`stage=plan` 渲染步骤清单；`stage=dispatch/agent` 渲染 N 个智能体 + 每卡实时明细。
- 用户面隐藏 `AgentThought`、`DeepAgentTimeline`、`DeepThinkingPanel`（仅 `show_technical_details=true` 时渲染）。
- 指标（耗时/算力）与「正在思考」胶囊保持用户可见；思考胶囊文案改为「{小钰}正在思考…」。
- 删除 `SubtaskProgressPanel.vue` 及其 HomeView 接线、`chat-stream` 的 `subtasks/taskPlan/synthesisMeta` 消费、i18n `home.orchestration.*`（被进度时间线取代）。

## 4. 测试

- 后端：`ToolDisplayResolver` 解析优先级；`FunctionCallAgent` 工具步骤 running/success 发射；`DeepTimelineMiddleware` 镜像；`MultiAgentExecutor` 派发/归属/子代理原始事件过滤。
- 前端：`TaskProgressTimeline` 单智能体/多智能体渲染；`chat-stream` 的 `agent_progress` 原地更新；`AiMessage` 用户面/技术面门控；i18n parity。

## 5. 文档

- `docs/prd/architecture-design.md`（SSE 事件 + 用户面投影说明）
- `docs/prd/modules/01-agent-tool-pool.md`（进度叙述层与工具中文名解析）
- `docs/prd/modules/03-orchestration-infra.md`（多智能体卡片与归属）
- `docs/README.md` 登记/归档本计划
