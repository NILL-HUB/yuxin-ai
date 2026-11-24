"""创建定时任务工具（对话内创建）。

小钰在对话里帮用户创建「定时/周期/单次」任务：校验参数后调用
``ScheduleTaskService.create_task`` 落库（owner_type="user"），由
celery-beat 的 ``run_scheduled_tasks`` 按 next_run_at 派发执行。

account 获取方式与 ``create_knowledge_base`` / ``host_os`` 一致——由运行时挂载点
通过工厂参数 ``account_id`` 注入当前账号，工具内部再用 ``AccountService`` 加载
真实 ``Account`` 实例（服务层内部依赖 ``account.id``）。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

VALID_TRIGGER_TYPES = ("cron", "interval", "once")
# 与 ScheduleTaskService.validate_interval_config 的 INTERVAL_UNITS 对齐
VALID_INTERVAL_UNITS = ("minute", "hour", "day", "week", "month")


def _context_modes() -> tuple[str, tuple[str, ...]]:
    """执行上下文模式的**单一权威**取值（默认值, 可选集合），来自 ScheduleTaskService。

    不在工具层复写一份字面量：模式集合、默认值与执行分支共用同一份定义，
    避免「工具允许写入的值执行侧不认」。延迟导入避免工具目录加载时拉起服务依赖。
    """
    from internal.service.schedule_task_service import (
        CONTEXT_MODE_ISOLATED,
        CONTEXT_MODES,
    )

    return CONTEXT_MODE_ISOLATED, CONTEXT_MODES


def _load_account(account_id: Any):
    """按账号 ID 加载真实 Account 实例，无法解析/不存在时返回 None。"""
    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        account_uuid = UUID(normalized)
    except (ValueError, TypeError, AttributeError):
        return None
    try:
        from app.http.module import injector
        from internal.service.account_service import AccountService

        return injector.get(AccountService).get_account(account_uuid)
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


def _load_schedule_task_service():
    from app.http.module import injector
    from internal.service.schedule_task_service import ScheduleTaskService

    return injector.get(ScheduleTaskService)


def _normalize_cron_expression(raw: str) -> str:
    """归一化 cron 表达式为平台要求的 6 段（秒 分 时 日 月 周）。

    模型/用户常按业界习惯写 5 段（分 时 日 月 周），此处统一补上秒位 0，
    避免「少一段」直接失败；段数既非 5 也非 6 时原样返回，交由服务层报错。
    """
    parts = str(raw or "").strip().split()
    if len(parts) == 5:
        return "0 " + " ".join(parts)
    return " ".join(parts)


def _build_interval_config(
    *,
    every: int,
    unit: str,
    at_hour: int | None,
    at_minute: int | None,
    day_of_week: int | None,
    day_of_month: int | None,
) -> dict:
    """把工具参数映射为 ScheduleTaskService 期望的 interval_config 结构。"""
    config: dict[str, Any] = {"every": int(every), "unit": unit}
    if unit == "hour" and at_minute is not None:
        config["minutes"] = int(at_minute)
    if unit == "day" and at_hour is not None:
        config["hours"] = int(at_hour)
    if unit == "week" and day_of_week is not None:
        config["day_of_week"] = int(day_of_week)
    if unit == "month" and day_of_month is not None:
        config["day_of_month"] = int(day_of_month)
    return config


class CreateScheduledTaskInput(BaseModel):
    """创建定时任务的输入模型。"""

    name: str = Field(..., description="任务名称，例如「每日行业新闻摘要」")
    prompt: str = Field(
        ...,
        description=(
            "每次触发时要交给助手执行的具体需求，需写成可直接执行的完整指令，"
            "例如「搜索今天的 AI 行业新闻，汇总 3 条要点并发给我」"
        ),
    )
    trigger_type: str = Field(
        "cron",
        description=(
            "触发方式：cron=按 cron 表达式（需 cron_expression）；"
            "interval=按固定间隔（需 interval_every 与 interval_unit）；"
            "once=仅执行一次（需 run_at）"
        ),
    )
    cron_expression: str = Field(
        "",
        description=(
            "cron 表达式，仅在 trigger_type=cron 时必填。平台使用 6 段格式"
            "（秒 分 时 日 月 周，按业务时区解释），例如「0 0 9 * * *」= 每天 09:00、"
            "「0 30 8 * * 1」= 每周一 08:30、「0 0 18 * * 1-5」= 工作日 18:00；"
            "若只写了 5 段（分 时 日 月 周）会自动补秒位 0"
        ),
    )
    interval_every: int = Field(
        0, description="间隔数量（正整数），仅在 trigger_type=interval 时必填"
    )
    interval_unit: str = Field(
        "",
        description=(
            "间隔单位，可选 minute/hour/day/week/month，仅在 trigger_type=interval 时必填"
        ),
    )
    interval_at_hour: int = Field(
        -1, description="unit=day 时的触发小时（0-23），不传则默认 0 点"
    )
    interval_at_minute: int = Field(
        -1, description="unit=hour 时的触发分钟（0-59），不传则默认 0 分"
    )
    interval_day_of_week: int = Field(
        -1, description="unit=week 时的星期（1=周一 ~ 7=周日），不传则默认 1"
    )
    interval_day_of_month: int = Field(
        -1, description="unit=month 时的日期（1-31），不传则默认 1"
    )
    run_at: str = Field(
        "",
        description=(
            "单次执行时刻（ISO 8601，如 2026-10-12T09:00:00），仅在 trigger_type=once 时必填"
        ),
    )
    context_mode: str = Field(
        "",
        description=(
            "执行上下文模式，按用户意图选择，留空=isolated：\n"
            "- isolated：每次执行新建独立会话（适合每日日报、每次要单独查看/汇报的结果）；\n"
            "- reuse_task：首次执行后固定复用一个会话，后续在同一会话里延续上下文"
            "（适合「持续巡检」「持续跟进」「每天在同一个对话里更新」这类需要连续上下文的）；\n"
            "- bound：把结果写进指定的已有会话（用户说「就在这个会话里继续」「汇报到这个会话」时用），"
            "需同时给 target_conversation_id，留空则默认用当前对话所在会话。\n"
            "不确定时用 isolated。"
        ),
    )
    target_conversation_id: str = Field(
        "",
        description=(
            "bound 模式必填：目标会话 id；模型可从当前对话上下文取（工具会自动带上当前会话）。"
            "reuse_task 模式可留空（首次执行自动创建并记住会话）；isolated 模式不要传。"
        ),
    )
    description: str = Field("", description="任务备注，可选")


class CreateScheduledTaskTool(BaseTool):
    """在对话内为用户创建定时任务。"""

    name: str = "create_scheduled_task"
    description: str = (
        "当用户要求「每天/每周/每月定时做某事」「到点提醒我」「N 小时后执行」「帮我盯着并汇报」时调用，"
        "为用户创建定时任务。支持 cron 表达式、固定间隔（分钟/小时/天/周/月）与单次执行；"
        "任务到点后由助手自动执行 prompt 描述的需求。"
        "context_mode 决定每次执行用哪个会话，需按用户意图选择："
        "日报/按次汇报用 isolated（默认）；需要跨次延续上下文的持续巡检/跟进用 reuse_task；"
        "用户说「就在这个会话里继续/汇报到这个会话」用 bound。"
    )
    args_schema: type[BaseModel] = CreateScheduledTaskInput
    account_id: str = ""
    # 当前对话所在的会话 id（运行时由工具装配上下文注入）：bound 模式未显式指定
    # target_conversation_id 时默认落到当前会话——模型本身看不到会话 UUID，
    # 靠它在「就在这个会话里继续」时真正绑到用户眼前这条对话。
    conversation_id: str = ""

    def _run(
        self,
        name: str = "",
        prompt: str = "",
        trigger_type: str = "cron",
        cron_expression: str = "",
        interval_every: int = 0,
        interval_unit: str = "",
        interval_at_hour: int = -1,
        interval_at_minute: int = -1,
        interval_day_of_week: int = -1,
        interval_day_of_month: int = -1,
        run_at: str = "",
        context_mode: str = "",
        target_conversation_id: str = "",
        description: str = "",
        **kwargs: Any,
    ) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        normalized_name = str(name or "").strip()
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            return _fail("缺少任务需求（prompt），请说明每次触发要做什么")

        normalized_trigger = str(trigger_type or "cron").strip().lower()
        if normalized_trigger not in VALID_TRIGGER_TYPES:
            return _fail(
                f"不支持的触发方式：{normalized_trigger}，可选：{list(VALID_TRIGGER_TYPES)}"
            )

        interval_config: dict | None = None
        normalized_cron = str(cron_expression or "").strip()
        normalized_run_at = str(run_at or "").strip()
        if normalized_trigger == "cron":
            if not normalized_cron:
                return _fail("按 cron 触发时必须提供 cron_expression（如「0 0 9 * * *」= 每天 09:00）")
            normalized_cron = _normalize_cron_expression(normalized_cron)
        elif normalized_trigger == "interval":
            normalized_unit = str(interval_unit or "").strip().lower()
            if normalized_unit not in VALID_INTERVAL_UNITS:
                return _fail(
                    f"间隔单位不合法：{normalized_unit or '（空）'}，可选：{list(VALID_INTERVAL_UNITS)}"
                )
            try:
                every = int(interval_every)
            except (TypeError, ValueError):
                return _fail("间隔数量必须是正整数")
            if every < 1:
                return _fail("间隔数量必须是正整数")
            interval_config = _build_interval_config(
                every=every,
                unit=normalized_unit,
                at_hour=None if int(interval_at_hour) < 0 else int(interval_at_hour),
                at_minute=None if int(interval_at_minute) < 0 else int(interval_at_minute),
                day_of_week=None if int(interval_day_of_week) < 0 else int(interval_day_of_week),
                day_of_month=None if int(interval_day_of_month) < 0 else int(interval_day_of_month),
            )
        else:  # once
            if not normalized_run_at:
                return _fail("单次任务必须提供 run_at（ISO 8601 时刻，如 2026-10-12T09:00:00）")

        # 上下文模式：模型给出非法值时回退 isolated 并提示（不阻塞创建）；
        # bound 缺目标会话时用当前对话兜底，仍取不到则明确报错。
        default_mode, valid_modes = _context_modes()
        normalized_context_mode = str(context_mode or "").strip().lower()
        context_warning = ""
        if not normalized_context_mode:
            normalized_context_mode = default_mode
        elif normalized_context_mode not in valid_modes:
            context_warning = (
                f"不支持的上下文模式「{context_mode}」，已按 {default_mode}（每次新会话）创建；"
                f"可选：{list(valid_modes)}"
            )
            normalized_context_mode = default_mode

        normalized_target_conversation_id = str(target_conversation_id or "").strip()
        current_conversation_id = str(
            kwargs.get("conversation_id") or self.conversation_id or ""
        ).strip()
        if normalized_context_mode == "bound" and not normalized_target_conversation_id:
            # 「就在这个会话里继续」：模型不知道会话 UUID，默认落到当前对话会话
            normalized_target_conversation_id = current_conversation_id
            if not normalized_target_conversation_id:
                return _fail(
                    "bound（汇报到指定会话）需要 target_conversation_id："
                    "请从当前对话取会话 id，或把 context_mode 改为 reuse_task / isolated"
                )
        if normalized_target_conversation_id and normalized_context_mode == default_mode:
            return _fail(
                "传了 target_conversation_id 但 context_mode=isolated 语义冲突："
                "要复用会话请设 context_mode=reuse_task，要汇报到指定会话请设 bound"
            )

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法创建定时任务")
        account = _load_account(account_id)
        if account is None:
            return _fail(f"账号不存在或不可用：{account_id}")

        try:
            service = _load_schedule_task_service()
            task = service.create_task(
                account,
                normalized_name or "定时任务",
                normalized_prompt,
                normalized_cron,
                description=str(description or "").strip(),
                owner_type="user",
                trigger_type=normalized_trigger,
                interval_config=interval_config,
                run_at=normalized_run_at or None,
                context_mode=normalized_context_mode,
                target_conversation_id=normalized_target_conversation_id or None,
            )
        except Exception as exc:
            logger.warning(
                "创建定时任务失败 account_id=%s trigger=%s", account_id, normalized_trigger, exc_info=True
            )
            return _fail(f"创建定时任务失败：{exc}")

        return json.dumps(
            {
                "ok": True,
                "task_id": str(getattr(task, "id", "")),
                "name": getattr(task, "name", "") or normalized_name,
                "trigger_type": getattr(task, "trigger_type", normalized_trigger),
                "cron_expression": getattr(task, "cron_expression", "") or "",
                "schedule_text": getattr(task, "cron_humanized", "") or "",
                "next_run_at": str(getattr(task, "next_run_at", "") or ""),
                "context_mode": normalized_context_mode,
                "target_conversation_id": str(
                    getattr(task, "target_conversation_id", "")
                    or normalized_target_conversation_id
                    or ""
                ),
                **({"warning": context_warning} if context_warning else {}),
                "message": "定时任务已创建，可在「定时任务」页查看或调整",
            },
            ensure_ascii=False,
        )


class ListScheduledTasksInput(BaseModel):
    """查询定时任务的输入模型。"""

    status: str = Field(
        "active",
        description="筛选状态：active=启用中、paused=已暂停、all=全部，默认 active",
    )
    limit: int = Field(20, description="最多返回条数，默认 20")


class ListScheduledTasksTool(BaseTool):
    """列出当前用户的定时任务。"""

    name: str = "list_scheduled_tasks"
    description: str = (
        "当用户询问「我有哪些定时任务」「定时任务都设了什么」或需要在创建前确认"
        "是否重复时调用，返回当前账号的定时任务清单（名称、触发规则、下次执行时间、状态）。"
    )
    args_schema: type[BaseModel] = ListScheduledTasksInput
    account_id: str = ""

    def _run(self, status: str = "active", limit: int = 20, **kwargs: Any) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法查询定时任务")
        account = _load_account(account_id)
        if account is None:
            return _fail(f"账号不存在或不可用：{account_id}")

        normalized_status = str(status or "active").strip().lower()
        if normalized_status not in {"active", "paused", "all"}:
            normalized_status = "active"
        try:
            normalized_limit = max(1, min(int(limit or 20), 100))
        except (TypeError, ValueError):
            normalized_limit = 20

        try:
            service = _load_schedule_task_service()
            tasks, _total = service.list_tasks(
                account,
                1,
                normalized_limit,
                owner_type="user",
            )
        except Exception as exc:
            logger.warning("查询定时任务失败 account_id=%s", account_id, exc_info=True)
            return _fail(f"查询定时任务失败：{exc}")

        items = []
        for task in tasks or []:
            task_status = getattr(task, "status", "") or ""
            if normalized_status != "all" and task_status != normalized_status:
                continue
            items.append(
                {
                    "task_id": str(getattr(task, "id", "")),
                    "name": getattr(task, "name", "") or "",
                    "prompt": (getattr(task, "prompt", "") or "")[:200],
                    "trigger_type": getattr(task, "trigger_type", "") or "",
                    "schedule_text": getattr(task, "cron_humanized", "") or "",
                    "context_mode": getattr(task, "context_mode", "") or "isolated",
                    "status": task_status,
                    "next_run_at": str(getattr(task, "next_run_at", "") or ""),
                }
            )
        return json.dumps({"ok": True, "total": len(items), "tasks": items}, ensure_ascii=False)


class UpdateScheduledTaskInput(BaseModel):
    """修改定时任务的输入模型。

    只有显式给出的字段才会被修改（未给/空串表示保持原值），避免模型"顺手"把
    没提到的字段清空。
    """

    task_id: str = Field(..., description="要修改的任务 id（先用 list_scheduled_tasks 获取）")
    name: str = Field("", description="新的任务名称；留空表示不改")
    prompt: str = Field("", description="新的执行内容；留空表示不改")
    cron_expression: str = Field(
        "",
        description="新的 cron 表达式（6 段：秒 分 时 日 月 周）；留空表示不改。只改内容不改频率时留空",
    )
    enabled: bool | None = Field(
        None, description="启用/停用该任务；留空表示不改"
    )
    context_mode: str = Field(
        "",
        description=(
            "改成新的上下文模式（isolated/reuse_task/bound），留空表示不改。"
            "isolated=每次新会话；reuse_task=复用同一会话；bound=汇报到 target_conversation_id 指定会话"
        ),
    )
    target_conversation_id: str = Field(
        "",
        description="bound 模式的目标会话 id；留空表示不改/默认当前对话会话（仅 context_mode=bound 时有意义）",
    )


class UpdateScheduledTaskTool(BaseTool):
    """修改当前用户已有的定时任务（改内容 / 改频率 / 启停）。"""

    name: str = "update_scheduled_task"
    description: str = (
        "当用户要求**调整已有定时任务**时调用：改执行内容、改执行频率（cron）、"
        "改名或启用/停用。只能改用户自己的任务。"
        "纪律：① 改之前先用 list_scheduled_tasks 确认目标任务的 id 与现状；"
        "② 只传需要改的字段（未传的字段保持不变）；"
        "③ 改完向用户复述「改前 → 改后」并说明下次执行时间。"
    )
    args_schema: type[BaseModel] = UpdateScheduledTaskInput
    account_id: str = ""
    # 当前对话会话 id（装配上下文注入）：改 bound 且未给目标时默认落到当前会话
    conversation_id: str = ""

    def _run(
        self,
        task_id: str = "",
        name: str = "",
        prompt: str = "",
        cron_expression: str = "",
        enabled: bool | None = None,
        context_mode: str = "",
        target_conversation_id: str = "",
        **kwargs: Any,
    ) -> str:
        def _fail(message: str) -> str:
            return json.dumps({"ok": False, "error": message}, ensure_ascii=False)

        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _fail("缺少当前账号信息，无法修改定时任务")
        normalized_task_id = str(task_id or "").strip()
        if not normalized_task_id:
            return _fail("缺少任务 id：请先用 list_scheduled_tasks 查出要修改的任务")
        account = _load_account(account_id)
        if account is None:
            return _fail(f"账号不存在或不可用：{account_id}")

        # 归一：空串/纯空白视为"不改"
        normalized_cron = _normalize_cron_expression(str(cron_expression or "")) if str(cron_expression or "").strip() else ""
        updates: dict[str, Any] = {}
        if str(name or "").strip():
            updates["name"] = str(name).strip()
        if str(prompt or "").strip():
            updates["prompt"] = str(prompt).strip()
        if normalized_cron:
            updates["cron_expression"] = normalized_cron
        if enabled is not None:
            updates["enabled"] = bool(enabled)
        normalized_context_mode = str(context_mode or "").strip().lower()
        normalized_target_conversation_id = str(target_conversation_id or "").strip()
        if normalized_context_mode:
            _, valid_modes = _context_modes()
            if normalized_context_mode not in valid_modes:
                return _fail(
                    f"不支持的上下文模式：{normalized_context_mode}，"
                    f"可选：{list(valid_modes)}"
                )
            updates["context_mode"] = normalized_context_mode
            if (
                normalized_context_mode == "bound"
                and not normalized_target_conversation_id
            ):
                normalized_target_conversation_id = str(
                    kwargs.get("conversation_id") or self.conversation_id or ""
                ).strip()
        if normalized_target_conversation_id:
            updates["target_conversation_id"] = normalized_target_conversation_id
        if not updates:
            return _fail("没有需要修改的字段：请给出新的名称、内容、cron 或启用状态")

        try:
            service = _load_schedule_task_service()
            task = service.get_task(UUID(normalized_task_id), account, owner_type="user")
            if task is None:
                return _fail("定时任务不存在，或不属于当前账号")
            before = {
                "name": getattr(task, "name", "") or "",
                "prompt": (getattr(task, "prompt", "") or "")[:200],
                "cron_expression": getattr(task, "cron_expression", "") or "",
                "cron_humanized": getattr(task, "cron_humanized", "") or "",
                "enabled": bool(getattr(task, "enabled", False)),
                "context_mode": getattr(task, "context_mode", "") or "isolated",
                "target_conversation_id": str(
                    getattr(task, "target_conversation_id", "") or ""
                ),
                # 撤销恢复要连下次执行时间一起回到改前口径
                "next_run_at": str(getattr(task, "next_run_at", "") or ""),
            }
            updated = service.update_task(
                UUID(normalized_task_id),
                account,
                owner_type="user",
                **updates,
            )
            # B-7 单槽撤销：修改类动作复用改前快照，一键恢复到修改前设置
            from internal.service.agent_undo_service import register_best_effort

            register_best_effort(
                account.id,
                action_type="schedule_task_update",
                target_type="schedule_task",
                target_id=normalized_task_id,
                summary=f"修改了定时任务「{before['name']}」",
                before_snapshot=dict(before),
            )
        except ValueError:
            return _fail("任务 id 格式不正确（需要 UUID）")
        except Exception as exc:
            logger.warning("修改定时任务失败 task_id=%s", normalized_task_id, exc_info=True)
            return _fail(f"修改定时任务失败：{exc}")

        after = {
            "name": getattr(updated, "name", "") or "",
            "prompt": (getattr(updated, "prompt", "") or "")[:200],
            "cron_expression": getattr(updated, "cron_expression", "") or "",
            "cron_humanized": getattr(updated, "cron_humanized", "") or "",
            "enabled": bool(getattr(updated, "enabled", False)),
            "context_mode": getattr(updated, "context_mode", "") or "isolated",
            "target_conversation_id": str(
                getattr(updated, "target_conversation_id", "") or ""
            ),
            "next_run_at": str(getattr(updated, "next_run_at", "") or ""),
        }
        return json.dumps(
            {"ok": True, "task_id": normalized_task_id, "before": before, "after": after},
            ensure_ascii=False,
        )

    async def _arun(
        self,
        task_id: str = "",
        name: str = "",
        prompt: str = "",
        cron_expression: str = "",
        enabled: bool | None = None,
        context_mode: str = "",
        target_conversation_id: str = "",
        **kwargs: Any,
    ) -> str:
        return self._run(
            task_id=task_id,
            name=name,
            prompt=prompt,
            cron_expression=cron_expression,
            enabled=enabled,
            context_mode=context_mode,
            target_conversation_id=target_conversation_id,
            **kwargs,
        )


def create_scheduled_task(**kwargs: Any) -> BaseTool:
    """工厂函数：返回创建定时任务的 LangChain 工具。"""
    return CreateScheduledTaskTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )


def list_scheduled_tasks(**kwargs: Any) -> BaseTool:
    """工厂函数：返回查询定时任务的 LangChain 工具。"""
    return ListScheduledTasksTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )


def update_scheduled_task(**kwargs: Any) -> BaseTool:
    """工厂函数：返回修改定时任务的 LangChain 工具。"""
    return UpdateScheduledTaskTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
