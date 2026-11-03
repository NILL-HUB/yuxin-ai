# DeepSeek Super-agent 调研与我们系统的对照评估

> **调研时间**：2026-11-03。**一手来源**：官方 GitHub 仓库与 `docs/`（`deepseek-ai/dsh-superagent-prototype`、`deepseek-ai/deepseek-harness`）。媒体仅用于核对发布时间，不用于推导设计。
> **文档定位**：外部项目调研快照，属于 `docs/research/` 非权威区；结论供参考，当前实现以 `docs/README.md` 导航内文档与代码为准。

## 0. 一句话结论

**DeepSeek 没有发布名为「Super Agent」的官方框架或产品。** 实际是 **DeepSeek Harness 团队于 2026-10-31 开源的研究原型 `dsh-superagent-prototype` + 官方设计文章**；仓库 README 明确写着：

> “Research prototype for reference only, not an official DeepSeek product.”

它不是模型、API 或商业产品，而是跑在 **DeepSeek Harness（dsh）** 上的一个 bundle，面向「一个 GitHub 仓库 + 可选飞书」的主动式编码 Agent。

**我们没有采用、也没有实现这套框架。** 能力上局部重合，但最核心的「组织层」——Source / Thread / Ticket / Mandate / Assignment / Effects——没有统一实现。最值得吸收的是这些组织层设计，而不是照搬代码或更换底座。

## 1. 发布形态核实

| 项目 | 事实 |
|---|---|
| 架构名 | Super-agent（中文常写作「超级智能体」） |
| 形态 | DeepSeek Harness 的 bundle / 研究原型，不是官方框架或产品 |
| 仓库 | `deepseek-ai/dsh-superagent-prototype`，MIT |
| 创建时间 | 2026-10-31 09:32 UTC |
| 底座 | `deepseek-ai/deepseek-harness`（dsh），MIT，2026-08-13 开源，everything-is-a-plugin，Cordis 内核 |
| 官方声明 | README 自述「研究原型、可能仍有 bug、公开版与内部版/文章描述不完全一致；文章中部分设计是未来方向，原型未实现」 |
| 场景 | 一个 GitHub 仓库的主动式编码 Agent；可选飞书；Web 面板展示「需要人处理的事项」 |
| 热度 | 截至调研日约 1.4 万 stars |

我们此前在 **2026-08-14** 已对 DeepSeek Harness 做过深度调研，结论仍然有效：**不把 OpenAgent 核心执行层迁到 dsh/Cordis；dsh 更适合作为外部编码执行器或架构参考**（见 [`docs/archive/research-completed/deepseek-harness.md`](../archive/research-completed/deepseek-harness.md)）。Super-agent 是 dsh 之上的组织层，**不是换底座的信号**。

## 2. 核心设计拆解

### 2.1 领域模型：把「主动工作」拆成可审计的对象

Super-agent 的领域模型只有少量概念，但每个概念都有明确规则：

| 概念 | 定义 | 关键规则 |
|---|---|---|
| Source | 事件流；kind 是可复用实现，instance 是一份配置 | 记录读取位点；定义什么算事件；丢弃机器人自己的消息；重启不重放 |
| Trigger | 一条不可变事件 | 属于一个或多个 Thread；同一 Trigger 接受两次只创建一张 Ticket（幂等） |
| Thread | 按时间排列的 Trigger | 同一 Thread 同时只跑一个 Eval；可有多张 Ticket；保存订阅与决策历史 |
| Correlation | 一个 Trigger 所属 Thread 之间的关系 | **只补上下文，绝不路由** |
| Channel | Thread 的写侧 | 回复、PR、已解决的 review 都走 Channel |
| Policy | 版本化的准入规则 + 各 Source 的允许名单/机器人名单/准入表 | 规则变更会让进行中的 Eval 失效；不立即撤销已发出的 Mandate |
| Eval | 对一批 Trigger 的判断，分 Gate + Assessment 两层 | 无状态；输入是批次、Thread 快照、所有 Ticket、当前 Policy；输出 Decision |
| Decision | `accept / stop / ignore / unavailable` | 只有 Eval 能决定「这是不是新工作」 |
| Mandate | 一次 accept 授予的授权 | **不可变**；记录 Policy 版本、范围、强度、命中的规则、发送者身份；恢复前按当前 Policy 复核 |
| Ticket | 一个「已授权的工作单元」 | 只能由 Eval 创建；open → ended，可被人的消息恢复；状态不跟随执行器 |
| Assignment | Ticket 与某个执行器实例的绑定 | pending → running → ended；可重试/重启恢复 |
| Subscription | Ticket 与 Thread 的多对多关系 | 事件扇出**只提供上下文、不授予权限**；人的消息可恢复已结束的 Ticket |

这套模型的关键不是「多了一个 agent」，而是**把「谁可以发起、为什么可以、做到哪一步、做完了没有、失败了怎么恢复」全部对象化**。

### 2.2 两条路径：Eval 与 Subscription 彻底分开

- **Eval 路径**：新工作。Source 先判断消息是否直接指向 agent（`mention` / `direct`），Gate 再按允许名单、准入表、机器人名单给出 `explicit` / `inferred` / `not admitted`；需要时再由模型 Assessment 研判。
- **Subscription 路径**：已存在的工作。订阅 Thread 的消息只作为上下文扇出给 Ticket，**绕过 Gate，也不授予新权限**；Ticket 仍受自己的 Mandate 约束。人的消息可以直接恢复已结束的 Ticket，不需要新的 Eval。

核心原则一句话：**收到消息 ≠ 获得权限。**

### 2.3 工单化执行

- Ticket 有明确阶段：`person/delivery`、`person/answer`、`person/review`、`person/blocked|failed`、`working/queued`、`idle`、`working`。
- 每张 Ticket 一个 `worker-<id>` 执行器 Session + 一个独立目录；prepare 命令常用 `git worktree`。
- Worker 槽位有并发上限，但**额外保留一个槽位给人类消息**；人不会被新任务堵住。
- 前台 shell 超过 5 秒转后台；后台任务最多 30 分钟；交接给人立即释放槽位。
- Assignment 失败分「瞬时失败」（模型/网络 408/429/5xx）与「永久失败」；瞬时失败重试三次，永久失败挂起等人。

### 2.4 持久副作用与恢复

- 所有「决策之后要做的事」先落库再执行：`assessment / launch / delivery / relay / notice / reply` 六类 Effects。
- 每个 kind/key 一行；同一 key 的重复入队替换 payload 但不打乱顺序；失败指数退避；同一 Ticket 对同一会话的消息保序。
- 重启后 Session、目录、订阅、待投递消息、已读记录都保留；被中断的 Assignment 带「恢复提示」重启，并告诉执行器先检查目录、git 历史、GitHub，再决定是否重复外部动作。
- Source 读取失败、Channel 发送失败、暂停处理都有明确的重试/丢弃/记录规则。

### 2.5 上下文与注意力

- **Inline & Spill**：热内容内联在窗口里，冷内容留在窗口外按需取。
- **Chain of Recall**：沿 Trigger → Thread → Session 的引用链回捞历史。
- **注意力优先**：只在「人必须行动」或「有可用结果」时说话；一次只问一个具体问题；聊天消息默认一句、上限 100 词；面板只列需要人的事项，健康状态不占空间。

## 3. 与我们系统的逐项对照

| 能力 | DeepSeek Super-agent | 我们的对应物 | 判定 | 差距 |
|---|---|---|---|---|
| 事件源 | Source kind/instance 插件，读取位点、去重、线程映射 | `ProactiveEventService` + 7 类内部事件 + `schedule_task` cron | ⚠️ 部分 | 事件源是硬编码方法，不是注册表；无读取位点；外部事件明确未做 |
| 事件线程 | Thread + Correlation，跨源关联 | 会话 + `task_session` + 记忆 | ⚠️ 部分 | 无跨源 Thread；同一事件不能跨渠道串起来 |
| 两段式判断 | Gate（确定性）+ Assessment（模型） | 预筛（`_prefilter_reason`）+ 纯规则决策内核 | ⚠️ 部分 | 有廉价预筛与规则决策，但**没有模型 Assessment**；模糊事件只能按置信度阈值丢弃/展示 |
| 授权对象 | Mandate：不可变、scope/strength/Policy 版本/命中规则 | 五类后果授权 + `user_tool_grant` + 审批 + 规则引擎 + 内容审查 | ⚠️ 部分 | 授权是**账号级全局开关**，不是按工作项、带范围/有效期/策略版本的 Mandate；恢复前不复核 |
| 工作单元 | Ticket 状态机：open/ended/resume | `schedule_task_run` + `task_session` + `tool_confirmation` + `proactive_feed` | ⚠️ 部分 | 有四条局部记录，但**无统一工单状态机**；完成后不能凭同一授权被新消息续跑 |
| 执行隔离 | 一工单一 Session 一目录，prepare 命令 | Agent 执行器 + 沙箱 + 设备目标 | ⚠️ 部分 | 有执行目标/沙箱，但无按工单隔离的会话/目录；无 worker 槽位与人类优先槽 |
| 订阅（上下文≠授权） | Subscription 只扇出上下文 | 无 | ❌ 缺口 | 现在上下文注入与权限各自独立，但没有显式的「订阅只给上下文」模型；接 IM/群聊时风险高 |
| 策略版本 | Policy version，变更传播、恢复前复核 | admin 工具治理 + 用户授权 | ❌ 缺口 | 规则变更立即生效，但无版本、无对在跑任务的变更通知/恢复前复核 |
| 持久副作用 | Effects/Outbox：幂等、保序、退避、重启恢复 | Celery + DB + 局部重试 | ❌ 缺口 | 对外发送/发布/支付无统一 outbox；重试或重启可能重复副作用；无按会话保序 |
| 重启恢复 | Assignment 带恢复提示自动重启；未读消息回流 Eval | checkpoint（默认关）+ 一次安全续跑 + 手动「继续处理」 | ⚠️ 部分 | 无后台扫描自动续跑；进程重启后长任务会停在半路 |
| 上下文分层 | Inline & Spill + Chain of Recall | ContextOrchestrator + 分段摘要 + 事实台账 + `context_artifact` + `read_artifact` | ✅ 已实现 | 我们的分层已落地；DeepSeek 的 Inline & Spill / Chain of Recall 部分仍停留在文章设计层 |
| 注意力预算 | 少说、一次一问、面板只列待人 | 三档 + L0–L3 投递 + 动态流 + 审批中心 | ⚠️ 部分 | 有分级/聚合/静默，但无「消息长度、一次一问」硬约束与注意力成本指标；动态流仍可能变抽屉 |
| 角色非对称 | Router 轻工具/轻模型，Worker 全工具/强模型 | Conductor 单次 LLM 无工具 + Agent 动态工具子集 + 模型档位 | ✅ 已实现 | 方向一致；可继续强化「路由器不直接执行」的运行时边界 |
| 安全边界 | 官方承认 wrapper/目录「不是安全边界」 | RBAC + 沙箱 + 审批 + 内容审查 | ✅ 更强 | 不应照搬其弱边界；保持现有强边界 |
| Prompt 版本 | 版本化覆盖、每次请求绑定 prompt revision | `prompt_template.version` + YAML seed + admin custom | ⚠️ 部分 | 有版本号与双源保护，但缺「每次会话用了哪个 prompt 版本」的可观测性 |

## 4. 关键发现：三个「看起来有、实际断链」

### 4.1 `autonomous → execute` 没有通用执行器

这是最值得注意的一处：

- `proactive_decision_service.py` 原先在 `autonomous` 档位、低风险、高置信时返回 `ACTION_EXECUTE`（「低风险且置信度高，先做后报」）。
- `proactive_feed_service.py` 的 `DELIVERY_LEVELS` 曾把 `execute` 映射为投递等级 2；当前已移除该映射，`ProactiveEventService._emit` 只负责发布动态，不执行动作。
- `proactive_action_service.py` 只实现了两个动作：`schedule_reenable` / `schedule_retry`；审批卡上的「去处理」只是打开会话，不是执行。

**结论**：当前「觉得该做就做」档位实际停在「提醒/确认」，没有走到「代劳」。这是与 Super-agent 的 Decision → Ticket → Assignment 链最直接的差距。

**2026-11-03 已止血**：在通用执行器接入前，`decide` 对 autonomous 低风险高置信统一返回 `ACTION_CONFIRM`（夜间仍降级为 feed），不再承诺系统不会执行的 `ACTION_EXECUTE`；`ACTION_EXECUTE` 常量与执行分支随计划中的 `ProactiveActionExecutor` 一起引入。补执行器前必须先有工单、Mandate 与幂等副作用队列，否则会变成「模型说要做，系统不知道谁去做、做没做、重复做怎么办」。

### 4.2 长任务断点续跑没有自动恢复

- `agent_entity.py:115`：`enable_checkpoint` 默认 `False`。
- `base_agent.resume()` 存在；`agent_task_executor.py` 的自动续跑只在「无工具调用、无可见输出」的纯推理失败时重放一次，避免副作用重复。
- 没有后台扫描器在进程重启后自动找回被中断的长任务；用户侧只有「继续处理」手动兜底。

**Impact**：跨小时/跨天的任务在 API/Celery 重启后会停在半路。Super-agent 的做法（Assignment 恢复提示 + 未读消息回流 Eval）可以作为参考，但落点应是现有 `task_session` / `schedule_task_run`，而不是新建一套执行器。

### 4.3 授权是账号级全局开关，不是工作项 Mandate

- 我们已有较强的授权体系：五类后果授权、`user_tool_grant`、管理员全局强制确认、规则引擎、独立内容审查、审计。
- 但授权粒度是「账号 × 工具/后果」，没有「本次任务 / 本会话」范围，也没有 `expires_at`、`policy_version`、`matched_rules`、`strength`。
- 规则变更（如管理员把某工具设为强制确认）立即生效，但不会通知正在跑的任务，也没有「恢复前复核」。

**Impact**：用户为了少弹窗可能开启全局授权；缺少「仅这次允许」的粒度；策略变更对在跑工作没有可解释的传播。Super-agent 的 Mandate 设计正好补这一层。

### 4.4 主动预算误伤「用户交代的结果 / 待决策动作」（2026-11-03 已修）

- `ProactiveEventService._prefilter_reason` 与 `ProactiveDecisionService.decide` 原先先扣「每日唤醒/主动提醒预算」，再判断 `is_result` / `requires_action`；预算用尽后，用户交代的定时任务结果、资金/删除/外发类待决策动作也会被静默成影子记录。
- `_remaining_budget` 原先统计当天所有 feed 行（含 `shadow`），且按服务器 UTC 日重置；用户时区不同会出现「早上 8 点才重置」的偏差。
- **修复**：结果与待决策动作不受主动预算限制；预算只统计非 shadow、非 result、非 requires_action 的主动机会；日界改按用户时区；并给 `payload` 补 `is_result` / `requires_action` 稳定字段。测试见 `test_proactive_decision_service.py` / `test_proactive_event_service.py`。

## 5. 值得吸收的 6 条（按优先级）

### P0：先补安全与可恢复底座

1. **统一 WorkItem（工单）投影，不新建平行机制**
   - 把 `schedule_task_run`、`task_session`、`tool_confirmation`、`proactive_feed` 收敛为同一张「工作项」视图/状态机：`queued / running / waiting_person / review / blocked / failed / done`。
   - 关联 `conversation_id`、`mandate_id`、`assignment`、`artifact`；先做投影与状态机，不重写执行器。
   - 入口：定时任务运行、长任务 detach、审批、主动动态。

2. **Mandate-lite（按工作项授权）**
   - 审批确认时记录 `scope`（本任务/本会话/本工具）、`expires_at`、`policy_version`、`matched_rules`、`strength`（explicit/inferred）。
   - 恢复/续跑前复核；授权策略变更时给受影响的工作项发通知。
   - 不改变现有五类后果授权，只在其上加「范围」层，避免新建第二套授权机制。

3. **统一 Outbox/Effects**
   - 对外发送、发布、支付、设备写操作走统一持久队列：`idempotency_key`、状态、同一工作项/会话保序、指数退避、重启恢复、失败可解释。
   - 这是防「重试导致重复发送/重复扣费」的底层保险，也是 `autonomous execute` 的前置条件。

### P1：补感知与判断

4. **Source Registry（事件源插件化）**
   - 先把现有 7 类内部事件收敛为 SourceKind 风格注册：`kind`、`schema`、读取位点、去重 key、Thread 映射、Channel。
   - 外部事件（邮件/日历/IM）后置；不要为每个事件再写一个 `check_*` 方法。

5. **Eval Assessment（两段式判断）**
   - 规则预筛后，对「模棱两可」的候选用小模型评估；输出 `accept / ignore / unavailable` + reason code；`observe` 模式只记录「本来会做什么」。
   - 复用 `public_ai_feature_config` 绑定小模型，不新增硬编码模型。

6. **注意力预算**
   - 给主动消息加「必须行动 / 可用结果」判据、长度上限、一次一问；面板按「待人处理」排序；记录每条主动消息的注意力成本与用户反馈。

### P2：体验与治理

7. **角色非对称再强化**：Conductor 保持无执行工具、轻模型；Worker 才拿全工具/强模型；把这条写成运行时约束，而不是 prompt 约定。
8. **Prompt 版本绑定可观测**：每次会话记录使用的 `prompt_template.version`，便于回溯「同一问题为什么这次答得不一样」。
9. **工单隔离 workspace**：对会改文件/代码的工作项，复用沙箱/本机工作区做 per-ticket 目录；不要共用用户主目录。

## 6. 不建议照搬的部分

- **不把 dsh/Cordis 作为底座，不重写 LangGraph**：我们的多租户、账号、计费、RBAC、应用、知识库、媒体能力才是平台底座；dsh 没有这些。
- **不做 npm 任意插件加载**：供应链与代码执行风险不可接受；我们的形态更适合「内置 provider 注册 + 数据库启用的工具/技能 + 受控 MCP/OpenAPI」。
- **不采用其弱安全边界**：Super-agent 的 Worker 以操作者 OS 用户运行、不逐条审批，官方也承认「wrapper 与目录只是默认值，不是安全边界」；我们已有 RBAC/沙箱/审批/内容审查，应保持更强。
- **不引入「一个 GitHub 仓库 + 团队编码」的窄场景假设**：我们的场景是个人助理 + B 端多租户，不能把团队编码的工作流当成通用模型。
- **不为借鉴而新建第二套编排/事件系统**：必须收敛到现有 Conductor / Execution / Proactive 链路，否则就是「补丁组成的轮胎」。

## 7. 结论

- **是否已实现**：没有实现这套框架；能力上「局部已对齐、组织层缺位」。
- **最值得学的一句话**：**把主动性当成一个可授权、可恢复、可审计的工单系统，而不是再加一个更聪明的 agent。**
- **建议的下一步**：先做 P0 的三件事（WorkItem 投影、Mandate-lite、Outbox）。它们互相支撑，且都能复用现有表/服务，不需要换底座。

## 8. 来源

一手来源：

- <https://github.com/deepseek-ai/dsh-superagent-prototype>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/README.md>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/000-philosophy.md>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/001-domain.md>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/002-authorization.md>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/003-execution.md>
- <https://github.com/deepseek-ai/dsh-superagent-prototype/blob/main/docs/007-architecture.md>
- <https://github.com/deepseek-ai/deepseek-harness>
- <https://www.deepseek.com/en/harness/>

本项目内部证据：

- [`docs/archive/research-completed/deepseek-harness.md`](../archive/research-completed/deepseek-harness.md)（2026-08-14 Harness 调研，结论：不迁移核心）
- [`docs/prd/proactive-agent-ecosystem.md`](../prd/proactive-agent-ecosystem.md)（主动式五层能力栈与落地状态）
- `api/internal/service/proactive_decision_service.py`
- `api/internal/service/proactive_feed_service.py`
- `api/internal/service/proactive_event_service.py`
- `api/internal/service/proactive_action_service.py`
- `api/internal/service/action_review_service.py`
- `api/internal/service/action_content_reviewer.py`
- `api/internal/service/schedule_execution_service.py`
- `api/internal/service/task_session_service.py`
- `api/internal/service/agent_task_executor.py`
- `api/internal/core/agent/entities/agent_entity.py`
- `api/internal/core/agent/meta_tools/read_artifact.py`
