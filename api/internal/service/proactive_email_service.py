"""主动式 Agent 邮件通道：外发通知 + 回复接收（单一权威）。

为什么做邮件：APP 推送需要企业资质、短信风控严格且要模板/签名，邮件是当前
最容易落地的可达通道。用户收到「小钰动态」邮件后**直接回复**，回复正文会被
当作一次对话指令交给小钰继续执行。

两条路径：
1. ``notify(item)``：主动动态 L2 起，若 ``proactive_notify_enabled`` 开启且账号
   绑定邮箱，发送通知邮件并落 ``proactive_email_outbox``（记录 Message-ID/token）；
2. ``poll_replies()``：Celery 定时用 IMAP 拉未读，按 ``In-Reply-To``/主题 token
   匹配 outbox，校验回复人，落 ``proactive_email_inbound`` 并触发 chat run。

安全边界：
- 只接受来自 ``outbox.to_email`` 的回复（防止伪造）；
- 忽略自动回复（Auto-Submitted / X-Autoreply / 退信）；
- inbound 以邮件 Message-ID 唯一约束去重（IMAP 重试/重复拉取不会重复执行）；
- 邮件正文只作为对话 query 使用，不执行其中的附件或链接。
"""

from __future__ import annotations

import email
import hashlib
import html as html_lib
import imaplib
import logging
import re
import secrets
from datetime import UTC, datetime
from email.header import decode_header
from email.policy import default as email_policy
from email.utils import parseaddr
from typing import Any
from uuid import UUID, uuid4

from internal.extension.database_extension import db

logger = logging.getLogger(__name__)

_MAILBOX_TOKEN_RE = re.compile(r"\[XY-([A-Za-z0-9_-]{8,64})\]", re.IGNORECASE)
_MAX_REPLY_CHARS = 4000
_OUTBOX_LOOKBACK_DAYS = 14
_AUTO_SUBJECT_HINTS = (
    "自动回复",
    "自动答复",
    "auto-reply",
    "autoreply",
    "out of office",
    "undeliverable",
    "delivery status notification",
    "退信",
)
_QUOTE_MARKERS = (
    "-----原始邮件-----",
    "----- Original Message -----",
    "-----Original Message-----",
    "发件人：",
    "发件人:",
    "From:",
)


class ProactiveEmailService:
    """主动动态邮件通知与回复接收。"""

    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------
    # 发送
    # ------------------------------------------------------------------
    def notify(self, item: Any) -> tuple[bool, str]:
        """给动态归属账号发送通知邮件；返回 (是否成功, 跳过原因)。"""
        from internal.service.mail_config_service import MailConfigService, send_smtp

        try:
            cfg = MailConfigService().get_send_config()
        except Exception:
            logger.warning("读取邮件配置失败", exc_info=True)
            return False, "config_failed"
        if not _truthy(cfg.get("proactive_notify_enabled")):
            return False, "disabled"
        if not str(cfg.get("smtp_host") or "").strip():
            return False, "smtp_not_configured"

        account = self._load_account(getattr(item, "owner_account_id", None))
        to_email = str(getattr(account, "email", "") or "").strip() if account else ""
        if not to_email:
            return False, "no_email"
        # 只有**已验证**的邮箱才能接收可执行通知：否则任何人都能把别人的邮箱
        # 填进账号设置，再伪造回复驱动 Agent（账号归属与授权边界，2026-11-14）。
        if not getattr(account, "email_verified_at", None):
            return False, "email_unverified"

        # 128 bit 随机 token：**只放在隐藏邮件头** X-Yujianwo-Thread 中，
        # 不再写进主题（主题带 token 既丑又随转发泄露，2026-11-14 按产品要求调整）。
        # 匹配主路径是 References 线程链，隐藏头是辅助。
        token = secrets.token_hex(16)
        message_id = f"<proactive-{uuid4().hex}@{self._mail_domain(cfg)}>"
        title = str(getattr(item, "title", "") or "小钰有新动态").strip()
        subject = f"【钰见我·小钰动态】{title[:80]}"
        body = self._render_body(item)
        html = self._render_notification_html(item)
        reply_to = str(cfg.get("default_sender") or cfg.get("username") or "").strip()

        try:
            send_smtp(
                cfg,
                recipients=[to_email],
                subject=subject,
                body=body,
                html=html,
                headers={
                    "Message-ID": message_id,
                    "Reply-To": reply_to,
                    "X-Yujianwo-Thread": token,
                },
            )
        except Exception as exc:  # 旁路失败：不影响动态本身
            logger.warning("主动动态邮件发送失败 account=%s", account.id, exc_info=True)
            self._record_outbox(
                item=item,
                account_id=getattr(account, "id", None),
                to_email=to_email,
                subject=subject,
                message_id=message_id,
                token=token,
                status="failed",
                error=str(exc)[:500],
            )
            return False, "send_failed"

        self._record_outbox(
            item=item,
            account_id=getattr(account, "id", None),
            to_email=to_email,
            subject=subject,
            message_id=message_id,
            token=token,
            status="sent",
            error="",
        )
        return True, ""

    # ------------------------------------------------------------------
    # 接收
    # ------------------------------------------------------------------
    def poll_replies(self, *, limit: int = 30) -> dict:
        """拉取系统邮箱未读回复；命中则创建 chat run 交给小钰。"""
        from internal.service.mail_config_service import MailConfigService

        cfg = MailConfigService().get_send_config()
        if not _truthy(cfg.get("imap_enabled")):
            return {"skipped": "imap_disabled"}
        if not str(cfg.get("imap_host") or "").strip():
            return {"skipped": "imap_not_configured"}

        try:
            conn = self._connect_imap(cfg)
        except Exception:
            logger.warning("IMAP 连接/登录失败", exc_info=True)
            return {"error": "imap_connect_failed"}

        processed = 0
        ignored = 0
        failed = 0
        try:
            conn.select(str(cfg.get("imap_folder") or "INBOX"))
            typ, data = conn.uid("SEARCH", None, "UNSEEN")
            if typ != "OK":
                return {"error": "imap_search_failed"}
            uids = (data[0] or b"").split()[: max(1, int(limit))]
            for uid in uids:
                try:
                    typ, msg_data = conn.uid("FETCH", uid, "(RFC822)")
                    raw = b""
                    for part in msg_data or []:
                        if isinstance(part, tuple) and len(part) >= 2:
                            raw = part[1]
                            break
                    if not raw:
                        continue
                    outcome = self._handle_message(raw)
                    if outcome == "processed":
                        processed += 1
                    elif outcome == "ignored":
                        ignored += 1
                    else:
                        failed += 1
                except Exception:
                    failed += 1
                    logger.warning("处理单封回复失败 uid=%s", uid, exc_info=True)
                finally:
                    # 无论成功/忽略/失败都标记已读：坏邮件不能在每轮轮询里重复处理
                    try:
                        conn.uid("STORE", uid, "+FLAGS", "(\\Seen)")
                    except Exception:
                        logger.warning("标记邮件已读失败 uid=%s", uid)
        finally:
            try:
                conn.logout()
            except Exception:
                pass

        return {
            "scanned": len(uids) if "uids" in locals() else 0,
            "processed": processed,
            "ignored": ignored,
            "failed": failed,
        }

    # ------------------------------------------------------------------
    # 单封邮件处理
    # ------------------------------------------------------------------
    def _handle_message(self, raw: bytes) -> str:
        """返回 processed / ignored / duplicate / failed。"""
        from internal.model import Account, ProactiveEmailInbound, ProactiveEmailOutbox

        msg = email.message_from_bytes(raw, policy=email_policy)
        message_id = str(msg.get("Message-ID") or "").strip()
        if not message_id:
            message_id = f"<sha1-{hashlib.sha1(raw).hexdigest()}@local>"

        if (
            self.session.query(ProactiveEmailInbound.id)
            .filter(ProactiveEmailInbound.message_id == message_id)
            .first()
            is not None
        ):
            return "duplicate"

        from_email = _extract_from_email(str(msg.get("From") or ""))
        subject = _decode_header(str(msg.get("Subject") or ""))
        body_text = self._extract_body(msg)

        # 自动回复 / 退信：记录 ignored，绝不触发 agent
        auto_submitted = str(msg.get("Auto-Submitted") or "").strip().lower()
        autoreply = str(msg.get("X-Autoreply") or "").strip()
        precedence = str(msg.get("Precedence") or "").strip().lower()
        subject_lower = subject.lower()
        if (
            (auto_submitted and auto_submitted != "no")
            or autoreply
            or precedence in {"bulk", "auto_reply", "junk"}
            or any(hint in subject_lower for hint in _AUTO_SUBJECT_HINTS)
        ):
            self._record_inbound(
                message_id=message_id,
                account_id=None,
                outbox_id=None,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="auto_reply",
            )
            return "ignored"

        outbox = self._match_outbox(msg=msg, subject=subject)
        if outbox is not None and message_id and message_id == str(
            outbox.message_id_header or ""
        ).strip():
            # 我们**自己发出的那封通知**（用户邮箱里也会收到、或系统邮箱自测场景）
            # 绝不是回复：Message-ID 与 outbox 记录相同即忽略，否则会把通知正文
            # 当成用户指令再执行一遍（2026-11-14 实测）。
            self._record_inbound(
                message_id=message_id,
                account_id=outbox.account_id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="self_sent_notification",
            )
            return "ignored"
        if outbox is not None:
            # 小钰自己的回信（<agent-reply-...>）与系统发件人发出的邮件都不是用户回复。
            # 163 自测时回信会落回同一收件箱：若不拦截，系统会把回信当新指令再执行、
            # 再回信，形成「自己回复自己」的无限循环（2026-11-14 实测大量重复邮件）。
            if message_id.startswith("<agent-reply-") or (
                str(outbox.last_agent_message_id or "").strip() == message_id
            ):
                self._record_inbound(
                    message_id=message_id,
                    account_id=outbox.account_id,
                    outbox_id=outbox.id,
                    from_email=from_email,
                    subject=subject,
                    body_text=body_text,
                    status="ignored",
                    error="self_sent_agent_reply",
                )
                return "ignored"
            try:
                from internal.service.mail_config_service import MailConfigService

                cfg = MailConfigService().get_send_config()
                system_sender = str(
                    cfg.get("default_sender") or cfg.get("username") or ""
                ).strip().lower()
            except Exception:
                system_sender = ""
            if system_sender and from_email == system_sender:
                self._record_inbound(
                    message_id=message_id,
                    account_id=outbox.account_id,
                    outbox_id=outbox.id,
                    from_email=from_email,
                    subject=subject,
                    body_text=body_text,
                    status="ignored",
                    error="self_sent_sender",
                )
                return "ignored"
        if outbox is None:
            self._record_inbound(
                message_id=message_id,
                account_id=None,
                outbox_id=None,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="unmatched",
            )
            return "ignored"

        expected = str(outbox.to_email or "").strip().lower()
        if expected and from_email != expected:
            self._record_inbound(
                message_id=message_id,
                account_id=outbox.account_id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="from_mismatch",
            )
            return "ignored"

        # 同一主题允许多轮往返：用户回复 → 小钰执行并回信 → 用户继续回复，
        # 直到用户主动不回复。这里**不做**「一封通知只执行一次」的门禁——
        # 那会把正常的多轮对话截断成单次任务（2026-11-14 按产品要求调整）。
        # 防滥用改由突发限流承担（短时间高频才判定异常）。

        account = (
            self.session.query(Account)
            .filter(Account.id == outbox.account_id)
            .one_or_none()
        )
        if account is None:
            self._record_inbound(
                message_id=message_id,
                account_id=outbox.account_id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="failed",
                error="account_missing",
            )
            return "failed"
        # 只有已验证邮箱才具备“发指令”的资格：未验证邮箱可被任意填写，
        # 不能作为账号归属与授权依据。
        if not getattr(account, "email_verified_at", None):
            self._record_inbound(
                message_id=message_id,
                account_id=account.id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="email_unverified",
            )
            return "ignored"
        # 突发限流：正常多轮对话不受总次数限制，只有「短时间高频」才判定异常。
        allowed, quota_reason = self._consume_reply_quota(account.id)
        if not allowed:
            self._record_inbound(
                message_id=message_id,
                account_id=account.id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error=quota_reason,
            )
            return "ignored"

        text = self._strip_quoted(body_text)
        if not text:
            self._record_inbound(
                message_id=message_id,
                account_id=outbox.account_id,
                outbox_id=outbox.id,
                from_email=from_email,
                subject=subject,
                body_text=body_text,
                status="ignored",
                error="empty_body",
            )
            return "ignored"

        # 邮件认证结果只记录不强制：163/QQ 等个人邮箱的转发链常常缺失
        # Authentication-Results，强制会导致真实回复被误杀；但它必须可追溯。
        auth_results = str(
            msg.get("Authentication-Results") or msg.get("Received-SPF") or ""
        ).strip()
        logger.info(
            "邮件回复命中 outbox=%s account=%s from=%s auth=%s",
            outbox.id,
            account.id,
            from_email,
            auth_results[:200] or "(no auth header)",
        )

        inbound = self._record_inbound(
            message_id=message_id,
            account_id=account.id,
            outbox_id=outbox.id,
            from_email=from_email,
            subject=subject,
            body_text=text,
            status="processed",
            error="",
        )
        if inbound is None:
            return "duplicate"

        outbox.status = "replied"
        outbox.replied_at = _utcnow()
        outbox.turn_count = int(outbox.turn_count or 0) + 1
        outbox.last_inbound_message_id = message_id
        self.session.add(outbox)
        self.session.commit()

        try:
            self._trigger_agent(account=account, text=text, outbox=outbox)
        except Exception as exc:
            inbound.status = "failed"
            inbound.error = f"run_dispatch_failed: {str(exc)[:400]}"
            inbound.processed_at = _utcnow()
            self.session.add(inbound)
            self.session.commit()
            logger.warning("邮件回复投递 Agent 失败 outbox=%s", outbox.id, exc_info=True)
            return "failed"
        inbound.processed_at = _utcnow()
        self.session.add(inbound)
        self.session.commit()
        return "processed"

    def _trigger_agent(self, *, account, text: str, outbox) -> str:
        """把回复正文作为一次对话 run 投递给小钰。"""
        from internal.task.assistant_agent_tasks import run_assistant_agent_chat

        from app.http.module import injector
        from internal.service.chat_run_service import ChatRunService

        run_service = injector.get(ChatRunService)
        run = run_service.create(account.id)
        run_id = str(run.get("run_id") or "")
        conversation_id = str(outbox.conversation_id or "").strip()
        run_service.set_request(
            run_id, query=text, conversation_id=conversation_id
        )
        run_assistant_agent_chat.delay(
            run_id,
            str(account.id),
            {
                "query": text,
                "conversation_id": conversation_id,
                "image_urls": [],
                "device_id": None,
                "reasoning_effort": "",
                "resume": False,
                "new_conversation": not bool(conversation_id),
                "work_item_id": "",
                # 邮件线程上下文：run 完成后由任务回信给用户，用户可继续回复。
                "email_outbox_id": str(outbox.id),
                "email_reply_to": str(outbox.last_inbound_message_id or ""),
                "email_token": str(outbox.token or ""),
                "email_subject": str(outbox.subject or ""),
            },
        )
        logger.info(
            "邮件回复已投递 Agent run=%s account=%s outbox=%s",
            run_id,
            account.id,
            outbox.id,
        )
        return run_id

    # ------------------------------------------------------------------
    # 匹配与解析
    # ------------------------------------------------------------------
    def send_agent_reply(
        self,
        *,
        outbox_id,
        answer: str = "",
        error: str = "",
        conversation_id: str = "",
        reply_to: str = "",
    ) -> bool:
        """小钰完成邮件任务后，把结果回信到同一邮件线程。

        用户收到回信后可直接继续回复，形成「小钰报告 → 用户回复 → 小钰执行并回信」
        的多轮闭环；匹配主路径是 References / 隐藏头 ``X-Yujianwo-Thread``，
        主题里的旧版 ``[XY-token]`` 会在回信前清洗掉（用户不可见）。
        """
        from internal.model import ProactiveEmailOutbox
        from internal.service.mail_config_service import MailConfigService, send_smtp

        outbox = None
        try:
            outbox = (
                self.session.query(ProactiveEmailOutbox)
                .filter(ProactiveEmailOutbox.id == UUID(str(outbox_id)))
                .one_or_none()
            )
        except Exception:
            logger.warning("读取邮件 outbox 失败 outbox=%s", outbox_id, exc_info=True)
        if outbox is None:
            return False

        cfg = MailConfigService().get_send_config()
        if not str(cfg.get("smtp_host") or "").strip():
            return False
        to_email = str(outbox.to_email or "").strip()
        if not to_email:
            return False

        text = str(answer or "").strip()
        if not text:
            text = "这次执行没有产出文字结果。"
            if error:
                text += f"\n原因：{str(error)[:300]}"
        max_chars = 8000
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n（内容较长，其余结果请在应用内查看）"

        subject = self._clean_reply_subject(outbox.subject)
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        token = str(outbox.token or "").strip()

        message_id = f"<agent-reply-{uuid4().hex}@{self._mail_domain(cfg)}>"
        headers = {
            "Message-ID": message_id,
            "Reply-To": str(cfg.get("default_sender") or cfg.get("username") or ""),
        }
        if token:
            # token 只放隐藏头，不进主题（避免泄露/难看）；匹配主路径是 References。
            headers["X-Yujianwo-Thread"] = token
        # 优先串到「触发本次 run 的那封用户邮件」：并发/连续多封回复时，
        # outbox.last_inbound_message_id 会被后一封覆盖，直接用它会把多封回信
        # 错挂到同一封用户邮件下（2026-11-14 实测）。
        reply_to = str(reply_to or outbox.last_inbound_message_id or "").strip()
        thread_root = str(outbox.message_id_header or "").strip()
        if reply_to:
            headers["In-Reply-To"] = reply_to
        elif thread_root:
            headers["In-Reply-To"] = thread_root
        # References 同时带「线程根（首封通知）」与「触发邮件」：
        # 用户回复小钰回信时，客户端会继承 References，系统靠线程根匹配回 outbox。
        references = " ".join(x for x in (thread_root, reply_to) if x)
        if references:
            headers["References"] = references

        html = self._render_markdown_html(text)
        # 纯文本 part 也必须是「去标记后的正文」：QQ 等客户端展示 text/plain 时，
        # 直接把 markdown 原文塞进去会露出 `**`、`##`、反引号（2026-11-14 实测）。
        plain = self._markdown_to_plain(text) or text
        try:
            send_smtp(
                cfg,
                recipients=[to_email],
                subject=subject,
                body=plain,
                html=html,
                headers=headers,
            )
        except Exception:
            logger.warning("小钰邮件回信发送失败 outbox=%s", outbox.id, exc_info=True)
            return False

        outbox.last_agent_message_id = message_id
        if conversation_id and not outbox.conversation_id:
            try:
                outbox.conversation_id = UUID(str(conversation_id))
            except (ValueError, TypeError):
                pass
        self.session.add(outbox)
        self.session.commit()
        logger.info(
            "小钰邮件回信已发送 outbox=%s turn=%s to=%s",
            outbox.id,
            outbox.turn_count,
            to_email,
        )
        return True

    @staticmethod
    def _clean_reply_subject(subject: str) -> str:
        """清洗旧版主题里的 ``[XY-token]``，避免回信主题把 token 又带回给用户。

        新建通知已不再往主题写 token；但历史 outbox 的 subject 仍带着它，
        ``Re: <subject>`` 会原样继承——所以回信前必须按同一模式清洗一次。
        """
        text = _MAILBOX_TOKEN_RE.sub("", str(subject or ""))
        text = re.sub(r"\s{2,}", " ", text).strip()
        return text.strip(" -_|") or "小钰动态"

    def _match_outbox(self, *, msg, subject: str):
        from internal.model import ProactiveEmailOutbox

        references = " ".join(
            [
                str(msg.get("In-Reply-To") or ""),
                str(msg.get("References") or ""),
            ]
        )
        recent = (
            self.session.query(ProactiveEmailOutbox)
            .filter(
                ProactiveEmailOutbox.sent_at
                >= _utcnow() - _timedelta(days=_OUTBOX_LOOKBACK_DAYS)
            )
            .order_by(ProactiveEmailOutbox.sent_at.desc())
            .limit(200)
            .all()
        )
        if references:
            for outbox in recent:
                header = str(outbox.message_id_header or "").strip()
                if header and header in references:
                    return outbox
        # 隐藏线程头：部分客户端回复时保留自定义头（主路径是 References，头是辅助）。
        thread_token = str(msg.get("X-Yujianwo-Thread") or "").strip().lower()
        if thread_token:
            for outbox in recent:
                if str(outbox.token or "").lower() == thread_token:
                    return outbox
        # 旧邮件主题 token 兜底（新邮件不再带，仅兼容尚未闭环的历史线程）。
        match = _MAILBOX_TOKEN_RE.search(subject or "")
        if match:
            token = match.group(1).lower()
            for outbox in recent:
                if str(outbox.token or "").lower() == token:
                    return outbox
        return None

    @staticmethod
    def _extract_body(msg) -> str:
        """提取纯文本正文（优先 text/plain，HTML 退化为去标签文本）。"""
        plain_parts: list[str] = []
        html_parts: list[str] = []
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                if part.get_content_disposition() == "attachment":
                    continue
                try:
                    payload = part.get_payload(decode=True) or b""
                    text = payload.decode(
                        part.get_content_charset() or "utf-8", errors="replace"
                    )
                except Exception:
                    continue
                if ctype == "text/plain":
                    plain_parts.append(text)
                elif ctype == "text/html":
                    html_parts.append(text)
        else:
            try:
                payload = msg.get_payload(decode=True) or b""
                text = payload.decode(
                    msg.get_content_charset() or "utf-8", errors="replace"
                )
            except Exception:
                text = ""
            if msg.get_content_type() == "text/html":
                html_parts.append(text)
            else:
                plain_parts.append(text)

        if plain_parts:
            return "\n".join(plain_parts).strip()
        if html_parts:
            html = "\n".join(html_parts)
            html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
            html = re.sub(r"(?i)<br\s*/?>", "\n", html)
            html = re.sub(r"(?i)</p>", "\n", html)
            html = re.sub(r"<[^>]+>", " ", html)
            html = (
                html.replace("&nbsp;", " ")
                .replace("&amp;", "&")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
            )
            return re.sub(r"\n{3,}", "\n\n", html).strip()
        return ""

    @staticmethod
    def _strip_quoted(text: str) -> str:
        """截掉回复里的引用历史，只留用户本次输入。"""
        cleaned = str(text or "").replace("\r\n", "\n").strip()
        for marker in _QUOTE_MARKERS:
            index = cleaned.find(marker)
            if index > 0:
                cleaned = cleaned[:index]
                break
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return cleaned[:_MAX_REPLY_CHARS]

    # ------------------------------------------------------------------
    # 基础设施
    # ------------------------------------------------------------------
    @staticmethod
    def _consume_reply_quota(
        account_id, *, per_minute: int = 6, per_ten_minutes: int = 40
    ) -> tuple[bool, str]:
        """突发限流：正常多轮对话不受总次数限制，只有短时间高频才判定异常。

        阈值：1 分钟 >6 次 或 10 分钟 >40 次 → 拒绝并标记 burst_limited_*。
        正常「用户回复 → 小钰回信」一轮只消耗 1 次，6 次/分钟足够 6 轮快速往返；
        不设「每小时 N 次」的硬上限，避免正常长对话被截断。
        Redis 不可用时放行（可用性优先），但记录告警。
        """
        try:
            from internal.extension.redis_extension import redis_client

            key_1m = f"proactive_email:burst:1m:{account_id}"
            key_10m = f"proactive_email:burst:10m:{account_id}"
            count_1m = int(redis_client.incr(key_1m))
            if count_1m == 1:
                redis_client.expire(key_1m, 60)
            count_10m = int(redis_client.incr(key_10m))
            if count_10m == 1:
                redis_client.expire(key_10m, 600)
            if count_1m > per_minute:
                return False, "burst_limited_1m"
            if count_10m > per_ten_minutes:
                return False, "burst_limited_10m"
            return True, ""
        except Exception:
            logger.warning("邮件回复突发限流检查失败（放行）", exc_info=True)
            return True, ""

    def _connect_imap(self, cfg: dict):
        host = str(cfg.get("imap_host") or "").strip()
        port = int(cfg.get("imap_port") or 993)
        use_ssl = _truthy(cfg.get("imap_ssl", True))
        username = str(
            cfg.get("imap_username") or cfg.get("username") or ""
        ).strip()
        password = str(
            cfg.get("imap_password") or cfg.get("password") or ""
        ).strip()
        if use_ssl:
            conn = imaplib.IMAP4_SSL(host, port)
        else:
            conn = imaplib.IMAP4(host, port)
            conn.starttls()
        conn.login(username, password)
        # 163 要求先发 ID 命令，否则 SELECT 会报 "Unsafe Login"
        if "163.com" in host.lower():
            try:
                imaplib.Commands.setdefault(
                    "ID", ("NONAUTH", "AUTH", "SELECTED")
                )
                typ, dat = conn._simple_command(
                    "ID",
                    '("name" "yujianwo" "version" "1.0.0" "vendor" "yujianwo")',
                )
                conn._untagged_response(typ, dat, "ID")
            except Exception:
                logger.warning("163 IMAP ID 命令发送失败（继续尝试读取）", exc_info=True)
        return conn

    def _load_account(self, account_id):
        from internal.model import Account

        if not account_id:
            return None
        try:
            return (
                self.session.query(Account)
                .filter(Account.id == account_id)
                .one_or_none()
            )
        except Exception:
            logger.warning("读取邮件通知账号失败 account=%s", account_id, exc_info=True)
            return None

    def _record_outbox(
        self,
        *,
        item,
        account_id,
        to_email: str,
        subject: str,
        message_id: str,
        token: str,
        status: str,
        error: str,
    ) -> None:
        from internal.model import ProactiveEmailOutbox

        try:
            row = ProactiveEmailOutbox(
                account_id=account_id,
                feed_id=getattr(item, "id", None),
                conversation_id=getattr(item, "conversation_id", None),
                to_email=to_email,
                subject=subject,
                message_id_header=message_id,
                token=token,
                status=status,
                error=error,
            )
            self.session.add(row)
            self.session.commit()
        except Exception:
            logger.warning("记录主动邮件 outbox 失败", exc_info=True)
            self.session.rollback()

    def _record_inbound(
        self,
        *,
        message_id: str,
        account_id,
        outbox_id,
        from_email: str,
        subject: str,
        body_text: str,
        status: str,
        error: str,
    ):
        from internal.model import ProactiveEmailInbound

        try:
            row = ProactiveEmailInbound(
                message_id=message_id,
                account_id=account_id,
                outbox_id=outbox_id,
                from_email=from_email,
                subject=subject[:512],
                body_text=body_text,
                status=status,
                error=error,
                processed_at=_utcnow() if status in {"processed", "ignored"} else None,
            )
            self.session.add(row)
            self.session.commit()
            return row
        except Exception as exc:
            self.session.rollback()
            # 并发/重复：唯一约束冲突视为 duplicate
            if "proactive_email_inbound_message_id" in str(exc) or "duplicate" in str(exc).lower():
                return None
            logger.warning("记录 inbound 邮件失败", exc_info=True)
            raise

    @staticmethod
    def _render_body(item) -> str:
        title = str(getattr(item, "title", "") or "").strip() or "小钰有新动态"
        summary = str(getattr(item, "summary", "") or "").strip()
        reason = str(getattr(item, "reason", "") or "").strip()
        priority = str(getattr(item, "priority", "") or "normal").strip()
        lines = [
            "你好，小钰有一件新动态：",
            "",
            f"【{title}】",
        ]
        if summary:
            lines += ["", summary]
        if reason:
            lines += ["", f"为什么现在告诉你：{reason}"]
        lines += [
            "",
            "——",
            "直接回复这封邮件，回复内容会作为指令交给小钰继续处理。",
            f"优先级：{priority}",
        ]
        return "\n".join(lines)

    @classmethod
    def _render_notification_html(cls, item) -> str:
        """通知邮件的品牌化 HTML（纯文本走 `_render_body` 作为 fallback）。"""
        title = html_lib.escape(
            str(getattr(item, "title", "") or "小钰有新动态").strip()
        )
        summary = html_lib.escape(
            str(getattr(item, "summary", "") or "").strip()
        ).replace("\n", "<br>")
        reason = html_lib.escape(
            str(getattr(item, "reason", "") or "").strip()
        ).replace("\n", "<br>")
        priority = html_lib.escape(str(getattr(item, "priority", "") or "normal").strip())
        parts = []
        if summary:
            parts.append(f'<p style="margin:0 0 14px;">{summary}</p>')
        if reason:
            parts.append(
                '<p style="margin:0 0 14px;color:#6b7280;font-size:14px;">'
                f"为什么现在告诉你：{reason}</p>"
            )
        parts.append(
            '<div style="margin-top:18px;padding:14px 16px;background:#f7f8fa;'
            'border-radius:10px;font-size:14px;line-height:1.7;color:#4b5563;">'
            "直接回复这封邮件即可继续，例如「帮我处理一下」「告诉我现在几点」。</div>"
        )
        return cls._wrap_email_html(
            eyebrow="钰见我 · 小钰动态",
            title=title,
            body_html="".join(parts),
            footer_note=f"优先级：{priority}",
        )

    @classmethod
    def _render_markdown_html(cls, text: str) -> str:
        """把小钰的 Markdown 回复渲染成品牌化 HTML。

        先 markdown → HTML，再用 bleach 白名单清洗（防 HTML 注入），
        避免邮件客户端里出现裸 `**`、`-`、反引号等 Markdown 字符。
        """
        safe = cls._render_markdown_fragment(text)
        return cls._wrap_email_html(
            eyebrow="钰见我 · 小钰回复",
            title="小钰的回复",
            body_html=safe or "<p>（无文字内容）</p>",
            footer_note="直接回复这封邮件即可继续对话。",
        )

    @staticmethod
    def _normalize_markdown(text: str) -> str:
        """给标题/列表前补空行：模型常把列表紧跟在段落下一行，markdown
        不识别时会原样保留 ``- ``（HTML 和纯文本都露出列表符，2026-11-14 实测）。
        """
        lines = str(text or "").splitlines()
        block_start = re.compile(r"^\s*(?:[-*+]\s+|\d+\.\s+|#{1,6}\s+)")
        normalized: list[str] = []
        for line in lines:
            if block_start.match(line) and normalized and normalized[-1].strip():
                if not block_start.match(normalized[-1]):
                    normalized.append("")
            normalized.append(line)
        return "\n".join(normalized)

    @classmethod
    def _render_markdown_fragment(cls, text: str) -> str:
        """markdown → 白名单 HTML 正文片段（不含邮件外壳），供 HTML/纯文本共用。"""
        import bleach
        import markdown

        raw = markdown.markdown(
            cls._normalize_markdown(text),
            extensions=["extra", "sane_lists", "nl2br"],
        )
        allowed_tags = [
            "p", "br", "hr", "strong", "em", "b", "i", "u",
            "ul", "ol", "li", "code", "pre", "blockquote",
            "a", "h1", "h2", "h3", "h4",
            "table", "thead", "tbody", "tr", "th", "td",
        ]
        allowed_attrs = {
            "a": ["href", "title"],
            "code": ["class"],
            "pre": ["class"],
            "th": ["align"],
            "td": ["align"],
        }
        return bleach.clean(
            raw,
            tags=allowed_tags,
            attributes=allowed_attrs,
            protocols=["http", "https", "mailto"],
            strip=True,
        )

    @classmethod
    def _markdown_to_plain(cls, text: str) -> str:
        """把 Markdown 回复转成干净的纯文本（纯文本邮件客户端不再显示裸标记）。

        与 HTML 版本共用同一份 ``_render_markdown_fragment``：markdown 只解析一次，
        两条 part 不会出现「HTML 渲染了、纯文本还是 `**`/反引号」的不一致
        （2026-11-14 实测：QQ 邮件客户端展示 text/plain，用户看到裸反引号）。
        """
        fragment = cls._render_markdown_fragment(text)
        if not fragment:
            return ""

        from html.parser import HTMLParser

        class _TextExtractor(HTMLParser):
            def __init__(self):
                super().__init__(convert_charrefs=True)
                self.parts: list[str] = []

            def handle_starttag(self, tag, attrs):
                if tag == "li":
                    self.parts.append("\n· ")
                elif tag in {"p", "br", "tr", "blockquote", "pre", "h1", "h2", "h3", "h4"}:
                    self.parts.append("\n")
                elif tag in {"td", "th"}:
                    self.parts.append(" | ")

            def handle_endtag(self, tag):
                if tag in {"p", "li", "tr", "blockquote", "pre", "h1", "h2", "h3", "h4"}:
                    self.parts.append("\n")

            def handle_startendtag(self, tag, attrs):
                if tag == "br":
                    self.parts.append("\n")

            def handle_data(self, data):
                self.parts.append(data)

        extractor = _TextExtractor()
        extractor.feed(fragment)
        plain = "".join(extractor.parts)
        # 未被 markdown 识别的行首列表符也换成可读的圆点，避免纯文本里露出 `- `。
        plain = re.sub(r"(?m)^\s*[-*+]\s+", "· ", plain)
        plain = re.sub(r"[ \t]+\n", "\n", plain)
        plain = re.sub(r"\n{3,}", "\n\n", plain)
        return plain.strip()

    @staticmethod
    def _wrap_email_html(
        *, eyebrow: str, title: str, body_html: str, footer_note: str = ""
    ) -> str:
        return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f6;">
    <tr><td align="center" style="padding:28px 12px;">
      <table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;border-radius:14px;box-shadow:0 1px 3px rgba(0,0,0,0.06);overflow:hidden;">
        <tr><td style="height:4px;background:linear-gradient(90deg,#ec4899,#8b5cf6);"></td></tr>
        <tr><td style="padding:26px 30px 6px;">
          <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#9ca3af;">{html_lib.escape(eyebrow)}</div>
          <h1 style="margin:8px 0 0;font-size:21px;line-height:1.4;color:#111827;font-weight:600;">{html_lib.escape(title)}</h1>
        </td></tr>
        <tr><td style="padding:14px 30px 26px;font-size:15px;line-height:1.75;color:#374151;">
          {body_html}
        </td></tr>
        <tr><td style="padding:16px 30px;border-top:1px solid #f0f1f3;background:#fafafa;">
          <div style="font-size:13px;color:#6b7280;">{html_lib.escape(footer_note) if footer_note else ""}</div>
          <div style="margin-top:6px;font-size:11px;color:#b0b7c3;">© 2026 钰见我 · openllm.cloud</div>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body></html>"""

    @staticmethod
    def _mail_domain(cfg: dict) -> str:
        sender = str(cfg.get("default_sender") or cfg.get("username") or "")
        if "@" in sender:
            return sender.split("@", 1)[1].strip() or "yujianwo.local"
        return "yujianwo.local"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _timedelta(**kwargs):
    from datetime import timedelta

    return timedelta(**kwargs)


def _decode_header(value: str) -> str:
    parts: list[str] = []
    for part, charset in decode_header(value or ""):
        if isinstance(part, bytes):
            parts.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(part)
    return "".join(parts)


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _extract_from_email(raw: str) -> str:
    """从 From 头提取地址，兼容非标准写法。

    ``parseaddr`` 对 ``User, a@b.com``（逗号分隔、无尖括号）会返回空地址，
    而部分客户端/脚本确实这样写。此时回退到正则提取，避免真实用户回复
    被误判为 ``from_mismatch`` 丢弃（2026-11-14 实测）。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    _, addr = parseaddr(text)
    if addr:
        return addr.strip().lower()
    match = _EMAIL_RE.search(text)
    return match.group(0).strip().lower() if match else ""


def _truthy(value) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}
