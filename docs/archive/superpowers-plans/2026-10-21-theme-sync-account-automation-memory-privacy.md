# 主题跨设备同步、小钰代改账号设置、记忆隐私锁与机密记忆加密（实施计划）

> 状态：**已落地（2026-10-21）**。Phase 0–4 与 diary 显示名已实现并验证；
> 「全部记忆」列表页签作为后续增强保留（当前所有分类已可通过图谱点击查看详情并操作）。
>
> 本计划基于当前代码与本地 Neo4j 实测数据编写；文中「现状」均为代码可验证事实，
> 「方案」为实施设计。已完成的小修复单独列在 Phase 0。
>
> **2026-10-21 追加**：admin 端主题已与用户端彻底拆分——独立 localStorage 键
> `yujianwo-admin-theme`、独立内存态、只在本机持久化；App 按当前 realm 应用对应主题；
> admin 侧边栏新增独立浅色/暗色切换按钮。用户端切换主题不再影响 admin 的 Arco 组件。

---

## 一、现状核对（为什么现在做不到）

### 1.1 主题：只存在浏览器本地，跨设备会重置

- 主题定义在 `ui/src/theme/index.ts`：
  - `ThemeId = 'barbie' | 'barbie-dark'`，默认 `barbie`（浅色）。
  - 持久化 key：`yujianwo-theme`，写入 `localStorage`。
  - `App.vue` 在启动时调用 `useTheme()`，把主题写到 `document.documentElement[data-theme]`
    和 `document.body[arco-theme]`。
- 入口：侧边栏 `ThemeSwitch.vue`、移动端「我的」`MobileMine.vue`、移动端新手引导
  `MobileOnboarding.vue`。
- 结论：
  - **同一浏览器、同一 origin、同一设备**：退出登录再登录，主题保持（登出不清
    `localStorage`）。
  - **换设备、换浏览器、清站点数据、桌面端重装/换 `DESKTOP_ENTRY_ORIGIN`**：主题
    回到默认浅色 `barbie`。
  - **原因**：服务端没有任何主题字段；`account` 表与 `/account` 响应都没有 theme。
  - 个人设置弹窗 `SettingModal.vue` 目前只有「基本资料 / 安全中心 / 账号绑定 /
    登录设备 / 语言设置」五个页签，没有主题设置。

### 1.2 小钰目前不能原生代改账号设置

- 账号设置的真实能力都在后端，且已经可用：
  - 改昵称：`POST /account/name` → `AccountService.update_account`
  - 改头像：`POST /account/avatar`
  - 换邮箱：`POST /account/email/send-code` + `POST /account/email`
  - 改登录密码：`POST /account/password` → `AccountService.change_password`
  - 对应前端：`ui/src/views/layouts/components/SettingModal.vue`
- 小钰（`AssistantAgentService` 挂载的 builtin 工具）**没有**任何账号设置类工具；
  现有 `os_system_control` / `computer_action` / `browser_action` 是操作系统与 GUI
  自动化，不能安全、稳定地代替账号 API。
- 结论：**现在不能**。需要新增 `account_tools` 工具集，并复用上述既有服务方法；
  不应让小钰通过点 UI 的方式改账号。

### 1.3 记忆分类与「点了没反应」的根因（已修复）

本地 Neo4j 实测节点分布：

| memory_type | 数量 | 节点标签/写入路径 |
|---|---:|---|
| entity | 592 | `Entity:MemoryNode`（系统抽取实体） |
| diary | 358 | `Diary:MemoryNode`（日记） |
| episode | 45 | `Episode:MemoryNode`（长期事件） |
| identity | 3 | `Episode:MemoryNode`（`memory_add` 主动写入） |
| preference | 2 | 同上 |
| capability | 1 | 同上 |
| habit | 1 | 同上 |

根因：

- 系统写入路径 `LedgerWriter._create_episode_node` 与实体写入 `_merge_entity_node`
  同时写 `node_id` 和 `id`。
- Agent 主动写入路径 `LedgerWriter.write_agent_curated` **只写 `node_id`，没写 `id`**。
- 前端 `MemoryGraphView.vue` 用 `node.id` 作为 ECharts 节点 id，点击时把
  `data.id` 回传；`id` 为空的节点自然点不动。
- 详情接口 `GET /memory/<memory_id>` 也优先读 `node.get("id")`，历史节点即使
  前端能传 `node_id`，详情也会返回空 `memory_id`。

本轮已修复：

- `write_agent_curated` 补写 `id`、`tier`、`weight`、`last_accessed`、`updated_at`，
  时间统一用 ISO 字符串（与 `_create_episode_node` 一致）。
- 子图接口对历史节点做 `id = node_id` 兜底；详情接口 `memory_id` 同样兜底。
- 前端 `MemoryGraphView.vue` 用 `node.id || node.node_id` 兜底。
- 聚类查询的 `max(...)` 改为 `max(toString(...))`，避免 Neo4j datetime 与字符串
  混排时聚合失败。
- 新增后端回归测试，`test_ledger_writer_admin_subject.py`（17 项）与
  `test_user_routes_9.py`（61 项）已通过。

> 结论：实体 / 日记 / 长期事件节点原本就有 `id`，所以可点；偏好 / 习惯 / 身份 /
> 目标 / 能力这些「小钰主动记住」的节点没有 `id`，所以点不动。修复后所有分类
> 都应能打开详情并做编辑、软删、彻底删除、降权。

### 1.4 机密记忆：有「读取确认」，但没有密码锁、没有静态加密

- `api/internal/service/memory/sensitivity.py` 用正则把记忆分为
  `normal` / `confidential`，覆盖邮箱、手机号、身份证、银行卡、密码、验证码、密钥。
- `MemoryRetriever._split_confidential` 默认不把机密记忆注入对话；命中时下发
  `memory_confirmation_required` 卡片，用户点「允许读取」后 30 分钟内放行
  （`read_confirmation_service.py`）。
- 但：
  - 确认卡片只有「允许 / 拒绝」，**没有密码验证**。
  - 机密记忆正文在 Neo4j 与 PG 中**仍是明文**；没有任何加密字段。
  - 前端记忆图谱与详情直接显示正文；没有「默认打码、验证后展开」。
  - 会话消息（`message.query` / `message.answer`）没有任何机密脱敏；刷新历史仍
    原样显示。
- 结论：需要新增「隐私密码」这一层，并补齐静态加密与会话脱敏。

### 1.5 实体记忆与日记分别是什么

| 维度 | 实体记忆（entity） | 日记（diary） |
|---|---|---|
| 本质 | 从对话中抽取的**语义实体**：人、组织、产品、地点、概念 | **活动流水**：今天/最近用户做了什么 |
| 写入条件 | 长期记忆写入路径抽取实体；`memory_add` 也可主动写 | 非显式陈述的普通轮次；定时任务默认只写日记 |
| 存储 | `Entity:MemoryNode` + 关系边；可被图谱扩散召回 | `Diary:MemoryNode` + PG `user_memory(memory_type='diary')` |
| 是否抽实体/向量 | 是（实体消解、关系、向量） | **否**（几乎零 LLM 成本，不写向量） |
| 是否参与常规召回 | 是（作为图谱通道/关系补全） | **否**（不进 Digest、不进常规事实召回） |
| 怎么用 | 回答「你知道我什么」「我和 X 的关系」「我的项目/偏好背景」 | 回答「我今天/最近做了什么」；按时间窗查询 |
| 留存 | 长期，按权重衰减/冷热分层 | 默认 **30 天**（`diary_retention_days`），每日巩固清理 |
| 用户感知 | 图谱里的实体节点与关联边 | 图谱里的「日记」聚类；更像按天流水，不是知识点 |

补充：

- `episode`（长期事件）与 `diary` 不是一回事：episode 是「值得长期记住的事件」，
  有摘要/实体/向量，参与召回；diary 只是「今天干了什么」的流水。
- `preference / habit / identity / goal / capability` 是小钰通过 `memory_add`
  主动写的长期记忆，属于结构化长期事实，不是日记。

---

## 二、目标与非目标

### 目标

1. **主题跟随账号**：同一账号在 Web / 桌面端 / 手机端切换设备后仍是上次主题。
2. **小钰可代改**：主题、昵称、头像、邮箱、登录密码；每次变更都有可读的确认卡，
   用户明确确认后才执行。
3. **隐私密码**：个人设置里可设置/修改/重置；记忆板块默认上锁；机密记忆与会话
   机密内容查看明文前必须验证。
4. **机密记忆静态加密**：新写入即加密；历史机密记忆可一次性回填加密。
5. **记忆管理完整可用**：所有分类都能查看详情、编辑、软删、彻底删除、降权。
6. **不把明文密钥/密码写进确认记录、审计日志、前端工具卡**。

### 非目标

- 不做端到端加密：服务端为了小钰在授权后使用记忆，必须能解密；本方案防的是
  「设备被他人拿到 / 静态数据泄露 / 日志泄露」，不是防服务端管理员。
- 不用隐私密码替代登录密码；两者独立。OAuth 用户也可以设置隐私密码。
- 本期不做「忘记隐私密码时的人工申诉」；重置走当前邮箱验证码或登录密码。
- 新手教程中的隐私密码设置属于后续增量（本期先落个人设置页）。

---

## 三、总体设计

### 3.1 单一权威入口（避免补丁堆）

| 能力 | 单一权威入口 | 禁止 |
|---|---|---|
| 主题读写 | `ThemeService`（后端）+ `ui/src/theme/index.ts`（前端唯一状态） | 各页面各自读写 localStorage |
| 隐私密码 | `PrivacyLockService` | 各路由各写一套 PIN 校验 |
| 机密内容加解密/打码 | `ConfidentialContentService`（内部复用 `sensitivity.py` 与 `tool_credential_encryptor`） | 新写第二套 PII 正则或第二套加密 |
| 账号变更 | `AccountService` 既有方法 | 工具里直接改 `account` 表 |
| 记忆节点类型/ID | `LedgerWriter` + 图谱接口统一归一 | 前端按类型猜字段 |
| 工具敏感参数 | 工具元数据 `secret_params` + 统一 redaction | 每个工具各写一套掩码 |

### 3.2 数据模型与迁移

新增一张账号设置表（主题 + 隐私密码同表，避免两套生命周期）：

`api/internal/model/account_setting.py`：

```text
account_setting
  id                    UUID PK
  account_id            UUID UNIQUE NOT NULL FK(account.id)
  theme                 VARCHAR(32) NOT NULL DEFAULT 'barbie'
  privacy_pin_hash      VARCHAR(255) NULL
  privacy_pin_salt      VARCHAR(255) NULL
  privacy_pin_version   INTEGER NOT NULL DEFAULT 1
  privacy_failed_count  INTEGER NOT NULL DEFAULT 0
  privacy_locked_until  DATETIME NULL
  privacy_pin_set_at    DATETIME NULL
  created_at            DATETIME NOT NULL
  updated_at            DATETIME NOT NULL
```

迁移：

- 新文件 `api/internal/migration/versions/<rev>_add_account_setting.py`
- `down_revision = "pc1e2f3a4b5c"`（当前唯一 head，已用
  `internal/migration/graph_guard.py` 验证）
- 只建表 + 唯一索引 `account_setting_account_id_uidx`，不写数据。
- 迁移必须保持单 head；提交前跑 `python -m internal.migration.graph_guard` 对应测试
  与 `api/scripts/verify_migration_upgrade.py`。

密码哈希复用 `pkg.password.hash_password` / `compare_password`，版本号沿用
`PASSWORD_HASH_VERSION_CURRENT`（PBKDF2 600k）。**不新增第二套密码哈希实现**。

### 3.3 隐私密码与解锁令牌

#### 规则

- 默认 6 位数字 PIN；设置时二次确认。
- 连续错误 5 次锁定 5 分钟（`privacy_failed_count` + `privacy_locked_until`）。
- 解锁令牌：随机 32 字节 token，存 Redis：
  - key：`privacy:unlock:<account_id>:<token>`
  - value：`{"scopes":["memory","secret_reveal"],"issued_at":...}`
  - TTL：10 分钟；离开记忆页不主动吊销（token 会自然过期）。
- 作用域：
  - `memory`：访问记忆页、图谱、详情、编辑、删除、巩固、摘要。
  - `secret_reveal`：查看机密记忆/会话消息明文、允许小钰读取机密记忆。
- 令牌只随请求头发送：`X-Privacy-Token`。

#### 接口

`api/app/http/account_auth_routes.py`：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/account/privacy` | 是否已设置、锁定截止时间；不返回哈希 |
| POST | `/account/privacy/setup` | `{pin, current_pin?}`；首次设置无需 current |
| POST | `/account/privacy/change` | `{current_pin, new_pin}` |
| POST | `/account/privacy/verify` | `{pin, scope}` → `{token, expires_at}` |
| POST | `/account/privacy/reset/send-code` | 向当前绑定邮箱发码；新增 EmailService 场景 `privacy_pin_reset` |
| POST | `/account/privacy/reset` | `{code, new_pin}` |

`GET /account` 增加 `theme`、`privacy_enabled` 两个只读字段。

#### 记忆接口强制校验

新增 `api/app/http/privacy_guard.py`（或 `support.py` 内唯一 helper）：

```python
async def require_privacy_unlock(account, scope: str) -> Response | None
```

在以下路由入口调用；未设置隐私密码时直接放行（向后兼容）：

- `GET /memory/graph/<user_id>`
- `GET /memory/graph/<user_id>/cluster/<cluster_type>`
- `GET /memory/<memory_id>`
- `POST /memory/<memory_id>/edit`
- `POST /memory/<memory_id>/soft-delete`
- `POST /memory/<memory_id>/hard-delete`
- `POST /memory/<memory_id>/decay`
- `GET /memory/digest/<user_id>`
- `GET /memory/skills/<user_id>`
- `POST /memory/consolidate/<user_id>`
- 机密记忆确认接口 `POST /memory-confirmations/<id>/confirm`

返回：`403 {"code":"privacy_locked","message":"请先验证隐私密码"}`。前端收到后弹
验证框，验证成功带 token 重试原请求。

### 3.4 机密记忆静态加密

#### 加密口径

- 触发条件：`sensitivity == "confidential"` 或
  `memory_type in {"secret", "confidential"}`。
- 加密算法：复用 `internal/service/tool_credential_encryptor.py` 的 Fernet
  （`MODEL_KEY_ENCRYPTION_KEY`），不新建密钥体系；若未来需要独立密钥，再通过
  部署配置单独注入（属于基础设施密钥，允许走 env）。
- 字段策略（Neo4j 与 PG 同一口径）：
  - `content`：写**打码预览**（`redacted_preview`），保证列表/图谱不泄露。
  - `content_encrypted`：写 Fernet 密文（可还原正文）。
  - `raw_content_encrypted`：原文留档的密文（若该路径有 raw_content）。
  - `summary`：写打码预览；`summary_encrypted` 写密文。
- 向量：写入时仍用明文计算 embedding（否则无法召回）；向量本身不可逆，保留。
- 读取：
  - 普通列表/图谱：只读打码字段。
  - 授权后详情/召回：`ConfidentialContentService.decode(record)` 解密。
  - Digest / Profile / Community 归纳：**跳过机密**，避免机密被二次传播到摘要。

#### 单一入口

新增 `api/internal/service/privacy/confidential_content_service.py`：

```text
mask_text(text) -> str
is_confidential(text, memory_type) -> bool
encode_memory_fields(text, memory_type) -> {content, content_encrypted, ...}
decode_memory_record(record) -> str
decode_user_memory_row(row) -> str
```

所有写入点改为调用 `encode_memory_fields`：

- `LedgerWriter._create_episode_node`
- `LedgerWriter.write_agent_curated`
- `LedgerWriter.write_diary_path`
- `LedgerWriter._upsert_vector` 的 payload（content 用打码预览，另存密文）

所有读取点改为按需 `decode_*`：

- `MemoryRetriever.retrieve`（机密放行后）
- `memory_get_memory_detail`（带 `secret_reveal` token 时）
- 用户记忆列表（后续新增）

#### 历史数据回填

新增脚本 `api/scripts/encrypt_confidential_memories.py`：

- `--dry-run`：统计 Neo4j / PG 中 `sensitivity='confidential'` 且未加密的记录数。
- `--apply`：幂等加密；已有 `content_encrypted` 的跳过。
- 输出 JSON 报告：`{"neo4j_scanned","neo4j_encrypted","pg_scanned","pg_encrypted","skipped","errors"}`。
- 该脚本不放进 alembic（Neo4j 不在迁移范围），在部署后手动执行一次；执行前备份。

### 3.5 会话机密内容脱敏与验证查看

- 后端历史消息接口 `GET /conversations/<id>/messages`：
  - 无 `X-Privacy-Token`（且已设置隐私密码）时，对 `query` / `answer` /
    `answer_parts` 做 `mask_text`，并在每条消息加 `has_confidential: boolean`。
  - 有有效 `secret_reveal` token 时返回原文。
- 新增 `POST /conversations/<id>/messages/<message_id>/reveal`：
  - 必须带 `secret_reveal` token；
  - 只返回该条消息的原文 `{query, answer, answer_parts}`；
  - 归属校验复用 `ConversationService.get_message`。
- 实时流：
  - 前端在 `AiMessage.vue` / `HumanMessage.vue` 渲染前调用共享的
    `maskSensitiveText()`（TS 版正则与 `sensitivity.py` 同源，建议由后端提供
    `GET /privacy/sensitive-patterns` 下发，避免两套漂移）。
  - 打码内容旁显示「查看明文」按钮；点击 → 隐私密码验证 → 仅展开当前消息。
- 说明：实时流原文仍会到达当前已登录客户端；本方案防的是肩窥/历史回看，不承诺
  拦网络层。若要更强边界，后续可把 SSE 也改为服务端打码 + 单独 reveal。

### 3.6 小钰代改账号设置（新增 builtin 工具）

新增 provider：`api/internal/core/tools/builtin_tools/providers/account_tools/`

| 工具 | 入参 | 复用服务 | 风险/确认 |
|---|---|---|---|
| `account_get_settings` | 无 | 读 `Account` + `AccountSetting` | 只读，免确认 |
| `account_set_theme` | `theme` | `ThemeService` / `AccountSettingService` | 低风险，变更前确认一次 |
| `account_update_profile` | `name?`, `avatar_url?` | `AccountService.update_account` | 中风险，确认 |
| `account_change_email` | `new_email`, `code`, `current_password?` | `AccountService.send_change_email_code` / `update_email` | 高风险，每次确认 |
| `account_change_password` | `current_password?`, `new_password` | `AccountService.change_password` | 高风险，每次确认；确认卡注明「其它设备会话可能失效」 |

约束：

- 工具只允许改**当前登录账号**（`account_id` 由运行时注入），不接受 `account_id` 参数。
- 改邮箱/密码的验证码与密码属于敏感参数：
  - 工具 YAML 增加 `secret_params: [code, current_password, new_password]`；
  - `ToolConfirmationService.create_confirmation` 持久化前按 `secret_params` 打码；
  - `ToolInvocationAuditService` 记录前同样打码；
  - `function_call_agent._build_confirmation_summary` / 前端
    `ToolConfirmationCard.vue`、`ChatToolCallCard.vue` 展示时打码；
  - 助手回复中禁止复述密码/验证码（prompt 约束 + 前端打码双保险）。
- 工具加入 `ToolPolicy._DEFAULT_HIGH_RISK_TOOL_NAMES`；改邮箱/密码再加入
  `_DEFAULT_ALWAYS_CONFIRM_TOOL_NAMES`，确保每次调用都确认，不能靠「本轮已授权」跳过。
- 主题变更后的前端即时生效：
  - 工具成功后写 `account_setting.theme`；
  - 前端在每轮流结束/`/account` 刷新时调用 `syncThemeFromAccount()`，发现服务端
    theme 变化就应用（不依赖工具额外发 SSE）。
- 头像：
  - 工具接受 `avatar_url`（必须是平台已上传/已生成的 URL）；
  - 用户想换新头像时，先由图片工具生成/上传，再调用 `account_update_profile`；
  - 不在工具里直接接收二进制。

### 3.7 主题跨设备同步

后端：

- `GET /account` 返回 `theme`（`account_setting.theme`，缺省 `barbie`）。
- `POST /account/theme` `{theme}`：校验 `barbie|barbie-dark`，upsert 设置行。
- `AccountSettingService.get_or_create(account)` 作为唯一读取/写入入口。

前端：

- `ui/src/theme/index.ts`：
  - 保留 localStorage 作为**未登录/首屏缓存**。
  - 新增 `syncThemeFromAccount(remoteTheme)`：已登录且服务端有值时，服务端优先；
    服务端为空时把本地值推上去（首次登录迁移）。
  - `setTheme(next, {syncRemote = true})`：先本地立即生效，再 best-effort POST；
    失败不回滚本地，避免用户看到闪烁。
- `App.vue` / `DefaultLayout.vue`：登录后拉 `/account` 时调用 `syncThemeFromAccount`。
- `SettingModal.vue` 新增「外观」页签（`appearance`）：
  - 两张主题卡（芭比粉 / 芭比暗夜），复用 `THEME_OPTIONS`；
  - 说明「主题会跟随账号，在其它设备登录也生效」。
- 移动端 `MobileOnboarding` / `MobileMine` 继续调用 `setTheme`，自动同步。

---

## 四、实施阶段（建议顺序）

### Phase 0：记忆点击失效修复（本轮已完成）

- `write_agent_curated` 补 `id` 等字段。
- 图谱子图/详情接口 `node_id` 兜底。
- 前端 `node.id || node.node_id` 兜底。
- 聚类时间聚合改为 `toString`。
- 新增后端回归测试，已通过。

### Phase 1：主题服务端持久化

1. 建 `account_setting` 表 + model + `AccountSettingService`。
2. `/account` 返回 theme；新增 `/account/theme`。
3. 前端 `syncThemeFromAccount` + 设置页「外观」页签。
4. 测试：
   - 同一账号两台设备（两个独立 localStorage）切换主题后一致；
   - 服务端无值时用本地值初始化；服务端有值时覆盖本地；
   - 登出/登录不丢主题；清 localStorage 后登录能恢复。

### Phase 2：隐私密码 + 记忆锁 + 机密确认升级

1. `PrivacyLockService`（设置/修改/验证/重置/锁定/解锁令牌）。
2. `/account/privacy/*` 接口 + EmailService `privacy_pin_reset` 场景。
3. 记忆相关路由接入 `require_privacy_unlock`。
4. `MemoryConfirmationCard` 在允许读取前要求 PIN；后端确认接口校验 token。
5. 前端：
   - 设置弹窗新增「隐私与安全」页签（设置/修改/重置 PIN）；
   - `PrivacyVerifyModal.vue` + `usePrivacyLock` store；
   - 记忆页 `MemoryView.vue` 上锁；未解锁只显示锁屏，不请求图谱数据；
   - `request.ts` 支持按请求附带 `X-Privacy-Token`。
6. 测试：
   - 未设置 PIN 时记忆页照常可用（兼容存量用户）；
   - 设置后未解锁访问记忆接口 403；验证后 200；
   - 连续 5 次错误锁定 5 分钟；
   - 重置验证码只能发到当前绑定邮箱；
   - 机密记忆确认接口无 token 被拒。

### Phase 3：机密记忆静态加密 + 历史回填

**实际落地（2026-10-21）**：仅覆盖 **`write_agent_curated`（小钰主动写入）**；
系统自动写入 `_create_episode_node` 与历史数据回填未纳入本期（后续可复用同一服务扩展）。

1. `ConfidentialContentService`（复用 `sensitivity` + `tool_credential_encryptor`）。✅
2. 改 `LedgerWriter` 三处写入（episode / curated / diary）。⚠️ 仅 curated 已完成
3. 改 `MemoryRetriever` 授权后解密；Digest/Profile/Community 跳过机密。✅
4. 图谱/详情接口只返回打码内容；带 `secret_reveal` token 的详情返回原文。✅
5. 回填脚本 + dry-run 报告。⚠️ 未实现（历史机密记忆仍为原文）
6. 测试：✅（`test_confidential_content_service.py` + ledger writer 用例）

### Phase 4：小钰代改账号设置

1. 新增 `account_tools` provider（py + yaml + `providers.yaml` + `positions.yaml`）。
2. 在 `assistant_agent_service._ON_DEMAND_BUILTIN_TOOLS` 注册（按需挂载）。
3. `ToolPolicy` 高风险/必确认名单 + `secret_params`。
4. 确认记录/审计/前端工具卡的统一 redaction。
5. 前端主题同步（流结束后 `syncThemeFromAccount`）。
6. 测试：
   - 小钰改主题/昵称/头像：确认卡出现，确认后生效；
   - 改邮箱：发码到新邮箱，验证码+当前密码正确才成功；
   - 改密码：确认卡注明会话影响，成功后旧密码失效；
   - 确认记录、审计日志、工具卡中不出现密码/验证码明文；
   - 未确认时工具不执行（高风险默认拦截）。

### Phase 5：记忆管理 UI 完整化 + 文档

1. 新增「全部记忆」列表页签：
   - 类型筛选（全部/长期事件/实体/日记/偏好/习惯/身份/目标/能力/机密）；
   - 分页、搜索、详情、编辑、软删、彻底删除、降权；
   - 后端新增 `GET /memory/items`（分页 + 类型过滤 + 只返回打码内容）。
2. 统一 `memory.memoryType.*` i18n（zh-CN / en-US 同步），补齐
   `diary`、`episode`、`goal` 等缺失键；移除 `MemoryView` 内硬编码中文标签。
3. 日记详情显示 `day` 与「活动流水」说明；实体详情显示实体类型与关系。
4. 清理无生产调用方的 `ui/src/components/memory/MemoryClusterView.vue`
   （当前只有测试引用），或将其正式接入列表页；按仓库死代码规则二选一。
5. 更新：
   - `docs/prd/modules/01-agent-tool-pool.md`（account_tools）
   - `docs/prd/memory-system/01-data-models-and-write-path.md`（ID/加密字段）
   - `docs/prd/memory-system/02-storage-and-retrieval.md`（隐私解锁/解密）
   - `docs/prd/modules/05-security-risk-decisions.md`（隐私模型与威胁边界）
   - `docs/rbac.md` 仅在新增权限点时更新
6. 运行 `python -m graphify update .`。

---

## 五、验收清单（用户视角）

- [ ] 同一账号在 Web A 切暗色，退出登录；在 Web B（清空 localStorage）登录，仍是暗色。
- [ ] 在小钰对话里说「换成暗色」→ 出现确认 → 确认后当前页面立即变暗，换设备仍暗。
- [ ] 说「把昵称改成 XX」「换成这张头像」→ 确认卡显示变更前后值 → 确认后生效。
- [ ] 说「把邮箱换成 new@x.com」→ 验证码发到新邮箱 → 提供验证码+当前密码 → 换绑成功。
- [ ] 说「把密码改成 XXX」→ 确认卡明确提示影响 → 成功后旧密码不能登录。
- [ ] 个人设置里可设置 6 位隐私密码；设置后进入记忆页必须验证。
- [ ] 连续输错 5 次，5 分钟内无法再试。
- [ ] 记忆页未解锁时，浏览器直接请求 `/memory/graph/...` 返回 403。
- [ ] 机密记忆在详情里默认打码；验证后可展开明文。
- [ ] 历史会话中的手机号/密码默认打码；验证后可查看当前条明文。
- [ ] 小钰读取机密记忆前，确认卡要求输入隐私密码；未验证不能放行。
- [ ] 所有记忆分类（含偏好/习惯/身份/目标/能力/日记）点击都能打开详情并操作。
- [ ] 确认记录、审计日志、前端工具参数中看不到密码/验证码明文。
- [ ] zh-CN / en-US i18n parity 测试通过。

---

## 六、风险与回滚

| 风险 | 处置 |
|---|---|
| 忘记隐私密码导致记忆永久锁死 | 提供邮箱验证码重置；重置接口单独限流 |
| 加密后老数据读不出 | 回填脚本先 dry-run；`content_encrypted` 存在才解密，旧明文按原样返回 |
| 加密导致召回质量下降 | 向量仍在写入时用明文计算；只对机密内容打码，不影响普通记忆 |
| 工具把密码写进日志/确认记录 | `secret_params` 统一 redaction + 测试断言 |
| 主题同步覆盖用户当前选择 | 服务端有值才覆盖；服务端为空时本地值上行；离线失败不回滚本地 |
| 迁移多 head | 新迁移接 `pc1e2f3a4b5c`，提交前跑 `graph_guard` 与迁移完整性测试 |
| 隐私锁影响存量用户 | 未设置 PIN 时不拦截；设置后才启用 |
| 小钰误改账号 | 高风险工具默认确认；改邮箱/密码每次必确认；工具只作用于当前账号 |

回滚：

- 主题/隐私密码：删除 `account_setting` 表迁移的 downgrade 即可；前端遇 404
  自动退回本地主题。
- 机密加密：回填脚本只加字段不改原文前，先备份；如需回滚，用密文字段还原正文
  后再清空密文字段（脚本提供 `--rollback` 或在报告中保留映射）。
- account_tools：从 `_ON_DEMAND_BUILTIN_TOOLS` 与 `ToolPolicy` 名单移除，工具文件可保留
  （无挂载点即不可达）或一并删除。

---

## 七、接线审查（实施时必须逐项回答）

| 新增产物 | 必须同时具备 |
|---|---|
| `account_setting` 表 | 写入路径（`AccountSettingService`）+ 读取路径（`/account`、`/account/theme`） |
| `/account/privacy/*` | 路由注册 + 前端设置页调用 + 记忆/会话接口校验 |
| `PrivacyLockService` | 设置/验证/重置入口 + 失败锁定 + Redis token 消费点 |
| `ConfidentialContentService` | 写入点（LedgerWriter 三处）+ 读取点（Retriever/详情/列表） |
| `account_tools` | py + yaml + `providers.yaml` + `positions.yaml` + 运行时挂载 + 风险名单 |
| `secret_params` redaction | 确认记录 + 审计 + 前端工具卡 + 测试 |
| 记忆列表接口 | 路由注册 + 前端页签 + 分页/筛选 |
| 主题字段 | 迁移 + model + schema + service + 前端同步 + 设置页 |

> 任何一项只有定义、没有真实调用方，视为未完成。
