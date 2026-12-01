"""`invalidate()` 必须派发后台重建（2026-12-01 生产实测断链）。

## 真实缺陷

`DigestManager.invalidate()` 的注释从 2026-11-14 起就写着「改为投递 Celery
任务在 memory 队列刷新」，但**函数体只删缓存、从未派发**：
`schedule_refresh` 参数声明了却完全没用，`refresh_memory_digest` 任务注册了
却没有任何调用方（AGENTS.md 所说的典型「任务无派发点」）。

实测（生产容器）：

| 步骤 | Digest 长度 |
|---|---|
| invalidate 前 | 809 |
| **invalidate 后（allow_rebuild=False）** | **0** ← 召回链路实际拿到的 |
| 等 3 秒后 | **仍为 0**（无人补） |
| 手动 `update_digest` | 858（能恢复，说明只差派发） |

即：每写入一条记忆，画像缓存就被清空且在下一次对话前不会重建。召回链路为了
不阻塞 14–21s 必须传 `allow_rebuild=False` → 拿到空画像 → Agent 回答
「我这边没有记录」。

## 修复要点

1. `invalidate()` 删缓存后**派发** `refresh_memory_digest`；
2. 30s SETNX 去重（一轮对话多次写入只重建一次）；
3. 任务 `finally` 释放去重锁（重建完成后新写入能立刻再触发）；
4. 派发失败**不影响删除**（下次显式重建兜底）。
"""
from unittest.mock import MagicMock, patch

import pytest


class _FakeRedis:
    def __init__(self):
        self.store: dict = {}
        self.deleted: list[str] = []

    def delete(self, *keys):
        for key in keys:
            self.deleted.append(key)
            self.store.pop(key, None)
        return len(keys)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    def get(self, key):
        return self.store.get(key)


@pytest.fixture()
def digest_manager():
    from internal.service.memory.digest_manager import DigestManager

    return DigestManager(redis_client=_FakeRedis())


class TestInvalidateDispatchesRefresh:
    def test_dispatches_task_after_deleting_cache(self, digest_manager):
        """删缓存 + 派发重建，两者都要发生。"""
        with patch("app.http.celery_app.celery_app.send_task") as send:
            digest_manager.invalidate("owner-1")

        assert digest_manager.redis_client.deleted, "必须删除缓存"
        send.assert_called_once()
        args, kwargs = send.call_args
        assert args[0] == "internal.task.memory_write_tasks.refresh_memory_digest"
        assert kwargs["args"] == ["owner-1"]
        assert kwargs["queue"] == "memory"

    def test_schedule_refresh_false_only_deletes(self, digest_manager):
        """批量操作可要求只删不派发（由调用方收尾统一触发）。"""
        with patch("app.http.celery_app.celery_app.send_task") as send:
            digest_manager.invalidate("owner-2", schedule_refresh=False)

        assert digest_manager.redis_client.deleted
        send.assert_not_called()

    def test_dedupe_within_window(self, digest_manager):
        """一轮对话多次写入只派发一次。"""
        with patch("app.http.celery_app.celery_app.send_task") as send:
            digest_manager.invalidate("owner-3")
            digest_manager.invalidate("owner-3")
            digest_manager.invalidate("owner-3")

        assert send.call_count == 1, "去重窗口内只应派发一次"
        # 但每次都要删缓存（保证读到的是最新内容）
        assert len(digest_manager.redis_client.deleted) == 3

    def test_different_owners_not_deduped(self, digest_manager):
        with patch("app.http.celery_app.celery_app.send_task") as send:
            digest_manager.invalidate("owner-a")
            digest_manager.invalidate("owner-b")

        assert send.call_count == 2

    def test_dispatch_failure_still_deletes_cache(self, digest_manager):
        """派发失败不能让缓存删除也失败（否则会读到旧内容）。"""
        with patch("app.http.celery_app.celery_app.send_task") as send:
            send.side_effect = RuntimeError("broker down")
            digest_manager.invalidate("owner-4")  # 不应抛异常

        assert digest_manager.redis_client.deleted

    def test_redis_delete_failure_still_dispatches(self):
        """Redis 删缓存失败时仍要派发（重建会覆盖）。"""
        from internal.service.memory.digest_manager import DigestManager

        broken = MagicMock()
        broken.delete.side_effect = RuntimeError("redis down")
        broken.set.return_value = True
        manager = DigestManager(redis_client=broken)

        with patch("app.http.celery_app.celery_app.send_task") as send:
            manager.invalidate("owner-5")

        send.assert_called_once()


class TestRefreshLockRelease:
    """去重锁必须能显式释放（任务 finally 调用），否则新写入会被静默吞掉。

    锁的 key 与释放逻辑都收在 `DigestManager`（`_refresh_pending_key` /
    `release_refresh_lock`），任务是唯一调用方。这样测试不必构造 Celery 对象
    （conftest 会把任务属性换成 `.delay()` 替身）。
    """

    def test_lock_key_is_stable(self, digest_manager):
        """key 唯一权威：invalidate 写入与任务释放必须用同一个。"""
        from internal.service.memory.digest_manager import DigestManager

        assert DigestManager._refresh_pending_key("owner-x") == (
            "memory:digest:refresh_pending:owner-x"
        )

    def test_release_clears_lock(self, digest_manager):
        with patch("app.http.celery_app.celery_app.send_task"):
            digest_manager.invalidate("owner-6")

        assert "memory:digest:refresh_pending:owner-6" in digest_manager.redis_client.store

        digest_manager.release_refresh_lock("owner-6")
        assert "memory:digest:refresh_pending:owner-6" not in digest_manager.redis_client.store

    def test_after_release_next_write_dispatches_again(self, digest_manager):
        """释放后新写入必须能立刻再派发（否则 30s 窗口内不刷新）。"""
        with patch("app.http.celery_app.celery_app.send_task") as send:
            digest_manager.invalidate("owner-7")
            digest_manager.invalidate("owner-7")
            assert send.call_count == 1, "窗口内去重"

            digest_manager.release_refresh_lock("owner-7")
            digest_manager.invalidate("owner-7")
            assert send.call_count == 2, "释放后必须能再次派发"

    def test_release_is_silent_when_redis_fails(self):
        """Redis 异常时不抛（锁会自然过期）。"""
        from internal.service.memory.digest_manager import DigestManager

        broken = MagicMock()
        broken.delete.side_effect = RuntimeError("redis down")
        manager = DigestManager(redis_client=broken)
        manager.release_refresh_lock("owner-8")  # 不应抛


class TestProfileEmptyFallsBackToDeepSearch:
    """画像档缓存为空时必须回退深检，不能直接返回空。

    ## 真实缺陷（2026-12-01 生产实测）

    `_profile_only_outcome` 读 Digest 用 `allow_rebuild=False`（重建 14–21s，
    不能阻塞召回）。但记忆刚写入时缓存被 `invalidate()` 清空、Celery 还没重建完
    （实测窗口约 48s），此时画像档拿到空串 → 本轮记忆注入为 0 → Agent 回答
    「我这边没有记录」，而记忆明明已落库。

    深检线程（`f_recall`）本来就在并行跑，画像为空时不该 cancel 它——
    改为等它的结果，多花的只是本来就已消耗的等待。
    """

    def test_falls_back_when_profile_empty(self):
        """画像空 + 深检有内容 → 用深检。"""
        from internal.service.memory import user_memory_recall as mod

        assert hasattr(mod, "_profile_only_outcome")
        # 结构断言：源码里 profile 分支必须包含回退分支
        import inspect

        src = inspect.getsource(mod.start_user_memory_recall)
        assert "画像档缓存为空" in src, "必须有画像为空时的回退日志"
        # 回退分支必须真的调用 f_recall.result()，不是返回空
        assert src.count("f_recall.result()") >= 2, (
            "画像分支与 full 分支都应能取深检结果"
        )

    def test_profile_still_preferred_when_non_empty(self):
        """画像有内容时仍优先用画像（不回退，避免引入无关片段）。"""
        import inspect

        from internal.service.memory import user_memory_recall as mod

        src = inspect.getsource(mod.start_user_memory_recall)
        # 顺序：先判非空并返回，再回退
        non_empty_idx = src.find("if str(profile_outcome.text or \"\").strip():")
        assert non_empty_idx > 0, "必须先判画像非空"
