"""admin / Agent 主体记忆召回（ADMIN-P3c-2）。

不变量：
1. 主体键必须是 `admin:{admin_uuid}[:{agent_uuid}]`（不得退化成 for_user）；
2. 召回是增强项：引擎关闭/异常/超时一律返回空结果（fail-open），绝不抛出；
3. 返回 ``MemoryRecallOutcome``（文本 + 待确认机密条目 + 确认 id），不是裸字符串。
"""
from uuid import uuid4

import pytest

from internal.entity.memory_recall_entity import MemoryRecallOutcome


def test_returns_empty_when_engine_disabled(monkeypatch):
    from internal.config.memory_settings import settings as memory_settings
    from internal.service.memory import admin_memory_recall

    monkeypatch.setattr(memory_settings, "memory_engine_enabled", False, raising=False)
    assert (
        admin_memory_recall.recall_admin_agent_memory_for_chat(
            admin_user_id=uuid4(), query="hi"
        ).text
        == ""
    )


def test_empty_query_returns_empty():
    from internal.service.memory import admin_memory_recall

    assert (
        admin_memory_recall.recall_admin_agent_memory_for_chat(
            admin_user_id=uuid4(), query="   "
        ).text
        == ""
    )


def test_owner_key_is_admin_scoped(monkeypatch):
    """判别性：主体键必须是 admin 形态（含 agent 时三级）。"""
    from internal.service.memory import admin_memory_recall
    from internal.entity.memory_owner_entity import MemoryOwnerKey

    admin_id, agent_id = uuid4(), uuid4()
    captured = {}

    def _fake_text(*, owner_key, query, max_chars):
        captured["owner_key"] = owner_key
        return MemoryRecallOutcome(text="召回文本")

    monkeypatch.setattr(admin_memory_recall, "_retrieve_memory", _fake_text)
    _fake_full_gate(monkeypatch)

    outcome = admin_memory_recall.recall_admin_agent_memory_for_chat(
        admin_user_id=admin_id, agent_id=agent_id, query="我的偏好"
    )

    assert outcome.text == "召回文本"
    assert captured["owner_key"] == MemoryOwnerKey.for_admin(
        admin_id, agent_id=agent_id
    ).to_key()
    assert captured["owner_key"].startswith("admin:")



def _fake_full_gate(monkeypatch):
    """admin 召回已接入三档判定门：测试固定判 full，避免依赖真实 LLM。"""
    from internal.service.memory import recall_gate

    class _Need:
        need = "full"
        reason = "test-full"
        skip = False

    monkeypatch.setattr(
        recall_gate.MemoryRecallGate,
        "judge",
        lambda self, query, **kwargs: _Need(),
    )


def test_admin_level_key_has_no_agent_segment(monkeypatch):
    """管理员级（无 agent）主体键是两级 admin:{uuid}。"""
    from internal.service.memory import admin_memory_recall

    admin_id = uuid4()
    captured = {}

    monkeypatch.setattr(
        admin_memory_recall,
        "_retrieve_memory",
        lambda *, owner_key, query, max_chars: captured.setdefault("owner_key", owner_key)
        or MemoryRecallOutcome(),
    )
    _fake_full_gate(monkeypatch)

    admin_memory_recall.recall_admin_agent_memory_for_chat(
        admin_user_id=admin_id, query="hi"
    )

    assert captured["owner_key"] == f"admin:{admin_id}"
    assert captured["owner_key"].count(":") == 1


def test_exception_is_swallowed_returns_empty(monkeypatch):
    """召回异常必须 fail-open（不得让 admin 对话挂掉）。

    深检异常时允许返回已就绪的 Digest 摘要（分档兜底是刻意设计），
    这里把摘要兜底也置空，断言「无任何可用结果时返回空串」。
    """
    from internal.service.memory import admin_memory_recall
    from internal.service.memory import user_memory_recall

    def _boom(*args, **kwargs):
        raise RuntimeError("neo4j down")

    monkeypatch.setattr(admin_memory_recall, "_retrieve_memory", _boom)
    monkeypatch.setattr(
        user_memory_recall, "digest_partial_outcome", lambda *a, **k: ""
    )

    assert (
        admin_memory_recall.recall_admin_agent_memory_for_chat(
            admin_user_id=uuid4(), query="hi"
        ).text
        == ""
    )
