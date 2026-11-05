"""历史画像（ProfileAsOfService）——「三年前的我」按需计算。

人脑的自我是近期经历加权形成的，但不是覆盖式删除：当有人提起很久以前的
事情时，当时的偏好/身份/目标仍然可以被重建。当前 Digest 只渲染「现在的画像」；
这里按 `as_of` 时间点重算当时的画像，不落新表（避免快照漂移）。

读取路径：`MemoryRetriever.retrieve_for_chat` 检测「三年前/去年/以前的我」等
标记 → 本服务；无数据时回退普通召回。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Optional

from internal.entity.memory_owner_entity import MemoryOwnerKey

logger = logging.getLogger(__name__)


class ProfileAsOfService:
    """按时间点重建画像（显式陈述 Episode）。"""

    def __init__(self, neo4j_driver=None) -> None:
        self._driver = neo4j_driver

    def summarize(self, owner_key: str, as_of: datetime, *, limit: int = 200) -> str:
        """返回 ``as_of`` 时点的画像文本；无数据返回空串。"""
        driver = self._driver or self._get_driver()
        if driver is None:
            return ""

        owner = MemoryOwnerKey.parse(owner_key)
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=UTC)
        created_to = as_of.isoformat()
        cypher = f"""
        MATCH (e:Episode)
        WHERE {owner.neo4j_filter_condition("e")}
          AND e.explicit_category IS NOT NULL
          AND coalesce(e.sensitivity, 'normal') <> 'confidential'
          AND e.is_active <> false
          AND e.created_at <= $created_to
          AND (e.t_valid_at IS NULL OR datetime(e.t_valid_at) <= datetime($created_to))
          AND (e.t_invalidated_at IS NULL OR datetime(e.t_invalidated_at) > datetime($created_to))
          AND (e.status IS NULL OR NOT (e.status IN ['superseded', 'deprecated']))
        RETURN e.explicit_category AS category,
               e.explicit_polarity AS polarity,
               e.content AS content,
               e.summary AS summary,
               e.created_at AS created_at,
               e.salience_score AS salience_score
        ORDER BY e.created_at DESC
        LIMIT $limit
        """
        try:
            with driver.session() as session:
                records = session.run(
                    cypher,
                    created_to=created_to,
                    limit=max(int(limit), 1),
                    **owner.neo4j_props(),
                ).data()
        except Exception:
            logger.warning("ProfileAsOfService.summarize: 查询失败", exc_info=True)
            return ""
        if not records:
            return ""

        # 以 as_of 为“现在”做时间加权：越接近 as_of 的陈述越代表当时的你
        records.sort(
            key=lambda record: _weight(record, as_of=as_of), reverse=True
        )
        from internal.service.memory.digest_manager import DigestManager

        body = DigestManager._render_explicit_profile(records)
        if not body:
            return ""
        return f"【当时的你 · {as_of.strftime('%Y-%m')}】\n{body}"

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


def _weight(record, *, as_of: datetime) -> float:
    created = record.get("created_at")
    age_days = 0.0
    try:
        if isinstance(created, str):
            created = datetime.fromisoformat(created.replace("Z", "+00:00"))
        if created is not None:
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            age_days = max((as_of - created).total_seconds() / 86400.0, 0.0)
    except (TypeError, ValueError):
        age_days = 0.0
    try:
        salience = max(0.0, min(1.0, float(record.get("salience_score") or 0.0)))
    except (TypeError, ValueError):
        salience = 0.0
    return (0.5 + salience) / (1.0 + age_days / 180.0)


def resolve_as_of(query: str, now: Optional[datetime] = None) -> Optional[datetime]:
    """从查询里解析「以前的某个时间点」；无明确回顾标记返回 None。

    只处理明确的自我历史问法，避免普通「以前」误触发：
    三年前 / 两年前 / 一年前 / 去年 / 那时候的我 / 当年的我。
    """
    text = str(query or "")
    if now is None:
        now = datetime.now(UTC)
    if not any(
        marker in text
        for marker in ("三年前", "两年前", "一年前", "去年", "那时候的我", "当年的我", "以前的我")
    ):
        return None
    # 「去年我做了什么」是时间线活动查询，不是画像查询：
    # 只有明确指向「当时的我」才重算画像。
    if "的我" not in text and not any(
        marker in text for marker in ("那时候", "当年", "那个时候")
    ):
        return None
    if "三年前" in text:
        years = 3
    elif "两年前" in text:
        years = 2
    elif "一年前" in text:
        years = 1
    elif "去年" in text:
        years = 1
    else:
        years = 3
    try:
        return now.replace(year=now.year - years)
    except ValueError:
        # 2 月 29 日等边界：回退到 2 月 28 日
        return (now.replace(year=now.year - years, day=28))
