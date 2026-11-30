"""B4 SpreadActivation 单元测试。"""

from uuid import uuid4

import pytest

from internal.service.memory.spread_activation import SpreadActivation


class TestSpreadActivation:
    def test_activate_should_degrade_to_empty_without_driver(self):
        """无 Neo4j 驱动时应降级返回空列表。"""
        spread = SpreadActivation(neo4j_driver=None)
        result = spread.activate([str(uuid4())], top_k=20)

        assert isinstance(result, list)
        assert result == []

    def test_activate_should_accept_empty_seed_list(self):
        """空种子列表应返回空结果。"""
        spread = SpreadActivation(neo4j_driver=None)
        result = spread.activate([], top_k=20)

        assert result == []

    def test_activate_should_clamp_top_k(self):
        """top_k 超大不应抛异常。"""
        spread = SpreadActivation(neo4j_driver=None)
        # 不应抛异常
        result = spread.activate([str(uuid4())], top_k=10000)
        assert isinstance(result, list)


class TestSpreadActivationOwnerScope:
    """缺口一（ADMIN-P3c-4）：图扩展按主体谓词约束。

    用户态不传 owner_key 时与历史逐字节等价；传 owner_key 时 Cypher 含主体谓词。
    """

    class _Session:
        def __init__(self, spread):
            self._spread = spread
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def run(self, cypher, parameters=None, **binds):
            params = dict(parameters or {})
            params.update(binds)
            self.calls.append((cypher, params))
            return iter([])

    class _Driver:
        def __init__(self, session):
            self._session = session

        def session(self):
            return self._session

    def test_cypher_multi_hop_omits_owner_predicate_without_owner(self):
        """不传 owner_key 时 Cypher 无主体谓词（与历史一致）。"""
        spread = SpreadActivation(neo4j_driver=None)
        session = self._Session(spread)
        spread._cypher_multi_hop(self._Driver(session), [str(uuid4())], 5)

        assert session.calls
        cypher, params = session.calls[0]
        assert "user_id" not in cypher
        assert "admin_user_id" not in cypher

    def test_cypher_multi_hop_binds_owner_predicate_with_owner(self):
        """传 owner_key 时 Cypher 含主体谓词并绑定属性。"""
        spread = SpreadActivation(neo4j_driver=None)
        session = self._Session(spread)
        uid = str(uuid4())

        spread._cypher_multi_hop(self._Driver(session), [str(uuid4())], 5, owner_key=uid)

        cypher, params = session.calls[0]
        assert "user_id = $user_id" in cypher
        assert params["user_id"] == uid

    def test_cypher_multi_hop_admin_binds_admin_props(self):
        """admin 主体下 Cypher 绑定 admin_user_id + agent_id。"""
        spread = SpreadActivation(neo4j_driver=None)
        session = self._Session(spread)
        admin_id = str(uuid4())

        spread._cypher_multi_hop(
            self._Driver(session), [str(uuid4())], 5, owner_key=f"admin:{admin_id}"
        )

        cypher, params = session.calls[0]
        assert "admin_user_id = $admin_user_id" in cypher
        assert params["admin_user_id"] == admin_id
        assert params["agent_id"] == "__admin_level__"


class TestSpreadDirectionIsUndirected:
    """扩散激活的关系方向必须**无向**（2026-12-01 生产缺陷）。

    ## 真实缺陷

    第 1 跳原本写 `MATCH (s)-[r]->(t)`（仅出边），第 2 跳起却是 `-[r*hop]-`（无向）。
    生产图的边大多是「指向被记住的东西」而非「由它指出」：

    ```
    (User)-[:HAS_MEMORY]->(Diary)        ← 从 Diary 侧出发，出边 = 0
    (Episode)-[:CONTAINS]->(Entity)      ← 从 Entity 侧出发，出边 = 0
    ```

    实测后果：`SpreadActivation.activate()` 对真实记忆节点恒返回 0 条，
    人脑式联想召回（图扩散）在生产上**完全失效**，却没有任何报错——静默失效。

    联想在语义上本就无向：想起「立邦」会带到「装修」，反之亦然。
    """

    @staticmethod
    def _capture(monkeypatch, method="cypher"):
        from internal.service.memory.spread_activation import SpreadActivation

        spread = SpreadActivation(neo4j_driver=None)
        captured: list[str] = []

        if method == "cypher":
            class _Session:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def run(self, cypher, parameters=None, **binds):
                    captured.append(cypher)
                    return iter([])

            class _Driver:
                def session(self):
                    return _Session()

            spread._cypher_multi_hop(_Driver(), [str(uuid4())], 5)
        else:
            class _Session:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def run(self, cypher, parameters=None, **binds):
                    captured.append(cypher)
                    return iter([])

            class _Driver:
                def session(self):
                    return _Session()

            spread._query_neighbors(_Driver(), str(uuid4()), set())
        return captured

    def test_cypher_hop1_uses_undirected_relationship(self):
        cypher = self._capture(None)[0]
        # 第 1 跳必须是无向 -(t)，不能是出边 ->(t)
        assert ")-[r]-(t)" in cypher, "第 1 跳必须无向（出边会让『指向我』的边全部失效）"
        assert ")-[r]->(t)" not in cypher, "第 1 跳不得保留有向出边"

    def test_all_hops_share_undirected_semantics(self):
        """第 1 跳与后续跳必须同一口径——历史缺陷正是两者不一致。"""
        cypher = self._capture(None)[0]
        assert ")-[r*2]-(t)" in cypher or "r*2" in cypher
        # 全文不含任何有向扩展
        assert "]->(t)" not in cypher

    def test_query_neighbors_is_undirected(self):
        """回退遍历与主路径同语义，否则降级时联想又会消失。"""
        cypher = self._capture(None, method="neighbors")[0]
        assert ")-[r]-(t)" in cypher, "回退遍历的邻居查询也必须无向"
        assert ")->(t)" not in cypher
