"""用户名策略（单一权威）矩阵测试。

覆盖中文、全角归一化、纯数字、空白/不可见字符、仿冒名称与用户ID生成，
避免策略只对某一种输入生效。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from internal.lib.username_policy import (
    generate_user_no,
    is_user_no,
    next_user_no_change_at,
    normalize_username,
    user_no_change_month,
    validate_user_no,
    validate_username,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("小明", "小明"),
        ("阿依古丽·买买提", "阿依古丽·买买提"),
        ("张〇", "张〇"),
        ("xiaoming_01", "xiaoming_01"),
        ("Xiao-Ming", "Xiao-Ming"),
        ("  Alice  ", "Alice"),
        ("ＡＢＣ１２３", "ABC123"),
        ("李_雷-2", "李_雷-2"),
    ],
)
def test_validate_username_should_accept_chinese_and_common_ascii(raw, expected):
    assert validate_username(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "1",  # 太短
        "a" * 25,  # 太长
        "12345678",  # 纯数字（与用户ID歧义）
        "小 明",  # 空格
        "小	明",  # 制表符（中间出现，不能被 strip 掉）
        "小明😀",  # 表情
        "小明\u200b",  # 零宽字符
        "_小明",  # 首字符非中文/字母/数字
        "小明-",  # 尾字符非中文/字母/数字
        "a@b",  # 邮箱符号
        "管理员",  # 仿冒官方
        "Admin",  # 仿冒官方（大小写不敏感）
        "root",
        "小钰",
    ],
)
def test_validate_username_should_reject_unsafe_values(raw):
    with pytest.raises(ValueError):
        validate_username(raw)


def test_validate_username_should_allow_empty_for_optional_username():
    assert validate_username("") == ""
    assert validate_username("   ") == ""


def test_normalize_username_should_apply_nfkc():
    assert normalize_username("ＡＢＣ１２３") == "ABC123"


@pytest.mark.parametrize(
    "value,expected",
    [
        ("12345678", True),
        ("123456", True),
        ("1" * 32, True),
        # 5 位过短 / 33 位过长 / 前导零 / 非数字 → 不是合法用户ID（登录走用户名分支）
        ("12345", False),
        ("1" * 33, False),
        ("00000000", False),
        ("01234567", False),
        ("1234abcd", False),
        ("", False),
    ],
)
def test_is_user_no(value, expected):
    assert is_user_no(value) is expected


@pytest.mark.parametrize(
    "value,expected",
    [
        ("123456", "123456"),
        ("  12345678  ", "12345678"),
        ("1" * 32, "1" * 32),
    ],
)
def test_validate_user_no_should_accept_editable_values(value, expected):
    assert validate_user_no(value) == expected


@pytest.mark.parametrize(
    "value,message",
    [
        ("", "不能为空"),
        ("   ", "不能为空"),
        ("12345", "长度需为6~32位"),
        ("1" * 33, "长度需为6~32位"),
        ("0123456", "首位不能为 0"),
        ("1234abcd", "仅支持数字"),
        ("12 3456", "仅支持数字"),
    ],
)
def test_validate_user_no_should_reject_invalid_values(value, message):
    with pytest.raises(ValueError, match=message):
        validate_user_no(value)


def test_user_no_change_month_should_use_beijing_natural_month():
    # UTC 2026-01-31 16:30 == 北京时间 2026-02-01 00:30 → 属于 2 月
    assert user_no_change_month(datetime(2026, 1, 31, 16, 30)) == (2026, 2)
    assert user_no_change_month(datetime(2026, 1, 31, 15, 59)) == (2026, 1)


def test_next_user_no_change_at_should_be_first_day_of_next_beijing_month():
    # 北京时间 2026-01-15 08:00 修改 → 下次可改为北京时间 2026-02-01 00:00（UTC 2026-01-31 16:00）
    assert next_user_no_change_at(datetime(2026, 1, 15, 0, 0)) == datetime(2026, 1, 31, 16, 0)


def test_generate_user_no_should_retry_until_unique():
    taken = {"10000000", "10000001"}

    def exists(candidate: str) -> bool:
        return candidate in taken

    result = generate_user_no(exists, attempts=50)
    assert len(result) == 8
    assert result.isdigit()
    assert result not in taken


def test_generate_user_no_should_raise_when_exhausted():
    with pytest.raises(RuntimeError):
        generate_user_no(lambda _candidate: True, attempts=3)
