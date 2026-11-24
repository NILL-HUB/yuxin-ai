"""自我指涉查询的来源追溯（I-001）。

不变量：
1. 未完成的定时任务带**绝对执行时间 + 记录日期**；
2. 近 3 天日记带记录日期，且总条数 ≤ 5；
3. 定时任务在前（更可能是「刚才说的日程」的来源），日记补足剩余名额；
4. 机密/敏感内容先脱敏，不泄露原始号码；
5. 任一查询失败只降级该段，不影响另一段，也不抛异常；
6. admin 主体没有用户日程，返回空串。
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from internal.service.memory import recall_source_trace as src

BUSINESS_TZ = ZoneInfo("Asia/Shanghai")


@pytest.fixture(autouse=True)
def _fixed_business_time(monkeypatch):
    fixed = datetime(2026, 11, 24, 15, 0, tzinfo=BUSINESS_TZ)
    monkeypatch.setattr(
        "internal.core.agent.business_time.business_now", lambda: fixed
    )


def _task(name="交周报提醒", *, next_run=datetime(2026, 11, 24, 2, 0), created=datetime(2026, 11, 21, 4, 0)):
    return SimpleNamespace(
        name=name,
        prompt=f"提醒：{name}",
        next_run_at=next_run,
        created_at=created,
    )


def _row(content, created=datetime(2026, 11, 21, 4, 0)):
    return (content, created)


def _patch_queries(monkeypatch, *, tasks=(), rows=(), tasks_boom=False, rows_boom=False):
    def _tasks(_owner, *, limit):
        if tasks_boom:
            raise RuntimeError("db down")
        return list(tasks)[:limit]

    def _rows(_owner, *, cutoff, limit):
        if rows_boom:
            raise RuntimeError("db down")
        return list(rows)[:limit]

    monkeypatch.setattr(src, "_query_upcoming_tasks", _tasks)
    monkeypatch.setattr(src, "_query_recent_diaries", _rows)


def _owner_key():
    from internal.entity.memory_owner_entity import MemoryOwnerKey

    return MemoryOwnerKey.for_user(uuid4()).to_key()


class TestBuildSourceTrace:
    def test_renders_task_absolute_time_and_recorded_date(self, monkeypatch):
        _patch_queries(monkeypatch, tasks=[_task()])

        trace = src.build_source_trace(_owner_key())

        assert trace.startswith(src.HEADER)
        # 2026-11-24 02:00 UTC = 北京时间 10:00（I-001 的真实数据形态）
        assert "2026-11-24 10:00 执行" in trace
        assert "（记录于 2026-11-21）" in trace
        assert "交周报提醒" in trace

    def test_diaries_fill_remaining_slots_and_total_capped(self, monkeypatch):
        tasks = [_task(f"任务{i}") for i in range(3)]
        rows = [_row(f"用户问过：第{i}件事") for i in range(10)]
        _patch_queries(monkeypatch, tasks=tasks, rows=rows)

        trace = src.build_source_trace(_owner_key())
        lines = [line for line in trace.splitlines() if line.startswith("- ")]

        assert len(lines) == src.MAX_ITEMS == 5
        assert sum("定时任务" in line for line in lines) == 3
        assert sum("日记" in line for line in lines) == 2

    def test_task_failure_still_returns_diaries(self, monkeypatch):
        _patch_queries(monkeypatch, rows=[_row("用户问过：交周报")], tasks_boom=True)

        trace = src.build_source_trace(_owner_key())

        assert "日记" in trace and "交周报" in trace
        assert "定时任务" not in trace

    def test_diary_failure_still_returns_tasks(self, monkeypatch):
        _patch_queries(monkeypatch, tasks=[_task()], rows_boom=True)

        trace = src.build_source_trace(_owner_key())

        assert "定时任务" in trace and "交周报提醒" in trace
        assert "日记" not in trace

    def test_confidential_diary_is_redacted_or_skipped(self, monkeypatch):
        _patch_queries(monkeypatch, rows=[_row("我的手机号是 13800138000")])

        trace = src.build_source_trace(_owner_key())

        assert "13800138000" not in trace

    def test_admin_owner_returns_empty(self, monkeypatch):
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        _patch_queries(monkeypatch, tasks=[_task()], rows=[_row("用户问过：x")])

        trace = src.build_source_trace(MemoryOwnerKey.for_admin(uuid4()).to_key())

        assert trace == ""

    def test_topic_terms_prioritize_related_records(self, monkeypatch):
        """有主题词时只保留相关记录：问「周报」不应带出「夜间测试」任务。"""
        tasks = [_task("交周报提醒"), _task("夜间测试收尾检查")]
        rows = [_row("用户问过：现在几点"), _row("用户问过：帮我记一下周报")]
        _patch_queries(monkeypatch, tasks=tasks, rows=rows)

        trace = src.build_source_trace(_owner_key(), topic_terms=frozenset({"周报"}))

        assert "交周报提醒" in trace
        assert "周报" in trace
        assert "夜间测试收尾检查" not in trace
        assert "现在几点" not in trace

    def test_duplicate_diary_lines_are_deduped(self, monkeypatch):
        _patch_queries(
            monkeypatch,
            rows=[_row("用户问过：同一件事"), _row("用户问过：同一件事")],
        )

        trace = src.build_source_trace(_owner_key())
        lines = [line for line in trace.splitlines() if line.startswith("- ")]

        assert len(lines) == 1

    def test_no_data_returns_empty(self, monkeypatch):
        _patch_queries(monkeypatch)

        assert src.build_source_trace(_owner_key()) == ""


class TestWithSourceTrace:
    """召回结果追加来源段的接线（自我指涉才追加）。"""

    def _call(self, monkeypatch, *, plan, outcome, trace="以下是可核对的真实记录（系统数据，非模型推断）：\n- 定时任务「交周报提醒」：2026-11-24 10:00 执行（记录于 2026-11-21）"):
        from internal.service.memory import user_memory_recall as mod

        monkeypatch.setattr(
            "internal.lib.runtime_context.app_session_scope", nullcontext
        )
        if isinstance(trace, Exception):
            def _boom(_owner_key, **_kwargs):
                raise trace

            monkeypatch.setattr(
                "internal.service.memory.recall_source_trace.build_source_trace", _boom
            )
        else:
            monkeypatch.setattr(
                "internal.service.memory.recall_source_trace.build_source_trace",
                lambda _owner_key, **_kwargs: trace,
            )
        return mod._with_source_trace(
            outcome, plan=plan, owner_key=_owner_key(), max_chars=600
        )

    @staticmethod
    def _plan(self_reference: bool):
        return SimpleNamespace(self_reference=self_reference)

    def test_self_reference_appends_trace(self, monkeypatch):
        from internal.entity.memory_recall_entity import MemoryRecallOutcome

        outcome = self._call(
            monkeypatch,
            plan=self._plan(True),
            outcome=MemoryRecallOutcome(text="画像摘要"),
        )

        assert outcome.text.startswith("画像摘要")
        assert "系统数据，非模型推断" in outcome.text

    def test_plain_query_keeps_outcome(self, monkeypatch):
        from internal.entity.memory_recall_entity import MemoryRecallOutcome

        outcome = self._call(
            monkeypatch,
            plan=self._plan(False),
            outcome=MemoryRecallOutcome(text="普通召回"),
        )

        assert outcome.text == "普通召回"

    def test_trace_failure_is_swallowed(self, monkeypatch):
        from internal.entity.memory_recall_entity import MemoryRecallOutcome

        outcome = self._call(
            monkeypatch,
            plan=self._plan(True),
            outcome=MemoryRecallOutcome(text="画像摘要"),
            trace=RuntimeError("db down"),
        )

        assert outcome.text == "画像摘要"
