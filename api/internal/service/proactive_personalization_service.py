"""主动式个性化：按用户活跃时段自动调整静默时段与档位。

用户开关默认开启（account_setting.proactivity_auto_adjust）：
    - 开启：小钰根据近 30 天活动分布推断静默时段，并按信任账本微调档位；
    - 关闭：完全尊重用户手动设置的静默时段与档位，本服务不写入。

保守原则：
    - 活动样本不足（< 20 条）不调整；
    - 静默窗口必须落在 4–14 小时之间，否则视为作息不规律，保持原值；
    - 每轮最多升一档；连续 2 次「没用」立即降一档。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional

from injector import inject
from sqlalchemy import text

from internal.model.account_setting import AccountSetting
from internal.service.base_service import BaseService
from internal.service.proactive_feed_service import ProactiveFeedService
from internal.service.proactive_weighting import (
    DEFAULT_HALF_LIFE_DAYS,
    decay_weight,
)
from internal.service.proactive_decision_service import (
    LEVEL_AUTONOMOUS,
    LEVEL_OPPORTUNITIES,
    LEVEL_RESULTS_ONLY,
    ProactiveDecisionService,
)
from pkg.sqlalchemy import SQLAlchemy

MIN_ACTIVITY_SAMPLES = 20
# 按周加权的档位阈值（等价于「近一周约 2 次有用升档、约 2 次没用降档」）
LEVEL_UP_USEFUL_WEIGHT = 2.0
LEVEL_DOWN_NOT_USEFUL_WEIGHT = 1.5
LEVEL_AUTONOMOUS_USEFUL_WEIGHT = 5.0
MIN_QUIET_HOURS = 4
MAX_QUIET_HOURS = 14


@inject
@dataclass
class ProactivePersonalizationService(BaseService):
    db: SQLAlchemy

    def _get_config(self):
        from internal.config.memory_settings import settings

        return settings.consolidation

    def _decision_service(self) -> ProactiveDecisionService:
        return ProactiveDecisionService(db=self.db)

    def get_auto_adjust(self, account_id) -> bool:
        row = self._get_row(account_id)
        if row is None or row.proactivity_auto_adjust is None:
            return True
        return bool(row.proactivity_auto_adjust)

    def set_auto_adjust(self, account_id, enabled: bool) -> bool:
        row = self._get_row(account_id)
        if row is None:
            self.create(AccountSetting, account_id=account_id, proactivity_auto_adjust=bool(enabled))
        else:
            self.update(row, proactivity_auto_adjust=bool(enabled))
        if enabled:
            # 开启后立即按当前活动分布计算一次，不必等次日巩固；
            # 失败不影响开关本身（下次巩固会再算）。
            try:
                self.auto_adjust(account_id)
            except Exception:
                import logging

                logging.getLogger(__name__).warning(
                    "set_auto_adjust: 立即计算失败 account=%s", account_id, exc_info=True
                )
        return bool(enabled)

    def _active_hour_weights(
        self, account_id, days: int
    ) -> tuple[dict[int, float], int]:
        """按天统计活跃小时，并按「距今天数」衰减加权。

        Returns:
            (weighted_by_hour, raw_total)；数据源为工具/审批活动 + 用户消息。
        """
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=max(days, 7))
        half_life = float(
            getattr(self._get_config(), "personalization_half_life_days", DEFAULT_HALF_LIFE_DAYS)
            or DEFAULT_HALF_LIFE_DAYS
        )
        try:
            rows = self.db.session.execute(
                text(
                    "SELECT day, hour, count(*) AS cnt FROM ("
                    "  SELECT DATE(created_at) AS day, EXTRACT(HOUR FROM created_at)::int AS hour "
                    "  FROM audit_log WHERE account_id = CAST(:account_id AS uuid) "
                    "  AND created_at >= :cutoff "
                    "  UNION ALL "
                    "  SELECT DATE(created_at) AS day, EXTRACT(HOUR FROM created_at)::int AS hour "
                    "  FROM message WHERE created_by = CAST(:account_id AS uuid) "
                    "  AND created_at >= :cutoff"
                    ") t GROUP BY day, hour"
                ),
                {"account_id": str(account_id), "cutoff": cutoff},
            ).fetchall()
        except Exception:
            return {}, 0

        today = datetime.now(UTC).date()
        weighted: dict[int, float] = {}
        raw_total = 0
        for day, hour, cnt in rows:
            count = int(cnt or 0)
            raw_total += count
            days_ago = max((today - day).days, 0) if day else 0
            weighted[int(hour)] = weighted.get(int(hour), 0.0) + count * decay_weight(
                days_ago, half_life
            )
        return weighted, raw_total

    def profile_active_hours(
        self, account_id, days: int = 30
    ) -> Optional[tuple[int, int]]:
        """用近 N 天活动推断静默窗口；样本不足或作息不规律返回 None。"""
        weighted, raw_total = self._active_hour_weights(account_id, days)
        if raw_total < MIN_ACTIVITY_SAMPLES or not weighted:
            return None

        weighted_total = sum(weighted.values())
        threshold = max(0.5, weighted_total * 0.02)
        active = {hour for hour, count in weighted.items() if count >= threshold}
        if len(active) >= 20:
            return None

        best_start, best_len = 0, 0
        for start in range(24):
            if start in active:
                continue
            length = 0
            while length < 24 and ((start + length) % 24) not in active:
                length += 1
            if length > best_len:
                best_start, best_len = start, length

        if not (MIN_QUIET_HOURS <= best_len <= MAX_QUIET_HOURS):
            return None
        return best_start, (best_start + best_len) % 24

    def explain_active_hours(self, account_id, days: int = 30) -> dict:
        """给用户的解释：样本量、活跃时段、推断出的静默窗口。"""
        weighted, raw_total = self._active_hour_weights(account_id, days)
        weighted_total = sum(weighted.values())
        threshold = max(0.5, weighted_total * 0.02) if weighted_total else 1
        active_hours = sorted(
            hour for hour, count in weighted.items() if count >= threshold
        )
        quiet = self.profile_active_hours(account_id, days=days)
        return {
            "days": days,
            "samples": raw_total,
            "weighted_samples": round(weighted_total, 1),
            "weighting": "weekly_decay",
            "half_life_days": float(
                getattr(
                    self._get_config(),
                    "personalization_half_life_days",
                    DEFAULT_HALF_LIFE_DAYS,
                )
                or DEFAULT_HALF_LIFE_DAYS
            ),
            "active_hours": active_hours,
            "quiet_hours": (
                {"start": quiet[0], "end": quiet[1]} if quiet else None
            ),
        }

    def adjust_level(self, account_id, days: int = 30) -> str:
        """按信任账本调整档位：连续 2 次没用降档；3 次有用且零没用升一档。"""
        decision = self._decision_service()
        current = decision.get_level(account_id)
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=max(days, 7))
        half_life = float(
            getattr(self._get_config(), "personalization_half_life_days", DEFAULT_HALF_LIFE_DAYS)
            or DEFAULT_HALF_LIFE_DAYS
        )
        try:
            rows = self.db.session.execute(
                text(
                    "SELECT feedback, created_at FROM proactive_feed "
                    "WHERE owner_account_id = CAST(:account_id AS uuid) "
                    "AND feedback IS NOT NULL AND created_at >= :cutoff"
                ),
                {"account_id": str(account_id), "cutoff": cutoff},
            ).fetchall()
        except Exception:
            return current

        today = datetime.now(UTC).date()
        useful = 0.0
        not_useful = 0.0
        for feedback, created_at in rows:
            days_ago = max((today - created_at.date()).days, 0) if created_at else 0
            weight = decay_weight(days_ago, half_life)
            if str(feedback) == "useful":
                useful += weight
            elif str(feedback) in ("not_useful", "mute_kind"):
                not_useful += weight

        # 按周加权：近期约 2 次「没用」立即降档；近期约 2 次「有用」升一档
        if not_useful >= LEVEL_DOWN_NOT_USEFUL_WEIGHT:
            if current == LEVEL_AUTONOMOUS:
                new_level = LEVEL_OPPORTUNITIES
            elif current == LEVEL_OPPORTUNITIES:
                new_level = LEVEL_RESULTS_ONLY
            else:
                new_level = current
            decision.set_level(account_id, new_level)
            self._notify_level_change(account_id, new_level, useful, not_useful)
            return new_level

        if useful >= LEVEL_UP_USEFUL_WEIGHT and not_useful <= 0.5:
            if current == LEVEL_RESULTS_ONLY:
                decision.set_level(account_id, LEVEL_OPPORTUNITIES)
                self._notify_level_change(
                    account_id, LEVEL_OPPORTUNITIES, useful, not_useful
                )
                return LEVEL_OPPORTUNITIES
            if (
                current == LEVEL_OPPORTUNITIES
                and useful >= LEVEL_AUTONOMOUS_USEFUL_WEIGHT
            ):
                decision.set_level(account_id, LEVEL_AUTONOMOUS)
                self._notify_level_change(
                    account_id, LEVEL_AUTONOMOUS, useful, not_useful
                )
                return LEVEL_AUTONOMOUS
        return current

    def _notify_level_change(
        self, account_id, new_level: str, useful: float, not_useful: float
    ) -> None:
        """档位被自动调整时告知用户（日级幂等，避免重复刷屏）。"""
        labels = {
            LEVEL_RESULTS_ONLY: "只报结果",
            LEVEL_OPPORTUNITIES: "发现机会也说",
            LEVEL_AUTONOMOUS: "觉得该做就做",
        }
        try:
            ProactiveFeedService(db=self.db).publish(
                account_id=account_id,
                kind="system",
                title=f"汇报方式已调整为「{labels.get(new_level, new_level)}」",
                summary=(
                    f"按周加权反馈：有用 {useful:.1f} · 没用 {not_useful:.1f}"
                    "（越近的反馈权重越高）。"
                ),
                reason="根据你对主动提醒的反馈自动调整；可在审批中心「小钰动态」改回",
                source_type="proactivity",
                source_id=f"level-change:{date.today().isoformat()}:{new_level}",
                priority="low",
                aggregate=False,
            )
        except Exception:
            import logging

            logging.getLogger(__name__).warning(
                "_notify_level_change: 写入失败", exc_info=True
            )

    def auto_adjust(self, account_id) -> dict:
        """每日巩固调用：开关开启时自动调整静默时段与档位。"""
        if not self.get_auto_adjust(account_id):
            return {"adjusted": False, "reason": "auto_adjust_off"}

        decision = self._decision_service()
        result = {"adjusted": True, "quiet_hours": None, "level": None}

        quiet = self.profile_active_hours(account_id)
        if quiet is not None:
            decision.set_quiet_hours(account_id, quiet[0], quiet[1])
            result["quiet_hours"] = {"start": quiet[0], "end": quiet[1]}

        level = self.adjust_level(account_id)
        result["level"] = level
        return result

    def _get_row(self, account_id):
        return (
            self.db.session.query(AccountSetting)
            .filter(AccountSetting.account_id == account_id)
            .first()
        )
