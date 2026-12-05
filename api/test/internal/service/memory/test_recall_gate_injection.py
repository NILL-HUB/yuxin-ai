"""召回需求判定门三档在**注入链路**上的行为（profile 档只注入画像）。

## 缺陷现场（2026-11-15 浏览器实测）

用户问「帮我写个快速排序」，过程区显示「回忆 / 翻了翻之前的记录」，正文却直接给代码、
完全没用到任何记忆。根因不是文案：判定门 `profile` 档与 `full` 档在
`start_user_memory_recall._do_retrieve` 里**走的是同一条完整检索**，
三档实际只实现了两档（none 跳过 / 其余全检索）。

用户原话：「我情愿多一次 LLM 调用，用来判断当前用户的回复或者消息内容是否需要做召回，
还是只在上下文中注入用户画像就可以了」—— profile 档的语义必须真的只注入画像。

## 本文件守住的不变量

- `none`：不注入、不跑检索；
- `profile`：只读编译层摘要（`_profile_only_outcome`），**不跑多通道检索**；
- `full`：跑完整检索；
- 判定抛异常 → fail-open 到 full（绝不因判定失败而失忆）。
"""

from __future__ import annotations

from uuid import uuid4



def _run_recall(monkeypatch, *, need: str, retrieved: str = "检索到的历史片段", digest: str = "用户的画像摘要"):
    """跑一次召回启动，返回 (outcome, 调用计数)。

    `MemoryRecallGate` 在 `_do_retrieve` 内是**局部 import**，所以必须 patch 类本身
    （模块属性），不能 patch `user_memory_recall` 上的同名符号。
    """
    from internal.service.memory import recall_gate as gate_mod
    from internal.service.memory import user_memory_recall as mod
    from internal.service.memory.recall_gate import RecallNeed
    from internal.config.memory_settings import settings as memory_settings

    calls = {"full": 0, "profile": 0}

    monkeypatch.setattr(
        mod, "_retrieve_memory",
        lambda **kwargs: (calls.__setitem__("full", calls["full"] + 1), mod.MemoryRecallOutcome(text=retrieved))[1],
    )
    monkeypatch.setattr(
        mod, "_profile_only_outcome",
        lambda *, owner_key, max_chars: (calls.__setitem__("profile", calls["profile"] + 1), mod.MemoryRecallOutcome(text=digest) if digest else mod.MemoryRecallOutcome())[1],
    )
    monkeypatch.setattr(
        gate_mod.MemoryRecallGate, "judge",
        lambda self, query, **_kw: RecallNeed(need, "test", source="llm"),
    )
    monkeypatch.setattr(memory_settings, "memory_engine_enabled", True, raising=False)

    # ⚠️ 超时口径（2026-12-05）：`handle.result(timeout=...)` 的入参只是**上限**，
    # 实际取 `min(传入, MemoryRecallPolicy 分档预算=6s)`（见 `start_user_memory_recall`
    # 的 `budget_seconds`）。满载并发的全量回归里 6s 可能不够守护线程跑完
    # （`digest_partial_outcome` 会查 DB）→ 返回预置兜底结果而非真实召回，
    # 表现为 `calls["full"] == 0` 的**假失败**（单跑必过、全量偶发）。
    # 这里把分档预算放宽到 30s——本测试验的是「need 分档走哪条路径」，不是真实延迟。
    # 注意 `MemoryRecallPolicy` 是**函数内导入**的（`start_user_memory_recall` 里），
    # 必须 patch 类本身，不能 patch `mod` 上的同名属性。
    from internal.service.memory.recall_policy import MemoryRecallPolicy

    monkeypatch.setattr(
        MemoryRecallPolicy,
        "recall_budget_for_plan",
        staticmethod(lambda plan: 30.0),
    )

    handle = mod.start_user_memory_recall(
        account_id=str(uuid4()), query="帮我写个快速排序", conversation_id=""
    )
    return handle.result(timeout=30.0), calls


def test_profile_need_injects_digest_only(monkeypatch):
    """profile 档只注入画像摘要，不跑多通道检索。"""
    outcome, calls = _run_recall(monkeypatch, need="profile")

    assert outcome is not None
    assert outcome.text == "用户的画像摘要"
    assert calls["profile"] == 1
    assert calls["full"] == 0, "profile 档不得跑完整检索"


def test_full_need_runs_retrieval(monkeypatch):
    """full 档仍然跑完整检索（历史事件/项目/关系类问题）。"""
    outcome, calls = _run_recall(monkeypatch, need="full", retrieved="上次项目进展")

    assert outcome is not None
    assert outcome.text == "上次项目进展"
    assert calls["full"] == 1
    assert calls["profile"] == 0


def test_none_need_injects_nothing(monkeypatch):
    """none 档（寒暄/时间）什么都不注入，也不跑检索。"""
    outcome, calls = _run_recall(monkeypatch, need="none")

    assert outcome is not None
    assert outcome.text == ""
    assert calls["full"] == 0
    assert calls["profile"] == 0


def test_profile_without_digest_injects_empty(monkeypatch):
    """新用户还没画像时 profile 注入空，不编造内容。"""
    from internal.service.memory import user_memory_recall as mod

    outcome, _calls = _run_recall(monkeypatch, need="profile", digest="")

    assert outcome is not None
    assert outcome.text == ""
