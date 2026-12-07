from internal.entity.execution_orchestration_entity import (
    OrchestratedAgentResult,
)
from internal.service.result_synthesizer_service import ResultSynthesizerService


def _result(**kwargs):
    defaults = {
        "agent_id": "agent-1",
        "task_id": "task-1",
        "answer": "第一条建议。",
        "confidence": 0.8,
        "sources": ["doc-a"],
        "warnings": [],
        "errors": [],
    }
    defaults.update(kwargs)
    return OrchestratedAgentResult.from_dict(defaults)


def test_result_synthesizer_should_merge_results_without_raw_agent_output():
    final = ResultSynthesizerService().synthesize(
        [
            _result(answer="第一条建议。", sources=["doc-a", "doc-b"]),
            _result(
                agent_id="agent-2",
                task_id="task-2",
                answer="第二条建议。",
                confidence=0.6,
                sources=["doc-b", "doc-c"],
            ),
        ]
    )

    assert final["final_answer"] == "第一条建议。\n\n第二条建议。"
    assert final["summary"].startswith("已整合 2 个 Agent 结果")
    assert final["confidence"] == 0.7
    assert final["visible_sources"] == ["doc-a", "doc-b", "doc-c"]
    assert final["user_warnings"] == []
    assert "internal_notes" in final


def test_result_synthesizer_should_turn_failed_results_into_warnings():
    final = ResultSynthesizerService().synthesize(
        [
            _result(answer="成功结果。", confidence=0.9),
            _result(
                task_id="task-2",
                answer="",
                confidence=0,
                errors=["agent_execution_failed"],
                warnings=["fallback:task_failed"],
            ),
        ]
    )

    assert final["final_answer"] == "成功结果。"
    assert final["confidence"] == 0.9
    assert final["user_warnings"] == ["fallback:task_failed"]
    assert "agent_id" not in final
    assert "task_id" not in final


def test_result_synthesizer_should_include_quality_warnings():
    final = ResultSynthesizerService().synthesize(
        [
            _result(answer="建议采用方案 A。", confidence=0.8),
            _result(answer="不建议采用方案 A。", confidence=0.2),
        ]
    )

    assert final["user_warnings"] == [
        "conflict:contradictory_answers",
        "quality:low_confidence",
    ]
    assert final["confidence"] == 0.4


def test_result_synthesizer_should_return_fallback_when_no_valid_result():
    final = ResultSynthesizerService().synthesize(
        [_result(answer="", confidence=0, errors=["agent_execution_failed"])]
    )

    assert final["final_answer"] == "当前任务暂时无法完成，请稍后重试或缩小任务范围。"
    assert final["summary"] == "没有可用的 Agent 结果。"
    assert final["confidence"] == 0
    assert final["visible_sources"] == []
    assert final["user_warnings"] == ["fallback:no_valid_agent_result"]
    assert "internal_notes" in final


def test_result_synthesizer_should_use_llm_for_summarize_strategy():
    class _FakeLLM:
        def invoke(self, messages):
            return type("Response", (), {"content": "综合结论"})()

    final = ResultSynthesizerService().synthesize(
        [
            _result(answer="第一项。"),
            _result(agent_id="agent-2", task_id="task-2", answer="第二项。"),
        ],
        original_query="总结",
        aggregation_strategy="summarize",
        llm=_FakeLLM(),
    )

    assert final["final_answer"] == "综合结论"


def test_result_synthesizer_should_pick_best_for_best_of_strategy():
    final = ResultSynthesizerService().synthesize(
        [
            _result(answer="低置信结果。", confidence=0.3),
            _result(agent_id="agent-2", task_id="task-2", answer="高置信结果。", confidence=0.9),
        ],
        aggregation_strategy="best_of",
    )

    assert final["final_answer"] == "高置信结果。"
    assert final["confidence"] == 0.9


def test_blocked_subtask_is_not_treated_as_a_successful_answer():
    """子 Agent 如实上报「无法完成」时，最终答案必须如实说没做成。

    历史缺陷（2026-10-19）：归一化丢 blocked/blocking_reason，合成器又把
    「有 answer 且无 errors」当有效结果 → 用户看到的是"做完了",
    而 answer 里其实写着「无法完成：…」。
    """
    final = ResultSynthesizerService().synthesize(
        [
            _result(
                answer="无法完成：工具池里没有可用的视频渲染能力。",
                blocked=True,
                blocking_reason="工具池里没有可用的视频渲染能力",
            )
        ],
        aggregation_strategy="concat",
    )
    assert "这次没能完成" in final["final_answer"]
    assert "工具池里没有可用的视频渲染能力" in final["final_answer"]
    assert "blocked:all_subtasks" in final["user_warnings"]


def test_mixed_results_drop_blocked_and_keep_real_outputs():
    final = ResultSynthesizerService().synthesize(
        [
            _result(task_id="t1", answer="第一段已完成。", confidence=0.9),
            _result(
                task_id="t2",
                answer="无法完成：缺少导出工具。",
                blocked=True,
                blocking_reason="缺少导出工具",
            ),
        ],
        aggregation_strategy="concat",
    )
    assert "第一段已完成" in final["final_answer"]
    assert "这次没能完成" not in final["final_answer"], "还有成功结果时不该走「全部失败」文案"


def test_awaiting_user_result_is_surfaced_as_the_question():
    """子 Agent 主动澄清时，合成结果必须把提问交给用户。

    历史缺陷（2026-12-08 AB 归因）：awaiting_user 既不在 valid（没有正常答案）
    也不在 blocked（没失败），被两边漏掉 → 一路掉到「当前任务暂时无法完成」
    的兜底文案，用户看不到本该回答的问题。
    """
    final = ResultSynthesizerService().synthesize(
        [
            _result(
                answer="请问要导出成 Word 还是 PDF？",
                confidence=0,
                awaiting_user=True,
            )
        ],
        aggregation_strategy="concat",
    )
    assert final["final_answer"] == "请问要导出成 Word 还是 PDF？"
    assert "当前任务暂时无法完成" not in final["final_answer"]
    assert "awaiting:user_input" in final["user_warnings"]
    assert final.get("awaiting_user") is True


def test_awaiting_user_without_answer_falls_back_to_neutral_prompt():
    """澄清结果没有正文时也不能说「做不到」——给一句中性提示等用户补充。"""
    final = ResultSynthesizerService().synthesize(
        [_result(answer="", confidence=0, awaiting_user=True)],
        aggregation_strategy="concat",
    )
    assert "当前任务暂时无法完成" not in final["final_answer"]
    assert "补充" in final["final_answer"]


def test_awaiting_user_does_not_mask_real_success():
    """有真实成功结果时，等待中的子任务不得改写最终答案。"""
    final = ResultSynthesizerService().synthesize(
        [
            _result(task_id="t1", answer="报告已生成。", confidence=0.9),
            _result(
                task_id="t2",
                answer="请问要用哪个模板？",
                confidence=0,
                awaiting_user=True,
            ),
        ],
        aggregation_strategy="concat",
    )
    assert "报告已生成" in final["final_answer"]
    assert "awaiting:user_input" not in final["user_warnings"]


def test_to_user_safe_dict_keeps_awaiting_user():
    """to_user_safe_dict 供 repair 反馈与下游上下文用：丢了字段会让澄清轮被当成
    普通空结果而触发整轮重跑（2026-12-08 AB 双澄清根因之一）。"""
    payload = _result(answer="请补充日期", awaiting_user=True).to_user_safe_dict()
    assert payload["awaiting_user"] is True
