# 沙箱运行时：admin 统一配置与多后端热切换

> 状态：**已落地（2026-09-29）**；产物回收链路见 §10（2026-10-08 落地，深思考与 `execute_code` 共用）。本文档为沙箱配置与执行的权威说明。
> 设计来源：[沙箱配置治理与多后端热切换设计](../../archive/superpowers-specs/2026-09-29-sandbox-config-multi-backend-design.md)（已落地归档）。

## 1. 定位与目标

沙箱是**代码/命令隔离执行**的底座，服务三类能力域（capability）：

| capability | 典型消费方 | 说明 |
| --- | --- | --- |
| `code_interpreter` | 深度思考（DeepThinkingAgent）、builtin 工具 `execute_code` | E2B 协议沙箱（百度 CFC / 官方 E2B 云 / 阿里云智能体沙箱） |
| `skill_exec` | 技能包同步与执行（`SkillScfClient` / `SkillSandboxExecutor`） | HTTP 远端执行服务 / 腾讯云函数 SDK 直调 / E2B 协议沙箱 |
| `workflow_code` | 工作流 Python 代码节点（`CodeNode`） | HTTP 远端执行服务 / 腾讯云函数 SDK 直调 |

设计目标（对齐 `/admin/storage` 的存储源热切换范式）：

1. 沙箱配置**入库**、admin 可编辑 / 可切换 / 可观测；
2. **多后端** + **按能力域热切换**（切换只影响新会话）；
3. 收编历史「14 处散读 env」到**单一权威入口**；
4. 未配置时**显式**表达"未开通"，不静默降级；
5. **接入新沙箱只需沿主干延伸分支**（见 §7）。

> 密钥口径（2026-09-29 更新）：`E2B_API_KEY` / `E2B_DOMAIN` 等沙箱凭据现由管理员在 `/admin/sandbox` 配置，
> **加密入库** `sandbox_config.credentials`（Fernet，键=env 名），运行时经 `resolve_credentials`「DB 解密优先 → env 兜底」读取，
> 接口只回掩码。DB 为空时行为与升级前逐字节一致。与工具凭证（`builtin_tool_provider.credentials`）同口径。
> 腾讯云 SDK 直调后端（2026-10-08 新增）的 `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY` / `SANDBOX_TOKEN` 同走此口径。

## 2. 数据模型

表 `sandbox_config`（模型 `api/internal/model/sandbox_config.py`，迁移 `k5a6b7c8d9e0` / `n8d9e0f1a2b3`）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | uuid pk | |
| `capability` | varchar(32) | `code_interpreter` / `skill_exec` / `workflow_code` |
| `backend` | varchar(32) | `baidu_cfc` / `e2b_cloud` / `aliyun_sandbox` / `http_sandbox` / `tencent_scf` / `disabled` |
| `label` | varchar(64) | 展示名（由 `_BACKEND_LABELS` 代码定义，启动时校正） |
| `configs` | jsonb | **白名单键**（模板名/超时/endpoint/函数名），**不含密钥** |
| `credentials` | jsonb | 后端凭证（**加密**，键=env 名，如 `E2B_API_KEY`）；键清单由 `_ALLOWED_CREDENTIAL_KEYS` 代码声明 |
| `is_active` | boolean | 同 capability 内同一时间仅一行为 true |
| `created_at` / `updated_at` | timestamp | |

约束：`UNIQUE (capability, backend)`；`INDEX (capability, is_active)`。

**为什么按能力域分组**（而非像 storage 全局单一 active）：代码解释器（E2B 协议）与技能/工作流的 HTTP 执行服务是**不同协议**，不可能共用一个后端；每个 capability 各自一个 active。

### 能力域允许的后端（`CAPABILITY_BACKENDS`）

```python
code_interpreter: (baidu_cfc, e2b_cloud, aliyun_sandbox, disabled)
skill_exec:       (http_sandbox, tencent_scf, baidu_cfc, aliyun_sandbox, disabled)
workflow_code:    (http_sandbox, tencent_scf, disabled)
```

### E2B 协议族（`E2B_PROTOCOL_BACKENDS`）

`baidu_cfc` / `e2b_cloud` / `aliyun_sandbox` 共用同一实现
（`E2bProtocolSandboxBackend`，原 `BaiduCfcSandboxBackend`，2026-10-08 重命名）与同一套凭证键
（`E2B_API_KEY` / `E2B_DOMAIN`），差异仅在域名。消费方需要判定「是不是 E2B 语义
（shell + 文件系统）」时**只认 `E2B_PROTOCOL_BACKENDS` 集合**，不得逐一列举后端名
（历史教训：`SkillSandboxExecutor` 曾硬编码 `== baidu_cfc`，新增后端即漏判）。

### 配置键白名单（`SandboxConfigService._ALLOWED_CONFIG_KEYS`）

| backend | 允许入库的键 |
| --- | --- |
| `baidu_cfc` | `template_alias`、`fallback_template_alias`、`profile`、`execute_timeout_seconds`、`sandbox_timeout_seconds`、`allow_local_exec` |
| `e2b_cloud` | `template_alias`、`execute_timeout_seconds`、`sandbox_timeout_seconds` |
| `aliyun_sandbox` | `template_alias`、`fallback_template_alias`、`execute_timeout_seconds`、`sandbox_timeout_seconds` |
| `http_sandbox` | `endpoint`、`timeout_seconds`、`allow_local_exec` |
| `tencent_scf` | `function_name`、`region`、`namespace`、`qualifier`、`timeout_seconds`、`allow_local_exec` |
| `disabled` | （无） |

### 阿里云智能体沙箱后端（`aliyun_sandbox`，2026-10-08 落地）

产品为阿里云 **智能体沙箱（AgentBay）**——面向 AI Agent 的云端执行环境
（代码空间 / 浏览器 / 云电脑 / 云手机），其代码执行面**兼容 E2B v1 协议**：

- 端点：`api.<region>.sandbox.aliyuncs.com`（如 `api.cn-beijing.sandbox.aliyuncs.com`）；
- 凭证：`E2B_API_KEY`（`e2b_` 前缀，在 AgentBay 控制台「服务管理」或经
  `Sandbox` OpenAPI 的 `CreateApiKey` 创建）、`E2B_DOMAIN`（如 `cn-beijing.sandbox.aliyuncs.com`）；
- 模板：平台预置 `base` 模板（`fc-e2b-registry.<region>.cr.aliyuncs.com/runtime/base`），
  亦可用 `CreateTemplate` 自定义（公共运行时镜像直接使用不构建）；
- 实现：**复用 `E2bProtocolSandboxBackend`**（与百度 CFC / 官方 E2B 同一实现），
  无需任何新代码路径——这是 §7「沿主干延伸」的直接体现。

> 关键版本约束：e2b 主包**固定在 2.40.0**（`requirements.txt`）。2.40.0 的沙箱创建走
> v1 协议（`POST /sandboxes`）；更高版本改用 `/v2/sandboxes`，阿里云端未实现（405）。
> 升级 e2b 前必须先在阿里云端验证 v2 端点。

### 腾讯云函数后端（`tencent_scf`，2026-10-08 落地）

为什么是 SDK 直调而不是 HTTP 端点：腾讯云 **API 网关已停止售卖**（新建报
`FailedOperation.LimitingResourceCreated: API网关产品已停止售卖`），SCF 亦无「函数 URL」
公开接口（SDK / tccli / REST 三处核对均无该 Action）。改走 **`InvokeFunction` IAM 签名直调**，
反而更优：函数零公网暴露面，鉴权由腾讯云签名承担，不需要在公网挂免鉴权端点再用共享 token 兜底。

- 句柄：`factory.py::TencentScfHandle`，与 `HttpSandboxHandle` 同实现 `RemoteExecHandle` 协议
  （`execute(payload, timeout=None) -> dict`），消费方无感知传输差异；
- 配置键：`function_name`（必填）、`region`（默认 `ap-guangzhou`）、`namespace`（默认 `default`）、
  `qualifier`（默认 `$LATEST`）、`timeout_seconds`；
- 凭证键：`TENCENTCLOUD_SECRET_ID`、`TENCENTCLOUD_SECRET_KEY`（IAM 长期密钥）、
  `SANDBOX_TOKEN`（可选，注入 payload 后由函数内 fail-closed 校验，纵深防御）；
- 可用性判定（`_evaluate`）：SecretId + SecretKey + `function_name` 三者齐备才 enabled；
- **函数侧实现**：`api/internal/core/skills/scf_handler.py`（仓库内为唯一权威版本，带测试）；
  部署脚本 `api/scripts/deploy_tencent_scf.py` 把该文件打包为 `index.py` 上传，
  保证云端版本与仓库同源（函数不存在则创建，存在则更新代码+配置，幂等）。
  - 入参兼容两种形态：SDK 直调（event 即 payload）与 HTTP 触发（`event["body"]` 包裹）；
  - `SANDBOX_TOKEN` 环境变量未配置时**拒绝一切请求**（fail-closed，防裸奔）；
  - **标准运行时无第三方库**（实测 Python3.10 环境下 requests/numpy/PIL 等均
    `ModuleNotFoundError`）；函数内 `_ALLOWED_IMPORTS` 为**标准库白名单**，
    白名单外 import 明确报错。需要第三方依赖的技能请改用 E2B 类后端，
    或为函数打包 Layer / 自定义镜像后再扩展白名单。

## 3. 单一权威入口（核心链路）

```
admin（/admin/sandbox，AdminSandboxView.vue）
   │  写：POST /admin/sandbox/configs/<capability>/<backend>、POST /admin/sandbox/activate
   ▼
sandbox_config 表
   │  读（唯一权威）：SandboxConfigService.resolve_runtime(capability) -> SandboxRuntime（纯数据）
   ▼
sandbox_runtime_registry（core，进程内 TTL 缓存，默认 10s）
   │  get_sandbox_runtime(capability)  <-- core 侧唯一读取点（core 不读 DB / 不读 env）
   ▼
backends/factory.build_sandbox_backend(runtime)  -> 后端句柄 / None
   ▼
消费方：DeepThinkingAgent / execute_code / CodeNode / SkillExecutor / SkillSandboxExecutor
   └─ 远端执行（http_sandbox / tencent_scf）：唯一契约 = RemoteExecHandle.execute(payload)
        ├─ HttpSandboxHandle        （HTTP POST）
        └─ TencentScfHandle         （腾讯云 SDK InvokeFunction 直调）
```

关键组件：

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| `SandboxRuntime` | `api/internal/core/agent/entities/sandbox_runtime_entity.py` | 跨层纯数据契约（`capability` / `backend` / `configs` / `enabled` / `reason`）+ 能力域与后端常量 |
| `SandboxConfigService` | `api/internal/service/sandbox/sandbox_config_service.py` | 唯一权威读取入口 `resolve_runtime`；`upsert_config` / `set_active_backend` / `ensure_default_config` / `overview` / `probe`；无 DB 记录时回退 env 判定（迁移期零变化） |
| 运行时注册表 | `api/internal/core/agent/sandbox_runtime_registry.py` | 弥合「core 无 DB」与「service 有 DB」：**每个会执行沙箱的进程**在入口注册 `register_sandbox_runtime_loader(service.resolve_runtime)`（API：`app.py` 启动初始化；Celery worker：`celery_app._ensure_runtime()`）；core 经 `get_sandbox_runtime(capability)` 读取（TTL 缓存）。未注册时按「未开通」返回并打一次 WARNING |
| 后端工厂 | `api/internal/core/agent/backends/factory.py` | `build_sandbox_backend(runtime)`；`register_sandbox_backend(name, builder)` 是**接入新后端的唯一扩展点** |
| 远端执行协议 | `api/internal/core/agent/backends/factory.py` `RemoteExecHandle` | 远端执行的**公共协议**：`execute(payload, timeout=None) -> Any`（一次调用、一次结果）。消费方只认此协议（`isinstance` 判定），传输差异各自收敛在实现内。**不是 `BaseSandbox`**（E2B 有 shell/文件系统语义） |
| HTTP 传输句柄 | `api/internal/core/agent/backends/factory.py` `HttpSandboxHandle` | HTTP 后端的**唯一传输入口**：`execute(payload)` = 向 endpoint 发一次请求并回传解析后的 JSON（含云函数网关 `body` 解包），统一收敛 endpoint 校验 / 超时 / 状态码 / 非 JSON / 网络异常 |
| 腾讯云函数句柄 | `api/internal/core/agent/backends/factory.py` `TencentScfHandle` | `tencent_scf` 后端的唯一传输实现：`execute(payload)` = 腾讯云 SDK `InvokeFunction` 同步直调（IAM 签名，无公网端点），返回 `RetMsg` 解析后的 JSON（同样做 `body` 解包）；签名临时注入 `SANDBOX_TOKEN` |
| 技能执行入口 | `api/internal/core/skills/skill_executor.py` `SkillExecutor` | 技能执行的**单一入口**：按 `skill_exec` 的 active 后端选协议（`http_sandbox` / `tencent_scf` → `SkillScfClient`；`baidu_cfc`/`disabled` → `SkillSandboxExecutor`）。**决策只在此一处**——此前藏在 `SkillToolFactory` 的 try/except 里，导致 E2B 模式每次刷伪警告、双失败时吞掉原始错误 |
| 占位符判定 | `api/internal/core/agent/backends/endpoint_utils.py` | `is_placeholder_endpoint`（历史 `_is_placeholder_url` 的唯一副本） |

## 4. 管理端

- 后端路由：`api/app/http/admin_routes_7.py`，5 个端点
  - `GET  /admin/sandbox/overview`：各 capability 的 active 后端 / 可用性 / 原因 / 配置 / 候选项
  - `GET  /admin/sandbox/configs`：列出全部配置行
  - `POST /admin/sandbox/configs/<capability>/<backend>`：upsert（`configs` 白名单过滤；`credentials` 白名单键**加密入库**，空值表示清除，不传则保持既有凭证）
  - `POST /admin/sandbox/activate`：body `{capability, backend}`，同 capability 内互斥置位
  - `POST /admin/sandbox/probe`：body `{capability}`，返回配置层可用性判定与原因
- 权限：`sandbox:read` / `sandbox:update`（`api/internal/core/rbac.py` 的 `PERMISSION_CATALOG`；viewer 默认持有 `sandbox:read`）；映射在 `api/app/http/support.py` 的 `_admin_route_permission`
- 前端：`ui/src/admin/views/AdminSandboxView.vue`（卡片式后端选择 + 激活 + 探测 + 配置键值编辑）；**保存仅同步单个卡片**（不整页重建，保留其它卡片未保存草稿与当前选择），保存非激活后端时提示需「设为激活」才生效；`ui/src/shared/services/admin-sandbox.ts`、`ui/src/shared/models/admin-sandbox.ts`、`ui/src/shared/i18n/messages/{zh-CN,en-US}/admin/sandbox.ts`；菜单在 `AdminLayout.vue` 系统配置组
- 凭证行展示（与内置工具凭证页共用 `ui/src/admin/components/CredentialFieldRow.vue`）：**未编辑时只展示「已配置 + 掩码」+ 替换/填写按钮**，点按钮才出现输入框（占位提示「留空并保存 = 删除该键」），编辑中可取消；只提交被编辑过的键。
  > 历史观感问题（2026-10-08 反馈）：掩码此前只作为空输入框的 placeholder → 「有值却看着是空框」。两页共用同一行渲染，避免再次各写一套漂移。

## 5. 热切换语义

- **会话粒度**：切换后**新会话**走新后端；**运行中会话**绑定自身后端直到结束。
- **生效路径**：`upsert_config` / `set_active_backend` 调用 `invalidate_sandbox_runtime_cache()` → **本进程立即生效**；其他 worker 依赖注册表 **TTL（默认 10s）** 自动跟进，无需重启。
- **进程注册（TTL 跟进的前提）**：各执行进程必须先注册加载器——API 进程在 `app.py` 启动初始化注册，Celery worker 在 `celery_app._ensure_runtime()` 注册（每个 pool worker 子进程各注册一次）。**新增执行进程必须补注册**；未注册进程恒返回「未开通」并打一次 WARNING。历史断链（2026-10-04 修复）：注册曾与 `ensure_default_config` 一起被限定在 `MODE != "celery"` 分支，Celery worker 从未注册，导致定时任务/后台 Agent 的沙箱恒不可用、admin 保存与切换全部不生效。
- **保存与激活分离**：`POST /configs/<capability>/<backend>`（保存配置）只写配置/凭证，**不会**切换激活后端；切换必须调 `POST /activate`。前端保存非激活后端时会提示「尚未激活，点击设为激活后生效」，避免"保存成功即已切换"的误解。
- **无需迁移**：沙箱每次执行新建会话，无存量数据（比 storage 简单，无 `migration` 端点）。
- **切换安全**：写入走 `auto_commit`；可先 `probe` 校验目标后端再切换；切换仅影响新会话，可随时切回。

## 6. 消费方接线（每个新调用都必须经此入口）

| 消费方 | 位置 | 接线方式 |
| --- | --- | --- |
| 深度思考 | `api/internal/core/agent/agents/deep_thinking_agent.py` `_build_deep_agent` | `get_sandbox_runtime("code_interpreter")` → `build_sandbox_backend(runtime)` |
| 代码执行工具 | `api/internal/core/tools/builtin_tools/providers/code_execution_tool/execute_code.py` | 同上；启用位 = 工具开关 `ENABLE_CODE_EXECUTION_TOOL` **且** `runtime.enabled`。每次调用独立沙箱，执行完 `close()` 销毁；产物经 §10 回收。账号注入点：助手挂载（`assistant_agent_service`）、运行时挂载（`_load_non_mcp_tool`）、App 装配（`AppConfigService.get_langchain_tools_by_tools_config` ← `AppRuntimeService.build_runtime_tools_for_config`）、工作流工具节点（`ToolNode._bind_account_for_builtin_tool`）——四处统一走 `build_builtin_tool` |
| 工作流代码节点 | `api/internal/core/workflow/nodes/code/code_node.py` | `get_sandbox_runtime("workflow_code")` → `build_sandbox_backend(runtime)` → `RemoteExecHandle.execute(payload)` |
| 技能执行（单一入口） | `api/internal/core/skills/skill_executor.py` `SkillExecutor` | 按 `skill_exec` active 后端分发：`http_sandbox` / `tencent_scf` → `SkillScfClient`；`baidu_cfc`/`disabled` → `SkillSandboxExecutor`。`SkillToolFactory`（工具展开）只委托它执行，不再自带 try/fallback |
| 技能 SCF 客户端 | `api/internal/core/skills/skill_executor.py` `SkillScfClient` | `build_sandbox_backend(get_sandbox_runtime("skill_exec"))` → `RemoteExecHandle.execute(payload)`（HTTP 或 SDK 直调，传输差异透明；显式 `endpoint` 可覆盖，供测试）；另承担 `sync_package`（技能包同步，与执行协议无关） |
| 技能沙箱执行器 | `api/internal/core/skills/skill_executor.py` `SkillSandboxExecutor` | `build_sandbox_backend(runtime)`；仅 `backend == baidu_cfc` 时走远端（HTTP / SDK 后端由 `SkillScfClient` 承担）；`disabled` 时走「未开通 / `allow_local_exec`」分支 |

> **不再散读 env**：收编后 `grep -rn "E2B_\|SANDBOX_" api/internal --include=*.py` 仅剩工厂 / 服务层 / 后端 SDK 作用域注入。

> **预取通道不得旁路审批**（2026-10-31）：`execute_code` 的 `tool_calls` 预取只允许只读工具；
> 高风险/中风险工具，以及后果为写入/外发/资金/删除的工具一律返回
> `tool_not_allowed_for_prefetch`。否则 `execute_code(tool_calls=[send_email...])` 会成为绕过
> `ToolConfirmation` 的万能入口。

### 时间下限保护

`code_interpreter` 的超时保留历史下限（`_TIMEOUT_FLOORS`：`execute_timeout_seconds >= 3600`、`sandbox_timeout_seconds >= 86400`），在 `resolve_runtime` 中钳制——对齐迁移前 `read_positive_int_env(..., minimum=default)` 的行为。

## 7. 接入新沙箱：沿主干延伸（三步）

新增一个沙箱后端**无需改动任何消费方**，只需：

1. 在 `sandbox_runtime_entity.py` 的 `BACKENDS` 加一个后端名常量；
2. 在 `CAPABILITY_BACKENDS` 里把它挂到对应能力域；
3. 在 `factory.py` 写一个 `builder(runtime) -> 句柄 | None` 并 `register_sandbox_backend(名字, builder)`；
   （如新后端有自己的配置键，再在 `SandboxConfigService._ALLOWED_CONFIG_KEYS` / `_ALLOWED_CREDENTIAL_KEYS` 与 `_BACKEND_LABELS` 登记，并在 `_evaluate` 加可用性判定分支。）

Admin 端与全部消费方自动识别新后端（前端按 `overview.backends` 渲染候选项，配置键按白名单回显）。

> 实测范例：`tencent_scf` 即按上述三步接入（2026-10-08），消费方仅把 `isinstance(handle, HttpSandboxHandle)`
> 放宽为 `isinstance(handle, RemoteExecHandle)`，其余零改动。

## 8. 安全：本地兜底执行默认关闭 + 受限子进程隔离（S5）

`SkillSandboxExecutor._execute_skill_locally` 会在服务端就地执行第三方 `skill.py`，历史上在"沙箱未配置"时被**静默当作兜底**执行——既绕过隔离，又通过 `_apply_bundle_env` 污染进程级 `os.environ`。

现状处置（**已实现**）：

- 本地兜底执行**默认关闭**；仅当 `skill_exec` 能力域配置显式开启 `allow_local_exec = true` 时才可用。
- 未启用且未显式开启 → 抛 `FailException("技能沙箱不可用：…")`，**明确告知未开通**，不再静默裸跑。
- 开启后也**不再在 API 进程内 `exec_module`**，改为**受限子进程执行**（`subprocess.Popen`）：
  - **独立临时工作目录**：`tempfile.TemporaryDirectory(prefix="skill_local_")`，退出即清理；`HOME`/`TMPDIR` 指向该目录。
  - **独立进程组**：`start_new_session=True`；超时用 `os.killpg(SIGKILL)` **整组强杀**（含其 fork 出的后代），不会留下僵尸树。
  - **子进程内 setrlimit（best-effort）**：CPU(`RLIMIT_CPU` 60s) / 地址空间(`RLIMIT_AS` 1 GiB) / 单文件(`RLIMIT_FSIZE` 64 MiB) / 进程数(`RLIMIT_NPROC` 512) / 句柄(`RLIMIT_NOFILE` 256) / 关闭 core dump。常量在 `skill_executor.py` 顶部（`_LOCAL_EXEC_*`），可调。由 runner 在子进程内应用，平台不支持或越权时**忽略而非失败**。
  - **最小化子进程 env**：不继承父进程完整环境，只传白名单（`PATH`/`LANG`/`LC_*`/`SSL_CERT_*`）+ 技能包 env（经 `Popen(env=...)` 注入，**不落盘**）。API 的密钥/连接串不会泄漏给第三方技能代码。
  - **不再污染父进程 `os.environ`**：移除旧的 `_apply_bundle_env` / `_restore_env`。
- `E2bProtocolSandboxBackend`（原 `BaiduCfcSandboxBackend`）不再往 `os.environ` 写凭证：改为 `_scoped_e2b_env()` 上下文管理器，在构造 e2b SDK 的作用域内临时注入并在退出时**严格还原**（原值不存在则删除），不泄漏到父进程。

> **边界（务必明确）**：以上是**故障与资源围栏**，不是安全沙箱——它管资源/崩溃/超时，**管不了**读容器内可读文件、发起网络请求。真正的安全边界仍是远端沙箱（E2B/CFC 或 HTTP 执行服务）。`allow_local_exec` 应仅在无可信远端沙箱、且接受该风险时才开启。

## 9. 迁移与零变化

- 迁移**只建表**；`ensure_default_config()` 在启动时（`app.py` 的 `ensure_*` 序列，`MODE != celery`）幂等补齐各 (capability, backend) 行，并依**当前 env** 推断 active（`E2B_*` 齐 → `baidu_cfc`；`SKILL_SCF_URL`/`SANDBOX_URL` 非占位 → `http_sandbox`；否则 `disabled`），使库内状态与升级前运行时一致。注意：**运行时加载器注册不是 seed**——它是进程级注册，Celery 侧在 `celery_app._ensure_runtime()` 单独执行，勿随 seed 一起限定进程。
- `resolve_runtime` 在**无 DB 记录**时回退 env 判定 → 升级瞬间行为不变。
- 注册表未注册加载器时（脚本 / 单测）`get_sandbox_runtime` 返回 `disabled`，调用方走「未开通」分支（不崩溃、不静默）；**执行进程漏注册会打一次 WARNING**（见 §5「进程注册」），便于第一时间定位断链。

## 10. 沙箱产物回收（深思考 / execute_code 共用同一实现）

沙箱里生成的文件必须回到平台文件中心才算「交付给用户」——否则文件随沙箱销毁而丢失
（历史缺陷：`execute_code` 生成的文件**完全没有回传通道**，且沙箱从不关闭，一直挂到
`sandbox_timeout_seconds`=24h 才被回收）。

**唯一实现**：`api/internal/core/agent/sandbox_artifact_collector.py`。深思考与
`execute_code` 只做编排（发时间线事件 / 组装工具返回值），扫描、下载、入库的**机制**
全部收敛在此——两处各写一套必然漏改一处（呼应「单一权威入口」）。

链路：

```
执行前  prepare_artifact_markers(backend, roots=候选目录, marker_name)
          └─ 在 {base}/artifacts、/mnt/data 逐个 mkdir + 建 .yujianwo_artifact_marker_* 标记
执行    backend.execute(command)                      ← 命令跑完，文件已落盘
扫描    scan_artifacts(backend, roots, marker_paths_by_root=..., max_depth=...)
          ├─ 主扫描：任务专属目录 /workspace|/home/user|/tmp|/mnt/data/artifacts[/{task_id}] 全量
          └─ 兜底：模型写到产物目录之外时，用 `find -newer <marker>` 只取本次新增文件
                 （未成功打标记的目录不扫，避免把模板自带的旧文件误收成产物）
下载+入库  download_and_persist_artifacts(backend, account_id=..., paths=...)
          └─ 逐文件 download_files([path]) → FileCenterService.save_generated_asset(
                 folder="artifacts"）→ 文件中心「产物/」目录、source="artifact"、计配额
```

| 函数 | 职责 |
| --- | --- |
| `resolve_artifact_root(backend, task_id)` | 探测第一个可写的产物根 `{base}/artifacts/{task_id}`，全不可写回退默认 |
| `prepare_artifact_markers(...)` | 执行前打标记；返回 `{root: marker_path}`（只含创建成功的） |
| `scan_artifacts(...)` | 返回 `ArtifactScanResult(paths, failed, error)`——**区分「扫描失败」与「确实没有新文件」**，消费方据此如实报错 |
| `download_and_persist_artifacts(...)` | 逐个下载 + 入库；返回 `ArtifactPersistResult(artifacts, failures)`，单文件失败不中断整批 |
| `persist_sandbox_file(...)` | 单个文件入库（文件名取沙箱内 basename，MIME 按扩展名推断） |

**上限**（`MAX_ARTIFACT_COUNT`=20 个 / `MAX_ARTIFACT_BYTES`=50MB）：超限只跳过并记入
`failures`，避免数据集、依赖包之类的大文件把 API 进程内存打爆。逐文件下载而非整批，
同样为了控制单次内存峰值。

**消费方接线**：

| 消费方 | 产物去向 | 失败如何呈现 |
| --- | --- | --- |
| 深思考（`DeepThinkingAgent._collect_artifacts`） | 时间线 `DEEP_ARTIFACT_CREATED` 事件 + 消息附件 | 逐个失败出 `deep_step` 错误事件（扫描失败、下载失败、入库失败分别措辞） |
| `execute_code` | 工具返回值 `artifacts` 数组 → 助手/App 装配的 `extract_output_artifacts` 提取为消息附件；前端 `extractArtifactsFromToolObservation` 同步上屏 | 工具返回值 `artifact_failures`（`[{path, error}]`）；**命令本身的执行结果不受影响** |

**已知边界（务必明确）**：

- **无账号上下文不回收**：`RemoteExecHandle` 系列后端（`http_sandbox` / `tencent_scf`）
  没有文件系统语义，不可能回收；工具未拿到 `account_id` 时同样跳过（不静默假装成功，
  深思考记 `缺少账号上下文`，`execute_code` 则不打标记、不扫描）。
- **跨调用不保留文件**：`execute_code` 每次调用新建沙箱、执行完即销毁，多步操作必须在
  同一条命令内完成。工具描述已把「产物请写入 `~/artifacts`」与「写入与运行要在同一条
  命令里完成」告知模型。
- 产物收集是**增值能力而非主链路**：任何一步失败都不得让命令结果丢失。

### 10.1 输入文件注入（文件中心 → 沙箱，2026-10-19）

产物回收的反向链路：`execute_code` 的 `input_files`（文件中心 `entry_id` 列表，≤10 个）
在执行前由平台写入沙箱 **`/home/user/inputs/<原文件名>`**，脚本可直接读取处理。

- **顺序保证**：注入发生在 `prepare_artifact_markers` **之前**——产物标记只认其后新增的
  文件，输入文件不会被误收为产物；注入目录本身也不在产物根（`*/artifacts`、`/mnt/data`）内。
- **能力边界**：仅支持具备 `upload_files` 的沙箱后端（E2B 协议族）；不支持时明确报错
  （不静默跳过）。文件名做 basename 与路径穿越清洗。
- **返回**：工具结果 `input_files` 给出实际路径与大小，模型据此在命令里引用。

> 前端与消息装配侧：`extract_output_artifacts`（`api/internal/lib/helper.py`）同时认
> `artifact`（单条，兼容既有工具）与 `artifacts`（多条，本项目的新工具约定）；
> 前端 `extractArtifactsFromToolObservation`（`ui/src/shared/views/chat-output.ts`）
> 与之同语义，保证「工具同步就绪的产物」在对话里立刻可见、无需等异步回填。

