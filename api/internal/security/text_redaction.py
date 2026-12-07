"""自由文本脱敏（持久化前的统一入口）。

为什么需要：聊天正文里可能包含用户主动提供的邮箱、密码、手机号、API Key。
界面上的消息气泡会脱敏，但记忆、会话标题等**持久化路径**此前直接落原文
（实测：记忆里出现「账号xxx@qq.com，密码xxx」、侧边栏会话标题显示邮箱）。
本模块只处理文本，不改动实际会话/工具参数，供记忆写入、标题生成等入口调用。

覆盖范围：邮箱 / 手机号 / 令牌 / 密码 / **身份证号 / 银行卡号**。
身份证与银行卡的判定正则（``ID_CARD_RE`` / ``BANK_CARD_RE``）是本仓唯一权威，
``internal.service.memory.sensitivity.PII_PATTERNS`` 直接复用这两个对象
（2026-12-08 收敛：此前两边各写一套，且都匹配不到「6222 0000 1111 2222」
这种带分隔符的卡号）。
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

# ---------------------------------------------------------------------------
# 身份证号 / 银行卡号（本仓唯一权威，sensitivity.PII_PATTERNS 复用这两个对象）
#
# 2026-12-08 实测缺陷：本模块此前只覆盖邮箱/手机号/令牌/密码，身份证号与
# 银行卡号完全没处理——「我的身份证是 110101199003071234」会原样写进长期记忆
# 与日记（memory_write_service._redact_event 是这条路径的唯一脱敏入口）。
#
# 为什么不能直接用 ``\b\d{16,17}\b``：用户口语里常把卡号分段写成
# 「6222 0000 1111 2222」，每个 4 位块各自成词，``\b`` 在空格处就断了，
# 原写法对该形态完全失配。下面把「连写」与「分段」两种形态都显式列出。
# 少于 16 位不处理，避免误伤订单号、时间戳、金额串等正常数字。
# ---------------------------------------------------------------------------
ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?![\dXx])")
# 银行卡：只认 16/17/19 位（18 位归身份证），连写与分段（空格/连字符）都覆盖。
# 显式列位宽而不是 `(?:\d[ -]?){15,19}`，是为了让 ``sensitivity.classify``
# 的命中类型精确——否则 18 位身份证会同时被标成「身份证号、银行卡号」。
# 同一正则被前端 `ui/src/shared/utils/sensitive-text.ts` 镜像，改动需两侧同步。
BANK_CARD_RE = re.compile(
    r"(?<!\d)(?:"
    r"\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{3}(?!\d)"   # 分段 19 位
    r"|\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4,5}(?!\d)"          # 分段 16/17 位
    r"|\d{19}(?!\d)"                                      # 连写 19 位
    r"|\d{16,17}(?![\dXx])"                               # 连写 16/17 位（末位 X 归身份证）
    r")"
)


def _mask_id_card(match: re.Match[str]) -> str:
    """18 位身份证（末位可 X）→ 占位符。"""
    return "[身份证号已隐藏]"


def _mask_bank_card(match: re.Match[str]) -> str:
    """16/17/19 位银行卡号（可带空格/连字符分隔）→ 占位符。

    位宽已由 ``BANK_CARD_RE`` 保证，这里不做二次判定。
    """
    return "[银行卡号已隐藏]"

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
    """对自由文本做就地脱敏；非字符串原样返回空串语义。

    顺序有讲究：**身份证先于银行卡**。18 位纯数字在 ``BANK_CARD_RE`` 的
    「16/17 位连写」分支上本可命中前 17 位，但它已先被 ``ID_CARD_RE`` 替换成
    占位词（占位词不含数字），不会走到银行卡分支，也就不会切出半截。
    """
    if not isinstance(text, str) or not text:
        return "" if text is None else str(text)
    redacted = EMAIL_RE.sub("[邮箱已隐藏]", text)
    redacted = TOKEN_RE.sub("[密钥已隐藏]", redacted)
    redacted = ID_CARD_RE.sub(_mask_id_card, redacted)
    redacted = BANK_CARD_RE.sub(_mask_bank_card, redacted)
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
