from __future__ import annotations

from internal.core.agent.turn_context import (
    TurnContext,
    build_turn_context,
    build_turn_context_model,
    prepend_turn_context,
    strip_empty_memory_blocks,
    strip_turn_context,
)


def test_strip_empty_memory_blocks_should_remove_blank_placeholders_only():
    template = (
        "规则正文\n\n<预设提示>\npreset\n</预设提示>\n\n"
        "<长期记忆>\n\n</长期记忆>\n\n<用户长期记忆>\n\n</用户长期记忆>\n\n其他说明"
    )

    result = strip_empty_memory_blocks(template)

    assert "长期记忆" not in result
    assert "预设提示" in result
    assert "preset" in result
    assert "其他说明" in result


def test_strip_empty_memory_blocks_should_keep_non_empty_blocks():
    template = "<用户长期记忆>\n用户喜欢简洁回答\n</用户长期记忆>"

    result = strip_empty_memory_blocks(template)

    assert "用户喜欢简洁回答" in result


def test_build_turn_context_should_keep_memory_out_of_system():
    context = build_turn_context(
        long_term_memory="上一段对话摘要",
        user_memory="用户偏好：中文",
    )

    assert "<长期记忆>" in context
    assert "上一段对话摘要" in context
    assert "<用户长期记忆>" in context
    assert "用户偏好：中文" in context
    assert "当前时间" in context


def test_build_turn_context_should_always_include_time_even_without_memory():
    context = build_turn_context()

    assert "长期记忆" not in context
    assert context


def test_prepend_turn_context_should_handle_plain_text():
    result = prepend_turn_context("原始问题", "动态上下文")

    assert result.startswith("动态上下文")
    assert result.endswith("原始问题")


def test_prepend_turn_context_should_handle_multimodal_content():
    images = [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]
    original = [{"type": "text", "text": "看图"}, *images]

    result = prepend_turn_context(original, "动态上下文")

    assert result[0] == {"type": "text", "text": "动态上下文"}
    assert result[1:] == original


def test_turn_context_model_orders_sections_and_exposes_trace():
    context = build_turn_context_model(
        entry_kind="assistant_agent",
        long_term_memory="远期摘要",
        user_memory="用户偏好：中文",
        user_goals="## 用户长期目标\n- 完成周报",
        current_time="## 当前时间（重要）\n- 现在：2026-12-18 03:00",
    )

    rendered = context.render()
    assert rendered.index("<长期记忆>") < rendered.index("<用户长期记忆>")
    assert rendered.index("<用户长期记忆>") < rendered.index("<用户长期目标>")
    assert rendered.index("<用户长期目标>") < rendered.index("当前时间")

    trace = context.trace()
    assert [item["kind"] for item in trace] == [
        "long_term_memory",
        "user_memory",
        "user_goals",
        "current_time",
    ]
    assert all("chars" in item and "source" in item for item in trace)
    # trace 不携带正文，避免日志泄漏用户内容
    assert all("text" not in item for item in trace)


def test_turn_context_profile_filters_goals_for_app_runtime():
    context = TurnContext.build(
        entry_kind="web_app",
        long_term_memory="L",
        user_memory="U",
        user_goals="G",
        current_time="T",
    )
    assert [item.kind for item in context.sections] == [
        "long_term_memory",
        "user_memory",
        "current_time",
    ]
    assert "用户长期目标" not in context.render()


def test_strip_turn_context_removes_goals_and_memory_blocks():
    content = (
        "<长期记忆>L</长期记忆>\n\n"
        "<用户长期记忆>U</用户长期记忆>\n\n"
        "<用户长期目标>G</用户长期目标>\n\n"
        "## 当前时间（重要）\n- 现在：12:00\n\n"
        "原始问题"
    )

    assert strip_turn_context(content) == "原始问题"


def test_turn_context_extra_sections_order_filter_truncate_and_ledger():
    from internal.core.agent.turn_context import turn_context_section_payload

    extras = [
        turn_context_section_payload(
            "workbench", text="草稿C", source="video_draft_service", max_chars=200
        ),
        turn_context_section_payload(
            "work_items", text="待办A", source="work_item_service", max_chars=200
        ),
        {"kind": "schedules", "tag": "", "text": "日程B", "source": "schedule_task_service"},
        {"kind": "unknown_kind", "tag": "未知", "text": "X", "source": "x"},
    ]
    context = build_turn_context_model(
        entry_kind="assistant_agent",
        user_memory="mem",
        user_goals="goal",
        current_time="now",
        extra_sections=extras,
        dropped_sections=[
            {
                "kind": "background_tasks",
                "tag": "后台任务",
                "source": "task_session_service",
                "chars": 10,
                "reason": "load_error",
            }
        ],
    )

    assert [section.kind for section in context.sections] == [
        "user_memory",
        "user_goals",
        "work_items",
        "schedules",
        "workbench",
        "current_time",
    ]
    assert context.sections[3].tag == "临近日程"
    reasons = {(drop.kind, drop.reason) for drop in context.dropped}
    assert ("unknown_kind", "unknown_kind") in reasons
    assert ("background_tasks", "load_error") in reasons
    ledger = context.ledger()
    assert ledger["entry_kind"] == "assistant_agent"
    assert [item["kind"] for item in ledger["sections"]][0] == "user_memory"
    assert any(item["reason"] == "load_error" for item in ledger["dropped"])
    assert all("text" not in item for item in ledger["sections"] + ledger["dropped"])

    truncated = build_turn_context_model(
        entry_kind="assistant_agent",
        current_time="now",
        extra_sections=[
            turn_context_section_payload(
                "schedules", text="x" * 50, source="schedule_task_service", max_chars=10
            )
        ],
    )
    schedule = next(s for s in truncated.sections if s.kind == "schedules")
    assert len(schedule.text) == 10
    assert schedule.truncated is True
    assert truncated.trace()[0]["truncated"] is True

    web = build_turn_context_model(
        entry_kind="web_app",
        current_time="now",
        extra_sections=[turn_context_section_payload("proactive_feed", text="动态", source="x")],
    )
    assert [s.kind for s in web.sections] == ["current_time"]
    assert web.dropped[0].reason == "profile_scope"


def test_strip_turn_context_removes_all_new_source_blocks():
    content = (
        "<未完成事项>待办</未完成事项>\n\n"
        "<临近日程>日程</临近日程>\n\n"
        "<后台任务>后台</后台任务>\n\n"
        "<小钰动态>动态</小钰动态>\n\n"
        "<工作台进展>草稿</工作台进展>\n\n"
        "## 当前时间（重要）\n- 现在：12:00\n\n"
        "真正的问题"
    )

    assert strip_turn_context(content) == "真正的问题"
