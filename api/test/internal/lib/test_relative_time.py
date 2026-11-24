"""相对时间归一化（I-001）。

不变量：
1. 相对日期词 → 「绝对日期（原词）」锚点，日期按业务时区基准计算；
2. 带时刻时补 HH:MM（「后天上午十点」→ 2026-11-26（后天）10:00）；
3. 无时间词的普通文本、频率词（每天/每周）不误伤；
4. 已归一化文本幂等（括号内的原词不会被二次替换）；
5. 存储时间（UTC naive）展示时按业务时区取日期。
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from internal.lib.relative_time import (
    business_date_text,
    business_datetime_text,
    normalize_relative_time,
)

BUSINESS_TZ = ZoneInfo("Asia/Shanghai")
# 2026-11-24 是周二
NOW = datetime(2026, 11, 24, 9, 30, tzinfo=BUSINESS_TZ)


class TestNormalizeRelativeTime:
    def test_tomorrow_10(self):
        assert (
            normalize_relative_time("明天 10 点开会", now=NOW)
            == "2026-11-25（明天）10:00开会"
        )

    def test_day_after_tomorrow_morning_10(self):
        """I-001 原始记忆：「后天上午十点」必须有绝对日期。"""
        assert (
            normalize_relative_time("帮我记一下：后天上午十点交周报", now=NOW)
            == "帮我记一下：2026-11-26（后天）10:00交周报"
        )

    def test_next_monday(self):
        assert (
            normalize_relative_time("下周一交材料", now=NOW)
            == "2026-11-30（下周一）交材料"
        )

    def test_week_words_and_yesterday(self):
        assert normalize_relative_time("本周五17:00写周报", now=NOW) == (
            "2026-11-27（本周五）17:00写周报"
        )
        assert normalize_relative_time("上周三下午三点见客户", now=NOW) == (
            "2026-11-18（上周三）15:00见客户"
        )
        assert normalize_relative_time("昨天下午三点半开会", now=NOW) == (
            "2026-11-23（昨天）15:30开会"
        )

    def test_offsets(self):
        assert normalize_relative_time("30分钟后提醒我", now=NOW) == (
            "2026-11-24（30分钟后）10:00提醒我"
        )
        assert normalize_relative_time("2小时后打电话", now=NOW) == (
            "2026-11-24（2小时后）11:30打电话"
        )
        assert normalize_relative_time("3天后上午十点提交", now=NOW) == (
            "2026-11-27（3天后）10:00提交"
        )
        assert normalize_relative_time("三天后交材料", now=NOW) == (
            "2026-11-27（三天后）交材料"
        )

    def test_chinese_digits_and_half(self):
        assert normalize_relative_time("后天上午十点半", now=NOW) == (
            "2026-11-26（后天）10:30"
        )
        assert normalize_relative_time("明天晚上八点", now=NOW) == (
            "2026-11-25（明天）20:00"
        )

    @pytest.mark.parametrize(
        "text",
        [
            "我喜欢喝冰美式",
            "每周五 17:00 要写周报",
            "每天22:00汇总",
            "请把这份文档整理成三段",
            "",
        ],
    )
    def test_plain_text_is_not_touched(self, text):
        assert normalize_relative_time(text, now=NOW) == text

    def test_unparseable_clock_is_preserved(self):
        """「25点」不是合法时刻：加日期锚点但保留原文，绝不吞掉用户内容。"""
        assert normalize_relative_time("明天25点集合", now=NOW) == (
            "2026-11-25（明天）25点集合"
        )

    def test_already_normalized_is_idempotent(self):
        once = normalize_relative_time("后天上午十点交周报", now=NOW)
        twice = normalize_relative_time(once, now=NOW)
        assert twice == once


class TestBusinessTimeDisplay:
    def test_utc_naive_to_business_date(self):
        # 2026-11-21 20:00 UTC = 2026-11-22 04:00 北京时间
        value = datetime(2026, 11, 21, 20, 0)
        assert business_date_text(value, tz=BUSINESS_TZ) == "2026-11-22"
        assert business_datetime_text(value, tz=BUSINESS_TZ) == "2026-11-22 04:00"

    def test_invalid_value_returns_empty(self):
        assert business_date_text(None) == ""
        assert business_datetime_text("not-a-date") == ""
