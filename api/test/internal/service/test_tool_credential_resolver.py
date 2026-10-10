"""tool_credential_resolver 行为测试。

验证候选名顺序取值、空白归一、缺失返回空串（缺失语义由调用方决定）。
"""
import pytest

from internal.service import tool_credential_resolver as resolver


def test_returns_first_non_empty_candidate(monkeypatch):
    monkeypatch.setenv("RESOLVER_PRIMARY", "")
    monkeypatch.setenv("RESOLVER_SECONDARY", "secondary-value")

    assert resolver.get_tool_credential("RESOLVER_PRIMARY", "RESOLVER_SECONDARY") == "secondary-value"


def test_skips_whitespace_only_candidates(monkeypatch):
    monkeypatch.setenv("RESOLVER_PRIMARY", "   ")
    monkeypatch.setenv("RESOLVER_SECONDARY", "ok")

    assert resolver.get_tool_credential("RESOLVER_PRIMARY", "RESOLVER_SECONDARY") == "ok"


def test_strips_surrounding_whitespace(monkeypatch):
    monkeypatch.setenv("RESOLVER_ONLY", "  token-key  ")

    assert resolver.get_tool_credential("RESOLVER_ONLY") == "token-key"


def test_returns_empty_string_when_all_missing(monkeypatch):
    monkeypatch.delenv("RESOLVER_ABSENT", raising=False)

    assert resolver.get_tool_credential("RESOLVER_ABSENT") == ""


def test_setting_falls_back_to_default(monkeypatch):
    monkeypatch.delenv("RESOLVER_SETTING", raising=False)

    assert resolver.get_tool_setting("RESOLVER_SETTING", default="180") == "180"


def test_setting_prefers_env_over_default(monkeypatch):
    monkeypatch.setenv("RESOLVER_SETTING", "300")

    assert resolver.get_tool_setting("RESOLVER_SETTING", default="180") == "300"


def test_accepts_multiple_candidate_names_for_aliases(monkeypatch):
    monkeypatch.delenv("RESOLVER_ALIAS_A", raising=False)
    monkeypatch.setenv("RESOLVER_ALIAS_B", "b")

    assert resolver.get_tool_credential("RESOLVER_ALIAS_A", "RESOLVER_ALIAS_B") == "b"


def test_placeholder_env_value_is_treated_as_missing(monkeypatch):
    """占位符（.env.example 默认值）不得被当作真实凭证外发（历史：白打 401）。"""
    monkeypatch.setenv("RESOLVER_PLACEHOLDER", "your-tavily-key-here")
    monkeypatch.setenv("RESOLVER_REAL", "tvly-real-key")

    assert resolver.get_tool_credential("RESOLVER_PLACEHOLDER", "RESOLVER_REAL") == "tvly-real-key"


def test_returns_empty_when_all_candidates_are_placeholders(monkeypatch):
    monkeypatch.setenv("RESOLVER_PH_A", "your-serpapi-key-here")
    monkeypatch.setenv("RESOLVER_PH_B", "placeholder-xxx")

    assert resolver.get_tool_credential("RESOLVER_PH_A", "RESOLVER_PH_B") == ""


def test_setting_does_not_filter_placeholders(monkeypatch):
    """设置类读取（超时/base_url 等）保持原语义：非空即返回，不做占位符判定。"""
    monkeypatch.setenv("RESOLVER_SETTING_PH", "your-custom-value")

    assert resolver.get_tool_setting("RESOLVER_SETTING_PH", default="fallback") == "your-custom-value"

