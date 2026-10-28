"""上下文预算与压缩决策单测。"""
from types import SimpleNamespace

from internal.core.context.budget import ContextBudget, DEFAULT_RATIOS
from internal.core.context.orchestrator import ContextOrchestrator


def test_budget_derives_from_effective_window():
    model = SimpleNamespace(
        metadata={"context_window": 200_000, "max_output_tokens": 32_000}
    )

    budget = ContextBudget.from_model(model)

    assert budget.context_window == 200_000
    assert budget.effective_window == 179_000  # 200k - min(32k, 21k)
    assert budget.as_dict().keys() == {
        "system", "task_state", "persona", "summary", "recent", "tools", "headroom"
    }
    assert budget.history_budget == budget.recent + budget.summary


def test_budget_scales_when_ratios_exceed_100():
    model = SimpleNamespace(metadata={"context_window": 100_000})
    config = {**DEFAULT_RATIOS}
    config["recent_ratio"] = 300  # 总和 366 > 100
    config["compact_buffer_tokens"] = 13_000

    budget = ContextBudget.from_model(model, config=config)

    assert sum(budget.as_dict().values()) <= budget.effective_window


def test_should_compact_above_threshold():
    model = SimpleNamespace(
        metadata={"context_window": 100_000, "max_output_tokens": 0}
    )
    orchestrator = ContextOrchestrator(db=SimpleNamespace(), model_instance=model)
    budget = ContextBudget.from_model(model)
    threshold = budget.effective_window - budget.compact_buffer_tokens

    decision = orchestrator.should_compact(
        [], provider_input_tokens=threshold + 1
    )

    assert decision.should_compact is True
    assert decision.token_source == "provider_usage"
    assert decision.reason == "above_threshold"


def test_should_not_compact_below_threshold():
    model = SimpleNamespace(metadata={"context_window": 100_000})
    orchestrator = ContextOrchestrator(db=SimpleNamespace(), model_instance=model)

    decision = orchestrator.should_compact([], provider_input_tokens=100)

    assert decision.should_compact is False
    assert decision.reason == "below_threshold"
