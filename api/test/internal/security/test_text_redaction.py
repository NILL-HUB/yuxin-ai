"""自由文本脱敏：邮箱/密码/手机号/API Key/身份证/银行卡不得进入持久化记忆与标题。

2026-12-08 补：身份证号与银行卡号此前**完全没有脱敏**（实测「我的身份证是
110101199003071234」原样写进长期记忆）。这两个属于 P0 级隐私泄露，不是话术问题。
"""

import pytest

from internal.security.text_redaction import (
    redact_payload,
    redact_sensitive_text,
)
from internal.service.memory.sensitivity import classify, redacted_preview


def test_email_is_fully_redacted():
    text = "账号 nill.accept@example.com 的余额"
    assert redact_sensitive_text(text) == "账号 [邮箱已隐藏] 的余额"


def test_password_with_secret_value_is_redacted():
    text = "账号 a@b.com，密码 yuanyu1015，帮我登录"
    redacted = redact_sensitive_text(text)
    assert "yuanyu1015" not in redacted
    assert "密码 [已隐藏]" in redacted or "密码[已隐藏]" in redacted


def test_normal_sentence_about_password_is_not_mangled():
    text = "密码可在账号设置里修改"
    assert redact_sensitive_text(text) == text


def test_phone_and_api_key_are_redacted():
    text = "手机 13812345678，key sk-abcdefgh12345678"
    redacted = redact_sensitive_text(text)
    assert "13812345678" not in redacted
    assert "sk-abcdefgh12345678" not in redacted
    assert "[手机号已隐藏]" in redacted
    assert "[密钥已隐藏]" in redacted


def test_payload_recursion_redacts_nested_values():
    payload = {
        "query": "账号 a@b.com，密码 Test123456",
        "items": ["手机 13812345678", {"nested": "user@example.com"}],
        "count": 3,
    }
    redacted = redact_payload(payload)
    assert "a@b.com" not in str(redacted)
    assert "Test123456" not in str(redacted)
    assert "13812345678" not in str(redacted)
    assert "user@example.com" not in str(redacted)
    assert redacted["count"] == 3


# ---------------------------------------------------------------------------
# 身份证号 / 银行卡号（2026-12-08 P0 修复）
# ---------------------------------------------------------------------------

# 全部为格式示例，非真实证件号（Git Bash/CI 里也不存在这些号码对应的真人）
@pytest.mark.parametrize(
    "text, leaked, marker",
    [
        ("我的身份证是 110101199003071234", "110101199003071234", "[身份证号已隐藏]"),
        ("身份证号：11010119900307123X", "11010119900307123X", "[身份证号已隐藏]"),
        ("身份证 11010119900307123x 记得吗", "11010119900307123x", "[身份证号已隐藏]"),
        ("我的银行卡 6222 0000 1111 2222", "6222 0000 1111 2222", "[银行卡号已隐藏]"),
        ("卡号6222000011112222", "6222000011112222", "[银行卡号已隐藏]"),
        ("卡号 6222-0000-1111-2222 谢谢", "6222-0000-1111-2222", "[银行卡号已隐藏]"),
        ("17 位卡 62220000111122223", "62220000111122223", "[银行卡号已隐藏]"),
        ("19 位卡 6217 0000 1000 0000 000", "6217 0000 1000 0000 000", "[银行卡号已隐藏]"),
    ],
)
def test_id_card_and_bank_card_are_redacted(text, leaked, marker):
    redacted = redact_sensitive_text(text)
    assert leaked not in redacted, f"泄露原文：{redacted!r}"
    assert marker in redacted


@pytest.mark.parametrize(
    "text",
    [
        "订单号 202612081234",                    # 12 位，不足 16
        "会议在 2026年12月8日 15:30 开始",          # 日期时间被汉字/冒号断开
        "这个方案 2026-12-08 交付",                # 短数字段
        "共 3 件，合计 128 元",
    ],
)
def test_normal_numbers_are_not_mangled(text):
    """正常数字（订单号/日期/金额）不得被银行卡规则误伤。"""
    assert redact_sensitive_text(text) == text


def test_id_card_wins_over_bank_card():
    """18 位数字只按身份证脱敏，不同时命中银行卡（避免分级标签变两个）。"""
    level, types = classify("身份证 110101199003071234")
    assert level == "confidential"
    assert types == ["id_card"], f"18 位被同时判成银行卡：{types}"


@pytest.mark.parametrize(
    "text, expected_types",
    [
        ("身份证 110101199003071234", ["id_card"]),
        ("身份证 11010119900307123X", ["id_card"]),
        ("卡号 6222 0000 1111 2222", ["bank_card"]),
        ("卡号 6217 0000 1000 0000 000", ["bank_card"]),
    ],
)
def test_classify_and_redact_share_one_regex_table(text, expected_types):
    """分级（classify）与脱敏（redact_sensitive_text）必须同一口径。

    此前 ``sensitivity.PII_PATTERNS`` 与 ``text_redaction`` 各写一套正则，
    前者认身份证后者不认，导致「被判为机密却原样落库」。现在两边复用同一对象。
    """
    level, types = classify(text)
    preview = redacted_preview(text)
    assert level == "confidential"
    assert types == expected_types
    # 分级命中什么，预览就必须抹掉什么
    digits = "".join(ch for ch in text if ch.isdigit())
    assert digits not in preview.replace(" ", ""), f"预览未抹掉：{preview!r}"


def test_payload_redacts_id_card_in_nested_metadata():
    """metadata 递归路径同样要覆盖——日记 summary 取自 metadata.query。"""
    payload = {"query": "我身份证 110101199003071234，卡号 6222 0000 1111 2222"}
    redacted = redact_payload(payload)
    assert "110101199003071234" not in str(redacted)
    assert "6222 0000 1111 2222" not in str(redacted)
