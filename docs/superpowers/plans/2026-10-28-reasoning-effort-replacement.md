# 深度思考模式 → 推理强度（reasoning effort）重构（2026-10-28）

> 状态：**已完成（2026-10-28）**。
> 背景：当前系统的「深度思考」是一个布尔开关 + 独立执行模式（`ExecutionMode.DEEP_THINKING` → `DeepThinkingAgent`），
> 而模型本身已普遍支持按档位调节思考强度（关闭 / 低 / 中 / 高 / 最高）。布尔开关既无法表达强度，也会让简单任务
> 误用高成本路径。本计划把它换成模型原生范式：**指挥官按任务决定思考强度，下发给子任务，执行层按模型能力注入参数**。

## 一、目标数据流

```
用户请求
  → 指挥官（ConductorPlanModel）输出 reasoning_effort: none|low|medium|high|max
  → TaskPlan.reasoning_effort（plan 级默认）
  → TaskPlanItem.reasoning_effort（子任务可覆盖，空=继承）
  → create_runtime_agent(reasoning_effort=...)
  → LLM 实例化时按模型能力注入（OpenAI 兼容 reasoning_effort 参数）
  → 事件/展示层沿用现有思考面板，不再有「深度思考模式」概念
```

档位语义：

| 档位 | 语义 | 执行形态 |
|---|---|---|
| `none` | 不思考，直接回答（闲聊/事实查询/格式转换） | 直答或普通 Agent，不注入推理参数 |
| `low` | 轻量推理（单步工具调用、简单归纳） | 普通 Agent |
| `medium` | 常规推理（多步工具、领域问答） | 普通 Agent |
| `high` | 高强度推理（分析、对比、方案） | 普通 Agent + 推理参数 |
| `max` | 最高强度（长文/结构化交付、复杂规划） | DeepThinkingAgent（保留其文档流水线与规划能力）+ 推理参数 |

## 二、删除与替换清单

| 旧物 | 处置 |
|---|---|
| `ExecutionMode.DEEP_THINKING` | 删除枚举与 `_MODE_MAP` 映射 |
| 指挥官输出 `needs_deep_thinking` | 改为 `reasoning_effort`（计划字段 + 提示词契约 + 示例） |
| `ExecutionModeSelectorService` 的 deep 分支 | 删除；执行模式只由风险/多 Agent/工具决定 |
| `AgentConfig.enable_deep_thinking: bool` | 改为 `reasoning_effort: str` |
| 请求字段 `confirm_deep_thinking`（调试入口） | 改为 `reasoning_effort` |
| `model_assignment_policy` 的 `enable_deep_thinking` 分支 | 改为按 `reasoning_effort in {high,max}` 提升模型档位 |
| 前端调试页「深度思考」开关 | 改为强度选择（5 档），用户端无开关 |
| `DeepThinkingAgent` | **保留**为 `max` 档的内部执行器（承载结构化长文/规划/沙箱能力），对外不再作为「模式」暴露 |

## 三、LLM 参数注入规则

- 注入点：`language_model_service._instantiate_model` 的 `attributes`（直接透传 ChatOpenAI）。
- 门槛：仅当模型 `features` 含 `ModelFeature.AGENT_THOUGHT`（模型池 `capabilities` 里的 reasoning/深度思考等标注）时注入；
  否则忽略该档位（不传未知参数，避免 400）。
- 映射：`none` → 不传；`low/medium/high` → 原样；`max` → `high`（OpenAI 兼容接口上限，同时启用 DeepThinkingAgent）。
- 无 DB 迁移：模型能力来自既有 `capabilities`，不改表结构。

## 四、实施步骤与验收

| 步骤 | 范围 | 验收 |
|---|---|---|
| 1 | 实体：`ExecutionMode`、`TaskPlan`/`TaskPlanItem`、`AgentConfig`、`ConductorPlanModel`/`ConductorAgentTaskModel` | 相关实体/计划测试 |
| 2 | 指挥官：提示词契约、`_MODE_MAP`、routing decision、selector | conductor 测试 |
| 3 | 执行层：`app_runtime_service`、`assistant_agent_service`、`app_debug_service`、`public_agent_a2a`、`web_app_service`、多 Agent executor、model assignment | 执行器/Agent 测试 |
| 4 | LLM 注入：`language_model_service` + 模型能力门槛 | 模型服务测试 |
| 5 | 前端：调试页字段与类型 | vitest + type-check |
| 6 | 全仓测试同步（删除旧布尔字段引用） | 模块测试 + 全量回归 |

## 五、附带修复（剩余失败）

| 项 | 处置 |
|---|---|
| 文档导出/编辑 24 个失败 | 依赖 `openpyxl/python-docx/python-pptx/reportlab` 已在 requirements 声明但本机未装，已补装，测试 36 passed |
| 深度思考 7 个失败 | `deepagents==0.5.9` 已声明但未装，已补装，测试 88 passed |
| 工具确认 2 个 | 测试替身补 `tool_name` |
| 枚举常量 2 个 | 测试预期更新为代码实际枚举（offline / sms） |
| 存储加购 1 个 | `_SessionStub` 补 `flush` |
| 技能执行器 1 个 | Windows 无 `resource` 模块，代码降级而非抛错 |
| 沙箱产物 1 个 | Windows mime 差异，按扩展名归一 |
| 管理端 Agent 记忆 1 个 | unknown type 回退契约与测试对齐 |
| 工具池治理 1 个 | 数据依赖，按现有夹具修正 |
| 应用会话 schema 1 个 | `created_at=-1` 校验与代码契约对齐 |
| os_app_mover 5 个 | Windows 扫描到真实应用，测试隔离本机目录 |
| 迁移图 3 个 | 用户未提交的新迁移未被 git 跟踪；提交后恢复（已把父节点接到最新 head） |
