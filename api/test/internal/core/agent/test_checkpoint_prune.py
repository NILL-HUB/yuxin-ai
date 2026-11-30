"""两层 checkpoint 裁剪（大 10 / 小 50）。

## 需求来源（2026-11-30 用户原话）

> 「会话存档点做两层吧，分大小存档点，小的精细化到每次工具调用，大的做到
> 每次用户消息，大的上限 10 轮，小的上限 50 次，这样区分应该就可以比较好
> 管理存档点的体积，单用户成本固定。」

## 本文件锁死的两件事

1. **分类规则**：由 checkpoint 内容的「最后一条消息类型」判定：
   - `ToolMessage` → 小（工具调用后）
   - `AIMessage` 无 tool_calls → 大（一轮结束）
   - `AIMessage` 有 tool_calls → 小（工具即将执行，中间态）

   这个规则来自生产实测：连续 4 个 checkpoint 的 last_type 分别是
   `ToolMessage` / `AIMessage(有 tool_calls)` / `AIMessage` / `AIMessage`。

2. **成本上界**：`10 × 一轮状态 + 50 × 单次工具状态`，不随对话轮数增长。
"""
from types import SimpleNamespace

import pytest

from internal.core.agent.checkpoint_prune import (
    DEFAULT_KEEP_ROUNDS,
    DEFAULT_KEEP_TOOL_STEPS,
    classify_checkpoint,
)


def _ckpt(last_type: str, *, has_tool_calls: bool = False):
    """构造一个最小 checkpoint payload。"""
    kwargs: dict = {}
    if has_tool_calls:
        kwargs["tool_calls"] = [{"name": "x", "args": {}, "id": "c1"}]
    return {
        "checkpoint": {
            "channel_values": {
                "messages": [
                    {"id": ["langchain", "schema", "messages", "HumanMessage"]},
                    {"id": ["langchain", "schema", "messages", last_type], "kwargs": kwargs},
                ]
            }
        }
    }


def test_tool_message_is_step():
    """最后是 ToolMessage → 小存档点（每次工具调用）。"""
    assert classify_checkpoint(_ckpt("ToolMessage")) == "step"


def test_ai_message_without_tool_calls_is_round():
    """最后是 AIMessage 且无 tool_calls → 大存档点（一轮结束）。"""
    assert classify_checkpoint(_ckpt("AIMessage", has_tool_calls=False)) == "round"


def test_ai_message_with_tool_calls_is_step():
    """最后是 AIMessage 但有待执行 tool_calls → 中间态，按小计。"""
    assert classify_checkpoint(_ckpt("AIMessage", has_tool_calls=True)) == "step"


def test_empty_messages_is_unknown():
    assert classify_checkpoint({"checkpoint": {"channel_values": {"messages": []}}}) == "unknown"
    assert classify_checkpoint({}) == "unknown"
    assert classify_checkpoint(None) == "unknown"


def test_human_message_is_unknown():
    """用户消息刚写入（还没推理）→ 无法归类，不参与裁剪决策。"""
    assert classify_checkpoint(_ckpt("HumanMessage")) == "unknown"


def test_default_limits_match_user_requirement():
    """默认上限必须与用户要求一致：大 10 轮 / 小 50 次。"""
    assert DEFAULT_KEEP_ROUNDS == 10
    assert DEFAULT_KEEP_TOOL_STEPS == 50


class _FakeSaver:
    """模拟 saver：alist 按「新→旧」返回，记录删除动作。"""

    def __init__(self, entries):
        self._entries = entries
        self.deleted_ids: list[str] = []

    def alist(self, _config):
        async def _gen():
            for cid, payload in self._entries:
                yield SimpleNamespace(
                    config={"configurable": {"checkpoint_id": cid}},
                    checkpoint=payload,
                )

        return _gen()

    def __getattr__(self, name):
        # 没有 _redis → 删除计数为 0（本测试只验分类与保留数）
        raise AttributeError(name)


@pytest.mark.asyncio
async def test_prune_keeps_rounds_and_steps_separately():
    """12 个大 + 60 个小 → 保留 10 大 + 50 小，删掉 2 + 10。

    alist 按「新→旧」返回（与 langgraph 实际一致），因此前 N 个保留。
    """
    from internal.core.agent.checkpoint_prune import prune_thread_checkpoints

    entries = []
    # 先放 12 个大（新→旧）
    for i in range(12):
        entries.append((f"round-{i}", _ckpt("AIMessage", has_tool_calls=False)))
    # 再放 60 个小
    for i in range(60):
        entries.append((f"step-{i}", _ckpt("ToolMessage")))

    saver = _FakeSaver(entries)
    result = await prune_thread_checkpoints(
        saver, "conv:test", keep_rounds=10, keep_tool_steps=50
    )

    assert result["rounds_before"] == 12
    assert result["rounds_kept"] == 10
    assert result["steps_before"] == 60
    assert result["steps_kept"] == 50
    # saver 无 _redis，删除数为 0（只验证分类与保留计数正确）


@pytest.mark.asyncio
async def test_prune_noop_when_under_limits():
    from internal.core.agent.checkpoint_prune import prune_thread_checkpoints

    entries = [(f"r{i}", _ckpt("AIMessage")) for i in range(3)]
    saver = _FakeSaver(entries)

    result = await prune_thread_checkpoints(
        saver, "conv:t", keep_rounds=10, keep_tool_steps=50
    )

    assert result["rounds_before"] == 3
    assert result["rounds_kept"] == 3
    assert result["deleted"] == 0


@pytest.mark.asyncio
async def test_prune_failure_does_not_raise():
    """裁剪失败绝不影响对话（返回 error 字典）。"""
    from internal.core.agent.checkpoint_prune import prune_thread_checkpoints

    class _BoomSaver:
        def alist(self, _config):
            async def _gen():
                raise RuntimeError("redis down")
                yield  # pragma: no cover

            return _gen()

    result = await prune_thread_checkpoints(_BoomSaver(), "conv:x")
    assert "error" in result


def test_classify_handles_real_langchain_message_objects():
    """生产实测形态：alist 返回的是**已反序列化的 LangChain 对象**，不是 dict。

    第一版只处理 dict，导致生产上全部判 unknown、永不裁剪（实测发现）。
    这条测试锁住「对象形态」必须能正确分类。
    """
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from internal.core.agent.checkpoint_prune import classify_checkpoint

    def _payload_with(msg):
        return {"checkpoint": {"channel_values": {"messages": [HumanMessage(content="hi"), msg]}}}

    # ToolMessage → 小
    assert classify_checkpoint(_payload_with(ToolMessage(content="r", tool_call_id="c1"))) == "step"
    # AIMessage 无 tool_calls → 大
    assert classify_checkpoint(_payload_with(AIMessage(content="done"))) == "round"
    # AIMessage 有 tool_calls → 小
    ai_with = AIMessage(
        content="",
        tool_calls=[{"name": "x", "args": {}, "id": "c1"}],
    )
    assert classify_checkpoint(_payload_with(ai_with)) == "step"


def test_classify_object_and_dict_forms_agree():
    """同一语义的「对象形态」与「dict 形态」必须得到相同分类。"""
    from langchain_core.messages import ToolMessage

    from internal.core.agent.checkpoint_prune import classify_checkpoint

    obj_payload = {
        "checkpoint": {
            "channel_values": {"messages": [ToolMessage(content="r", tool_call_id="c1")]}
        }
    }
    dict_payload = _ckpt("ToolMessage")
    assert classify_checkpoint(obj_payload) == classify_checkpoint(dict_payload) == "step"


def test_classify_accepts_inner_checkpoint_dict():
    """生产实测形态：传进来的是 `it.checkpoint`（**内层** dict，直接含 channel_values）。

    第一版只处理「整体 JSON（含外层 checkpoint 键）」，而 alist 返回的是内层
    → 全部判 unknown、永不裁剪（生产实测发现）。这条锁住内层形态。
    """
    from langchain_core.messages import AIMessage, ToolMessage

    from internal.core.agent.checkpoint_prune import classify_checkpoint

    inner_tool = {"channel_values": {"messages": [ToolMessage(content="r", tool_call_id="c1")]}}
    inner_ai = {"channel_values": {"messages": [AIMessage(content="done")]}}

    assert classify_checkpoint(inner_tool) == "step"
    assert classify_checkpoint(inner_ai) == "round"
