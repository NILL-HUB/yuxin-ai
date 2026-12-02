"""记忆写入/派发观测（`write_stats`），供 `/memory/health` 与管理端排查。

## 为什么需要（2026-12-02 排障经历）

排查「并发 10 条对话只写入 5 条」时，整条链路**零可观测数据**：
派发只有 `logger.info`（被 root WARNING 过滤）、任务执行无记录、写入结果只能
事后查 DB。结果在「Celery 丢单」「代码没部署」两个错误假设上各耗一轮。

本模块记录带 query/会话的结构化事件流，能回答「哪一轮丢了、什么原因」。
"""
from unittest.mock import MagicMock, patch

import pytest


class _FakeRedis:
    def __init__(self):
        self.lists: dict[str, list] = {}
        self.hashes: dict[str, dict] = {}
        self.expires: dict[str, int] = {}

    def pipeline(self):
        return _FakePipe(self)

    def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        return items[start: end + 1 if end >= 0 else None]

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))


class _FakePipe:
    def __init__(self, redis):
        self.r = redis
        self.ops = []

    def lpush(self, key, value):
        self.ops.append(("lpush", key, value))
        return self

    def ltrim(self, key, start, end):
        self.ops.append(("ltrim", key, start, end))
        return self

    def hincrby(self, key, field, amount):
        self.ops.append(("hincrby", key, field, amount))
        return self

    def expire(self, key, ttl):
        self.ops.append(("expire", key, ttl))
        return self

    def execute(self):
        for op in self.ops:
            if op[0] == "lpush":
                self.r.lists.setdefault(op[1], []).insert(0, op[2])
            elif op[0] == "ltrim":
                self.r.lists[op[1]] = self.r.lists.get(op[1], [])[: op[3] + 1]
            elif op[0] == "hincrby":
                h = self.r.hashes.setdefault(op[1], {})
                h[op[2]] = int(h.get(op[2], 0)) + op[3]
            elif op[0] == "expire":
                self.r.expires[op[1]] = op[2]
        self.ops.clear()
        return []


@pytest.fixture()
def fake_redis():
    fake = _FakeRedis()
    with patch(
        "internal.extension.redis_extension.redis_client", fake, create=True
    ):
        yield fake


class TestRecordEvent:
    def test_records_event_and_counter(self, fake_redis):
        from internal.service.memory import write_stats

        write_stats.record_event(
            "dispatch", outcome="dispatched", query="我姓孙", conversation_id="conv-abc12345"
        )
        snap = write_stats.snapshot()
        assert snap["counters"].get("dispatch:dispatched") == 1
        assert snap["recent"], "应能读到事件流"
        ev = snap["recent"][0]
        assert ev["query"] == "我姓孙"
        assert ev["conv"] == "conv-abc", "会话 id 截断到 8 位"

    def test_truncates_long_query(self, fake_redis):
        from internal.service.memory import write_stats

        write_stats.record_event("dispatch", outcome="dispatched", query="字" * 100)
        ev = write_stats.snapshot()["recent"][0]
        assert len(ev["query"]) == 24

    def test_never_raises_on_redis_failure(self):
        from internal.service.memory import write_stats

        with patch(
            "internal.extension.redis_extension.redis_client",
            MagicMock(side_effect=RuntimeError("down")),
            create=True,
        ):
            write_stats.record_event("dispatch", outcome="dispatched")  # 不应抛


class TestDeliveryHealth:
    def test_healthy_when_dispatched_matches_executed(self, fake_redis):
        from internal.service.memory import write_stats

        for _ in range(6):
            write_stats.record_event("dispatch", outcome="dispatched")
        for _ in range(6):
            write_stats.record_event("execute", outcome="written")

        health = write_stats.delivery_health()
        assert health["status"] == "healthy"
        assert health["pending"] == 0

    def test_degraded_on_dispatch_failure(self, fake_redis):
        from internal.service.memory import write_stats

        write_stats.record_event("dispatch", outcome="dispatched")
        write_stats.record_event("dispatch", outcome="dispatch_failed")

        health = write_stats.delivery_health()
        assert health["status"] == "degraded"

    def test_degraded_when_pending_exceeds_20pct(self, fake_redis):
        """派发 10、执行 5 → pending 50% > 20% → degraded（可能丢单）。"""
        from internal.service.memory import write_stats

        for _ in range(10):
            write_stats.record_event("dispatch", outcome="dispatched")
        for _ in range(5):
            write_stats.record_event("execute", outcome="written")

        health = write_stats.delivery_health()
        assert health["status"] == "degraded"
        assert health["pending"] == 5

    def test_unknown_when_no_events(self, fake_redis):
        from internal.service.memory import write_stats

        assert write_stats.delivery_health()["status"] == "unknown"

    def test_skip_counts_as_handled(self, fake_redis):
        """主动跳过（agent_curated 等）不算 pending——它是**已处理**的事实。"""
        from internal.service.memory import write_stats

        write_stats.record_event("dispatch", outcome="dispatched")
        write_stats.record_event("skip", outcome="agent_curated")

        health = write_stats.delivery_health()
        assert health["skipped"] == 1
        assert health["pending"] == 0


class TestWiring:
    """埋点必须真的接在派发/写入路径上。"""

    def test_dispatcher_records(self):
        import inspect

        from internal.service.memory import memory_write_dispatcher as mod

        src = inspect.getsource(mod)
        assert "_record_stat(" in src
        assert '"dispatch"' in src and '"dispatched"' in src

    def test_write_service_records_diary_and_written(self):
        import inspect

        from internal.service.memory import memory_write_service as mod

        src = inspect.getsource(mod)
        assert 'outcome="diary"' in src
        assert 'outcome="written"' in src
        assert 'outcome="agent_curated"' in src

    def test_health_endpoint_exposes_write(self):
        import inspect

        from app.http import user_routes_9 as mod

        src = inspect.getsource(mod)
        assert '"write": write_health' in src
        assert '"write_events": write_events' in src


class TestNoOutOfScopeVariables:
    """观测埋点不得引用作用域外变量（2026-12-02 实际踩过）。

    ## 缺陷

    `write_from_conversation` 的 agent_curated 跳过分支里，首版写了
    `event.metadata`——但 **`event` 在该方法末尾才构造**，此处不存在。
    `NameError` 被外层 `try/except Exception` 吞掉 → 整个跳过逻辑失效、
    方法恒返回 `None`（`test_agent_curated_skip` 抓到）。

    这类「埋点写错 → 被 except 静默吞 → 主逻辑失效」的模式极隐蔽：
    日志里只有一行 debug，测试若不覆盖该分支完全发现不了。
    """

    def test_skip_branch_uses_query_not_event(self):
        import inspect

        from internal.service.memory import memory_write_service as mod

        import ast

        tree = ast.parse(inspect.getsource(mod))
        # 只检查**代码**，不看注释/docstring（注释里说明历史 bug 是允许的）
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (
                isinstance(func, ast.Attribute) and func.attr == "record_event"
            ):
                continue
            dumped = ast.dump(node)
            if "agent_curated" not in dumped:
                continue
            assert "event" not in dumped.replace("record_event", ""), (
                "agent_curated 分支没有 event 变量（在方法末尾才构造），"
                "误用会被外层 except 吞掉导致跳过逻辑失效"
            )
            return
        raise AssertionError("未找到 agent_curated 的 record_event 调用")

    def test_all_record_event_calls_use_available_names(self):
        """所有 `record_event` 调用的参数名必须在对应作用域可用。"""
        import ast
        import inspect

        from internal.service.memory import memory_write_service as mod

        tree = ast.parse(inspect.getsource(mod))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "record_event"):
                continue
            for kw in node.keywords or []:
                if kw.arg in ("query", "conversation_id", "detail"):
                    # 值为 Name/Attribute 链时，最内层名字必须是本作用域已知的
                    innermost = kw.value
                    while isinstance(innermost, ast.Attribute):
                        innermost = innermost.value
                    if isinstance(innermost, ast.Name):
                        assert innermost.id in {
                            "event", "query", "conversation_id", "payload", "decision",
                            "result", "str", "self",
                        }, f"record_event 的 {kw.arg} 引用了未知变量 {innermost.id}"
