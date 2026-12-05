"""事件日志落盘体积：必须剥离 `message` 字段。

2026-12-04 实测缺陷：`AgentThought.message` 是「推理使用的完整消息列表」
（system prompt + 全量历史），单个事件因此达 **537KB**（整个事件 538KB，
99.8% 来自这一个字段）。一个长任务的 Redis 事件 list 涨到 **68MB**，
宿主机 5.8GB 内存打满后容器反复重启、对话提交 503。

事件日志是给「前端展示 / 跨进程回放」用的，消费方从不读 message，
所以落盘前应剥离它。
"""

import json
import uuid
from types import SimpleNamespace

from internal.core.agent.agents.agent_queue_manager import AgentQueueManager
from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent


class _FakeRedis:
    def __init__(self):
        self.lists: dict[str, list] = {}
        self.expires: dict[str, int] = {}

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    def expire(self, key, ttl):
        self.expires[key] = ttl

    def setex(self, *a, **kw):
        pass

    def get(self, *a, **kw):
        return None


def _manager(redis):
    manager = AgentQueueManager.__new__(AgentQueueManager)
    manager.redis_client = redis
    manager._queues = {}
    manager._async_queues = {}
    manager._terminal_events = {}
    manager.invoke_from = "assistant_agent"
    manager.user_id = "u1"
    return manager


def test_persist_event_strips_message_payload():
    redis = _FakeRedis()
    manager = _manager(redis)
    task_id = uuid.uuid4()
    huge_messages = [{"type": "system", "data": {"content": "x" * 500_000}}]
    thought = AgentThought(
        id=uuid.uuid4(),
        task_id=task_id,
        event=QueueEvent.AGENT_THOUGHT,
        thought="先查一下",
        message=huge_messages,
    )

    manager._persist_event(task_id, thought)

    stored = redis.lists[f"agent:queue:{task_id}:events"]
    assert len(stored) == 1
    payload = json.loads(stored[0])
    # 关键断言：message 不进事件日志
    assert "message" not in payload
    # 体积必须显著下降（原事件 500KB+，剥离后应远小于 1KB）
    assert len(stored[0]) < 2000
    # 展示字段仍然保留
    assert payload["thought"] == "先查一下"
    assert payload["event"] == "agent_thought"


def test_persist_event_keeps_other_fields_intact():
    redis = _FakeRedis()
    manager = _manager(redis)
    task_id = uuid.uuid4()
    thought = AgentThought(
        id=uuid.uuid4(),
        task_id=task_id,
        event=QueueEvent.AGENT_ACTION,
        tool="ledger",
        tool_input={"action": "add", "amount": 38},
        observation='{"ok": true}',
        message=[{"type": "user", "data": {"content": "记一笔"}}],
    )

    manager._persist_event(task_id, thought)

    payload = json.loads(redis.lists[f"agent:queue:{task_id}:events"][0])
    assert payload["tool"] == "ledger"
    assert payload["tool_input"] == {"action": "add", "amount": 38}
    assert payload["observation"] == '{"ok": true}'
    assert "message" not in payload


def test_persist_event_does_not_mutate_thought_object():
    """剥离只作用于落盘副本，不能改动内存里的 thought（下游还要用它取 message）。"""
    redis = _FakeRedis()
    manager = _manager(redis)
    task_id = uuid.uuid4()
    messages = [{"type": "system", "data": {"content": "sys"}}]
    thought = AgentThought(
        id=uuid.uuid4(), task_id=task_id, event=QueueEvent.AGENT_THOUGHT, message=messages
    )

    manager._persist_event(task_id, thought)

    assert thought.message == messages


class TestTimeoutEventCarriesUserFacingObservation:
    """TIMEOUT 事件必须带用户可读文案（2026-12-05 审计缺口）。

    ## 问题

    `agent_queue_manager` 在 `listen_timeout` 到达时发 TIMEOUT 事件：

    ```python
    self.publish(task_id, AgentThought(
        id=uuid.uuid4(), task_id=task_id, event=QueueEvent.TIMEOUT.value,
    ))
    ```

    `observation` **为空**。前端 `chat-stream.ts:681` 因此只能硬编码兜底：

    ```ts
    message.answer = '当前Agent执行已超时，无法得到答案，请重试'
    ```

    这违反两条项目规范：
    1. **后端权威文案**：`error` 分支取 `data.observation`（后端下发），
       只有 `timeout` 分支硬编码，同一条链路口径不一致；
    2. **i18n**：硬编码中文在纯 TS 模块里无法国际化（用户切英文仍是中文）。

    ## 修复口径

    后端 TIMEOUT 事件填 `observation`（复用 `failure_utils` 的
    `build_failure_observation` 风格），前端优先用后端文案、无文案时才兜底。
    """

    def test_timeout_thought_has_observation(self):
        """构造 TIMEOUT 事件的地方必须带非空 observation。"""
        import inspect

        from internal.core.agent.agents import agent_queue_manager as mod

        source = inspect.getsource(mod)
        # 找到发 TIMEOUT 的那段，确认同一 AgentThought 里给了 observation
        timeout_blocks = [
            block for block in source.split("QueueEvent.TIMEOUT.value")
        ]
        assert len(timeout_blocks) > 1, "未找到 TIMEOUT 事件的发送点"
        # 至少有一处发送时带 observation= 参数
        has_observation = any(
            "observation=" in block[:600] for block in timeout_blocks[1:]
        )
        assert has_observation, (
            "TIMEOUT 事件的 AgentThought 没有 observation —— "
            "前端只能硬编码中文文案兜底（违反后端权威 + i18n）"
        )
