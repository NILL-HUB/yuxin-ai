"""断点续跑闸门：只有「待写数据 + 待执行节点」才是真断点。"""

from __future__ import annotations

from types import SimpleNamespace

from internal.core.agent.agents.function_call_agent import FunctionCallAgent
from internal.core.agent.entities.agent_entity import AgentConfig


class _FakeCheckpointer:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    def get_tuple(self, _config):
        return self._snapshot


def _agent_with_snapshot(snapshot):
    class _Stub:
        name = "default_agent"
        has_pending_checkpoint = FunctionCallAgent.has_pending_checkpoint

        def __init__(self, cfg, snap):
            self.agent_config = cfg
            self._agent = SimpleNamespace(checkpointer=_FakeCheckpointer(snap))

    cfg = AgentConfig(
        user_id=__import__("uuid").uuid4(),
        enable_checkpoint=True,
        checkpoint_thread_id="conv:c1",
    )
    return _Stub(cfg, snapshot)


def test_pending_writes_without_next_is_not_resumable():
    # 节点内部抛错会留下 pending_writes，但 next 为空：ainvoke(None) 不会重跑节点
    agent = _agent_with_snapshot(SimpleNamespace(pending_writes=[("__error__", None)], next=()))
    assert agent.has_pending_checkpoint() is False


def test_pending_writes_with_next_is_resumable():
    agent = _agent_with_snapshot(
        SimpleNamespace(pending_writes=[("llm", {"x": 1})], next=("llm",))
    )
    assert agent.has_pending_checkpoint() is True
