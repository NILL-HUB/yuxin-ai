"""审批确认后的「续跑」分发（阶段 2 轨道的复活半）。

见计划 `docs/superpowers/plans/2026-10-04-approval-center-stage1.md` 阶段 2。

**触发双保险**（杜绝同一工具重复执行）：
1. 开关 `approval_suspend_resume.enabled`（admin 全局控制配置优先、env 兜底、默认关）；
2. 该确认 `resume_context.suspended` 为真（**由挂起实现置位**，阶段 2b 的最后一块）。

挂起实现落地前条件 2 恒不成立，本服务**恒为惰性**——与现有「Agent 阻塞等待确认」
行为并存也不会重复执行。续跑方式：以「内部续跑指令」重入 `AssistantAgentService.chat()`，
并注入 `pre_authorized_tools=[已确认工具]` 使 Agent 直接执行；会话若开启
LangGraph checkpoint（`agent_checkpoint` 全局控制配置），同 thread_id 续跑不重放已完成工具。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from injector import inject

from pkg.sqlalchemy import SQLAlchemy
from internal.lib.task_query_display import display_task_query
from .base_service import BaseService

logger = logging.getLogger(__name__)

FLAG_SECTION = "approval_suspend_resume"
ENV_FLAG = "APPROVAL_SUSPEND_RESUME_ENABLED"
_TRUTHY = ("1", "true", "yes", "on")


def _build_resume_req(conversation_id: str, directive: str):
    """构造 chat() 所需的 duck-type 请求（字段对象带 .data，与路由层一致）。"""
    from types import SimpleNamespace

    def _field(raw, default=None):
        return SimpleNamespace(data=raw if raw is not None else default)

    return SimpleNamespace(
        query=_field(directive),
        conversation_id=_field(conversation_id),
        image_urls=_field([]),
        reasoning_effort=_field(""),
        device_id=None,
    )


@inject
class ApprovalResumeService(BaseService):
    """审批续跑分发：条件双保险，任何异常都不上抛（确认本身已完成）。"""

    def __init__(self, db: SQLAlchemy = None):
        self.db = db

    @staticmethod
    def _truthy(value) -> bool:
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in _TRUTHY

    def is_enabled(self) -> bool:
        """开关读取：admin 全局控制配置优先、env 兜底、默认关（fail-safe 为关）。"""
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            cfg = GlobalControlConfigService().get_config(FLAG_SECTION) or {}
            if "enabled" in cfg:
                return self._truthy(cfg.get("enabled"))
        except Exception:
            logger.debug("读取审批续跑开关失败，回退 env", exc_info=True)
        return self._truthy(os.getenv(ENV_FLAG))

    def maybe_resume(self, confirmation: Any) -> dict:
        """确认后尝试续跑；条件不足即跳过。返回 {resumed, reason}。"""
        try:
            context = dict(getattr(confirmation, "resume_context", None) or {})
            if not self._truthy(context.get("suspended")):
                return {"resumed": False, "reason": "not_suspended"}
            tool_name = str(getattr(confirmation, "tool_name", "") or "").strip()
            # 子代理掌控链路：复活原子代理（保留任务语义），不重开主对话轮。
            # subagent_id 由 FunctionCallAgent 挂起时经 AgentConfig 写入 resume_context。
            # **不受全局开关限制**：挂起语义是「本轮暂停、工具未执行」，复活不会
            # 重复执行；而下方主 chat 重入会重放整轮，才需要开关兜底。
            subagent_id = str(context.get("subagent_id") or "").strip()
            if subagent_id:
                return self._resume_subagent(subagent_id, tool_name)
            if not self.is_enabled():
                return {"resumed": False, "reason": "disabled"}
            conversation_id = str(getattr(confirmation, "conversation_id", "") or "").strip()
            if not conversation_id or not tool_name:
                return {"resumed": False, "reason": "missing_context"}
            directive = self.build_directive(
                tool_name=tool_name,
                tool_input=dict(getattr(confirmation, "tool_input", None) or {}),
                user_query=str(context.get("user_query") or ""),
            )
            self._dispatch(
                confirmation,
                conversation_id=conversation_id,
                tool_name=tool_name,
                directive=directive,
            )
            return {"resumed": True}
        except Exception:
            logger.warning("审批续跑分发失败", exc_info=True)
            return {"resumed": False, "reason": "error"}

    @staticmethod
    def _resume_subagent(subagent_id: str, tool_name: str) -> dict:
        """复活子代理：同一 subagent_id 续跑，注入已确认工具为预授权。"""
        try:
            from app.http.module import injector

            from internal.service.subagent_control_service import SubagentControlService

            try:
                service = injector.get(SubagentControlService)
            except Exception:  # noqa: BLE001 - 未注册时直接构造（无状态，Redis 全局）
                service = SubagentControlService()
            result = service.resume(
                subagent_id,
                pre_authorized_tools=[tool_name] if tool_name else [],
            )
            if result.get("ok"):
                logger.info(
                    "审批确认，子代理已复活 subagent=%s tool=%s", subagent_id, tool_name
                )
                return {"resumed": True, "reason": "subagent"}
            return {
                "resumed": False,
                "reason": str(result.get("error") or "subagent_unavailable"),
            }
        except Exception:
            logger.warning("子代理复活失败 subagent=%s", subagent_id, exc_info=True)
            return {"resumed": False, "reason": "error"}

    @staticmethod
    def build_directive(
        *, tool_name: str, tool_input: dict[str, Any] | None = None, user_query: str = ""
    ) -> str:
        """续跑指令：明确「已批准的工具 + 参数」，避免 Agent 重新猜任务。

        只写「继续完成上一轮任务」不够：历史实现把注入的记忆摘要当成了 user_query，
        Agent 看不到原始诉求，会回头问用户要做什么，审批等于白批。
        """
        from internal.core.agent.user_progress import resolve_tool_label

        label = resolve_tool_label(tool_name)
        args = json.dumps(tool_input or {}, ensure_ascii=False, sort_keys=True)
        query = display_task_query(user_query)
        directive = (
            f"（系统）用户已在审批中心确认执行「{label}」。"
            f"请立即调用工具 `{tool_name}` 完成该操作，参数：{args}。"
            "不要再询问用户，也不要重新规划其他任务。"
        )
        if query:
            directive += f"原始诉求：{query[:200]}"
        return directive

    def _dispatch(
        self,
        confirmation: Any,
        *,
        conversation_id: str,
        tool_name: str,
        directive: str,
    ) -> None:
        """后台线程重入 chat()（内部续跑指令 + 预授权工具），消费生成器驱动整轮执行。"""
        account_id = getattr(confirmation, "owner_account_id", None)

        def _run() -> None:
            try:
                from internal.lib.runtime_context import app_session_scope

                with app_session_scope():
                    from app.http.module import injector
                    from internal.model import Account
                    from internal.service.assistant_agent_service import (
                        AssistantAgentService,
                    )

                    service = injector.get(AssistantAgentService)
                    account = service.get(Account, account_id)
                    if account is None:
                        logger.warning("审批续跑跳过：账号不存在 account=%s", account_id)
                        return
                    req = _build_resume_req(conversation_id, directive)
                    for _event in service.chat(req, account, pre_authorized_tools=[tool_name]):
                        pass
                    logger.info("审批续跑完成 conversation=%s tool=%s", conversation_id, tool_name)
            except Exception:
                logger.warning("审批续跑执行失败 conversation=%s", conversation_id, exc_info=True)

        from internal.service.model_failover_context import propagate_context

        threading.Thread(target=propagate_context(_run), daemon=True).start()
