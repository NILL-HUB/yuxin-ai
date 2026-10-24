# 子代理执行实例化（P0）实施计划

- 日期：2026-10-24
- 状态：已完成（2026-10-24）
- 前置：质量信号事实层与看板已落地；指挥官已能产出子任务计划。

## 1. 问题（实测）

指挥官链路目前是「名义身份」：

- `ConductorAgentTask` 没有 `agent_id`，指挥官只能按 `agent_pool`（池名）派活；
- `_build_agent_summary` 给模型看的是 Agent 清单，但**不含 id**，模型无法点名具体 Agent；
- `to_task_plan` 把 `agent_id` 赋成 `agent.task_id`（`t1/t2`），语义错位；
- 执行侧 `AgentTaskExecutor._resolve_agent_config` 只看 `item.tools`，**完全不消费 `agent_id`**；
- 所有子任务复用宿主主助手的 `AgentConfig`（system prompt / 工具 / 模型）。

结果：指挥官"选了哪个 Agent"不改变执行者，后续"按垂类优化 Agent"无从谈起。

## 2. 本期范围

1. **指挥官可点名具体 Agent**：Agent 摘要带 `id`；`ConductorAgentTask` 增加 `agent_id`；
   prompt 说明"有匹配 Agent 时填 id，否则留空只用池"；校验 UUID 格式。
2. **执行身份解析**：新增 `SubAgentIdentityService`，按 `agent_id` 取已发布/公开 App 的
   名称、描述、`preset_prompt`、模型（`agent_metadata.model_id/model_tier`）。
3. **角色化执行**：`AgentTaskExecutor` 在 identity 存在时组合 system prompt：
   宿主基础规范（工具/记忆/输出） + 角色段（你是「X」，负责 Y） + 本次子任务。
   **不替换**宿主规范，避免丢失工具使用约束。
4. **模型回退**：identity 的 `model_id` / `model_tier` 作为指挥官三级意图之后的回退。
5. **可观测**：子任务卡片与日志记录实际执行的 Agent 名称；episode 仍按消息聚合。

### 非目标（P1）

- 工具白名单按 App 配置过滤（`AppConfig.tools` 的 builtin/api/mcp 结构不统一，误过滤会
  让子任务缺工具；先保留子任务自检索）。
- 知识库 / 工作流 / `agent_bindings` 绑定到子 Agent。
- 指挥官创建或编辑 Agent/应用/工作流。

## 3. 设计

### 3.1 数据流

```
Conductor（LLM）
  └─ agents[i].agent_id（可选，来自摘要 id）
      └─ TaskPlanItem.agent_id
          └─ MultiAgentExecutor 解析 SubAgentIdentity
              └─ AgentTaskExecutor(identity=...)
                  ├─ system_prompt = host_prompt + 角色段 + 子任务
                  ├─ llm = item 三级意图 > identity.model_id > identity.model_tier > host
                  └─ tools = 子任务自检索（不变）
```

### 3.2 身份解析规则

- 只认 `App.status == "published"` 且 `is_public` 为真的 App（与指挥官摘要同口径）；
- `preset_prompt` 作为角色补充；为空则只用名称 + 描述 + 能力标签；
- `agent_metadata.enabled=false` 视为不可用，回退宿主；
- 解析失败/不存在：记 info 日志并回退宿主（**不阻断子任务**）。

### 3.3 prompt 组合

```
{host_system_prompt}

# 你当前的角色
你是「{agent_name}」，{agent_description}
你的能力标签：{capabilities}

# 本次子任务
{item.description}
期望输出：{item.expected_output}

严格遵守上面的工具使用与输出规范；只完成本次子任务，不要扩大范围。
```

角色段为空（无 identity）时不追加，行为与现状完全一致。

## 4. 实施步骤

| # | 内容 | 验收 |
|---|---|---|
| 1 | `_build_agent_summary` 带 id；`ConductorAgentTaskModel`/`ConductorAgentTask` 增加 agent_id；prompt 说明 | 单测：摘要含 id；validator 接受合法 UUID/拒绝非法 |
| 2 | `to_task_plan` 传递真实 agent_id（不再用 task_id） | 单测：映射正确 |
| 3 | `SubAgentIdentityService` + DI | 单测：published/public/enabled 过滤；prompt 组合；模型字段 |
| 4 | `AgentTaskExecutor` 接受 identity，`_resolve_agent_config` 组合 prompt；`_resolve_llm_for_item` 回退 | 单测：有/无 identity 两路径 |
| 5 | `MultiAgentExecutor` 解析并传入 identity；卡片显示 Agent 名 | 单测：SSE agent 名/日志 |
| 6 | 文档同步 + 提交 | 03 模块文档补「子代理执行身份」 |

## 5. 验收

- 指挥官给出 `agent_id` 时，子任务的 system prompt 含该 Agent 的角色段，模型按其配置回退。
- `agent_id` 为空/无效/不可用时，执行行为与现状完全一致（零回归）。
- 子任务卡片显示实际 Agent 名称；日志能区分「按 Agent 执行」与「宿主回退」。
- 迁移无变更（纯代码）。

## 6. 落地结果（2026-10-24）

提交 `f0785ceb`。入口链路：

- 指挥官摘要 `ConductorService._build_agent_summary()` 带 `id` → `agent_id` 进入
  `ConductorAgentTaskModel` / `ConductorAgentTask` / `TaskPlanItem`；
- 执行侧 `SubAgentIdentityService.resolve()` 是身份解析唯一权威；
- `AssistantAgentService._build_subagent_identity_resolver()` 注入
  `MultiAgentExecutor.subagent_identity_resolver`；
- `AgentTaskExecutor._resolve_agent_config()` 追加角色段，`_resolve_llm_for_item()`
  按身份模型回退。

测试：身份服务 7 条、执行器 3 条、指挥官 4 条，编排回归 98 条通过。

已知限制：工具白名单、知识库/工作流/`agent_bindings` 绑定未接入（P1）；`agent_id`
指向的 App 仍须由 admin/用户事先创建并发布，指挥官不能现场创建。
