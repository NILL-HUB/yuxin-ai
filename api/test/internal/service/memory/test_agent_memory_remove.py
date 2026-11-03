"""memory_remove 支持按内容定位（Agent 不知道 memory_id 时的常见场景）。"""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import app.http.app as app_module
import internal.service.memory.agent_memory_tool as memory_tool
from internal.service.memory.agent_memory_tool import MemoryRemoveTool, _match_memory_rows
from internal.service.memory.confidential_content_service import ConfidentialContentService


def _writer(monkeypatch):
    writer = SimpleNamespace(calls=[])

    def _invalidate(**kwargs):
        writer.calls.append(kwargs)
        return True

    writer.invalidate_agent_curated = _invalidate
    monkeypatch.setattr(memory_tool, "app_session_scope", lambda: nullcontext())
    monkeypatch.setattr(app_module.injector, "get", lambda cls: writer, raising=False)
    return writer


def test_match_unique_content():
    memory_id = uuid4()
    row = SimpleNamespace(id=memory_id, content="让我写内容时先给结论，再列三条要点，最后附一句建议")

    target, candidates = _match_memory_rows([row], "先给结论 三条要点 建议")

    assert target == str(memory_id)
    assert candidates == []


def test_match_returns_candidates_when_ambiguous():
    rows = [
        SimpleNamespace(id=uuid4(), content="回答先给结论，再补细节"),
        SimpleNamespace(id=uuid4(), content="写内容先给结论，再列三条要点"),
    ]

    target, candidates = _match_memory_rows(rows, "先给结论")

    assert target == ""
    assert len(candidates) == 2


def test_match_returns_empty_when_no_match():
    assert _match_memory_rows([], "完全不存在的偏好") == ("", [])


def test_match_secret_memory_uses_decrypted_content():
    """机密记忆 content 是密文，必须解密后匹配，否则「删掉那条密码」永远找不到。"""
    encoded = ConfidentialContentService.encode("我的测试密码 QaSecret#2026", "secret")
    memory_id = uuid4()
    row = SimpleNamespace(id=memory_id, content=encoded["content"])

    target, candidates = _match_memory_rows([row], "测试密码 QaSecret")

    assert target == str(memory_id)
    assert candidates == []


def test_remove_by_content_uses_unique_match(monkeypatch):
    memory_id = uuid4()
    writer = _writer(monkeypatch)
    tool = MemoryRemoveTool(flask_app=object(), account_id=str(uuid4()))
    monkeypatch.setattr(
        MemoryRemoveTool,
        "_find_memory_ids",
        lambda self, keywords: (str(memory_id), []),
    )

    result = tool._run(content="先给结论 三条要点 建议")

    assert "已移除" in result
    assert writer.calls[0]["memory_id"] == str(memory_id)


def test_remove_by_content_returns_candidates_without_deleting(monkeypatch):
    writer = _writer(monkeypatch)
    tool = MemoryRemoveTool(flask_app=object(), account_id=str(uuid4()))
    candidates = [(str(uuid4()), "回答先给结论，再补细节")]
    monkeypatch.setattr(
        MemoryRemoveTool,
        "_find_memory_ids",
        lambda self, keywords: ("", candidates),
    )

    result = tool._run(content="先给结论")

    assert "找到多条匹配记忆" in result
    assert candidates[0][0] in result
    assert writer.calls == []
