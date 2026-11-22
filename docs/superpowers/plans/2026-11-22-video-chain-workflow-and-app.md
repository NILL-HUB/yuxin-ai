# 视频创作链沉淀为工作流 + 封装应用（实施计划）

> 范围：把「素材检索 → 批量分析 → 选段方案 → 精修出片」从每轮 ReAct 现场编排，沉淀为一条可复用工作流，再封装成应用（App）。
> 背景：2026-11-22 实测单次视频精剪任务消耗 **1,049,331 tokens / 867s / 246 条推理记录**；其中大量轮次用于重复检索、逐段分析、方案反复推理。

## 0. 前置结论（勘察后修正）

原计划 A/B 两项在当前代码中**已存在**，不再重复实现：

| 计划项 | 既有实现 | 证据 |
|---|---|---|
| B 预挂载 | `OrchestratorService.build_tool_subset` → `AssistantAgentService._mount_runtime_tools`；`request_more_tools` 已有申请记忆、连续空转熔断、硬顶 20 | 实测视频 query 挂载 18 个工具（含 `video_analyze/video_finish/video_render_draft/video_subtitle/video_trim` 等） |
| A 重复调用守卫 | `FunctionCallAgent._evaluate_action_guard` + `failure_policy.MAX_REPEATED_IDEMPOTENT_ACTIONS=6 / MAX_REPEATED_ACTIONS=3`，按 `action_signature(tool,args)` 计数 | 同签名超阈值返回 `repeated_action`，轮询类工具豁免 |

因此本计划只做真正的增量：**C 链沉淀**（并可在 C 落地后回收 A/B 的阈值策略）。

## 1. 目标

1. 视频创作从「每轮 LLM 现场编排」变为「一次调用工作流」，目标 token 降到 **10 万以内**（当前 105 万）；
2. 工作流可被 admin 可视化编辑、可被 Agent 检索调用（复用 `WorkflowToolAdapter`）；
3. 工作流再封装成「视频创作」应用（App），进入应用商店/我的应用。

## 2. 工作流节点设计（C1）

节点类型均已在 `internal/core/workflow/nodes/` 实现：

```
start（inputs: kb_name?, topic, duration=30, aspect=9:16, requirements）
  → tool builtin: knowledge_base_tools / list_knowledge_base_documents（limit=50, with_segments=true）
  → code: 解析素材 JSON，筛出视频类素材，生成 iteration 输入数组
  → iteration（对每个素材）→ tool builtin: vision_tools / video_analyze（frame_count=4）
  → code: 汇总每段分析（只保留：id/时长/画面要点/是否竖屏）
  → llm: 生成 video_finish 的 plan JSON（严格 schema：segments/cues/overlays/bgm）
  → code: 解析并校验 plan JSON（失败则返回可读错误）
  → tool builtin: video_edit_tools / video_finish（plan 变量）
  → end（outputs: artifact / draft_id / summary）
```

复用点：
- `video_finish` / `video_analyze` / `list_knowledge_base_documents` 均已在 `builtin_provider_manager` 注册；
- `WorkflowToolAdapter` 负责把工作流暴露成 `wf_video_studio` 工具；
- App 封装复用现有 App 创建/发布链路（`AppService` / `agent_evolution_service`）。

## 3. 分阶段

| 阶段 | 交付 | 验收 |
|---|---|---|
| **C1 工作流定义与引擎跑通** | `api/internal/core/workflow/templates/video_studio.py`（构造 `WorkflowConfig`）+ 单测（mock 工具/LLM，断言节点顺序、变量映射、失败可读） | `pytest` 通过；`GraphEngine` 跑完整链不报错 |
| **C2 落库为可调用工作流** | admin 一键导入模板（或 seed 脚本）→ `workflow` 表 → `WorkflowToolAdapter` 生成 `wf_video_studio` | admin 工作流列表可见；Agent 工具池检索到 `wf_video_studio` |
| **C3 封装应用** | 创建「视频创作」App（绑定该工作流 + 视频/知识库工具 + 人设 prompt） | 用户在「我的应用」打开可对话出片；token 对比 ≤10 万 |

## 4. 风险与约束

- **LLM 节点模型绑定**：工作流 `llm` 节点使用 `model_config`（默认 `DEFAULT_APP_CONFIG`），需在 C2 决定绑定公共 AI 配置的哪个 feature（建议新增 `workflow_video_plan` 或复用 `conductor`）。
- **JSON 解析**：LLM 输出的 plan 必须严格 JSON；用 code 节点做校验与兜底（失败返回错误而非崩溃）。
- **长任务**：`video_finish` 仍是本机/云端渲染（分钟级），工作流只压缩「编排与推理」成本，不改变渲染耗时。
- **不破坏现有链路**：保留 ReAct 直接创作路径；工作流作为「更省的高置信路径」，召回失败时回退原路径。

## 4.1 执行状态（2026-11-22）

| 阶段 | 状态 | 证据 |
| --- | --- | --- |
| C1 模板 | **已完成** `21258531` | `templates/video_studio.py` + 模板单测 5 passed；工作流全量 320 passed |
| C2 落库 | **已完成** `21258531` | `create_video_workflows.py` 实测发布：`video_studio` 8 节点 7 边、`WorkflowToolAdapter` 可加载为 `wf_video_studio`（`kb_name` 必填，其余可选） |
| C3 应用 | **已完成（按需求调整可见性）** | `create_video_creator_app.py` 创建并发布 App「视频创作」（id `8819b525`，绑定工作流）；按用户要求「不显示、只给指挥官调用」，发布后置 `is_public=False, is_routable=True`——广场不露出，但 `public_agent_registry_service` / `subagent_identity_service` 的 `is_public OR is_routable` 过滤可见，指挥官可路由调用（迁移 `f3c4d5e6a7b8` 新增 `App.is_routable`） |
| 实机出片 | **待验证** | 依赖工作流 code 节点沙箱（tencent_scf 已启用）+ 本机渲染设备在线 |

> 视频创作应用的调用入口：指挥官按能力描述路由到「视频创作」App（`is_routable`），或在对话中直接引用 `wf_video_studio` 工作流工具；两条入口绑定同一份已发布工作流，不需要应用商店上架。

## 5. 验收数据

- 同一素材、同一指令，对比：工作流路径 vs 原 ReAct 路径的 `total_token_count`、轮数、端到端耗时、成片是否可播放；
- 目标：token ≤ 10 万、轮数 ≤ 8、成片正常。
