"""LoopAwareAsyncRedisSaver 跨事件循环自适应用例。

背景（2026-11-21 多轮对话实测）：``prune_thread_checkpoints`` /
``delete_thread_checkpoints`` 的收尾闭包是「``asyncio.run`` + ``saver.asetup()``」。
若 ``asetup`` 不自适应事件循环，闭包会拿绑定在上一个已关闭 loop 的 Redis 连接
去查索引，每次会话收尾都抛 ``RedisSearchError: Event loop is closed``——checkpoint
清理从未真正成功，只是被 warning 吞掉。

本用例锁定三条语义：
- ``asetup`` 在 loop 变化时断开旧连接池并重新绑定（再建索引）
- 同一 loop 内重复读写不重复建索引（只在切换时 setup）
- ``prune_thread_checkpoints`` 连续两个 ``asyncio.run`` 都成功
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from internal.core.agent import checkpointer


class _PoolStub:
    def __init__(self) -> None:
        self.disconnect_calls = 0

    async def disconnect(self) -> None:
        self.disconnect_calls += 1


def _build_saver(monkeypatch):
    """构造一个不连 Redis 的 saver，并把基类 IO 方法替换为计数 stub。"""
    base = checkpointer._AsyncRedisSaverBase
    assert base is not None, "缺少 langgraph-checkpoint-redis 依赖"

    calls = {"asetup": 0, "aprune": 0, "adelete": 0, "aget": 0}

    async def _stub_asetup(self, *a, **k):
        calls["asetup"] += 1

    async def _stub_aprune(self, *a, **k):
        calls["aprune"] += 1
        return {}

    async def _stub_adelete(self, *a, **k):
        calls["adelete"] += 1

    async def _stub_aget(self, *a, **k):
        calls["aget"] += 1
        return None

    monkeypatch.setattr(base, "asetup", _stub_asetup)
    monkeypatch.setattr(base, "aprune", _stub_aprune)
    monkeypatch.setattr(base, "adelete_thread", _stub_adelete)
    monkeypatch.setattr(base, "aget_tuple", _stub_aget)

    saver = object.__new__(checkpointer.LoopAwareAsyncRedisSaver)
    pool = _PoolStub()
    saver._bound_loop = None
    saver._redis = SimpleNamespace(connection_pool=pool)
    return saver, pool, calls


def test_asetup_rebinds_pool_after_loop_change(monkeypatch):
    """跨 loop 调用 asetup：断开旧连接池并重建索引。"""
    saver, pool, calls = _build_saver(monkeypatch)

    asyncio.run(saver.asetup())
    assert pool.disconnect_calls == 0, "首次绑定不应断开刚建的连接池"
    assert calls["asetup"] == 1

    asyncio.run(saver.asetup())  # 新事件循环
    assert pool.disconnect_calls == 1, "loop 变化必须断开绑定在旧 loop 的连接池"
    assert calls["asetup"] == 2


def test_reads_reuse_index_within_same_loop(monkeypatch):
    """同一 loop 内多次读取只在首次建索引，不重复 setup。"""
    saver, _pool, calls = _build_saver(monkeypatch)

    async def _two_reads():
        await saver.aget_tuple({"configurable": {"thread_id": "t"}})
        await saver.aget_tuple({"configurable": {"thread_id": "t"}})

    asyncio.run(_two_reads())
    assert calls["aget"] == 2
    assert calls["asetup"] == 1, "同一 loop 内不应重复建索引"


def test_prune_thread_checkpoints_survives_two_event_loops(monkeypatch):
    """真实入口连续两次 asyncio.run 都成功（旧实现第二次必抛 Event loop is closed）。"""
    saver, pool, calls = _build_saver(monkeypatch)
    monkeypatch.setattr(checkpointer, "get_async_checkpointer", lambda: saver)

    assert checkpointer.prune_thread_checkpoints("conv-1") is True
    assert checkpointer.prune_thread_checkpoints("conv-1") is True
    assert calls["aprune"] == 2
    assert pool.disconnect_calls >= 1


def test_delete_thread_checkpoints_survives_two_event_loops(monkeypatch):
    saver, _pool, calls = _build_saver(monkeypatch)
    monkeypatch.setattr(checkpointer, "get_async_checkpointer", lambda: saver)

    assert checkpointer.delete_thread_checkpoints("conv-1") is True
    assert checkpointer.delete_thread_checkpoints("conv-1") is True
    assert calls["adelete"] == 2


@pytest.mark.anyio
async def test_ensure_loop_skips_setup_inside_same_running_loop(monkeypatch):
    """已经在事件循环内时，读路径不重建索引（不重复 asetup）。"""
    saver, _pool, calls = _build_saver(monkeypatch)
    await saver.aget_tuple({"configurable": {"thread_id": "t"}})
    await saver.aget_tuple({"configurable": {"thread_id": "t"}})
    assert calls["asetup"] == 1
