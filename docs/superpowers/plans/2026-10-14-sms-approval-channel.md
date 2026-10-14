# 短信审批通道实施计划（腾讯云 · 审批聚焦 · 双向短指令）

> 状态:**已挂起待评估（代码侧落地后按用户要求暂停，2026-10-14）**——「未配置即停机」：`SmsService.is_notification_ready` 为唯一启用判据，未就绪时下行/上行/审批页开关三层全静默；后续评估通过后配置通道即启用（上线前置见 §6），P3 5G 消息同挂起。用户决策：①选型腾讯云短信（上行唯一可行）；②首发场景聚焦「审批」；
> ③注册强制手机号要做（与现有注册逻辑结合，**以开关控制**——当前为开发测试关闭了部分验证与注册通道，不得破坏）；
> ④短信通知开关放审批页面，**默认开启**、用户可关闭（对用户无额外成本、只降低漏通知）。
> 依据：2026-10-14 两路调研（仓库架构 + 云厂商/法规现实，见 §7）。

## 1. 范围与定位

- **不做「又一条推送」、不做「短信聊天」**。短信定位 = **决策与反馈通道**：
  - 下行（出站）：**仅审批创建通知**（模板化、低频、高价值）；同一手机号 2 条/天是硬天花板，逐事件推送必被拦截。
  - 上行（入站）：**零歧义决议**（`Y/N/同意/拒绝/好/1/2` 单独出现；**恰一条待决才执行，多条/零条不处理**——防呆在系统侧，用户不需要输短码；2026-10-14 修订）+ **自由文本注入会话**（"XX 需要改进"→ 作为消息进 Agent）+ **防呆忽略**（"B" 之类短乱码静默忽略、不注入）。
  - 半双工：用户可自由说，系统只能模板化说。
- 明确不做：自由文本下行、逐事件通知、阿里云上行（无接口）、5G 消息（留 P3 评估）、把短信塞进 push provider（手机号≠设备令牌，独立服务更干净）。

## 2. 现状地基（调研结论）

| 能力 | 现状 | 本次动作 |
|---|---|---|
| 短信发送 | ✅ `SmsService`（阿里云/腾讯云双 provider、`sms_config` 单行 JSONB、admin 配置页）；**密钥明文**；腾讯 builder 写死单 `{code}` 变量、`SdkAppId` 未传 | 对齐 Fernet 加密；腾讯支持多变量；补「通知模板」配置槽位 |
| 通知挂点 | ✅ `notify_confirmation_required`（WS + 系统推送并排） | 并排加 SMS 第三通道 |
| 审批决议 | ✅ `ToolConfirmationService.confirm/cancel`（幂等：`status != pending` 早退） | 上行回调复用 |
| 消息注入范本 | ✅ 微信/OpenAPI/A2A 适配器；`ApprovalResumeService._dispatch`（后台线程重入 chat） | 自由文本注入照抄 |
| 开关机制 | ✅ `orchestration_feature_flag` 表 + `AUTH_CODES`/`DEFAULTS` + admin 可编辑 | 新开关 `AUTH_REQUIRE_PHONE_AT_REGISTER`（默认关） |
| 用户级开关 | ❌ account 无偏好列 | 新增列 `sms_notify_enabled`（DEFAULT TRUE） |
| 推送 provider 抽象 | ⚠️ `push_service.py` 内 `if provider == "getui"/"umeng"` 硬编码 + 主备二元假设 | 收敛为 provider 发送器表（纯重构，不改变行为） |

## 3. 设计

### 3.1 下行（审批通知）

`SmsNotifyService.send_confirmation_notice(confirmation)`（新服务，独立于 push）：
1. 未配置 / `account.sms_notify_enabled=false` / 无已验证手机号 → 跳过（记录日志）；
2. **频控**：Redis `sms:freq:{account_id}:{YYYYMMDD}`，默认每日上限 5 条（审批低频，上限仅防轰炸/被投诉）；
3. 渲染：模板变量 = ①摘要（≤20 字）②**短码**（confirmation uuid hex 前 6 位）→ 腾讯云多变量模板；
4. 发送失败仅记录（通知是 best-effort，与 push 同策略）。

**双模板策略（2026-10-14 修订）**：恰 1 条待决 → 单条模板（含「回复 Y 同意 / N 拒绝」引导，零歧义可快捷决议）；≥2 条待决 → 聚合提醒模板（「你有 {1} 项操作待确认，请打开 App 处理」，不引导回复）；聚合模板未配置时跳过。两模板均需报备，「回复 Y/N」交互文案属审核灰区须先试审（被拒退化为纯提醒，上行不受影响）。

### 3.2 上行（回复回调 → 决议 / 注入）

- 路由：`POST /sms/tx-callback/<callback_secret>`（公开、无 JWT；secret 存 sms_config，高熵随机；腾讯云「回复回调配置」仅支持 1 个 URL）。
  - 安全：① 路径 secret 校验（常数时间比较）；② 请求体结构校验；③ 手机号必须能反查到账号（`get_account_by_phone`）。
- 解析管线（2026-10-14 修订，见 03 文档 §15.12）：
  1. 决议词（`Y/N/同意/拒绝/好/1/2`…，规范化后完全匹配）→ 目标解析：**恰一条 pending → confirm/cancel；多条/零条 → 不处理**（`ambiguous_multiple_pending` / `no_pending`，绝不猜批哪条）；
  2. 像意见的文本（含中文 ≥3 字 / 多词 ≥6 字符 / ≥12 字符）→ **自由文本注入会话**（`InvokeFrom.SMS`，后台线程仿 `ApprovalResumeService._dispatch`）；
  3. 其余（单字符/短乱码）→ **静默忽略**（`unrecognized_ignored`，不注入）；系统对上行**不逐条回短信**（模板成本/频控），用户可从 App 看到处理结果。

### 3.3 用户开关（审批页）

- 数据：`account.sms_notify_enabled`（迁移新列，DEFAULT TRUE）；
- 接口：`GET /account` 返回该字段 + `POST /account/sms-notify {enabled}`（用户可达）；
- UI：审批中心页头（`ui/src/views/space/approvals/ListView.vue`）加开关（默认开，可关）——**手机 APP 审批页将来复用同一开关与接口**；
- i18n zh/en 同步。

### 3.4 注册手机号（开关控制）

- 新 flag `AUTH_REQUIRE_PHONE_AT_REGISTER`（`orchestration_feature_flag`，默认 **False**=保持现状，开发测试不受影响；生产开启）。
- 开启时：`POST /auth/register/direct`、`POST /auth/register/verify` 必须携带 `phone`+`phone_code`（复用现有手机验证码通道与 `phone_register` 的校验逻辑）；未提供 → 明确错误引导。
- `phone_register` 通道天然满足；邮箱旁路注册（`register/prepare`）同样受该 flag 约束——**规则单一入口**：注册服务内统一校验，避免三处各写一遍。

### 3.5 push provider 收敛（顺带，不改行为）

`push_service.py` 的 `if/elif` 收敛为模块级 `_PROVIDERS: dict[str, sender]`（单一权威），`_credentials_ready`/`send_test`/主备候选链读取同一张表；现有测试必须全绿（等价重构）。

## 4. 数据库与配置变更

- 迁移：`account.sms_notify_enabled BOOLEAN NOT NULL DEFAULT TRUE`（`down_revision` 指向当前 head，单 head 校验）。
- `sms_config` 增键：`notification_template_code`（通知模板 ID）、`callback_secret`（回调路径密钥）；密钥类字段（access_key/access_secret）改用 Fernet 加密（与 push_config 一致，"只增不删"注意历史明文兼容：读取时 `is_encrypted` 判定）。
- admin 短信配置页补两个字段（现有 `AdminSmsConfigView.vue` 扩展，不新建板块）。

## 5. 分阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| **B1 通道基座** | sms_config Fernet + 腾讯多变量 + push provider 收敛 + `SmsNotifyService`（开关/频控/短码）+ 审批通知接入 + 迁移与接口 | 单测（开关/频控/未配置/短码分支）+ push 回归全绿；真机受限（无腾讯云凭证）→ mock HTTP 断言报文 |
| **B2 上行** | 回复回调路由（secret 校验）+ 决议解析（短码匹配 confirm/cancel）+ 自由文本注入（`InvokeFrom.SMS`） | 单测：secret 正反例、短码决议幂等、自由文本注入（mock chat）；真机待腾讯云配置后联调 |
| **B3 开关与注册** | 审批页开关（UI+接口+i18n）+ 注册手机号 flag + 文档 | 前端测试 + i18n parity；注册接口 flag 正反例 |
| **P3（后续评估）** | 5G 消息（按钮式交互） | 不实施 |

## 6. 上线前前置清单（用户侧，代码之外的唯一依赖）

1. 腾讯云短信开通（企业实名）+ **签名报备**（营业执照名称一致）；2. **模板报备**：
   - 审批通知模板（含"回复 Y{2}/N{2}"**交互引导文案——属审核灰区，需先试审**，被拒则退化为"请到 App 处理"，上行仍可用）；
3. 控制台配置「回复回调 URL」为 `https://<域名>/api/sms/tx-callback/<callback_secret>`（需公网可达）；
4. admin 短信配置页填入凭证与两个模板 ID；开启 `AUTH_REQUIRE_PHONE_AT_REGISTER`（择机）；存量用户手机号覆盖率（当前 92/1）需配合绑定引导。

## 7. 调研依据（2026-10-14）

- 仓库：`sms_service.py`（双 provider + 明文配置）、`push_service.py:166-170/211-255`（硬编码 if/elif）、`tool_confirmation_service.py:38-87`（通知挂点）与 `:246-284`（决议）、`account_service.py:1407-1645`（注册族）、`wechat_service.py:100-247`（外部渠道范本，含"回复 1 取结果"先例）、`approval_resume_service.py:79-147`（重入范本）、`auth_switch_service.py`（开关机制）。
- 外部：腾讯云上行=回复回调/PullSmsReplyStatus（每账号 1 个回调 URL）；**阿里云国内无上行 API**；频控=同号 2 条/天（默认）/运营商 10 条/天；价格 0.038–0.047 元/条、上行免费；模板变量 `{数字}`、通知类禁营销、总长 ≤500 字；**工信部 74 号令 2026-05-01 施行**（商业性短信需同意证据+唯一退订文案"拒收请回复 R"+投诉机制）；PIPL 第 16 条（强制收集仅限"提供服务所必需"）。
