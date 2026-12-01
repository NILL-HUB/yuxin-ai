"""LLM 判定失败时不得静默丢成日记（2026-12-02 生产实测缺陷）。

## 真实缺陷（并发压测复现）

同一句话「我开车是个老捷达，开了九年了」：

| 场景 | 判定 | 结果 |
|---|---|---|
| 单独发 | `identity`（LLM 正常） | 长期记忆 ✅ |
| 6 条并发 | **diary**（LLM 抖动） | 丢失 ❌ |

## 缺陷链

1. 正则覆盖有限：「我开车是个老捷达」**一条都不中**（「我」与「是」之间插了
   「开车」，而 identity 模式要求「我(?:是|叫|姓|做…)」紧邻）；
2. LLM 失败**一次就 return None** → 落到第 3 层正则兜底；
3. 正则不命中 → `_build_not_explicit` → 编码策略判 DIARY → **静默变成流水账**。

用户说了却记不住的观感，比多记一条差得多。

## 修法

1. **LLM 判定重试一次**（覆盖 429/连接重置等瞬时抖动；探针判死机则不重试）；
2. **两次都失败时保守判显式**：原话含自我指涉代词（我/俺/咱）且 ≥6 字 →
   按 `identity`、`confidence=0.5` 落 FULL。置信度低于快路径阈值 0.85，
   编码策略仍会用显著性评分把关，不会把闲聊硬塞画像。
"""
from unittest.mock import MagicMock, patch

import pytest

from internal.model.memory_models import MemoryEvent
from internal.service.memory.explicit_detector import (
    ExplicitCategory,
    ExplicitStatementDetector,
)


def _event(text: str) -> MemoryEvent:
    return MemoryEvent(user_id="u1", content=text, metadata={"query": text})


class TestLlmRetry:
    """LLM 判定失败要重试一次。"""

    def test_retries_once_then_succeeds(self):
        detector = ExplicitStatementDetector()
        calls = {"n": 0}

        class _Ok:
            is_explicit = True
            category = "identity"
            polarity = "neutral"
            confidence = 0.9
            subject = predicate = object = None
            reasoning = "ok"

        def _fake(prompt, model):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("429 rate limited")
            return _Ok()

        with patch.object(detector, "_call_llm_structured", _fake):
            result = detector.detect(_event("我开车是个老捷达，开了九年了"))

        assert calls["n"] == 2, "第一次失败后必须重试"
        assert result.is_explicit is True
        assert result.category == ExplicitCategory.IDENTITY

    def test_gives_up_after_two_failures(self):
        detector = ExplicitStatementDetector()
        calls = {"n": 0}

        def _always_fail(prompt, model):
            calls["n"] += 1
            raise RuntimeError("boom")

        with patch.object(detector, "_call_llm_structured", _always_fail):
            detector.detect(_event("我开车是个老捷达，开了九年了"))

        assert calls["n"] == 2, "只重试一次（不放大队列压力）"

    def test_probe_timeout_does_not_retry(self):
        """探针判定死机时不重试（模型真卡死，重试无意义）。"""
        from internal.service.memory.llm_activity_probe import LLMActivityTimeoutError

        detector = ExplicitStatementDetector()
        calls = {"n": 0}

        def _timeout(prompt, model):
            calls["n"] += 1
            raise LLMActivityTimeoutError("stalled")

        with patch.object(detector, "_call_llm_structured", _timeout):
            detector.detect(_event("我开车是个老捷达，开了九年了"))

        assert calls["n"] == 1, "探针超时不重试"


class TestConservativeFallback:
    """两次失败 + 正则不命中时，自我指涉原话不得被静默丢弃。"""

    def test_self_reference_statement_survives(self):
        detector = ExplicitStatementDetector()

        with patch.object(
            detector, "_call_llm_structured", side_effect=RuntimeError("down")
        ):
            result = detector.detect(_event("我开车是个老捷达，开了九年了"))

        assert result.is_explicit is True, (
            "含自我指涉的真实自述不能被判成非陈述——那会静默变成日记"
        )
        assert result.confidence == pytest.approx(0.5), "保守置信度（低于快路径 0.85）"
        assert result.fallback_used is True
        assert "保守" in result.reasoning

    def test_no_pronoun_still_not_explicit(self):
        """没有自我指涉的原话（纯提问/指令）仍判非陈述。"""
        detector = ExplicitStatementDetector()

        with patch.object(
            detector, "_call_llm_structured", side_effect=RuntimeError("down")
        ):
            result = detector.detect(_event("帮我算一下瓷砖用量"))

        assert result.is_explicit is False

    def test_short_self_reference_not_promoted(self):
        """过短（<6 字）不提升，避免「我累」这类也进画像。"""
        detector = ExplicitStatementDetector()

        with patch.object(
            detector, "_call_llm_structured", side_effect=RuntimeError("down")
        ):
            result = detector.detect(_event("我好累"))

        assert result.is_explicit is False, "短句不提升"

    def test_regex_hit_still_wins_over_conservative(self):
        """正则有命中时走正则类别，不是保守 identity。"""
        detector = ExplicitStatementDetector()

        with patch.object(
            detector, "_call_llm_structured", side_effect=RuntimeError("down")
        ):
            result = detector.detect(_event("我特别爱吃辣，无辣不欢"))

        assert result.category == ExplicitCategory.PREFERENCE, (
            "正则命中应给出更精确的类别，而不是兜底的 identity"
        )
