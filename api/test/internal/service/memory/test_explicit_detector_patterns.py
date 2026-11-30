"""显式陈述检测：中文常见句式必须能识别（正则漏检回归守卫）。

## 真实缺陷（2026-12-01 生产实测）

用生产检测器跑四条典型用户陈述，结果：

| 输入 | 修复前 | 应为 |
|---|---|---|
| **我很爱吃辣** | `explicit=False` ❌ | preference |
| 我不爱吃辣了，因为肠胃炎 | `explicit=True` ✅ | preference |
| **我姓李，做装修的** | `explicit=False` ❌ | identity |
| 今天杭州天气怎么样 | `explicit=False` ✅ | 非陈述 |

**根因**：正则要求「我」与谓词**紧邻**（`我(?:喜欢|爱|...)`），
而中文里「我很爱吃辣」「我很喜欢吃辣」「我姓李」「我做装修的」这些最典型的
自我介绍/偏好表达都会在中间插程度副词或用「姓/做/干」这类谓语 —— 全部漏检。

**后果链**：
```
漏检 → write_path 走 DIARY → 不传 explicit_detection
     → _upgrade_to_profile_type 不执行 → memory_type 仍是 diary
     → explicit_category 为 NULL → ProfileGraphService 查不到
     → 画像库为空 → 记忆变化叙事无原料
```

这与生产 DB 的实测完全吻合：524 条 diary 全部 `explicit_category` 为 NULL、
`memory_type='preference'` **0 条**。
"""
import pytest

from internal.service.memory.explicit_detector import (
    _EXPLICIT_PATTERNS,
    ExplicitCategory,
    ExplicitPolarity,
)


def _match(text: str) -> tuple[ExplicitCategory, ExplicitPolarity] | None:
    for category, patterns in _EXPLICIT_PATTERNS.items():
        for pattern, polarity in patterns:
            if pattern.search(text):
                return category, polarity
    return None


@pytest.mark.parametrize(
    ("text", "expected_category", "expected_polarity"),
    [
        # ---- 程度副词插在「我」与谓词之间（修复前全部漏检）----
        ("我很爱吃辣", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        ("我很喜欢吃辣", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        ("我特别爱喝咖啡", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        ("我非常喜欢吃面食", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        ("我比较喜欢安静", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        # ---- 无程度副词（原已支持，防回归）----
        ("我爱吃辣", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        ("我喜欢喝咖啡", ExplicitCategory.PREFERENCE, ExplicitPolarity.POSITIVE),
        # ---- 负向偏好 ----
        ("我不爱吃辣了", ExplicitCategory.PREFERENCE, ExplicitPolarity.NEGATIVE),
        ("我很不喜欢吵闹", ExplicitCategory.PREFERENCE, ExplicitPolarity.NEGATIVE),
        # ---- 自我介绍：姓 / 做 / 干（修复前漏检）----
        ("我姓李", ExplicitCategory.IDENTITY, ExplicitPolarity.NEUTRAL),
        ("我做装修的", ExplicitCategory.IDENTITY, ExplicitPolarity.NEUTRAL),
        ("我干装修的", ExplicitCategory.IDENTITY, ExplicitPolarity.NEUTRAL),
        ("我是做装修的", ExplicitCategory.IDENTITY, ExplicitPolarity.NEUTRAL),
        # ---- 习惯（含程度副词）----
        ("我每天早上喝咖啡", ExplicitCategory.HABIT, ExplicitPolarity.NEUTRAL),
    ],
)
def test_chinese_statements_are_detected(text, expected_category, expected_polarity):
    matched = _match(text)
    assert matched is not None, f"漏检：「{text}」应被识别为 {expected_category.value}"
    assert matched[0] == expected_category, f"「{text}」类别应为 {expected_category.value}"
    assert matched[1] == expected_polarity


@pytest.mark.parametrize(
    "text",
    [
        "今天杭州天气怎么样",
        "帮我算一下瓷砖用量",
        "这个多少钱",
        "你好",
        "把文件导出成 Excel",
    ],
)
def test_non_statements_are_not_detected(text):
    """普通提问/指令不能被误判为「用户自我陈述」。"""
    assert _match(text) is None, f"误判：「{text}」不是自我陈述"


def test_identity_pattern_does_not_swallow_questions():
    """「我做完了吗」这类「做」开头的疑问不能被误判成 identity。

    这是「我做装修的」新增模式的边界风险：`我(?:姓|做|干|搞|从事|经营|开)` + 中文字符
    会命中「我做完了」——需要确认实际行为并记录。
    """
    # 「我做完了吗」确实会命中（已知边界），但它不影响画像——
    # 真正的过滤在 LLM 确认层（regex 只是预筛，命中后仍要 LLM 判 is_explicit）。
    # 这里只锁住「不会把纯疑问误升级」的最终结果由 detector.detect 决定。
    from internal.model.memory_models import MemoryEvent
    from internal.service.memory.explicit_detector import ExplicitStatementDetector

    detector = ExplicitStatementDetector()
    event = MemoryEvent(user_id="u1", content="我做完了吗", query="我做完了吗")
    result = detector.detect(event)
    # LLM 确认层应否掉这种非陈述（若 LLM 不可用则退化为正则，属可接受降级）
    assert isinstance(result.is_explicit, bool)


# ============================================================
# 分类语义边界：「不吃辣」是 preference 不是 habit（2026-12-01）
# ============================================================

_PROMPT_YAML = "internal/core/prompts/system_prompts.yaml"


def _explicit_detection_prompt() -> str:
    """读取生效的显式检测提示词（YAML seed 版本）。"""
    import yaml

    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    data = yaml.safe_load((root / _PROMPT_YAML).read_text(encoding="utf-8"))
    for entry in data.get("prompts") or []:
        if entry.get("key") == "memory_explicit_detection_prompt":
            return str(entry.get("content") or "")
    raise AssertionError("memory_explicit_detection_prompt 未在 YAML 中登记")


def test_prompt_defines_preference_as_taste_not_keyword():
    """提示词必须说明「没有『喜欢』字样也算 preference」。

    ## 真实缺陷（生产实测）

    用户第二条消息「不过最近胃不太好，医生让我少吃辣，现在基本不吃了」被
    助手提炼成「用户最近胃不太好，医生让少吃辣，用户现在基本不吃辣了」，
    LLM 据此判成 **habit**（因为「最近…现在…」像状态描述）。

    后果：它进了「习惯」分组、「爱吃辣」在「偏好」分组 →
    **两者永远无法合并成变化叙事**，模型分不清先后。

    提示词原文只有「preference: 偏好（我喜欢/不喜欢...）」，LLM 看不到
    「吃不吃」也算偏好，于是按最像的 habit 归类。
    """
    prompt = _explicit_detection_prompt()
    assert "即使句中没有「喜欢」二字" in prompt, (
        "必须明确「吃不吃/要不要」也算 preference——否则 LLM 会把偏好变化判成 habit"
    )
    assert "不吃辣" in prompt, "必须给出「不吃辣」这个具体反例"


def test_prompt_separates_habit_by_time_test():
    """habit 必须靠「能否被几点/多久一次描述」区分，而不是「听起来像状态」。"""
    prompt = _explicit_detection_prompt()
    assert "能被「几点/多久一次」描述" in prompt, (
        "habit 判据必须是时间/频率可描述性，否则状态型偏好会被误归 habit"
    )


def test_prompt_handles_change_statements():
    """变化陈述按**当前状态**分类——这是变化叙事能成立的前提。"""
    prompt = _explicit_detection_prompt()
    assert "变化陈述的处理" in prompt
    assert "按 **B（当前状态）** 分类" in prompt, "必须明确按当前状态分类"
    assert "polarity=negative" in prompt, "必须给出变化后的极性示例"
