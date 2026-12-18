from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service.global_control_config_service import DEFAULT_CONFIGS
from internal.service import turn_context_source_service as module
from internal.service.turn_context_source_service import (
    TurnContextSourcePolicy,
    TurnContextSourceService,
)


def _set_config(monkeypatch, **overrides):
    cfg = dict(DEFAULT_CONFIGS["turn_context"])
    cfg.update(overrides)
    monkeypatch.setattr(
        module.GlobalControlConfigService,
        "get_turn_context",
        classmethod(lambda cls: cfg),
    )
    return cfg


class _StubSourceService(TurnContextSourceService):
    def __init__(self, data=None):
        super().__init__(db=None, redis_client=None)
        self.data = data or {}
        self.calls: dict[str, object] = {}

    def _fetch_work_items(self, account_uuid, states, *, max_items):
        self.calls["work_item_states"] = states
        return self.data.get("work_items", []), 0

    def _fetch_schedule_tasks(self, account_uuid, *, max_items):
        return self.data.get("schedule_tasks", []), len(self.data.get("schedule_tasks", []))

    def _fetch_active_task_sessions(self, account_uuid, *, max_items):
        return self.data.get("active_tasks", [])

    def _fetch_recent_failed_task_sessions(self, account_uuid, *, since, max_items):
        self.calls["failed_task_since"] = since
        return self.data.get("failed_tasks", [])

    def _fetch_recent_failed_schedule_tasks(self, account_uuid, *, since, max_items):
        self.calls["failed_schedule_since"] = since
        return self.data.get("failed_schedules", [])

    def _fetch_unread_proactive_items(self, account_uuid, *, max_items):
        return self.data.get("proactive_items", []), len(self.data.get("proactive_items", []))

    def _fetch_conversation_drafts(self, account_uuid, conversation_uuid, *, max_items):
        self.calls["draft_conversation"] = conversation_uuid
        return self.data.get("drafts", [])


def _sample_data(now):
    return {
        "work_items": [
            SimpleNamespace(
                title="完成周报",
                state="waiting_person",
                kind="chat_run",
                summary="等待确认发送",
                state_reason="",
                updated_at=now - timedelta(hours=1),
            )
        ],
        "schedule_tasks": [
            SimpleNamespace(
                name="周报提醒",
                enabled=True,
                status="active",
                next_run_at=now + timedelta(hours=2),
            )
        ],
        "active_tasks": [
            SimpleNamespace(agent_name="后台调研", status="running", summary="调研中", task_id="t1")
        ],
        "failed_tasks": [
            SimpleNamespace(agent_name="定时汇总", status="failed", summary="执行超时", task_id="t2")
        ],
        "failed_schedules": [
            SimpleNamespace(name="日报推送", last_result="接口失败")
        ],
        "proactive_items": [
            SimpleNamespace(
                kind="insight",
                title="发现新动态",
                summary="周报可以复盘",
                created_at=now - timedelta(minutes=10),
            )
        ],
        "drafts": [
            {"title": "成片草稿", "status": "draft", "version": 2, "summary": "粗剪"}
        ],
    }


@pytest.fixture(autouse=True)
def _patch_time_format(monkeypatch):
    monkeypatch.setattr(
        module,
        "format_business_datetime",
        lambda value: "2026-12-18 09:00" if value else "",
    )


def test_load_sources_collects_all_sources_and_orders(monkeypatch):
    _set_config(monkeypatch)
    account_id = uuid4()
    conversation_id = uuid4()
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))

    sections, dropped = service.load_sources(
        account_id=account_id,
        conversation_id=conversation_id,
        query="周报 待办 日程 后台任务 动态 工作台",
        entry_kind="assistant_agent",
        now=now,
    )

    assert [s["kind"] for s in sections] == [
        "work_items",
        "schedules",
        "background_tasks",
        "proactive_feed",
        "workbench",
    ]
    assert "完成周报" in sections[0]["text"]
    assert "等待你处理" in sections[0]["text"]
    assert "对话任务" in sections[0]["text"]
    assert "周报提醒" in sections[1]["text"] and "2026-12-18 09:00" in sections[1]["text"]
    assert "后台调研" in sections[2]["text"]
    assert "定时汇总" in sections[2]["text"] and "执行超时" in sections[2]["text"]
    assert "日报推送" in sections[2]["text"] and "接口失败" in sections[2]["text"]
    assert "- [发现] 发现新动态：周报可以复盘" in sections[3]["text"]
    assert "成片草稿" in sections[4]["text"] and "草稿（v2）" in sections[4]["text"]
    assert dropped == []
    assert service.calls["draft_conversation"] == conversation_id
    # 未终态状态用于工作项来源（不查询 done/cancelled）
    assert "done" not in service.calls["work_item_states"]
    assert "cancelled" not in service.calls["work_item_states"]
    assert "waiting_person" in service.calls["work_item_states"]


@pytest.mark.parametrize("entry_kind", ["web_app", "openapi", "app_debug", "admin_agent"])
def test_load_sources_short_circuits_non_user_profiles(monkeypatch, entry_kind):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))

    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程 后台任务 动态 工作台",
        entry_kind=entry_kind,
        now=now,
    )

    assert sections == []
    assert dropped == []
    assert service.calls == {}


def test_load_sources_disabled_global_and_per_source(monkeypatch):
    _set_config(monkeypatch, enabled=False)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))
    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程",
        entry_kind="assistant_agent",
        now=now,
    )
    assert sections == []
    assert len(dropped) == 5
    assert {d["reason"] for d in dropped} == {"disabled"}
    assert service.calls == {}

    _set_config(monkeypatch, schedules_enabled=False, workbench_enabled=False)
    service = _StubSourceService(_sample_data(now))
    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程 后台任务 动态 工作台",
        entry_kind="assistant_agent",
        now=now,
    )
    assert {s["kind"] for s in sections} == {"work_items", "background_tasks", "proactive_feed"}
    skipped = {d["kind"]: d["reason"] for d in dropped}
    assert skipped["schedules"] == "source_disabled"
    assert skipped["workbench"] == "source_disabled"


def test_load_sources_relevance_gate_drops_unrelated_sources(monkeypatch):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))

    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="今天天气怎么样",
        entry_kind="assistant_agent",
        now=now,
    )

    assert sections == []
    assert dropped
    assert all(item["reason"] == "not_relevant" for item in dropped)


def test_load_sources_fail_open_when_one_source_raises(monkeypatch):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))

    def _boom(**_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "_load_schedules_text", _boom)
    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程 后台任务 动态 工作台",
        entry_kind="assistant_agent",
        now=now,
    )

    assert "work_items" in {s["kind"] for s in sections}
    error_drops = [d for d in dropped if d["kind"] == "schedules"]
    assert error_drops and error_drops[0]["reason"] == "load_error"


def test_load_sources_applies_per_source_and_total_budget(monkeypatch):
    _set_config(
        monkeypatch,
        work_items_max_chars=30,
        total_max_chars=10,
        max_items=3,
    )
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))
    sections, dropped = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程 后台任务 动态 工作台",
        entry_kind="assistant_agent",
        now=now,
    )

    assert len(sections) == 1
    assert len(sections[0]["text"]) <= 10
    assert sections[0]["truncated"] is True
    assert any(d["reason"] == "total_budget" for d in dropped)

    _set_config(monkeypatch, work_items_max_chars=12, total_max_chars=1200)
    service = _StubSourceService(_sample_data(now))
    sections, _ = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办",
        entry_kind="assistant_agent",
        now=now,
    )
    assert len(sections[0]["text"]) == 12
    assert sections[0]["text"].endswith("…")
    assert sections[0]["truncated"] is True


def test_load_sources_time_window_and_source_filters(monkeypatch):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    data = _sample_data(now)
    data["work_items"].append(
        SimpleNamespace(
            title="很久以前的周报待办",
            state="waiting_person",
            kind="chat_run",
            summary="",
            state_reason="",
            updated_at=now - timedelta(hours=25),
        )
    )
    data["schedule_tasks"].extend(
        [
            SimpleNamespace(name="太远日程", enabled=True, status="active", next_run_at=now + timedelta(hours=25)),
            SimpleNamespace(name="停用日程", enabled=False, status="active", next_run_at=now + timedelta(hours=2)),
            SimpleNamespace(name="暂停日程", enabled=True, status="paused", next_run_at=now + timedelta(hours=2)),
        ]
    )
    data["proactive_items"].append(
        SimpleNamespace(kind="insight", title="旧动态", summary="旧", created_at=now - timedelta(hours=25))
    )
    data["drafts"].extend(
        [
            {"title": "已出片草稿", "status": "rendered", "version": 1, "summary": ""},
            {"title": "渲染中草稿", "status": "rendering", "version": 3, "summary": ""},
        ]
    )
    service = _StubSourceService(data)

    sections, _ = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query="待办 日程 后台任务 动态 工作台",
        entry_kind="assistant_agent",
        now=now,
    )

    by_kind = {section["kind"]: section["text"] for section in sections}
    assert "很久以前的周报待办" not in by_kind["work_items"]
    assert "太远日程" not in by_kind["schedules"]
    assert "停用日程" not in by_kind["schedules"]
    assert "暂停日程" not in by_kind["schedules"]
    assert "旧动态" not in by_kind["proactive_feed"]
    assert "已出片草稿" not in by_kind["workbench"]
    assert "渲染中草稿" in by_kind["workbench"]
    assert service.calls["failed_task_since"] == now - timedelta(hours=24)
    assert service.calls["failed_schedule_since"] == now - timedelta(hours=24)


def test_load_sources_workbench_requires_conversation(monkeypatch):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService({"drafts": _sample_data(now)["drafts"]})
    sections, _ = service.load_sources(
        account_id=uuid4(),
        conversation_id="",
        query="工作台 草稿",
        entry_kind="assistant_agent",
        now=now,
    )
    assert sections == []
    assert "draft_conversation" not in service.calls


def test_work_items_exclude_current_chat_run_only(monkeypatch):
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    current_conv = uuid4()
    other_conv = uuid4()
    service = _StubSourceService(
        {
            "work_items": [
                SimpleNamespace(
                    title="请不要调用任何工具当前提问",
                    state="running",
                    kind="chat_run",
                    summary="当前问题",
                    state_reason="",
                    conversation_id=current_conv,
                    updated_at=now,
                ),
                SimpleNamespace(
                    title="其他会话进行中的任务",
                    state="running",
                    kind="chat_run",
                    summary="其他对话",
                    state_reason="",
                    conversation_id=other_conv,
                    updated_at=now,
                ),
                SimpleNamespace(
                    title="当前会话等待处理的历史待办",
                    state="waiting_person",
                    kind="chat_run",
                    summary="需要确认",
                    state_reason="",
                    conversation_id=current_conv,
                    updated_at=now,
                ),
            ]
        }
    )
    sections, _ = service.load_sources(
        account_id=uuid4(),
        conversation_id=current_conv,
        query="看看待办",
        entry_kind="assistant_agent",
        now=now,
    )
    text = sections[0]["text"]
    assert "请不要调用任何工具当前提问" not in text
    assert "其他会话进行中的任务" in text
    assert "当前会话等待处理的历史待办" in text


def test_source_policy_terms_and_hints():
    assert "周报" in TurnContextSourcePolicy.terms("帮我看看周报")
    assert "deploy" in TurnContextSourcePolicy.terms("please deploy")
    assert "什么" not in TurnContextSourcePolicy.terms("什么")
    assert TurnContextSourcePolicy.is_relevant(
        query="今天有什么待办", text="完全不相关的标题", source_kind="work_items"
    )
    assert not TurnContextSourcePolicy.is_relevant(
        query="今天天气怎么样", text="完成周报", source_kind="work_items"
    )
    assert TurnContextSourcePolicy.is_relevant(
        query="我的周报进度", text="完成周报", source_kind="work_items"
    )


@pytest.mark.parametrize(
    ("entry_kind", "query", "expected_kinds"),
    [
        (
            "assistant_agent",
            "周报 待办 日程 后台任务 动态 工作台",
            ["work_items", "schedules", "background_tasks", "proactive_feed", "workbench"],
        ),
        ("assistant_agent", "今天天气怎么样", []),
        ("web_app", "周报 待办 日程 后台任务 动态 工作台", []),
        ("openapi", "周报 待办 日程 后台任务 动态 工作台", []),
        ("app_debug", "周报 待办 日程 后台任务 动态 工作台", []),
        ("admin_agent", "周报 待办 日程 后台任务 动态 工作台", []),
    ],
)
def test_source_visibility_matrix_by_entry_and_relevance(
    monkeypatch, entry_kind, query, expected_kinds
):
    """意图 × 入口矩阵：只有用户账户入口且查询相关时注入；其余入口零查询。"""
    _set_config(monkeypatch)
    now = datetime(2026, 12, 18, 4, 0, 0)
    service = _StubSourceService(_sample_data(now))
    sections, _ = service.load_sources(
        account_id=uuid4(),
        conversation_id=uuid4(),
        query=query,
        entry_kind=entry_kind,
        now=now,
    )
    assert [section["kind"] for section in sections] == expected_kinds
    if expected_kinds == [] and entry_kind != "assistant_agent":
        assert service.calls == {}
