"""记忆系统补全（2026-10-21）回归测试。

覆盖五处断链：
1. 画像持续同步（Digest 重建时始终 sync，不再"有画像就冻结"）
2. profile_promote_min_episodes 阈值消费
3. Agent curated 记忆进入画像（显式类别映射）
4. 检索命中回写访问反馈
5. 日记聚合提炼为长期 Episode
"""

from types import SimpleNamespace
from uuid import uuid4

from internal.service.memory.digest_manager import DigestManager
from internal.service.memory.ledger_writer import resolve_curated_explicit_category
from internal.service.memory.profile_graph import ProfileGraphService
from internal.service.memory.retriever import MemoryRetriever


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key] = value

    def delete(self, key):
        self.store.pop(key, None)


# =========================================================
# T1 画像持续同步
# =========================================================

class TestProfileAlwaysSync:
    def test_fetch_profile_should_sync_even_when_stored_profile_exists(self, monkeypatch):
        """存量画像非空时也必须先 sync，否则新陈述永远进不了画像。"""
        import internal.service.memory.profile_graph as profile_graph_mod

        synced = []

        class _FakeProfileService:
            def __init__(self, neo4j_driver=None):
                pass

            def get_profile_text(self, owner_key):
                return "已有画像"

            def sync_from_explicit_episodes(self, owner_key):
                synced.append(owner_key)
                return {"traits": 1, "preferences": 0}

        monkeypatch.setattr(profile_graph_mod, "ProfileGraphService", _FakeProfileService)
        manager = DigestManager(redis_client=_FakeRedis())

        text = manager._fetch_profile("user-1")

        assert synced == ["user-1"]
        assert text == "已有画像"

    def test_fetch_profile_should_still_degrade_when_sync_fails(self, monkeypatch):
        """同步异常时应回退到显式记忆渲染，不抛错。"""
        import internal.service.memory.profile_graph as profile_graph_mod

        class _BrokenProfileService:
            def __init__(self, neo4j_driver=None):
                pass

            def get_profile_text(self, owner_key):
                raise RuntimeError("neo4j down")

            def sync_from_explicit_episodes(self, owner_key):
                raise RuntimeError("neo4j down")

        monkeypatch.setattr(profile_graph_mod, "ProfileGraphService", _BrokenProfileService)
        manager = DigestManager(redis_client=_FakeRedis())
        manager._fetch_explicit_memories = lambda owner_key: ""
        manager._fetch_entity_profile = lambda owner_key: ""

        assert manager._fetch_profile("user-1") == "暂无用户画像数据"


# =========================================================
# T2 画像晋升阈值
# =========================================================

class _Result:
    def __init__(self, rows):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def single(self):
        return self._rows[0] if self._rows else None

    def consume(self):
        return None


class _RecordingSession:
    def __init__(self, records):
        self.records = records
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher, parameters=None, **binds):
        params = dict(parameters or {})
        params.update(binds)
        self.calls.append((cypher, params))
        if "RETURN e.explicit_category AS category" in cypher:
            return _Result(self.records)
        return _Result([])


class _FakeDriver:
    def __init__(self, session):
        self._session = session

    def session(self):
        return self._session


def _episode(category="preference", polarity="positive", content="喜欢简洁", node_id="e1"):
    return {
        "category": category,
        "polarity": polarity,
        "content": content,
        "summary": content,
        "node_id": node_id,
        "id": node_id,
    }


class TestProfilePromoteThreshold:
    @staticmethod
    def _profile_upserts(session):
        return [
            call for call in session.calls
            if "MERGE (n:Trait" in call[0] or "MERGE (n:Preference" in call[0]
        ]

    def test_single_statement_should_be_candidate(self):
        """单条陈述写为 candidate 画像（照常渲染），不是丢弃。"""
        session = _RecordingSession([_episode()])
        service = ProfileGraphService(neo4j_driver=_FakeDriver(session))

        service.sync_from_explicit_episodes(str(uuid4()))

        upserts = self._profile_upserts(session)
        assert len(upserts) == 1
        assert upserts[0][1]["episode_count"] == 1
        assert upserts[0][1]["promotion_state"] == "candidate"

    def test_repeated_statement_should_promote(self):
        """同一偏好被陈述达到阈值后晋升。"""
        session = _RecordingSession([_episode(node_id="e1"), _episode(node_id="e2")])
        service = ProfileGraphService(neo4j_driver=_FakeDriver(session))

        service.sync_from_explicit_episodes(str(uuid4()))

        upserts = self._profile_upserts(session)
        assert len(upserts) == 1
        assert upserts[0][1]["episode_count"] == 2
        assert upserts[0][1]["promotion_state"] == "promoted"


# =========================================================
# T3 curated 记忆进画像
# =========================================================

class TestCuratedExplicitCategory:
    def test_memory_type_should_map_to_explicit_category(self):
        assert resolve_curated_explicit_category("preference") == "preference"
        assert resolve_curated_explicit_category("habit") == "habit"
        assert resolve_curated_explicit_category("goal") == "goal"

    def test_episode_type_should_not_be_profile_evidence(self):
        """普通 episode 不得伪装成显式陈述，避免污染画像。"""
        assert resolve_curated_explicit_category("episode") is None
        assert resolve_curated_explicit_category(None) is None

    def test_metadata_should_override_memory_type(self):
        assert (
            resolve_curated_explicit_category("episode", {"explicit_category": "identity"})
            == "identity"
        )


# =========================================================
# T4 访问反馈
# =========================================================

class TestAccessFeedback:
    def test_retrieve_should_touch_final_results(self, monkeypatch):
        import internal.service.memory.retriever as retriever_mod

        touched = []

        def _fake_touch(driver, owner_key, node_ids):
            touched.append((owner_key, list(node_ids)))
            return len(node_ids)

        monkeypatch.setattr(retriever_mod, "touch_memory_access", _fake_touch)
        retriever = MemoryRetriever()
        monkeypatch.setattr(retriever, "_get_driver", lambda: object())
        monkeypatch.setattr(
            retriever,
            "_system2_deep_search",
            lambda query, owner_key, options: [
                SimpleNamespace(memory_id="m1", content="a", score=1.0, source="tkg"),
                SimpleNamespace(memory_id="m2", content="b", score=0.9, source="vector"),
            ],
        )
        monkeypatch.setattr(retriever, "_system1_fast_path", lambda q, o: None)

        results = retriever.retrieve("query", "user-1")

        assert len(results) == 2
        assert touched == [("user-1", ["m1", "m2"])]

    def test_touch_failure_should_not_break_retrieval(self, monkeypatch):
        import internal.service.memory.retriever as retriever_mod

        def _broken_touch(*args, **kwargs):
            raise RuntimeError("neo4j down")

        monkeypatch.setattr(retriever_mod, "touch_memory_access", _broken_touch)
        retriever = MemoryRetriever()
        monkeypatch.setattr(retriever, "_get_driver", lambda: object())
        monkeypatch.setattr(
            retriever,
            "_system2_deep_search",
            lambda query, owner_key, options: [
                SimpleNamespace(memory_id="m1", content="a", score=1.0, source="tkg"),
            ],
        )
        monkeypatch.setattr(retriever, "_system1_fast_path", lambda q, o: None)

        results = retriever.retrieve("query", "user-1")
        assert len(results) == 1


# =========================================================
# T5 日记反哺
# =========================================================

class TestDiaryDigest:
    def _engine(self, monkeypatch):
        from internal.service.memory.consolidation_engine import ConsolidationEngine

        return ConsolidationEngine(neo4j_driver=object())

    def test_should_write_diary_digest_and_mark_processed(self, monkeypatch):
        engine = self._engine(monkeypatch)
        entries = [
            {"node_id": "d1", "content": "用户：我想每周发三条视频"},
            {"node_id": "d2", "content": "用户：以后都用横屏"},
        ]
        monkeypatch.setattr(engine, "_query_unprocessed_diary", lambda driver, owner: entries)
        monkeypatch.setattr(engine, "_distill_diary", lambda es: "用户计划每周发布三条横屏短视频")
        written = []
        monkeypatch.setattr(
            engine,
            "_write_diary_digest",
            lambda owner, digest, es, **kw: written.append((owner, digest, kw)) or "digest-node",
        )
        marked = []
        monkeypatch.setattr(
            engine,
            "_mark_diary_processed",
            lambda driver, owner, ids: marked.extend(ids) or len(ids),
        )

        report = engine._phase_diary_digest("owner-1")

        assert report["diary_scanned"] == 2
        assert report["digests_written"] == 1
        # 只标记 raw 源日记；摘要写 digest_kind='daily'，不会被 raw 查询再次选中
        assert marked == ["d1", "d2"]
        assert written[0][0] == "owner-1"
        assert written[0][1] == "用户计划每周发布三条横屏短视频"
        assert written[0][2]["digest_kind"] == "daily"

    def test_write_diary_digest_uses_diary_path(self, monkeypatch):
        """日记摘要必须写 Diary 层，不能再写长期 Episode。"""
        import app.http.app as app_module
        from internal.model.memory_models import EventSource

        engine = self._engine(monkeypatch)
        captured: dict = {}

        class _FakeWriter:
            def write_diary_path(self, *, event, content, owner_key=None, **kwargs):
                captured["event"] = event
                captured["content"] = content
                captured["owner_key"] = owner_key
                captured["kwargs"] = kwargs
                return {"diary_node_id": "diary-node", "memory_id": "m"}

        class _FakeInjector:
            def get(self, cls):
                return _FakeWriter()

        monkeypatch.setattr(app_module, "injector", _FakeInjector())

        node_id = engine._write_diary_digest(str(uuid4()), "日记摘要", [{"node_id": "d1"}])

        assert node_id == "diary-node"
        assert captured["content"] == "日记摘要"
        assert captured["event"].source == EventSource.SYSTEM_OBSERVATION
        assert captured["kwargs"]["digest_kind"] == "daily"

    def test_should_skip_llm_when_no_diary(self, monkeypatch):
        engine = self._engine(monkeypatch)
        monkeypatch.setattr(engine, "_query_unprocessed_diary", lambda driver, owner: [])
        called = []
        monkeypatch.setattr(engine, "_distill_diary", lambda es: called.append(1) or "")

        report = engine._phase_diary_digest("owner-1")

        assert called == []
        assert report == {
            "count": 0,
            "diary_scanned": 0,
            "digests_written": 0,
            "days": 0,
        }

    def test_should_mark_processed_even_without_digest(self, monkeypatch):
        engine = self._engine(monkeypatch)
        entries = [{"node_id": "d1", "content": "用户：谢谢"}]
        monkeypatch.setattr(engine, "_query_unprocessed_diary", lambda driver, owner: entries)
        monkeypatch.setattr(engine, "_distill_diary", lambda es: "")
        marked = []
        monkeypatch.setattr(
            engine,
            "_mark_diary_processed",
            lambda driver, owner, ids: marked.extend(ids) or len(ids),
        )
        wrote = []
        monkeypatch.setattr(
            engine,
            "_write_diary_digest",
            lambda *a, **k: wrote.append(1) or None,
        )

        report = engine._phase_diary_digest("owner-1")

        assert report["digests_written"] == 0
        assert marked == ["d1"]
        assert wrote == []


# =========================================================
# T7 行为反哺（行为 → 偏好）
# =========================================================

class TestBehaviorDigest:
    @staticmethod
    def _engine():
        from internal.service.memory.consolidation_engine import ConsolidationEngine

        return ConsolidationEngine(neo4j_driver=object())

    def test_should_skip_when_no_signals(self, monkeypatch):
        engine = self._engine()
        import internal.service.memory.behavior_signal_collector as collector_mod

        monkeypatch.setattr(
            collector_mod.BehaviorSignalCollector, "collect", lambda self, aid: None
        )
        called = []
        monkeypatch.setattr(engine, "_distill_behavior", lambda s: called.append(1) or [])

        result = engine._phase_behavior_digest(str(uuid4()))

        assert result == {"count": 0, "behaviors_written": 0}
        assert called == []

    def test_should_write_and_dedupe(self, monkeypatch):
        engine = self._engine()
        import internal.service.memory.behavior_signal_collector as collector_mod

        signals = {"total_signals": 20, "tools": [], "approvals": {}, "task_runs": {}}
        monkeypatch.setattr(
            collector_mod.BehaviorSignalCollector, "collect", lambda self, aid: signals
        )
        monkeypatch.setattr(
            engine,
            "_distill_behavior",
            lambda s: [
                {"memory_type": "preference", "points": "习惯用代码执行处理表格"},
                {"memory_type": "aversion", "points": "不接受高风险系统操作"},
            ],
        )
        monkeypatch.setattr(
            engine,
            "_behavior_already_written",
            lambda aid, content: content == "不接受高风险系统操作",
        )
        written = []
        monkeypatch.setattr(
            engine,
            "_write_behavior_memory",
            lambda owner, content, mtype: written.append((content, mtype)) or True,
        )

        result = engine._phase_behavior_digest(str(uuid4()))

        assert result == {"count": 20, "behaviors_written": 1}
        assert written == [("习惯用代码执行处理表格", "preference")]

    def test_admin_subject_should_skip_behaviors(self):
        engine = self._engine()

        result = engine._phase_behavior_digest("admin:" + str(uuid4()))

        assert result == {"count": 0, "behaviors_written": 0}


# =========================================================
# 巩固：边权重为 null 时不得丢边（历史缺陷）
# =========================================================

class TestEdgeNullTolerance:
    def test_query_user_edges_tolerates_null_fields(self):
        from internal.service.memory.consolidation_engine import ConsolidationEngine

        class _Result:
            def __iter__(self):
                return iter(
                    [
                        {
                            "edge_id": str(uuid4()),
                            "source_id": str(uuid4()),
                            "target_id": str(uuid4()),
                            "relation_type": None,
                            "weight": None,
                            "created_at": None,
                            "last_accessed_at": None,
                            "access_count": None,
                            "cooccurrence_count": None,
                        }
                    ]
                )

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def run(self, *args, **kwargs):
                return _Result()

        class _Driver:
            def session(self):
                return _Session()

        engine = ConsolidationEngine(neo4j_driver=_Driver())
        edges = engine._query_user_edges(_Driver(), "ce9a8cd1-3481-42a0-b808-91cd7de3d474")

        assert len(edges) == 1
        assert edges[0].weight == 1.0
        assert edges[0].relation_type == "RELATED"
        assert edges[0].access_count == 0
