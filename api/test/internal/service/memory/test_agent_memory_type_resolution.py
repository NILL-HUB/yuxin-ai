"""`memory_add` 的类型解析必须复用显式陈述检测器（2026-12-01）。

## 真实缺陷（生产实测，qaclean2）

Agent 用 `memory_add` 写了 5 条，全部 `created_from=agent_curated`：

| 内容 | Agent 传的类型 | 应为 | 检测器实判 |
|---|---|---|---|
| 腰椎有伤，医生不让搬重物 | **identity** | health | health 0.97 |
| 手下带六个人，两个干了十年 | **identity** | relationship | relationship 0.95 |
| 只接杭州城西，超30km不去 | **preference** | constraint | constraint 0.95 |

后果：**health/relationship/constraint 三类在生产上永远写不进去**——
对话自动写入走三层漏斗判得准，Agent 手工写却各自猜，同一件事两条路径
给不同分类，是典型的「双权威入口」。
"""
import pytest

from internal.service.memory.agent_memory_tool import _resolve_memory_type


class TestToolSpecificTypesBypassDetector:
    """secret/episode 是工具特有语义（加密/纯事件），不经检测器。"""

    @pytest.mark.parametrize("value", ["secret", "SECRET", "episode"])
    def test_tool_specific_types_pass_through(self, value):
        assert _resolve_memory_type("用户密码是 abc123", value) == value.lower()


class TestDetectorOverridesAgentGuess:
    """检测器高置信度时必须覆盖 Agent 的手工指定。"""

    def test_health_not_overridden_by_identity(self, monkeypatch):
        """「腰椎有伤」即使 Agent 传 identity，也必须被判成 health。"""
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect("health", 0.97), raising=True
        )
        assert _resolve_memory_type("我腰椎有伤，医生不让搬重物", "identity") == "health"

    def test_relationship_not_overridden_by_identity(self, monkeypatch):
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect("relationship", 0.95), raising=True
        )
        assert _resolve_memory_type("我手下带了六个人", "identity") == "relationship"

    def test_constraint_not_overridden_by_preference(self, monkeypatch):
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect("constraint", 0.95), raising=True
        )
        assert _resolve_memory_type("我只接杭州城西的活", "preference") == "constraint"


class TestAutoMode:
    """auto（默认）完全交给检测器。"""

    def test_auto_uses_detected(self, monkeypatch):
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect("habit", 0.9), raising=True
        )
        assert _resolve_memory_type("我每天早上六点去工地", "auto") == "habit"

    def test_auto_falls_back_when_not_explicit(self, monkeypatch):
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect(None, 0.0), raising=True
        )
        assert _resolve_memory_type("今天天气不错", "auto") == "preference"


class TestLowConfidenceKeepsRequest:
    """检测器低置信度时不覆盖（避免把 Agent 的正确判断改错）。"""

    def test_low_confidence_keeps_requested(self, monkeypatch):
        monkeypatch.setattr(
            _patch_target(), "detect", _fake_detect("preference", 0.5), raising=True
        )
        assert _resolve_memory_type("我可能喜欢吃辣", "goal") == "goal"


class TestDetectorFailureIsSilent:
    """检测器异常时退回请求值，绝不阻断写入。"""

    def test_exception_falls_back(self, monkeypatch):
        def _boom(self, event):
            raise RuntimeError("neo4j down")

        monkeypatch.setattr(_patch_target(), "detect", _boom, raising=True)
        assert _resolve_memory_type("我很爱吃辣", "preference") == "preference"


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _patch_target():
    from internal.service.memory.explicit_detector import ExplicitStatementDetector

    return ExplicitStatementDetector


def _fake_detect(category_value, confidence):
    """构造一个 detect 替身，返回指定类别与置信度。"""

    def _detect(self, event):
        from types import SimpleNamespace

        return SimpleNamespace(
            is_explicit=category_value is not None,
            category=(SimpleNamespace(value=category_value) if category_value else None),
            polarity=SimpleNamespace(value="neutral"),
            confidence=confidence,
        )

    return _detect
