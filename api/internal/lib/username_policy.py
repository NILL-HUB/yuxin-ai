"""账号用户名与用户ID策略（单一权威）。

所有账号创建、管理员代建、登录标识解析路径复用本模块；
``auth_schema`` / ``AccountService`` / ``AdminCustomerUserService`` 不再各写一套正则。

规则（2026-11-29 产品要求：支持中文用户名）：
- NFKC 归一化 + 去首尾空白；拒绝控制字符与格式字符（零宽、双向控制、换行等）。
- 允许中文（CJK 基本区 + 扩展 A + 〇）、英文字母、数字、``_``、``-``、间隔号 ``·``。
- 长度 2~24 个字符；首尾必须是中文或字母/数字。
- 禁止纯数字：用户ID 是纯数字（注册随机 8 位，可自助改为 6~32 位数字），纯数字用户名会造成登录标识歧义。
- 禁止仿冒官方名称（大小写不敏感）。
- 英文大小写不敏感查重；存储保留用户输入形态。

用户ID（``user_no``）：注册时自动分配 8 位纯数字并唯一索引；用户可在设置里改为
6~32 位数字（首位非 0、自然月限一次）。登录时 ``identifier`` 为合法用户ID
（6~32 位数字、首位非 0）则先按用户ID解析，再兼容查历史纯数字用户名。
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

USERNAME_MIN_LENGTH = 2
USERNAME_MAX_LENGTH = 24
# 系统为每个账号随机分配的 8 位用户ID（用户可编辑后的范围见 USER_NO_MIN_EDIT_LENGTH）
USER_NO_LENGTH = 8
USER_NO_MIN = 10 ** (USER_NO_LENGTH - 1)
USER_NO_MAX = 10**USER_NO_LENGTH - 1

# 用户可自行修改的用户ID规则（2026-12-11 产品口径）：
# 仅数字、6~32 位、首位不能为 0（避免 0123 与 123 混淆）、全局唯一、自然月限一次。
USER_NO_MIN_EDIT_LENGTH = 6
USER_NO_MAX_EDIT_LENGTH = 32

USERNAME_RULE_MESSAGE = "用户名支持中文、字母、数字及 _ - ·，长度2~24位，不能是纯数字"
# 8 位随机用户ID生成失败（极端冲突）时的提示
USER_NO_GENERATE_FAILED_MESSAGE = "用户ID生成失败，请重试"

# 允许的字符：ASCII 字母/数字/下划线/短横线、间隔号、〇、CJK 基本区与扩展A
_USERNAME_ALLOWED_PATTERN = re.compile(
    r"^[A-Za-z0-9_\-·\u3007\u3400-\u4dbf\u4e00-\u9fff]+$"
)
_CONTROL_OR_FORMAT_PATTERN = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
# 合法用户ID：6~32 位数字且首位非 0（历史 8 位随机ID天然满足）
USER_NO_PATTERN = re.compile(
    rf"^[1-9]\d{{{USER_NO_MIN_EDIT_LENGTH - 1},{USER_NO_MAX_EDIT_LENGTH - 1}}}$"
)

# 用户ID「一个月只能改一次」按自然月（北京时间）判定
CN_TZ = timezone(timedelta(hours=8))

# 仿冒官方/系统身份的高风险名称（casefold 后比对）
RESERVED_USERNAMES = frozenset(
    {
        "admin",
        "administrator",
        "root",
        "system",
        "support",
        "official",
        "service",
        "客服",
        "管理员",
        "官方",
        "系统",
        "钰见我",
        "钰心",
        "钰心ai",
        "小钰",
    }
)


def normalize_username(raw: str) -> str:
    """Unicode NFKC + 去首尾空白；用于存储与查重前的统一形态。"""
    return unicodedata.normalize("NFKC", str(raw or "")).strip()


def normalize_identifier(raw: str) -> str:
    """登录标识归一化：与用户名同一套 NFKC/去空白，兼容全角输入。"""
    return unicodedata.normalize("NFKC", str(raw or "")).strip()


def _is_edge_char(char: str) -> bool:
    """首尾字符：中文（含扩展A/〇）或 ASCII 字母/数字。"""
    if not char:
        return False
    if char.isascii() and char.isalnum():
        return True
    return char == "\u3007" or "\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff"


def validate_username(raw: str) -> str:
    """校验并返回归一化用户名；空值返回空串（调用方决定是否必填）。

    Raises:
        ValueError: 不符合用户名校验策略（消息可直接展示给用户）。
    """
    normalized = normalize_username(raw)
    if not normalized:
        return ""
    if _CONTROL_OR_FORMAT_PATTERN.search(normalized):
        raise ValueError("用户名不能包含控制字符或不可见字符")
    length = len(normalized)
    if length < USERNAME_MIN_LENGTH or length > USERNAME_MAX_LENGTH:
        raise ValueError(f"用户名长度需为{USERNAME_MIN_LENGTH}~{USERNAME_MAX_LENGTH}位")
    if _USERNAME_ALLOWED_PATTERN.fullmatch(normalized) is None:
        raise ValueError(USERNAME_RULE_MESSAGE)
    if not _is_edge_char(normalized[0]) or not _is_edge_char(normalized[-1]):
        raise ValueError("用户名首尾必须是中文、字母或数字")
    if normalized.isdigit():
        raise ValueError("用户名不能是纯数字（纯数字为系统分配的用户ID）")
    if normalized.casefold() in RESERVED_USERNAMES:
        raise ValueError("该用户名不可用，请更换")
    return normalized


def is_user_no(raw: str) -> bool:
    """是否为合法用户ID（6~32 位数字、首位非 0；登录标识分流用）。"""
    return USER_NO_PATTERN.fullmatch(str(raw or "").strip()) is not None


def validate_user_no(raw: str) -> str:
    """校验并返回用户可编辑的用户ID；不合规直接抛 ValueError（消息可展示给用户）。

    规则（2026-12-11 产品口径）：仅数字、6~32 位、首位不能为 0。
    唯一性与「每月一次」由 `AccountService.update_user_no` 负责，本函数只做格式校验。
    """
    normalized = str(raw or "").strip()
    if not normalized:
        raise ValueError("用户ID不能为空")
    if not normalized.isdigit():
        raise ValueError("用户ID仅支持数字")
    if normalized.startswith("0"):
        raise ValueError("用户ID首位不能为 0")
    if not (USER_NO_MIN_EDIT_LENGTH <= len(normalized) <= USER_NO_MAX_EDIT_LENGTH):
        raise ValueError(
            f"用户ID长度需为{USER_NO_MIN_EDIT_LENGTH}~{USER_NO_MAX_EDIT_LENGTH}位"
        )
    return normalized


def user_no_change_month(changed_at: datetime) -> tuple[int, int]:
    """把修改时间换算到北京时间的自然月（用于「一个月只能改一次」判定）。"""
    aware = changed_at if changed_at.tzinfo is not None else changed_at.replace(tzinfo=UTC)
    local = aware.astimezone(CN_TZ)
    return local.year, local.month


def next_user_no_change_at(changed_at: datetime) -> datetime:
    """下一次可修改用户ID的时间：次月 1 日 00:00（北京时间），返回 naive UTC。"""
    aware = changed_at if changed_at.tzinfo is not None else changed_at.replace(tzinfo=UTC)
    local = aware.astimezone(CN_TZ)
    next_month_local = (local.replace(day=1) + timedelta(days=32)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    return next_month_local.astimezone(UTC).replace(tzinfo=None)


def generate_user_no(exists: Callable[[str], bool], attempts: int = 50) -> str:
    """生成 8 位数字用户ID；``exists`` 由调用方提供唯一性判定（含历史用户名冲突）。"""
    for _ in range(attempts):
        candidate = str(random.randint(USER_NO_MIN, USER_NO_MAX))
        if not exists(candidate):
            return candidate
    raise RuntimeError("用户ID生成失败，请重试")
