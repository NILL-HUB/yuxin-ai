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


class TestProfileDoesNotFallBackToDeepSearch:
    """画像档为空时**不回退深检**——那是 profile 档的核心语义。

    ## 为什么不能回退（2026-11-15 用户明确要求）

    profile 档的语义是「只注入画像，不做多通道检索」：
    「帮我写个快速排序」若跑完整检索，会召回一堆无关历史片段，正文却用不上。

    2026-12-01 排查缓存真空时曾试过「画像空就等深检」，但那会破坏这条语义
    （既有测试 `test_profile_without_digest_injects_empty` 立刻失败）。
    正确做法是在**写入侧**解决：`invalidate()` 派发异步重建，让缓存真空窗口
    从无限期缩短到秒级（见 `TestInvalidateDispatchesRefresh`）。
    """

    def test_profile_empty_returns_empty_not_deep(self):
        import inspect

        from internal.service.memory import user_memory_recall as mod

        src = inspect.getsource(mod.start_user_memory_recall)
        # profile 分支里不得出现 f_recall.result()（那会跑深检）
        profile_start = src.index("if need.need == NEED_PROFILE:")
        profile_end = src.index("box[\"outcome\"] = _with_source_trace(", profile_start)
        profile_block = src[profile_start:profile_end]
        assert "f_recall.result()" not in profile_block, (
            "profile 档不得回退深检——破坏「只注入画像」语义"
        )

    def test_profile_cancels_deep_search(self):
        """profile 档必须取消并行深检，避免浪费查询。"""
        import inspect

        from internal.service.memory import user_memory_recall as mod

        src = inspect.getsource(mod.start_user_memory_recall)
        assert "f_recall.cancel()" in src
