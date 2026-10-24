# Admin 治理面收敛与「内部可信模式」实施计划

> 状态：**已定稿（2026-10-24），待排期实施**。
> 事实依据：[Admin 治理面完整盘点与收敛方案](../../research/2026-10-24-admin-governance-inventory.md)。
> 本计划的目标是**减少治理面的认知负担与失效配置**，不是新增一套安全层，也不删除现有后端门禁。

---

## 一、目标与非目标

### 目标

1. 把 admin 治理入口从「10 组 / 45 项」收敛为「治理中心 / 模型与路由 / Agent 与池」三个平面。
2. 把“配了不生效”的页面、字段、表从日常界面移走或接线，避免管理员产生错误安全感。
3. 提供一个可逆的 **内部可信模式（internal_trusted）** 预设：隐藏对当前部署无意义的门，保留全部安全门。
4. 让 Agent 自动化治理从“只读审计 → 草稿提案 → 低风险自治”逐步开放，不直接给全量 autonomous。

### 非目标

- 不删除 RBAC、审批、审计、静态工具红线、预算等安全机制。
- 不改变当前 `execute_code` 的免确认策略（按用户要求不处理）。
- 不因为“内部可信”而放开不可逆删除、账号/RBAC、支付、模型 Key、存储/沙箱凭证。
- 不做“隐藏即删除”：预设只影响 admin 可见性与默认值选择，后端能力保留。

---

## 二、目标信息架构

### 2.1 一级导航（治理相关）

| 新入口 | 包含 |
|---|---|
| **治理中心** | 总览 / 运行时策略 / Agent 自动化 / 审批与审计 |
| **模型与路由** | 供应商 / 模型池 / 功能绑定 / 路由引擎 / 计价与成本 |
| **Agent 与池** | 子池定义 / Agent 成员与元数据 / 部署与健康（只读） |

移出治理分组：
- **系统运行参数**：global_control_config / sandbox / storage / mail / sms / push / payment / desktop。
- **观测**：routing logs / quality / suggestions / audit / recycle bin。
- **访问控制**：RBAC / admin users / customer users。

### 2.2 单一事实源

| 语义 | 唯一事实源 |
|---|---|
| 工具是否可用 | `builtin_tool.enabled` |
| 工具是否需要确认 | 静态 `ToolPolicy` 红线 + `tool_governance_policy.require_confirmation` |
| 工具调用审计 | `audit_log(action='tool_invocation')` |
| Agent 路由字段 | `app.agent_metadata` |
| 模型计价 | `model_pool_config` 价格字段 |
| 路由引擎 | 一个「路由引擎」选择 |
| App 池治理模式 | 一个「App 池治理模式」选择 |
| 认证通道 | 认证设置页 |
| 分销开关 | 商务/分销设置 |

---

## 三、「内部可信模式」到底做什么

### 3.1 定义

`internal_trusted` 是一个 **admin 部署预设**，假设：

- 不与外部平台/外部 Agent 交互；
- 只使用 admin 配置的 Agent、应用、工具；
- 最多调用可信第三方 API；
- 仍需要 RBAC、审计、审批、预算等基本安全能力。

它**不改变后端执行语义**，只做三件事：

1. 隐藏/折叠当前部署用不到或只属于历史回退路径的门；
2. 把互斥/多段开关合并成单一选择器；
3. 在管理员试图重新启用外部门（外部 Agent/App 入口、分销等）时给出“请切回 external_connected”的提示。

预设可逆：切换回 `external_connected` 后全部门重新出现，后端值不变。

### 3.2 预设会“消除”的门（准确清单）

> 这里的“消除”= 从日常治理界面隐藏/折叠，或在预设切换时给出默认选择；不是删除代码、不是绕过后端校验。

#### A. 旧编排回退开关（6 个）——隐藏

| 开关 | 原来做什么 | 隐藏后的影响 |
|---|---|---|
| `ENABLE_AGENT_METADATA_ROUTING` | 旧 Orchestrator 用 Agent 元数据选候选池 | Conductor 开启时不生效；隐藏无行为变化 |
| `ENABLE_TOOL_POOL_RETRIEVAL` | 旧 Orchestrator 用工具池检索候选 | 同上 |
| `ENABLE_COST_MODEL_ROUTING` | 旧 Orchestrator 按成本策略选模型档位 | 同上 |
| `ENABLE_MODEL_ASSIGNMENT_POLICY` | 旧 Orchestrator 按路由决策分配模型档位 | 同上 |
| `ENABLE_MULTI_AGENT_EXECUTION` | 旧 Orchestrator 是否允许多 Agent 规划 | Conductor 自己决定 execution_mode；隐藏不影响 Conductor |
| `ENABLE_RESULT_SYNTHESIZER` | 只控制旧 TaskPlanner 的详细规划/摘要 | 结果合成并未接线；隐藏可消除误导 |

**前提**：路由引擎保持 Conductor。若切回旧 Orchestrator，预设必须自动展开这 6 个开关（依赖可见性），否则会出现“行为变了但看不到原因”。

#### B. 路由引擎双开关（2 个）——合并为 1 个选择器

| 原开关 | 原来做什么 | 合并后 |
|---|---|---|
| `ENABLE_ORCHESTRATOR` | 总路由开关；关闭则直接降级回答 | 选择器：**Conductor / 旧 Orchestrator** |
| `ENABLE_CONDUCTOR` | 是否用 LLM 指挥官替代规则编排 | 选择旧 Orchestrator 时才显示 A 组 6 个回退开关 |

**收益**：消除“Orchestrator 关 + Conductor 开”的无效组合，减少一个必答问题。

#### C. App 池治理三阶段（3 个）——合并为 1 个模式选择

| 原开关 | 原来做什么 |
|---|---|
| `ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY` | 观测模式：只记录治理决策，不阻断 |
| `ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE` | 只阻断 sensitive/dangerous 工具 |
| `ENABLE_POOL_GOVERNANCE_BLOCK_ALL` | 按全量策略过滤 |

**实际作用域**：只影响 `AppRuntimeService`（Web App / OpenAPI / WeChat 入口）的工具过滤，**不影响小钰的助手工具池**。

**合并后**：一个选择器 `关闭 / 观测 / 阻断敏感 / 全量阻断`，默认 **观测**。
- 如果当前没有对外 App 入口，可以选「关闭」；
- 如果以后开放 App/外部入口，预设应提示“App 池治理仍处于关闭，请复核”。

#### D. 分销开关（1 个）——移到商务设置

| 开关 | 原来做什么 | 处理 |
|---|---|---|
| `ENABLE_DISTRIBUTION` | 开启=注册邀请码必填 + 佣金结算 | 从编排开关页移到商务/分销设置；不自动改变当前值 |

#### E. 认证开关（3 个）——移到认证设置

| 开关 | 原来做什么 |
|---|---|
| `AUTH_EMAIL_ENABLED` | 邮箱登录/注册通道 |
| `AUTH_PHONE_ENABLED` | 手机号登录/注册通道 |
| `AUTH_LOGIN_CHALLENGE_ENABLED` | 新 IP 登录二次验证 |

它们不是编排治理；移动只是归位，不改变值。

#### F. **不会被预设自动隐藏** 的能力

以下不属于“内部可信模式”的默认隐藏项，避免误伤当前业务：

- **公共应用 / 公共 Agent 路由**：如果 admin 配置的公共应用仍在使用，`public_agent_router` 仍然有意义；只有确认“不再使用公共 Agent 委派”时才隐藏。
- **外部 MCP / CLI**：它们可能是可信第三方 API 的接入方式，默认保留；只有确认未使用时才隐藏。
- **RBAC / 管理端 Agent / 工具确认 / 审计 / 预算 / 静态红线**：全部保留，预设不碰。
- **`ENABLE_CODE_EXECUTION_TOOL`**：按用户要求保持现状；后续可选择收编到 admin 沙箱/工具页，但不属于本预设默认动作。

### 3.3 预设的优缺点

#### 优点

1. **日常只看到有意义的门**：从 17 个编排开关降为“路由引擎 + App 池治理模式 + 少量全局项”。
2. **减少误配**：不会再出现“改了成本策略/Agent 池开关但运行时没变”的困惑（失效项在另一个阶段直接移除/接线）。
3. **保留安全底线**：RBAC、审批、审计、静态红线、预算都在，不是“内部模式=裸奔”。
4. **可逆**：切回 external_connected 全部门恢复；不删后端能力。
5. **为 Agent 自动化铺路**：治理面缩小后，Agent 的只读审计和草稿提案才有稳定输入。

#### 缺点/风险

1. **隐藏不等于消失**：旧编排开关仍存在；如果切到旧 Orchestrator，必须自动展开，否则会出现“隐形配置影响行为”。
2. **App 池治理容易被遗忘**：隐藏后如果以后开放 App/外部入口，可能忘记复核治理模式；需要预设守卫提示。
3. **分销值可能被遗忘**：从编排页移走后，需在商务页显示当前开关状态，避免“以为关了其实还开着”。
4. **预设不是安全边界**：它只是 UI/默认值；真正的强制仍在后端。文档和界面必须写清楚。
5. **代码新增开关时需分类**：未来新增门禁默认进“高级/外部接入”，不能被预设静默隐藏；需要一份 preset 清单测试防止漂移。
6. **迁移成本**：旧路由/书签需要 redirect，管理员需要重新学习入口位置。

### 3.4 预设的实现方式（避免第二套机制）

- 在 `global_control_config` 增加一个轻量 section：`governance_profile`：
  ```json
  { "mode": "internal_trusted" | "external_connected" | "custom" }
  ```
  仅存 UI 预设，不参与运行时鉴权。
- `GET/PUT /admin/governance-profile`：
  - 返回 mode + 当前隐藏项 + 每个隐藏项的当前值（只读展示，防止“看不见但开着”）。
- 切换预设时：
  - **不自动改任何安全开关的值**；
  - 只切换可见性/选择器形态；
  - 若切换导致某项被隐藏，弹窗展示“被隐藏项的当前值”。
- 守卫：
  - 当 `mode=internal_trusted` 且检测到外部 App/公共 Agent/外部 MCP/分销被启用时，治理中心显示黄色提示：“当前预设为内部可信，但检测到外部入口 X 已启用，请切到 external_connected 或确认关闭”。
- 预设清单测试：
  - 后端单测断言每个 orchestration flag 都被分类为 `visible / legacy_fallback / app_gate / auth / commerce`；
  - 前端测试断言 internal_trusted 下可见项集合固定，新增 flag 未分类时测试失败（防漂移）。

---

## 四、实施阶段

### Phase 0：去误导（先做，低风险）

- 成本策略页/表：标记 legacy 或隐藏；若决定接线，另立任务。
- 工具治理「调用审计」切到 `audit_log`，删除 `tool_invocation_audit` 读取。
- 隐藏工具治理死字段：`visibility`、`max_invocations_per_request`、`cooldown_seconds`。
- Agent 授权选择器只显示可执行权限（5 个），其余折叠为“预留（未接入）”。
- Agent 池页标注/隐藏不参与路由的字段：`enabled`、`health_status`、`cost_level`。
- 编排开关页：
  - 隐藏 6 个旧编排回退项（Conductor 开启时）；
  - 3 个 `AUTH_*` 移到认证设置；
  - `ENABLE_DISTRIBUTION` 移到商务设置。
- 平台红线只读面板：`ToolPolicy` 的 21 high / 6 always / 3 dangerous。

### Phase 1：治理预设与导航收敛

- 增加 `governance_profile` section 与 `GET/PUT /admin/governance-profile`。
- 新建「治理中心」页面骨架 + 总览卡片。
- 合并「模型与路由」「Agent 与池」；旧路由 redirect。
- 内部可信模式默认：
  - 路由引擎=Conductor；
  - 旧编排回退折叠；
  - App 池治理模式=观测（可改关闭）；
  - 分销/认证移出编排页。
- 预设守卫与“隐藏项当前值”弹窗。

### Phase 2：数据/代码清理

- 迁移 `app.agent_metadata` 旧键：`pool → primary_pool`、`tier → model_tier`（只改确实存在的旧键）。
- `builtin_tool` 去重（browser_action/computer_action）。
- 把 22 个未登记 feature key 补进 `_BUILTIN_FEATURES`，或明确标为 legacy（二选一，不能既不在清单又依赖它）。
- 删除 `tool_invocation_audit` 表；`cost_policy` 表下线或接线。
- 删除工具治理死字段、AgentPoolConfig 路由/成本死字段（迁移）。
- 更新 `docs/README.md`、模块文档、RBAC 文档。

### Phase 3：Agent 只读治理审计

- 新增只读板块动作：`tool_governance.read`、`model_pool.read`、`public_ai_feature.read`、`orchestration_flag.read`、`audit_log.read`、`routing_log.read`。
- 审计 Agent 输出：失效配置、未使用策略、权限浪费、数据漂移、治理模式冲突。
- 不写配置、不创建草稿。

### Phase 4：提案型 Agent

- 写操作统一走 `policy_change_draft` / `agent_change_draft`。
- 人工在治理中心应用/驳回；展示 diff、影响范围、回滚策略。
- 先开放低风险资源：工具策略、模型绑定、功能开关、治理模式。

### Phase 5：低风险自治（最后）

- 白名单：启停低风险内置工具、创建/暂停定时任务、非关键运行参数。
- 强制预算、动作上限、dry-run、审计、单槽撤销。
- 永不交给 Agent：RBAC、账号、支付/退款/提现、模型 Key/供应商凭证、存储/沙箱凭证、不可逆删除、OS/浏览器/代码执行类工具。

---

## 五、验收标准

- 治理中心一页回答：当前路由引擎、App 池治理模式、工具确认策略、Agent 权限、待审批/草稿、失效配置。
- 任何 admin 可编辑字段都能指出运行时读取点；指不出就隐藏/删除。
- 成本策略、工具审计、Agent 池字段不再“配了没用”。
- Agent 授权选择器不再出现 80 个无执行体权限（或明确折叠为“预留”）。
- `internal_trusted` 下看不到旧编排回退开关；切到旧 Orchestrator 时自动展开。
- 切预设不改任何安全开关值；“隐藏项当前值”可查。
- 全新部署自动补齐 35 个 feature key（或明确 13 个官方 + 22 个 legacy）。
- `app.agent_metadata` 无旧键；`builtin_tool` 无重复行。
- Agent 只读审计可运行；写操作仍走人工应用，除非白名单自治获批。

---

## 六、风险与回滚

| 风险 | 缓解 |
|---|---|
| 隐藏旧编排开关后行为变化 | 仅在 engine=Conductor 时隐藏；切旧引擎自动展开 |
| App 池治理被遗忘 | 预设守卫 + 治理总览黄色告警 |
| 分销值被遗忘 | 商务页显示当前值；预设切换弹窗列出隐藏项当前值 |
| 预设漂移 | 分类清单测试；新增 flag 未分类即失败 |
| 删除表/字段导致回滚困难 | 先标记 legacy 一版，再迁移删除；保留 audit_log 数据 |
| Agent 自动化越权 | 只读/草稿优先；白名单、预算、审计、单槽撤销 |

---

## 七、接线审查（实施时逐项确认）

| 新增产物 | 必须同时具备 |
|---|---|
| `governance_profile` | 存储 section + GET/PUT + 前端预设切换 + 清单测试 |
| 治理中心路由 | 页面 + 菜单 + 旧路由 redirect |
| 只读治理板块 | BOARD_ACTIONS 登记 + 执行体 + 工具 schema + 权限过滤 |
| 草稿提案 | `policy_change_draft` 写入 + 应用入口 + 审计 |
| 数据迁移 | `down_revision` 接单 head + 迁移图守卫 + 回滚 |
| 删除死表/字段 | 先停读、再迁移、再删；确认无动态引用 |
