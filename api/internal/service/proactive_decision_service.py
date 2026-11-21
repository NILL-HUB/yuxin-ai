"""主动性决策内核（N2）。

输入一个候选发现，输出「沉默 / 写动态流 / 请求确认」。

N2 阶段只做决策，不自己做触达：
    - 首个调用方是定时任务结果（`ScheduleExecutionService._publish_feed` 之后接）；
    - 后续 N3 的内部事件（任务连续失败、目标停滞等）复用同一个入口；
    - 真正的推送升级在表达层就绪后由调用方按 ``action`` 决定。
    - 执行分支（execute）待 P3 `ProactiveActionExecutor` 接入后再恢复，当前不产出。

三档语义（用户级，存 account_setting.proactivity_level）：
    results_only   只报告用户交代的结果（默认）
    opportunities  结果之外，发现值得知道的事也说
    autonomous     低风险高置信的机会先准备动作；需决策的动作仍请求确认
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
from typing import Optional

from injector import inject
from sqlalchemy import func

from internal.exception import FailException
from internal.model.account_setting import AccountSetting
from internal.model.proactive_feed import ProactiveFeedItem
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

LEVEL_RESULTS_ONLY = "results_only"
LEVEL_OPPORTUNITIES = "opportunities"
LEVEL_AUTONOMOUS = "autonomous"
PROACTIVITY_LEVELS = (LEVEL_RESULTS_ONLY, LEVEL_OPPORTUNITIES, LEVEL_AUTONOMOUS)
# 默认档位（2026-11-21 调整）：results_only → opportunities。
# 实测反馈：results_only 只推"任务结果"，用户完全感受不到主动性（目标停摆、
# 机会建议一律静默），而 opportunities 会主动提出「要不要我帮你…」并等待确认——
# 既不擅自执行（风险可控），用户又能感知到小钰在替他想事。愿意更安静的用户
# 可在设置里调回 results_only。
DEFAULT_LEVEL = LEVEL_OPPORTUNITIES
DEFAULT_DAILY_FEED_LIMIT = 5
# 静默时段（用户时区，跨午夜）：此区间内 autonomous 不自动执行，只写动态流
DEFAULT_QUIET_START = 22
DEFAULT_QUIET_END = 8

ACTION_SILENT = "silent"
ACTION_FEED = "feed"
ACTION_CONFIRM = "confirm"


@dataclass(frozen=True)
class ProactiveCandidate:
    """一个候选主动发现。"""

    kind: str
    is_result: bool = False
    requires_action: bool = False
    confidence: float = 0.0
    risk: str = "safe"  # safe / medium / high
    priority: str = "normal"


@dataclass(frozen=True)
class ProactiveDecision:
    action: str
    reason: str
    budget_remaining: int
    needs_assessment: bool = False
    provisional_action: str = ""


@inject
@dataclass
class ProactiveDecisionService(BaseService):
    db: SQLAlchemy

    def get_level(self, account_id) -> str:
        row = self._get_setting_row(account_id)
        return (row.proactivity_level if row else None) or DEFAULT_LEVEL

    def get_timezone(self, account_id) -> str:
        row = self._get_setting_row(account_id)
        return (row.timezone if row and row.timezone else "Asia/Shanghai")

    def set_timezone(self, account_id, timezone: str) -> str:
        normalized = str(timezone or "").strip()
        try:
            ZoneInfo(normalized)
        except Exception as exc:
            raise FailException("无效的时区") from exc
        row = self._get_setting_row(account_id)
        if row is None:
            self.create(AccountSetting, account_id=account_id, timezone=normalized)
        else:
            self.update(row, timezone=normalized)
        return normalized

    def _local_now(self, account_id) -> datetime:
        try:
            return datetime.now(ZoneInfo(self.get_timezone(account_id))).replace(
                tzinfo=None
            )
        except Exception:
            return datetime.now()

    def get_quiet_hours(self, account_id) -> tuple[int, int]:
        """用户级静默时段（小时）；start == end 表示不启用。"""
        row = self._get_setting_row(account_id)
        if row is None:
            return (DEFAULT_QUIET_START, DEFAULT_QUIET_END)
        start = row.proactivity_quiet_start
        end = row.proactivity_quiet_end
        return (
            int(start if start is not None else DEFAULT_QUIET_START),
            int(end if end is not None else DEFAULT_QUIET_END),
        )

    def set_quiet_hours(self, account_id, start: int, end: int) -> tuple[int, int]:
        if not (0 <= int(start) <= 23) or not (0 <= int(end) <= 23):
            raise FailException("静默时段必须在 0-23 点之间")
        row = self._get_setting_row(account_id)
        if row is None:
            self.create(
                AccountSetting,
                account_id=account_id,
                proactivity_quiet_start=int(start),
                proactivity_quiet_end=int(end),
            )
        else:
            self.update(
                row,
                proactivity_quiet_start=int(start),
                proactivity_quiet_end=int(end),
            )
        return (int(start), int(end))

    def _get_setting_row(self, account_id):
        return (
            self.db.session.query(AccountSetting)
            .filter(AccountSetting.account_id == account_id)
            .first()
        )

    def set_level(self, account_id, level: str) -> str:
        normalized = str(level or "").strip()
        if normalized not in PROACTIVITY_LEVELS:
            raise FailException("不支持的主动性档位")
        row = self._get_setting_row(account_id)
        if row is None:
            self.create(AccountSetting, account_id=account_id, proactivity_level=normalized)
        else:
            self.update(row, proactivity_level=normalized)
        return normalized

    def decide(
        self,
        account_id,
        candidate: ProactiveCandidate,
        *,
        now: Optional[datetime] = None,
        local_now: Optional[datetime] = None,
        daily_limit: int = DEFAULT_DAILY_FEED_LIMIT,
        quiet_start: Optional[int] = None,
        quiet_end: Optional[int] = None,
    ) -> ProactiveDecision:
        """按档位 / 预算 / 风险给出决策（纯策略，不产生副作用）。

        预算只约束「主动发现的机会」；用户交代的结果与需要用户决策的动作
        不受每日主动提醒预算限制，否则任务完成/审批会在额度用尽后被静默。
        """
        level = self.get_level(account_id)
        if quiet_start is None or quiet_end is None:
            quiet_start, quiet_end = self.get_quiet_hours(account_id)
        remaining = self._remaining_budget(account_id, now=now, daily_limit=daily_limit)

        # 需要用户决策的动作：高风险一律先确认，任何档位都不自动执行；
        # 这类事项可能涉及资金/删除/对外发送，不能因主动提醒预算而静默。
        if candidate.requires_action or candidate.risk == "high":
            if candidate.is_result or level != LEVEL_RESULTS_ONLY:
                return ProactiveDecision(ACTION_CONFIRM, "需要你确认后继续", remaining)
            return ProactiveDecision(ACTION_SILENT, "当前档位只报告结果", remaining)

        # 用户交代的结果：不受主动提醒预算限制（否则定时任务/长任务的结果
        # 会在当天第 N 条主动动态之后被静默，属于用户可感知的失效）。
        if candidate.is_result:
            return ProactiveDecision(ACTION_FEED, "你交代的事已完成", remaining)

        if remaining <= 0:
            return ProactiveDecision(ACTION_SILENT, "今日主动提醒已达上限", 0)

        if level == LEVEL_RESULTS_ONLY:
            return ProactiveDecision(ACTION_SILENT, "当前档位只报告结果", remaining)

        if level == LEVEL_OPPORTUNITIES:
            if candidate.confidence >= 0.6:
                return ProactiveDecision(ACTION_FEED, "发现值得知道的事", remaining)
            if candidate.confidence >= 0.3:
                return ProactiveDecision(
                    ACTION_SILENT,
                    "置信度不足，转模型研判",
                    remaining,
                    needs_assessment=True,
                    provisional_action=ACTION_SILENT,
                )
            return ProactiveDecision(ACTION_SILENT, "置信度不足，暂不打扰", remaining)

        # autonomous：低风险高置信可先准备动作；当前没有通用执行器，
        # PATCH(proactive): 先统一降级为 confirm，收编到 P3 ProactiveActionExecutor。
        if candidate.risk == "safe" and candidate.confidence >= 0.7:
            if self._in_quiet_hours(local_now or self._local_now(account_id), quiet_start, quiet_end):
                return ProactiveDecision(ACTION_FEED, "静默时段，改为写入动态流", remaining)
            return ProactiveDecision(
                ACTION_CONFIRM,
                "低风险动作已准备好，需要你确认后执行",
                remaining,
            )
        if candidate.confidence >= 0.5:
            return ProactiveDecision(ACTION_FEED, "发现值得知道的事", remaining)
        if candidate.confidence >= 0.3:
            return ProactiveDecision(
                ACTION_FEED,
                "候选较弱，转模型研判",
                remaining,
                needs_assessment=True,
                provisional_action=ACTION_FEED,
            )
        return ProactiveDecision(ACTION_SILENT, "置信度不足，暂不打扰", remaining)

    @staticmethod
    def _in_quiet_hours(now: datetime, start: int, end: int) -> bool:
        """跨午夜静默时段判定（含 start，不含 end）。"""
        hour = now.hour
        if start == end:
            return False
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    def _remaining_budget(
        self,
        account_id,
        *,
        now: Optional[datetime] = None,
        daily_limit: int = DEFAULT_DAILY_FEED_LIMIT,
    ) -> int:
        """当日已发布的「主动机会」数量；影子/结果/待决策项不占预算。

        预算按用户时区的自然日计算（不是服务器 UTC 日）；统计口径只包含
        真正可能打扰用户的主动机会，避免影子记录或用户交代的结果挤占额度。
        """
        day_start = self._local_day_start_utc(account_id, now=now)
        used = (
            self.db.session.query(func.count(ProactiveFeedItem.id))
            .filter(
                ProactiveFeedItem.owner_account_id == account_id,
                ProactiveFeedItem.created_at >= day_start,
                ProactiveFeedItem.status != "shadow",
                func.coalesce(ProactiveFeedItem.payload["decision"].astext, "") != "silent",
                func.coalesce(ProactiveFeedItem.payload["is_result"].astext, "false") != "true",
                func.coalesce(ProactiveFeedItem.payload["requires_action"].astext, "false") != "true",
            )
            .scalar()
        ) or 0
        return max(int(daily_limit) - int(used), 0)

    def _local_day_start_utc(self, account_id, *, now: Optional[datetime] = None) -> datetime:
        """返回用户时区「今天 00:00」对应的 UTC naive 时间（DB 存储口径）。"""
        try:
            tz = ZoneInfo(self.get_timezone(account_id))
        except Exception:
            tz = ZoneInfo("Asia/Shanghai")
        if now is None:
            local_now = datetime.now(tz)
        else:
            base = now if now.tzinfo else now.replace(tzinfo=UTC)
            local_now = base.astimezone(tz)
        local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return local_start.astimezone(UTC).replace(tzinfo=None)
