"""工具结果压缩层的配置读取。

读取优先级（单一权威链，2026-10-14 收编 admin）：
1. admin「全局控制配置」的 ``context_compression`` 板块（运行时权威，管理员可改）；
2. env 首启兜底（``CONTEXT_COMPRESSION_*``）——DB 不可用/无记录时生效；
3. 内置默认（``enabled`` 默认 **True**：工具结果防爆是平台默认行为，需显式关闭）。

修复背景：本层此前仅读 env 且默认关闭，导致「结构化压缩 + 超长截断」防护长期
未生效——大工具结果（网页 JSON、日志）原样进上下文（参见 2026-10-14 上下文
防爆审计：原兜底 ToolInvoker 截断随孤儿服务一并清理，本层成为唯一防线）。
"""
from __future__ import annotations

import os

ENV_ENABLED = "CONTEXT_COMPRESSION_ENABLED"
ENV_MIN_TOKENS = "CONTEXT_COMPRESSION_MIN_TOKENS"
ENV_MIN_CHARS = "CONTEXT_COMPRESSION_MIN_CHARS"
ENV_PROTECT_RECENT = "CONTEXT_COMPRESSION_PROTECT_RECENT"
ENV_MAX_ITEMS = "CONTEXT_COMPRESSION_MAX_ITEMS"
ENV_MAX_LOG_LINES = "CONTEXT_COMPRESSION_MAX_LOG_LINES"

DEFAULT_ENABLED = True
DEFAULT_MIN_TOKENS = 250
DEFAULT_MIN_CHARS = 1000
DEFAULT_PROTECT_RECENT = 2
DEFAULT_MAX_ITEMS = 15
DEFAULT_MAX_LOG_LINES = 60


def _admin_value(key: str):
    """读取 admin context_compression 板块的单项值（带进程内短缓存）。

    返回 None 表示 DB 不可用/读取失败——由调用方回退 env 首启兜底或内置默认。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        section = GlobalControlConfigService.get_context_compression()
    except Exception:
        return None
    if not isinstance(section, dict):
        return None
    return section.get(key)


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, "").strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _admin_int(key: str) -> int | None:
    value = _admin_value(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def is_enabled() -> bool:
    value = _admin_value("enabled")
    if isinstance(value, bool):
        return value
    return _env_bool(ENV_ENABLED, default=DEFAULT_ENABLED)


def get_min_tokens() -> int:
    return _admin_int("min_tokens") or _env_int(ENV_MIN_TOKENS, DEFAULT_MIN_TOKENS)


def get_min_chars() -> int:
    return _admin_int("min_chars") or _env_int(ENV_MIN_CHARS, DEFAULT_MIN_CHARS)


def get_protect_recent() -> int:
    """保护的最近消息条数（调用方目前均显式传 ``protect_recent``，此项仅作兜底）。"""
    return _env_int(ENV_PROTECT_RECENT, DEFAULT_PROTECT_RECENT)


def get_max_items() -> int:
    return _admin_int("max_items") or _env_int(ENV_MAX_ITEMS, DEFAULT_MAX_ITEMS)


def get_max_log_lines() -> int:
    return _admin_int("max_log_lines") or _env_int(ENV_MAX_LOG_LINES, DEFAULT_MAX_LOG_LINES)


def get_microcompact_keep_recent_groups() -> int:
    """microcompact 保留的最近工具组数（默认 5）。"""
    return _admin_int("microcompact_keep_recent_groups") or 5


def get_microcompact_min_token_savings() -> int:
    """microcompact 生效的最小节省量（默认 256 token）。"""
    return _admin_int("microcompact_min_token_savings") or 256
