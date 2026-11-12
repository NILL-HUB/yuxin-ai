"""记忆查询改写器的并发闸（背压）不变量。

背景（2026-11-12 实测）：`MemoryQueryRewriter._complete` 在**提交前** `_inflight += 1`，
却依赖子线程 `_invoke` 的 `finally` 归还。三条泄漏路径：

1. `executor.submit()` 抛异常（executor 已 shutdown / 线程创建失败）
   → 计数已加、`_invoke` 从未运行 → **永不归还**；
2. `_invoke` 里的 `model.invoke` 卡死（LLM 挂起且无超时）
   → `future.result(timeout)` 早返回了，但子线程一直不结束 → **不归还**；
3. 上述任一累积到 `_MAX_INFLIGHT` → 之后**所有**改写/指代消解都被「并发已满」跳过，
   且无法自愈（直到进程重启）。

这类失效在线上表现为「追问召回悄悄变差」，没有任何报错。本测试固定三条不变量：
- 计数器在**每次**提交后都必须归零（不管 submit 抛错、超时还是正常返回）；
- 超时必须 `cancel()` 未开始的 future（不再排队挤占后续请求）；
- 达到上限时快速跳过（背压语义保留），且不吞掉计数。
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _enable_query_rewrite(monkeypatch):
    """打开改写开关（默认配置依赖 admin，测试里显式打开）。"""
    from internal.config.memory_settings import settings

    monkeypatch.setattr(settings.query_rewrite, "enabled", True, raising=False)
    monkeypatch.setattr(settings.query_rewrite, "timeout_seconds", 0.5, raising=False)
    monkeypatch.setattr(
        "internal.service.prompt_sync_service.PromptSyncService.get_prompt",
        lambda *a, **k: "prompt",
    )


@pytest.fixture(autouse=True)
def _reset_inflight():
    """每个用例都从 0 开始，避免类级计数串扰。"""
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    MemoryQueryRewriter._inflight = 0
    yield
    MemoryQueryRewriter._inflight = 0


def _rewriter(monkeypatch, executor):
    """构造改写器并**用 monkeypatch 替换类级 executor**（自动恢复，避免污染其它用例）。"""
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    rw = MemoryQueryRewriter()
    rw._get_model = lambda: object()  # 跳过真实模型解析
    monkeypatch.setattr(MemoryQueryRewriter, "_executor", executor)
    return rw


def test_inflight_released_when_submit_raises(monkeypatch):
    """submit 抛异常（如 executor 已 shutdown）时计数不得泄漏。"""
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    class _BoomExecutor:
        def submit(self, *a, **k):
            raise RuntimeError("cannot schedule new futures after shutdown")

    rw = _rewriter(monkeypatch, _BoomExecutor())

    assert rw._complete("prompt", "原句", tag="改写") is None
    assert MemoryQueryRewriter._inflight == 0, "submit 失败后计数必须归还"


def test_inflight_released_and_future_cancelled_on_timeout(monkeypatch):
    """超时：计数立即归还，且对未开始的 future 调 cancel（不再排队）。"""
    from concurrent.futures import TimeoutError as FuturesTimeout

    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    class _HangingFuture:
        def __init__(self):
            self.cancelled = False

        def result(self, timeout=None):
            raise FuturesTimeout()

        def cancel(self):
            self.cancelled = True
            return True

    future_holder = {}

    class _HangExecutor:
        def submit(self, *a, **k):
            future_holder["f"] = _HangingFuture()
            return future_holder["f"]

    rw = _rewriter(monkeypatch, _HangExecutor())

    assert rw._complete("prompt", "原句", tag="改写") is None
    assert MemoryQueryRewriter._inflight == 0, "超时后计数必须归还（否则永久背压）"
    assert future_holder["f"].cancelled is True, "超时必须 cancel，避免排队挤占"


def test_inflight_released_on_success(monkeypatch):
    """正常返回也归还。"""
    from internal.service.memory.query_rewriter import MemoryQueryRewriter

    class _Msg:
        content = "补全后的查询"

    class _OkFuture:
        def result(self, timeout=None):
            return _Msg()

        def cancel(self):
            return False

    class _OkExecutor:
        def submit(self, *a, **k):
            return _OkFuture()

    rw = _rewriter(monkeypatch, _OkExecutor())

    assert rw._complete("prompt", "原句", tag="改写") == "补全后的查询"
    assert MemoryQueryRewriter._inflight == 0


def test_backpressure_skips_when_limit_reached(monkeypatch):
    """达到上限快速跳过并返回 None（背压语义不变）。"""
    from internal.service.memory import query_rewriter as mod

    class _NoopExecutor:
        def submit(self, *a, **k):  # pragma: no cover - 不应被调用
            raise AssertionError("达到上限时不得再提交")

    rw = _rewriter(monkeypatch, _NoopExecutor())
    mod.MemoryQueryRewriter._inflight = mod._MAX_INFLIGHT

    assert rw._complete("prompt", "原句", tag="改写") is None
    assert mod.MemoryQueryRewriter._inflight == mod._MAX_INFLIGHT, "跳过时不得改动计数"


def test_inflight_limit_covers_concurrent_recall():
    """背压上限必须覆盖「多用户并发召回」：每轮召回会调 1-3 次改写。

    2026-11-12 实测：workers=2 的评测（每查询 2-3 次改写）就会撞旧上限 8，
    导致 followup 的指代消解被整体跳过、精度被压低下限。
    """
    from internal.service.memory import query_rewriter as mod

    assert mod._MAX_INFLIGHT >= 16, "上限过小会让并发召回退化为不做改写"
    assert mod._MAX_WORKERS >= 8, "线程数过小会让改写排队超时"
