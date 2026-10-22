"""异步思考摘要单测：快照覆盖整轮动作、发布不阻塞、revision 单调。"""
import threading

import internal.core.agent.turn_narration_summarizer as summarizer


def test_facts_include_all_turn_actions_not_only_the_triggering_tool():
    request = summarizer.TurnSummaryRequest(
        task_id="task-1",
        event_id="thought-1",
        query="帮我查天气并写进文件",
        plan_steps=["查天气", "写文件"],
        actions=[
            {"tool_label": "天气查询", "status": "success", "summary": "返回 3 条结果"},
            {"tool_label": "写入文件", "status": "success", "summary": "已写入 weather.txt"},
        ],
        revision=2,
    )
    facts = summarizer._facts(request)
    assert facts["plan"] == ["查天气", "写文件"]
    assert [item["tool"] for item in facts["actions"]] == ["天气查询", "写入文件"]
    assert facts["actions"][1]["summary"] == "已写入 weather.txt"


def test_sanitize_strips_code_blocks_and_truncates():
    text = summarizer._sanitize("```json\n{}\n``` 我先查了天气，然后把结果写进文件。" + "x" * 200)
    assert "```" not in text
    assert "我先查了天气" in text
    assert len(text) <= 80


def test_schedule_summary_publishes_async_with_revision(monkeypatch):
    from internal.lib import runtime_context

    monkeypatch.setattr(
        summarizer,
        "_generate",
        lambda _request: "我先查了天气，又把结果写进了文件。",
    )
    monkeypatch.setattr(runtime_context, "run_in_app_context", lambda fn: fn)

    published = []
    done = threading.Event()

    def _publisher(task_id: str, text: str, revision: int) -> None:
        published.append((task_id, text, revision))
        done.set()

    summarizer.schedule_turn_summary(
        task_id="task-async-1",
        event_id="thought-async-1",
        query="帮我查天气并写进文件",
        plan_steps=["查天气", "写文件"],
        actions=[
            {"tool_label": "天气查询", "status": "success", "summary": "返回 3 条结果"},
            {"tool_label": "写入文件", "status": "success", "summary": "已写入 weather.txt"},
        ],
        revision=3,
        publisher=_publisher,
    )

    assert done.wait(3.0), "异步摘要应在后台完成"
    assert published == [
        ("task-async-1", "我先查了天气，又把结果写进了文件。", 3)
    ]
