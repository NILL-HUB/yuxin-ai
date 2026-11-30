"""时间戳序列化必须按 UTC 解释 naive datetime（修「审计日志早 8 小时」）。

## 真实故障（2026-11-30 生产实测，超管 E 报告）

管理员在 10:04（CST）做了一次操作，审计日志回读 `created_at=1795975466`
→ `fromtimestamp` 得到 `02:04`，**早了 8 小时**。同一 bug 也出现在
提案的 `reviewed_at`（09:55 审批，回读 01:55）。

## 根因

项目所有 `Column(DateTime)`（无 timezone）配合 `server_default=CURRENT_TIMESTAMP`
存的是 **naive UTC**。Python 的 `dt.timestamp()` 对无时区 datetime 会按
**本地时区** 解释，于是在东八区机器上把 UTC 02:04 当成 CST 02:04，
epoch 比真实值小 8 小时。

影响面（全仓 8 处 `int(x.timestamp())` 写法）：
- audit_log_service（审计日志）
- agent_creation_proposal_service（created_at / reviewed_at）
- quality_insight_service（2 处）
- public_app_service（2 处）
- home_session_router、payment_config_service

## 守卫

`naive_utc_epoch` 是读侧时间口径的**单一权威入口**，本文件锁住它的语义。
"""
from datetime import UTC, datetime, timedelta, timezone

from internal.lib.helper import naive_utc_epoch


def test_naive_utc_epoch_treats_naive_as_utc():
    """naive datetime 必须按 UTC 解释（不随机器本地时区漂移）。"""
    # 2026-11-30 02:04:26 UTC
    naive = datetime(2026, 11, 30, 2, 4, 26)
    expected = int(datetime(2026, 11, 30, 2, 4, 26, tzinfo=UTC).timestamp())
    assert naive_utc_epoch(naive) == expected


def test_naive_utc_epoch_matches_aware_utc():
    """同一时刻的 naive-UTC 与 aware-UTC 必须得到相同 epoch。"""
    naive = datetime(2026, 11, 30, 2, 4, 26)
    aware = datetime(2026, 11, 30, 2, 4, 26, tzinfo=UTC)
    assert naive_utc_epoch(naive) == naive_utc_epoch(aware)


def test_naive_utc_epoch_handles_other_timezone_input():
    """带非 UTC 时区的 aware datetime 按真实时刻换算，不丢偏移。"""
    cst = timezone(timedelta(hours=8))
    aware_cst = datetime(2026, 11, 30, 10, 4, 26, tzinfo=cst)  # == 02:04:26 UTC
    expected = int(datetime(2026, 11, 30, 2, 4, 26, tzinfo=UTC).timestamp())
    assert naive_utc_epoch(aware_cst) == expected


def test_naive_utc_epoch_none_returns_default():
    assert naive_utc_epoch(None) == 0
    assert naive_utc_epoch(None, default=123) == 123


def test_naive_utc_epoch_is_eight_hours_ahead_of_naive_local_interpretation():
    """回归守卫：在东八区里，旧写法会比正确值小 8 小时。

    不依赖运行环境时区——直接比较「按本地解释」与「按 UTC 解释」的差值只在
    本地时区非 UTC 时成立，故这里显式构造两者对比，断言正确实现走的是 UTC 分支。
    """
    naive = datetime(2026, 11, 30, 2, 4, 26)
    correct = int(naive.replace(tzinfo=UTC).timestamp())
    # 旧写法（本地时区解释）：在 UTC 机器上与 correct 相同，在 CST 机器上小 8h。
    # 断言我们返回的始终是 UTC 口径。
    assert naive_utc_epoch(naive) == correct
