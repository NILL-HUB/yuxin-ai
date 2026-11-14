"""邮箱发送配置服务：单行 JSONB 存储（id=1），发送走 smtplib 动态构建。"""
from __future__ import annotations

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from internal.extension.database_extension import db
from internal.model.auth_channel_config import MailConfig

DEFAULT_KEYS = {
    "smtp_host": "",
    "smtp_port": "587",
    "use_tls": True,
    "use_ssl": False,
    "username": "",
    "password": "",
    "default_sender": "",
    "from_name": "",
    "timeout": "30",
    # 收信（IMAP）：主动式 Agent 的邮件回复入口。与 SMTP 同页配置，
    # 默认关闭；开启后由 Celery 定时拉取未读回复。
    "imap_host": "",
    "imap_port": "993",
    "imap_ssl": True,
    "imap_username": "",
    "imap_password": "",
    "imap_folder": "INBOX",
    "imap_enabled": False,
    # 主动动态邮件通知总开关（默认关；开启后 L2+ 动态发邮件）
    "proactive_notify_enabled": False,
}

_BOOL_KEYS = {
    "use_tls",
    "use_ssl",
    "imap_ssl",
    "imap_enabled",
    "proactive_notify_enabled",
}

_SECRET_KEYS = ("password", "imap_password")

# 密钥掩码哨兵：与 sms/push 配置保持同一约定（固定 "******"）。
# 对外读取（GET /admin/mail-config）只返回哨兵；回传哨兵表示“不修改”，
# 绝不能用哨兵覆盖真实密码（否则一次“保存”就会毁掉 SMTP 凭据）。
MASK = "******"


class MailConfigService:
    """邮件发送配置：单行记录（id=1），configs JSONB 持久化 SMTP 参数。"""

    def __init__(self, session=None):
        self.session = session or db.session

    def _row(self) -> MailConfig:
        row = self.session.query(MailConfig).filter(MailConfig.id == 1).one_or_none()
        if row is None:
            row = MailConfig(id=1, configs={})
            self.session.add(row)
            self.session.flush()
        return row

    def get_config(self) -> dict:
        """对外展示配置（GET /admin/mail-config）：password 已掩码。

        密钥遮蔽是**读取契约**：非空密码一律返回哨兵 ``******``，空密码返回空串。
        真实密码只能由 ``get_send_config()`` 获取（仅发送侧使用）。
        """
        return self._mask_password(self.get_send_config())

    def get_send_config(self) -> dict:
        """运行时发送配置：password 为真实值（仅服务端发信路径使用）。"""
        cfg = dict(DEFAULT_KEYS)
        row = self._row()
        if row.configs:
            cfg.update({k: v for k, v in row.configs.items() if k in DEFAULT_KEYS})
        return cfg

    @staticmethod
    def _mask_password(cfg: dict) -> dict:
        masked = dict(cfg)
        for key in _SECRET_KEYS:
            masked[key] = MASK if str(cfg.get(key) or "") else ""
        return masked

    def update_config(self, payload: dict) -> dict:
        cfg = self.get_send_config()
        for k in DEFAULT_KEYS:
            if k not in payload:
                continue
            val = payload[k]
            if k in _BOOL_KEYS:
                cfg[k] = str(val).lower() in ("true", "1", "yes", "on")
            elif k in _SECRET_KEYS:
                text = "" if val is None else str(val).strip()
                # 掩码回传/空值都表示“保持原密码”，避免展示值把真实凭据覆盖掉。
                if text and text != MASK:
                    cfg[k] = text
            elif val is not None and str(val).strip() != "":
                cfg[k] = str(val).strip()
        host = cfg.get("smtp_host", "")
        if not host:
            raise ValueError("SMTP 服务器地址不能为空")
        row = self._row()
        row.configs = cfg
        self.session.commit()
        return self._mask_password(cfg)

    def send_test(self, *, recipient: str) -> dict:
        cfg = self.get_send_config()
        if not recipient:
            raise ValueError("收件邮箱不能为空")
        result = send_smtp(
            cfg,
            recipients=[recipient],
            subject="【系统测试】邮件通道配置验证",
            body="这是一封测试邮件：邮件通道配置成功。",
            html="<h3>邮件通道配置成功</h3>",
        )
        return {"ok": True, "detail": result}


def _resolve_sender(cfg: dict):
    name = cfg.get("from_name") or ""
    sender = cfg.get("default_sender") or cfg.get("username") or ""
    if not sender:
        raise RuntimeError("未配置 default_sender/username，无法确定发件人")
    return formataddr((name, sender)) if name else sender


def send_smtp(
    cfg: dict,
    *,
    recipients: list[str],
    subject: str,
    body: str,
    html: str | None = None,
    headers: dict | None = None,
) -> dict:
    """用 DB 配置发送邮件；成功返回 {"server": host, "recipients": n}。

    ``cfg`` 必须是 ``MailConfigService.get_send_config()`` 的结果（password 为真实值）。
    展示配置的掩码 ``******`` 不得传入本函数。

    ``headers`` 用于主动通知：``Message-ID`` / ``Reply-To`` 是邮件回复匹配的依据，
    必须由调用方传入（默认不设置，保持验证码邮件行为不变）。
    """
    host = cfg.get("smtp_host") or ""
    if not host:
        raise RuntimeError("邮件发送未配置：请先在系统配置-邮件发送中填写 SMTP 配置")
    port = int(cfg.get("smtp_port") or 587)
    use_ssl = bool(cfg.get("use_ssl"))
    use_tls = bool(cfg.get("use_tls")) and not use_ssl
    username = cfg.get("username") or None
    # cfg 必须来自 get_send_config()（真实值）；展示配置（掩码）不得进入发送参数。
    password = cfg.get("password") or None
    timeout = int(cfg.get("timeout") or 30)

    # 同时给纯文本与 HTML 时用 multipart/alternative：不支持 HTML 的客户端
    # 自动回退纯文本，支持的客户端显示品牌化 HTML（验证码邮件/小钰回信共用）。
    if html:
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(body or "", "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))
    else:
        msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = _resolve_sender(cfg)
    msg["To"] = ", ".join(recipients)
    for key, value in (headers or {}).items():
        if value:
            msg[key] = value

    if use_ssl:
        smtp = smtplib.SMTP_SSL(host, port, timeout=timeout)
    else:
        smtp = smtplib.SMTP(host, port, timeout=timeout)
    try:
        smtp.ehlo()
        if use_tls:
            smtp.starttls()
            smtp.ehlo()
        if username:
            smtp.login(username, password)
        smtp.sendmail(msg["From"], recipients, msg.as_string())
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    return {"server": host, "recipients": len(recipients)}
