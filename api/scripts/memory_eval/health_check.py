"""记忆系统全面体检：写入/存储/巩固/召回/画像/遗忘各层状态。

输出一份结构化报告，用于定位「哪一层空转」。
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from app.http.app import app

OUT = Path("/app/api/tmp/memory_eval/health_check.json")


def main() -> None:
    report: dict = {}
    with app.app_context():
        from internal.extension.database_extension import db
        from internal.extension.neo4j_extension import neo4j_driver
        from sqlalchemy import text

        # ---------- 存储层（Neo4j） ----------
        with neo4j_driver.session() as s:
            labels = {}
            for label in (
                "Episode", "Diary", "SemanticMemory", "Community",
                "Trait", "Preference", "User", "Entity", "Skill",
            ):
                labels[label] = s.run(f"MATCH (n:{label}) RETURN count(n) AS c").single()["c"]
            rels = s.run(
                "CALL db.relationshipTypes() YIELD relationshipType RETURN collect(relationshipType) AS t"
            ).single()["t"]
            rel_counts = {}
            for r in ("CONTAINS", "IS_ABSTRACTION_OF", "TOPIC_OF", "MEMBER_OF", "HAS_TRAIT", "HAS_PREFERENCE", "SUPERSEDED_BY"):
                if r in rels:
                    rel_counts[r] = s.run(f"MATCH ()-[x:{r}]->() RETURN count(x) AS c").single()["c"]
                else:
                    rel_counts[r] = "MISSING"
            tier = Counter()
            for rec in s.run("MATCH (n:Episode) WHERE n.is_active=true RETURN n.storage_tier AS t").data():
                tier[str(rec["t"])] += 1
            explicit = s.run(
                "MATCH (n:Episode) WHERE n.is_active=true AND n.explicit_category IS NOT NULL RETURN count(n) AS c"
            ).single()["c"]
            bare = s.run(
                "MATCH (n:Episode) WHERE n.is_active=true AND n.explicit_category IS NULL RETURN count(n) AS c"
            ).single()["c"]
            report["neo4j"] = {
                "labels": labels,
                "relationships": rel_counts,
                "episode_tier": dict(tier),
                "episode_explicit": explicit,
                "episode_bare": bare,
            }

        # ---------- 存储层（PG） ----------
        rows = db.session.execute(
            text(
                """
                SELECT memory_type, count(*),
                       count(*) FILTER (WHERE embedding IS NOT NULL) AS with_vec,
                       count(*) FILTER (WHERE status='active') AS active
                FROM user_memory GROUP BY memory_type ORDER BY 2 DESC
                """
            )
        ).fetchall()
        report["pg"] = [
            {"type": r[0], "total": int(r[1]), "with_vec": int(r[2]), "active": int(r[3])}
            for r in rows
        ]

        # ---------- 巩固任务最近执行 ----------
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT action, count(*), max(created_at)
                    FROM audit_log
                    WHERE action ILIKE '%consolidat%' OR action ILIKE '%memory%'
                    GROUP BY action ORDER BY 2 DESC LIMIT 10
                    """
                )
            ).fetchall()
            report["consolidation_audit"] = [
                {"action": r[0], "count": int(r[1]), "last": str(r[2])} for r in rows
            ]
        except Exception as exc:
            report["consolidation_audit"] = {"error": str(exc)[:120]}

        # ---------- 召回层：视图/门槛配置 ----------
        from internal.config.memory_settings import settings
        from internal.service.memory.policy_router import PREDEFINED_VIEWS

        report["recall_config"] = {
            "views": {
                name: {
                    "labels": v.node_labels,
                    "pg_types": v.pg_memory_types,
                    "episode_types": v.episode_memory_types,
                }
                for name, v in PREDEFINED_VIEWS.items()
            },
            "min_score": __import__(
                "internal.service.memory.recall_policy", fromlist=["DEFAULT_MIN_SCORE"]
            ).DEFAULT_MIN_SCORE,
            "score_ratio": __import__(
                "internal.service.memory.recall_policy", fromlist=["DEFAULT_SCORE_RATIO"]
            ).DEFAULT_SCORE_RATIO,
            "rerank_enabled": settings.rerank.enabled,
        }

        # ---------- 巩固配置 ----------
        report["consolidation_config"] = {
            "episode_age_days": settings.consolidation.episode_age_days,
            "semantic_min_examples": settings.consolidation.semantic_min_examples,
            "semantic_similarity_threshold": settings.consolidation.semantic_similarity_threshold,
            "community_enabled": getattr(settings.consolidation, "community_enabled", None),
        }

    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
