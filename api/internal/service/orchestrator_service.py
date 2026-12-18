import logging
import time

logger = logging.getLogger(__name__)

from types import SimpleNamespace

from injector import inject

from internal.core.agent.freshness_policy import classify_freshness
from internal.core.agent.query_intent import filter_tools_for_query_intent
from internal.entity.orchestrator_entity import ExecutionMode, RoutingRiskLevel, RoutingDecision
from internal.service.billing_metering_service import BillingUsageAggregator
from internal.service.cost_policy_service import CostPolicyService
from internal.service.orchestration_feature_flag_service import OrchestrationFeatureFlagService
from internal.service.request_context_builder_service import RequestContextBuilder
from internal.service.routing_event_logger import RoutingEventLogger
from internal.service.routing_log_service import RoutingLogService
from internal.service.routing_observability_service import RoutingObservabilityService
from internal.service.tool_selector_service import ToolSelectorService
from pkg.sqlalchemy import SQLAlchemy
from .tool_inventory_service import CrossPoolToolSubsetBuilder
from .conductor_service import ConductorService


class OrchestratorService:
    @inject
    def __init__(
        self,
        feature_flag_service: OrchestrationFeatureFlagService | None = None,
        event_logger: RoutingEventLogger | None = None,
        routing_log_service: RoutingLogService | None = None,
        request_context_builder: RequestContextBuilder | None = None,
        routing_observability_service: RoutingObservabilityService | None = None,
        tool_selector_service: ToolSelectorService | None = None,
        tool_subset_builder: CrossPoolToolSubsetBuilder | None = None,
        cost_policy_service: CostPolicyService | None = None,
        conductor_service: ConductorService | None = None,
        db: SQLAlchemy = None,
    ):
        self.feature_flag_service = feature_flag_service
        self.event_logger = event_logger
        self.routing_log_service = routing_log_service
        self.request_context_builder = request_context_builder
        self.routing_observability_service = routing_observability_service
        self.tool_selector_service = tool_selector_service
        self.tool_subset_builder = tool_subset_builder
        self.cost_policy_service = cost_policy_service
        self.conductor_service = conductor_service
        self.db = db

    def decide(self, query: str, **context) -> RoutingDecision:
        """统一路由入口：Conductor 是唯一决策引擎。

        - 工具子集、路由日志、可观测与执行开关统一在这里收口；
        - Conductor 内部异常/校验失败会返回 fallback 计划（direct_answer），
          本方法把它标记为 fallback 并落日志；
        - Conductor 自身不可用（未注入/抛错）时使用简单安全回退（direct_answer），
          不再回退旧 TaskClassifier/TaskPlanner 链路。
        """
        start_time = time.monotonic()
        ctx = self.request_context_builder.build(query, **context) if self.request_context_builder is not None else SimpleNamespace(
            query=query,
            routing_log_id=context.get("routing_log_id"),
            conversation_id=context.get("conversation_id"),
            message_id=context.get("message_id"),
            budget_allowed=bool(context.get("budget_allowed", True)),
            account_id=context.get("account_id"),
            budget_level=context.get("budget_level", "normal"),
            balance_credits=context.get("balance_credits", 1.0),
            reasoning_effort=str(context.get("reasoning_effort") or ""),
            image_urls=context.get("image_urls", []),
        )
        routing_log_id = ctx.routing_log_id
        # ENABLE_ROUTING_LOGS 开启且调用方未传 routing_log_id 时，自动创建 pending 记录
        if routing_log_id is None and self._flag_enabled("ENABLE_ROUTING_LOGS", default=False):
            if self.routing_log_service is not None and ctx.account_id is not None:
                try:
                    routing_log = self.routing_log_service.create_pending(
                        account_id=ctx.account_id,
                        user_query=ctx.query,
                        invoke_from=context.get("invoke_from"),
                        message_id=ctx.message_id,
                    )
                    routing_log_id = routing_log.id
                except Exception:
                    logger.warning("创建 routing_log 记录失败", exc_info=True)

        try:
            self._emit("routing_started", routing_log_id, {"query": ctx.query})
            if not self._flag_enabled("ENABLE_ORCHESTRATOR", default=True):
                decision = self._feature_disabled_decision()
                self._finalize_routing_log(
                    routing_log_id, decision, ctx, start_time,
                    status="fallback", fallback_reason="feature_flag_disabled",
                )
                return decision

            if self.conductor_service is None:
                decision = self._simple_fallback_decision(
                    "conductor_unavailable", ctx.query
                )
                self._finalize_routing_log(
                    routing_log_id, decision, ctx, start_time,
                    status="fallback", fallback_reason=decision.reason,
                )
                return decision

            try:
                # 指挥官同样走模型池；绑定的模型/Key 失效时也必须自动转移并留观测。
                from internal.service.model_failover_context import (
                    inherited_billing_attrs,
                    model_failover_scope,
                )

                with model_failover_scope(
                    account_id=ctx.account_id or None,
                    message_id=ctx.message_id or None,
                    conversation_id=ctx.conversation_id or None,
                    invoke_from=context.get("invoke_from") or "",
                    entrypoint="conductor",
                    **inherited_billing_attrs(),
                ):
                    decision_data = self.conductor_service.decide(
                        ctx.query,
                        budget_level=ctx.budget_level,
                        balance_credits=ctx.balance_credits,
                        image_url_count=len(ctx.image_urls),
                        allow_multi_agent=self._flag_enabled(
                            "ENABLE_MULTI_AGENT_EXECUTION", default=True
                        ),
                        # 会话事实是决策输入：指挥官看不到「上一轮列出的文件」就只能
                        # 判成需澄清/拒绝，执行层再带历史也补救不了（2026-11-14 实测）。
                        conversation_summary=self._resolve_conversation_summary(
                            ctx, context.get("conversation_summary")
                        )
                        or None,
                    )
                decision = RoutingDecision.from_dict(decision_data)

                # 并行归一（2026-11-25）：可并行的独立子任务不再由编排器拆
                # multi_agent_parallel，统一交主代理用 spawn_subagent 自己派单
                # （单一权威并行路径：任务流/卡片/等待/汇总都在主代理手里）。
                # 顺序依赖编排（multi_agent_sequential）保留。
                if (
                    decision is not None
                    and str(getattr(decision, "execution_mode", ""))
                    == ExecutionMode.MULTI_AGENT_PARALLEL.value
                ):
                    logger.info(
                        "路由归一：multi_agent_parallel → single_agent_with_tools（主代理派单）"
                        " intent=%s",
                        getattr(decision, "intent", ""),
                    )
                    decision.execution_mode = (
                        ExecutionMode.SINGLE_AGENT_WITH_TOOLS.value
                    )
                    decision.needs_multi_agent = False
                    decision.reason = "parallel_via_subagent: " + str(
                        getattr(decision, "reason", "") or ""
                    )

                # 工具子集统一由本服务（唯一权威入口）填充：指挥官只负责「派活 + 定档位」。
                # direct_answer / reject_or_confirm 不消费工具，跳过工具选择（省一次选择开销）。
                if decision.execution_mode in {
                    ExecutionMode.DIRECT_ANSWER.value,
                    ExecutionMode.REJECT_OR_CONFIRM.value,
                }:
                    decision.tool_subset = self._empty_tool_subset("not_needed_for_execution_mode")
                else:
                    decision.tool_subset = self.build_tool_subset(
                        ctx.account_id,
                        query=ctx.query,
                        max_tools=(decision.cost_policy or {}).get("max_tool_count"),
                        # 契约贯通（2026-12-05）：指挥官在
                        # `agent_subset["selected_agents"][0]` 里明确声明了
                        # 「这个任务需要什么能力、属于哪个 Agent 池」，
                        # 但此前 build_tool_subset 不接收 → 契约断在这里，
                        # 工具层只能靠关键词/向量碰运气。
                        required_capabilities=self._resolve_required_capabilities(decision),
                        agent_pool=self._resolve_primary_agent_pool(decision),
                    )

                decision.routing_log_id = str(routing_log_id) if routing_log_id else None
                self._emit(
                    "conductor_decision",
                    routing_log_id,
                    {
                        "intent": decision.intent,
                        "complexity": decision.complexity,
                        "execution_mode": decision.execution_mode,
                    },
                )
                self._record_observability(routing_log_id, decision, ctx, start_time)
                is_fallback = decision.intent == "fallback"
                self._finalize_routing_log(
                    routing_log_id, decision, ctx, start_time,
                    status="fallback" if is_fallback else "success",
                    fallback_reason=decision.reason if is_fallback else "",
                )
                return decision
            except Exception as exc:
                logger.warning("Conductor 决策异常，使用简单安全回退: %s", exc, exc_info=True)
                self._emit("conductor_failed", routing_log_id, {"error": str(exc)})
                decision = self._simple_fallback_decision(
                    f"conductor_exception: {exc}", ctx.query
                )
                if routing_log_id is not None:
                    decision.routing_log_id = str(routing_log_id)
                self._finalize_routing_log(
                    routing_log_id, decision, ctx, start_time,
                    status="fallback", fallback_reason=decision.reason,
                )
                return decision
        except Exception as exc:
            logger.warning("路由决策异常，使用简单安全回退: %s", exc)
            self._emit("routing_failed", routing_log_id, {"error": str(exc)})
            decision = self._simple_fallback_decision(
                f"routing_exception: {exc}", ctx.query
            )
            if routing_log_id is not None:
                decision.routing_log_id = str(routing_log_id)
            self._finalize_routing_log(
                routing_log_id, decision, ctx, start_time,
                status="fallback", fallback_reason=decision.reason,
            )
            return decision

    def _resolve_conversation_summary(self, ctx, explicit=None) -> str:
        """决策层会话事实：显式传入优先，否则按 conversation_id 取最近几轮原文。

        单一权威在这里：所有决策入口（主对话/OpenAPI/微信/WebApp/调试）不各写
        一套历史读取；主对话已从 ContextOrchestrator 构建过上下文时直接传文本，
        避免同一次请求重复查询。
        """
        text = str(explicit or "").strip()
        if text:
            return text
        conversation_id = getattr(ctx, "conversation_id", "") or ""
        if not conversation_id or self.db is None:
            return ""
        try:
            from internal.core.context.orchestrator import (
                ContextOrchestrator,
                format_history_text,
            )

            orchestrator = ContextOrchestrator(db=self.db)
            messages = orchestrator.build_history(
                message_limit=10, max_token_limit=2000
            )
            return format_history_text(messages)
        except Exception:
            logger.debug("决策层会话摘要读取失败（不影响路由）", exc_info=True)
            return ""

    def _simple_fallback_decision(
        self, reason: str, query: str = ""
    ) -> RoutingDecision:
        """Conductor 不可用时的确定性回退。

        普通问题直接回答，不跑第二套规则引擎；但时效性查询（新闻/天气/价格/
        当前时间等）不能退化为直答——直答没有检索保证，会把训练数据当实时
        信息。此类查询复用 Conductor 的确定性单 Agent 计划（同一份构造），
        保证回退路径也带工具。
        """
        freshness = classify_freshness(query)
        if freshness.requires_live_info:
            plan = ConductorService._live_info_plan(
                query,
                f"路由回退: {reason}（{freshness.reason}）",
                category=freshness.category,
                # single_fact 必须一起传：否则回退路径会把天气类查询又派回
                # research 垂类（拆多检索点），与主路径行为分叉。
                single_fact=freshness.single_fact,
            )
            agent = plan.agents[0]
            agent_dict = agent.to_dict()
            return RoutingDecision(
                intent=plan.intent,
                complexity=plan.complexity,
                execution_mode=ExecutionMode.SINGLE_AGENT.value,
                needs_tools=True,
                needs_agent=True,
                needs_multi_agent=False,
                reasoning_effort=plan.reasoning_effort,
                recommended_model_tier=agent.model_tier,
                risk_level=plan.risk_level,
                reason=plan.reason,
                agent_subset={
                    "matched_agent_pools": [agent.agent_pool],
                    "selected_agents": [agent_dict],
                    "backup_agents": [],
                    "filtered_out_agents": [],
                    "selection_reason": f"freshness_fallback:{reason}",
                },
                tool_subset=self._empty_tool_subset("freshness_fallback"),
                cost_policy=self._safe_cost_policy(),
                billing_events=self._billing_started_events(),
                task_plan_summary={
                    "execution_mode": plan.execution_mode,
                    "reason": plan.reason,
                    "task_count": 1,
                    "items": [agent_dict],
                },
                synthesis_summary=self._empty_synthesis_summary(),
            )
        return RoutingDecision(
            intent="fallback",
            complexity="unknown",
            execution_mode=ExecutionMode.DIRECT_ANSWER.value,
            needs_tools=False,
            needs_agent=False,
            needs_multi_agent=False,
            recommended_model_tier="1",
            risk_level=RoutingRiskLevel.UNKNOWN.value,
            reason=reason,
            agent_subset={
                "matched_agent_pools": [],
                "selected_agents": [],
                "backup_agents": [],
                "filtered_out_agents": [],
                "selection_reason": f"fallback:{reason}",
            },
            tool_subset=self._empty_tool_subset(f"fallback:{reason}"),
            cost_policy=self._safe_cost_policy(),
            billing_events=self._billing_started_events(),
            task_plan_summary=self._safe_task_plan_summary(),
            synthesis_summary=self._empty_synthesis_summary(),
        )

    def _finalize_routing_log(
        self,
        routing_log_id,
        decision: RoutingDecision,
        ctx,
        start_time: float,
        *,
        status: str,
        fallback_reason: str = "",
    ) -> None:
        """把最终决策写回 routing_log（成功与回退都必须调用）。"""
        if routing_log_id is None or self.routing_log_service is None:
            return
        try:
            agent_subset = decision.agent_subset or {}
            tool_subset = decision.tool_subset or {}
            latency_ms = int((time.monotonic() - start_time) * 1000)
            cost_policy = decision.cost_policy or {}
            self.routing_log_service.finalize(
                routing_log_id,
                routing_decision=decision.to_dict(),
                agent_candidates=agent_subset.get("selected_agents", []),
                filtered_out_agents=agent_subset.get("filtered_out_agents", []),
                tool_candidates=tool_subset.get("selected_tools", []),
                filtered_out_tools=tool_subset.get("filtered_out_tools", []),
                knowledge_hits=[],
                billing_events=decision.billing_events or [],
                task_classification={
                    "intent": decision.intent,
                    "complexity": decision.complexity,
                    "execution_mode": decision.execution_mode,
                    "risk_level": decision.risk_level,
                    "needs_tools": decision.needs_tools,
                    "needs_agent": decision.needs_agent,
                    "needs_multi_agent": decision.needs_multi_agent,
                    "reasoning_effort": decision.reasoning_effort,
                },
                model_selection={
                    "model_tier": decision.recommended_model_tier,
                    "cost_policy_allowed": bool(cost_policy.get("allowed", True)),
                    "cost_policy": cost_policy,
                },
                cost_summary={
                    "estimated_credits": 0,
                    "billing_events_count": len(decision.billing_events or []),
                    "budget_level": ctx.budget_level,
                    "balance_credits": ctx.balance_credits,
                },
                key_usage={},
                status=status,
                fallback_reason=(fallback_reason or "")[:255] or None,
                agent_pool_hits=agent_subset.get("selected_agents", []) if isinstance(agent_subset, dict) else [],
                tool_pool_hits=tool_subset.get("selected_tools", []) if isinstance(tool_subset, dict) else [],
                latency_ms=latency_ms,
            )
        except Exception:
            logger.warning("更新 routing_log 记录失败", exc_info=True)

    def _feature_disabled_decision(self) -> RoutingDecision:
        return RoutingDecision(
            intent="fallback",
            complexity="simple",
            execution_mode=ExecutionMode.DIRECT_ANSWER.value,
            needs_tools=False,
            needs_agent=False,
            needs_multi_agent=False,
            recommended_model_tier="1",
            risk_level=RoutingRiskLevel.SAFE.value,
            reason="feature_flag_disabled",
            agent_subset={
                "matched_agent_pools": [],
                "selected_agents": [],
                "backup_agents": [],
                "filtered_out_agents": [],
                "selection_reason": "feature_flag_disabled",
            },
            tool_subset=self._empty_tool_subset("feature_flag_disabled"),
            cost_policy=self._safe_cost_policy(),
            billing_events=self._billing_started_events(),
            task_plan_summary=self._safe_task_plan_summary(),
            synthesis_summary=self._empty_synthesis_summary(),
        )

    def _flag_enabled(self, code: str, *, default: bool) -> bool:
        if self.feature_flag_service is None:
            return default
        return self.feature_flag_service.is_enabled(code)

    def _rollback_after_query_error(self) -> None:
        """DB 查询失败后回滚，恢复事务可用状态。

        SQLAlchemy 的语义：一个 session 上任何 DB 错误（query timeout、约束冲突、
        语句错误）都会把当前事务标为 aborted，之后同一 session 上的所有 SQL 一律
        抛 ``InFailedSqlTransaction``。被 ``except Exception`` 吞掉但不回滚，就等于
        把「一次可降级的查询失败」升级成「整轮对话失败」——这是生产上 41 次
        事务中毒的根因（2026-11-30）。

        只 rollback 不 commit：本方法调用点都是「读失败要降级」的场景，
        回滚掉未提交的读事务是安全的；写入路径不应复用本方法。
        """
        session = getattr(getattr(self, "db", None), "session", None)
        rollback = getattr(session, "rollback", None)
        if not callable(rollback):
            return
        try:
            rollback()
        except Exception:
            logger.warning("查询失败后回滚事务失败（忽略）", exc_info=True)

    def _emit(self, event_type: str, routing_log_id, detail: dict | None = None) -> None:
        if not self._flag_enabled("ENABLE_ROUTING_LOGS", default=False):
            return
        if self.event_logger is None or routing_log_id is None:
            return
        try:
            self.event_logger.log_event(event_type, routing_log_id, detail or {})
        except Exception:
            logger.warning("记录路由离散事件失败: %s", event_type, exc_info=True)

    def _record_observability(self, routing_log_id, decision: RoutingDecision, ctx, start_time: float | None = None) -> None:
        if routing_log_id is None:
            return
        if not self._flag_enabled("ENABLE_ROUTING_LOGS", default=False):
            return
        latency_ms = int((time.monotonic() - start_time) * 1000) if start_time is not None else 0
        try:
            self._emit(
                "routing_completed",
                routing_log_id,
                {
                    "intent": decision.intent,
                    "execution_mode": decision.execution_mode,
                    "complexity": decision.complexity,
                    "risk_level": decision.risk_level,
                    "recommended_model_tier": decision.recommended_model_tier,
                    "reasoning_effort": decision.reasoning_effort,
                    "needs_multi_agent": decision.needs_multi_agent,
                    "cost_policy_allowed": decision.cost_policy.get("allowed", True) if decision.cost_policy else True,
                    "latency_ms": latency_ms,
                },
            )
        except Exception:
            logger.warning("记录路由事件失败", exc_info=True)
        if self.routing_observability_service is not None:
            try:
                agent_subset = decision.agent_subset or {}
                tool_subset = decision.tool_subset or {}
                self.routing_observability_service.summarize([
                    SimpleNamespace(
                        status="success",
                        routing_log_id=str(routing_log_id),
                        intent=decision.intent,
                        execution_mode=decision.execution_mode,
                        complexity=decision.complexity,
                        risk_level=decision.risk_level,
                        fallback_reason="",
                        latency_ms=latency_ms,
                        cost_summary={"total_credits": 0},
                        agent_pool_hits=agent_subset.get("selected_agents", []) if isinstance(agent_subset, dict) else [],
                        tool_pool_hits=tool_subset.get("selected_tools", []) if isinstance(tool_subset, dict) else [],
                        agent_candidates=agent_subset.get("selected_agents", []) if isinstance(agent_subset, dict) else [],
                        tool_candidates=tool_subset.get("selected_tools", []) if isinstance(tool_subset, dict) else [],
                    )
                ])
            except Exception:
                logger.warning("路由可观测摘要记录失败", exc_info=True)

    @staticmethod
    def _safe_task_plan_summary() -> dict:
        return {
            "execution_mode": "direct_answer",
            "reason": "fallback:decision_error",
            "task_count": 0,
            "items": [],
        }

    @staticmethod
    def _empty_synthesis_summary() -> dict:
        return {
            "final_answer": "",
            "summary": "execution_not_started",
            "confidence": 0,
            "visible_sources": [],
            "user_warnings": [],
        }

    def _safe_cost_policy(self) -> dict:
        if self.cost_policy_service is not None:
            return self.cost_policy_service.build_policy(
                task_complexity="simple",
                budget_level="normal",
                balance_credits=1,
                reasoning_effort="low",
            )
        return {
            "allowed": True,
            "model_tier": "cheap",
            "max_agent_count": 0,
            "max_tool_count": 0,
            "reasoning_effort": "low",
            "reason": "fallback:no_cost_policy_service",
        }

    @staticmethod
    def _billing_started_events() -> list[dict]:
        event = BillingUsageAggregator(
            task_id="orchestrator-routing"
        ).started().to_dict()
        event["event"] = event["event_type"]
        return [event]

    # 无档位约束时的工具上限默认值（与 cost_policy 的 medium 档一致）
    _DEFAULT_MAX_TOOLS = 5

    def build_tool_subset(
        self,
        account_id=None,
        query: str = "",
        max_tools: int | None = None,
        *,
        required_capabilities: list[str] | None = None,
        agent_pool: str | None = None,
    ) -> dict:
        """构建工具子集（方案A：关键词快通道 + LLM 兜底）。

        ToolSelectorService 已重构为全 source_type 覆盖：
        - 关键词快通道：匹配 task_keywords + tool_name + description
        - LLM 兜底：对 builtin + mcp + skill + workflow + api_tool 做语义选择

        公共入口：既用于主链路路由决策，也被 multi_agent 子任务自检索复用
        （按子任务描述为每个 Agent 单独选择工具），避免出现第二套选择实现。

        Args:
            max_tools: 工具数量上限，来自 cost_policy.max_tool_count（随复杂度档位
                变化）；为 None / 非正数时回退 _DEFAULT_MAX_TOOLS。
            required_capabilities: 指挥官声明的**必备能力**（如时效查询的
                `["web_search"]`）。命中的候选免于向量缩窄并保证进入 selected。
                **2026-12-05 新增**：此前 Conductor 写死
                `required_capabilities=["web_search"]` 却没有任何消费方——
                契约在路由层与装配层之间断了（详见
                `docs/superpowers/plans/2026-12-05-tool-pool-structural-fix.md`）。
            agent_pool: 发起请求的 Agent 池名（general/code/translation/...）。
                透传给候选收集层，使 `ToolPolicyFilter` 的
                `agent_pool_not_allowed` 规则真正生效（此前 `build(account_id)`
                不传该参数，规则是一段永不执行的代码）。
                **注意**：当前全部候选的 `allowed_agent_pools` 为空（不限制），
                所以本参数暂时不改变行为——它是为将来填写池归属铺路。
        """
        if not self._flag_enabled("ENABLE_TOOL_POOL_RETRIEVAL", default=True):
            return self._empty_tool_subset("feature_flag_disabled")
        if self.tool_subset_builder is None:
            return self._empty_tool_subset("no_tool_subset_builder")
        effective_max = (
            max_tools
            if isinstance(max_tools, int) and max_tools > 0
            else self._DEFAULT_MAX_TOOLS
        )
        candidates = []
        if account_id is not None:
            try:
                collected = self.tool_subset_builder.build(
                    account_id, agent_pool=agent_pool
                )
                candidates = collected.get("candidates", []) if isinstance(collected, dict) else []
            except Exception as exc:
                # ⚠️ 必须 rollback：SQLAlchemy 里任何 DB 错误（statement timeout /
                # 约束冲突等）都会把当前事务置为 aborted，之后所有 SQL 都报
                # 「current transaction is aborted, commands ignored until end of
                # transaction block」。只记 WARNING 而不回滚，会把一次查询失败
                # 扩散成整轮对话不可用（2026-11-30 生产实测：41 次事务中毒，
                # 用户看到「本次执行未成功完成」）。
                # 本方法设计为 fail-open（失败就用空候选继续），因此事务状态
                # 也必须一并恢复到可用，否则 fail-open 是假的。
                logger.warning("工具候选收集失败，使用空候选列表: %s", exc, exc_info=True)
                self._rollback_after_query_error()

        # 自我指涉记忆查询（「你记得我在做…」）不进入知识库/文件中心；过滤放在
        # 选择器之前，确保选择为空时回退的默认排序也不会把被排除的工具带回来。
        candidates = filter_tools_for_query_intent(query, candidates)

        # 候选按执行位置预过滤（2026-11-24 工具池化配套）：云端会话不该在候选/
        # 近失/能力域目录里看到本机工具——否则模型申请后被装配层剔除，提示文案
        # 变成「已在当前列表中/没有新增」，语义失真。过滤只在有执行目标时生效；
        # 池查询失败按全量继续（fail-open，装配层仍是最终防线）。
        #
        # 2026-12-09：被剔除的本机候选**保留在 `cloud_excluded_tools` 里回传**。
        # 用途：`request_more_tools` 在云端拿不到结果时，可对这批候选再跑一次
        # 匹配——命中即说明用户要的是本机能力，直接告知「需要客户端执行」，
        # 而不是让模型换 8 种说法反复申请（实测浪费 ~8 轮 token）。
        cloud_excluded_tools: list[dict] = []
        try:
            from internal.core.agent.execution_target_context import (
                current_execution_target,
            )
            from internal.service.tool_sub_pool_service import (
                LOCAL_DEVICE_POOL_NAME,
                TOOL_POOL_TYPE,
                ToolSubPoolService,
            )

            target = current_execution_target()
            if target is not None and target.is_cloud:
                local_names = ToolSubPoolService().list_tool_names_in_pool(
                    TOOL_POOL_TYPE, LOCAL_DEVICE_POOL_NAME
                )
                if local_names:
                    kept: list[dict] = []
                    for candidate in candidates:
                        candidate_name = str(
                            candidate.get("name")
                            or candidate.get("runtime_name")
                            or ""
                        )
                        if candidate_name in local_names:
                            cloud_excluded_tools.append(dict(candidate))
                        else:
                            kept.append(candidate)
                    candidates = kept
        except Exception:
            logger.debug("候选执行位置过滤失败（按全量继续）", exc_info=True)

        # 工具选择器：关键词快通道 + LLM 语义兜底（覆盖全 source_type）
        # 同时产出「近失候选」与「能力域目录」：两者随子集一起回传，由入口拼进系统提示词，
        # 让 Agent 知道"平台还有什么、怎么拿"（否则缺能力时只会用通用工具绕远路）。
        near_miss: list[dict] = []
        # ⚠️ 寒暄/纯社交查询直接跳过工具选择：这类查询不可能用到工具，
        # 而选择器的「关键词完全未命中」分支会**调一次 LLM 做语义选择**（实测 4–9s）。
        # 实测（2026-11-30 生产）：「你好，用一句话介绍你自己」总耗时 58.3s，
        # 其中 build_tool_subset 占 9.17s，是纯浪费——用户只是打个招呼。
        # 复用记忆侧的规则判定（单一权威），不另写一套寒暄识别。
        #
        # **2026-12-05 修：不能直接用 `rule_need().skip` 判「不需要工具」**
        #
        # `rule_need` 判的是「**是否需要检索个人记忆**」，与「是否需要工具」
        # 不是一回事。典型反例（实测）：
        #   rule_need("搜一下最新 AI 新闻") → need='none',
        #   reason='纯外部事实，无需个人记忆' → skip=True
        # 而这句话**最需要 web_search**！照搬 skip 会跳过整个工具选择，
        # 实测结果 TOP3 全是 current_time/ledger/read_document，搜索工具完全没进候选。
        #
        # 所以只把「**纯社交**」的判定结果用于跳过。语义权威在
        # `recall_gate.is_pure_social()`（判「是否需要**任何工具**」），
        # 这里不再自己看 reason 字符串（reason 文案一改就失效）。
        social_only = False
        try:
            from internal.service.memory.recall_gate import is_pure_social

            social_only = is_pure_social(query)
        except Exception:
            logger.debug("寒暄判定失败，按需继续工具选择", exc_info=True)
        if social_only:
            logger.info("寒暄/纯社交查询，跳过工具语义选择（省一次 LLM 调用）query=%s", query[:40])
            subset = self.tool_subset_builder.build_ranked_subset(
                candidates, max_tool_count=effective_max
            )
            return self._attach_tool_awareness(
                subset, candidates, near_miss,
                cloud_excluded_tools=cloud_excluded_tools,
            )

        if query and self.tool_selector_service is not None and candidates:
            try:
                ranked = self.tool_selector_service.select_tools_with_ranking(
                    query, candidates=candidates, max_tools=effective_max,
                    required_capabilities=required_capabilities,
                )
                selected = ranked.get("selected") or []
                near_miss = ranked.get("near_miss") or []
                if selected:
                    subset = self._merge_llm_selection_with_ranked(
                        candidates, selected, max_tools=effective_max,
                    )
                    return self._attach_tool_awareness(
                subset, candidates, near_miss,
                cloud_excluded_tools=cloud_excluded_tools,
            )
                # 选择器返回空（如 query="你好"），回退到默认排序
                logger.info(
                    "工具选择器返回空列表，回退默认排序 query=%s",
                    query[:80],
                )
            except Exception as exc:
                logger.warning("工具选择异常，回退到默认排序: %s", exc, exc_info=True)

        # fallback: 默认排序（无查询感知）
        subset = self.tool_subset_builder.build_ranked_subset(
            candidates, max_tool_count=effective_max
        )
        return self._attach_tool_awareness(
                subset, candidates, near_miss,
                cloud_excluded_tools=cloud_excluded_tools,
            )

    @staticmethod
    def _resolve_required_capabilities(decision) -> list[str] | None:
        """从决策里提取指挥官声明的必备能力（多个 Agent 取并集）。

        ## 为什么从 `agent_subset` 取而不是给 RoutingDecision 加字段

        `ConductorService` 已经把 `required_capabilities` 填进
        `RoutingDecision.agent_subset["selected_agents"][i]`
        （`orchestrator_service.py` 的 `_simple_fallback_decision` 与
        `conductor_service` 的 plan 转换都写了这个字段）。再往
        `RoutingDecision` 上加一个平级字段，等于同一事实存两份，
        后续必然分叉（本仓库「禁止新建平行机制」）。

        ## 失败语义

        任何异常/字段缺失都返回 None（不阻断工具选择）——必备能力是**增强**，
        不是前置条件；`classify_freshness` 兜底仍在。
        """
        try:
            subset = getattr(decision, "agent_subset", None)
            if not isinstance(subset, dict):
                return None
            agents = subset.get("selected_agents") or []
            merged: list[str] = []
            for agent in agents:
                if not isinstance(agent, dict):
                    continue
                for cap in agent.get("required_capabilities") or []:
                    text = str(cap).strip()
                    if text and text not in merged:
                        merged.append(text)
            return merged or None
        except Exception:
            logger.debug("提取 required_capabilities 失败（忽略）", exc_info=True)
            return None

    @staticmethod
    def _resolve_primary_agent_pool(decision) -> str | None:
        """从决策里提取主 Agent 池名（用于候选池过滤）。

        取 `selected_agents[0].agent_pool`（单 Agent 链路就是唯一那个；
        多 Agent 各子任务在 `_resolve_tool_resolver` 里按自己的描述自检索，
        不走这条）。缺失时返回 None（= 不过滤，fail-open）。
        """
        try:
            subset = getattr(decision, "agent_subset", None)
            if not isinstance(subset, dict):
                return None
            agents = subset.get("selected_agents") or []
            if not agents or not isinstance(agents[0], dict):
                return None
            pool = str(agents[0].get("agent_pool") or "").strip()
            return pool or None
        except Exception:
            logger.debug("提取 agent_pool 失败（忽略）", exc_info=True)
            return None

    def _attach_tool_awareness(
        self,
        subset: dict,
        candidates: list,
        near_miss: list[dict],
        *,
        cloud_excluded_tools: list[dict] | None = None,
    ) -> dict:
        """把「近失候选 + 能力域目录」附加到工具子集（供入口拼进系统提示词）。

        单一实现：主链路与 multi_agent 子任务自检索共用 build_tool_subset，
        两条路径都自动获得同一份披露内容，不需要各自拼装。

        ``cloud_excluded_tools``：云端目标时被剔除的本机候选。仅供
        ``request_more_tools`` 做「你要的是本机能力」的确定性判定，**不进系统
        提示词**（否则等于告诉模型「有这些工具但你用不了」，只会诱发反复申请）。
        """
        result = dict(subset or {})
        if cloud_excluded_tools:
            # 保留选择器探测所需字段（source_type / provider_id / task_keywords）：
            # `ToolSelectorService._normalize_candidates` 会**丢弃缺 source_type 的候选**，
            # 只回 name+description 会让探测恒为空（2026-12-09 实测踩过）。
            # 这份数据是内部判定用、不进系统提示词，体积不敏感。
            result["cloud_excluded_tools"] = [
                {
                    "source_type": str(item.get("source_type") or "builtin"),
                    "provider_id": str(item.get("provider_id") or ""),
                    "name": str(item.get("name") or item.get("runtime_name") or ""),
                    "description": str(item.get("description") or "")[:120],
                    "task_keywords": list(item.get("task_keywords") or []),
                }
                for item in cloud_excluded_tools
                if str(item.get("name") or item.get("runtime_name") or "").strip()
            ]
        result["near_miss_tools"] = [
            {
                "source_type": str(item.get("source_type", "")),
                "tool_name": str(item.get("tool_name", "")),
                "reason": str(item.get("reason", "")),
                "description": self._candidate_brief_description(candidates, item),
            }
            for item in (near_miss or [])
        ]
        # 工具目录（**一行一个工具：名字 + 用途 + 所属域**）：给模型一份能直接看懂的清单。
        # 2026-10-19 取代旧的「能力域目录（域+数量+4 个代表名）」：旧结构只给域摘要，
        # 模型看不到完整清单、只能反复申请试探（实测一轮 28 次）；旧字段随之删除，
        # 不留「生成了却没人读」的孤儿数据。
        # 2026-10-19 改：此前只披露「能力域 + 4 个代表名」，模型看不到完整清单，只能
        # 「申请—试探—再用」（实测一轮 28 次申请、单轮 17 分钟）。省这点 token 远不抵
        # 多轮往返的开销——发布行数由 admin `model_routing.tool_awareness_max_tools` 控制。
        result["tool_catalog"] = self._build_tool_catalog(candidates)
        return result

    @staticmethod
    def _build_tool_catalog(candidates: list, *, hard_cap: int = 300) -> list[dict]:
        """候选工具 → 精简目录（名字/用途/域），供系统提示词渲染。

        `hard_cap` 只防极端情况撑爆内存（域级披露仍由 admin 预算裁剪），不承担调优职责。
        """
        catalog: list[dict] = []
        seen: set[str] = set()
        for candidate in candidates or []:
            if not isinstance(candidate, dict):
                continue
            name = str(candidate.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            catalog.append(
                {
                    "name": name,
                    "description": str(candidate.get("description") or "").replace("\n", " ").strip(),
                    "domain": str(
                        candidate.get("provider_name")
                        or candidate.get("provider_id")
                        or candidate.get("source_type")
                        or "其他工具"
                    ),
                    "source_type": str(candidate.get("source_type") or ""),
                }
            )
            if len(catalog) >= hard_cap:
                break
        return catalog

    @staticmethod
    def _candidate_brief_description(candidates: list, item: dict) -> str:
        """取近失候选的一行描述（截断，供提示词披露）。"""
        source_type = str(item.get("source_type", ""))
        provider_id = str(item.get("provider_id", ""))
        tool_name = str(item.get("tool_name", ""))
        for candidate in candidates or []:
            if not isinstance(candidate, dict):
                continue
            if (
                str(candidate.get("source_type", "")) == source_type
                and str(candidate.get("provider_id", "")) == provider_id
                and str(candidate.get("name", "")) == tool_name
            ):
                return str(candidate.get("description") or "")[:60].replace("\n", " ")
        return ""

    def _merge_llm_selection_with_ranked(
        self,
        candidates: list,
        selected: list[dict[str, str]],
        *,
        max_tools: int = 5,
    ) -> dict:
        """将选中的工具与默认排序结果合并。

        选中的工具（关键词或 LLM 命中）排在前面，其余按默认排序补充。
        使用 (source_type, provider_id, tool_name) 三元组 key 匹配，
        适配全 source_type（builtin/mcp/skill/workflow/api_tool）。

        ## 顺序口径（2026-12-05 修）

        此前 `matched_tools` 是**按候选池顺序**收集的（遍历 `all_tools` 命中就 append），
        于是选择器辛苦排好的顺序（必备能力钉最前、检索工具前置）在合并层被抹平。
        实测：「看看今天的热搜」选择器给出 `[web_search, current_time, ...]`，
        合并后变成 `[current_time, web_search, ...]`——search 掉到第 2 位。

        现在按 **`selected` 的顺序**输出（`order` 映射），因为：
        - 选择器的顺序是有语义的（必备能力 > 语义命中 > 兜底）；
        - `ToolRanker` 的默认排序是「无查询感知」的成本/延迟启发式，
          不该覆盖查询感知的决策。
        """
        ranked = self.tool_subset_builder.build_ranked_subset(candidates)
        all_tools = ranked.get("selected_tools", []) + ranked.get("backup_tools", [])

        # 三元组 key → 候选（同一工具可能在不同来源下出现，key 必须含 source_type）
        by_key: dict[tuple[str, str, str], dict] = {}
        for tool in all_tools:
            if not isinstance(tool, dict):
                continue
            by_key[(
                str(tool.get("source_type", "")),
                str(tool.get("provider_id", "")),
                str(tool.get("name", "")),
            )] = tool

        # 按 selected 的顺序输出（这是选择器的语义顺序）
        top_selected: list[dict] = []
        used_keys: set[tuple[str, str, str]] = set()
        for sel in selected:
            key = (
                str(sel.get("source_type", "")),
                str(sel.get("provider_id", "")),
                str(sel.get("tool_name", "")),
            )
            tool = by_key.get(key)
            if tool is None or key in used_keys:
                continue
            used_keys.add(key)
            # 透传选择器的命中来源（2026-12-09 修）：此前这里 append 的是原始候选
            # `tool`，把 `reason` / `match_type` 静默丢掉 —— 上层（request_more_tools）
            # 因此无法区分「模型精确点名的工具」与「语义凑数的无关工具」。
            # 实测后果：申请 "os_terminal ... 执行命令" 时，os_terminal 因已在池被排除，
            # 剩下 LLM 凑数的 4 个无关技能（github-auth/llama-cpp/ascii-video）被当成
            # 结果挂载，模型得到「已追加 4 个工具」却拿不到想要的能力。
            merged_tool = dict(tool)
            merged_tool["reason"] = str(sel.get("reason") or "")
            merged_tool["match_type"] = str(sel.get("match_type") or "")
            top_selected.append(merged_tool)
            if len(top_selected) >= max_tools:
                break

        # 用其他工具补充到 max_tools（按默认排序：无查询信号时的合理启发式）
        if len(top_selected) < max_tools:
            for tool in all_tools:
                if len(top_selected) >= max_tools:
                    break
                if not isinstance(tool, dict):
                    continue
                key = (
                    str(tool.get("source_type", "")),
                    str(tool.get("provider_id", "")),
                    str(tool.get("name", "")),
                )
                if key in used_keys:
                    continue
                used_keys.add(key)
                top_selected.append(tool)

        backup = [
            tool for tool in all_tools
            if isinstance(tool, dict) and (
                str(tool.get("source_type", "")),
                str(tool.get("provider_id", "")),
                str(tool.get("name", "")),
            ) not in used_keys
        ]

        return {
            "selected_tools": top_selected,
            "backup_tools": backup,
            "filtered_out_tools": ranked.get("filtered_out_tools", []),
            "selection_reason": "keyword_fast_path_then_llm_then_ranked",
            "matched_count": len(used_keys),
        }

    @staticmethod
    def _empty_tool_subset(selection_reason: str) -> dict:
        return {
            "selected_tools": [],
            "backup_tools": [],
            "filtered_out_tools": [],
            "selection_reason": selection_reason,
        }
