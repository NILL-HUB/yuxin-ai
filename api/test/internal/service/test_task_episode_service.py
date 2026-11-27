"""任务片段事实层：结果判定、过程统计与归因规则。

锁定 P0 口径：只写有证据的结论（正常结束 = pending，不虚报 resolved）；
blocked/cancelled 不算工具失败；归因按「结果被拒 > 稳定性 > 工具失败 > 能力缺失」。
"""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.service.task_episode_service import (
    ATTRIBUTION_CAPABILITY_GAP,
    ATTRIBUTION_EXECUTION_INSTABILITY,
    ATTRIBUTION_TOOL_FAILURE,
    OUTCOME_ABANDONED,
    OUTCOME_FAILED,
    OUTCOME_PENDING,
    OUTCOME_UNRESOLVED,
    TaskEpisodeService,
    build_episode_payload,
    count_subtasks,
    count_tool_stats,
    infer_attribution,
    normalize_task_signature,
    resolve_message_outcome,
)


# ── 任务指纹 ─────────────────────────────────────────────────────


def test_signature_normalizes_case_whitespace_and_punctuation():
    assert normalize_task_signature("  帮我  整理一下，这个 表格！ ") == "帮我整理一下这个表格"


def test_signature_truncates_to_limit():
    assert len(normalize_task_signature("a" * 400)) == 255


# ── 终态判定 ─────────────────────────────────────────────────────


def test_outcome_error_is_failed():
    assert resolve_message_outcome(status="error", answer="x", has_answer_event=True) == (
        OUTCOME_FAILED,
        "error",
    )


def test_outcome_timeout_is_failed():
    assert resolve_message_outcome(status="timeout", answer="x", has_answer_event=True) == (
        OUTCOME_FAILED,
        "timeout",
    )


def test_outcome_stop_is_abandoned():
    assert resolve_message_outcome(status="stop", answer="x", has_answer_event=True) == (
        OUTCOME_ABANDONED,
        "user_stop",
    )


def test_outcome_client_disconnect_is_abandoned():
    assert resolve_message_outcome(
        status="stop", answer="x", has_answer_event=True, client_disconnected=True
    ) == (OUTCOME_ABANDONED, "client_disconnect")


def test_outcome_empty_answer_is_failed():
    assert resolve_message_outcome(status="normal", answer="", has_answer_event=False) == (
        OUTCOME_FAILED,
        "empty_answer",
    )


def test_outcome_all_subtasks_blocked_is_failed():
    assert resolve_message_outcome(
        status="normal",
        answer="部分结果",
        has_answer_event=True,
        blocked_subtasks=2,
        subtask_total=2,
    ) == (OUTCOME_FAILED, "blocked")


def test_outcome_normal_completion_stays_pending_not_resolved():
    """关键口径：没报错 ≠ 成功，必须等后续信号回填。"""
    assert resolve_message_outcome(
        status="normal", answer="完整回答", has_answer_event=True
    ) == (OUTCOME_PENDING, "")


# ── 归因规则 ─────────────────────────────────────────────────────


def test_attribution_timeout_is_execution_instability():
    assert infer_attribution(
        outcome=OUTCOME_FAILED, end_reason="timeout", tool_calls=3, tool_failures=3
    ) == ATTRIBUTION_EXECUTION_INSTABILITY


def test_attribution_tool_failure_dominates_capability_gap():
    assert infer_attribution(
        outcome=OUTCOME_FAILED,
        end_reason="blocked",
        tool_calls=4,
        tool_failures=3,
    ) == ATTRIBUTION_TOOL_FAILURE


def test_attribution_blocked_without_tool_failures_is_capability_gap():
    assert infer_attribution(
        outcome=OUTCOME_FAILED, end_reason="blocked", tool_calls=1, tool_failures=0
    ) == ATTRIBUTION_CAPABILITY_GAP


def test_attribution_skips_user_stop_and_pending():
    assert infer_attribution(outcome=OUTCOME_ABANDONED, end_reason="user_stop") == ""
    assert infer_attribution(outcome=OUTCOME_PENDING, end_reason="") == ""


def test_attribution_error_text_with_timeout_hint():
    assert infer_attribution(
        outcome=OUTCOME_FAILED, end_reason="error", error_text="LLM request timeout"
    ) == ATTRIBUTION_EXECUTION_INSTABILITY


# ── 过程统计 ─────────────────────────────────────────────────────


def _thought(event, *, event_id=None, tool="", progress=None, observation=""):
    payload = {"progress": progress} if progress is not None else {}
    return AgentThought(
        id=event_id or uuid4(),
        task_id=uuid4(),
        event=event,
        tool=tool,
        tool_input=payload,
        observation=observation,
    )


def test_tool_stats_counts_success_failure_and_blocked_separately():
    ok = uuid4()
    bad = uuid4()
    blocked = uuid4()
    unknown = uuid4()
    thoughts = [
        _thought(QueueEvent.AGENT_ACTION, event_id=ok, tool="search"),
        _thought(QueueEvent.AGENT_PROGRESS, event_id=ok, tool="search", progress={"status": "success"}),
        _thought(QueueEvent.AGENT_ACTION, event_id=bad, tool="write"),
        _thought(QueueEvent.AGENT_ACTION, event_id=blocked, tool="delete"),
        _thought(QueueEvent.AGENT_PROGRESS, event_id=blocked, tool="delete", progress={"status": "error", "reason": "blocked"}),
        _thought(QueueEvent.AGENT_ACTION, event_id=unknown, tool="fetch"),
        _thought(QueueEvent.AGENT_PROGRESS, event_id=bad, tool="write", progress={"status": "error", "reason": "timeout"}),
    ]

    calls, failures, blocked_count = count_tool_stats(thoughts)

    assert calls == 4
    assert failures == 1  # 只有 bad 计入失败；blocked 与 unknown 都不算
    assert blocked_count == 1


def test_tool_stats_ignores_progress_events_without_action():
    thoughts = [
        _thought(QueueEvent.AGENT_PROGRESS, tool="search", progress={"status": "success"}),
    ]
    assert count_tool_stats(thoughts) == (0, 0, 0)


def test_subtask_stats_use_plan_size_and_completed_errors():
    routing_decision = {"task_plan_summary": {"agents": [{"id": "a"}, {"id": "b"}]}}
    thoughts = [
        _thought(
            QueueEvent.SUBTASK_COMPLETED,
            event_id=uuid4(),
            progress={"status": "error"},
        ),
    ]
    assert count_subtasks(thoughts, routing_decision) == (2, 1)


# ── payload 与落库幂等 ───────────────────────────────────────────


def test_build_payload_marks_failed_and_attribution():
    payload = build_episode_payload(
        account_id=uuid4(),
        conversation_id=uuid4(),
        message_id=uuid4(),
        app_id=uuid4(),
        app_config_id=None,
        invoke_from="assistant_agent",
        query="帮我导出报表",
        answer="",
        status="error",
        error_text="upstream timeout",
        latency_ms=1200,
        total_token_count=100,
        total_price=0.01,
        agent_thoughts=[],
        routing_decision={"intent": "data_export"},
    )

    assert payload["outcome"] == OUTCOME_FAILED
    assert payload["end_reason"] == "error"
    assert payload["attribution"] == ATTRIBUTION_EXECUTION_INSTABILITY
    assert payload["task_category"] == "data_export"
    assert payload["task_signature"] == "帮我导出报表"
    assert payload["latency_ms"] == 1200


class _QueryStub:
    def __init__(self, first_result=None):
        self._first_result = first_result

    def filter(self, *_args, **_kwargs):
        return self

    def first(self):
        return self._first_result


class _SessionStub:
    def __init__(self, existing=None):
        self._existing = existing
        self.added = []

    def query(self, *_args, **_kwargs):
        return _QueryStub(self._existing)

    def add(self, instance):
        self.added.append(instance)


@contextmanager
def _auto_commit():
    yield


def _service(existing=None):
    session = _SessionStub(existing)
    db = SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())
    return TaskEpisodeService(db), session


def _persist_kwargs():
    return dict(
        account_id=uuid4(),
        conversation_id=uuid4(),
        message_id=uuid4(),
        app_id=uuid4(),
        invoke_from="assistant_agent",
        query="整理表格",
        answer="已完成",
        status="normal",
        agent_thoughts=[],
        routing_decision=None,
    )


def test_persist_inserts_new_episode():
    service, session = _service()
    episode = service.persist_for_message(**_persist_kwargs())

    assert episode is not None
    assert len(session.added) == 1
    assert episode.outcome == OUTCOME_PENDING


def test_persist_is_idempotent_by_message_id():
    from internal.model.task_episode import TaskEpisode

    existing = TaskEpisode()
    service, session = _service(existing)
    episode = service.persist_for_message(**_persist_kwargs())

    assert episode is existing
    assert len(session.added) == 1  # 只 attach，不新建
    assert existing.task_signature == "整理表格"
    assert existing.outcome == OUTCOME_PENDING


def test_mark_user_reaction_keeps_failed_outcome():
    """已判定的失败不能被后续纠正抹掉，只补 user_reaction。"""
    from internal.model.task_episode import TaskEpisode

    existing = TaskEpisode()
    existing.outcome = OUTCOME_FAILED
    existing.attribution = "tool_failure"
    existing.user_reaction = {}
    service, _session = _service(existing)

    service.mark_user_reaction(
        message_id=uuid4(),
        reaction={"correction": True},
        outcome="unresolved",
        attribution="result_unacceptable",
    )

    assert existing.outcome == OUTCOME_FAILED
    assert existing.attribution == "tool_failure"
    assert existing.user_reaction["correction"] is True


def test_mark_user_reaction_promotes_pending_to_unresolved():
    from internal.model.task_episode import TaskEpisode

    existing = TaskEpisode()
    existing.outcome = OUTCOME_PENDING
    existing.attribution = ""
    existing.user_reaction = {}
    service, _session = _service(existing)

    service.mark_user_reaction(
        message_id=uuid4(),
        reaction={"correction": True},
        outcome="unresolved",
        attribution="result_unacceptable",
    )

    assert existing.outcome == "unresolved"
    assert existing.attribution == "result_unacceptable"


def test_mark_user_reaction_can_restore_resolved_after_mistaken_thumbs_down():
    """改评：误点踩后点赞，unresolved 必须能恢复 resolved。"""
    from internal.model.task_episode import TaskEpisode

    existing = TaskEpisode()
    existing.outcome = OUTCOME_UNRESOLVED
    existing.attribution = "result_unacceptable"
    existing.user_reaction = {}
    service, _session = _service(existing)

    service.mark_user_reaction(
        message_id=uuid4(),
        reaction={"feedback": "positive"},
        outcome="resolved",
        attribution="",
    )

    assert existing.outcome == "resolved"
    assert existing.attribution == ""


# ── 重问检测（embedding） ────────────────────────────────────────


def test_cosine_similarity_basic():
    from internal.service.task_episode_service import cosine_similarity

    assert cosine_similarity([1, 0], [1, 0]) == 1.0
    assert cosine_similarity([1, 0], [0, 1]) == 0.0
    assert cosine_similarity([], [1, 0]) == 0.0
    assert cosine_similarity([1, 0], [1, 0, 0]) == 0.0


def _episode(*, signature, created_at, account_id=None, outcome=OUTCOME_PENDING):
    from internal.model.task_episode import TaskEpisode

    episode = TaskEpisode()
    episode.account_id = account_id or uuid4()
    episode.message_id = uuid4()
    episode.task_signature = signature
    episode.created_at = created_at
    episode.outcome = outcome
    episode.user_reaction = {}
    return episode


class _RowsQueryStub:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, _count):
        return self

    def all(self):
        return self._rows


class _EpisodeSessionStub:
    def __init__(self, rows):
        self._rows = rows
        self.added = []

    def query(self, *_args, **_kwargs):
        return _RowsQueryStub(self._rows)

    def add(self, instance):
        self.added.append(instance)


class _EmbeddingsStub:
    def __init__(self, mapping):
        self._mapping = mapping

    def embed_query(self, text):
        if text not in self._mapping:
            raise RuntimeError("embedding unavailable")
        return self._mapping[text]


class _EmbeddingsServiceStub:
    def __init__(self, mapping):
        self.embeddings = _EmbeddingsStub(mapping)


def _repeat_service(monkeypatch, rows, mapping):
    import app.http.app as app_module

    monkeypatch.setattr(
        app_module.injector, "get", lambda _cls: _EmbeddingsServiceStub(mapping)
    )
    session = _EpisodeSessionStub(rows)
    db = SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())
    return TaskEpisodeService(db), session


def test_collect_executed_agent_ids_filters_task_placeholders():
    from internal.service.task_episode_service import collect_executed_agent_ids

    agent_id = str(uuid4())
    ids = collect_executed_agent_ids(
        {
            "task_plan_summary": {
                "agents": [
                    {"agent_id": agent_id},
                    {"agent_id": "t1"},
                    {"agent_id": ""},
                    {"agent_id": agent_id},
                ]
            }
        }
    )

    assert ids == [agent_id]


def test_collect_executed_agent_ids_handles_missing_summary():
    from internal.service.task_episode_service import collect_executed_agent_ids

    assert collect_executed_agent_ids(None) == []
    assert collect_executed_agent_ids({}) == []


def test_detect_repeats_marks_previous_unresolved(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    account = uuid4()
    first = _episode(
        signature="导出报表", created_at=now - timedelta(minutes=10), account_id=account
    )
    second = _episode(
        signature="帮我导出报表", created_at=now - timedelta(minutes=2), account_id=account
    )
    service, _session = _repeat_service(
        monkeypatch,
        [first, second],
        {"导出报表": [1.0, 0.0], "帮我导出报表": [0.99, 0.01]},
    )

    result = service.detect_repeats(account_id=str(account))

    assert result["repeated"] == 1
    assert first.outcome == OUTCOME_UNRESOLVED
    assert first.attribution == "result_unacceptable"
    assert first.user_reaction["repeated"] is True
    assert first.user_reaction["repeated_by_message_id"] == str(second.message_id)


def test_detect_repeats_ignores_dissimilar_questions(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    account = uuid4()
    first = _episode(
        signature="导出报表", created_at=now - timedelta(minutes=10), account_id=account
    )
    second = _episode(
        signature="写一首诗", created_at=now - timedelta(minutes=2), account_id=account
    )
    service, _session = _repeat_service(
        monkeypatch,
        [first, second],
        {"导出报表": [1.0, 0.0], "写一首诗": [0.0, 1.0]},
    )

    assert service.detect_repeats(account_id=str(account))["repeated"] == 0
    assert first.outcome == OUTCOME_PENDING


def test_detect_repeats_ignores_questions_beyond_gap(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    account = uuid4()
    first = _episode(
        signature="导出报表", created_at=now - timedelta(hours=72), account_id=account
    )
    second = _episode(
        signature="帮我导出报表", created_at=now - timedelta(hours=47), account_id=account
    )
    service, _session = _repeat_service(
        monkeypatch,
        [first, second],
        {"导出报表": [1.0, 0.0], "帮我导出报表": [0.99, 0.01]},
    )

    assert service.detect_repeats(account_id=str(account))["repeated"] == 0


def test_detect_repeats_degrades_when_embedding_fails(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC).replace(tzinfo=None)
    account = uuid4()
    first = _episode(
        signature="导出报表", created_at=now - timedelta(minutes=10), account_id=account
    )
    second = _episode(
        signature="帮我导出报表", created_at=now - timedelta(minutes=2), account_id=account
    )
    service, _session = _repeat_service(monkeypatch, [first, second], {})

    result = service.detect_repeats(account_id=str(account))

    assert result["repeated"] == 0
    assert first.outcome == OUTCOME_PENDING


# ── LLM 失败归因 ─────────────────────────────────────────────────


class _PromptStub:
    def format(self, **_kwargs):
        return "rendered"


def _attribution_service(monkeypatch, rows, *, reply=None, raises=None):
    from internal.service.language_model_service import LanguageModelService
    from internal.service.memory.llm_activity_probe import LLMActivityProbe
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    monkeypatch.setattr(
        SystemPromptLibraryService,
        "get_prompt_or_default",
        lambda _self, _key: _PromptStub(),
    )
    monkeypatch.setattr(
        LanguageModelService,
        "get_feature_model",
        classmethod(lambda _cls, _key: object()),
    )

    def _invoke(_cls, _llm, _prompt, **_kwargs):
        if raises is not None:
            raise raises
        return SimpleNamespace(content=reply)

    monkeypatch.setattr(LLMActivityProbe, "invoke_with_probe", classmethod(_invoke))

    session = _EpisodeSessionStub(rows)
    db = SimpleNamespace(session=session, auto_commit=lambda: _auto_commit())
    return TaskEpisodeService(db)


def _failed_episode():
    from datetime import UTC, datetime

    episode = _episode(
        signature="导出报表",
        created_at=datetime.now(UTC).replace(tzinfo=None),
        outcome=OUTCOME_FAILED,
    )
    episode.attribution = ""
    return episode


def test_attribute_failures_writes_valid_enum(monkeypatch):
    episode = _failed_episode()
    service = _attribution_service(
        monkeypatch,
        [episode],
        reply='{"attribution": "tool_misuse", "reason": "参数用错"}',
    )

    result = service.attribute_failures(account_id=str(uuid4()))

    assert result == {"scanned": 1, "attributed": 1}
    assert episode.attribution == "tool_misuse"


def test_attribute_failures_skips_invalid_enum(monkeypatch):
    episode = _failed_episode()
    service = _attribution_service(
        monkeypatch, [episode], reply='{"attribution": "made_up", "reason": "x"}'
    )

    result = service.attribute_failures(account_id=str(uuid4()))

    assert result == {"scanned": 1, "attributed": 0}
    assert episode.attribution == ""


def test_attribute_failures_skips_on_llm_error(monkeypatch):
    episode = _failed_episode()
    service = _attribution_service(monkeypatch, [episode], raises=RuntimeError("boom"))

    assert service.attribute_failures(account_id=str(uuid4())) == {
        "scanned": 1,
        "attributed": 0,
    }
    assert episode.attribution == ""


def test_attribute_failures_returns_empty_without_samples(monkeypatch):
    service = _attribution_service(monkeypatch, [], reply="{}")

    assert service.attribute_failures(account_id=str(uuid4())) == {
        "scanned": 0,
        "attributed": 0,
    }


def test_bump_source_skill_usage_only_for_skill_backed_app(monkeypatch):
    """App 执行 → 来源技能真实使用计数（Skill↔App 闭环）。"""
    from internal.core.agent import tool_runtime  # noqa: F401 - keep runtime import shape
    from internal.service.memory import skill_emergence

    service, session = _service()
    calls = []
    monkeypatch.setattr(
        skill_emergence.SkillEmergence,
        "bump_use",
        lambda self, owner_key, skill_id: calls.append((owner_key, skill_id)) or True,
    )
    app = SimpleNamespace(
        agent_metadata={"source_skill_ids": ["skill-a", "skill-b"]}
    )
    session.get = lambda _model, _app_id: app
    account_id = uuid4()

    service._bump_source_skill_usage(
        SimpleNamespace(
            id=uuid4(), app_id=uuid4(), account_id=account_id
        )
    )

    assert [skill_id for _owner, skill_id in calls] == ["skill-a", "skill-b"]
    assert all(owner == str(account_id) for owner, _skill in calls)
