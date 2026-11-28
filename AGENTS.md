## Agent 技能

### Issue tracker

本仓库的 issue 使用 GitHub Issues 跟踪，并通过 `gh` CLI 管理。参见 `docs/agents/issue-tracker.md`。

### Triage 标签

使用默认标签：`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`。参见 `docs/agents/triage-labels.md`。

### Domain docs

本仓库为 single-context 布局：根目录 `README.md` + 全部领域/架构文档集中在 `docs/`（导航入口 `docs/README.md`）。`docs/agents/domain.md` 为通用模板；本仓库**不使用** `CONTEXT.md` / `CONTEXT-MAP.md` / `docs/adr/`，凡引用这三个位置的描述均为过时残留。

## 架构文档同步（强制规则）

架构文档是 Agent 判断当前系统真实结构的唯一权威来源；**文档过期会直接误导后续开发与代码审查**。因此：

- 任何开发任务，只要其改动涉及架构（新增/删除/重命名模块、service、路由、数据表、迁移、核心流程、跨模块调用关系、API 语义），**必须在完成代码后同步更新对应架构文档**，再宣告任务完成。
- **导航入口是 `docs/README.md`**：它是全部生效文档的唯一索引。任何**新增 / 重命名 / 删除 / 归档**文档的动作，都必须同步更新 `docs/README.md`；新增顶层文档若不登记，等于不存在（Agent 不会发现它）。
- 文档分层与权威性：
  - **生效文档（权威）**：`docs/README.md` 导航内列出的文档，代表系统现状；与代码冲突时以代码为准并立即修正文档。
  - **非权威区**：`docs/research/`（调研与审计快照）、`docs/archive/`（已落地规划与执行历史）、`docs/superpowers/`（功能计划与规格）——**它们只代表当时的调研/计划/历史，不代表当前实现**，禁止作为判断系统现状的依据。
- 文档映射（写到哪）：

| 要记录的内容 | 写到哪 |
|---|---|
| 产品形态、功能体系、愿景、**经代码验证的落地状态** | `docs/prd/product-vision.md`（产品问题的第一入口） |
| 核心架构、模块设计、跨模块关系、架构演进方向 | `docs/prd/architecture-design.md` |
| 顶层模块细节：Agent/工具池、知识库、编排、社交、安全、文件存储、公共 AI 配置、OS 自动化、桌面客户端 | `docs/prd/modules/01-*.md` ~ `09-*.md`（现有 01~09，新增板块续号并登记导航） |
| 记忆系统设计 | `docs/prd/memory-system/*.md` |
| 第三方能力接入 / 扩展性机制（工具池、治理、OS 自动化接入） | `docs/prd/extensibility-design.md` |
| 知识库产品形态（素材中心、容量、分级解析等） | `docs/prd/knowledge-base-product-form-design.md` |
| 记忆写入路径优化设计 | `docs/prd/memory-write-optimization-design.md` |
| 阶段任务与执行状态 | `docs/prd/execution-roadmap.md` 的任务状态栏（唯一仍在维护的 roadmap） |
| 对外 API 契约 | `docs/api/*.md` |
| 权限 / RBAC 变更 | `docs/rbac.md` |
| 某功能的实现计划 / 设计规格 | `docs/superpowers/plans/*.md`、`docs/superpowers/specs/*.md`（**仅放未完成/在途**） |
| 外部项目调研、内部审计快照 | `docs/research/*.md`（**非权威**） |
| 已完成规划 / 执行历史归档 | `docs/archive/`（**非权威**，见 `docs/archive/README.md`）；已落地或被取代的计划/规格入 `docs/archive/superpowers-plans/`、`docs/archive/superpowers-specs/` |

- 同步更新的动作要求：
  - 若文档描述与实际代码不符（引用已删除文件/模块、声称未实现的功能已实现、模块已被取代但文档仍为主线叙事），**立即修正**，不得保留过期内容。
  - 删除模块时同步删除文档中对它的描述；新增模块时在对应文档补一节，并在 `docs/README.md` 登记新文档。
  - 修改文档前先核对**实际代码/配置/迁移**（如档位、字段名、条目数量、枚举值），不要照抄旧文档的表述——旧文档本身可能就是漂移源。
  - 文档中禁止留下"状态待确认/执行中/待开始"之类与实际不符的标记——完成了就标完成，未实现就标注"愿景设计、未实现"。
- **高频漂移类型（写/审文档时逐项自检）**。以下类型在历史审计中反复出现，是文档失真的主要来源：
  - **重命名未同步**：实体/表/字段/类重命名后，全仓旧名残留。典型：`Dataset→KnowledgeBase`、`Document→KnowledgeDocument`、`AppDatasetJoin→AppConfig.knowledge_base_ids`、`model_config→model_pool_config`、`WorkflowTool→WorkflowToolAdapter`、`AppService._build_runtime_tools_for_config→AppRuntimeService.build_runtime_tools_for_config`、字符串档位→数字档位码。
  - **"待实现"实为已实现**：文档把已落地能力写成计划/待办/前置条件。核对时先搜代码是否存在，再决定措辞。
  - **伪代码不是真代码**：文档中的示例代码必须与真实签名一致（参数名、是否 classmethod、返回值）。禁止凭想象编写 `FeatureDisabled`、`_pick_cheapest_by_tier`、`_fallback_hardcoded_chain` 这类代码中不存在的符号。
  - **枚举值臆造**：`risk_level` 等枚举必须照抄代码定义（如 Agent 为 `safe/medium/high`，工具为 `safe/low/medium/high/sensitive/dangerous`），不要混用或自造 `controlled`。
  - **数量统计过期**：条目数、文件数、调用点数会随迭代变化，必须实测后再写（例：`get_feature_model()` 生产调用以实测为准，不沿用历史数字）。
  - **路径/行号引用失效**：引用文件位置时优先用可点击的形式，避免写死的行号在重构后指向错误代码。
- **表格化数据必须与代码同源**：权限点数量、默认角色授权、功能清单、字段枚举等"表格式事实"极易过期。`docs/rbac.md` 的权限目录以 `api/internal/core/rbac.py` 的 `PERMISSION_CATALOG` / `DEFAULT_ROLES` 为唯一事实源，文档只描述机制与排查方法，不逐条抄写全量清单。
- **注意"只增不删"型同步机制的残留**：RBAC 的 `initialize_defaults()` 只补不删——删除权限点或收缩默认角色授权后，DB 会残留孤儿 `permission` 行与 `role_permission` 绑定。**下线功能时必须同时写迁移清理对应权限点**，否则文档与 DB 会长期不一致（历史案例：`app_assignment` 表已 drop，但 `app_assignment:read` / `app_assignment:update` 权限点残留）。
- 若某任务涉及删除或大改一篇文档的定位（如 roadmap 已完成需归档），在 commit message 中说明"docs: archive ..."，将过期规划移到 `docs/archive/` 而不是让它们继续出现在导航里误导 Agent；归档时同步更新 `docs/README.md` 与 `docs/archive/README.md` 的清单表。
- 完成涉及架构的改动后，运行 `python -m graphify update .` 保持知识图谱最新（见下节）。

## API 契约（单一事实源，强制规则）

全量 API 契约的唯一事实源是 `docs/api/openapi.yaml` + `docs/api/routes/`（分模块页），由
`api/internal/lib/api_contract/` 静态扫描 `@quart_app.<verb>("<path>")` 与 `internal/schema/*.py` 生成。
**生成物禁止手改**；代码是唯一权威。

- **改动即生成**：新增/删除/重命名路由、修改请求参数或响应结构、修改前端 API 调用后，必须运行
  `python api/scripts/api_contract.py generate`，再运行 `python api/scripts/api_contract.py check`，
  确保 0 硬失败；生成物随代码一起提交（否则 `SPEC_STALE` 会拦）。
- **开发前先查**：写前端调用、Agent 工具或联调脚本前，先查 `docs/api/routes/<module>.md` 或 dev 的
  `/openapi.json`，禁止凭记忆猜路径/参数名。
- **四类硬失败**：`SPEC_STALE`（生成物过期）、`ROUTE_FILE_UNREGISTERED`（路由文件未在 `asgi_app.py` 注册）、
  `DUPLICATE_ROUTE`（同 METHOD+path 重复注册）、`UI_CALL_MISSING`（前端可静态解析的调用指向不存在的路由）。
- **CI 强制**：`.github/workflows/api-contract.yml` 在 PR 与 `main` push 运行 `check`；本地提交前同样必须跑，
  不得只依赖 CI 兜底。
- **告警只登记不放宽**：`UI_CALL_DYNAMIC` / `PARAMS_INCOMPLETE` / `ADMIN_ROUTE_NO_AUTH` 等告警按需登记
  `api/scripts/api_contract_allowlist.yaml`（必须写 `reason`）；**禁止**用放宽匹配、隐藏调用、改前端常量绕开。
- **禁止第二套实现**：路由扫描只有 `api/internal/lib/api_contract/` 一套；运行时 `/openapi.json`、pytest 守卫、
  `audit_dead_wiring.py` 均已复用。禁止再写第二套路由正则或手写全量接口清单。
- **精度口径**：无法从代码确定的类型标 `unknown`、必填标 `x-required: unknown`，不得臆造；管理端权限由
  `support._admin_route_permission` 全局映射，未显式解析时标 `x-permission-source: global-rbac`。
- **业务错误 HTTP 200**：统一 `{code, message, data}`，按 `code` 判断失败，不能只看 HTTP 状态码。
- **dev 端点**：`/openapi.json` 与 `/api-docs` 仅 `DEV_RELOAD`/`APP_DEBUG` 开启时可用，生产默认关闭。
- 新增同类路由无需改生成器；若出现新的注册形式，先扩展扫描器并补测试，不要在文档里手写补丁。

## 工具执行（强制规则）

所有 Agent / 工作流 / 管理端的工具调用必须走唯一入口
`api/internal/core/agent/tool_runtime.py::invoke_tool`，**禁止在业务代码里直接
`tool.invoke(...)`**（工作流嵌套 Workflow/Agent 等带 `config` 的 Runnable 除外，需在审查中说明）。

- 新工具默认获得 `inline + 120s` 策略；网络/浏览器/沙箱/代码执行类自动 worker；
  渲染/口播/设备后台等长任务必须在 `tool_runtime` 的 `_NO_TIMEOUT_NAMES` 登记，**不得套前台硬顶**。
- **执行契约落库**：每个工具的 `execution_mode / timeout_kind / timeout_ms /
  cancellation_supported / max_concurrency` 由 admin `/admin/tool-governance` 编辑并审计；
  运行时优先级为「admin 契约 > 工具 `timeout_seconds` > 名称/模块推断」。新增工具先用默认
  推断能跑起来，需要特殊预算时由管理员在治理页覆盖，**禁止在工具里再写第二套超时/取消包装**。
- 超时/停止返回 `ToolTimeoutError` / `ToolCancelledError`；并发满返回 `ToolConcurrencyError`
  （本次未执行）。超时结果标 `uncertain`，**禁止自动重试写操作**；取消必须经
  `ChatRunService.request_cancel/force_finish` 的 CancelBus（工具可用
  `register_tool_cancel_handler` 注册句柄关闭/杀树回调）。
- **批内调度唯一入口** `internal/core/agent/tool_scheduling.py`：读并行、写同 `scope_key` 串行；
  不得按 provider/工具池加并发限制（会削弱工具池），也不得在调用点写“某工具不可并发”的特判；
  跨 Agent 写操作经 `internal/core/agent/resource_locks.py` 加锁，新增资源类型只补分类器映射。
- **子进程唯一出口** `internal/lib/process_runner.py`（进程组 + 超时杀树 + 停止联动 + 输出截断）；
  `internal/` 内禁止裸 `subprocess.run/Popen`（迁移图运维脚本与 skills catalog 第三方脚本除外），
  守卫为 `test/internal/core/agent/test_tool_runtime_contract.py`。
- 新增工具必须能用 `python api/scripts/audit_tool_execution.py` 盘点出类别，并通过
  `test_tool_execution_policy_audit.py`（名称唯一、字段合法、长任务无前台硬顶）。
- **可观测**：工具耗时/超时/取消/并发拒绝写入 `internal/core/agent/tool_metrics.py`，
  管理端「工具策略 → 运行时诊断」查看；排障先看该卡片与超时线程栈，再翻日志。
- 用户可见终态：会话消息超时写 `TIMEOUT`（不是普通 error）；外部入口 run 失败同样补写
  message 终态；工作流工具节点必须保留 Runtime 的超时/取消原文案。

## 任务完成前的接线审查（强制规则）

本仓库高发一类「代码写得对、但运行时根本走不到」的失效模式（下称**断链**）。它逃得过 lint / 类型检查 / 单测——单测习惯直接构造服务对象或注入替身，恰好绕过了接线环节。历史案例（均已在真实审查中发现并修复）：

| 断链类型 | 历史案例 |
|---|---|
| 任务无派发点 | `internal.task.knowledge_l2_tasks.build_document_l2_task` 已注册进 Celery，但**没有任何 `delay()` 调用方**，用户与 Agent 都无法触发 |
| 只写不读 | `video_visual_embedding` 表有写入、`VisualEmbeddingService.search_by_*` 有实现，但检索链路**零调用点**，「以图搜图 / 文本跨模态召图」在运行时不可达 |
| 工具无挂载点 | `create_knowledge_base` 的工具文件与 `providers.yaml` 登记均已提交，但 `assistant_agent_service` 里的**挂载点漏在工作树未提交**，对话内无法实际建库 |
| 中间层丢字段 | `layered_search` 聚合 `SearchResult` 时只透传 `retrieval` / `source`，**静默丢弃 `frame_url`**，视觉召回命中的帧地址到不了上游 |

规则：**任何任务在宣告完成前，必须逐一回答「这个新东西的入口在哪」，并实测验证，而不是凭「代码已写完」推定可用。**

- **逐个新符号点名入口**：本次新增/重命名的每个 service 方法、Celery 任务、builtin 工具、路由、表/模型、配置项，都要能指出其**调用方或触发路径**。指不出入口就不算交付——要么补接线，要么在文档与回复中明确标注「已提供能力但未接入」，**不得含糊写成「已实现」**。
- **按产物类型核对接线面**（只完成右列任一项即为断链）：

| 新增产物 | 必须同时具备 | 常见遗漏 |
|---|---|---|
| Celery 任务 | `celery_app.py` 的 `TASK_MODULES` 登记 **+ 派发点**（`delay` / `apply_async` 调用方） | 只有任务函数与注册 |
| 新表 / 模型 | 写入路径 **+ 读取路径** | 只有写入，或只有迁移建表 |
| builtin 工具 | `.py` + `.yaml` + `providers.yaml` 登记 **+ 运行时挂载点** | 只有工具文件与登记 |
| 新路由 | 路由函数 **+ 在 `register_routes` 中注册** + 调用方 | 只有路由函数 |
| 新配置项 | admin 可编辑入口 **+ 运行时读取点** | 只有表字段 |
| 新迁移 | `down_revision` 必须指向**已被 git 跟踪**的迁移文件（悬空引用会让全新 clone / CI 上 `alembic upgrade head` 直接崩溃，而本机因文件恰好存在而不报错）；**`revision` id 必须全局唯一**（复用已被占用的 id 会让引用该 id 的既有迁移改指新迁移 → 两条链串成环 → **0 个 head**，`alembic upgrade head` 既不升级也不报错、新迁移静默不落库：2026-10-09 事故即 `f5a6b7c8d9e0` 被 siliconflow_tts 与审批迁移同时占用，形成 62 节点环，DB 的 `alembic_version` 长期停在旧 head）；分支合并后必须收敛为**单 head**。守卫为**单一权威** `api/internal/migration/graph_guard.py`（重复 id / 悬空 / 环 / 单 head 四项检测 + 可操作报告），由 `test/internal/migration/test_migration_graph_integrity.py` 与 `api/scripts/verify_migration_upgrade.py` 复用——**禁止再写第二套图分析** | 指向未跟踪的迁移文件；多分支各留一个 head；**revision id 撞车**（最隐蔽：成环后 alembic 静默不升级，表现为「迁移写了但 DB 没变」） |

- **用调用方搜索验证，不要只信单测**：对新符号在全仓搜引用（排除 `api/test/**` 与文档），若命中只有「定义处」与「测试处」，即为断链。**单测全绿不代表能跑起来。**
- **中间层核对字段透传**：新增字段若需跨层（服务 → 聚合 → 工具 → 前端）传递，逐层确认未被丢弃；聚合/序列化处「只挑几个字段」的白名单式赋值是丢字段高发点。同理，过滤条件必须确保**每个检索分支都受约束**，不得有分支绕过。
- **收尾自检写进回复**：宣告任务完成时，用一行点明关键新增能力的入口（如「L2 触发入口：`POST /space/knowledge-bases/<kb_id>/documents/<document_id>/l2`」）。这既是对上述要求的自证，也让审查者能直接复核，而不必回读全部 diff。

## 改动影响面自检、死代码清理与拒绝套娃式兼容（强制规则）

代码改动很少是孤立的：重命名一个符号、改一个函数签名、删一条分支，影响面会顺着调用链扩散。**任务不能以「我改的那几行能跑」为终点**——任何涉及代码修改的任务，完成后必须按下面四步收尾，否则会留下「改了 A、坏了 B」或「A 已删、B 仍引用」的暗雷。

### 1. 影响面评估（每个代码修改任务必做）

- 改动涉及**新增 / 删除 / 重命名 / 改签名**的每个符号（函数、类、方法、常量、路由、表 / 模型、配置键、枚举、事件名），在全仓搜它的**引用点**（排除 `api/test/**` 与文档），逐一确认：调用方是否仍成立？入参 / 出参语义是否变了？
- 特别留意**跨层传递**（service → 聚合 → 工具 → 前端）：字段 / 参数若被中间层「白名单式」重建，改名或加字段极易在中间层被静默丢弃（呼应「接线审查」的「中间层丢字段」）。
- 变更**契约类**东西时（函数签名、事件 payload、API 请求 / 响应、DB 列、缓存 key、prompt 变量名），必须全仓搜**旧名与新名**，确认没有一处仍在用旧契约。

### 2. 死代码清理（发现即清，不保留）

改动完成后若出现**完全孤立的孤儿代码**——即**零生产调用方**（`api/test/**` 与文档不算调用方）的符号、文件、分支、配置键、导入、表 / 列——**必须删除**，不得以「也许以后有用」「先留着」为由保留：

| 孤儿类型 | 判据 | 处置 |
|---|---|---|
| 死函数 / 死类 / 死模块 | 全仓无生产调用方 | 删除；历史遗留先在 `docs/research/config-inventory.md` 或对应文档登记 |
| 死分支 / 死回退 | 因新入口上线而永久走不到的旧分支 | 删除（历史案例：`resolve_desktop_bridge` 返回 None 后再读 `DESKTOP_BRIDGE_URL` 的可证死分支） |
| 死导入 / 死常量 / 死枚举项 | 无人引用 | 删除 |
| 死表 / 列 / 配置键 / 权限点 | 无写入路径或读取路径 | 写迁移清理（注意「只增不删」型同步机制会留孤儿行，必须显式清理） |
| 死迁移引用 | `down_revision` 指向已删除的迁移 | 修正或补档，避免悬空引用 |

- 删除前用**调用方搜索**验证「确实零调用」，不要只凭印象；若命中的只有「定义处」与「测试处」，即为死代码。
- **动态引用是「以为死了其实没死」的高发点**：删之前确认没有被字符串反射、`getattr`、配置映射、Celery / 路由 / 工具注册表、YAML / JSON 里的键动态引用；若仍在用则**不删**，并在回复中说明。

### 3. 断链与回归修复（改了别处就必须修别处）

- 若本次改动导致**其他位置断链或 bug**（调用方失配、路由未注册、任务无派发点、字段透传中断、权限点缺失、迁移图多 head 等），**必须一并修复**，不允许把「已知会坏」的部分留给下一次；修复后用**真实链路**验证，而不是只跑单测。
- 若引入**新契约却未迁移旧调用方**，属于「改了一半」，视为未完成。

### 4. 禁止套娃式兼容补丁（禁止 A→B→C 转 D 的兼容）

**禁止**为了「少改点」而堆叠套娃式的兼容层。典型反模式：把一个值反复转换只为对齐某个下游——`A 转成 B，再转成 C，再兼容 D`；为兼容旧字段而写「新字段为空回退旧字段、旧字段为空再回退更旧字段」的层层兜底；同一语义在入口 / 中间层 / 出口各做一次格式适配。

这类「屎山」不是被主体吸纳的少数派补丁，而是**补丁本身成了主体**（呼应下方「拒绝意大利面补丁」）。正确做法：

1. **先评估再造**：碰到这种转来转去的兼容，**停下来评估**——能否在**单一权威入口**做一次性归一（收敛到 canonical 表示），删掉中间的冗余转换层？
2. **收敛而非叠加**：把 N 处适配收敛到 1 处（如统一到 `tool_credential_encryptor`、统一到 `resolve_runtime`），并**删除被取代的转换层**；绝不在旧套娃上再套一层。
3. **确需过渡要可识别**：因迁移期确实无法一次删净时，必须按「拒绝意大利面补丁」的规则在注释 / commit message 标注 `PATCH(scope): 原因 + 收编计划` 并登记收编去向，**禁止过渡层永久化**。
4. **必要时申报重建**：若评估后发现兼容层已盘根错节（补丁组成的轮胎），先**明确申报重建方案**（新骨架、旧层如何迁移 / 删除、迁移期如何兼容），得到确认后再动手，禁止「只换皮不换骨」。

### 收尾自检（写进回复）

涉及代码修改的任务，宣告完成时用一段话显式回答：

1. 影响面扫了哪些符号？有没有仍用旧契约的调用方？
2. 有没有产生孤儿代码（死函数 / 死分支 / 死表列 / 死迁移引用）？清理了哪些？若有动态引用未清，为什么？
3. 有没有连带断链 / bug？修了哪些、怎么验证的？
4. 有没有为了兼容而堆套娃式转换？若有，是否已收敛到单一入口并删掉冗余层；若未收敛，为什么？

## 拒绝意大利面补丁：轮胎 vs 补丁（强制规则）

本仓库反复出现一种「越修越烂」的失效模式：每个新需求都在旧代码上再贴一层补丁，补丁相互缠结，最终**无人敢动**。判断标准**不是补丁数量多少**，而是「**是否还能看出一个成型的轮胎**」：

- **轮胎 + 一两个补丁（可接受、保留）**：存在**单一权威入口 / 核心能力层**，绝大多数调用方都走它，并有强校验（如生产环境拒绝弱密钥/弱配置）；补丁只是边缘的、可被收纳的少数例外。补丁能逐个并入主入口，轮胎结构完好。
- **无数补丁组成的轮胎（不可接受、必须推倒重建）**：**没有任何权威入口**，同一件事在各处各写一套；所谓「轮胎」只是补丁的堆叠，没有骨架。继续叠加只会加速腐化。

**本质区别：补丁是被主体吸纳的少数派，还是补丁本身就是主体。** 前者补，后者重建；**禁止在补丁堆上继续贴补丁**。

### 动手前必须先量化（禁止凭感觉判断）

用户提出改动需求、或你准备提出改动方案时，**先测量补丁密度，再决定「补」还是「重建」**。不得凭印象宣布「这是小改」或「这要重构」。必做的测量：

| 测量项 | 怎么测 | 判读 |
|---|---|---|
| 是否已有核心能力层 | 搜该功能的核心符号，看它被**多少个模块 import / 调用** | 被 ≥3 个模块复用**且有强校验** → 已存在轮胎 |
| 补丁的实际密度 | 对反模式做全仓计数（如 `os\.getenv\(".*API_KEY"`、重复的 provider 硬编码、同一逻辑的第二份实现），用 grep 统计**命中数与文件数** | 命中分散在 N 个文件、每处各写一套 → 补丁可能是主体 |
| 入口是否统一 | 分别追踪该功能的**写入路径**与**读取路径**，看是否收敛到同一个函数 | 写入 1 个入口、读取散落 M 处 → 轮胎+补丁；写入/读取**双双散落** → 补丁堆 |
| 是否有平行机制 | 是否存在与本应统一的功能**并列的第二套实现** | 有平行机制即高危信号（呼应「系统配置统一走 admin」的「优先扩展既有板块，禁止新建平行机制」） |

实测示例（2026-09 工具凭证侧审计）：`tool_credential_encryptor` 被独立成服务并被 **10 个模块 import**（`mcp_tool_factory` / `mcp_stdio_client` / `api_provider_manager` / `skill_executor` / `skill_catalog` / `skill_import_service` / `admin_redeem_code_service` / `admin_model_pool_service` / `external_data_source_credentials` / `payment_config_service`），且有 `encrypt` / `mask` / `decrypt` 三套能力与生产环境强校验——这是**轮胎**。但同一功能域另有 **36 处裸 `os.getenv("<NAME>_API_KEY|TOKEN|SECRET|APP_ID|SK")` 跨 21 个文件**、**13 处直接调用 `LanguageModelService.get_provider_credentials`**——这些是**补丁**。判定为「轮胎 + 补丁」，处置是**把这些补丁逐个并入既有凭证入口，而不是新建第二套凭证机制**。

### 处置规则

- **判定为「轮胎 + 一两个补丁」→ 只补洞口**：把散落的补丁**并入既有权威入口**（扩展已存在的服务/配置键），并在 `docs/research/config-inventory.md` 或对应文档登记「已收编哪些补丁」。
- **判定为「补丁组成的轮胎」→ 必须推倒重建**：先向用户**明确申报**重建方案（新骨架是什么、旧补丁如何迁移/删除、迁移期如何兼容），得到确认后再动手；**禁止**在补丁堆上继续叠加，也**禁止**「重建时只换皮不换骨」。
- **禁止新建平行机制**：无论补还是重建，都必须收敛到**单一权威入口**。若发现本应统一的功能存在第二套实现，先合并再谈新需求（与「系统配置统一走 admin」「接线审查」两条规则互为姊妹）。
- **过渡补丁必须可识别**：新代码若不得不作为过渡补丁存在，必须在注释或 commit message 中标注 `PATCH(scope): 原因 + 收编计划`，并登记收编去向，避免补丁永久化。

### 收尾自检（写进回复）

每次提出改动方案或宣告完成时，用一段话**显式给出判定与数据**：

1. 这是「轮胎 + 补丁」还是「补丁组成的轮胎」？判定依据（引用上面测量的命中数/文件数）是什么？
2. 本次是**补洞口**还是**推倒重建**？若重建，旧补丁的迁移/删除路径是什么？
3. 改动后是否仍保持**单一权威入口**？有没有引入第二套平行实现？

**判定为「补丁组成的轮胎」却仍按贴补丁推进，视为未完成本规则。**

## 全局归因与架构级修复（禁止单点打补丁，强制规则）

用户明确指出：**不要盯着一个洞口打补丁**。当用户指出某个症状（例如“查新闻召回了做视频的记忆”）时，禁止只修这个症状，必须从全局架构判断“为什么会产生、同类问题还有哪些、应该在哪一层收敛”。否则系统体量一大，就会变成“改 A 坏 B、每个入口各一套规则”的补丁堆。

### 触发条件

任何 bug 修复、需求实现、策略调整，只要涉及以下任一情况，必须先做全局归因：

- 某个查询/入口的行为不符合预期；
- 某类数据被错误写入、检索、展示；
- 同一功能在多个入口（直答 / 工具 Agent / 定时任务 / admin / 前端）行为不一致；
- 用户指出一个具体案例，但该案例可能只是同类问题的一个出口。

### 动手前必须回答的五个问题（写进分析与回复）

1. **根因在哪一层？** 数据写入 / 存储模型 / 检索策略 / 契约 / 装配接线 / 展示层——不要停在“这个查询错了”。
2. **同类洞还有哪些？** 全仓搜索同一模式（相同 query 判断、相同阈值、相同兜底、相同叙述），列出命中文件/入口；只修用户提到的那一个点视为未完成。
3. **是否已有单一权威入口？** 找出或建立唯一的策略对象/决策函数；没有则先收敛，禁止在多个调用点各写一套。
4. **修复应该落在哪一层？** 优先数据契约/统一策略，其次调用点；只能改调用点时，必须说明为什么不能上移，并标注 `PATCH(scope): 原因 + 收编计划`。
5. **新增同类场景是否还需要再改代码？** 如果答案是“要”，说明策略没有收敛，继续重构而不是继续加 if。

### 修复层级优先级（从高到低）

1. **数据/写入契约**：保证错误数据不会产生（如日记摘要不得写成多主题 Episode）。
2. **统一策略/计划对象**：一次编译出完整决策，所有入口消费同一份 plan。示例：`MemoryRecallPolicy.build(query)` 统一产出 `views / profile_only / topic_terms / thresholds / include_goals / fallback`，retriever、AssistantAgentService 等只执行，不再各自判断 query。
3. **调用点适配**：仅当策略无法覆盖的入口特性，且必须可被策略吸收。
4. **展示层兜底**：前端隐藏/改写只能作为最后一道体验保护，**不能用来掩盖后端错误召回**；后端错误必须同时修。

### 强制交付物

- **一个单一权威入口**：策略必须是可命名、可测试、可被多个入口复用的对象/函数；禁止把规则散落在多个 `if query contains ...`。
- **矩阵测试**：按“意图 × 数据层/类型 × 入口”覆盖，而不是只复现用户给的那一个 query。至少包含：应命中的偏好、不应命中的无关记忆、历史/自我指涉的例外、无命中时的空结果。
- **可观测性**：日志/状态要能回答“命中了哪些候选、被哪条规则过滤、阈值多少”，不能只记录最终文本。
- **文档同步**：架构文档、`docs/README.md` 导航（新增文档时）、本规范三者同步；新增策略对象必须写明其唯一权威地位。
- **新增分类必须语义化**：任何面向用户的枚举（记忆类型、风险等级、状态等）必须有 zh/en 语义标签与未知值兜底，禁止把英文枚举直接塞给用户。

### 明确禁止的反模式

- ❌ “新闻查询召回了视频记忆 → 新闻查询不召回记忆”：这会让“喜欢简洁新闻/关注 AI/要深度解读”等新闻偏好全部失效。正确做法是**限制数据层 + 主题相关性**，不是砍掉整类查询。
- ❌ 在每个入口分别加 `if query contains X` / 各自维护一份阈值。
- ❌ 只修直答入口，不修工具 Agent / 定时任务 / admin；或只修后端，不修过程叙述。
- ❌ 用前端隐藏错误内容来“看起来正常”，后端仍注入错误记忆。
- ❌ 用一次性关键词表/硬编码映射代替策略层；规则可以存在，但必须收在策略对象内、可测试、可扩展。
- ❌ 用户指出一个点，就只盯那个点；不做同类面扫描、不做影响面评估。

### 收尾自检（写进回复）

每个涉及行为/策略的改动，宣告完成时显式回答：

1. 根因在哪一层？我扫了哪些同类入口/模式，命中数是多少？
2. 单一权威入口是谁？哪些调用方改走它？还有没有调用点自己判断 query？
3. 矩阵测试覆盖了哪些组合？新增同类场景是否无需再改代码？
4. 有没有用前端隐藏/单点阈值掩盖后端问题？
5. 架构文档、导航与规范是否同步？新增枚举是否有语义化翻译与未知兜底？

**只修用户指出的单点、不回答上述问题，视为未完成本规则。**

## 前端 i18n 规范（强制规则）

前端所有面向用户的文案（按钮、导航、提示语、表单字段、空状态、错误提示、管理后台文案等）**必须**走 i18n，**禁止硬编码**中文字符串或英文字符串到组件/页面中。规范要点：

- **只能用 i18n 键引用**：组件内通过 `t('admin.customerUsers.editUser')` 一类语义化键取值（或 `useI18n()`），不得出现 `"编辑"`、`'Edit'` 这类直接写在模板/脚本里的展示文案。例外仅限：非展示性字符串（key、id、URL、单位缩写等）与纯视觉占位（如 `<a-tag>` 的 color 枚举）。
- **字典按板块模块化组织**：i18n 字典位于 `ui/src/shared/i18n/messages/<locale>/`（`<locale>` 为 `zh-CN`/`en-US`），按顶层板块一文件（`common.ts`、`layout.ts`、`admin/` 等），`admin/` 目录内再按子模块拆文件（`admin/customerUsers.ts`、`admin/adminUsers.ts`）。**禁止**回退为单文件巨型字典（`messages/zh-CN.ts` / `en-US.ts` 已废弃）；新增板块时新建对应模块文件，并在目录 `index.ts` 中注册聚合。
- **结构必须镜像且同步增改**：`zh-CN/` 与 `en-US/` 目录结构必须一致（同路径必有同文件）。新增/修改文案时，**同时**在 zh-CN 与 en-US 的对应板块文件各改一处，不允许只改一侧；删除/重命名键同理两侧同步。
- **保持 zh/en 键集合一致**：新增文案后运行 `npx vitest run src/i18n/__tests__/parity.spec.ts` 校验。该测试递归断言 zh-CN 与 en-US 叶子键集合完全一致，缺键会直接失败并报出缺失路径；**提交前必须通过**。
- **引用的键必须真实存在**：同一 parity 测试还会扫描 `ui/src` 全部 `t('...')` / `$t('...')` 字面量调用，断言每个键都能在字典中解析。**禁止**出现「代码引用的键在字典里不存在」——最常见成因是给板块字典多包了一层命名空间（如文件内写成 `{ desktopClient: { title } }`，实际路径变成 `admin.desktopClientConfig.desktopClient.title`，与组件引用的 `admin.desktopClientConfig.title` 对不上），届时整块文案会退化成显示裸键。新增/改写字典后若报出 `(引用位置: ...)`，按提示修正引用的键路径或补齐字典键；**提交前必须通过**。
- **不硬编码语境文案的归属**：一个语义单位（如删除确认标题、表单 label + placeholder）归入其所属页面的板块命名空间下（如用户管理页文案统一放 `admin.customerUsers.*`），复用高频通用词放 `common.*`，不要为凑数随意铺散或复制整段键。
- **消息插值用 i18n 语法**：含动态值的文案在字典里写成 `删除用户：{name}`，代码侧用 `t('...', { name })`，不要用字符串拼接代替。

## 前端组件抽象与主题规范（强制规则）

**统一的是「抽象与封装」，不是「视觉款式」。** 系统允许存在多种不同样式的组件（A 页面用 A 型按钮、B 页面用 B 型卡片），前提是它们都是**统一抽象、封装良好、可复用**的组件；被禁止的是样式散落——在页面/调用处裸写样式、复制粘贴样式块、写一次性内联样式。

- **同类元素必须以可复用组件形式存在**：按钮、卡片、空状态、标签类 UI 元素需要新样式时，要么复用既有基座（下条），要么新建一个**组件**（如板块专用的 `XxxButton` / `XxxCard`，命名清晰、props/插槽语义明确、可被多处复用），样式写在组件文件内部。**禁止**把颜色/圆角/阴影直接写在页面模板或调用处（历史教训：`#165dff`、`#1d4ed8` 等硬编码色散落 20+ 处，改一个按钮颜色要满仓找——「一个蓝色按钮改半天」）。
- **基础抽象层（基座）**（`ui/src/shared/components/`）：
  - `AppButton.vue`：按钮基座（`variant: primary/secondary/outline/text/ghost/danger` + `status/size/iconOnly` + icon 插槽）
  - `AppCard.vue`：卡片基座（`variant: surface/outline/plain` + `interactive/selected/actionsVisible/padding` + `media/title/meta/actions` 插槽）
  - `AppEmpty.vue`：空状态基座（`variant: page/inline` + `icon/title/hint/actions` 插槽）
  - `AppTag.vue`：语义标签基座（`variant: brand/neutral/success/warning/danger/info` + `size`；不再逐处写 Arco color 枚举与样式覆盖类）
  - `AppConfirmModal.vue`：确认弹窗基座（标题/说明/目标名 + 取消/确认，确认按钮默认 danger）
  - `AppModal.vue`：弹窗外壳基座（标题 + 默认插槽内容 + 取消/确认按钮区，`confirmVariant`/`loading`/`hideFooter`；表单/选择类弹窗与 AppConfirmModal 均基于它组合）
  - `AppPagination.vue`：列表分页条基座（`total/current/pageSize` + `showPageSize/showTotal/showJumper/pageSizeOptions/size/align/hideOnSinglePage`；状态机一律用 `ui/src/shared/hooks/use-pagination.ts` 的 `usePagination`，禁止再手写 `onPageChange` / `onPageSizeChange`）
  - `AppPageScroll.vue`：页面滚动壳基座（统一 `h-full min-h-0 overflow-y-auto` + 可见细滚动条 + `maxWidth/padding/gap/fill/scrollbar`；用户端页面根容器一律用它，禁止再手写 `overflow-y-auto` 或用 `scrollbar-w-none` 隐藏列表滚动条）
  - **对话 UI 组件层**（`ui/src/shared/components/chat/`，所有对话入口共用，入口零改动即全站统一）：`ChatCollapsibleCard.vue`（折叠卡基座：状态点/图标/标题/摘要/耗时/chevron，业务卡只填内容）、`ChatToolCallCard.vue`（工具调用卡，`technical` 时展开参数与原始结果）、`ChatAgentCard.vue`（子代理卡，卡内实时明细）、`ChatTodoCard.vue`（任务清单卡）、`ChatProgressCards.vue`（进度装配器，数据归组在 `ui/src/shared/views/chat-progress.ts`）；消息侧 `AiMessage.vue`（助手无气泡直出 markdown）/ `HumanMessage.vue`（用户 token 气泡）/ `ChatComposer.vue`（输入区：附件 → 文本域 → 工具行，流式中发送变停止）为共用件，改它们即改所有对话框。
  新样式组件**优先基于基座扩展**（包装 + props/插槽），或独立封装但遵循下方 token 约定。
- **颜色只用主题 token**：组件样式只允许引用 `--aicss-*`、`--tw-*` 或 Arco 语义 token（`--primary-*` 等），**禁止硬编码 hex/rgb**。需要品牌色时用 `var(--aicss-accent)` / `var(--tw-brand)`。
- **主题 token 分层不可错位**（`ui/src/shared/theme/theme.css`）：
  - `--tw-*` / `--aicss-*` 定义在 `:root` / `[data-theme=...]`（html 层），无竞争者；
  - `--arcoblue-*`（Arco 主色链，联动 `--primary-*`）**必须定义在 body 层选择器**（`html body`、`html[data-theme="xxx"] body`）——arco.css 在 body 层定义同名 token，写在 html 层会被盖掉（历史 bug：全站 Arco 按钮/标签/开关长期显示默认蓝）；
  - 新增主题：按现有两层结构复制（html 层 tw/aicss + body 层 arcoblue），并在 `ui/src/shared/theme/index.ts` 注册 themeId。
  - **四套皮肤**（`barbie` 粉白 / `barbie-dark` 粉暗 / `business` 商务蓝白 / `business-dark` 商务暗夜）：`ThemeOption` 带 `scheme` + `dark` 元数据，`toggleTheme` 只在**同一 scheme 内**切明暗；**禁止写死 `=== 'barbie-dark'` 判暗色**，一律用 `isDarkThemeId()` / `useTheme().isDark`。
  - **双作用域**：user 与 admin 主题各自持久化（`yujianwo-theme` / `yujianwo-admin-theme`），admin 不跟随用户端、不写用户账号；user 主题随账号跨设备同步，后端 `AccountSettingService.THEME_IDS` 是白名单——**新增皮肤必须同步改这里**，否则 `/account/theme` 报「不支持的主题」。
  - **统一选择器**：所有端统一用 `ui/src/shared/components/ThemePicker.vue`，且**色系与明暗是两个独立开关**（色系 粉/蓝 × 明暗 浅/深），切换一个维度保留另一个；`variant="grid"` 用于设置页/新手引导，`variant="popover"` 用于管理端侧边栏。禁止各端再自写主题卡片。**Arco 组件按需注册**：popover 等新用到的组件必须先在 `shared/plugins/arco.ts` 注册，否则渲染为未知元素、点击无反应（历史 bug：管理端主题入口点击无效，根因就是 `a-popover` 未注册）。
  - **Tailwind 中性色阶已接 token**（`main.css` 的 `@theme inline`）：`text-gray-900` / `bg-slate-50` 等存量工具类会随主题反转；新代码仍优先用 `text` / `muted` / `surface` 语义类。
  - **新增皮肤步骤**：① `theme.css` 复制一份 `[data-theme="xxx"]` 块（tw + aicss）与 body 层 arcoblue 色链；② `shared/theme/index.ts` 的 `THEME_OPTIONS` 注册（`scheme` / `dark` / `preview` / i18n key）；③ `zh-CN` 与 `en-US` 的 `settings.appearance.themes|themeHints` 各加一条；④ 后端 `AccountSettingService.THEME_IDS` 加白名单。
- **新增 Arco 图标需注册**：按需注册在 `ui/src/shared/plugins/arco.ts` 的 `arcoIcons` 映射表中登记（历史缺陷：页面用了 `icon-folder` 但未注册，图标静默不渲染）。
- **既有散落样式的迁移方向**：把页面内的裸样式收进组件（通用基座或板块样式组件均可），按页渐进迁移，迁移时不得新增硬编码颜色。

## 首屏分包与按需加载（强制规则）

前端大库（monaco 编辑器、@vue-office 文档预览、mermaid、elk/dagre、cytoscape 等）一旦进入首屏会直接拖慢所有页面；本仓库已两次踩坑（monaco 被命名 chunk 提升进首屏 1.05MB(gzip)；@vue-office 兜底进 vendor 把首屏撑到 3.7MB）。规则：

- **懒加载大库不得命名 manualChunks**：`manualChunks` 返回命名 chunk 会被 Rollup 当共享块，把公共符号提升进去，首屏 chunk 会静态 import 它 → 必须 `return undefined` 交给默认分包（参见 `ui/vite.config.ts` 中 monaco/mermaid 的注释）。
- **只被懒加载页面/交互使用的重库不得落入兜底 `vendor`**：兜底 vendor 含首屏必需库，被打进 vendor 的懒加载库会随首屏一起下载 → 在 `manualChunks` 里显式 `return undefined`。
- **交互触发的重组件必须异步**：文件预览、代码编辑器、流程图布局、mermaid 等用 `defineAsyncComponent` / `await import()` 延后加载；文档预览的 docx/xlsx/pdf/pptx 必须按扩展名分别异步，不得一次性全量。
- **守门是强制流程**：`ui/scripts/check-first-screen-bundles.mjs` 在 `npm run build`（`postbuild`）与 `npm run build:desktop`（`postbuild:desktop`）自动执行；首屏静态闭包含重库、首屏 JS 超 1200KB(gzip)、或任一懒加载页面静态拖入只应按需的重库 → **构建失败**。失败时必须修复加载方式，**禁止调高阈值、放宽规则或加白名单绕过**（monaco 编辑器页白名单集中在脚本内维护，新增编辑器页才允许扩展）。
- 细节与实测数据见 [docs/prd/frontend-source-layout.md](docs/prd/frontend-source-layout.md) 第十节；改构建配置或新增重依赖后必须跑一次构建确认守门通过。

## 路由名与跨端跳转（强制规则）

`<router-link :to="{ name: 'xxx' }">` 与 `router.push/replace/resolve({ name })` 的 `name` **必须已在 `src/router/index.ts` 定义**。指向不存在的路由名会在**渲染期**抛 `No match for ...`，直接中断组件树——现象是「内容区白屏，左侧菜单还在」，且普通单测/类型检查都发现不了（2026-11-27 应用详情页事故：管理端 `PresetPromptTextarea` 写死从未定义的 `space-apps-prompt-compare`，点开应用即白屏）。

- **管理端组件禁止引用 `space-*`（用户端）路由**；`shared/` 组件确需跨端跳转时，必须按 `isAdminRoute(route.path, route.meta)` 分支到对应 realm 的路由名，不能写死一端。
- **共享编辑器/面板的路由跳转按「当前唯一可用端」收敛**：工作流编辑器只在管理端可用，其「创建工具」统一指向 `admin-tools`；不要再保留指向已删除用户端路由的死分支。
- **守卫**：`ui/src/router/__tests__/route-names.spec.ts` 静态扫描全仓引用，未定义 name 或管理端引用 `space-*` 即失败（非路由的 kebab 值集中在该测试 `NON_ROUTE_NAMES` 白名单维护）。新增/重命名路由、改动跨端组件跳转后必须跑该测试；**禁止**把失败项加白名单绕过（除非值确实不是路由名，并在白名单注释原因）。

## 系统配置统一走 admin 管理（强制规则）

### 总则（面向整个 admin 后端）

- **一切系统级/管理员级、且会被业务代码读取的配置，都必须通过 admin 端既有的管理板块落库管理**。禁止在业务代码里硬编码新配置条目、绕过 admin API 直接 INSERT/UPDATE 配置表、或新增散落的业务配置 env 条目（历史教训：`fetch_media` 开关曾散落在 env 里，最终迁回 `/admin/public-ai-features`；存储 cos 配置曾全读 env，`/admin/storage` 保存的 `storage_config` 运行时却不生效）。
- **env 只允许两类存在**：① 部署基础设施（DB/Redis/Celery/密钥/端口等连接类参数）；② 已有 admin 链条的「首启兜底」与「启动 seed 来源」。除此之外，写代码时准备 `os.getenv(...)` 读取业务开关/阈值/映射前，先停下来确认是否存在对应 admin 板块——有则走 admin 链。
- **新配置项必须「成对」交付**：admin 可编辑入口 + 运行时读取点（对应下方「接线审查」的「新配置项」行）。只有表字段没有运行时读取点、或只有读取点没有 admin 入口，都算断链，不得宣告完成。
- **优先扩展既有板块，禁止新建平行机制**：新需求先看能否复用既有板块（`/admin/storage`、`/admin/public-ai-features`、`/admin/system-knowledge` 等）——加字段、加 feature_key、加 category 归类；确需新建板块时，必须同步在 `docs/README.md` 登记导航。
- **历史遗留处理**：发现被新链路取代、零生产调用方的旧 env 读取代码（如 `internal/service/storage/factory.py`、`backend.py`），在 `docs/research/config-inventory.md` 登记后清理，禁止继续引用或在其上扩展。

### 既有 admin 管理板块清单

| 板块 | admin 入口 | 后端表 | seed 机制 | admin 可编辑范围 |
|---|---|---|---|---|
| 存储配置 | `/admin/storage`（`AdminStorageView.vue`） | `storage_config` | `StorageConfigService.ensure_default_config()` 启动时补齐 | 激活后端切换 / configs（cos: bucket/region/scheme/domain/enable_internal_domain/auto_switch_domain_on_retry；local: root/base_url；oss: bucket/endpoint/domain；**密钥不入库**） |
| 公共 AI 配置 | `/admin/public-ai-features`（`PublicAIFeatureConfigView.vue`） | `public_ai_feature_config` | `PublicAIFeatureService._BUILTIN_FEATURES` + `ensure_builtin_features()` 启动时补齐 | 模型绑定 / 开关 / fallback_tier / billable |
| 全局控制配置 | `/admin/global-control-config`（`GlobalControlConfigView.vue`） | `global_control_config` | `GlobalControlConfigService.ensure_default_config()` 启动时补齐 | 6 个 section（runtime_fallback / media_fetch / agent_checkpoint / skill_catalog_sync / image_request_policy / vision_fallback）+ 桌面客户端 api_origin（复用 `desktop_client_config`） |
| 系统提示词 | `/admin/system-knowledge` 第二个页签 `prompts`（`AdminSystemKnowledgeView.vue`） | `prompt_template` | `api/internal/core/prompts/<category>/<key>.yaml` + `index.yaml` 清单 + `PromptSyncService` 同步；通用 agent 身份类 prompt 走 `system_prompts.yaml` + `SystemPromptLibraryService` 同步到「系统提示词库」知识库 | content / name / description / variables（`source=custom` 不被 YAML 覆盖） |

规则：
- **存储配置**：cos 的 bucket/region/scheme/domain/enable_internal_domain/auto_switch_domain_on_retry 必须经 `/admin/storage` 保存到 `storage_config` 表，运行时经 `StorageConfigService.get_config("cos")` 读取（`CosService` 已通过 `_load_cos_configs()` 接入，configs 优先、env 兜底）。**后端分发**（`get_file_url` / `upload_bytes_without_record` / `RuntimeStorageProxy`）一律走 `get_active_backend()`，禁止在调用点读 `STORAGE_BACKEND` env 做分发。密钥（SecretId/SecretKey）不入库，仍走 env。
- **新增公共 AI 配置**（如新功能的 feature_key、新增模型档位策略等）：必须在 `PublicAIFeatureService._BUILTIN_FEATURES` 注册 feature_key + feature_name + feature_category + fallback_tier + billable，由 `ensure_builtin_features()` 写入 `public_ai_feature_config` 表；管理员在 `/admin/public-ai-features` 板块为其绑定模型/开关。**禁止**在业务代码里直接 INSERT/UPDATE `public_ai_feature_config`，或硬编码 feature_key→model_config_id 映射绕过该表。
- **新增系统提示词**（如新 Agent 的身份 prompt、新分类器/规划器/反思 prompt、新执行模式的 system prompt 等）：必须把 prompt 内容写入 `api/internal/core/prompts/` 下对应 YAML 文件，并在 `index.yaml`（或 `system_prompts.yaml` 的 `prompts:` 清单）登记 `key`；运行时通过 `SystemPromptLibraryService.get_prompt_or_default()` / `PromptTemplate` 查询读取。**禁止**把新 prompt 字符串直接写在 `.py` 代码里（多行字符串、常量拼接、f-string 形式均属硬编码）。运行时读取顺序：DB（admin 编辑过的 `source=custom` 版本） > YAML seed（兜底）。
- **双源保护不可绕过**：YAML 同步只覆盖 `source=catalog` 的记录；admin 编辑过的 `source=custom` 记录不被覆盖。新增条目时不要手动改 `source` 字段，让同步服务自动标记。
- **优先扩展而非新建**：新需求先看是否能复用已有 feature_key / prompt_key / storage 配置键（如 `conductor`、`conductor_fallback`、`agent_system_prompt_template`、cos 的 `bucket`），避免功能相近的重复条目；确需新建时按 `feature_category` / `category` 归类到既有一级分类（routing/memory/assistant/conversation/chat/general/icon）。
- **YAML 是数据而非代码**：`api/internal/core/prompts/*.yaml` 不计入代码硬编码；它是 seed 数据文件，与代码逻辑解耦，便于部署/数据卷重建时自动恢复。

## graphify

本项目在 `graphify-out/` 中维护一个知识图谱，包含 god nodes、社区结构和跨文件关系。

当用户输入 `/graphify` 时，先使用已安装的 graphify 技能或本段指引，再做其他操作。

规则：
- 回答代码库问题时，如果 `graphify-out/graph.json` 存在，先运行 `python -m graphify query "<question>"`。查询关系用 `python -m graphify path "<A>" "<B>"`，聚焦概念用 `python -m graphify explain "<concept>"`。这些命令返回范围更小的子图，通常远小于 `GRAPH_REPORT.md` 或直接 grep。
- `graphify-out/` 中的文件在 hook 或增量更新后出现未提交变动是正常现象；不要因为 graph 文件 dirty 就跳过 graphify。只有当任务本身涉及过期或错误的 graph 输出，或用户明确要求不用时，才跳过。
- 如果 `graphify-out/wiki/index.md` 存在，优先用它做全局导航，而不是直接浏览源码。
- 只有做整体架构评审，或 query/path/explain 无法提供足够上下文时，才读 `graphify-out/GRAPH_REPORT.md`。
- 修改代码后运行 `python -m graphify update .` 保持 graph 最新（仅 AST，无 API 成本）。

## Better Harness

本项目已安装 Better Harness 插件（`better-harness@better-harness`），用于评估和改善 coding-agent 交付流程。

规则：
- 当用户提及 Better Harness，或任务涉及交付流程评审、工作流改进、修复计划时，先使用 `@better-harness` 技能分析本仓库并生成报告，再继续其他操作。
- 报告输出在 `.codex/better-harness/` 下；分析后按报告中的验收清单落地改进。
- 修改代码后仍按上方 graphify 规则运行 `python -m graphify update .` 保持知识图谱最新。

## Docker UI 开发/生产切换（强制规则）

前端模式切换是**单一可信入口**，任何改动不得引入第二条 dev 路径；否则会导致 `ui-dev`/`ui-prod` 切换失效、外层 nginx 透传错乱。

- **事实源**：UI 的对外契约定义在主 `docker/docker-compose.yaml` 的 `llmops-ui` 段——`container_name: llmops-ui` + 端口 `${UI_PORT:-3000}:3000`，外层 `llmops-nginx` 上游固定 `llmops-ui:3000`。改动端口/容器名必须同步核对 nginx 的 `UI_UPSTREAM_*`。
- **唯一 dev 覆盖**：前端开发模式只允许叠加 `docker/docker-compose.ui-dev.yaml`（保留 nginx、端口一致、src 挂载 HMR）。`docker/docker-compose.dev.yaml`（禁用 nginx / 5173）已**删除**，禁止重建或另造第二个 dev 覆盖文件。
- **切换只走脚本**：进入/退出开发模式一律用 `docker/ui-dev.{ps1,sh}` / `docker/ui-prod.{ps1,sh}`（命令带 `--build`）；不手动 `docker compose up` 某个分支而绕过脚本。
- **nginx 必须重启**：UI 镜像重建（尤其 `ui-prod` 切换）后必须 `docker restart llmops-nginx` 重新生成其上游配置；脚本已内置，勿删。
- **UI 内部 nginx 必须动态解析上游**：`ui/docker/nginx/nginx.conf` 的 `/api`、`/api/socket.io/` 只允许 `resolver 127.0.0.11 valid=10s + 变量 proxy_pass`，禁止静态 `proxy_pass http://llmops-api:5001`。静态写法只在容器启动时解析一次 IP；Docker 重启/重建顺序不定时（UI 先于 API 恢复）会一直指向旧 IP，表现为 3000 端口用户端/管理端全部 502（2026-11-14 实测）。脚本里的 `docker restart llmops-ui` 只是切换后端套件时的兜底，不覆盖 Docker 整体重启。
- **dev 模式下源码改动不 rebuild**：`llmops-ui` 运行 Vite 时源码经 volume 挂载（`ui/src` 等），保存即 HMR，无需重建；依赖变更（`package.json`）才需重建 dev 镜像。
- **OAuth 回调端口**：`api/.env(.example)` 的 `*_REDIRECT_URI` 指向**规范 dev 端口 3000**（nginx 统一入口），与 `5173` 等旧端口无关，改动前端端口时同步核对。

## 后端开发 / 生产套件（DEV_RELOAD）

### 两套套件（切换只走脚本，唯一入口）

后端与前端 UI 采用同一套切换模式，**两套部署套件并存、按需切换**：

| 模式 | 入口 | 生效值 | 行为 |
|---|---|---|---|
| 开发 | `docker/api-dev.sh` / `docker/api-dev.ps1` | `DEV_RELOAD=1` | API `uvicorn --reload`（单 worker）；Celery / Beat / 记忆 worker 由 watchfiles 托管，改 `.py` 即重启进程树 |
| 生产 | `docker/api-prod.sh` / `docker/api-prod.ps1` | `DEV_RELOAD=0` | API 多 worker（`ASGI_WORKER_AMOUNT`）；Celery / Beat 进程稳定，不随代码变更重启 |

- **覆盖文件**：`docker/docker-compose.api-dev.yaml`、`docker/docker-compose.api-prod.yaml`（**唯一**后端 dev/prod 覆盖，禁止再建第三个）。
- **覆盖服务**：`llmops-api`、`llmops-celery`、`llmops-celery-memory`、`llmops-celery-beat`；`llmops-render-worker`（profile 默认关闭）在运行时一并切换。
- **`.env` 只是缺省值**：`api/.env` 的 `DEV_RELOAD` 仅作为不叠加覆盖文件时的默认值；**不要靠手改 `.env` 切换模式**——脚本叠加的 compose `environment` 才是当前生效值，避免「以为切了生产、其实 `.env` 还是 1」。
- **切换必须刷新 UI 上游**：API 容器重建后 IP 会变化，UI 生产镜像内部 nginx 缓存旧上游 → 3000 端口 `/api` 返回 502。两个切换脚本末尾已内置 `docker restart llmops-ui`（仅刷新代理，不重建镜像），不要删。
- **长任务/验收必须切生产**：热重载会因 `api/` 下**任何** `.py` 变更重启（包括并行开发中的其它模块），视频渲染、数字人口播、批处理等长任务会被反复中断。跑验收前 `docker/api-prod.sh`，验收完 `docker/api-dev.sh` 恢复开发。

### 生效机制（entrypoint.sh 单一权威，无第二套）

后端源码以 volume 挂载（`../api → /app/api`），但 **Python 模块不会自动重载**；历史上因此出现过「磁盘上是新代码、跑起来是旧代码」的迷惑故障——典型症状：新增的 admin 路由/权限被全局 RBAC 门禁 fail-closed 成 403「无权限访问该管理接口」，而功能与权限本身完全正确（根因只是运行中的进程仍是旧代码）。实现只有 `api/docker/entrypoint.sh` + `DEV_RELOAD` 一条链路：

- `MODE=asgi` → `uvicorn --reload --reload-dir /app/api`（**强制单 worker**，忽略 `ASGI_WORKER_AMOUNT`）。
- `MODE=celery` / `celery-beat` → 由 `api/scripts/dev_reload.py`（watchfiles 的 `run_process`）托管，`.py` 变更即重启进程树。
- **reload 覆盖不到、仍需手动处理**：alembic 迁移（只在容器启动时执行一次）→ `docker restart llmops-api`；入口脚本（镜像内文件、非挂载）或依赖（`requirements.txt`）→ `docker compose build llmops-api` 重建镜像；`browser-worker` / `computer-worker` 由 compose `command:` 启动，不在热重载范围。
- **依赖**：`watchfiles`（已入 `requirements.txt`）。`uvicorn` 自带 `StatReload` 可兜底，但 watchfiles 走 inotify，避免大目录轮询开销。
- **忽略目录**：`DEV_RELOAD_SKIP_DIRS`（冒号分隔的**绝对路径前缀**，默认 `${DEV_RELOAD_WATCH_DIR}/test:${DEV_RELOAD_WATCH_DIR}/tmp`）。uvicorn 侧经 `--reload-exclude`（其 `FileFilter` 以 `exclude_dir in path.parents` 判定，**必须传绝对目录**，glob 对 `test/internal/...` 无效）；celery/beat 侧经 `dev_reload.py` 的自定义过滤器。两侧同语义：**改测试/临时文件不触发重启**。
- **规则**：**禁止再引入第二条「后端 dev/prod 覆盖路径」**（与上方 UI 的「唯一 dev 覆盖」同源）；开关与分发一律收敛到 `entrypoint.sh` + `DEV_RELOAD` + 这四个切换脚本。

