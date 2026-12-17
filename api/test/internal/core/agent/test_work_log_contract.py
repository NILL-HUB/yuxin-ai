"""Work Log Turn/Row 契约守卫（Phase 1）。

用户面进度载荷必须携带稳定行标识与行类型，前端与历史回放才能不再靠
`stage` 猜卡片类型；历史消息读取时由同一 helper 补齐，禁止前端自造分类。
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from internal.core.agent.user_progress import (
    ProgressStage,
    ProgressStatus,
    build_progress_thought,
)
from internal.core.agent.work_log import (
    apply_work_log_contract,
    enrich_work_log_tool_input,
    resolve_progress_row_kind,
)


def _progress(thought):
    return thought.tool_input["progress"]


def test_build_progress_thought_emits_row_contract_fields():
    task_id = uuid.uuid4()
    thought = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.TOOL,
        status=ProgressStatus.RUNNING,
        tool_name="web_search",
    )
    payload = _progress(thought)

    assert payload["row_id"] == payload["event_id"] == str(thought.id)
    assert payload["turn_id"] == str(task_id)
    assert payload["row_kind"] == "tool"


def test_row_kind_covers_user_visible_stages():
    task_id = uuid.uuid4()

    thought = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.THOUGHT,
        status=ProgressStatus.RUNNING,
        text="我先查一下资料",
    )
    assert _progress(thought)["row_kind"] == "thought"

    memory = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.MEMORY,
        status=ProgressStatus.SUCCESS,
        memory_items=["偏好简洁周报"],
    )
    assert _progress(memory)["row_kind"] == "memory"

    plan = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.PLAN,
        status=ProgressStatus.SUCCESS,
        steps=[{"text": "查资料", "status": "pending"}],
    )
    assert _progress(plan)["row_kind"] == "plan"

    ask = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.TOOL,
        status=ProgressStatus.RUNNING,
        user_action={"type": "clarify", "question": "要查哪一个？"},
    )
    assert _progress(ask)["row_kind"] == "ask"

    dispatch = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.DISPATCH,
        status=ProgressStatus.SUCCESS,
        agents=[{"id": "a1", "name": "资料检索"}],
    )
    assert _progress(dispatch)["row_kind"] == "dispatch"

    agent = build_progress_thought(
        task_id=task_id,
        stage=ProgressStage.AGENT,
        status=ProgressStatus.RUNNING,
        agent_id="a1",
        agent_name="资料检索",
    )
    assert _progress(agent)["row_kind"] == "agent"


def test_history_payload_is_enriched_by_single_helper():
    event_id = str(uuid.uuid4())
    legacy_tool_input = {
        "progress": {
            "event_id": event_id,
            "stage": "memory",
            "status": "success",
            "narration": {"kind": "memory", "memory_items": ["偏好简洁周报"]},
        }
    }

    enriched = enrich_work_log_tool_input(
        legacy_tool_input, turn_id="message-1", row_id="db-row-1"
    )
    progress = enriched["progress"]

    assert progress["row_id"] == event_id
    assert progress["turn_id"] == "message-1"
    assert progress["row_kind"] == "memory"
    # 幂等：历史回放/重复序列化不会改变结果
    assert enrich_work_log_tool_input(enriched, turn_id="message-1") == enriched
    # 原始输入不得被原地修改
    assert "row_kind" not in legacy_tool_input["progress"]


def test_non_progress_tool_input_is_left_untouched():
    tool_input = {"query": "x"}

    assert enrich_work_log_tool_input(tool_input, turn_id="m") == tool_input


def test_apply_work_log_contract_resolves_unknown_stage_to_progress():
    payload = apply_work_log_contract(
        {"event_id": "e1", "stage": "weird_custom_stage"},
        turn_id="turn-1",
        row_id="row-fallback",
    )

    assert payload["row_kind"] == "weird_custom_stage"
    assert payload["row_id"] == "e1"
    assert payload["turn_id"] == "turn-1"
    assert resolve_progress_row_kind({"stage": "tool"}) == "tool"


def test_missing_event_id_falls_back_to_db_row_id():
    payload = apply_work_log_contract(
        {"stage": "tool", "status": "success"}, turn_id="turn-1", row_id="db-row-9"
    )

    assert payload["row_id"] == "db-row-9"
    assert payload["row_kind"] == "tool"


def test_history_message_schema_enriches_legacy_thoughts_on_read():
    """历史消息读取出口必须补齐 row 契约，前端不需要自己猜旧载荷类型。"""
    from internal.schema.assistant_agent_schema import (
        GetAssistantAgentMessagesWithPageResp,
    )

    message_id = uuid.uuid4()
    event_id = str(uuid.uuid4())
    thought = SimpleNamespace(
        id=uuid.uuid4(),
        position=1,
        event="agent_progress",
        thought="",
        observation="",
        tool="",
        tool_input={
            "progress": {
                "event_id": event_id,
                "stage": "tool",
                "status": "success",
                "tool_label": "知识库检索",
            }
        },
        latency=0,
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )
    message = SimpleNamespace(
        id=message_id,
        conversation_id=uuid.uuid4(),
        invoke_from="assistant_agent",
        query="查一下资料",
        image_urls=[],
        answer="好的",
        status="normal",
        total_token_count=0,
        latency=1,
        suggested_questions=[],
        feedback=None,
        agent_thoughts=[thought],
        created_at=datetime.now(UTC).replace(tzinfo=None),
    )

    dumped = GetAssistantAgentMessagesWithPageResp().dump(message)
    progress = dumped["agent_thoughts"][0]["tool_input"]["progress"]

    assert progress["row_id"] == event_id
    assert progress["row_kind"] == "tool"
    assert progress["turn_id"] == str(message_id)
