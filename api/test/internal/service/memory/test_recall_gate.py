"""召回需求判定门（Recall Gate）：三档 + 快路径 + fail-open。

2026-11-15 NILL 实测：此前每条消息都检索并注入记忆，导致「问你好/问几点」也
召回画像流水（"我记得你之前提到过：…这次我会按你的偏好来考虑"）。用户明确要求
**情愿多一次 LLM 调用**，也要判准「要不要召回」。

不变量：
1. 寒暄/时间类走规则快路径 → `none`（不调 LLM、0 延迟）；
2. 其余交 LLM → `none` / `profile` / `full`；
3. **LLM 超时/失败 → fail-open 到 `full`**（绝不因判定失败而失忆）；
4. 判定结果按 query 缓存（重复提问不重复付费）。
"""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "query",
    [
        "你好",
        "您好！",
        "hi",
        "在吗",
        "谢谢",
        "现在几点",
        "今天星期几",
        "今天几号了？",
        "明天天气怎么样",
        "   ",
    ],
)
def test_trivial_inputs_skip_without_llm(query):
    from internal.service.memory.recall_gate import is_trivial

    assert is_trivial(query) is True


@pytest.mark.parametrize(
    "query",
    [
        "我喜欢什么回答风格",
        "我上次说的那个项目进展如何",
        "我妈生日是哪天",
        "帮我写个快速排序",
        "我是不是忘了什么",
    ],
)
def test_non_trivial_inputs_go_to_llm(query):
    """这些必须交 LLM 判定（不能靠规则直接跳过，否则会丢记忆）。"""
    from internal.service.memory.recall_gate import is_trivial

    assert is_trivial(query) is False


def test_parse_need_accepts_three_tiers():
    from internal.service.memory.recall_gate import parse_need

    assert parse_need('{"need":"none","reason":"寒暄"}') == ("none", "寒暄")
    assert parse_need('{"need":"profile","reason":"问偏好"}') == ("profile", "问偏好")
    assert parse_need('{"need":"full","reason":"翻历史"}')[0] == "full"


def test_parse_need_rejects_garbage():
    from internal.service.memory.recall_gate import parse_need

    assert parse_need("完全不是 JSON") == ("", "")
    assert parse_need('{"need":"maybe"}') == ("", "")


def test_judge_short_circuits_trivial_without_llm(monkeypatch):
    """寒暄不得触发 LLM（省一次调用 + 0 延迟）。"""
    from internal.service.memory import recall_gate as mod

    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("寒暄不应调用 LLM")

    monkeypatch.setattr(mod.MemoryRecallGate, "_ask_llm", _boom)

    gate = mod.MemoryRecallGate()
    out = gate.judge("你好")

    assert out.need == "none"
    assert out.source == "rule"
    assert called["n"] == 0


def test_judge_uses_llm_result(monkeypatch):
    from internal.service.memory import recall_gate as mod

    monkeypatch.setattr(
        mod.MemoryRecallGate, "_ask_llm", lambda self, q, h: ("profile", "问偏好")
    )
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_get", lambda self, q: None)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_set", lambda self, q, r: None)

    out = mod.MemoryRecallGate().judge("我喜欢什么回答风格")

    assert out.need == "profile"
    assert out.source == "llm"


def test_judge_fails_open_to_full(monkeypatch):
    """LLM 失败必须 fail-open 到 full —— 宁可多召回，也不因判定失败而失忆。"""
    from internal.service.memory import recall_gate as mod

    def _boom(self, q, h):
        raise RuntimeError("llm down")

    monkeypatch.setattr(mod.MemoryRecallGate, "_ask_llm", _boom)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_get", lambda self, q: None)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_set", lambda self, q, r: None)

    out = mod.MemoryRecallGate().judge("我上次说的那个项目怎么样了")

    assert out.need == "full"
    assert out.source == "fallback"
    assert mod.FAIL_OPEN_NEED == "full"


def test_cache_hit_skips_llm(monkeypatch):
    from internal.service.memory import recall_gate as mod

    monkeypatch.setattr(
        mod.MemoryRecallGate,
        "_cache_get",
        lambda self, q: mod.RecallNeed("none", "cached", source="cache"),
    )

    def _boom(*a, **k):
        raise AssertionError("缓存命中不应再调 LLM")

    monkeypatch.setattr(mod.MemoryRecallGate, "_ask_llm", _boom)

    out = mod.MemoryRecallGate().judge("我上次说的那个项目怎么样了")
    assert out.need == "none"
    assert out.source == "cache"
