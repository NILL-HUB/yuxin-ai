"""日记时间线（Diary Timeline）。

日记是「某天做了什么」的事实来源，**不走 BM25 短语召回**：查询文本
（「我昨天做了什么」）与日记内容（「用户问了…助手答了…」）没有共同词，
短语检索恒空。本服务按 `day` / `period_start` 做确定性时间窗查询。

分层（2026-11-05）：
- raw     原始流水（用户问 + 助手答截断），短期保留；
- daily   按日聚合摘要；
- weekly  按周聚合摘要；
- monthly 按月聚合摘要，`retention='permanent'`（可下沉 cold，仍可深召回）。

同一天同时存在 raw 与 daily 时优先 raw：raw 有细节，摘要只保留要点。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

DIARY_KINDS: tuple[str, ...] = ("raw", "daily", "weekly", "monthly", "milestone")
_KIND_ORDER = {"raw": 0, "daily": 1, "weekly": 2, "monthly": 3, "milestone": 4}
_KIND_LABEL = {
    "daily": "日摘要",
    "weekly": "周摘要",
    "monthly": "月摘要",
    "milestone": "里程碑",
}


class DiaryTimeline:
    """按时间窗读取日记/摘要（图是权威源，不依赖向量索引）。"""

    def __init__(self, neo4j_driver=None) -> None:
        self._driver = neo4j_driver

    def query(
        self,
        owner_key: str,
        *,
        start_day: Optional[str] = None,
        end_day: Optional[str] = None,
        days: Optional[int] = None,
        kinds: Optional[tuple[str, ...]] = None,
        limit: int = 50,
    ) -> list[dict]:
        """查询时间窗内的日记条目（按时间倒序）。

        Args:
            owner_key: 主体键
            start_day / end_day: ``YYYY-MM-DD``；为空时按 ``days`` 相对今天计算
            days: 相对时间窗（天）；默认 7
            kinds: 允许的层级；None = 全部
            limit: 返回上限
        """
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        driver = self._driver or self._get_driver()
        if driver is None:
            return []

        window_days = max(int(days or 7), 1)
        end = end_day or datetime.now(UTC).strftime("%Y-%m-%d")
        start = start_day or (
            datetime.now(UTC) - timedelta(days=window_days - 1)
        ).strftime("%Y-%m-%d")
        allowed = list(kinds or DIARY_KINDS)

        owner = MemoryOwnerKey.parse(owner_key)
        cypher = f"""
        MATCH (d:Diary)
        WHERE {owner.neo4j_filter_condition("d")}
          AND coalesce(d.is_active, true) <> false
          AND coalesce(d.status, 'active') IN ['candidate', 'active']
          AND coalesce(d.digest_kind, 'raw') IN $kinds
          AND (
            (coalesce(d.digest_kind, 'raw') = 'raw'
             AND d.day >= $start_day AND d.day <= $end_day)
            OR
            (coalesce(d.digest_kind, 'raw') <> 'raw'
             AND d.period_end >= $start_day AND d.period_start <= $end_day)
          )
        RETURN d.node_id AS node_id,
               d.day AS day,
               coalesce(d.digest_kind, 'raw') AS digest_kind,
               d.period_start AS period_start,
               d.period_end AS period_end,
               d.content AS content,
               d.created_at AS created_at
        ORDER BY d.day DESC
        LIMIT $limit
        """
        try:
            with driver.session() as session:
                rows = session.run(
                    cypher,
                    start_day=start,
                    end_day=end,
                    kinds=allowed,
                    limit=max(int(limit), 1),
                    **owner.neo4j_props(),
                ).data()
        except Exception:
            logger.warning("DiaryTimeline.query: 查询失败 owner=%s", owner_key, exc_info=True)
            return []

        entries = [
            {
                "node_id": str(row.get("node_id") or ""),
                "day": str(row.get("day") or ""),
                "digest_kind": str(row.get("digest_kind") or "raw"),
                "period_start": str(row.get("period_start") or row.get("day") or ""),
                "period_end": str(row.get("period_end") or row.get("day") or ""),
                "content": str(row.get("content") or "").strip(),
                # 供上层判断「同一天多条摘要」的新旧（consolidation 重跑会产生多条）
                "created_at": str(row.get("created_at") or ""),
            }
            for row in rows
        ]
        # 里程碑是 Episode（可被常规召回），但也必须出现在「那段时间发生了什么」里。
        entries.extend(self._query_milestones(driver, owner, start, end, allowed, limit))
        entries = [entry for entry in entries if entry["content"]]
        # 同一天：raw 优先于摘要（摘要只是压缩版本，细节以 raw 为准）
        entries.sort(
            key=lambda e: (
                e["day"],
                -_KIND_ORDER.get(e["digest_kind"], 9),
            ),
            reverse=True,
        )
        return entries

    def _query_milestones(
        self, driver, owner, start: str, end: str, kinds: list[str], limit: int
    ) -> list[dict]:
        """查询时间窗内的里程碑 Episode（importance=milestone）。"""
        if "milestone" not in kinds:
            return []
        cypher = f"""
        MATCH (n:Episode)
        WHERE {owner.neo4j_filter_condition("n")}
          AND coalesce(n.is_active, true) <> false
          AND coalesce(n.importance, 'normal') = 'milestone'
          AND substring(toString(n.created_at), 0, 10) >= $start_day
          AND substring(toString(n.created_at), 0, 10) <= $end_day
        RETURN n.node_id AS node_id,
               substring(toString(n.created_at), 0, 10) AS day,
               'milestone' AS digest_kind,
               substring(toString(n.created_at), 0, 10) AS period_start,
               substring(toString(n.created_at), 0, 10) AS period_end,
               n.content AS content,
               n.created_at AS created_at
        ORDER BY n.created_at DESC
        LIMIT $limit
        """
        try:
            with driver.session() as session:
                rows = session.run(
                    cypher,
                    start_day=start,
                    end_day=end,
                    limit=max(int(limit), 1),
                    **owner.neo4j_props(),
                ).data()
        except Exception:
            logger.warning("DiaryTimeline._query_milestones: 查询失败", exc_info=True)
            return []
        return [
            {
                "node_id": str(row.get("node_id") or ""),
                "day": str(row.get("day") or ""),
                "digest_kind": "milestone",
                "period_start": str(row.get("period_start") or ""),
                "period_end": str(row.get("period_end") or ""),
                "content": str(row.get("content") or "").strip(),
            }
            for row in rows
            if str(row.get("content") or "").strip()
        ]

    @staticmethod
    def assemble(entries: list[dict], *, max_chars: int = 900, max_items: int = 5) -> str:
        """把时间线条目组装为可注入文本。

        同一天可能有 raw 与 daily：今天优先 raw（还要细节），历史日期优先摘要
        （raw 里含系统提示词/失败重试，直接注入噪声大）。
        """
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        grouped: dict[str, list[dict]] = {}
        for entry in entries or []:
            day = entry.get("day") or ""
            if day:
                grouped.setdefault(day, []).append(entry)

        lines: list[str] = []
        for day in sorted(grouped, reverse=True):
            candidates = grouped[day]
            milestones = [
                e for e in candidates if (e.get("digest_kind") or "raw") == "milestone"
            ]
            others = [
                e for e in candidates if (e.get("digest_kind") or "raw") != "milestone"
            ]
            if day == today:
                order = {"raw": 0, "daily": 1, "weekly": 2, "monthly": 3}
            else:
                order = {"daily": 0, "weekly": 1, "monthly": 2, "raw": 3}
            primary = (
                min(others, key=lambda e: order.get(e.get("digest_kind") or "raw", 9))
                if others
                else None
            )

            def _line(entry: dict) -> str:
                kind = entry.get("digest_kind") or "raw"
                content = str(entry.get("content") or "").strip()
                if not content:
                    return ""
                if kind == "raw":
                    label = day
                elif kind == "milestone":
                    label = f"{day} 里程碑"
                else:
                    start_day = entry.get("period_start") or day
                    end_day = entry.get("period_end") or day
                    span = start_day if start_day == end_day else f"{start_day}~{end_day}"
                    label = f"{span} {_KIND_LABEL.get(kind, '摘要')}"
                return f"{label}：{content}"

            # 里程碑单独保留（不挤掉当天的活动摘要/流水）
            for entry in milestones:
                line = _line(entry)
                if line:
                    lines.append(line)
            if primary is not None:
                line = _line(primary)
                if line:
                    lines.append(line)
            if len(lines) >= max_items:
                break
        return "\n".join(lines)[:max_chars]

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
