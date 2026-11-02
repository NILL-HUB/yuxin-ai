"""AgentTaskExecutor 断点续跑：有 pending checkpoint 时用 resume，不重放用户输入。"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from internal.service.agent_task_executor import AgentTaskExecutor


class _Thought:
    def __init__(self, answer: str):
        self.id = uuid4()
        self.event = "agent_message"
        self.thought = ""
        self.observation = ""
        self.tool = ""
        self.tool_input = {}
        self.answer = answer
        self.total_token_count = 0
        self.total_price = 0.0
        self.cached_token_count = 0
        self.latency = 0.0


class _Agent:
    name = "default_agent"

    def __init__(self, llm=None, agent_config=None):
        self.llm = llm
        self.agent_config = agent_config
        self.resumed = False
        self.streamed = False

    def has_pending_checkpoint(self) -> bool:
        return True

    def resume(self):
        self.resumed = True
        yield _Thought("resumed answer with enough length")

    def stream(self, *_args, **_kwargs):
        self.streamed = True
        yield _Thought("streamed")


class _NoCheckpointAgent(_Agent):
    def has_pending_checkpoint(self) -> bool:
        return False


def _item():
    return SimpleNamespace(
        task_id="t-1",
        title="任务",
        description="短任务",
        expected_output="",
        tools=[],
    )


def test_resume_uses_checkpoint_without_replaying_input():
    executor = AgentTaskExecutor(
        agent_class=_Agent,
        agent_config=SimpleNamespace(cancel_token=None),
        tools=[],
        llm=object(),
        query="原始任务",
        resume=True,
    )

    result = executor._run_once(_item(), {})

    assert result["answer"].startswith("resumed answer")
    assert result["metadata"]["resumed"] is True
    assert result["errors"] == []


def test_resume_without_pending_checkpoint_fails_cleanly():
    executor = AgentTaskExecutor(
        agent_class=_NoCheckpointAgent,
        agent_config=SimpleNamespace(cancel_token=None),
        tools=[],
        llm=object(),
        query="原始任务",
        resume=True,
    )

    result = executor._run_once(_item(), {})

    assert result["errors"] == ["agent_execution_failed"]
    assert result["answer"] == ""
