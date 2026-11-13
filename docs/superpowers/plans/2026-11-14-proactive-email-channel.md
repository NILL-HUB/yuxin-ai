# 主动式 Agent 邮件通道（通知 + 回复驱动）实施计划

> 日期：2026-11-14 ・ 状态：已落地（163 端到端自测通过）
> 目标：小钰的主动动态除站内/WS 外，增加**邮件通知**；用户直接回复邮件即可让小钰继续干活。

## 1. 范围

1. **发**：主动动态（L2 起）投递时，若账号绑定邮箱且开关开启，发送通知邮件；
2. **收**：定时 IMAP 拉取系统邮箱未读邮件，匹配系统发出的通知，校验回复人，把正文投递为一次对话 run；
3. **闭环**：小钰执行完成后，把结果（或确认）回复到同一邮件线程（可选，先做「已收到并开始处理」+ 结果摘要）。

## 2. 数据模型（新表）

`proactive_email_outbox`
- `id` (uuid pk)
- `account_id` (uuid, FK account)
- `feed_id` (uuid, nullable, proactive_feed.id)
- `conversation_id` / `message_id`（可空，回复投递时复用）
- `to_email` / `subject`
- `message_id`（RFC Message-ID，唯一，用于 In-Reply-To 匹配）
- `token`（主题内短标记 `[XY-xxxxxxxx]`，匹配兜底）
- `status`（sent / replied / failed）
- `sent_at / replied_at / error`

`proactive_email_inbound`
- `id` (uuid pk)
- `message_id`（唯一，去重）
- `account_id` / `outbox_id`
- `from_email` / `subject` / `body_text`
- `status`（processed / ignored / failed）
- `error` / `received_at / processed_at`

迁移：`down_revision = z9c1b2a3d4e5`（当前 head），revision 全局唯一。

## 3. 发送

- 在 `ProactiveDeliveryService.deliver` 增加 `email` 通道（L2 起，旁路失败只记录）；
- 账号邮箱取 `account.email`；开关与 IMAP 参数统一放 `mail_config`（admin 可编辑）；
- 主题：`【钰见我】<动态标题>`；正文含摘要、原因、回复说明；
- 设置 `Reply-To` = 系统发件邮箱、`Message-ID` = 唯一 id、主题带 token；
- 成功写 outbox，`payload["delivery"]["channels"]` 增加 `email`。

## 4. 接收

- Celery beat 每 2 分钟执行 `poll_proactive_email_replies`；
- `imaplib` SSL 连接系统邮箱（`imap_host/port`），163 需发送 `ID` 命令；
- 只处理 UNSEEN；解析 `In-Reply-To`/`References` 匹配 outbox.message_id，兜底主题 token；
- 校验 `From` == outbox.to_email（可配置允许系统发件人做自测）；
- 忽略自动回复（`Auto-Submitted` / `X-Autoreply`）、空正文、无法匹配的邮件（标记 ignored）；
- 命中后：写 inbound（message_id 唯一）、标记已读、创建 ChatRun 并投递 `run_assistant_agent_chat`（新会话，query 为回复正文）；
- 回复正文清洗：HTML→文本、引用历史截断、长度上限。

## 5. 配置（admin 邮件发送配置页）

新增字段（`mail_config.configs`）：
- `imap_host` / `imap_port` / `imap_ssl` / `imap_username` / `imap_password` / `imap_folder`
- `imap_enabled`（开启回复接收轮询）
- `proactive_notify_enabled`（主动动态邮件通知开关）

密码沿用 `******` 掩码契约；读取时同样掩码。

## 6. 测试与验收

1. 单测：主题 token 生成/解析、In-Reply-To 匹配、From 校验、自动回复过滤、正文清洗；
2. 集成（163 自测）：系统邮箱发通知到 163 → IMAP 轮询拉取 → 用 163 回复 → 命中 outbox → 创建 run；检查 run 与消息落库；
3. 真实用户链路：NILL 邮箱为 QQ；系统发通知到 QQ（用户可见），用户回复后由 163 IMAP 接收；如 QQ 授权码不可得，请用户手动回一封验证；
4. 回归：站内/WS 投递不受影响；邮件通道失败不影响动态落库。

## 7. 明确不做（本轮）

- 附件、富文本模板、多收件人、退订链接；
- 管理端可视化 outbox 列表（先用日志/DB 排查）；
- 其他邮件服务商的 IMAP 差异适配（除 163/QQ/通用 SSL）。
