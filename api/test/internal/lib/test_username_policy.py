"""用户名策略（单一权威）矩阵测试。

覆盖中文、全角归一化、纯数字、空白/不可见字符、仿冒名称与用户ID生成，
避免策略只对某一种输入生效。
"""

from __future__ import annotations

import pytest

from internal.lib.username_policy import (
    generate_user_no,
    is_user_no,
    normalize_username,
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
        ("00000000", True),
        ("1234567", False),
        ("123456789", False),
        ("1234abcd", False),
        ("", False),
    ],
)
def test_is_user_no(value, expected):
    assert is_user_no(value) is expected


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
