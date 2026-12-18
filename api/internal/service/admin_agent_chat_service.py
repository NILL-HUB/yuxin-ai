"""管理端 Agent 对话编排（设计 §6.1：新建独立链路）。

链路：解析 principal（三重交集实时重算）→ 取/建会话 → 落 user 消息 →
构造系统提示词 → 装配板块工具 → 工具循环 → 落库 → SSE 帧。

为什么手写循环而不用用户端 `FunctionCallAgent`：后者依赖用户域
`AgentConfig` + `app/account` 上下文与 LangGraph 状态机（含知识库、记忆、
确认流等用户域节点）。复用会把用户域语义带进管理端链路，而设计 §6.1 的
前提正是"两条链路不交叉"。此处只需要「LLM ⇄ 板块工具」两节点，故显式实现
并有轮次上限保护。

SSE 帧格式与用户端一致（`event: <name>\ndata:<json>\n\n`），便于复用
`support._sse_response`。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Generator

from injector import inject

from internal.core.admin_agent_budget import AdminAgentBudgetExceeded
from internal.entity.admin_agent_chat_entity import (
    AdminAgentChatEvent,
    AdminAgentMessageRole,
)
from internal.entity.admin_agent_entity import AdminAgentPrincipal
from internal.entity.memory_recall_entity import MemoryRecallOutcome
from internal.exception import CustomException, FailException
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

# 工具循环上限：防 LLM 陷入"反复调同一工具"烧钱（预算闸门属 P4）
MAX_TOOL_ITERATIONS = 6

FEATURE_KEY = "admin_agent"


# 必须带 @inject（否则 `a._get_service(AdminAgentChatService)` 运行时 CallError）
@inject
@dataclass
class AdminAgentChatService:
    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 主链路
    # ------------------------------------------------------------------

    def chat(
        self,
        *,
        agent_id,
        admin_user_id,
        admin_permissions,
        query: str,
        conversation_id=None,
        trigger: str = "chat",
        schedule_run_id=None,
        cancel_check=None,
    ) -> Generator[str, None, None]:
        """管理端 Agent 对话入口：强制平台计费归因后委托主链路实现。

        管理端 Agent 是平台治理能力（不计入任何用户账单），但 LLM 层的平台
        成本事件（account_id=NULL）仍需知道触发来源；``trigger_kind=platform``
        保证即使嵌套调用带了账号上下文也绝不扣用户。
        """
        from internal.service.model_failover_context import model_failover_scope

        with model_failover_scope(
            account_id=None,
            conversation_id=conversation_id,
            invoke_from="admin_agent",
            entrypoint="admin_agent",
            trigger_kind="platform",
            activity_kind="admin_agent_run",
            activity_id=str(schedule_run_id or conversation_id or "") or None,
        ):
            yield from self._chat_impl(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
                query=query,
                conversation_id=conversation_id,
                trigger=trigger,
                schedule_run_id=schedule_run_id,
                cancel_check=cancel_check,
            )

    def _chat_impl(
        self,
        *,
        agent_id,
        admin_user_id,
        admin_permissions,
        query: str,
        conversation_id=None,
        trigger: str = "chat",
        schedule_run_id=None,
        cancel_check=None,
    ) -> Generator[str, None, None]:
        """执行一轮对话，逐帧 yield SSE 字符串。

        本链路**所有可预期失败都以 `event: error` 帧结束**，不逃出生成器：
        逃出的异常会被 `support._sse_response` 的通用兜底捕获，改用另一套
        payload 结构（`event: <failure_event>` + `observation`），本链路的
        error 帧契约（`{"error": ...}`）就此丢失，客户端表现为断流或双帧冲突。
        """
        text = str(query or "").strip()
        if not text:
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": "消息不能为空"})
            return
        if cancel_check is not None and cancel_check():
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": "对话已取消"})
            return

        # 预初始化：`except Exception` 分支要记录 agent_id，若身份解析阶段就抛错，
        # 直接引用 `principal.agent_id` 会 UnboundLocalError（历史缺陷）。
        principal: AdminAgentPrincipal | None = None
        # 运行台账：principal/会话就绪后创建，所有退出路径都要落终态。
        run = None
        usage_state: dict = {"tokens": 0}
        # 工具事件在循环**进行中**逐条累加（供 assistant 落库）并即时 yield 帧，
        # 而不是等循环结束再一次性补帧——否则最长 6 轮期间客户端只见 keep-alive。
        tool_events: list[dict] = []
        answer = ""
        # try 边界覆盖**全链路**：身份解析 → 会话解析 → 落 user 消息 → MESSAGE 帧
        # → Agent 加载 → 工具装配 → 提示词构造 → 模型获取 → 工具循环。
        # `get_principal` 的 PermissionError（非属主/已停用）与
        # `_resolve_conversation` 的 NotFoundException/ForbiddenException
        # 同样是本链路可预期失败，落在 try 之外就会以另一套结构收尾。
        try:
            principal = self.get_principal(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                admin_permissions=admin_permissions,
            )
            if principal is None:
                raise FailException("Agent 不存在或不可用")

            conversation = self._resolve_conversation(
                admin_agent_id=principal.agent_id,
                admin_user_id=admin_user_id,
                conversation_id=conversation_id,
                title=text[:50],
            )
            yield self._frame(
                AdminAgentChatEvent.MESSAGE, {"conversation_id": str(conversation.id)}
            )

            self.append_message(
                conversation_id=conversation.id,
                role=AdminAgentMessageRole.USER.value,
                content=text,
            )
            # 运行台账只做投影，失败不得中断对话。
            run = self._start_run(
                agent_id=principal.agent_id,
                admin_user_id=principal.admin_user_id,
                conversation_id=conversation.id,
                trigger=trigger,
                schedule_run_id=schedule_run_id,
            )

            agent = self._load_agent(principal.agent_id, admin_user_id)
            budget_config = getattr(agent, "budget_config", None) or {}
            # 预算闸门（ADMIN-P4 T2）：对话是"让 Agent 动手"的一类入口，进入
            # 模型/工具循环前先校验并累计周期用量。超限抛
            # `AdminAgentBudgetExceeded`，由下方 except 分支转 error 帧。
            self._budget_gate().check_and_record(
                str(principal.agent_id),
                budget_config,
            )
            # 单次唤醒 token 硬顶（ADMIN-P4 T6）：`per_run_tokens` 是**本次唤醒**
            # 的硬上限，语义不同于日/月周期额度——周期额度在入口一次性校验，
            # 单次额度在工具循环内逐轮校验并即时中断。解析失败回落 0（= 不限制）。
            try:
                per_run_limit = int(budget_config.get("per_run_tokens") or 0)
            except (TypeError, ValueError, AttributeError):
                per_run_limit = 0
            tools = self._build_tools(principal)
            # 记忆读回（ADMIN-P3c-2）：admin/Agent 主体召回，fail-open。
            # 召回复用 P3b 已主体化的读路径（retriever/digest），此处只构造 admin
            # 主体键并注入提示词。两道防线（方法内吞错 + 调用点兜底）：记忆是增强项，
            # 任何失败都不得让整轮对话以 error 帧结束。
            try:
                memory_recall = self._recall_memory(
                    admin_user_id=principal.admin_user_id,
                    agent_id=principal.agent_id,
                    query=text,
                    conversation_id=str(conversation.id),
                )
            except Exception:
                logger.warning("管理端 Agent 记忆召回失败，静默降级", exc_info=True)
                memory_recall = MemoryRecallOutcome()
            # 命中机密记忆（身份证/手机号/密码等）且未获授权：先发结构化确认卡片。
            # payload 形状与用户端同源（MemoryRecallOutcome.confirmation_payload），
            # 事件名走 admin 侧枚举（两条链路契约独立，不共用 QueueEvent）。
            # 模糊提问澄清优先于机密确认（同用户端）：判不出指哪件事时既不要
            # 注入记忆正文，也不要顺手要机密授权，否则用户会同时看到两张卡。
            clarify_hint = ""
            if memory_recall.needs_clarify:
                clarify = memory_recall.clarify_payload()
                labels = [str(o.get("label") or "") for o in clarify.get("options") or []]
                clarify_hint = (
                    "用户这句话指代不明，记忆里有多件可能相关的事。"
                    "本轮**先反问确认**，不要猜着回答：用一句话问清他指的是哪件事，"
                    "并列出这两个选项：" + " / ".join(labels) + "。"
                )
                yield self._frame(
                    AdminAgentChatEvent.MEMORY_CLARIFY_REQUIRED, clarify
                )
            elif memory_recall.needs_confirmation:
                yield self._frame(
                    AdminAgentChatEvent.MEMORY_CONFIRMATION_REQUIRED,
                    memory_recall.confirmation_payload(),
                )
            system_prompt = self._build_system_prompt(
                principal,
                getattr(agent, "prompt_key", None),
                memory_text=(chr(10) * 2).join(
                    part for part in (memory_recall.text, clarify_hint) if part
                ),
                remaining_run_tokens=per_run_limit,
            )
            llm = self._build_model()
            # 迭代工具循环生成器：每拿到一个 ("tool", event) 就立刻落库并推 TOOL
            # 帧（"边跑边推"），最后一帧 ("answer", text) 作为最终答复。循环最长
            # 6 轮，若等循环结束再一次性补帧，客户端在此期间只见 keep-alive。
            # L1：token 累计容器按调用创建（本服务是 injector 单例，不可挂 self）
            # 已在方法入口预初始化，供异常路径读取已消耗 token。
            # L1：把本轮累计 token 写回预算闸门——放 finally，保证工具循环因
            # 超轮次上限或未来单次预算中断（提前退出循环）时已消耗的 token
            # 仍被记账，否则成本统计会漏掉中断那一段。执行次数已在入口
            # `check_and_record` 记过，此处传 `executions_delta=0` 避免翻倍。
            try:
                for kind, payload in self._run_tool_loop(
                    llm=llm,
                    system_prompt=system_prompt,
                    history=self._history_for(conversation.id),
                    tools=tools,
                    usage_state=usage_state,
                    per_run_limit=per_run_limit,
                    cancel_check=cancel_check,
                    on_tool=lambda event: self.append_message(
                        conversation_id=conversation.id,
                        role=AdminAgentMessageRole.TOOL.value,
                        content=json.dumps(event, ensure_ascii=False),
                        tool_calls=[event],
                    ),
                ):
                    if kind == "tool":
                        tool_events.append(payload)
                        yield self._frame(AdminAgentChatEvent.TOOL, payload)
                    else:
                        answer = str(payload or "")
            finally:
                self._budget_gate().record_usage(
                    str(principal.agent_id),
                    getattr(agent, "budget_config", None) or {},
                    tokens=int(usage_state.get("tokens") or 0),
                    executions_delta=0,
                )
        except FailException as exc:
            # 业务结论（含工具循环超轮次不收敛）：统一以 error 帧结束，不上抛
            self._fail_run(run, exc)
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": str(exc)})
            return
        except CustomException as exc:
            # NotFound/Forbidden/Validate 等同族：同样转 error 帧（HTTP 层保持
            # 200 + text/event-stream，客户端据帧内容判定失败）。
            self._fail_run(run, exc)
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": str(exc)})
            return
        except PermissionError as exc:
            # 非属主/已停用 Agent（AdminAgentService 契约）
            self._fail_run(run, exc)
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": str(exc)})
            return
        except AdminAgentBudgetExceeded as exc:
            # 预算闸门拒绝（ADMIN-P4 T2）：额度耗尽不是链路故障，原样透出
            # 闸门文案（管理员据此知道"哪个周期额度用完"），不得被兜底的
            # `except Exception` 改写成"对话失败：…"。
            self._fail_run(run, exc)
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": str(exc)})
            return
        except Exception as exc:
            logger.exception(
                "管理端 Agent 对话失败 agent_id=%s",
                getattr(principal, "agent_id", None),
            )
            self._fail_run(run, exc)
            yield self._frame(AdminAgentChatEvent.ERROR, {"error": f"对话失败：{exc}"})
            return

        self.append_message(
            conversation_id=conversation.id,
            role=AdminAgentMessageRole.ASSISTANT.value,
            content=answer,
            tool_calls=[e["call"] for e in tool_events],
        )
        self._finish_run(
            run,
            status="success",
            tokens=int(usage_state.get("tokens") or 0),
            summary={"tools": len(tool_events), "answer_chars": len(answer)},
        )
        # 对话后写入记忆（ADMIN-P3c-2）：异步 + 吞错，不影响已产出的答复。
        try:
            self._write_memory(
                admin_user_id=principal.admin_user_id,
                agent_id=principal.agent_id,
                query=text,
                ai_response=answer,
                conversation_id=str(conversation.id),
            )
        except Exception:
            logger.warning("管理端 Agent 记忆写入失败，静默降级", exc_info=True)
        yield self._frame(AdminAgentChatEvent.ANSWER, {"answer": answer})
        yield self._frame(AdminAgentChatEvent.END, {})

    # ------------------------------------------------------------------
    # 运行台账（失败不阻断对话）
    # ------------------------------------------------------------------

    def _run_service(self):
        from internal.service.admin_agent_run_service import AdminAgentRunService

        return AdminAgentRunService(db=self.db)

    def _start_run(
        self,
        *,
        agent_id,
        admin_user_id,
        conversation_id,
        trigger: str,
        schedule_run_id=None,
    ):
        try:
            return self._run_service().start(
                agent_id=agent_id,
                admin_user_id=admin_user_id,
                trigger=trigger,
                conversation_id=conversation_id,
                schedule_run_id=schedule_run_id,
            )
        except Exception:
            logger.warning("创建管理端 Agent 运行记录失败", exc_info=True)
            return None

    def _fail_run(self, run, exc: Exception) -> None:
        if run is None:
            return
        try:
            self._run_service().finish(
                run,
                status="failed",
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
        except Exception:
            logger.warning("写入管理端 Agent 失败运行记录失败", exc_info=True)

    def _finish_run(self, run, *, status: str, tokens: int = 0, summary=None) -> None:
        if run is None:
            return
        try:
            self._run_service().finish(
                run,
                status=status,
                tokens=tokens,
                summary=summary or {},
            )
        except Exception:
            logger.warning("写入管理端 Agent 运行记录失败", exc_info=True)

    # ------------------------------------------------------------------
    # 工具循环
    # ------------------------------------------------------------------

    def _run_tool_loop(
        self,
        *,
        llm,
        system_prompt: str,
        history,
        tools,
        on_tool,
        usage_state: dict,
        per_run_limit: int = 0,
        cancel_check=None,
    ) -> Generator[tuple[str, Any], None, None]:
        """驱动「LLM ⇄ 板块工具」循环（**生成器**）。

        逐次产出 ``("tool", event)``（每完成一次工具调用即产出），使调用方
        得以在循环进行中即时推帧；收敛后产出 ``("answer", text)`` 收尾。

        每轮 LLM 响应的 token 用量累计到**调用局部**的 ``usage_state["tokens"]``
        （不挂 self：本服务是 injector 单例，并发对话会互相覆盖），
        供 ``chat`` 写回预算闸门。

        ``per_run_limit``（ADMIN-P4 T6）：本次唤醒的单次 token 硬顶，>0 时每轮
        累计后即校验，达到/超过即抛 ``FailException`` 中断循环——区别于入口
        一次性校验的日/月周期额度，这是**循环内**的即时止损。
        """
        from langchain_core.messages import SystemMessage, ToolMessage
        from pydantic import ValidationError

        from internal.core.agent.usage_utils import extract_token_usage

        usage_state["tokens"] = 0
        messages: list[Any] = [SystemMessage(content=system_prompt), *history]
        tools_by_name = {tool.name: tool for tool in tools}
        bound = llm.bind_tools(tools) if tools else llm

        for _ in range(MAX_TOOL_ITERATIONS):
            if cancel_check is not None and cancel_check():
                raise FailException("对话已取消")
            ai = bound.invoke(messages)
            usage = extract_token_usage(ai)
            if usage:
                usage_state["tokens"] += int(usage.get("total_tokens") or 0)
            if per_run_limit and usage_state["tokens"] >= per_run_limit:
                raise FailException(
                    "本次唤醒已达单次 token 上限"
                    f"（{usage_state['tokens']}/{per_run_limit}），已中断"
                )
            messages.append(ai)
            calls = list(getattr(ai, "tool_calls", None) or [])
            if not calls:
                yield ("answer", str(getattr(ai, "content", "") or ""))
                return

            for call in calls:
                name = str(call.get("name") or "")
                tool = tools_by_name.get(name)
                if tool is None:
                    result = json.dumps({"ok": False, "error": f"未知工具：{name}"}, ensure_ascii=False)
                else:
                    try:
                        from internal.core.agent.tool_runtime import invoke_tool

                        result = invoke_tool(
                            tool,
                            call.get("args") or {},
                            tool_name=name,
                            tool_call_id=str(call.get("id") or ""),
                        )
                    except ValidationError as exc:
                        # langchain `BaseTool.run` 在**进入 `_run` 之前**先用
                        # `args_schema` 校验入参；校验失败抛 `ValidationError`，
                        # 工具 `_run` 内的 try 拦不到。它是"入参不合法"这一**业务
                        # 结论**（如 action 缺失 / payload 非 dict），必须转成可读
                        # 结果回给模型据实改正重试，不得中断整轮对话。此处只捕获
                        # `ValidationError`，不放宽为 `except Exception`——真正的
                        # 编程缺陷仍应上抛，否则会被静默吞掉。
                        result = json.dumps(
                            {
                                "ok": False,
                                "board": name.removeprefix("admin_"),
                                "error": f"入参不合法: {exc}",
                            },
                            ensure_ascii=False,
                            default=str,
                        )
                # 与主对话链同一上限：`audit.list` 等板块动作可能一次返回数千条，
                # 原样进上下文会让 prompt 爆到 125 万 tokens（2026-11-20 实测）。
                from internal.lib.tool_result_limits import clamp_tool_result

                clamped = clamp_tool_result(result, tool_name=name)
                event = {
                    "call": {"name": name, "args": call.get("args") or {}, "id": call.get("id") or ""},
                    "result": clamped,
                }
                on_tool(event)
                messages.append(
                    ToolMessage(
                        content=clamped,
                        tool_call_id=call.get("id") or "",
                        name=name,
                    )
                )
                yield ("tool", event)
        raise FailException(
            f"Agent 工具调用超过 {MAX_TOOL_ITERATIONS} 轮仍未收敛，已中止（疑似循环）"
        )

    # ------------------------------------------------------------------
    # 可替换点（测试替换，避免真实 LLM / DB / 提示词）
    # ------------------------------------------------------------------

    def _budget_gate(self):
        """预算闸门（ADMIN-P4 T2，测试可替换为抛错的替身）。"""
        from internal.core.admin_agent_budget import AdminAgentBudgetGate

        return AdminAgentBudgetGate()

    def _build_model(self):
        from internal.service.language_model_service import LanguageModelService

        # 管理端 Agent 不再拥有独立的公共 AI 模型绑定项：与用户端主对话复用同一
        # 解析链（assistant_agent 绑定 → 档位池兜底），记账标签仍保留 admin_agent
        # 以写入平台成本事件（feature_billable 缺行 = 不扣任何用户）。
        llm = LanguageModelService.get_feature_model("assistant_agent")
        return LanguageModelService.bind_billing_feature_key(llm, FEATURE_KEY)

    def _build_tools(self, principal: AdminAgentPrincipal):
        from internal.service.admin_agent_board_tools import BoardToolExecutor
        from internal.service.admin_agent_chat_tools import build_board_tools
        from internal.service.admin_agent_execution_service import (
            AdminAgentExecutionService,
        )

        # 协作者必须是 **AdminAgentExecutionService**（有 `run(principal,
        # board=, action=, payload=)`），不是 `BoardToolExecutor`（只有
        # `assert_allowed` / `requires_draft` / `execute`，**没有 `run`**）。
        # 传错会在第一次工具调用时抛 AttributeError，使整轮对话以 error 帧结束。
        execution = AdminAgentExecutionService(
            board_executor=BoardToolExecutor(),
            draft_service=self._build_draft_service(),
            audit_log_service=self._build_audit_service(),
        )
        tools = build_board_tools(execution, principal)

        # ADMIN-P5 MCP 动态身份注入（设计 §7.2）：与用户端同一全局配置
        # （ASSISTANT_MCP_BINDINGS，assistant_agent_service.py 同源），对每个
        # binding **副本**注入 _principal_token 后装配。MCP server 侧凭签名
        # 还原 principal，再做与 L1 相同的权限与自动化级别校验。无 app
        # context（测试/Celery）或未配置时不装配（保持白名单 fail closed）。
        from internal.context import current_app, has_app_context
        from internal.core.admin_agent_mcp_identity import (
            build_runtime_bindings_with_identity,
        )
        from internal.core.tools.mcp_tools.providers import McpToolFactory

        mcp_bindings = (
            current_app.config.get("ASSISTANT_MCP_BINDINGS", [])
            if has_app_context()
            else []
        )
        if isinstance(mcp_bindings, list) and mcp_bindings:
            # 管理端 Agent 的 MCP 必须显式声明权限并证明 server 会校验 principal；
            # 否则全局静态凭证会让零授权 Agent 绕过三重权限（P0 安全断链）。
            allowed_bindings = [
                binding
                for binding in mcp_bindings
                if isinstance(binding, dict)
                and binding.get("admin_agent_principal_verified") is True
                and str(binding.get("admin_agent_required_permission") or "")
                in set(principal.effective_permissions or ())
            ]
            if allowed_bindings:
                runtime_bindings = build_runtime_bindings_with_identity(
                    allowed_bindings, principal
                )
                tools.extend(McpToolFactory().get_tools(runtime_bindings))
        return tools

    def _build_draft_service(self):
        from internal.service.admin_change_draft_service import (
            AdminChangeDraftService,
        )

        return AdminChangeDraftService(db=self.db)

    def _build_audit_service(self):
        from internal.service.audit_log_service import AuditLogService

        # 实读签名：`__init__(self, session=None)`——**不接收 `db=`**。显式传
        # 注入的 `self.db.session`（与 `session=None` 回落到全局 `db.session`
        # 是同一 scoped session，但显式传参可测、不依赖全局单例的惰性初始化）。
        return AuditLogService(session=self.db.session)

    def _build_system_prompt(
        self,
        principal: AdminAgentPrincipal,
        prompt_key,
        *,
        memory_text: str = "",
        remaining_run_tokens: int = 0,
    ) -> str:
        from internal.service.admin_agent_prompt_service import AdminAgentPromptService

        prompt = AdminAgentPromptService().build_system_prompt(
            principal, prompt_key=prompt_key
        )
        # 记忆注入（ADMIN-P3c-2）：命中时才附加，避免空段污染提示词。
        if memory_text:
            prompt = f"{prompt}\n\n## 你记得的相关信息\n{memory_text}"
        # 单次唤醒剩余额度注入（ADMIN-P4 T7）：>0 时告知本次额度，让 Agent 在
        # 即将耗尽时主动安排下次唤醒，而不是被硬顶无声打断。此处取的是**本次
        # 唤醒额度**（prompt 构建早于 `usage_state` 创建，不得读该容器）。
        if remaining_run_tokens and remaining_run_tokens > 0:
            prompt = (
                f"{prompt}\n\n## 本次唤醒剩余 token 额度\n{int(remaining_run_tokens)}。"
                "若判断即将耗尽，请主动调用定时任务工具安排下次唤醒，"
                "把剩余工作留到下次执行，避免被硬顶中断。"
            )
        return prompt

    def _recall_memory(
        self, *, admin_user_id, agent_id, query: str, conversation_id: str
    ) -> MemoryRecallOutcome:
        """召回 admin/Agent 主体记忆（fail-open：任何异常返回空结果）。

        主体键由 ``recall_admin_agent_memory_for_chat`` 内部构造为
        ``for_admin(admin_user_id, agent_id=...)``——admin 无 account，绝不走用户主体。
        返回 ``MemoryRecallOutcome``：文本 + 待确认的机密记忆（确认卡片）。
        """
        from internal.service.memory.admin_memory_recall import (
            recall_admin_agent_memory_for_chat,
        )

        return recall_admin_agent_memory_for_chat(
            admin_user_id=admin_user_id,
            agent_id=agent_id,
            query=query,
            conversation_id=conversation_id,
        )

    def _write_memory(
        self,
        *,
        admin_user_id,
        agent_id,
        query: str,
        ai_response: str,
        conversation_id: str,
    ) -> None:
        """对话后写入 admin/Agent 主体记忆（后台线程 + 吞错）。

        与用户端同策，统一走 `MemoryWriteDispatcher`（Celery `memory` 队列）：
        此前是与首页助手**重复实现**的裸 daemon 线程，同样存在进程重启丢记忆、
        LLM 429 无重试、线程数无上限的问题（2026-11-12 收敛）。
        """
        if not ai_response:
            return

        from internal.config.memory_settings import settings as memory_settings

        if not memory_settings.memory_engine_enabled:
            return

        try:
            from internal.service.memory.memory_write_dispatcher import (
                MemoryWriteDispatcher,
            )

            MemoryWriteDispatcher.enqueue_admin(
                admin_user_id=str(admin_user_id),
                agent_id=str(agent_id) if agent_id else None,
                query=query,
                ai_response=ai_response,
                conversation_id=str(conversation_id),
            )
        except Exception:
            logger.warning("管理端 Agent 记忆写入调度失败", exc_info=True)

    def get_principal(self, *, agent_id, admin_user_id, admin_permissions):
        from internal.service.admin_agent_service import AdminAgentService

        return AdminAgentService(db=self.db).get_principal(
            agent_id=agent_id,
            admin_user_id=admin_user_id,
            admin_permissions=admin_permissions,
        )

    def append_message(self, *, conversation_id, role, content="", tool_calls=None):
        from internal.service.admin_agent_conversation_service import (
            AdminAgentConversationService,
        )

        return AdminAgentConversationService(self.db).append_message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            tool_calls=tool_calls,
        )

    def _resolve_conversation(self, *, admin_agent_id, admin_user_id, conversation_id, title):
        """取既有会话（校验归属）或新建会话。

        续聊时除 ``get_conversation`` 的属主校验外，还必须校验会话属于**当前
        Agent**：``conversation_id`` 由客户端提交，若只校验属主，同一管理员
        用 Agent B 续聊 Agent A 的会话会把 A 的历史（含 A 的工具调用结果）
        灌进 B 的上下文，B 的答复又落进 A 的会话——归属与审计都错位。
        """
        from internal.service.admin_agent_conversation_service import (
            AdminAgentConversationService,
        )

        conversations = AdminAgentConversationService(self.db)
        if conversation_id:
            conversation = conversations.get_conversation(
                conversation_id, admin_user_id=admin_user_id
            )
            if conversation.admin_agent_id != admin_agent_id:
                raise FailException("会话不属于该 Agent")
            return conversation
        return conversations.create_conversation(
            admin_agent_id=admin_agent_id, admin_user_id=admin_user_id, title=title
        )

    def _load_agent(self, agent_id, admin_user_id):
        from internal.service.admin_agent_service import AdminAgentService

        return AdminAgentService(db=self.db).get_agent(
            agent_id=agent_id, admin_user_id=admin_user_id
        )

    def _history_for(self, conversation_id):
        """把已落库的消息还原为 LangChain 消息序列（供多轮上下文）。"""
        from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

        from internal.service.admin_agent_conversation_service import (
            AdminAgentConversationService,
        )

        rows = AdminAgentConversationService(self.db).list_messages(
            conversation_id=conversation_id
        )
        history: list[Any] = []
        for row in rows:
            if row.role == AdminAgentMessageRole.USER.value:
                history.append(HumanMessage(content=row.content or ""))
            elif row.role == AdminAgentMessageRole.ASSISTANT.value:
                # 只还原文本答复，**不带** tool_calls：本轮的工具调用已由下面的
                # TOOL 行还原为「前置 AIMessage(tool_calls) + ToolMessage」。
                # 若在此再挂 tool_calls，会形成「没有对应 ToolMessage 的悬空
                # tool_calls」——协议非法，下一轮续聊会被 OpenAI 兼容接口 4xx 拒收。
                history.append(AIMessage(content=row.content or ""))
            elif row.role == AdminAgentMessageRole.TOOL.value and row.tool_calls:
                # 每个 TOOL 行承载 {call, result}。按 LLM 协议**成对**还原：
                # 先补一条携 tool_calls 的 AIMessage，再补对应的 ToolMessage。
                # 孤立 ToolMessage（前面无携同 id tool_calls 的 AIMessage）会被
                # OpenAI 兼容接口 4xx 拒收，多轮续聊直接失败。
                for item in row.tool_calls:
                    call = item.get("call") or {}
                    history.append(
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "name": call.get("name") or "",
                                    "args": call.get("args") or {},
                                    "id": call.get("id") or "",
                                }
                            ],
                        )
                    )
                    history.append(
                        ToolMessage(
                            content=item.get("result") or "",
                            tool_call_id=call.get("id") or "",
                            name=call.get("name") or "",
                        )
                    )
        return history

    @staticmethod
    def _frame(event: AdminAgentChatEvent, payload: dict) -> str:
        return f"event: {event.value}\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"
