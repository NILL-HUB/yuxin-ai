import base64
import calendar
import logging
import os
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from injector import inject
from sqlalchemy import desc

from internal.entity.schedule_task_entity import ScheduleTaskStatus
from internal.exception import FailException, NotFoundException
from internal.model import Account, ScheduleTask, ScheduleTaskRun
from internal.service.base_service import BaseService
from pkg.password import PASSWORD_HASH_VERSION_CURRENT, hash_password
from pkg.sqlalchemy import SQLAlchemy


logger = logging.getLogger(__name__)

# 平台级定时任务归属的系统账号（username='platform'，不可登录）
PLATFORM_ACCOUNT_USERNAME = "platform"

# 业务时区：cron 表达式按该时区解释（用户看到的本地时间），存储与比较统一使用 UTC
APP_DEFAULT_TIMEZONE = "Asia/Shanghai"

# 触发类型
TRIGGER_TYPE_CRON = "cron"
TRIGGER_TYPE_INTERVAL = "interval"
# 单次任务：在 run_at 指定时刻执行一次，执行完成后自动进入回收站
TRIGGER_TYPE_ONCE = "once"
TRIGGER_TYPES = (TRIGGER_TYPE_CRON, TRIGGER_TYPE_INTERVAL, TRIGGER_TYPE_ONCE)

# 单次任务不允许设置为过去的时刻（留 60 秒容差，便于边解析边创建）
ONCE_TRIGGER_PAST_TOLERANCE_SECONDS = 60

# 任务类型：绑定应用执行 / 通用助手对话 / 管理端 Agent 周期执行板块动作
TASK_TYPE_APP_EXECUTION = "app_execution"
TASK_TYPE_ASSISTANT_CHAT = "assistant_chat"
TASK_TYPE_ADMIN_AGENT_EXECUTION = "admin_agent_execution"
# L2：绑定 admin agent 时的带记忆多步骤对话类型（走 AdminAgentChatService.chat）
TASK_TYPE_ADMIN_AGENT_CHAT = "admin_agent_chat"
TASK_TYPES = (
    TASK_TYPE_APP_EXECUTION,
    TASK_TYPE_ASSISTANT_CHAT,
    TASK_TYPE_ADMIN_AGENT_EXECUTION,
    TASK_TYPE_ADMIN_AGENT_CHAT,
)

# 间隔单位
INTERVAL_UNIT_MONTH = "month"
INTERVAL_UNIT_WEEK = "week"
INTERVAL_UNIT_DAY = "day"
INTERVAL_UNIT_HOUR = "hour"
INTERVAL_UNIT_MINUTE = "minute"
INTERVAL_UNITS = (INTERVAL_UNIT_MONTH, INTERVAL_UNIT_WEEK, INTERVAL_UNIT_DAY, INTERVAL_UNIT_HOUR, INTERVAL_UNIT_MINUTE)

WEEKDAY_LABELS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _app_timezone() -> ZoneInfo:
    """业务时区：admin runtime_limits.app_timezone 优先 → env APP_TIMEZONE 兜底 → 内置默认。

    非法时区名一律回落默认，避免 cron 解释直接抛异常导致定时任务全线不可用。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        configured = str(
            GlobalControlConfigService().get_config("runtime_limits").get("app_timezone", "")
            or ""
        ).strip()
        if configured:
            return ZoneInfo(configured)
    except Exception:
        logger.debug("读取 admin 调度时区失败，回退 env", exc_info=True)
    try:
        return ZoneInfo(os.getenv("APP_TIMEZONE", APP_DEFAULT_TIMEZONE))
    except Exception:
        logger.warning("APP_TIMEZONE 非法，回退默认时区 %s", APP_DEFAULT_TIMEZONE)
        return ZoneInfo(APP_DEFAULT_TIMEZONE)


def _to_business_aware(dt: datetime) -> datetime:
    """UTC naive（系统存储语义）→ 业务时区 aware，供 croniter 解释 cron 表达式。"""
    if dt.tzinfo is not None:
        return dt.astimezone(_app_timezone())
    return dt.replace(tzinfo=UTC).astimezone(_app_timezone())


@inject
@dataclass
class ScheduleTaskService(BaseService):
    """定时任务服务：CRUD + 秒级 cron 解析 + 到期扫描 + 执行投递"""

    db: SQLAlchemy

    PRESET_CRONS = {
        "every_second": "*/1 * * * * *",
        "every_minute": "0 * * * * *",
        "every_hour": "0 0 * * * *",
        "every_day": "0 0 0 * * *",
        "every_week": "0 0 0 * * 1",
        "every_month": "0 0 0 1 * *",
    }

    PRESET_LABELS = {
        "every_second": "每秒",
        "every_minute": "每分",
        "every_hour": "每小时",
        "every_day": "每天 00:00:00",
        "every_week": "每周一 00:00:00",
        "every_month": "每月1号 00:00:00",
    }

    def validate_cron(self, cron_expression: str) -> None:
        if not cron_expression:
            raise FailException("定时表达式不能为空")
        parts = cron_expression.strip().split()
        if len(parts) != 6:
            raise FailException("定时表达式需要 6 段：秒 分 时 日 月 周")
        try:
            croniter(cron_expression, _utcnow_naive(), second_at_beginning=True)
        except Exception as exc:
            raise FailException(f"定时表达式不合法：{exc}")

    def compute_next_run_at(self, cron_expression: str, base: datetime | None = None) -> datetime:
        # cron 按业务时区解释（如北京时间 07:00），存储统一转回 UTC naive 以便与 _utcnow_naive 一致比较
        base_business = _to_business_aware(base or _utcnow_naive())
        itr = croniter(cron_expression, base_business, second_at_beginning=True)
        next_business = itr.get_next(datetime)
        return next_business.astimezone(UTC).replace(tzinfo=None)

    # ---------------------------------------------------------------- interval 触发

    def validate_interval_config(self, interval_config: dict | None) -> dict:
        """校验间隔触发配置，返回规范化后的配置。"""
        if not interval_config:
            raise FailException("间隔触发需要配置间隔参数")
        config = dict(interval_config)
        unit = config.get("unit")
        if unit not in INTERVAL_UNITS:
            raise FailException("间隔单位不合法，可选：minute/hour/day/week/month")
        try:
            every = int(config.get("every", 0))
        except (TypeError, ValueError):
            raise FailException("间隔数量必须是正整数")
        if every < 1:
            raise FailException("间隔数量必须是正整数")
        config["every"] = every
        if unit == INTERVAL_UNIT_MONTH:
            day_of_month = int(config.get("day_of_month", 1))
            if not 1 <= day_of_month <= 31:
                raise FailException("每月触发日必须在 1~31 之间")
            config["day_of_month"] = day_of_month
        elif unit == INTERVAL_UNIT_WEEK:
            day_of_week = int(config.get("day_of_week", 1))
            if not 1 <= day_of_week <= 7:
                raise FailException("每周触发日必须是 1(周一)~7(周日)")
            config["day_of_week"] = day_of_week
        elif unit == INTERVAL_UNIT_DAY:
            hours = int(config.get("hours", 0))
            if not 0 <= hours <= 23:
                raise FailException("每日触发的时点必须在 0~23 之间")
            config["hours"] = hours
        elif unit == INTERVAL_UNIT_HOUR:
            if every > 23:
                raise FailException("按小时间隔时，间隔数量不能超过 23")
            minutes = int(config.get("minutes", 0))
            if not 0 <= minutes <= 59:
                raise FailException("每小时触发的分钟点必须在 0~59 之间")
            config["minutes"] = minutes
        elif unit == INTERVAL_UNIT_MINUTE:
            if every > 1440:
                raise FailException("按分钟间隔时，间隔数量不能超过 1440")
        return config

    def compute_interval_next_run_at(self, interval_config: dict, base: datetime | None = None) -> datetime:
        """计算 interval 触发的下一次执行时间（固定时刻对齐）。

        语义（业务时区）：
        - month: 从基准月（2000-01）起每隔 every 月，在每月 day_of_month 日 00:00 触发（月末钳制）
        - week:  从基准周起每隔 every 周，在周一 + day_of_week 触发 00:00
        - day:   从基准日起每隔 every 天，在 hours:00 触发
        - hour:  从基准时刻（2000-01-01 00:00）起每隔 every 小时 + minutes 分钟触发
        - minute: 从基准时刻起每隔 every 分钟触发
        """
        config = self.validate_interval_config(interval_config)
        unit = config["unit"]
        every = config["every"]
        base_business = _to_business_aware(base or _utcnow_naive())
        tz = _app_timezone()

        if unit == INTERVAL_UNIT_MONTH:
            day_of_month = config["day_of_month"]
            base_month_index = (base_business.year - 2000) * 12 + (base_business.month - 1)
            idx = base_month_index
            while True:
                year = 2000 + idx // 12
                month = idx % 12 + 1
                day = min(day_of_month, calendar.monthrange(year, month)[1])
                candidate = datetime(year, month, day, 0, 0, 0, tzinfo=tz)
                if candidate > base_business:
                    return candidate.astimezone(UTC).replace(tzinfo=None)
                idx += every
        elif unit == INTERVAL_UNIT_WEEK:
            day_of_week = config["day_of_week"]
            monday = base_business.date() - timedelta(days=base_business.weekday())
            candidate = datetime.combine(monday + timedelta(days=day_of_week - 1), time.min, tzinfo=tz)
            if candidate <= base_business:
                candidate += timedelta(weeks=every)
            return candidate.astimezone(UTC).replace(tzinfo=None)
        elif unit == INTERVAL_UNIT_DAY:
            hours = config["hours"]
            candidate = datetime.combine(base_business.date(), time(hours, 0, 0), tzinfo=tz)
            if candidate <= base_business:
                candidate += timedelta(days=every)
            return candidate.astimezone(UTC).replace(tzinfo=None)
        elif unit == INTERVAL_UNIT_HOUR:
            period_minutes = every * 60 + config["minutes"]
        else:
            period_minutes = every
        # 小时/分钟：以每天 00:00 为周期起点（cron 风格固定时刻），周期 = period_minutes 分钟
        day_start = datetime.combine(base_business.date(), time.min, tzinfo=tz)
        day_minutes = int((base_business - day_start).total_seconds()) // 60
        remainder = day_minutes % period_minutes
        if remainder == 0 and base_business.second == 0:
            next_day_minutes = day_minutes + period_minutes
        else:
            next_day_minutes = day_minutes + (period_minutes - remainder)
        if next_day_minutes >= 1440:
            # 当天周期已结束，次日 00:00 开启新周期
            return (day_start + timedelta(days=1)).astimezone(UTC).replace(tzinfo=None)
        return (day_start + timedelta(minutes=next_day_minutes)).astimezone(UTC).replace(tzinfo=None)

    def compute_task_next_run(self, trigger_type: str, cron_expression: str = "", interval_config: dict | None = None, base: datetime | None = None, run_at=None) -> datetime | None:
        """按任务触发类型分发计算下一次执行时间。"""
        if trigger_type == TRIGGER_TYPE_ONCE:
            return self.validate_once_run_at(run_at)
        if trigger_type == TRIGGER_TYPE_INTERVAL:
            return self.compute_interval_next_run_at(interval_config or {}, base)
        return self.compute_next_run_at(cron_expression, base)

    # ---------------------------------------------------------------- once 单次触发

    def _normalize_run_at(self, run_at) -> datetime | None:
        """把执行时刻归一化为 UTC naive datetime；无法识别时返回 None。"""
        if isinstance(run_at, datetime):
            dt = run_at
        elif isinstance(run_at, (int, float)):
            try:
                dt = datetime.fromtimestamp(float(run_at), tz=UTC)
            except (OverflowError, OSError, ValueError):
                return None
        elif isinstance(run_at, str):
            raw = run_at.strip()
            if not raw:
                return None
            try:
                dt = datetime.fromtimestamp(float(raw), tz=UTC)
            except (OverflowError, OSError, ValueError):
                try:
                    dt = datetime.fromisoformat(raw)
                except ValueError:
                    return None
        else:
            return None
        if dt.tzinfo is not None:
            return dt.astimezone(UTC).replace(tzinfo=None)
        return dt

    def validate_once_run_at(self, run_at) -> datetime:
        """校验单次任务的执行时刻，返回用于存储的 UTC naive datetime。"""
        normalized = self._normalize_run_at(run_at)
        if normalized is None:
            raise FailException("单次任务需要指定合法的执行时间")
        earliest = _utcnow_naive() - timedelta(seconds=ONCE_TRIGGER_PAST_TOLERANCE_SECONDS)
        if normalized < earliest:
            raise FailException("执行时间不能早于当前时间")
        return normalized

    def describe_once(self, run_at) -> str:
        """生成单次任务的人类可读描述，如「仅执行一次：2026-09-13 15:00」。"""
        normalized = self._normalize_run_at(run_at)
        if normalized is None:
            return "仅执行一次"
        local = normalized.replace(tzinfo=UTC).astimezone(_app_timezone())
        return f"仅执行一次：{local.strftime('%Y-%m-%d %H:%M')}"

    @staticmethod
    def is_once_task(task: ScheduleTask) -> bool:
        """判断任务是否为单次任务（执行完成后需自动归档到回收站）。"""
        return (task.trigger_type or "") == TRIGGER_TYPE_ONCE

    def describe_interval(self, interval_config: dict) -> str:
        """生成间隔触发的人类可读描述，如「每 2 个月 5 号 00:00」。"""
        config = self.validate_interval_config(interval_config)
        unit = config["unit"]
        every = config["every"]
        if unit == INTERVAL_UNIT_MONTH:
            return f"每 {every} 个月 {config['day_of_month']} 号 00:00"
        if unit == INTERVAL_UNIT_WEEK:
            return f"每 {every} 周 {WEEKDAY_LABELS[config['day_of_week'] - 1]} 00:00"
        if unit == INTERVAL_UNIT_DAY:
            return f"每 {every} 天 {config['hours']:02d}:00"
        if unit == INTERVAL_UNIT_HOUR:
            return f"每 {every} 小时 {config['minutes']:02d} 分"
        return f"每 {every} 分钟"

    def _describe_trigger(self, trigger_type: str, cron_expression: str, cron_humanized: str, interval_config: dict | None, run_at=None) -> str:
        """按触发类型生成展示用描述。"""
        if trigger_type == TRIGGER_TYPE_ONCE:
            return self.describe_once(run_at)
        if trigger_type == TRIGGER_TYPE_INTERVAL:
            return self.describe_interval(interval_config or {})
        return cron_humanized or cron_expression

    def _get_platform_account(self) -> Account:
        """获取平台系统账号（username='platform'）；不存在则创建一个随机密码不可登录的账号，返回其 id 归属方。"""
        account = (
            self.db.session.query(Account)
            .filter(Account.username == PLATFORM_ACCOUNT_USERNAME)
            .one_or_none()
        )
        if account is not None:
            return account
        random_password = secrets.token_urlsafe(24)
        salt = secrets.token_bytes(16)
        hashed = base64.b64encode(hash_password(random_password, salt)).decode()
        encoded_salt = base64.b64encode(salt).decode()
        return self.create(
            Account,
            username=PLATFORM_ACCOUNT_USERNAME,
            email="platform@local",
            name="平台系统",
            password=hashed,
            password_salt=encoded_salt,
            password_version=PASSWORD_HASH_VERSION_CURRENT,
        )

    def create_task(
        self,
        account: Account | None,
        name: str,
        prompt: str,
        cron_expression: str,
        description: str = "",
        cron_humanized: str = "",
        owner_type: str = "user",
        trigger_type: str = TRIGGER_TYPE_CRON,
        interval_config: dict | None = None,
        app_id=None,
        task_type: str | None = None,
        input_params: dict | None = None,
        run_at=None,
        admin_agent_id=None,
        admin_user_id=None,
        admin_agent_chat: bool = True,
    ) -> ScheduleTask:
        trigger_type = trigger_type or TRIGGER_TYPE_CRON
        if trigger_type not in TRIGGER_TYPES:
            raise FailException("触发类型不合法")
        normalized_interval = None
        normalized_run_at = None
        if trigger_type == TRIGGER_TYPE_ONCE:
            # 单次任务：仅需一个明确的执行时刻，执行一次后自动入回收站
            normalized_run_at = self.validate_once_run_at(run_at)
            cron_expression = cron_expression or ""
            humanized = self.describe_once(normalized_run_at)
        elif trigger_type == TRIGGER_TYPE_INTERVAL:
            normalized_interval = self.validate_interval_config(interval_config)
            cron_expression = cron_expression or ""
            humanized = self.describe_interval(normalized_interval)
        else:
            self.validate_cron(cron_expression)
            humanized = cron_humanized or self._guess_humanized(cron_expression)
        next_run_at = self.compute_task_next_run(trigger_type, cron_expression, normalized_interval, run_at=normalized_run_at)
        if owner_type == "admin":
            account_id = self._get_platform_account().id
        else:
            account_id = account.id if account is not None else None
        normalized_app_id = None
        normalized_task_type = TASK_TYPE_ASSISTANT_CHAT
        normalized_admin_agent_id = None
        if admin_agent_id:
            if owner_type != "admin":
                raise FailException("仅平台级（owner_type=admin）任务可绑定管理端 Agent")
            if app_id:
                raise FailException("绑定管理端 Agent 的任务不能同时绑定应用")
            normalized_admin_agent_id = self._validate_admin_agent_binding(
                admin_agent_id, admin_user_id
            )
            # L2：默认走带记忆的 chat 链；显式 admin_agent_chat=False 时保留
            # 既有单动作语义（存量任务与需要精确指定 board/action 的场景）。
            normalized_task_type = (
                TASK_TYPE_ADMIN_AGENT_CHAT
                if admin_agent_chat
                else TASK_TYPE_ADMIN_AGENT_EXECUTION
            )
        elif app_id:
            normalized_app_id = self._validate_bound_app(app_id, account_id, owner_type)
            normalized_task_type = task_type or TASK_TYPE_APP_EXECUTION
        elif task_type:
            normalized_task_type = task_type if task_type in TASK_TYPES else TASK_TYPE_ASSISTANT_CHAT
        if normalized_task_type not in TASK_TYPES:
            normalized_task_type = TASK_TYPE_ASSISTANT_CHAT
        return self.create(
            ScheduleTask,
            account_id=account_id,
            owner_type=owner_type,
            name=name,
            prompt=prompt,
            app_id=normalized_app_id,
            admin_agent_id=normalized_admin_agent_id,
            task_type=normalized_task_type,
            input_params=input_params or {},
            trigger_type=trigger_type,
            cron_expression=cron_expression,
            cron_humanized=humanized,
            interval_config=normalized_interval or {},
            run_at=normalized_run_at,
            description=description or "",
            status=ScheduleTaskStatus.ACTIVE.value,
            next_run_at=next_run_at,
        )

    def _guess_humanized(self, cron_expression: str) -> str:
        """把 cron 表达式转成人类可读描述（预设优先，其次常见形态，最后原样返回）。

        用户在「定时任务」页看到的是本字段，裸 cron（如 `0 30 8 * * 1`）对用户
        没有可读性；此处只覆盖高频形态，复杂表达式仍原样返回，不做臆测。
        """
        for key, cron in self.PRESET_CRONS.items():
            if cron == cron_expression:
                return self.PRESET_LABELS[key]
        humanized = self._describe_common_cron(cron_expression)
        return humanized or cron_expression

    @staticmethod
    def _describe_common_cron(cron_expression: str) -> str:
        """识别常见 cron 形态（秒 分 时 日 月 周），无法识别返回空串。"""
        parts = str(cron_expression or "").strip().split()
        if len(parts) != 6:
            return ""
        second, minute, hour, day, month, weekday = parts

        def _fixed(value: str) -> int | None:
            return int(value) if value.isdigit() else None

        second_value = _fixed(second)
        minute_value = _fixed(minute)
        hour_value = _fixed(hour)
        if second_value is None or second_value != 0:
            return ""
        clock = ""
        if minute_value is not None and hour_value is not None:
            clock = f"{hour_value:02d}:{minute_value:02d}"
        elif minute_value is not None and hour == "*":
            clock = f"每小时第 {minute_value} 分"

        weekday_labels = {"0": "周日", "1": "周一", "2": "周二", "3": "周三", "4": "周四", "5": "周五", "6": "周六", "7": "周日"}
        if day == "*" and month == "*" and weekday == "*" and clock:
            return f"每天 {clock}"
        if day == "*" and month == "*" and weekday.isdigit() and clock:
            return f"每{weekday_labels.get(weekday, f'周{weekday}')} {clock}"
        if day == "*" and month == "*" and weekday == "1-5" and clock:
            return f"工作日 {clock}"
        if day.isdigit() and month == "*" and weekday == "*" and clock:
            return f"每月 {int(day)} 号 {clock}"
        if day == "*" and month == "*" and weekday == "*" and not clock and minute == "*":
            return "每分钟"
        if hour == "*" and day == "*" and month == "*" and weekday == "*" and minute_value == 0 and second_value == 0:
            return "每小时"
        return ""

    def update_task(
        self,
        task_id,
        account: Account | None,
        *,
        name=None,
        prompt=None,
        cron_expression=None,
        description=None,
        enabled=None,
        cron_humanized=None,
        owner_type: str = "user",
        trigger_type=None,
        interval_config=None,
        app_id=None,
        task_type=None,
        input_params=None,
        run_at=None,
        admin_agent_id=None,
        admin_user_id=None,
    ) -> ScheduleTask:
        task = self.get_task(task_id, account, owner_type=owner_type)
        updates = {}
        if name is not None:
            updates["name"] = name
        if prompt is not None:
            updates["prompt"] = prompt
        if description is not None:
            updates["description"] = description
        if app_id is not None and admin_agent_id is not None:
            # 与 create_task 对称：绑定应用与绑定管理端 Agent 互斥。
            # 若缺此校验，两个分支会相继命中，最终落出「同时绑定 app 与
            # admin_agent」的非法组合（task_type 被后者覆盖），破坏数据不变式。
            raise FailException("绑定管理端 Agent 的任务不能同时绑定应用")
        if app_id is not None:
            updates["app_id"] = self._validate_bound_app(app_id, task.account_id, owner_type)
            updates["task_type"] = TASK_TYPE_APP_EXECUTION
        if admin_agent_id is not None:
            updates["admin_agent_id"] = self._validate_admin_agent_binding(
                admin_agent_id, admin_user_id
            )
            # 绑定 Agent 时清空 app 绑定，保持与 create_task 同一不变式
            updates["app_id"] = None
            updates["task_type"] = TASK_TYPE_ADMIN_AGENT_CHAT
        if task_type is not None and task_type in TASK_TYPES:
            updates["task_type"] = task_type
        if input_params is not None:
            updates["input_params"] = input_params
        if enabled is not None:
            updates["enabled"] = enabled
            updates["status"] = ScheduleTaskStatus.ACTIVE.value if enabled else ScheduleTaskStatus.PAUSED.value
        trigger_type_changed = trigger_type is not None and trigger_type != task.trigger_type
        final_trigger_type = trigger_type or task.trigger_type
        if final_trigger_type not in TRIGGER_TYPES:
            raise FailException("触发类型不合法")
        if trigger_type_changed:
            updates["trigger_type"] = final_trigger_type
        run_at_changed = run_at is not None and final_trigger_type == TRIGGER_TYPE_ONCE
        if run_at_changed or cron_expression is not None or interval_config is not None or trigger_type_changed:
            if final_trigger_type == TRIGGER_TYPE_ONCE:
                normalized_run_at = self.validate_once_run_at(
                    run_at if run_at is not None else task.run_at
                )
                updates["cron_expression"] = ""
                updates["cron_humanized"] = self.describe_once(normalized_run_at)
                updates["interval_config"] = {}
                updates["run_at"] = normalized_run_at
                updates["next_run_at"] = normalized_run_at
            elif final_trigger_type == TRIGGER_TYPE_INTERVAL:
                normalized_interval = self.validate_interval_config(
                    interval_config if interval_config is not None else (task.interval_config or {})
                )
                new_cron = cron_expression or ("" if trigger_type_changed else task.cron_expression)
                humanized = self.describe_interval(normalized_interval)
                updates["cron_expression"] = new_cron
                updates["cron_humanized"] = humanized
                updates["interval_config"] = normalized_interval
                updates["run_at"] = None
                updates["next_run_at"] = self.compute_interval_next_run_at(normalized_interval)
            else:
                self.validate_cron(cron_expression if cron_expression is not None else task.cron_expression)
                updates["cron_expression"] = cron_expression if cron_expression is not None else task.cron_expression
                updates["cron_humanized"] = cron_humanized or self._guess_humanized(updates["cron_expression"])
                updates["interval_config"] = {}
                updates["run_at"] = None
                updates["next_run_at"] = self.compute_next_run_at(updates["cron_expression"])
        if not updates:
            return task
        return self.update(task, **updates)

    def _validate_bound_app(self, app_id, account_id, owner_type: str):
        """校验定时任务绑定的应用：仅允许绑定归属账号（或平台）下的应用。"""
        from internal.model import App

        if owner_type == "admin":
            app = self.db.session.query(App).filter(App.id == app_id).one_or_none()
        else:
            app = (
                self.db.session.query(App)
                .filter(App.id == app_id, App.account_id == account_id)
                .one_or_none()
            )
        if app is None:
            raise FailException("绑定的应用不存在或不属于当前账号")
        return app.id

    def _validate_admin_agent_binding(self, admin_agent_id, admin_user_id):
        """校验管理端 Agent 存在且归属当前管理员（仅 owner_type='admin' 任务可绑定）。

        绑定语义与 admin_agent 治理一致：Agent 仅创建者可用（设计 §2），
        定时任务不得把他人 Agent 拉入自己的调度。
        """
        from internal.model.admin_agent import AdminAgent

        if not admin_user_id:
            raise FailException("绑定管理端 Agent 需要管理员身份")
        agent = (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.id == admin_agent_id)
            .one_or_none()
        )
        if agent is None:
            raise FailException("管理端 Agent 不存在")
        if str(agent.owner_admin_user_id) != str(admin_user_id):
            raise FailException("管理端 Agent 不属于当前管理员")
        return agent.id

    def get_task(self, task_id, account: Account | None, owner_type: str = "user") -> ScheduleTask:
        task = self.get(ScheduleTask, task_id)
        if task is None:
            raise NotFoundException("定时任务不存在")
        if owner_type == "admin":
            if task.owner_type != "admin":
                raise NotFoundException("定时任务不存在")
        elif account is None or str(task.account_id) != str(account.id):
            raise NotFoundException("定时任务不存在")
        return task

    def list_tasks(
        self,
        account: Account | None,
        page: int,
        page_size: int,
        owner_type: str = "user",
        agent_id=None,
    ) -> tuple[list[ScheduleTask], int]:
        query = self.db.session.query(ScheduleTask)
        if owner_type == "admin":
            query = query.filter(ScheduleTask.owner_type == "admin")
            # ADMIN-P4 T3：按管理端 Agent 维度过滤，实现"某 Agent 的周期任务"视图隔离
            if agent_id is not None:
                query = query.filter(ScheduleTask.admin_agent_id == agent_id)
        else:
            query = query.filter(ScheduleTask.owner_type == "user")
            if account is not None:
                query = query.filter(ScheduleTask.account_id == account.id)
        total = query.count()
        tasks = query.order_by(desc(ScheduleTask.created_at)).offset((page - 1) * page_size).limit(page_size).all()
        return tasks, total

    def delete_task(
        self,
        task_id,
        account: Account | None,
        owner_type: str = "user",
        *,
        retention_days: int | None = None,
        agent_id=None,
    ) -> None:
        task = self.get_task(task_id, account, owner_type=owner_type)
        # 进入平台回收站：快照任务 + 运行记录，物理删除原表，留存期内可在回收站恢复
        from internal.service.recycle_bin_service import RecycleBinService

        deleted = RecycleBinService().delete_resource(
            resource_type="schedule_task",
            resource_id=task.id,
            resource_key=str(task.id),
            resource_name=task.name,
            deleted_by=str(account.id) if account is not None else None,
            deleted_by_type="admin" if owner_type == "admin" else "user",
            retention_days=retention_days,
            agent_id=agent_id,
        )
        if not deleted:
            raise NotFoundException("定时任务不存在")

    def list_runs(
        self, task_id, account: Account | None, page: int, page_size: int, owner_type: str = "user"
    ) -> tuple[list[ScheduleTaskRun], int]:
        self.get_task(task_id, account, owner_type=owner_type)
        query = self.db.session.query(ScheduleTaskRun).filter(ScheduleTaskRun.schedule_task_id == task_id)
        total = query.count()
        runs = query.order_by(desc(ScheduleTaskRun.started_at)).offset((page - 1) * page_size).limit(page_size).all()
        return runs, total

    def scan_due_tasks(self) -> list[ScheduleTask]:
        """扫描到期任务（next_run_at <= now 且 enabled），按到期时间升序保证执行顺序稳定。

        排除归属账号已删除（deleted）或已进回收站锁定（recycled）的任务：
        锁定期间不派发、不产生新数据；账号从回收站恢复后自动重新纳入扫描
        （不改任务 enabled，无需任何还原动作）。
        """
        now = _utcnow_naive()
        blocked_accounts = self.db.session.query(Account.id).filter(
            Account.status.in_(("deleted", "recycled")),
        )
        return self.db.session.query(ScheduleTask).filter(
            ScheduleTask.enabled.is_(True),
            ScheduleTask.next_run_at.isnot(None),
            ScheduleTask.next_run_at <= now,
            ~ScheduleTask.account_id.in_(blocked_accounts),
        ).order_by(ScheduleTask.next_run_at.asc()).limit(50).all()

    def advance_next_run(self, task: ScheduleTask) -> ScheduleTask:
        """系统扫描后推进 next_run_at（跳过 account 校验）"""
        if self.is_once_task(task):
            # 单次任务只执行一次：清空 next_run_at 即可阻止下个 tick 重复扫描
            # （scan_due_tasks 要求 next_run_at 非空）。此处必须保持 enabled=True，
            # 否则 schedule_task_execute 会命中「已停用」分支而跳过本次执行；
            # 执行完成后由 ScheduleExecutionService 归档到回收站。
            return self.update(task, next_run_at=None)
        next_run_at = self.compute_task_next_run(
            task.trigger_type, task.cron_expression, task.interval_config or {}, task.last_run_at or _utcnow_naive()
        )
        return self.update(task, next_run_at=next_run_at)
