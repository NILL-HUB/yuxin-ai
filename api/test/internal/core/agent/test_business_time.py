"""业务时区时间上下文（单一权威）单测。

覆盖：时间格式化（业务时区）、``current_time_context`` 文案填充。
"""

from internal.core.agent.business_time import (
    build_current_time_context,
    business_now,
    business_utc_offset_hours,
    format_current_time,
)


def test_business_now_is_timezone_aware():
    moment = business_now()
    assert moment.tzinfo is not None
    assert isinstance(business_utc_offset_hours(), int)


def test_format_current_time_uses_business_timezone():
    moment = business_now()
    formatted = format_current_time(moment)
    assert formatted.startswith(moment.strftime("%Y-%m-%d %H:%M:%S"))
    assert "（周" in formatted
    assert str(moment.tzname() or "UTC") in formatted


def test_build_current_time_context_fills_placeholder(monkeypatch):
    class _Library:
        def get_prompt_or_default(self, key):
            assert key == "current_time_context"
            return "## 当前时间\n- 当前时间：{current_time}\n- 禁止臆测日期"

    monkeypatch.setattr(
        "internal.service.system_prompt_library_service.SystemPromptLibraryService",
        _Library,
    )

    context = build_current_time_context()
    assert "{current_time}" not in context
    assert "## 当前时间" in context
    assert "禁止臆测日期" in context
    assert business_now().strftime("%Y-%m-%d") in context
