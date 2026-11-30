"""显式陈述检测：三层漏斗架构（2026-12-01 重构）。

## 用户质疑与结论

> 「你不能只依靠正则兜底，用户的词汇变化多端，如何确保以后不会出现同类型的问题？」

**旧架构的结构性缺陷**：`detect()` 里「正则不命中断言即返回」，LLM 永远没有
判定机会。实测「我很爱吃辣」「我姓李，做装修的」全部漏检。

**新架构（三层漏斗）**：

| 层 | 做什么 | 成本 |
|---|---|---|
| 1. 排除式预筛 | 只排除寒暄/外部查询/极短句，其余**全部放行** | 零 |
| 2. LLM 判定 | **正则不命中 ALSO 调用**；正则命中只作 hint | 1-2s（异步，用户无感） |
| 3. 正则兜底 | 仅 LLM 不可用时 | 零 |

**关键语义变化**：正则从「闸门」降为「提示」。

## 本测试锁死什么

1. **预筛只排除明显不是的**——不能把真实自述排除掉（否则又变成闸门）；
2. **正则不命中也必须调用 LLM**（这是修 bug 的核心）；
3. **LLM 不可用时正则兜底仍生效**（安全降级）；
4. **矩阵覆盖**：偏好/身份/否定/习惯/目标 × 应识别/不应识别。
"""
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from internal.model.memory_models import ExplicitDetectionResult, MemoryEvent
from internal.service.memory.explicit_detector import (
    ExplicitCategory,
    ExplicitPolarity,
    ExplicitStatementDetector,
)


def _event(text: str) -> MemoryEvent:
    return MemoryEvent(user_id=str(uuid4()), content=text, query=text)


class _RecordingDetector(ExplicitStatementDetector):
    """记录 LLM 是否被调用、hint 是什么。"""

    def __init__(self, llm_response=None):
        super().__init__()
        self.llm_calls: list = []
        self._llm_response = llm_response

    def _llm_confirm(self, event, hint_category=None):
        self.llm_calls.append((event.content, hint_category))
        return self._llm_response


# ============================================================
# 第 1 层：排除式预筛（只排除明显不是的）
# ============================================================


def test_prescreen_skips_empty_content():
    """空 content 直接跳过（MemoryEvent 本身不允许空，但防御下游传 SimpleNamespace）。"""
    from types import SimpleNamespace

    fake = SimpleNamespace(content="")
    assert ExplicitStatementDetector._should_skip_detection(fake) == "empty"


@pytest.mark.parametrize(
    ("text", "expected_reason"),
    [
        # 「嗯」「好的」由 recall_gate 判为寒暄（比 too_short 更早命中）
        ("嗯", "greeting"),
        ("好的", "greeting"),
        ("你好", "greeting"),
        ("谢谢", "greeting"),
        ("今天杭州天气怎么样", "external_fact_query"),
    ],
)
def test_prescreen_skips_obviously_non_statement(text, expected_reason):
    """明显不是自我陈述的，零成本跳过。"""
    reason = ExplicitStatementDetector._should_skip_detection(_event(text))
    assert reason == expected_reason, f"「{text}」应跳过（{expected_reason}），实际 {reason!r}"


@pytest.mark.parametrize(
    "text",
    [
        # 真实自述（含程度副词/姓/做/干/无主语）——**绝不能**被预筛排除
        "我很爱吃辣",
        "我姓李，做装修的",
        "我是干装修这行的",
        "最近不爱吃辣了",
        "吃辣不太行了，肠胃不好",
        "我每天早上喝咖啡",
        "想学做饭",
        "我讨厌吵闹的环境",
        "我们公司下个月要搬",
    ],
)
def test_prescreen_does_not_skip_real_statements(text):
    """真实自述必须放行给 LLM——预筛若误排除这些，就退化成旧的正则闸门。"""
    reason = ExplicitStatementDetector._should_skip_detection(_event(text))
    assert reason == "", f"「{text}」是真实自述，不能被预筛排除（实际 {reason!r}）"


# ============================================================
# 第 2 层：正则不命中也必须调 LLM（核心修复）
# ============================================================


def test_llm_is_called_even_when_regex_misses():
    """**核心回归**：正则不命中时 LLM 仍必须被调用。

    修复前：`if not regex_hits: return not_explicit` → LLM 永远不执行。
    修复后：不命中也要调（hint=None），让 LLM 独立判断。
    """
    detector = _RecordingDetector(
        llm_response=None  # LLM 返回 None 会走兜底；这里只验证「被调用了」
    )
    # 故意用正则必不命中的表达（无「我+谓词」结构）
    detector.detect(_event("辣椒吃多了胃疼"))

    assert len(detector.llm_calls) == 1, "正则不命中时 LLM 必须被调用"
    text, hint = detector.llm_calls[0]
    assert hint is None, "正则未命中时 hint 应为 None（不造假候选）"


def test_llm_receives_hint_when_regex_hits():
    detector = _RecordingDetector(llm_response=None)
    detector.detect(_event("我爱吃辣"))

    assert len(detector.llm_calls) == 1
    _, hint = detector.llm_calls[0]
    assert hint == ExplicitCategory.PREFERENCE, "正则命中应作为 hint 传入"


def test_llm_verdict_wins_over_regex():
    """LLM 判定为显式时，即使正则没命中也要采纳（证明 LLM 有独立判定权）。"""

    class _ExplicitLLM:
        is_explicit = True
        category = "preference"
        polarity = "positive"
        confidence = 0.9
        subject = "辣椒"
        predicate = "喜欢吃"
        object = "辣椒"
        reasoning = "用户表达了偏好"

    detector = _RecordingDetector(llm_response=_ExplicitLLM())
    result = detector.detect(_event("辣椒吃多了胃疼"))

    assert result.is_explicit is True, "LLM 判定的显式陈述必须被采纳"
    assert result.category == ExplicitCategory.PREFERENCE


def test_llm_says_not_explicit_for_plain_question():
    """LLM 判定为非陈述时，即使正则命中也要否决（LLM 是最终决策者）。"""

    class _NotExplicitLLM:
        is_explicit = False
        category = "none"
        polarity = "neutral"
        confidence = 0.95
        subject = None
        predicate = None
        object = None
        reasoning = "这是疑问句，不是陈述"

    detector = _RecordingDetector(llm_response=_NotExplicitLLM())
    result = detector.detect(_event("我爱吃辣吗"))

    assert result.is_explicit is False, "LLM 的否决必须生效"


# ============================================================
# 第 3 层：LLM 不可用时正则兜底
# ============================================================


def test_regex_fallback_when_llm_unavailable():
    """LLM 挂掉时，正则命中的结果仍要采纳（安全降级）。"""
    detector = _RecordingDetector(llm_response=None)  # None = LLM 不可用
    result = detector.detect(_event("我很爱吃辣"))

    assert result.is_explicit is True, "LLM 不可用时正则应兜底"
    assert result.fallback_used is True
    assert result.confidence == pytest.approx(0.6)


def test_no_signal_when_both_unavailable():
    """LLM 挂掉且正则未命中 → 判非陈述（可接受的极端降级）。"""
    detector = _RecordingDetector(llm_response=None)
    result = detector.detect(_event("辣椒吃多了胃疼"))

    assert result.is_explicit is False


# ============================================================
# 开关行为
# ============================================================


def test_llm_judgement_disabled_falls_back_to_old_behavior(monkeypatch):
    """关掉 `llm_judgement_enabled` → 退回旧行为（正则不命中即非陈述）。

    这是给运维的紧急回退开关：若 LLM 判定出问题，可一键退回。
    """
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.explicit_detection, "llm_judgement_enabled", False)

    detector = _RecordingDetector(llm_response=None)
    detector.detect(_event("辣椒吃多了胃疼"))

    assert detector.llm_calls == [], "关掉开关后不应再调 LLM"


def test_prescreen_disabled_sends_everything_to_llm(monkeypatch):
    """关掉 `prescreen_enabled` → 所有消息（含寒暄）都进 LLM 判定。"""
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.explicit_detection, "prescreen_enabled", False)

    detector = _RecordingDetector(llm_response=None)
    detector.detect(_event("你好"))

    assert len(detector.llm_calls) == 1, "关掉预筛后寒暄也要进 LLM"


# ============================================================
# 矩阵：意图 × 应识别 / 不应识别（用户要求的验收方式）
# ============================================================


_MATRIX_SHOULD_DETECT = [
    # 偏好：程度副词 / 无主语 / 复合动词
    ("我很爱吃辣", ExplicitCategory.PREFERENCE),
    ("我特别爱喝咖啡", ExplicitCategory.PREFERENCE),
    ("辣的我受不了", None),          # 无「我+谓词」→ 只能靠 LLM
    ("吃辣不太行了", None),
    # 身份：姓 / 做 / 干
    ("我姓李", ExplicitCategory.IDENTITY),
    ("我做装修的", ExplicitCategory.IDENTITY),
    ("我是干这行的", None),
    # 厌恶
    ("我讨厌吵闹", ExplicitCategory.AVERSION),
    ("我对花粉过敏", ExplicitCategory.AVERSION),
    # 习惯
    ("我每天早上喝咖啡", ExplicitCategory.HABIT),
    # 目标
    ("我想学做饭", ExplicitCategory.GOAL),
    # 能力
    ("我擅长算数", ExplicitCategory.CAPABILITY),
]


@pytest.mark.parametrize(("text", "regex_category"), _MATRIX_SHOULD_DETECT)
def test_matrix_real_statements_are_not_prescreened_away(text, regex_category):
    """矩阵：真实自述一律不能被预筛排除。

    `regex_category` 为 None 的项是「正则覆盖不到、只能靠 LLM」的表达——
    这正是旧架构必然漏检的类型，新架构必须能把它们送进 LLM。
    """
    reason = ExplicitStatementDetector._should_skip_detection(_event(text))
    assert reason == "", f"「{text}」必须放行给 LLM（实际被跳过：{reason}）"

    detector = _RecordingDetector(llm_response=None)
    detector.detect(_event(text))
    assert len(detector.llm_calls) == 1, f"「{text}」必须进入 LLM 判定"


_MATRIX_SHOULD_NOT_DETECT = [
    "今天杭州天气怎么样",
    "帮我算一下瓷砖用量",
    "这个多少钱",
    "把文件导出成 Excel",
    "你好",
    "谢谢",
]


@pytest.mark.parametrize("text", _MATRIX_SHOULD_NOT_DETECT)
def test_matrix_questions_are_cheaply_skipped(text):
    """矩阵：普通提问/指令零成本跳过（不进 LLM，省成本）。"""
    reason = ExplicitStatementDetector._should_skip_detection(_event(text))
    assert reason != "", f"「{text}」应被预筛跳过以省成本"

    detector = _RecordingDetector(llm_response=None)
    detector.detect(_event(text))
    assert detector.llm_calls == [], f"「{text}」不应消耗 LLM 调用"
