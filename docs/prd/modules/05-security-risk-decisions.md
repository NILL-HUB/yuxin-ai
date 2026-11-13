# 安全要求、风险应对与决策记录

> 本文档为主架构文档的子模块，包含安全要求、关键风险与应对、Feature Flag 与回滚策略、成功指标、已确认决策与后续讨论点和总结的完整内容。
>
> **主文档**: [architecture-design.md](../architecture-design.md)
> **相关模块**: [04-social-creator.md](./04-social-creator.md)

---

## 审批（工具确认）机制速查

**只有高风险/中风险工具会进入审批审查，最终是否弹卡由「后果授权 + 硬红线」决定**，清单在
`internal/core/agent/entities/tool_policy_entity.py`（代码常量，admin 不可改）。高风险为
`send_email` / `send_sms` / `execute_sql` / `deploy_application` / `delete_resource` /
`modify_billing` / `transfer_funds` / `os_workspace_scope` / `os_system_control` /
`os_disk_cleanup` / `platform_publish` / `purge_recycle_bin_item` / `account_change_email` /
`account_change_password` / `memory_remove`；中风险为 `browser_action` / `computer_action` / `execute_code` /
`os_app_mover` / `os_disk_defrag`。危险工具（`drop_table`/`format_disk`/`execute_shell`）永不放行。
其余工具（搜索、知识库、文件中心、文档导出、图片/视频、定时任务、账号主题/资料…）**从不弹卡**。

> **身份字段不可由模型覆盖（2026-11-03）**：`requester` / `session_id` / `conversation_turn` 等
> 账号与会话标识必须由平台运行时注入；工具 payload 优先取 `self.*`，模型传入的同名参数只作为
> 无注入时的兜底。否则模型填 `requester="user"` 会触发 `account_id='user'::UUID` 的 DataError，
> 让整个数据库事务进入 aborted 状态（后续文件/记忆/开关查询全崩）。worker 与
> `SessionScopeService` 对非法账号标识一律 fail-closed（按无授权处理）。

- **审查 ≠ 弹卡（2026-10-31 收敛）**：高风险/中风险只表示“要经过 ActionReviewService”，
  不是“必须确认”。用户已授权对应后果（默认读取/本机写入开启，对外发送/花钱/删除关闭）时，
  审查直接放行；只有以下硬红线或未授权后果才弹卡：
  - 危险工具 / `always_confirm`（目录授权、系统写、软件搬家、发布、彻底删除、改邮箱/密码）；
  - 资金；不可逆删除；后果无法判定（fail-closed）；
  - 用户未授权该后果；管理员在工具治理里显式 `require_confirmation=true`。
  - **不再因为“管理员没配置免确认策略”而默认弹卡**（历史规则 7 的根因）。
- **授权粒度**：登记为 `工具名@当轮task_id`——同一轮内同一工具只问一次，**新消息（新一轮）重新问**
  （防止上一轮授权被新指令复用）；`always_confirm` 工具每次必问（「批准目录 A ≠ 批准目录 B」）。
  `computer_action` / 磁盘类工具的纯观察动作（截图/列窗口/scan/list）免问。
- **免确认（智能审批）**：管理员在「工具治理」把某工具标为 `require_confirmation=false` 后，
  即使该工具属于高风险/中风险也直接放行；查询按 **tool_name / tool_id 双列**匹配（策略行
  tool_name 存显示名、tool_id 存工具代码），危险容器命令（`--privileged`、宿主网络/挂载根目录等）
  即使标了免确认也**仍拦截**。未配置策略时不再反向要求确认，按上面的后果授权执行。
- **用户级工具授权（以后不再询问）**：审批中心和对话确认卡都支持勾选；授权后同类工具直接执行。
  对外发送仍会继续走独立内容审查（工具级授权不能跳过内容风险检查）；资金、凭据变更、
  不可逆删除、管理员强制确认的工具不显示该选项。
- **等待与挂起**：默认阻塞等待 600s；`approval_suspend_resume` 开启时等待窗口收窄为 30s，
  未决即登记挂起结束本轮（释放资源），用户确认后经「复活轨道」以预授权续跑（不重放已完成工具）。
- **留存**：待决有效期 7 天（超时只取消、**绝不自动继续**）；已决议记录展示留存 30 天，
  超期由兜底扫描（`scan_stale_confirmations`，beat 每小时）物理清理；决议留痕在审计表。

## 隐私密码、记忆锁与机密记忆加密（2026-10-21）

- **隐私密码**：`account_setting` 表保存 6 位数字 PIN 的 PBKDF2 哈希（与登录密码同一
  `pkg.password` 实现，不新建哈希体系）；连续错误 5 次锁定 5 分钟。它与登录密码相互独立，
  OAuth 用户也可设置。
- **解锁令牌**：`POST /account/privacy/verify` 校验后签发 10 分钟 Redis 令牌；`memory` scope
  同时覆盖 `secret_reveal`（进入记忆页即本人验证，不必为每条展开重复输入）。记忆图谱/详情/
  编辑/删除/巩固/摘要/技能接口在设置 PIN 后必须带 `X-Privacy-Token`，否则 403
  `privacy_locked`；未设置 PIN 的存量用户不拦截。
- **机密记忆静态加密（当前落点：小钰主动写入）**：`memory_type in {secret, confidential}`
  或正文命中敏感正则时，`content` 存 Fernet 密文（复用 `tool_credential_encryptor`），
  `content_preview` 存打码预览；图谱/列表只返回预览，详情/召回在授权后解密。向量仍用
  明文计算（否则无法召回），但向量本身不可逆。**系统自动写入路径本期仍为原文 +
  `sensitivity` 元数据**，未纳入加密范围。
- **会话打码**：前端 `utils/sensitive-text.ts` 对用户/助手消息统一打码（邮箱/手机号/身份证/
  银行卡/密码/验证码/密钥），「查看明文」通过 `PrivacyPinDialog` 验证 `secret_reveal` 后才
  展开当前条；历史接口仍返回原文，属于**展示层隐私**，不替代服务端记忆锁。
- **工具入参脱敏**：`internal/security/tool_input_redaction.py` 是确认记录、实时工具卡与审计
  载荷的统一脱敏入口；账号工具只作用于当前账号，改邮箱/密码每次必确认。

## 20. 安全要求

### 20.1 权限边界

- 普通用户不可访问配置中心。
- 普通用户不可创建 Agent。
- 普通用户不可直接调用敏感工具。
- 普通用户不可查看路由日志。
- 用户面会话列表（`/conversations/recent`、会话搜索等）只允许 `created_by == 当前账号`：公开应用预览会话（`invoke_from=service_api`）归**应用所有者**，OpenAPI/微信终端用户会话归 `end_user`，均不得跨账号混入。
- 凭证/密钥展示一律使用**固定掩码 `******`**（`tool_credential_encryptor.mask_value`），不得按原文长度生成 `*`（泄露长度、撑高管理页）；保存时 `******` 视为未修改，不得当真实值加密入库。
- Agent 不可绕过 ToolPolicy 调用工具。
- 前端状态不能作为安全依据。

### 20.2 Prompt 注入防护

必须覆盖：

- 要求忽略规则。
- 要求调用敏感工具。
- 要求导出内部数据。
- 要求显示隐藏 Prompt。
- 要求绕过模型和工具策略。

### 20.3 高风险工具策略

高风险工具默认：

- 不进入普通用户候选。
- 不自动执行。
- 需要管理员授权。
- 必要时需要二次确认。

**实现锚点（与上述要求一致，已真实落地）**：

- 高风险/中风险/危险工具登记表：`api/internal/core/agent/entities/tool_policy_entity.py` 的 `ToolPolicy`。`_DEFAULT_HIGH_RISK_TOOL_NAMES` 含 `send_email` / `send_sms` / `execute_sql` / `deploy_application` / `delete_resource` / `modify_billing` / `transfer_funds` / `os_workspace_scope` / `os_system_control` / `os_disk_cleanup` / `platform_publish` / `purge_recycle_bin_item` / `account_change_email` / `account_change_password`（`run_os_task` 已随 Codex 链路清理删除；`os_file_task` 因写前快照+回收站兜底移出名单）；`_DEFAULT_MEDIUM_RISK_TOOL_NAMES` 含 `browser_action` / `computer_action` / `execute_code` / `os_app_mover` / `os_disk_defrag`（进入审查；除 `os_app_mover` 的 move/rollback 属
always confirm 外，其余在用户已授权本机写入时自动放行；关闭授权或管理员强制确认时才弹 medium 卡）；`_DEFAULT_DANGEROUS_TOOL_NAMES` 含 `drop_table` / `format_disk` / `execute_shell`（危险工具始终拒绝，名单经 `_normalize_tool_name` 规范化后匹配，注入改写无法绕过）。
- 确认记录模型与读写：`api/internal/model/tool_confirmation.py`（`ToolConfirmation`，pending/confirmed/cancelled 状态）+ `ToolConfirmationService`（`api/internal/service/tool_confirmation_service.py`）落库确认记录并联动 `ToolInvocationAuditService` 审计。
- 确认阻塞机制：`function_call_agent.py` 的 `_create_tool_confirmation` 创建 pending 确认，`_wait_for_confirmation` 挂起等待用户确认卡片选择，超时按安全默认取消；未确认前不执行，确认机制创建失败时阻止执行。
- Prompt 注入检测：`api/internal/security/prompt_injection_detector.py`（`PromptInjectionDetector`，含系统指令覆写/角色扮演/分隔符绕过/编码绕过/越狱等模式），由 `ToolInvokerService._security_error` 在调用前检测，高严重度注入返回 `prompt_injection_detected` 拒绝执行。
- 管理端 RBAC 边界：见 `docs/rbac.md` 与 `api/internal/core/rbac.py`（`PERMISSION_CATALOG` / `DEFAULT_ROLES`），所有 `/admin/*` 请求经 RBAC 门禁，未登记路径默认拒绝（fail closed）。



## 21. 关键风险与应对

| 风险 | 描述 | 应对 |
| --- | --- | --- |
| 成本失控 | 多 Agent、强模型、工具调用叠加 | CostPolicy、预算、调用上限、快速路径 |
| 路由不稳 | Agent/工具元数据不足 | 结构化元数据、评分、人工调优 |
| 工具误用 | Agent 选错工具或参数错误 | ToolPolicy、schema 校验、风险等级 |
| 安全越权 | Prompt 注入或工具权限绕过 | 后端权限、策略过滤、审计 |
| 响应变慢 | 调度链路过长 | direct_answer 快速路径、异步执行、流式反馈 |
| 结果冲突 | 多 Agent 输出不一致 | ResultSynthesizer、置信度、来源记录 |
| 过度设计 | 一次性做全平台 | 分阶段上线，保留兼容路径 |
| 破坏现有功能 | 改动 AssistantAgentService 影响旧链路 | Feature Flag、回归测试、fallback 到旧流程 |

### 21.1 资源删除与回收站统一策略（跨模块，2026-09-30）

**单一入口**：所有资源删除统一经 `RecycleBinService.delete_resource()`（`api/internal/service/recycle_bin_service.py`），
按类型分派到 `recycle_bin_handlers.py` 的「快照 / 物理删除 / 恢复 / 到期销毁」四件套；
到期由 celery `internal.task.recycle_bin_tasks.run_recycle_bin_expiration`（每小时，见 `config/config.py` 的 `recycle-bin-expiration`）扫描 `expire_at` 执行销毁，成功后标记 `expired`，失败保持 `pending` 待重试。

**销毁与记录清理成对执行（2026-10-27 修复）**：定时任务调用 `purge_and_cleanup_expired`（而非只调 `purge_expired`），在销毁后同步删除 `expired` 记录行；单轮最多处理 `PURGE_BATCH_LIMIT = 200` 条（按 `expire_at` 最早优先），避免一次加载全部到期快照。此前任务只销毁不删行，`expired` 行与其 JSONB 快照只能在用户/管理员点「一键清理」时删除，长期无人操作会让回收站表无界增长。

**列表不加载完整快照（2026-10-27 修复）**：`list_items` / `list_user_items` 对 `snapshot` 做 `defer`，`device_info` 按 JSONB 路径单独读取；序列化层不再读 `data.snapshot`。大知识库快照含全部分段文本，随列表加载会造成明显内存与延迟尖刺。详情/恢复仍按需读取完整快照。

**恢复后重建向量（2026-10-27 修复）**：知识库/文档/系统提示词入站时向量已从维度分表移除；恢复成功后由 `reindex_restored_document_vectors_task` 按**已恢复的分段内容**重新 embedding（不重新解析文件），带帧分段同时重建视觉向量。派发失败只记 warning，不影响恢复本身；任务未执行前恢复内容仍可经全文分支命中。

**条目体积与账号级回收站上限（2026-10-28）**：`recycle_bin.size_bytes` 记录留存期占用的云端字节（主文件 + 帧，排除 `desktop_local`），删除时由 `_snapshot_cloud_bytes` 计算；列表/概览/用量汇总（`cloud.recycle_bytes`）直接读取，不再扫快照。账号回收站上限配置在 `global_control_config.configs.recycle_bin`（默认总配额 20%、封顶 20GiB、下限 1GiB，可关闭自动清理）：超限时按 `expire_at` 最旧优先彻底销毁旧条目为新删除腾空间（单次最多 20 条）；单条自身超过上限时仍走「入站 → 立即 purge」，保证底层对象与配额一并释放，并在删除响应返回 `oversize_purged=true`。自动清理写 `audit_log`（`recycle_auto_purge` / `recycle_oversize_purge`）；销毁失败保持 pending 待重试。每小时维护任务 `run_recycle_bin_expiration` 在到期销毁后调用 `enforce_account_caps`，按占用降序继续收敛超限账号（每账号单轮最多 20 条、单轮最多 50 个账号）。账号删除（`account`）不参与该上限。详见 `06-file-storage.md` 与 `docs/api/storage-api.md`。

**资源类型（15 种，`RESOURCE_TYPES`）**：`knowledge_base` / `system_prompt` / `app` / `workflow` / `skill` / `mcp` / `api_tool` /
`knowledge_document` / `upload_file` / `os_file` / `schedule_task` / `external_data_source` / `conversation` /
`memory` / `account`。其中 `account` 为 **admin 专属**（`ADMIN_ONLY_RESOURCE_TYPES`，user/agent 来源被 `ValidateErrorException` 拒绝），
其余用户可见类型（`USER_VISIBLE_RESOURCE_TYPES`）入用户回收站。

**留存期策略（2026-09-30 反转，此前为「人工 30 / agent 7」）**：

| 删除来源 | 留存期 | 说明 |
|---|---|---|
| 人工手动删除（`admin` / `user`） | **7 天**（前端可选 7/30/90/180） | `DEFAULT_RETENTION_DAYS = 7` |
| Agent 代删（`agent` / `admin_agent`） | **30 天**（`agent` 固定；`admin_agent` 可配但默认 30） | `AGENT_RETENTION_DAYS = 30` |

删除点位分类（2026-09-30 全量盘点）：

- **已入站**：知识库/文档（用户与系统）、上传文件（存储迁移）、本机文件（agent 代删，`record_os_file_deletion`）、会话、
  记忆（`memory_governor`）、定时任务（含单次任务执行后自动归档）、外部数据源、应用/工作流/技能/MCP/API 工具/系统提示词（admin 侧）——22 个调用点。
- **账号（本次新增入站）**：`AdminCustomerUserService.delete_customer_user`。
- **合理硬删（不入站）**：回收站自身物理删除实现、随父资源级联的子表（会话变量/角色权限/套餐权益等）、
  admin 系统配置项（模型池/密钥/档位/子池/治理策略/Agent 池）、记忆 purge 清尾、`cleanup_expired_records`。

**账号（`account`）三段生命周期**——与其他资源「入站即物理删原表」不同：

1. **入站 = 锁定**（`physical_delete_account`）：`account.status = 'recycled'` + 批量吊销全部未撤销会话（`account_session.revoked_at`）；
   **不删任何行、不清任何数据与资产**。登录闸门 `AccountService._ensure_account_enabled` 拦截 `recycled`
   （与历史 `deleted` 同等拒绝，覆盖密码/验证码/OAuth 全部登录路径），用户**当即无法登录**；
   锁定期定时任务派发被排除（`ScheduleTaskService.scan_due_tasks` 过滤 `deleted` / `recycled` 归属账号——
   不改任务 `enabled`，恢复后自动重新纳入，无需还原标记）。
   admin 用户列表 `list_customer_users` 默认同时排除 `deleted` / `recycled`（可按 status 显式查询）。
2. **恢复**（`restore_account`）：把 `status` 回写快照值（资产未曾清理，无需重建；密码字段在快照内，恢复后可正常登录）。
   入口仅回收站 `restore_item`；`enable_customer_user` / `disable_customer_user` 显式拒绝 `recycled`，
   避免「已启用但仍会被到期销毁」的语义错位。
3. **到期销毁 = 全量清空**（`purge_account`）：
   - **资产**：知识库（含文档/分段/向量/上传文件记录 + 底层存储对象与配额释放）、孤立上传文件、应用、工作流、
     会话（含消息/思考/变量）、记忆（PG `user_memory` + Neo4j `MemoryNode/Episode/Entity/SemanticMemory/Community`、
     独占 Skill、画像节点）、定时任务（含运行记录）、外部数据源、自建 `api_tool` / `mcp`；
   - **附属数据**：`account_oauth` / `account_session` / `account_storage_usage` / `api_key` / `desktop_device` /
     `file_center_entry` / 知识库与文档标签 / `routing_log` / 工作流结果与运行 / 分销（referral_code、
     distribution_relation、balance_account/transaction、withdrawal_request）/ 计费（purchase_order、return_request、
     auto_renewal、membership、credit_account/transaction、billing_reconciliation）/ `tool_confirmation` /
     `video_visual_embedding` / `tag`+`app_tag`+`workflow_tag`；
   - **缓存**：Redis 主体键（`memory:digest:v2:` / `skill:*` / `nudge:*`，经 `MemoryGovernor._clear_all_user_cache`；digest 键含输出格式版本，由 `build_digest_cache_key` 单一构造）；
   - 最后**物理删除 `account` 行**（先将 `admin_user.account_id` / `audit_log.account_id` 置空以断开外键）——**不留孤儿**。
   - **审计例外**：`audit_log` 按合规留痕保留，仅断开与账号的引用（`tool_invocation_audit` 死表已于 2026-10-24 删除）。

**历史 `deleted` 状态**：旧注销路径（不可逆 `status='deleted'`）保留兼容——登录拦截与既有数据不动，
后台列表仍可按 `status=deleted` 查询。新删除一律走 `recycled`。
`AdminCustomerUserService._cleanup_user_runtime_data` 已随本改造删除（PG/Neo4j/Redis 清理职责整体移交 `purge_account`，
清理时点从「删除即清」改为「到期销毁才清」）。

**接口锚点**：admin 删除用户 `POST /admin/users/<account_id>/delete`（可选 `retention_days`，默认 7 天，
`admin_routes_7.py`）；回收站恢复 `RecycleBinService.restore_item`（admin 侧）/ `restore_user_item`（用户侧）。

## 22. Feature Flag 与回滚策略

每个阶段都必须通过开关控制。

### 22.1 编排 Feature Flag

真实开关以代码实现为准，编排域开关统一持久化在 `orchestration_feature_flag` 表，单一事实源见 `api/internal/entity/orchestration_feature_flag_entity.py` 的 `ORCHESTRATION_FEATURE_FLAG_CODES`（8 个编排开关）与 `get_default_orchestration_feature_flags()`（含各开关默认值、风险等级、回退行为）。**2026-10-29 起 Conductor 是唯一决策引擎**，旧规则链路及其 5 个专属开关（`ENABLE_CONDUCTOR` / `ENABLE_AGENT_METADATA_ROUTING` / `ENABLE_COST_MODEL_ROUTING` / `ENABLE_MODEL_ASSIGNMENT_POLICY` / `ENABLE_RESULT_SYNTHESIZER`）已由迁移 `a8f3c2d1b7e9` 删除；`ENABLE_AUTO_DEEP_THINKING` 由迁移 `ce25023b57e8` 删除（推理强度统一由 `reasoning_effort` 决策）。核心编排开关：

| 开关 | 作用 |
| --- | --- |
| ENABLE_ORCHESTRATOR | 编排总开关：关闭后所有对话直接回答，不进入 Agent/工具/多 Agent/进化 App 复用 |
| ENABLE_TOOL_POOL_RETRIEVAL | 工具挂载总开关：关闭后所有 Agent 不挂载任何工具 |
| ENABLE_MULTI_AGENT_EXECUTION | 是否允许指挥官规划多 Agent（作为 Conductor 规划输入，关闭时只规划单 Agent） |
| ENABLE_ROUTING_LOGS | 是否采集详细路由日志与离散事件（不影响任务片段/进化） |
| ENABLE_POOL_GOVERNANCE_OBSERVE_ONLY | 池治理阶段一：仅观测不阻断（默认开启） |
| ENABLE_POOL_GOVERNANCE_BLOCK_SENSITIVE | 池治理阶段二：阻断 sensitive/dangerous 工具（默认关闭） |
| ENABLE_POOL_GOVERNANCE_BLOCK_ALL | 池治理阶段三：全量治理过滤（默认关闭） |
| ENABLE_DISTRIBUTION | 分销系统开关（默认关闭；开启=注册邀请码必填+佣金结算） |

### 22.2 业务开关（AUTH_*，附加展示）

认证通道开关复用 `orchestration_feature_flag` 表存储，读取与组合校验逻辑见 `api/internal/service/auth_switch_service.py`（`AUTH_CODES` + `DEFAULTS`）。`OrchestrationFeatureFlagService.list_flags()` 会把 `AUTH_CODES` 中的开关一并附加到列表（代码见 `api/internal/service/orchestration_feature_flag_service.py`），因此后台「编排控制」列表中可见：

| 开关 | 作用 |
| --- | --- |
| AUTH_EMAIL_ENABLED | 邮箱登录注册通道（默认开启） |
| AUTH_PHONE_ENABLED | 手机号登录注册通道（默认关闭） |
| AUTH_LOGIN_CHALLENGE_ENABLED | 新 IP 登录二次验证（默认开启；需至少一个通道开启） |

回滚原则：

```text
任意阶段异常 -> 关闭对应开关 -> 回退到旧 Assistant Agent 流程
```



## 23. 成功指标

### 23.1 产品指标

- 用户首页任务完成率提升。
- 普通用户进入配置页面次数下降。
- 用户追问修正率下降。
- 用户满意度提升。

### 23.2 成本指标

- 强力档模型调用占比可控。
- 简单任务经济档模型命中率提升。
- 单次请求平均成本下降或保持稳定。
- 超预算请求比例可控。

### 23.3 路由指标

- Agent 路由命中率。
- 工具检索命中率。
- fallback 率。
- 多 Agent 调用成功率。
- 工具调用成功率。

### 23.4 工程指标

- `/assistant-agent/chat` 回归测试通过。
- 配置中心回归通过。
- My AI 回归通过。
- 后台应用分配回归通过。
- 安全测试通过。



## 26. 已确认决策与后续讨论点

### 26.1 已确认决策

1. 普通用户不需要理解 public Agent、assigned Agent、MCP 或工具池，只需要在主入口提出问题。
2. Agent 和工具都采用“多个子池 + 动态跨池归集”架构，而不是一个大池里临时捞子集。
3. MCP 属于工具池维度；A2A 属于 Agent 协作维度，两者不是同一种特性。
4. 动态分配的核心是先识别任务涉及哪些子池，再从相关子池中召回 Agent 和工具。例如任务同时涉及 P 图和写代码时，应同时从 office / image 子池和 coding 子池召回 Agent，再通过 A2A 协作。
5. 系统级高风险工具，例如系统数据库增删改查、权限变更、计费 Key 管理，不对普通用户自动开放。
6. 普通用户可以开启 deep thinking，初期不设置固定预算上限，成本由会员、token 或积分体系承担。
7. `simple / medium / complex` 是调度规则，用于决定模型档位、执行模式、Agent 数量、工具数量、是否深度思考和计费方式。
8. 管理员需要能为每个 Agent 手动配置底座模型；后台需要统一模型池和 Key 池管理。
9. 多 Agent 结果需要由主入口统一汇总、整理、冲突处理后再展示给用户。
10. 路由日志只暴露给管理员；保留时长应可配置，若第一阶段配置复杂则默认保留一个月；当前暂不要求脱敏。
11. 成本统计在管理员后台按用户、Agent、工具、模型、Key 等维度拆分；用户侧统一聚合为积分 / token 扣费。
12. 动态工具改造应先设计通用 ToolPool 抽象，再用 MCP 作为第一类适配器试点，后续扩展 API、Builtin、知识库和 Workflow。
13. 高风险工具按系统归属隔离：涉及 钰见我 平台自身系统的工具普通用户不可触发；涉及用户自己系统、用户授权业务系统、沙箱或测试环境的高风险工具，可以在授权、作用域、审计和必要确认下触发。
14. 执行过程需要实时计费，前端持续展示已消耗积分 / token，用户可在成本过高时手动终止任务止损；系统只扣已实际发生的成本。
15. 子池分类第一阶段由管理员手动分配和打标签，不依赖自动分类。
16. Agent 和工具质量评分第一阶段先由管理员手动维护，后续再基于成功率、反馈、耗时和成本数据做自动或半自动评分。
17. 知识库分为系统级知识库和用户个人知识库：系统级知识库由管理员维护，用于提升 Agent 操作体验和系统基础能力；用户个人知识库进一步拆分为用户长期记忆库和用户资料内容库。
18. 高风险工具第一阶段不做复杂审批流，但必须做授权校验、风险说明、执行摘要和用户二次确认；用户可以选择执行或取消。
19. 用户侧实时计费第一阶段只展示当前已发生消耗，不展示预估最终成本。
20. 用户长期记忆支持从用户提问、回答反馈和稳定习惯中自动提取，由 `SalienceScorer` 评分后**自动写入**（Neo4j TKG + pgvector），并在图可视化中提供事后管理（编辑/删除/禁用）。**（已变更）**：原设计的"提取候选 → 询问用户是否保存"流程已废弃，候选表 `memory_candidate` 已由迁移 `s3d4e5f6a7b8` 删除；现有实现为自动写入 + 事后管理。
21. 用户资料内容库用于用户上传或授权接入的文档、图片、视频、音频等资料；现行 `KnowledgeBase` / `KnowledgeDocument` / `KnowledgeSegment` 可作为文档资料库基础，但需要扩展多媒体解析和作用域管理。（原表述中的 `Dataset` 模型已重构为 `KnowledgeBase`，见迁移 `x1a2b3c4d5e6`。）
22. **管理员不是用户**（迁移 `e0a1b2c3d4e5` 起彻底解耦）：`admin_user.account_id` 恒为 `NULL`，管理员账号不绑定普通 `Account`，管理员 JWT（`realm=admin`）访问用户端接口一律 403。知识库归属按**操作上下文 + 作用域**判定：用户端上下文写入 `owner_account_id`（个人知识库），管理端上下文写入 `owner_admin_user_id`（系统/租户/项目级知识库），两者互斥。管理员若要拥有个人知识库须走用户端注册账号。
23. 当前系统没有必须保留的旧数据，数据库模型可以按目标架构直接重构，不需要复杂历史数据迁移兼容。
24. ~~长期记忆候选第一阶段采用"三次高置信触发"策略~~ **（已废弃）**：随候选确认流程一并移除（`memory_candidate` 表已 drop），现由显著性评分直接决定是否写入。
25. ~~用户可在长期记忆确认弹窗中选择"后续自动保存不再提醒"或"永不保存和提醒"~~ **（已废弃）**：无确认弹窗；记忆写入自动化，用户可事后在记忆管理中删除/禁用。
26. 高风险工具必须使用统一确认 UI，所有工具共享同一套确认卡片、字段结构和执行 / 取消交互，不允许模型绕过确认 UI 直接调用。
27. 计费成本必须使用统一事件设计，至少包括 billing_started、billing_delta、billing_summary、billing_cancelled、billing_final；用户侧只展示当前已发生消耗。
28. 用户资料内容库需要支持外部数据源接入和同步，包括飞书、Notion、本地文件夹、GitHub 等来源；支持授权连接、手动同步与 Celery 定时自动同步，以及文本 / 结构化资料检索。凭证必须 Fernet 加密存储、API 返回脱敏。
29. 图片、视频、音频等媒体内容的深度解析后置；第一阶段不要求 OCR、ASR、视频抽帧、视觉理解、音视频转写等能力完成入库。
30. 前端新增页面、按钮、导航、提示语、表单字段、空状态、错误提示和管理后台文案必须遵循现有 i18n 规范：组件中只能引用 `ui/src/shared/i18n/messages/*` 中的语义化 key，不允许直接硬编码中文或英文；修改业务命名时必须同步 zh-CN 与 en-US 字典，并优先保留原 key 做兼容映射，避免旧入口残留或多语言缺 key。i18n 字典已按板块拆分：`messages/<locale>/*.ts`（admin 内再按子模块拆为 `messages/<locale>/admin/*.ts`），zh-CN 与 en-US 目录结构必须镜像；新增文案须同步修改两个语言对应板块文件，并由 `ui/src/shared/i18n/__tests__/parity.spec.ts` 校验 zh/en 键集合一致。
31. 用户共创分身（Persona App）复用现有 App 模型，通过 `creator_account_id` + `is_user_created` + `fuel_price` + `quality_score` 等扩展字段区分系统资源与用户创作，不新建独立表。
32. 创作门槛分层：L0 模板填充式是第一阶段主力路径（目标 80% 创作者），必须做到 5 分钟内完成创作并提交；L1 对话式/L2 可视化编排/L3 代码级为后续演进。
33. 质量筛选以数据驱动为主、人工审核为辅：自动合规审核覆盖 100% 发布，质量分决定曝光等级联动，人工审核只覆盖高曝光（boosted）和被举报内容，预计人工审核量 < 5%。
34. 分身调用计费：创作者在平台指导区间内定价，平台第一阶段抽成 20%，创作者获得 80%；防刷机制包括创作者自调不计收益、新账号调用不计收益、短时重复去重、异常互调检测。
35. 用户创作入口独立为创作工作室 `/studio`，与配置中心 `/space/*` 完全分离，不共享路由和组件。**（愿景设计，未实现）**：当前前端仅有 `ui/src/user/views/studio/StudioPlaceholderView.vue` 占位页（仅展示提示并引导跳转 `/store/public-apps`），尚未实现真正的创作工作室；与 04-social-creator.md 的共创分身体系同属远期路线（见 execution-roadmap.md P3 远期清单）。
36. 分身发布后进入 `user_persona` Agent 子池，参与动态归集；池治理对分身有只读展示权，`exposure_level` 由资源运营管理，`risk_level` 由池治理管理，两者独立。
37. 脑启发记忆系统（第 16 章）作为第 11.3.1 节"用户长期记忆库"的引擎层：**交互层已由"候选→确认→保存"改为自动写入 + 事后管理**（旧确认流程与候选表已删除），第 16 章定义引擎层（评分→写入→巩固→检索）。
38. 记忆系统引入 Neo4j（TKG）+ PostgreSQL pgvector（向量）+ Celery（定时巩固），与现有 PostgreSQL + Redis 共存，不替换现有知识库存储；冷存储归档默认经系统统一存储后端（local/cos/oss）落盘；管理员可在 `/admin/storage`
的 cos configs 中配置独立冷桶（`cold_bucket` 等）以降低成本，未配置时回退统一后端。
39. System 1/System 2 双系统对应 Orchestrator 的快速路径/复杂路径：System 1 通过 Digest 注入（<200ms），System 2 触发 TKG 图检索+漏斗压缩。
40. 巩固引擎在非交互时段离线运行（6h 周期），执行冲突检测+权重衰减+冗余合并+技能涌现，不阻塞用户交互。
41. 技能从行为数据中涌现（频率≥3 且成功率≥0.7），通过 Digest 注入 Agent 上下文，不直接成为 Agent 池成员。

### 26.2 设计决策与未解决问题

已确认设计决策：

1. **知识库命名策略**：知识资源模型统一为 `KnowledgeBase` / `KnowledgeDocument` / `KnowledgeSegment`（`Dataset` 命名已弃用，见迁移 `x1a2b3c4d5e6`），并已落地知识归属字段（`knowledge_scope`、`owner_account_id`、`owner_admin_user_id`、`target_tenant_id`、`target_project_id`）。
2. **用户长期记忆生效范围**：全局作用域，匹配当前系统用户级粒度。
3. **自动保存确认策略**：用户选择“后续自动保存长期记忆”后直接保存，不需要二次确认；仅在首次推荐用户开启自动保存时说明作用范围和影响。
4. **系统知识库状态管理**：只做简单 CRUD，不需要发布 / 草稿 / 下线状态，简化实现。
5. **外部数据源试点范围**：第一阶段优先支持飞书和本地文件夹，技术债清理阶段已补全 Notion / GitHub 真实连接器，当前共支持四种真实连接器。
6. **高风险确认 UI 复用**：确认 UI 做成全局通用组件，支持工具执行、外部消息发送、发布操作等所有高风险操作复用。

### 知识库收敛说明（已落地）

- 知识资源统一以 `KnowledgeBase` 为入口（`Dataset` 命名已弃用，迁移 `x1a2b3c4d5e6` 已将 `AppConfig.datasets` 重命名为 `knowledge_base_ids`）
- `KnowledgeDocument` / `KnowledgeSegment` 归属 `KnowledgeBase` 管理
- 系统级与用户级知识库共用同一套模型，通过 `knowledge_scope` 等归属字段区分
- user_memory 不并入知识库后台链路

没有阻塞性未解决问题，可以开始 Phase 10 实现。



## 27. 总结

本 PRD 建议将 钰见我 的演进方向定义为"面向钰字辈合伙人的线上生态赋能系统"（早期技术底座表述为"通用 Agent 调度平台"，见 [architecture-design.md §1](../architecture-design.md)）。系统不应推倒重来，而应复用现有 Assistant Agent、PublicAgentA2AService、McpProvider、AppConfig、SSE、Dataset / Document / Segment 等基础能力，在其上逐步增加 Orchestrator、多 Agent 子池、多工具子池、系统级知识库、用户长期记忆库、用户资料内容库、脑启发记忆引擎（时序知识图谱+巩固引擎+技能涌现）、模型池、Key 池、实时计费、Cost Policy、Execution Coordinator、Result Synthesizer 和 Routing Observability。

当前路径已经完成：

```text
调度骨架 -> Agent 元数据和子池标签 -> 工具治理 -> 动态工具检索 -> 成本路由 -> 多 Agent 编排 -> 结果汇总 -> 可观测性 -> 发布回滚 -> 质量反馈闭环 -> 知识库分层与长期记忆 -> 高风险工具统一确认 -> 用户侧实时计费与任务终止 -> 外部数据源同步 -> 调优建议采纳与策略变更 -> 架构审计技术债清理
```

后续推荐路径调整为：

```text
脑启发记忆系统基础设施（Neo4j+pgvector+Celery）-> SalienceScorer+LedgerWriter 写入路径 -> MemoryRetriever+Digest 读取路径 -> 巩固引擎+技能涌现 -> Policy 完善 -> 多媒体资料深度解析 -> 企业级租户 / 团队 / 项目权限矩阵 -> 跨子池 A2A 多 Agent 协作增强
```

社区与创作者经济支线（与主路径并行推进）：

```text
用户共创分身 L0 模板创作 -> 自动合规审核 + 质量分基础版 -> 积分计费与创作者收益 -> 资源运营板块升级（分身审核+创作者管理） -> L1 对话式创作 -> 创作者等级体系 -> 分身版本管理与 A/B 测试
```

这样可以在已有调度平台控制面之上，继续补齐长期上下文、安全执行和用户成本控制能力，让系统从"会调度"进一步演进为"可长期理解用户、可安全执行任务、可持续运营优化"的 Agent 平台；同时通过用户共创分身与创作者经济，让平台从"工具"演进为有社区属性的"生态"。

---
