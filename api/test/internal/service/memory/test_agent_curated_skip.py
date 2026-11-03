"""Agent 已主动策展记忆时，系统不再重复写同轮 episode。"""

import internal.context as context_module
import internal.service.memory.memory_write_service as write_module
from internal.service.memory.memory_write_service import MemoryWriteService


class _Redis:
    def __init__(self, hit=True):
        self.hit = hit
        self.deleted = []

    def get(self, key):
        return "1" if self.hit else None

    def delete(self, key):
        self.deleted.append(key)


def test_skip_system_write_when_agent_already_curated(monkeypatch):
    key = "memory:agent_curated:conv-1"
    redis = _Redis(hit=True)
    monkeypatch.setattr(write_module.settings, "memory_engine_enabled", True, raising=False)
    monkeypatch.setattr(
        context_module,
        "current_app",
        type("App", (), {"extensions": {"redis": redis}})(),
        raising=False,
    )

    service = MemoryWriteService.__new__(MemoryWriteService)
    result = service.write_from_conversation(
        account=type("Account", (), {"id": "acc-1"})(),
        query="记住我的偏好",
        ai_response="已记住",
        conversation_id="conv-1",
    )

    assert result == {"status": "skipped", "reason": "agent_curated"}
    assert redis.deleted == [key]
