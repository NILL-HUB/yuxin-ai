from __future__ import annotations

from internal.service.running_task_service import (
    _timestamp,
    is_scope_paused,
    set_scope_paused,
)


def test_timestamp_should_parse_iso_and_fallback_to_zero():
    assert _timestamp("2026-11-04T00:00:00+00:00") > 0
    assert _timestamp("") == 0
    assert _timestamp("not-a-time") == 0
    assert _timestamp(None) == 0


def test_pause_scope_should_be_false_for_empty_scope():
    assert is_scope_paused("") is False
    assert set_scope_paused("", True) is False
