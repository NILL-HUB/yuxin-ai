"""工具结果压缩配置读取链测试（admin 权威 → env 兜底 → 内置默认）。

修复背景（2026-10-14）：本层此前仅读 env 且默认关闭，防护长期未生效；
现默认开启并收编 admin「全局控制配置 → 工具结果压缩」。
"""

from internal.core.context_compression import config as compression_config
from internal.service.global_control_config_service import GlobalControlConfigService


def _patch_admin(monkeypatch, value):
    """把 admin 读取替换为固定返回值（None 表示 DB 不可用）。"""

    def _fake(cls):
        return value

    monkeypatch.setattr(
        GlobalControlConfigService, "get_context_compression", classmethod(_fake)
    )


def test_enabled_defaults_to_true_when_admin_unavailable(monkeypatch):
    _patch_admin(monkeypatch, None)
    monkeypatch.delenv(compression_config.ENV_ENABLED, raising=False)
    assert compression_config.is_enabled() is True


def test_admin_value_has_priority_over_env(monkeypatch):
    _patch_admin(monkeypatch, {"enabled": False, "min_chars": 2048, "min_tokens": 300})
    monkeypatch.setenv(compression_config.ENV_ENABLED, "1")
    assert compression_config.is_enabled() is False
    assert compression_config.get_min_chars() == 2048
    assert compression_config.get_min_tokens() == 300


def test_env_used_as_fallback_when_admin_unavailable(monkeypatch):
    _patch_admin(monkeypatch, None)
    monkeypatch.setenv(compression_config.ENV_ENABLED, "0")
    monkeypatch.setenv(compression_config.ENV_MAX_ITEMS, "42")
    assert compression_config.is_enabled() is False
    assert compression_config.get_max_items() == 42


def test_admin_failure_falls_back_without_raising(monkeypatch):
    def _boom(cls):
        raise RuntimeError("db down")

    monkeypatch.setattr(
        GlobalControlConfigService, "get_context_compression", classmethod(_boom)
    )
    monkeypatch.delenv(compression_config.ENV_ENABLED, raising=False)
    # 读取失败不得抛错（工具结果压缩在热路径上），按内置默认放行
    assert compression_config.is_enabled() is True
    assert compression_config.get_min_chars() == compression_config.DEFAULT_MIN_CHARS


def test_invalid_admin_numbers_fall_back_to_defaults(monkeypatch):
    _patch_admin(monkeypatch, {"min_chars": 0, "min_tokens": "bad", "max_items": True})
    assert compression_config.get_min_chars() == compression_config.DEFAULT_MIN_CHARS
    assert compression_config.get_min_tokens() == compression_config.DEFAULT_MIN_TOKENS
    assert compression_config.get_max_items() == compression_config.DEFAULT_MAX_ITEMS


def test_get_context_compression_is_cached_and_invalidated(monkeypatch):
    """30s 进程内缓存：热路径不反复打 DB；admin 更新后失效立即生效。"""
    GlobalControlConfigService._invalidate_context_compression_cache()
    calls: list[str] = []

    def _fake_get_config(self, section):
        calls.append(section)
        return {"enabled": True}

    monkeypatch.setattr(GlobalControlConfigService, "get_config", _fake_get_config)
    try:
        GlobalControlConfigService.get_context_compression()
        GlobalControlConfigService.get_context_compression()
        assert len(calls) == 1  # 缓存命中，只查一次

        GlobalControlConfigService._invalidate_context_compression_cache()
        GlobalControlConfigService.get_context_compression()
        assert len(calls) == 2  # 失效后重新读取
    finally:
        GlobalControlConfigService._invalidate_context_compression_cache()
