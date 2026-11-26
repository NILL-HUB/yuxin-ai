"""主动动态服务（N1）：统一收件箱 + 信任账本。

设计约束：
    - **可解释**：每条动态必须有 ``reason``（为什么现在找用户）。
    - **幂等**：同 owner + source_type + source_id 只保留一条，避免任务重试刷屏。
    - **反馈即记忆**：用户的 useful / not_useful / mute_kind 写入 curated 记忆，
      成为后续判断层（主动性档位、打扰预算）的依据。
    - **投递分级**：落库后交给 ``ProactiveDeliveryService`` 按等级决定是否追加
      站内实时提醒（L2 起），本服务只负责「产生动态」这一件事。
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Optional

from injector import inject
from sqlalchemy import and_, desc, or_

from internal.exception import FailException, NotFoundException
from internal.model.proactive_feed import ProactiveFeedItem
from internal.service.base_service import BaseService
from internal.service.proactive_weighting import (
    DEFAULT_HALF_LIFE_DAYS,
    decay_weight,
)
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

# 信任账本支持的反馈动作
FEEDBACK_ACTIONS = {"useful", "not_useful", "mute_kind"}

# 可聚合的动态类型与时间窗：同一小时内同类型只保留一条，避免刷屏。
AGGREGATABLE_KINDS = {"schedule_result", "task_failed", "insight"}
AGGREGATE_WINDOW = timedelta(hours=1)

# P3-14 投递分级（实际投递见 proactive_delivery_service）：
#   0 静默 / 1 动态流 / 2 动态流 + 站内实时提醒 / 3 实时提醒且要求确认
#   execute 待 P3 ProactiveActionExecutor 接入后再加入映射，当前决策不产出该值。
DELIVERY_LEVELS = {"silent": 0, "feed": 1, "confirm": 2}


@inject
@dataclass
class ProactiveFeedService(BaseService):
    db: SQLAlchemy

    def publish(
        self,
        *,
        account_id,
        kind: str,
        title: str,
        summary: str = "",
        reason: str = "",
        payload: Optional[dict] = None,
        source_type: str = "",
        source_id: str = "",
        priority: str = "normal",
        status: str = "unread",
        aggregate: bool = True,
        delivery_level: Optional[int] = None,
    ) -> Optional[ProactiveFeedItem]:
        """发布一条主动动态；同来源幂等；同类短时聚合。``reason`` 为空时不发布。"""
        if not account_id or not reason:
            return None

        # 唯一约束覆盖 (owner, source_type, source_id)：无来源的手动发布也必须
        # 有唯一 id，否则第二条会被 uq_proactive_feed_source 拒绝。
        if not source_id:
            from uuid import uuid4

            source_id = f"manual:{uuid4()}"

        if source_id:
            existing = (
                self.db.session.query(ProactiveFeedItem)
                .filter(
                    ProactiveFeedItem.owner_account_id == account_id,
                    ProactiveFeedItem.source_type == source_type,
                    ProactiveFeedItem.source_id == source_id,
                )
                .first()
            )
            if existing is not None:
                return existing

        requires_action, attention_rank = self._resolve_attention(
            status, payload, delivery_level
        )

        if aggregate and kind in AGGREGATABLE_KINDS:
            target = self._find_aggregate_target(account_id, kind)
            if target is not None:
                merged_payload = dict(target.payload or {})
                merged_payload.update(payload or {})
                merged_payload["aggregated_count"] = (
                    int(merged_payload.get("aggregated_count", 1)) + 1
                )
                count = merged_payload["aggregated_count"]
                self.update(
                    target,
                    summary=(f"共 {count} 条同类结果，最新：{summary or title}")[:2000],
                    payload=merged_payload,
                    requires_action=bool(target.requires_action or requires_action),
                    attention_rank=max(int(target.attention_rank or 0), attention_rank),
                    updated_at=datetime.now(UTC).replace(tzinfo=None),
                )
                return target

        item = self.create(
            ProactiveFeedItem,
            owner_account_id=account_id,
            kind=kind or "system",
            title=(title or "")[:255],
            summary=summary or "",
            reason=reason,
            payload=payload or {},
            source_type=source_type or "",
            source_id=source_id or "",
            priority=priority or "normal",
            status=status or "unread",
            requires_action=requires_action,
            attention_rank=attention_rank,
        )
        # 落库即进入投递分级：L1 仅动态流，L2 起追加站内实时提醒（见 delivery service）。
        try:
            from internal.service.proactive_delivery_service import (
                ProactiveDeliveryService,
            )

            ProactiveDeliveryService(session=self.db.session).deliver(
                item, level=delivery_level
            )
        except Exception:
            logger.warning("主动动态投递失败", exc_info=True)
        return item

    @staticmethod
    def _resolve_attention(
        status: str, payload: Optional[dict], delivery_level: Optional[int]
    ) -> tuple[bool, int]:
        payload = payload or {}
        decision = str(payload.get("decision") or "")
        requires_action = bool(payload.get("requires_action")) or decision in ("confirm", "execute")
        if str(status or "") == "shadow":
            return requires_action, 0
        if requires_action:
            return True, 3
        level = delivery_level
        if level is None:
            try:
                level = int(payload.get("delivery_level", 1) or 0)
            except (TypeError, ValueError):
                level = 1
        return False, 2 if int(level) >= 2 else 1

    def unread_count(self, account_id) -> int:
        """未读条数（侧栏角标）：只统计用户可见的 unread，不含 shadow/read。"""
        return (
            self.db.session.query(ProactiveFeedItem)
            .filter(
                ProactiveFeedItem.owner_account_id == account_id,
                ProactiveFeedItem.status == "unread",
            )
            .count()
        )

    def list_items(
        self,
        account_id,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
        scope: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> tuple[list[ProactiveFeedItem], int]:
        query = self.db.session.query(ProactiveFeedItem).filter(
            ProactiveFeedItem.owner_account_id == account_id
        )
        if kind:
            query = query.filter(ProactiveFeedItem.kind == kind)
        if status:
            query = query.filter(ProactiveFeedItem.status == status)
        elif scope == "processed":
            # 已处理：已反馈（acted/dismissed）+ 已读且不需要动作的纯通知。
            # 历史问题：read 同时算「待处理」，点「全部标为已读」后列表毫无变化。
            query = query.filter(
                or_(
                    ProactiveFeedItem.status.in_(("acted", "dismissed")),
                    and_(
                        ProactiveFeedItem.status == "read",
                        ProactiveFeedItem.requires_action.is_(False),
                    ),
                )
            )
        elif scope in ("action", "attention"):
            # 需要用户决定的事项（confirm/execute/requires_action），供审批「待处理」页签展示
            query = query.filter(
                ProactiveFeedItem.status.in_(("unread", "read")),
                ProactiveFeedItem.requires_action.is_(True),
            )
        elif scope == "all":
            # 全部用户可见项（仍排除影子决策）
            query = query.filter(ProactiveFeedItem.status != "shadow")
        else:
            # 待处理：未读的全部 + 已读但需要用户动作的（已读纯通知移入「已处理」）。
            # 这样「全部标为已读」的操作效果在列表里立即可见。
            query = query.filter(
                or_(
                    ProactiveFeedItem.status == "unread",
                    and_(
                        ProactiveFeedItem.status == "read",
                        ProactiveFeedItem.requires_action.is_(True),
                    ),
                )
            )
        total = query.count()
        page = max(int(page or 1), 1)
        page_size = min(max(int(page_size or 20), 1), 100)
        items = (
            query.order_by(
                desc(ProactiveFeedItem.attention_rank),
                desc(ProactiveFeedItem.created_at),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return items, total

    def attention_count(self, account_id) -> int:
        """待人处理数量（比 unread 更窄：只算 confirm/execute/requires_action）。"""
        return (
            self.db.session.query(ProactiveFeedItem)
            .filter(
                ProactiveFeedItem.owner_account_id == account_id,
                ProactiveFeedItem.status.in_(("unread", "read")),
                ProactiveFeedItem.requires_action.is_(True),
            )
            .count()
        )

    def _find_aggregate_target(self, account_id, kind: str):
        """找 1 小时内同类型、仍待看的条目作为聚合目标。"""
        cutoff = datetime.now(UTC).replace(tzinfo=None) - AGGREGATE_WINDOW
        return (
            self.db.session.query(ProactiveFeedItem)
            .filter(
                ProactiveFeedItem.owner_account_id == account_id,
                ProactiveFeedItem.kind == kind,
                ProactiveFeedItem.status.in_(("unread", "read")),
                ProactiveFeedItem.created_at >= cutoff,
            )
            .order_by(desc(ProactiveFeedItem.created_at))
            .first()
        )

    def trust_stats(self, account_id, days: int = 30) -> dict:
        """信任账本可视化：近 N 天有用/没用计数与按类型的分布。"""
        from sqlalchemy import text

        from internal.config.memory_settings import settings

        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=max(days, 1))
        half_life = float(
            getattr(
                settings.consolidation,
                "personalization_half_life_days",
                DEFAULT_HALF_LIFE_DAYS,
            )
            or DEFAULT_HALF_LIFE_DAYS
        )
        try:
            rows = self.db.session.execute(
                text(
                    "SELECT feedback, feedback_at FROM proactive_feed "
                    "WHERE owner_account_id = CAST(:account_id AS uuid) "
                    "AND feedback IS NOT NULL AND feedback_at >= :cutoff"
                ),
                {"account_id": str(account_id), "cutoff": cutoff},
            ).fetchall()
            by_kind_rows = self.db.session.execute(
                text(
                    "SELECT kind, feedback, feedback_at FROM proactive_feed "
                    "WHERE owner_account_id = CAST(:account_id AS uuid) "
                    "AND feedback IS NOT NULL AND feedback_at >= :cutoff"
                ),
                {"account_id": str(account_id), "cutoff": cutoff},
            ).fetchall()
        except Exception:
            return {
                "days": days,
                "useful": 0,
                "not_useful": 0,
                "mute_kind": 0,
                "by_kind": [],
                "weighting": "weekly_decay",
            }

        today = datetime.now(UTC).date()
        counts: dict[str, float] = {}
        for feedback, feedback_at in rows:
            days_ago = (
                max((today - feedback_at.date()).days, 0) if feedback_at else 0
            )
            key = str(feedback)
            counts[key] = counts.get(key, 0.0) + decay_weight(days_ago, half_life)

        kind_acc: dict[tuple[str, str], float] = {}
        for kind, feedback, feedback_at in by_kind_rows:
            days_ago = (
                max((today - feedback_at.date()).days, 0) if feedback_at else 0
            )
            key = (str(kind), str(feedback))
            kind_acc[key] = kind_acc.get(key, 0.0) + decay_weight(days_ago, half_life)

        return {
            "days": days,
            "useful": round(counts.get("useful", 0.0), 1),
            "not_useful": round(counts.get("not_useful", 0.0), 1),
            "mute_kind": round(counts.get("mute_kind", 0.0), 1),
            "weighting": "weekly_decay",
            "half_life_days": half_life,
            "by_kind": [
                {
                    "kind": kind,
                    "feedback": feedback,
                    "weight": round(weight, 1),
                }
                for (kind, feedback), weight in sorted(
                    kind_acc.items(), key=lambda item: item[1], reverse=True
                )
            ],
        }

    def stats(self, account_id=None, days: int = 7) -> dict:
        """决策统计（单一权威，两个语义视图）。

        - ``account_id`` 非空：用户视图——共判断多少次、展示多少、静默多少；
        - ``account_id`` 为空：全局视图（admin）——决策分布、影子数、活跃用户、类型分布。

        底层聚合 SQL 只有一份，差别仅在是否附加 owner 过滤与返回字段。
        """
        from sqlalchemy import text

        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=max(days, 1))
        params: dict = {"cutoff": cutoff}
        where = "created_at >= :cutoff"
        if account_id is not None:
            where += " AND owner_account_id = CAST(:account_id AS uuid)"
            params["account_id"] = str(account_id)

        scope = "user" if account_id is not None else "admin"
        try:
            # 口径：`payload.decision` 是决策内核写入的动作（feed/silent/confirm/execute）。
            # 影子记录（status=shadow，如 user_model_suggestion 样本/研判中）不经决策
            # 就落库、没有 decision 字段——归入 `shadow`（面板已单列 shadow 数），
            # 不能归为 unknown：否则全局面板会把影子样本显示成「未知决策」，
            # 误导运营以为主动式链路故障（2026-11-20 实测：18 条 unknown 里 17 条是影子）。
            decision_rows = self.db.session.execute(
                text(
                    "SELECT COALESCE(payload->>'decision', "
                    "  CASE WHEN status = 'shadow' THEN 'shadow' ELSE 'unknown' END) AS decision, "
                    f"count(*) AS cnt FROM proactive_feed WHERE {where} GROUP BY 1"
                ),
                params,
            ).fetchall()
        except Exception:
            return {"scope": scope, "days": days, "total": 0, "by_decision": {}}

        by_decision = {str(row[0]): int(row[1] or 0) for row in decision_rows}
        total = sum(by_decision.values())

        if account_id is not None:
            silent = by_decision.get("silent", 0)
            return {
                "scope": "user",
                "days": days,
                "total": total,
                "shown": max(total - silent, 0),
                "silent": silent,
                "by_decision": by_decision,
            }

        try:
            shadow = self.db.session.execute(
                text(
                    "SELECT count(*) FROM proactive_feed "
                    "WHERE created_at >= :cutoff AND status = 'shadow'"
                ),
                {"cutoff": cutoff},
            ).scalar() or 0
            users = self.db.session.execute(
                text(
                    "SELECT count(DISTINCT owner_account_id) FROM proactive_feed "
                    "WHERE created_at >= :cutoff"
                ),
                {"cutoff": cutoff},
            ).scalar() or 0
            kind_rows = self.db.session.execute(
                text(
                    "SELECT kind, count(*) FROM proactive_feed "
                    "WHERE created_at >= :cutoff GROUP BY 1 ORDER BY 2 DESC LIMIT 10"
                ),
                {"cutoff": cutoff},
            ).fetchall()
        except Exception:
            shadow, users, kind_rows = 0, 0, []

        return {
            "scope": "admin",
            "days": days,
            "total": total,
            "by_decision": by_decision,
            "shadow": int(shadow),
            "active_users": int(users),
            "by_kind": [
                {"kind": str(row[0]), "count": int(row[1] or 0)} for row in kind_rows
            ],
        }

    def mark_read(self, account_id, item_id) -> ProactiveFeedItem:
        item = self._get_owned(account_id, item_id)
        if item.status == "unread":
            self.update(item, status="read")
        return item

    def dismiss(self, account_id, item_id) -> ProactiveFeedItem:
        """把条目真正处理掉（status=dismissed）。

        与 mark_read 的区别：「已读」只是看过，仍然留在待办/动态列表里；
        「知道了/不再提醒」必须落 dismissed，否则刷新后条目又回来——
        这是历史缺陷（点「知道了」只标已读 → scope=action 仍然命中）。
        """
        item = self._get_owned(account_id, item_id)
        if item.status in ("unread", "read"):
            self.update(item, status="dismissed")
        return item

    def mark_all_read(self, account_id, kind: Optional[str] = None) -> int:
        """把当前用户的未读动态全部标为已读（可按类型）。"""
        query = self.db.session.query(ProactiveFeedItem).filter(
            ProactiveFeedItem.owner_account_id == account_id,
            ProactiveFeedItem.status == "unread",
        )
        if kind:
            query = query.filter(ProactiveFeedItem.kind == kind)
        count = query.update(
            {ProactiveFeedItem.status: "read"}, synchronize_session=False
        )
        self.db.session.commit()
        return int(count or 0)

    def feedback(self, account_id, item_id, action: str) -> ProactiveFeedItem:
        if action not in FEEDBACK_ACTIONS:
            raise FailException("无效的反馈类型")
        item = self._get_owned(account_id, item_id)
        self.update(
            item,
            feedback=action,
            feedback_at=datetime.now(UTC).replace(tzinfo=None),
            status="acted" if action == "useful" else "dismissed",
        )
        self._write_trust_signal(item, action)
        return item

    def _get_owned(self, account_id, item_id) -> ProactiveFeedItem:
        item = (
            self.db.session.query(ProactiveFeedItem)
            .filter(
                ProactiveFeedItem.id == item_id,
                ProactiveFeedItem.owner_account_id == account_id,
            )
            .first()
        )
        if item is None:
            raise NotFoundException("动态不存在")
        return item

    @staticmethod
    def _write_trust_signal(item: ProactiveFeedItem, action: str) -> None:
        """把用户态度写入记忆层（失败不影响反馈本身）。"""
        import logging

        logger = logging.getLogger(__name__)
        try:
            from app.http.app import injector
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.ledger_writer import LedgerWriter

            if action == "useful":
                content = f"用户认为「{item.kind}」类主动提醒有用：{item.title}"
                memory_type = "preference"
            elif action == "not_useful":
                content = f"用户认为「{item.kind}」类主动提醒没有价值：{item.title}"
                memory_type = "aversion"
            else:
                content = f"用户不希望在「{item.kind}」类事项上被主动打扰"
                memory_type = "aversion"

            injector.get(LedgerWriter).write_agent_curated(
                owner_key=MemoryOwnerKey.for_user(item.owner_account_id),
                content=content[:500],
                memory_type=memory_type,
                metadata={"origin": "proactive_feedback", "kind": item.kind},
            )
        except Exception:
            logger.warning(
                "ProactiveFeedService: 信任账本写入失败 item=%s", item.id, exc_info=True
            )
