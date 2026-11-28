# 客户端下载入口 / 分销邀请码必填 / 中文用户名与用户ID

- 日期：2026-11-29
- 状态：已完成（2026-11-29）
- 范围：Web 用户端、管理端、登录页、Widget、移动 H5；账号注册/登录；分销开关

## 1. 目标

1. **客户端下载入口**：在所有 Web 端提供好看、可复用的下载入口，覆盖桌面客户端与 Android App；下载信息由后台配置，未配置的平台优雅隐藏。
2. **分销邀请码必填**：`ENABLE_DISTRIBUTION=true` 时，所有自助注册路径都必须填邀请码；关闭时邀请码可选且不再产生新佣金。前端不再显示"选填"。
3. **中文用户名**：支持中文用户名注册与登录；系统自动分配 8 位用户 ID，可作为用户名之外的登录标识；给出可落地的安全约束。

## 2. 现状核查（2026-11-29 实测）

| 项 | 现状 | 结论 |
|---|---|---|
| `orchestration_feature_flag.ENABLE_DISTRIBUTION` | `true` | 开关已开 |
| `GET /auth/login-methods` | `invite_required: true` | 后端已把开关透出给前端 |
| `POST /auth/register/direct` 空邀请码 | 返回"注册需要填写邀请码" | 直注/邮箱注册后端已强制 |
| `POST /auth/register/phone-verify` | `phone_register()` 不校验邀请码 | **漏口**（手机通道开启后暴露） |
| OAuth 首次登录自动建号 | `oauth_service.oauth_login()` 直接 `create_account` | **漏口**（无邀请码绑定入口） |
| 前端邀请码 | 无必填标记、提交前不校验；手机注册表单无邀请码字段 | **体验不一致主因** |
| 佣金结算 | `settle_commission_*` 均先判 `is_enabled()` | 关闭后不再产生新佣金，符合设计 |
| 用户名规则 | 后端 `^[A-Za-z0-9]{3,32}$`；前端同规则 | 中文不可用 |
| 用户ID | 账号表无独立用户ID字段 | 需新增 |
| Web 下载入口 | 只有桌面端自动更新弹窗，无下载按钮 | 需新增 |
| Android APK | 仓库无 APK 产物，`mobile/` 仅 Capacitor 工程 | 下载地址走后台配置 |
| 桌面安装包 | `desktop-updates/` + nginx `/desktop-updates/` 静态目录 | 可由 `update_feed_url/latest.yml` 解析 |

## 3. 关键决策

### 3.1 下载信息（用户未指定 APK 来源，采用推荐方案）

- 扩展既有 `desktop_client_config`（单行 JSONB，免迁移），新增：
  - `download_enabled`：下载入口总开关（默认开）
  - `desktop_download_url` / `desktop_version`：桌面安装包直链与版本（可空）
  - `android_download_url` / `android_version`：Android APK 直链与版本（可空）
- 桌面直链为空且配置了 `update_feed_url` 时，后端读取 `<feed>/latest.yml`（5 分钟缓存）解析版本/文件名/大小，拼出下载地址。
- 公开接口 `GET /client-downloads`（无鉴权）返回可用平台；前端只渲染可用平台，全部不可用时整个入口隐藏。
- 管理端在既有「全局控制 → 桌面客户端」板块增加"客户端下载"字段，不新建平行配置机制。

### 3.2 中文用户名策略（采用推荐方案）

- 允许：中文（CJK 基本区 + 扩展 A + `〇`）、英文字母、数字、`_`、`-`、间隔号 `·`。
- 长度：2–24 个字符；首尾必须是中文或字母/数字。
- 禁止：纯数字（避免与用户ID冲突）、空白、表情、零宽/格式控制字符、仿冒官方名称（管理员/官方/客服/系统/admin/root/support/钰见我/小钰 等）。
- 归一化：Unicode NFKC + `strip`；英文大小写不敏感查重（存储保留用户输入形态）。
- 所有账号（含 OAuth、手机注册、管理员代建）自动分配 8 位数字 `user_no`，唯一索引；生成时避开已有用户名与用户ID，避免登录标识歧义。
- 登录标识：含 `@` 按邮箱；8 位纯数字先查 `user_no`、再兼容查用户名；其他按用户名。用户名本身禁止纯数字，新增账号不存在歧义。
- 安全缓解：控制字符/双向控制符拒绝（防日志注入与展示欺骗）、NFKC（防全角/兼容字符重名）、大小写不敏感查重、保留字黑名单、登录锁定与限流沿用既有逻辑；`user_no` 仅在本人资料/管理端可见，不用于公开页面。

## 4. 实施任务

### 任务 A：分销邀请码必填（前端 + 漏口收口）

后端：
- `AccountService.distribution_invite_required()` 单一判据（复用 `DistributionService.is_enabled()`）。
- `phone_register(..., invite_code="")` 校验邀请码；路由 `POST /auth/register/phone-verify` 透传。
- `phone_register` 改为走 `create_account`，禁止再直接 `Account(...)` 建号（顺带获得 `user_no`/用户名策略）。
- `OAuthService.oauth_login()`：分销开启时，首次登录不允许自动建号，返回明确错误（已有账号仍可登录）。
- 前端：
  - `LoginForm.vue`：邀请码 `required` 动态标记；直注/邮箱注册/手机注册提交前校验；手机注册表单补邀请码输入。
  - `WidgetLoginView.vue`：读取 `login-methods`，同样动态必填 + 校验。
  - i18n zh/en 同步。
- 测试：`test_account_service` 覆盖直注/邮箱/手机空邀请码被拒；`test_oauth_service` 覆盖分销开启时首次建号被拒；前端 Vitest 覆盖空码拦截。

### 任务 B：中文用户名 + 用户ID

后端：
- 新增 `internal/lib/username_policy.py`（唯一权威）：`normalize_username` / `validate_username` / `is_user_no`。
- `AccountService` 删除自有 `USERNAME_PATTERN`，改调策略模块；`auth_schema.py` 去掉重复正则，交由服务层校验。
- `Account` 模型新增 `user_no`（String(16)，唯一索引）；迁移 `down_revision=39b119e69a93`，回填存量账号。
- `create_account` 自动生成 `user_no`；`phone_register` / `admin_customer_user_service.create_customer_user` 统一走 `create_account`。
- `get_account_by_user_no`；`get_account_by_identifier` 支持用户ID；`get_account_by_username` 改大小写不敏感。
- `GET /account` 返回 `username` / `user_no`；`GetCurrentUserResp` 与前端模型同步。
- 测试：策略矩阵（中文/全角/纯数字/空格/表情/保留字/大小写重名）、用户ID生成唯一性、登录标识解析、资料返回。

前端：
- `auth-validation.ts` 与后端策略同步 + 单测。
- 登录占位文案："用户名 / 用户ID / 邮箱"；用户名规则文案更新。
- 设置-个人资料展示用户名与用户ID（可复制）。
- i18n zh/en 同步。

### 任务 C：客户端下载入口

后端：
- `DesktopClientConfigService` 扩展字段与校验、`resolve_downloads()`（含 latest.yml 缓存解析）。
- `GET /client-downloads` 公开路由（`desktop_routes.py`）。
- 测试：配置解析、feed 解析（mock requests）、空配置回退、URL 校验。

管理端：
- `admin-desktop-client-config.ts` 类型扩展；`GlobalControlConfigView.vue` 桌面客户端板块增加下载配置表单。

Web 端：
- 新增 `shared/services/client-downloads.ts`。
- 新增 `shared/components/ClientDownloadButton.vue` + `ClientDownloadDialog.vue`（平台卡片、版本徽章、下载按钮，沿用 `AppButton/AppModal` 与主题 token）。
- 接入：用户端侧边栏底部、管理端侧边栏底部、登录页右下角、Widget 登录页脚注（移动 H5 复用用户端组件）。
- i18n 新模块 `downloads.ts`（zh/en 注册到 index）。
- 测试：接口服务、可达平台过滤、入口隐藏逻辑。

## 5. 风险与边界

- **中文用户名风险**：已用 NFKC + 白名单 + 保留字 + 大小写不敏感查重 + 纯数字禁用收敛；仍无法完全消除"简繁/形近字"视觉混淆（不同码位视为不同名字），属于可接受的产品边界，文档中说明。
- **OAuth 用户**：分销开启时禁止首次自动建号，可能影响存量第三方注册习惯；管理员可在关闭分销时恢复。已有 OAuth 账号不受影响。
- **下载文件体积**：桌面安装包约 400MB，直链下载由 nginx 静态目录承担，不经 API 容器；API 只解析 yml。
- **不新增兼容分支**：本地为离线开发模式，迁移直接改表并回填，不写旧字段回退。

## 6. 验收标准

1. 分销开启：直注/邮箱/手机注册空邀请码均被前端拦截且后端拒绝；OAuth 首次登录被明确拒绝；关闭开关后邀请码可选、佣金不新增。
2. 中文用户名可注册、可用用户名或用户ID登录；8 位用户ID在个人资料可见且唯一；非法字符/纯数字/保留字被拒。
3. 三端 Web 均可见下载入口；后台配置 Android/桌面地址后按钮出现并可下载；未配置平台隐藏；关闭总开关后入口消失。
4. `pytest` 相关用例、`vitest` 相关用例、`api_contract.py check` 均通过。
5. 文档同步：`docs/README.md`（如需新增文档）、架构/模块文档中的账号与下载能力描述更新；`graphify update`。

## 7. 交付入口（已完成）

- 下载信息接口：`GET /client-downloads`（公开无鉴权）
- 下载配置入口：管理端「全局控制 → 桌面客户端 → 客户端下载入口」
- 邀请码必填：`/auth/login-methods` 的 `invite_required` 驱动登录页/Widget 必填；手机注册与 OAuth 首次建号同步收口
- 用户ID登录：`POST /auth/password-login` 的 `identifier` 支持 8 位用户ID；资料页可见并可复制
- 中文用户名：注册/登录全链路；策略单一权威 `api/internal/lib/username_policy.py`
