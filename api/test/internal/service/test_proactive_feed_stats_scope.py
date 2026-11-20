"""主动式统计口径：影子记录（status=shadow）不得计入 unknown。

实测（2026-11-20）：全局面板 by_decision 出现 18 条 unknown，其中 17 条是
user_model_suggestion 影子样本（不经决策、无 payload.decision）——
运营会误以为主动式链路有 18 次"未知决策"。
"""

from pathlib import Path

import inspect

from internal.service.proactive_feed_service import ProactiveFeedService

SOURCE = inspect.getsource(ProactiveFeedService.stats)


def test_shadow_bucket_present_in_sql():
    assert "status = 'shadow'" in SOURCE
    assert "CASE WHEN status = 'shadow' THEN 'shadow'" in SOURCE


def test_unknown_still_fallback_for_other_rows():
    """非影子且无 decision 的记录仍归 unknown（不吞掉真正未知）。"""
    assert "ELSE 'unknown'" in SOURCE
