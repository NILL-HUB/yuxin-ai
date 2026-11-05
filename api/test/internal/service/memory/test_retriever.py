"""B3 MemoryRetriever 单元测试。"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from internal.model.memory_models import RetrievalOptions
from internal.service.memory.recall_policy import MemoryRecallPolicy
from internal.service.memory.retriever import MemoryRetriever


class TestMemoryRetriever:
    def test_tkg_recall_normalizes_bm25_and_parses_iso_timestamp(self):
        """BM25 原始分需归一化；Neo4j 的 ISO 字符串时间要能参与衰减。"""
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        driver = _RecordingDriver(records=[
            {"node_id": "a", "content": "更相关", "summary": "", "created_at": old, "score": 9.4},
            {"node_id": "b", "content": "较弱", "summary": "", "created_at": old, "score": 4.7},
        ])
        retriever = MemoryRetriever(neo4j_driver=driver, db=None)

        results = retriever._tkg_recall("新闻", str(uuid4()), 10)

        assert [round(r.score, 4) for r in results] == [1.0, 0.5]
        assert all(isinstance(r.timestamp, datetime) for r in results)

    def test_time_decay_accepts_iso_string(self):
        retriever = MemoryRetriever(neo4j_driver=None, db=None)
        old = (datetime.now(timezone.utc) - timedelta(hours=168)).isoformat()

        decay = retriever._time_decay(old)

        # 与层级扫描同一曲线：λ=0.05，7 天 → exp(-0.35)≈0.70
        assert 0.65 < decay < 0.75

    def test_external_info_queries_restrict_memory_to_profile(self):
        # 外部资讯仍可用画像偏好，但不用 episode/diary；回忆过去则放开全视图。
        assert MemoryRecallPolicy.build("搜新闻并汇报三条").profile_only is True
        assert MemoryRecallPolicy.build("帮我查一下今天有什么 AI 新闻").profile_only is True
        assert MemoryRecallPolicy.build("上海周末天气怎么样").profile_only is True
        assert MemoryRecallPolicy.build("我的新闻偏好").profile_only is True
        assert MemoryRecallPolicy.build("我最近在做什么视频？").profile_only is False
        assert MemoryRecallPolicy.build("我写周报有什么偏好？").profile_only is False
        assert MemoryRecallPolicy.build("我上次让你查的新闻").profile_only is False
    def test_retrieve_should_return_empty_without_dependencies(self):
        """无 Neo4j 和数据库时应降级返回空列表。"""
        retriever = MemoryRetriever(neo4j_driver=None, db=None)
        result = retriever.retrieve("测试查询", str(uuid4()))

        assert isinstance(result, list)
        # 无依赖时应返回空或降级结果，不抛异常

    def test_retrieve_should_accept_empty_query(self):
        """空查询应降级处理。"""
        retriever = MemoryRetriever(neo4j_driver=None, db=None)
        result = retriever.retrieve("", str(uuid4()))

        assert isinstance(result, list)

    def test_retrieve_should_respect_top_k_option(self):
        """应支持 RetrievalOptions 的 top_k 参数。"""
        retriever = MemoryRetriever(neo4j_driver=None, db=None)
        options = RetrievalOptions(top_k=5)
        result = retriever.retrieve("测试", str(uuid4()), options)

        assert isinstance(result, list)
        assert len(result) <= 5

    def test_retrieve_should_fallback_to_system2_without_digest_manager(self):
        """无 DigestManager 时应走 System 2 深度路径（降级为空）。"""
        retriever = MemoryRetriever(neo4j_driver=None, db=None, digest_manager=None)
        result = retriever.retrieve("任意查询", str(uuid4()))

        assert isinstance(result, list)


class _RecordingCypherResult:
    def __init__(self, record=None, records=None):
        self._record = record
        self._records = list(records or [])

    def single(self):
        return self._record

    def __iter__(self):
        return iter(self._records)


class _RecordingSession:
    def __init__(self, result):
        self._result = result
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher, parameters=None, **binds):
        params = dict(parameters or {})
        params.update(binds)
        self.calls.append((cypher, params))
        return self._result


class _RecordingDriver:
    def __init__(self, result=None, records=None):
        self._result = _RecordingCypherResult(record=result, records=records)
        self.session_obj = None

    def session(self):
        self.session_obj = _RecordingSession(self._result)
        return self.session_obj


class TestGetNodeDataOwnerScope:
    """缺口一（ADMIN-P3c-4）：节点详情查询按主体谓词约束。"""

    def test_get_node_data_omits_owner_without_owner_key(self):
        retriever = MemoryRetriever(neo4j_driver=_RecordingDriver(records=[{
            "content": "x", "summary": "", "created_at": None, "user_id": None,
        }]), db=None)
        retriever._get_node_data(str(uuid4()))

        cypher, params = retriever._driver.session_obj.calls[0]
        assert "WHERE true" in cypher
        assert "$user_id" not in cypher
        assert "user_id" not in params

    def test_get_node_data_binds_user_owner(self):
        retriever = MemoryRetriever(neo4j_driver=_RecordingDriver(records=[{
            "content": "x", "summary": "", "created_at": None, "user_id": None,
        }]), db=None)
        uid = str(uuid4())
        retriever._get_node_data(str(uuid4()), owner_key=uid)

        cypher, params = retriever._driver.session_obj.calls[0]
        assert "n.user_id = $user_id" in cypher
        assert params["user_id"] == uid

    def test_get_node_data_binds_admin_owner(self):
        retriever = MemoryRetriever(neo4j_driver=_RecordingDriver(records=[{
            "content": "x", "summary": "", "created_at": None, "user_id": None,
        }]), db=None)
        admin_id = str(uuid4())
        retriever._get_node_data(str(uuid4()), owner_key=f"admin:{admin_id}")

        cypher, params = retriever._driver.session_obj.calls[0]
        assert "n.admin_user_id = $admin_user_id" in cypher
        assert params["admin_user_id"] == admin_id
        assert params["agent_id"] == "__admin_level__"


class TestGraphSpreadOwnerScope:
    """缺口一（ADMIN-P3c-4）：图扩展把 owner_key 透传给 SpreadActivation。"""

    def test_graph_spread_passes_owner_to_activate(self, monkeypatch):
        from internal.service.memory.spread_activation import SpreadActivation

        captured = {}

        def _fake_activate(self, start_nodes, top_k=20, owner_key=""):
            captured["owner_key"] = owner_key
            captured["start_nodes"] = start_nodes
            return []

        monkeypatch.setattr(SpreadActivation, "activate", _fake_activate)
        retriever = MemoryRetriever(neo4j_driver=None, db=None)
        uid = str(uuid4())

        retriever._graph_spread(["n1", "n2"], top_k=10, owner_key=uid)

        assert captured["owner_key"] == uid
        assert captured["start_nodes"] == ["n1", "n2"]


def test_attention_boost_from_salience_score():
    from internal.service.memory.retriever import MemoryRetriever

    assert MemoryRetriever._attention_boost({"salience_score": 0.0}) == 1.0
    assert MemoryRetriever._attention_boost({"salience_score": 1.0}) == 1.15
    # 缺失/非法/越界都收敛到合法区间
    assert MemoryRetriever._attention_boost({}) == 1.0
    assert MemoryRetriever._attention_boost({"salience_score": "bad"}) == 1.0
    assert MemoryRetriever._attention_boost({"salience_score": 2.0}) == 1.15
