"""自由文本脱敏（持久化前的统一入口）。

为什么需要：聊天正文里可能包含用户主动提供的邮箱、密码、手机号、API Key。
界面上的消息气泡会脱敏，但记忆、会话标题等**持久化路径**此前直接落原文
（实测：记忆里出现「账号xxx@qq.com，密码xxx」、侧边栏会话标题显示邮箱）。
本模块只处理文本，不改动实际会话/工具参数，供记忆写入、标题生成等入口调用。
"""

from __future__ import annotations

import re
from typing import Any

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9]{8,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|Bearer\s+[A-Za-z0-9._-]{10,})\b",
    re.IGNORECASE,
)
PASSWORD_RE = re.compile(
    r"((?:密码|口令|password|passwd|pwd)\s*(?:是|为|[:：=])?\s*)([^\s，,；;。、]{1,64})",
    re.IGNORECASE,
)

_SECRET_CHARS = set("!@#$%^&*()_+-=[]{};:,.?/\\|~`")


def _looks_like_secret(value: str) -> bool:
    """判断「密码」后面的词是否像一个真实密码，避免误伤正常句子。"""
    if len(value) < 6:
        return False
    return any(char.isdigit() for char in value) or any(
        char in _SECRET_CHARS for char in value
    )


def _mask_password(match: re.Match[str]) -> str:
    label, value = match.group(1), match.group(2)
    if not _looks_like_secret(value):
        return match.group(0)
    return f"{label}[已隐藏]"


def redact_sensitive_text(text: Any) -> str:
    """对自由文本做就地脱敏；非字符串原样返回空串语义。"""
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    redacted = EMAIL_RE.sub("[邮箱已隐藏]", text)
    redacted = TOKEN_RE.sub("[密钥已隐藏]", redacted)
    redacted = PHONE_RE.sub("[手机号已隐藏]", redacted)
    redacted = PASSWORD_RE.sub(_mask_password, redacted)
    return redacted


def redact_payload(value: Any) -> Any:
    """递归脱敏 dict/list 中的字符串（用于 metadata）。"""
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        return {key: redact_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_payload(item) for item in value]
    return value
