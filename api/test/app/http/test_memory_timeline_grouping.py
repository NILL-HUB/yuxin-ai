"""时间线分组（`_group_diary_timeline`）的回归测试。

对应 2026-11-10 修掉的两个真实缺陷：
1. 时间线此前不筛 digest_kind → raw 流水与 daily/weekly/monthly 摘要混排；
2. 分组日期用 created_at → 摘要被挂到「生成那天」，而不是它总结的那几天。
"""

from app.http.user_routes_9 import _group_diary_timeline


def _entry(
    node_id, day, kind="raw", content="内容", p_start=None, p_end=None, created=None
):
    return {
        "node_id": node_id,
        "day": day,
        "digest_kind": kind,
        "period_start": p_start or day,
        "period_end": p_end or day,
        "content": content,
        "created_at": created or f"{day}T00:00:00",
    }


def test_daily_summary_and_raw_are_separated():
    entries = [
        _entry("raw-1", "2026-11-09", "raw", "用户：学陶艺"),
        _entry("raw-2", "2026-11-09", "raw", "用户：买了泥"),
        _entry("daily-1", "2026-11-09", "daily", "当天摘要"),
    ]
    days, periods = _group_diary_timeline(entries)

    assert periods == []
    assert len(days) == 1
    day = days[0]
    assert day["date"] == "2026-11-09"
    assert day["summary"]["memory_id"] == "daily-1"
    assert [x["memory_id"] for x in day["items"]] == ["raw-1", "raw-2"]
    assert day["total"] == 3


def test_day_without_summary_keeps_only_items():
    days, _ = _group_diary_timeline([_entry("raw-1", "2026-11-08", "raw")])
    assert days[0]["summary"] is None
    assert days[0]["total"] == 1


def test_weekly_monthly_go_to_periods_milestone_stays_in_day():
    entries = [
        _entry("w-1", "2026-11-09", "weekly", "周摘要", p_start="2026-11-03", p_end="2026-11-09"),
        _entry("m-1", "2026-11-01", "monthly", "月摘要", p_start="2026-11-01", p_end="2026-11-30"),
        _entry("ms-1", "2026-11-05", "milestone", "里程碑"),
        _entry("raw-1", "2026-11-09", "raw"),
    ]
    days, periods = _group_diary_timeline(entries)

    assert [p["memory_id"] for p in periods] == ["w-1", "m-1"]
    assert [d["date"] for d in days] == ["2026-11-09", "2026-11-05"]
    # 里程碑属于某一天，进当天条目
    assert [x["memory_id"] for x in days[1]["items"]] == ["ms-1"]
    # 跨期摘要不进任何一天
    assert all(x["memory_id"] != "w-1" for x in days[0]["items"])


def test_grouping_uses_period_start_not_created_day():
    """daily 摘要生成于次日，但必须归到它总结的那天。"""
    entries = [
        _entry(
            "daily-1",
            "2026-11-10",  # 生成日（次日）
            "daily",
            "11月9日的摘要",
            p_start="2026-11-09",
            p_end="2026-11-09",
        )
    ]
    days, _ = _group_diary_timeline(entries)
    assert days[0]["date"] == "2026-11-09"


def test_duplicate_daily_keeps_latest_only():
    entries = [
        _entry("daily-old", "2026-11-09", "daily", "旧摘要", created="2026-11-10T01:00:00"),
        _entry("daily-new", "2026-11-09", "daily", "新摘要", created="2026-11-10T09:00:00"),
    ]
    days, _ = _group_diary_timeline(entries)
    assert days[0]["summary"]["memory_id"] == "daily-new"
    assert days[0]["total"] == 1


def test_empty_entries():
    days, periods = _group_diary_timeline([])
    assert days == [] and periods == []


def test_days_sorted_desc():
    entries = [
        _entry("raw-1", "2026-11-01", "raw"),
        _entry("raw-2", "2026-11-09", "raw"),
    ]
    days, _ = _group_diary_timeline(entries)
    assert [d["date"] for d in days] == ["2026-11-09", "2026-11-01"]
