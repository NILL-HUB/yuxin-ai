"""用户侧长期记忆召回（对话前注入 ``user_memory``）。

不变量：
1. 主体键必须是 ``for_user`` 形态（裸 UUID，不得退化成 admin:...）；
2. 召回是增强项：引擎关闭/异常/超时一律返回空结果（fail-open），绝不抛出；
3. 路由与视图限定（意图 → 视图子集 → 摘要/深检顺序）由
   ``MemoryRetriever.retrieve_for_chat`` 统一决定，本模块只构造主体键并透传。
"""
from uuid import uuid4

from internal.entity.memory_recall_entity import MemoryRecallOutcome


def test_returns_empty_when_engine_disabled(monkeypatch):
    from internal.config.memory_settings import settings as memory_settings
    from internal.service.memory import user_memory_recall

    monkeypatch.setattr(memory_settings, "memory_engine_enabled", False, raising=False)
    assert (
        user_memory_recall.recall_user_memory_for_chat(account_id=uuid4(), query="hi").text
        == ""
    )


def test_empty_query_returns_empty():
    from internal.service.memory import user_memory_recall

    assert (
        user_memory_recall.recall_user_memory_for_chat(account_id=uuid4(), query="   ").text
        == ""
    )


def test_owner_key_is_user_scoped(monkeypatch):
    """判别性：主体键必须是 for_user 形态（裸 UUID）。

    ## 为什么必须短路 `MemoryRecallGate`

    召回实现是「守护线程 + 超时 fail-open」，而 `result()` 用的是
    `MemoryRecallPolicy` 的分档预算（普通 6s），**这个预算比外部
    `max_wait_seconds` 优先**（见 `start_user_memory_recall` 的 `budget_seconds`）。
    而 `gate.judge()` 内部会调**真实 LLM**（`TIMEOUT_SECONDS=8s`），
    在满载并发/冷启动的机器上会吃掉整个预算 → `_retrieve_memory` 根本没被调到
    → `captured["owner_key"]` KeyError。

    2026-12-05 追加 `max_wait_seconds=30.0` 仍复现（全量跑时 1882 passed 1 failed），
    说明调大外部预算无效——**必须让 gate 短路**，这也是本测试该有的口径：
    它验的是「主体键形态」，不该依赖真实 LLM 的响应速度。
    """
    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.service.memory import user_memory_recall
    from internal.service.memory.recall_gate import NEED_FULL, MemoryRecallGate, RecallNeed

    account_id = uuid4()
    captured = {}

    def _fake_text(*, owner_key, query, max_chars, conversation_id=""):
        captured["owner_key"] = owner_key
        return MemoryRecallOutcome(text="召回文本")

    monkeypatch.setattr(user_memory_recall, "_retrieve_memory", _fake_text)
    # gate 直接返回 full（不调 LLM）——本测试不验判定逻辑，只验主体键。
    # 注意 `MemoryRecallGate` 是**函数内导入**的（`_do_retrieve` 里），
    # 模块级没有该属性，所以必须 patch 类本身而不是模块属性。
    monkeypatch.setattr(
        MemoryRecallGate,
        "judge",
        lambda self, *a, **kw: RecallNeed(NEED_FULL, "test stub", source="rule"),
    )

    outcome = user_memory_recall.recall_user_memory_for_chat(
        account_id=account_id, query="我的偏好", max_wait_seconds=30.0
    )

    assert outcome.text == "召回文本"
    assert captured["owner_key"] == MemoryOwnerKey.for_user(account_id).to_key()
    assert not captured["owner_key"].startswith("admin:")


def test_char_budget_derived_from_max_tokens(monkeypatch):
    """max_tokens 按 4 字符/token 换算，下限 500。"""
    from internal.service.memory import user_memory_recall

    captured = {}

    def _fake_text(*, owner_key, query, max_chars, conversation_id=""):
        captured["max_chars"] = max_chars
        return MemoryRecallOutcome()

    monkeypatch.setattr(user_memory_recall, "_retrieve_memory", _fake_text)

    user_memory_recall.recall_user_memory_for_chat(
        account_id=uuid4(), query="q", max_tokens=1500
    )
    assert captured["max_chars"] == 6000

    user_memory_recall.recall_user_memory_for_chat(
        account_id=uuid4(), query="q", max_tokens=10
    )
    assert captured["max_chars"] == 500


def test_exception_is_swallowed_returns_empty(monkeypatch):
    """召回异常必须 fail-open（不得让对话挂掉）。"""
    from internal.entity.memory_recall_entity import MemoryRecallOutcome
    from internal.service.memory import user_memory_recall

    def _boom(*args, **kwargs):
        raise RuntimeError("neo4j down")

    monkeypatch.setattr(user_memory_recall, "_retrieve_memory", _boom)
    # 隔离真实 Digest：本用例只验证深检异常被吞掉，不验证兜底内容。
    monkeypatch.setattr(
        user_memory_recall,
        "digest_partial_outcome",
        lambda **kwargs: MemoryRecallOutcome(),
    )

    assert (
        user_memory_recall.recall_user_memory_for_chat(account_id=uuid4(), query="hi").text
        == ""
    )


def test_handle_returns_ready_digest_when_budget_exhausted():
    """深检超预算时返回已就绪的摘要，而不是整轮空结果。"""
    import threading
    import time

    from internal.service.memory.user_memory_recall import MemoryRecallHandle

    release = threading.Event()

    def _slow_worker() -> None:
        release.wait(1.0)

    worker = threading.Thread(target=_slow_worker, daemon=True)
    worker.start()
    handle = MemoryRecallHandle(
        worker,
        {"outcome": MemoryRecallOutcome(text="画像摘要")},
        budget_seconds=0.05,
    )
    started = time.monotonic()
    outcome = handle.result()
    release.set()

    assert outcome.text == "画像摘要"
    assert time.monotonic() - started < 0.5


def test_digest_partial_outcome_never_synchronously_rebuilds(monkeypatch):
    """冷启动 Digest 缓存 miss 时兜底路径必须只读缓存，不得同步重建（实测可阻塞 38s）。"""
    from internal.service.memory import user_memory_recall

    calls = []

    class _FakeDigestManager:
        def get_digest(self, owner_key, *, allow_rebuild=True):
            calls.append(allow_rebuild)
            assert allow_rebuild is False, "召回兜底不得同步重建 Digest"
            return "# 用户记忆\n- 偏好：用户喜欢量子纠缠退相干题材纪录片"

    monkeypatch.setattr(
        "app.http.asgi_app._get_service",
        lambda cls: _FakeDigestManager(),
    )
    outcome = user_memory_recall.digest_partial_outcome(
        owner_key="00000000-0000-0000-0000-000000000001",
        query="量子纠缠退相干",
        max_chars=1000,
    )
    assert calls == [False]
    assert "量子纠缠" in outcome.text
