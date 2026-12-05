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
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_get", lambda self, q, scope="": None)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_set", lambda self, q, r, scope="": None)

    out = mod.MemoryRecallGate().judge("我喜欢什么回答风格")

    assert out.need == "profile"
    assert out.source == "llm"


def test_judge_fails_open_to_full(monkeypatch):
    """LLM 失败必须 fail-open 到 full —— 宁可多召回，也不因判定失败而失忆。"""
    from internal.service.memory import recall_gate as mod

    def _boom(self, q, h):
        raise RuntimeError("llm down")

    monkeypatch.setattr(mod.MemoryRecallGate, "_ask_llm", _boom)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_get", lambda self, q, scope="": None)
    monkeypatch.setattr(mod.MemoryRecallGate, "_cache_set", lambda self, q, r, scope="": None)

    out = mod.MemoryRecallGate().judge("解释一下 TCP 三次握手")

    assert out.need == "full"
    assert out.source == "fallback"
    assert mod.FAIL_OPEN_NEED == "full"


def test_cache_hit_skips_llm(monkeypatch):
    from internal.service.memory import recall_gate as mod

    monkeypatch.setattr(
        mod.MemoryRecallGate,
        "_cache_get",
        lambda self, q, scope="": mod.RecallNeed("none", "cached", source="cache"),
    )

    def _boom(*a, **k):
        raise AssertionError("缓存命中不应再调 LLM")

    monkeypatch.setattr(mod.MemoryRecallGate, "_ask_llm", _boom)

    out = mod.MemoryRecallGate().judge("解释一下 TCP 三次握手")
    assert out.need == "none"
    assert out.source == "cache"


@pytest.mark.parametrize(
    ("query", "expected", "reason_fragment"),
    [
        # 外壳必须剥掉、按内容判：问候不代表不需要记忆（2026-11-24 用户反例）
        ("你好，我不开心", "full", "情绪"),
        ("hello，今天天气很好", "none", "外部事实"),
        ("收到，谢谢", "none", "确认"),
        ("好的，收到，辛苦了", "none", "确认"),
        ("今天上海天气怎么样", "none", "外部事实"),
        ("上次那个方案继续改", "full", "指代"),
        ("适合我这种油皮的推荐", "full", "个性化"),
        ("你记得我上次说的吗", "full", "指代"),
    ],
)
def test_rule_need_strips_social_shells_and_judges_content(query, expected, reason_fragment):
    """规则快路径：剥壳看内容；情绪自述升级 full，纯外部事实 none。"""
    from internal.service.memory.recall_gate import rule_need

    ruled = rule_need(query)

    assert ruled is not None, f"{query} 应命中规则快路径"
    assert ruled.need == expected
    assert reason_fragment in ruled.reason


@pytest.mark.parametrize("query", ["帮我写个快速排序", "什么是量子纠缠", "解释一下 TCP"])
def test_rule_need_defers_general_tasks_to_llm(query):
    """通用任务/知识问答不在规则层拍板（交 LLM 判 profile/full）。"""
    from internal.service.memory.recall_gate import rule_need

    assert rule_need(query) is None


def test_strip_social_shells_keeps_inner_content():
    from internal.service.memory.recall_gate import strip_social_shells

    assert strip_social_shells("你好，我不开心") == ("我不开心", True, False)
    assert strip_social_shells("收到，谢谢") == ("", False, True)
    assert strip_social_shells("好的，收到，谢谢") == ("", False, True)


# ---------------------------------------------------------------------------
# is_pure_social：工具选择专用语义（2026-12-05）
#
# `is_trivial` 判「不需要**个人记忆**」，包含纯外部事实（新闻/天气）；
# `is_pure_social` 判「不需要**任何工具**」。工具选择只能复用后者。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "你好",
        "您好！",
        "hi",
        "在吗",
        "谢谢",
        "收到",
        "好的，收到，辛苦了",
        "   ",
        "",
    ],
)
def test_pure_social_is_true_for_greetings_and_acks(query):
    from internal.service.memory.recall_gate import is_pure_social

    assert is_pure_social(query) is True, f"「{query}」应为纯社交"


@pytest.mark.parametrize(
    "query",
    [
        # ⚠️ 核心反例：纯外部事实**需要工具**（web_search），不能因为
        # rule_need 判了 need=none 就在工具侧跳过（2026-12-05 实测事故）
        "搜一下最新 AI 新闻",
        "帮我搜索最新的 AI 新闻",
        "看看今天的热搜",
        "今天上海天气怎么样",
        "今天几号了",
        "现在几点",
        # 问候外壳 + 有内容：壳剥完还剩信息需求
        "你好，帮我查一下明天的天气",
        "你好，我不开心",
        # 通用任务
        "帮我写个快速排序",
        "把这段代码改成异步",
    ],
)
def test_pure_social_is_false_when_content_remains(query):
    """剥掉社交外壳后仍有内容 = 可能有工具需求，不能跳过工具选择。"""
    from internal.service.memory.recall_gate import is_pure_social

    assert is_pure_social(query) is False, f"「{query}」不该判为纯社交"
