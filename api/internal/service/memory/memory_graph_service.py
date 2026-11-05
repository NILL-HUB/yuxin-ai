"""记忆图谱读取服务（用户端 / admin 共用）。

之前 clusters / subgraph / detail 的 Cypher 直接写在 user_routes_9 里；admin 要按
账号/Agent 查看同一张图时如果再抄一遍，就是第二套实现。这里把「按主体读图」
收敛为一个服务：owner_key 是唯一作用域参数，用户端与 admin 端只做权限/隐私适配。
"""

from __future__ import annotations

import logging
from typing import Optional

from internal.entity.memory_owner_entity import MemoryOwnerKey

logger = logging.getLogger(__name__)


class MemoryGraphService:
    def __init__(self, neo4j_driver=None) -> None:
        self._driver = neo4j_driver

    def clusters(self, owner_key: str) -> dict:
        driver = self._driver or self._get_driver()
        if driver is None:
            return {"clusters": [], "total_nodes": 0}
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (n:MemoryNode)
        WHERE {owner.neo4j_filter_condition("n")} AND n.is_active = true
        RETURN coalesce(n.memory_type, labels(n)[0]) AS memory_type,
               count(n) AS node_count,
               max(toString(coalesce(n.last_accessed, n.created_at))) AS last_updated_at
        ORDER BY memory_type
        """
        try:
            with driver.session() as session:
                records = list(session.run(cypher, **owner.neo4j_props()))
        except Exception:
            logger.warning("MemoryGraphService.clusters 查询失败", exc_info=True)
            return {"clusters": [], "total_nodes": 0}
        clusters = []
        total = 0
        for record in records:
            count = int(record.get("node_count", 0) or 0)
            total += count
            clusters.append(
                {
                    "memory_type": record.get("memory_type", ""),
                    "node_count": count,
                    "last_updated_at": str(record.get("last_updated_at", "") or ""),
                }
            )
        return {"clusters": clusters, "total_nodes": total}

    def subgraph(self, owner_key: str, cluster_type: str, limit: int = 200) -> dict:
        driver = self._driver or self._get_driver()
        if driver is None:
            return {"nodes": [], "edges": [], "truncated": False}
        owner = MemoryOwnerKey.parse(owner_key)
        limit = max(1, min(int(limit or 200), 500))
        cypher = f"""
        MATCH (n:MemoryNode)
        WHERE {owner.neo4j_filter_condition("n")} AND n.is_active = true
          AND ($cluster_type IN labels(n) OR n.memory_type = $cluster_type)
        WITH n ORDER BY coalesce(n.access_count, 0) DESC LIMIT $limit
        OPTIONAL MATCH (n)-[r]-(m:MemoryNode)
        WHERE {owner.neo4j_filter_condition("m")} AND m.is_active = true
        WITH n, r, startNode(r) AS sn, endNode(r) AS en
        RETURN collect(DISTINCT n) AS nodes,
               collect(DISTINCT {{
                 source: sn.id, target: en.id,
                 type: type(r), weight: coalesce(r.weight, 0.5),
                 edge_id: coalesce(r.edge_id, elementId(r))
               }}) AS edges,
               count(DISTINCT n) AS node_count
        """
        try:
            with driver.session() as session:
                record = session.run(
                    cypher,
                    cluster_type=cluster_type,
                    limit=limit,
                    **owner.neo4j_props(),
                ).single()
        except Exception:
            logger.warning("MemoryGraphService.subgraph 查询失败", exc_info=True)
            return {"nodes": [], "edges": [], "truncated": False}
        if record is None:
            return {"nodes": [], "edges": [], "truncated": False}

        from internal.service.memory.confidential_content_service import (
            ConfidentialContentService,
        )

        nodes = [
            ConfidentialContentService.sanitize_record(_json_safe(node))
            for node in (record.get("nodes") or [])
        ]
        edges = [
            _json_safe(edge)
            for edge in (record.get("edges") or [])
            if edge.get("source") and edge.get("target")
        ]
        return {
            "nodes": nodes,
            "edges": edges,
            "truncated": int(record.get("node_count", 0) or 0) >= limit,
        }

    def detail(self, owner_key: str, memory_id: str) -> Optional[dict]:
        driver = self._driver or self._get_driver()
        if driver is None:
            return None
        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (n {{node_id: $memory_id}})
        WHERE {owner.neo4j_filter_condition("n")}
        OPTIONAL MATCH (n)-[r]-(m)
        WHERE {owner.neo4j_filter_condition("m")}
        RETURN n, collect({{node: m, weight: r.weight, relation: type(r)}}) AS related
        """
        try:
            with driver.session() as session:
                record = session.run(
                    cypher,
                    memory_id=memory_id,
                    **owner.neo4j_props(),
                ).single()
        except Exception:
            logger.warning("MemoryGraphService.detail 查询失败", exc_info=True)
            return None
        if record is None:
            return None
        from internal.service.memory.confidential_content_service import (
            ConfidentialContentService,
        )

        node = ConfidentialContentService.sanitize_record(_json_safe(record.get("n", {})))
        related = []
        for item in record.get("related") or []:
            related_node = item.get("node")
            if related_node is None:
                continue
            related.append(
                ConfidentialContentService.sanitize_record(
                    {
                        "node_id": str(related_node.get("id", "") or ""),
                        "weight": _json_safe(item.get("weight", 0.0)),
                        "relation": item.get("relation", ""),
                        "name": str(related_node.get("name", "") or ""),
                        "summary": str(related_node.get("summary", "") or ""),
                        "content": str(related_node.get("content", "") or ""),
                        "content_preview": str(
                            related_node.get("content_preview", "") or ""
                        ),
                        "memory_type": str(related_node.get("memory_type", "") or ""),
                    }
                )
            )
        return {"node": node, "related": related}

    def _get_driver(self):
        try:
            from internal.context import current_app

            driver = current_app.extensions.get("neo4j")
            if driver is not None:
                return driver
        except RuntimeError:
            pass
        try:
            from internal.extension.neo4j_extension import get_driver

            return get_driver()
        except Exception:
            return None


def _json_safe(value):
    """Neo4j 值 → JSON 可序列化（datetime/UUID/嵌套 dict/list）。"""
    from datetime import date, datetime
    from uuid import UUID

    if hasattr(value, "items") and callable(value.items):
        # Neo4j Node / Relationship 是 Mapping：先转 properties
        return {key: _json_safe(item) for key, item in value.items()}
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    return value
