"""指挥官（Conductor）决策层服务。

职责：
1. 接收用户请求，判断是直接回复还是派发 Agent；
2. 为每个 Agent 子任务匹配合适的模型档位和能力要求；
3. 输出结构化的 ConductorPlan，由下游执行器执行。

设计原则：
- 不把爆炸长度的工具列表塞进指挥官上下文（工具选择交给 Agent）；
- 仅暴露模型池摘要（名称+能力+档位+成本）和 Agent 池摘要（名称+能力）；
- 硬约束校验失败回退到 single_agent，保证系统可用性；
- 指挥官模型通过 public_ai_feature_config 表的 feature_key="conductor" 配置。
"""
import json
import logging
from dataclasses import dataclass
from typing import Any

from injector import inject
from pydantic import BaseModel, Field

from internal.entity.agent_pool_entity import AgentSubPoolRegistry
from internal.entity.conductor_entity import (
    AggregationStrategy,
    ConductorAgentTask,
    ConductorMode,
    ConductorPlan,
    ConductorPlanValidator,
    ConductorRiskLevel,
    MAX_AGENTS_PER_PLAN,
    VALID_MODEL_TIERS,
    resolve_valid_agent_pools,
)
from internal.entity.execution_orchestration_entity import TaskPlan, TaskPlanItem
from internal.entity.orchestrator_entity import normalize_reasoning_effort
from internal.core.agent.freshness_policy import classify_freshness
from internal.service.language_model_service import LanguageModelService
from internal.service.prompt_sync_service import PromptSyncService
from internal.service.cost_policy_service import CostPolicyService

logger = logging.getLogger(__name__)


# =========================================================
# Pydantic Schema：用于 LLM with_structured_output
# =========================================================

class ConductorAgentTaskModel(BaseModel):
    """子任务 schema（LLM 输出契约）。"""
    task_id: str = Field(description="任务唯一 ID，如 t1、t2")
    title: str = Field(description="子任务标题（简短）")
    description: str = Field(description="子任务描述，交给 Agent 执行的具体指令")
    agent_pool: str = Field(
        default="general",
        description="Agent 池归属：general/coding/office/data/research/customer_service/internal_admin",
    )
    agent_id: str = Field(
        default="",
        description=(
            "可选：**已发布 Agent 清单**里的某个 Agent 的 id。"
            "当清单中存在与子任务领域/能力明确匹配的 Agent 时填写，执行侧会按该 Agent 的"
            "角色与模型实例化子代理；没有明确匹配就留空，只用 agent_pool 由通用执行器处理。"
        ),
    )
    required_capabilities: list[str] = Field(
        default_factory=list,
        description="所需能力标签，如 coding/translation/data_analysis",
    )
    reasoning_effort: str = Field(
        default="",
        description=(
            "可选：该子任务的推理强度 none|low|medium|high|max。"
            "留空表示继承整体档位；只在子任务明显比整体更轻/更重时填写。"
        ),
    )
    required_model_capabilities: list[str] = Field(
        default_factory=list,
        description=(
            "这个子任务需要模型**擅长什么**（取值参考「可用模型池摘要」里各模型的 capabilities，"
            "中英文都行，如 编程/深度推理/长上下文/视觉）；系统据此从模型池挑一个具备该能力的模型，"
            "挑不到才回退 model_tier。不确定就留空。"
        ),
    )
    model_id_hint: str = Field(
        default="",
        description=(
            "可选：**直接指定**模型池摘要里的某个 model_id（你确认某个模型最合适时用）。"
            "指定后优先用它；该模型不可用时才回到 required_model_capabilities / model_tier。"
        ),
    )
    model_tier: str = Field(
        default="1",
        description="模型档位：1=轻量省钱 2=标准 3=强模型贵（仅在未给能力需求/模型 ID 时生效）",
    )
    depends_on: list[str] = Field(
        default_factory=list,
        description="依赖的 task_id 列表（multi_agent_parallel 必须为空）",
    )
    risk_level: str = Field(
        default="safe",
        description="风险等级：safe/medium/high",
    )
    expected_output: str = Field(
        default="",
        description="期望输出说明，供 Agent 参考",
    )
    retry_count: int = Field(
        default=0,
        ge=0,
        le=5,
        description="失败重试次数，0 表示不重试",
    )
    retry_interval: float = Field(
        default=0.0,
        ge=0.0,
        le=60.0,
        description="重试间隔秒数",
    )


class ConductorPlanModel(BaseModel):
    """指挥官编排计划 schema（LLM 输出契约）。"""
    execution_mode: str = Field(
        description=(
            "执行模式：direct_answer | single_agent | multi_agent_parallel | "
            "multi_agent_sequential | reject_or_confirm"
        )
    )
    intent: str = Field(description="任务意图简述（一句话）")
    complexity: str = Field(description="复杂度：simple | moderate | complex")
    reason: str = Field(description="决策原因（一句话）")

    direct_answer: str | None = Field(
        default=None,
        description="execution_mode=direct_answer 时，指挥官直接给出的完整回复",
    )

    agents: list[ConductorAgentTaskModel] = Field(
        default_factory=list,
        description="Agent 子任务列表（direct_answer/reject_or_confirm 模式为空）",
    )
    aggregation_strategy: str = Field(
        default="summarize",
        description="多 Agent 结果聚合策略：concat | summarize | best_of",
    )

    needs_clarification: bool = Field(
        default=False,
        description="execution_mode=reject_or_confirm 时，是否需要用户澄清",
    )
    clarification_question: str | None = Field(
        default=None,
        description="需澄清时给用户的问题",
    )
    reject_reason: str | None = Field(
        default=None,
        description="拒绝执行的原因（不合规/超出能力等）",
    )

    risk_level: str = Field(default="safe", description="整体风险等级")
    estimated_cost_tier: str = Field(
        default="low",
        description="预估成本档位：low | medium | high",
    )
    reasoning_effort: str = Field(
        default="medium",
        description=(
            "整体推理强度：none（不思考，直接回答/格式转换）| low（单步工具/简单归纳）| "
            "medium（常规多步工具/领域问答）| high（分析/对比/方案设计）| "
            "max（长文/结构化交付/复杂规划）。按任务难度与成本权衡选择，不要一律给 max。"
        ),
    )


# =========================================================
# 系统提示词（从 DB prompt_template 表加载，YAML→DB 同步由 PromptSyncService 负责）
# =========================================================

# prompt_key 常量，与 internal/core/prompts/routing/conductor.yaml 对应
CONDUCTOR_PROMPT_KEY = "conductor"


def _get_fallback_conductor_prompt() -> str:
    """读取指挥官兜底提示词（系统提示词库可管理，YAML 兜底）。

    默认文本集中在 internal/core/prompts/system_prompts.yaml
    （key=conductor_fallback），管理员可在系统提示词库中编辑覆盖。
    """
    from internal.service.system_prompt_library_service import SystemPromptLibraryService
    return SystemPromptLibraryService().get_prompt_or_default("conductor_fallback")


# =========================================================
# 资源摘要构建
# =========================================================

def _build_agent_pool_summary() -> list[dict[str, Any]]:
    """构建 Agent 池摘要（轻量，不含完整工具列表）。

    只暴露：name + label + description + default_capabilities + task_keywords
    仅包含 visible_to_user=True 的池（internal_admin 不暴露给指挥官 LLM）。
    """
    try:
        registry = AgentSubPoolRegistry()
        pools = registry.list_pools()
        return [
            {
                "name": p.get("name", ""),
                "label": p.get("label", p.get("name", "")),
                "description": p.get("description", ""),
                "capabilities": list(p.get("default_capabilities") or []),
                "task_keywords": list(p.get("task_keywords") or [])[:10],
            }
            for p in pools
            if p.get("visible_to_user", True)
        ]
    except Exception:
        logger.warning("构建 Agent 池摘要失败", exc_info=True)
        return []


def _build_agent_summary(top_k: int = 30) -> list[dict[str, Any]]:
    """**已发布 Agent 的实体级清单（含能力标签）**——指挥官据此挑「谁适合干这个子任务」。

    2026-10-19 新增：此前指挥官只拿到「Agent 池」的池级摘要（域 + 能力标签），
    看不到具体有哪些 Agent、各自擅长什么，只能按池名派活，落不到实体。
    数据源 = `App.agent_metadata`（与 admin / 用户在 App 编辑里维护的是**同一份数据**，
    不新增表、不新增字段）。只暴露必要字段，失败返回空列表（指挥官仍可用池摘要工作）。
    """
    try:
        from internal.extension.database_extension import db
        from internal.model.app import App

        apps = (
            db.session.query(App)
            .filter(App.status == "published", App.is_public.is_(True))
            .order_by(App.updated_at.desc())
            .limit(top_k)
            .all()
        )
        agents: list[dict[str, Any]] = []
        for app in apps:
            meta = getattr(app, "normalized_agent_metadata", None) or {}
            if meta.get("enabled") is False:
                continue
            agents.append(
                {
                    "id": str(app.id),
                    "name": str(app.name or ""),
                    "description": str(app.description or "").replace("\n", " ")[:80],
                    "capabilities": list(meta.get("capabilities") or []),
                    "task_types": list(meta.get("task_types") or [])[:6],
                    "pool": str(meta.get("primary_pool") or ""),
                    "risk_level": str(meta.get("risk_level") or "safe"),
                }
            )
        return agents
    except Exception:
        logger.warning("构建 Agent 清单失败（指挥官仍可用池摘要）", exc_info=True)
        return []


# 模型子池推断关键词（原资源向量索引逻辑迁入，保持指挥官看到的 sub_pool 口径一致）
_MODEL_CODING_KEYWORDS = {"coding", "code", "编程", "代码", "vibe", "deployment", "deploy", "部署", "debug", "排错"}
_MODEL_RESEARCH_KEYWORDS = {"research", "研究", "analysis", "分析", "search", "搜索", "rag", "检索"}


def _infer_model_sub_pool(capabilities: list, model_type: str) -> str:
    """根据模型能力标签和类型推断子池。"""
    caps_lower = {str(c).lower() for c in capabilities}
    # 非对话类模型按类型归类
    if model_type in ("image_generation", "video_generation", "tts", "asr", "ocr"):
        return "creative"
    if model_type == "embedding":
        return "general"
    if model_type == "rerank":
        return "research"
    # 对话类模型按能力标签推断
    if caps_lower & _MODEL_CODING_KEYWORDS:
        return "coding"
    if caps_lower & _MODEL_RESEARCH_KEYWORDS:
        return "research"
    return "general"


def _build_model_summary(top_k: int = 12) -> list[dict[str, Any]]:
    """构建模型池摘要（直查 resource_pool_config，实时数据，轻量）。

    只暴露：model_id + model_name + capabilities + sub_pool + cost_tier + model_type
    不暴露完整 description，避免上下文爆炸。

    ## 按 model_type 分组配额（2026-12-02 修复）

    原实现是「按 tier 升序取全局前 ``top_k`` 个」——实测副作用：

    | 问题 | 实测 |
    |---|---|
    | **生成模型被聊天模型挤占** | 26 个活跃模型只看到 12 个，`chat`/`embedding` 占了大半 |
    | **高 tier 模型永久不可见** | Seedream-5.5（tier=2）、Seedance、Wan2.2（tier=3）从不出现在摘要里 |

    后果：指挥官无法用 ``model_id_hint`` 指定生成模型（它压根不知道有这些模型），
    生成类任务只能靠工具内部写死的模型——这正是「模型选择在 agent 上面」失效的根因。

    现改为**每个 model_type 各自保留前 N 个**（按 tier 升序、同 tier 按创建时间），
    保证每种能力都至少露出低成本档；``top_k`` 解释为「每个 model_type 的配额」。
    """
    try:
        from internal.extension.database_extension import db
        from internal.model.resource_pool_entity import ResourcePoolConfig

        # 按 model_type 分组：只对「会被模型选择决策用到」的类型露出，
        # embedding / rerank / api_tool / web_search 这类是系统内部资源，
        # 露给指挥官没有决策价值，只会挤占上下文。
        visible_types = (
            "chat", "multimodal",
            "image_generation", "video_generation", "tts",
            "ocr", "asr", "digital_human",
        )
        models = (
            db.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.status == "active",
                ResourcePoolConfig.model_type.in_(visible_types),
            )
            .order_by(
                ResourcePoolConfig.model_type.asc(),
                ResourcePoolConfig.tier.asc(),
                ResourcePoolConfig.created_at.asc(),
            )
            .all()
        )

        # 每个 model_type 取前 top_k 个（配额），保证各能力都有代表
        per_type: dict[str, int] = {}
        picked: list[ResourcePoolConfig] = []
        for model in models:
            mtype = str(model.model_type or "chat")
            used = per_type.get(mtype, 0)
            if used >= top_k:
                continue
            per_type[mtype] = used + 1
            picked.append(model)

        return [
            {
                "model_id": str(model.id),
                "model_name": model.display_name or model.model_name,
                "capabilities": list(model.capabilities or []),
                "sub_pool": _infer_model_sub_pool(model.capabilities or [], model.model_type or "chat"),
                "cost_tier": model.tier or "2",
                "model_type": model.model_type or "chat",
            }
            for model in picked
        ]
    except Exception:
        logger.warning("构建模型摘要失败，降级为空列表", exc_info=True)
        return []


def _build_user_context_section(
    query: str,
    conversation_summary: str | None = None,
    budget_level: str = "normal",
    balance_credits: float = 1.0,
    image_url_count: int = 0,
) -> str:
    """构建用户上下文段落。"""
    parts = [f"## 用户请求\n{query}"]
    if conversation_summary:
        parts.append(f"## 会话上下文摘要\n{conversation_summary}")
    parts.append(f"## 预算约束\nbudget_level={budget_level}, balance_credits={balance_credits:.2f}")
    if image_url_count > 0:
        parts.append(f"## 输入模态\n包含 {image_url_count} 张图片")
    # 指挥官在规划前必须知道“今天”是哪一天，否则会把「今天的新闻」按训练知识
    # 判成无需检索的常识问答。时间文案与工具/直答路径共用同一权威来源。
    try:
        from internal.core.agent.business_time import build_current_time_context

        current_time_context = build_current_time_context()
        if current_time_context:
            parts.append(current_time_context)
    except Exception:
        logger.warning("指挥官时间上下文注入失败（不影响规划）", exc_info=True)
    return "\n\n".join(parts)


def _build_resource_section(
    agent_pools: list[dict[str, Any]],
    models: list[dict[str, Any]],
    agents: list[dict[str, Any]] | None = None,
) -> str:
    """构建资源摘要段落：Agent 池 + **Agent 清单** + 模型池（含能力标签）。

    为什么给全这三样（2026-10-19）：指挥官要能回答三个问题——「派给哪类池」
    「具体谁擅长」「这个子任务用哪个模型」。此前只有池摘要 + 模型摘要，
    且模型的 model_id_hint 在 schema 里都不存在（提示词承诺、代码不认）。
    """
    chat_models = [m for m in models if str(m.get("model_type") or "chat") == "chat"]
    other_models = [m for m in models if str(m.get("model_type") or "chat") != "chat"]
    parts = ["## 可用 Agent 池\n" + json.dumps(agent_pools, ensure_ascii=False, indent=2)]
    if agents:
        parts.append(
            "## 已发布 Agent 清单（挑子任务执行者时参考；capabilities 即它擅长的领域）\n"
            + json.dumps(agents, ensure_ascii=False, indent=2)
        )
    parts.append(
        "## 可用对话模型（**给子任务派模型时从这里选**；capabilities 是它擅长的领域）\n"
        + json.dumps(chat_models, ensure_ascii=False, indent=2)
    )
    if other_models:
        parts.append(
            "## 其他模态模型（图像/视频/语音/向量等，仅供了解，不能给子任务当对话模型）\n"
            + json.dumps(other_models, ensure_ascii=False, indent=2)
        )
    parts.append(
        "## 派模型规则\n"
        "1. 先想「这个子任务需要模型擅长什么」，填进 `required_model_capabilities`"
        "（用上面模型的 capabilities 里的词，中英文都行）；\n"
        "2. 你确认某个模型最合适时，可直接填 `model_id_hint`（必须取自上面「可用对话模型」的 model_id）；\n"
        "3. 两者都没有把握时，用 `model_tier` 表达预算档位即可；\n"
        "4. 不确定就不要硬填——填了不可用的模型会退回按能力/档位选择。"
    )
    return "\n\n".join(parts)


# =========================================================
# 指挥官服务
# =========================================================

@inject
@dataclass
class ConductorService:
    """指挥官决策层服务。

    入口方法 plan() 接收用户请求和上下文，返回结构化的 ConductorPlan。
    """
    language_model_service: LanguageModelService
    cost_policy_service: CostPolicyService | None = None

    # ── 主入口 ──────────────────────────────────────────────────

    def plan(
        self,
        query: str,
        *,
        conversation_summary: str | None = None,
        budget_level: str = "normal",
        balance_credits: float = 1.0,
        image_url_count: int = 0,
        allow_multi_agent: bool = True,
    ) -> ConductorPlan:
        """分析用户请求，输出编排计划。

        Args:
            query: 用户原始请求
            conversation_summary: 会话上下文摘要（可选）
            budget_level: 预算等级 normal/strict/loose
            balance_credits: 用户余额（用于预算判断）
            image_url_count: 输入图片数量
            allow_multi_agent: 是否允许规划多 Agent；False 时要求模型只规划单 Agent，
                并在事后做兜底收敛（不再由执行层强行改写计划）。

        Returns:
            ConductorPlan: 经过硬约束校验的编排计划。
            LLM 调用或校验失败时回退到 single_agent 模式。
        """
        try:
            # 已沉淀能力快路径：同一任务签名已有自进化 App 时，直接派发给它。
            # 这是 Conductor 内部的确定性决策（不是第二套规则引擎），用于闭合
            # 「重复任务 → 建 App → 以后复用 → 继续进化」的回路。
            # 带图请求不走快路径：进化 App 未必支持多模态，交回 LLM 判断。
            evolved_plan = (
                self._evolved_app_plan(query)
                if image_url_count <= 0 and allow_multi_agent
                else None
            )
            if evolved_plan is not None:
                return evolved_plan
            # 时效性查询的确定性兜底：不要把「今天的新闻」交给 LLM 决定是否检索。
            # 指挥官偶尔会把它判成 direct_answer，模型只能用训练知识作答，用户
            # 会拿到「知识截止 2024 年」这类过时信息。这里先于 LLM 收口为带工具的
            # 单 Agent；属于路由安全策略，不是第二套规划引擎。
            freshness = classify_freshness(query)
            if freshness.requires_live_info:
                logger.info(
                    "时效性查询强制走带工具 Agent: category=%s single_fact=%s reason=%s query=%s",
                    freshness.category,
                    freshness.single_fact,
                    freshness.reason,
                    query[:80],
                )
                return self._live_info_plan(
                    query,
                    freshness.reason,
                    category=freshness.category,
                    single_fact=freshness.single_fact,
                )
            plan_model = self._invoke_llm(
                query=query,
                conversation_summary=conversation_summary,
                budget_level=budget_level,
                balance_credits=balance_credits,
                image_url_count=image_url_count,
                allow_multi_agent=allow_multi_agent,
            )
            plan = self._to_plan(plan_model)
            ok, err = ConductorPlanValidator.validate(plan)
            if not ok:
                # 一次纠错重试：把校验失败原因回喂模型修正。
                # 背景：LLM 偶发幻觉（如输出不存在的 agent_pool）会让整条编排退化为
                # 「简单问答」；错误原因对模型是强信号，通常一次即可修正。
                # 只重试一次：持续失败说明是系统性输入问题，继续重试只会烧 token。
                logger.warning("指挥官计划校验失败: %s，回喂错误重试一次", err)
                plan_model = self._invoke_llm(
                    query=query,
                    conversation_summary=conversation_summary,
                    budget_level=budget_level,
                    balance_credits=balance_credits,
                    image_url_count=image_url_count,
                    validation_error=err,
                    allow_multi_agent=allow_multi_agent,
                )
                plan = self._to_plan(plan_model)
                ok, err = ConductorPlanValidator.validate(plan)
                if not ok:
                    logger.warning("指挥官纠错重试后仍校验失败: %s, 回退到 single_agent", err)
                    return self._fallback_plan(query, f"validation_failed: {err}")
            return self._apply_multi_agent_policy(plan, allow_multi_agent, query)
        except Exception as exc:
            logger.exception("指挥官决策失败，回退到 single_agent: %s", exc)
            return self._fallback_plan(query, f"exception: {exc}")

    def _apply_multi_agent_policy(
        self, plan: ConductorPlan, allow_multi_agent: bool, query: str = ""
    ) -> ConductorPlan:
        """把「是否允许多 Agent」作为规划约束收敛计划。

        正常情况下模型已按提示词输出单 Agent；这里是防御性兜底：
        若仍返回 multi_agent_*，收敛为单 Agent 计划（不再由执行层事后改写）。
        """
        if allow_multi_agent or plan.execution_mode not in {
            ConductorMode.MULTI_AGENT_PARALLEL.value,
            ConductorMode.MULTI_AGENT_SEQUENTIAL.value,
            "multi_agent",
        }:
            return plan
        if not plan.agents:
            return self._fallback_plan(plan.intent or "multi_agent_disabled", "multi_agent_disabled")
        tiers = [
            int(agent.model_tier) if str(agent.model_tier).isdigit() else 1
            for agent in plan.agents
        ]
        merged = ConductorAgentTask(
            task_id="t1",
            title=plan.agents[0].title or "综合处理",
            description=query or plan.reason or plan.intent or "",
            agent_pool=plan.agents[0].agent_pool or "general",
            # 不指定具体 App：多子任务被合并后，任意单个子 Agent 的身份都不再准确。
            agent_id="",
            model_tier=str(max(tiers) if tiers else 2),
            risk_level=plan.risk_level,
            reasoning_effort=plan.reasoning_effort,
        )
        return ConductorPlan(
            execution_mode=ConductorMode.SINGLE_AGENT.value,
            intent=plan.intent,
            complexity=plan.complexity,
            reason=f"{plan.reason} | multi_agent_disabled",
            agents=[merged],
            aggregation_strategy=AggregationStrategy.CONCAT.value,
            risk_level=plan.risk_level,
            estimated_cost_tier=plan.estimated_cost_tier,
            reasoning_effort=plan.reasoning_effort,
        )

    def _evolved_app_plan(self, query: str) -> ConductorPlan | None:
        """按任务签名命中已沉淀的进化 App，生成确定性派发计划。

        - 只认 `status=published` + `is_public=true` + `evolution_managed=true` 的平台 App；
        - 命中失败/任何异常都返回 None，交回 LLM 正常决策，不阻断主链路；
        - 用 multi_agent_parallel + 单任务，复用既有子代理身份解析与工具面。
        """
        try:
            from internal.extension.database_extension import db
            from internal.model import App
            from internal.service.agent_evolution_matcher import (
                AgentEvolutionMatcher,
            )
            from internal.service.task_episode_service import normalize_task_signature

            signature = normalize_task_signature(query)
            if not signature:
                return None
            # 精确签名优先；未命中时 matcher 内部做语义近似（带阈值与字面重叠约束）。
            state = AgentEvolutionMatcher.match(query)
            if state is None:
                return None
            app = db.session.query(App).filter(App.id == state.app_id).first()
            if (
                app is None
                or str(app.status or "") != "published"
                or app.account_id is not None
                or not bool(getattr(app, "is_public", False))
            ):
                return None
            meta = getattr(app, "normalized_agent_metadata", None) or {}
            if not bool(meta.get("evolution_managed")):
                return None
            tier = str(meta.get("model_tier") or "2").strip()
            tier = {"light": "1", "standard": "2", "strong": "3"}.get(tier, tier)
            if tier not in VALID_MODEL_TIERS:
                tier = "2"
            pool = str(meta.get("primary_pool") or "general").strip()
            if pool not in resolve_valid_agent_pools():
                pool = "general"
            risk = str(meta.get("risk_level") or "safe").strip()
            if risk not in {level.value for level in ConductorRiskLevel}:
                risk = ConductorRiskLevel.SAFE.value
            logger.info(
                "Conductor 命中已沉淀 App signature=%s app=%s name=%s",
                signature[:60],
                app.id,
                app.name,
            )
            plan = ConductorPlan(
                execution_mode=ConductorMode.MULTI_AGENT_PARALLEL.value,
                intent=f"复用已沉淀能力：{app.name}",
                complexity="moderate",
                reason="evolution_signature_match",
                agents=[
                    ConductorAgentTask(
                        task_id="t1",
                        title=app.name or "已沉淀能力",
                        description=query,
                        agent_pool=pool,
                        agent_id=str(app.id),
                        model_tier=tier,
                        risk_level=risk,
                        reasoning_effort="low",
                    )
                ],
                aggregation_strategy=AggregationStrategy.BEST_OF.value,
                risk_level=risk,
                estimated_cost_tier="low",
                reasoning_effort="low",
            )
            ok, err = ConductorPlanValidator.validate(plan)
            if not ok:
                logger.warning("进化 App 快路径计划校验失败: %s", err)
                return None
            return plan
        except Exception:
            logger.warning("Conductor 进化 App 快路径失败，回退 LLM 决策", exc_info=True)
            return None

    def repair_plan(
        self,
        original_query: str,
        failures: list[dict],
    ) -> ConductorPlan:
        """基于失败反馈重新规划任务。

        failures 来自 ExecutionCoordinatorService：既含硬错误（errors），
        也含子代理主动申明的「无法完成」（blocked + blocking_reason）。
        """
        def _describe(item: dict) -> str:
            parts = list(item.get("errors") or [])
            if item.get("blocked"):
                reason = str(item.get("blocking_reason") or "").strip()
                parts.append(f"无法完成：{reason}" if reason else "无法完成")
            return ", ".join(parts) if parts else "未达成（未提供原因）"

        feedback = "\n".join(
            f"- {item.get('task_id', '')}: {_describe(item)}"
            for item in failures
        )
        revised_query = (
            f"{original_query}\n\n"
            "以下是上一次执行失败的信息，请重新规划任务：\n"
            f"{feedback}\n\n"
            "复盘中请判断：是否需要调整子任务拆解，或为失败子任务指定更高的模型档位 / 更强的 Agent 池，"
            "避免沿用与上次完全相同的方案再次失败。"
        )
        return self.plan(revised_query)

    def to_task_plan(
        self,
        plan: ConductorPlan,
        original_query: str = "",
    ) -> TaskPlan:
        """把 ConductorPlan 转成可执行的 TaskPlan。"""
        execution_mode = self._MODE_MAP.get(
            plan.execution_mode,
            ConductorMode.SINGLE_AGENT.value,
        )
        items = [
            TaskPlanItem(
                task_id=agent.task_id,
                title=agent.title,
                description=agent.description,
                agent_pool=agent.agent_pool,
                required_capabilities=list(agent.required_capabilities),
                # 修复/重规划路径此前**丢档位与模型意图**（只搬 required_capabilities），
                # 导致重试的子任务一律回退宿主主模型——失败后「换个更强的模型再试」的
                # 复盘指令因此形同虚设。这里补齐三件套的搬运。
                required_model_capabilities=list(agent.required_model_capabilities),
                model_tier=agent.model_tier or "",
                model_id_hint=agent.model_id_hint or "",
                depends_on=list(agent.depends_on),
                execution_order=index,
                risk_level=agent.risk_level,
                reasoning_effort=normalize_reasoning_effort(agent.reasoning_effort, default=""),
                agent_id=agent.agent_id or agent.task_id,
                retry_count=agent.retry_count,
                retry_interval=agent.retry_interval,
            )
            for index, agent in enumerate(plan.agents)
        ]
        return TaskPlan(
            original_query=original_query or plan.intent,
            items=items,
            execution_mode=execution_mode,
            reason=plan.reason,
            aggregation_strategy=plan.aggregation_strategy,
            reasoning_effort=normalize_reasoning_effort(plan.reasoning_effort),
        )

    # ── LLM 调用 ───────────────────────────────────────────────

    def _invoke_llm(
        self,
        query: str,
        conversation_summary: str | None,
        budget_level: str,
        balance_credits: float,
        image_url_count: int,
        validation_error: str = "",
        allow_multi_agent: bool = True,
    ) -> ConductorPlanModel:
        """调用指挥官 LLM，返回结构化计划。

        `validation_error` 非空时为**纠错重试**：把上次输出被硬约束校验拒绝的原因
        附在提示词尾部，要求模型对照约束重新输出完整计划。
        """
        llm = self.language_model_service.get_feature_model("conductor")
        from internal.lib.structured_output import with_structured_output_fallback
        structured_llm = with_structured_output_fallback(llm, ConductorPlanModel)

        agent_pools = _build_agent_pool_summary()
        agents = _build_agent_summary()
        models = _build_model_summary()

        # 从 DB 加载 prompt（admin 可在后台编辑覆盖）
        system_prompt = PromptSyncService.get_prompt(
            CONDUCTOR_PROMPT_KEY,
            max_agents=MAX_AGENTS_PER_PLAN,
        )
        if not system_prompt:
            logger.warning("DB 中未找到 conductor prompt，使用兜底 prompt")
            system_prompt = _get_fallback_conductor_prompt().format(max_agents=MAX_AGENTS_PER_PLAN)

        user_section = _build_user_context_section(
            query=query,
            conversation_summary=conversation_summary,
            budget_level=budget_level,
            balance_credits=balance_credits,
            image_url_count=image_url_count,
        )
        resource_section = _build_resource_section(agent_pools, models, agents)

        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        plan_instruction = SystemPromptLibraryService().get_prompt_or_default(
            "conductor_plan_instruction"
        )
        correction_section = ""
        if validation_error:
            correction_section = f"""

---

# 上次输出被系统校验拒绝（必须修正后重出）
{validation_error}

请严格对照「硬约束」重新输出**完整**计划：agent_pool 只能取上面列出的枚举值（general / coding / office / data / research / customer_service / internal_admin），model_tier 只能取 1/2/3，depends_on 只能引用本次计划内已存在的 task_id。不要解释，直接输出修正后的 JSON。"""
        multi_agent_section = ""
        if not allow_multi_agent:
            multi_agent_section = """

---

# 本次运行约束（优先级最高）
- 禁止使用 multi_agent_parallel / multi_agent_sequential；
- execution_mode 只能是 direct_answer / single_agent / reject_or_confirm；
- 即使任务复杂，也交给一个 Agent 完成。"""
        prompt = f"""{system_prompt}

---

{user_section}

---

{resource_section}

---

{plan_instruction}{multi_agent_section}{correction_section}"""
        # 复用 LLMActivityProbe 探针：用 stream() 替代 invoke() 获取 token 活性，
        # 后台线程每 60s 检测一次，LLM 持续产出 chunk 则不干扰（复杂需求可运行数小时），
        # 仅在 LLM 死机（60s 无 chunk）时才终止调用。
        # 比固定超时更合理：正常长任务不受影响，死机时能快速检测并回退。
        from internal.service.memory.llm_activity_probe import (
            LLMActivityProbe,
            LLMActivityTimeoutError,
        )
        try:
            response = LLMActivityProbe.invoke_structured_with_probe(
                llm,
                ConductorPlanModel,
                prompt,
                feature_key="conductor",
            )
        except LLMActivityTimeoutError:
            raise
        except Exception:
            raise
        # 指挥官 LLM 计费：conductor 是 billable=false 的 feature_key（见
        # public_ai_feature_config 表），不扣用户额度。charge_for_feature 的实际签名为
        # (credit_service, account_id, feature_key, token_count)，需要 credit_service 与
        # account_id，而 _invoke_llm 上下文中不可得，故此处仅记录 token usage 到日志，
        # 供成本统计与对账使用。
        try:
            usage = getattr(response, "usage_metadata", None) or {}
            input_tokens = usage.get("input_tokens", 0) if isinstance(usage, dict) else 0
            output_tokens = usage.get("output_tokens", 0) if isinstance(usage, dict) else 0
            if input_tokens or output_tokens:
                logger.info(
                    "指挥官 LLM token usage: input=%d, output=%d",
                    input_tokens, output_tokens,
                )
        except Exception:
            logger.warning("指挥官 LLM token usage 记录失败", exc_info=True)
        return response

    # ── 计划转换 ───────────────────────────────────────────────

    @staticmethod
    def _to_plan(model: ConductorPlanModel) -> ConductorPlan:
        """将 Pydantic 模型转换为 ConductorPlan dataclass。"""
        agents = [
            ConductorAgentTask(
                task_id=a.task_id,
                title=a.title,
                description=a.description,
                agent_pool=a.agent_pool,
                agent_id=str(a.agent_id or "").strip(),
                required_capabilities=list(a.required_capabilities),
                required_model_capabilities=list(a.required_model_capabilities),
                model_tier=a.model_tier,
                # 指挥官显式指定的模型：采纳（下游只认池内 active 行 + 有可用 Key，
                # 不满足时按 required_model_capabilities → model_tier 逐级回退并记日志）。
                # 历史实现把它固定成 None，导致提示词里承诺的 model_id_hint 从未生效。
                model_id_hint=str(a.model_id_hint or "").strip() or None,
                depends_on=list(a.depends_on),
                risk_level=a.risk_level,
                reasoning_effort=normalize_reasoning_effort(a.reasoning_effort, default=""),
                expected_output=a.expected_output,
                retry_count=a.retry_count,
                retry_interval=a.retry_interval,
            )
            for a in model.agents
        ]
        return ConductorPlan(
            execution_mode=model.execution_mode,
            intent=model.intent,
            complexity=model.complexity,
            reason=model.reason,
            direct_answer=model.direct_answer,
            agents=agents,
            aggregation_strategy=model.aggregation_strategy,
            needs_clarification=model.needs_clarification,
            clarification_question=model.clarification_question,
            reject_reason=model.reject_reason,
            risk_level=model.risk_level,
            estimated_cost_tier=model.estimated_cost_tier,
            reasoning_effort=normalize_reasoning_effort(model.reasoning_effort),
        )

    @staticmethod
    def _live_info_plan(
        query: str,
        reason: str,
        *,
        category: str = "",
        single_fact: bool = False,
    ) -> ConductorPlan:
        """为时效性查询构造确定性的单 Agent 计划（必须带检索工具）。

        不交给 LLM 决定是否检索：新闻/天气/价格/当前时间等查询一旦被误判为
        direct_answer，模型只能凭训练知识回答，必然产生过时信息。

        ``single_fact``（2026-12-08）：单一事实查询（今天天气、当前股价、汇率、
        航班状态）**不派给 research 垂类**。research 池的执行者提示词要求
        「复合问题拆成 2–4 个检索点分别查」「关键事实至少两源」，对「今天天气」
        这种一问一值就是过度检索——实测同一句天气查询发两次 web_search、每次
        都计费（search_provider_service 的幂等键含 query 哈希，换词即新单）。
        判定维度比「是否时效」更细：**时效 ≠ 需要多源研究**。
        """
        pools = resolve_valid_agent_pools()
        effort = "low" if category in {
            "news", "time", "fresh_domain", "search", "english_fresh",
        } else "medium"
        # 工具名额（2026-12-05）：搜索类查询要从「主 Agent + 检索工具」升级为
        # 「主 Agent + 搜索三件套」，`simple` 只给 3 个名额（cost_policy 的
        # max_tool_count），刚好够 web_search + web_extract + browser_action 但
        # **没有余量**容纳其他必要工具（如 current_time 判断"今天"到底哪天）。
        # 实测「今天上海天气怎么样」在 simple 下 selected=3 个，其中 2 个是
        # web_extract/browser_action，current_time 被挤掉——而回答"今天"必须有它。
        #
        # `time` 保持 simple：问时间的查询不需要检索三件套，提档纯属浪费成本。
        _SEARCH_LIKE = {"news", "search", "fresh_domain", "english_fresh",
                        "current_event", "search_domain"}
        complexity = "moderate" if category in _SEARCH_LIKE else "simple"
        # 池分配（2026-12-05）：只有**真正需要检索**的类别才派给 research 垂类；
        # 纯时间查询（`time`）留在 general。
        #
        # 为什么：`research` 池的执行者是「小钰搜索」（专职检索员，
        # 提示词是拆解/交叉验证/来源标注那套），让它回答「现在几点」是错配——
        # 它会去检索而不是直接用 current_time 答，既慢又浪费搜索额度。
        # 搜索池缺失时仍回落 general（fail-open，不阻断）。
        #
        # 2026-12-08 再收一层：`single_fact` 查询（今天天气/当前股价/汇率/航班）
        # 也留在 general —— 它们需要检索，但**不需要多源交叉验证**。派给 research
        # 会触发「拆 2-4 个检索点」，同一句天气查询搜两次、扣两次检索费。
        needs_retrieval = category in _SEARCH_LIKE and not single_fact
        pool = "research" if needs_retrieval and "research" in pools else "general"
        if pool not in pools and pools:
            pool = sorted(pools)[0]
        return ConductorPlan(
            execution_mode=ConductorMode.SINGLE_AGENT.value,
            intent="实时信息查询",
            complexity=complexity,
            reason=f"时效性查询，必须检索后再回答: {reason}",
            agents=[
                ConductorAgentTask(
                    task_id="t1",
                    title="检索实时信息",
                    description=query,
                    agent_pool=pool,
                    required_capabilities=["web_search"],
                    model_tier="2",
                    risk_level=ConductorRiskLevel.SAFE.value,
                    expected_output=(
                        # 单一事实查询显式要求「只搜一次」：模型在看不到这条约束时
                        # 会按通用检索习惯换词重搜（实测两次、两次计费）。
                        "检索一次即可确定答案，不要为同一对象换关键词重复检索；"
                        "基于检索结果回答，标注日期与来源；"
                        "检索失败时明确说明无法获取实时信息，不得用训练数据冒充。"
                        if single_fact
                        else (
                            "基于实时检索结果回答，标注日期与来源；"
                            "检索失败时明确说明无法获取实时信息，不得用训练数据冒充。"
                        )
                    ),
                    reasoning_effort=effort,
                )
            ],
            aggregation_strategy=AggregationStrategy.CONCAT.value,
            risk_level=ConductorRiskLevel.SAFE.value,
            estimated_cost_tier="medium" if complexity == "moderate" else "low",
            reasoning_effort=effort,
        )

    @staticmethod
    def _fallback_plan(query: str, reason: str) -> ConductorPlan:
        """校验或调用失败时回退。

        普通问题回退到 direct_answer，避免 FunctionCallAgent 循环持续烧 token；
        但时效性查询不能这样退化——直答没有检索保证，会把旧知识当新闻回答。
        因此时效查询即使指挥官失败，也回退到带工具的 single_agent。
        """
        freshness = classify_freshness(query)
        if freshness.requires_live_info:
            return ConductorService._live_info_plan(
                query,
                f"指挥官回退: {reason}（{freshness.reason}）",
                category=freshness.category,
            )
        return ConductorPlan(
            execution_mode=ConductorMode.DIRECT_ANSWER.value,
            intent="fallback",
            complexity="simple",
            reason=f"指挥官回退: {reason}",
            agents=[],
            aggregation_strategy=AggregationStrategy.CONCAT.value,
            risk_level=ConductorRiskLevel.SAFE.value,
            estimated_cost_tier="low",
        )

    # ── 档位对齐：请求档位 → 模型池**实际可执行**档位 ──────────────
    # 说明：视觉/长上下文不再「升级到 4/5 档」。历史实现把 capability 升级成
    # tier4/tier5，但模型池没有这两个档位的策略/模型，下游按档位取模只能静默
    # 回落到默认模型（routing 日志显示 tier4、实际跑的是别的档位）。
    # 能力需求统一走 required_model_capabilities → 执行侧按能力选模
    # （multi_agent_executor 的既定优先级），档位只表达算力/成本，且必须存在。

    def _resolve_effective_tier(
        self,
        agent: ConductorAgentTask,
    ) -> tuple[str, dict[str, Any] | None]:
        """解析 Agent 子任务的实际可执行档位（单一权威：模型池）。

        返回 ``(effective_tier, degradation)``：
        - 请求档位有 active chat 模型 → 原样返回，``degradation=None``；
        - 缺模型 → 显式降级到最近的可用档位并返回降级证据（写 routing 日志/告警字段）；
        - 模型池完全为空 → 保留请求档位（下游按宿主模型兜底，同路径会记 warning）。
        """
        base_tier = agent.model_tier if agent.model_tier in {"1", "2", "3"} else "1"
        try:
            from internal.service.runtime_model_pool_service import RuntimeModelPoolService

            pool_service = RuntimeModelPoolService(db=self.language_model_service.db)
            resolution = pool_service.resolve_dispatch_tier(base_tier, "chat")
        except Exception:
            logger.warning(
                "指挥官档位解析失败，沿用请求档位 task=%s tier=%s",
                agent.task_id,
                base_tier,
                exc_info=True,
            )
            return base_tier, None
        if not resolution.effective_tier:
            return base_tier, {
                "task_id": agent.task_id,
                "requested_tier": base_tier,
                "effective_tier": "",
                "reason": resolution.reason,
            }
        if resolution.degraded:
            return resolution.effective_tier, {
                "task_id": agent.task_id,
                "requested_tier": base_tier,
                "effective_tier": resolution.effective_tier,
                "reason": resolution.reason,
            }
        return resolution.effective_tier, None

    # ── 转换为 RoutingDecision 兼容格式 ────────────────────────

    # ConductorMode → 现有 ExecutionMode 映射
    _MODE_MAP = {
        ConductorMode.DIRECT_ANSWER.value: "direct_answer",
        ConductorMode.SINGLE_AGENT.value: "single_agent",
        ConductorMode.MULTI_AGENT_PARALLEL.value: "multi_agent_parallel",
        ConductorMode.MULTI_AGENT_SEQUENTIAL.value: "multi_agent_sequential",
        ConductorMode.REJECT_OR_CONFIRM.value: "reject_or_confirm",
    }

    def to_routing_decision_dict(self, plan: ConductorPlan) -> dict[str, Any]:
        """将 ConductorPlan 转换为 RoutingDecision 兼容的 dict。

        使指挥官输出能复用现有 DirectAnswerExecutor/SingleAgentExecutor/MultiAgentExecutor。
        现有执行器通过 routing_decision.get("execution_mode") 等方式消费此 dict。

        指挥官特有字段（direct_answer/clarification_question/reject_reason）
        通过 task_plan_summary 传递，执行器可从中读取。
        """
        execution_mode = self._MODE_MAP.get(plan.execution_mode, "single_agent")
        is_multi_agent = execution_mode in {
            "multi_agent", "multi_agent_parallel", "multi_agent_sequential"
        }
        needs_agent = execution_mode not in {"direct_answer", "reject_or_confirm"}

        # 推荐模型档位：取 agents 中**实际可执行**的最高档位。
        # 请求档位缺模型时先显式降级（否则 routing 日志的 model_tier 与实际执行模型不一致）。
        recommended_tier = "1"
        tier_degradations: list[dict[str, Any]] = []
        if plan.agents:
            tiers: list[int] = []
            for agent in plan.agents:
                effective_tier, degradation = self._resolve_effective_tier(agent)
                if degradation is not None:
                    tier_degradations.append(degradation)
                tiers.append(int(effective_tier) if effective_tier.isdigit() else 1)
            if tiers:
                recommended_tier = str(max(tiers))
        if tier_degradations:
            logger.warning(
                "指挥官推荐档位显式降级：%s",
                "; ".join(
                    f"task={item['task_id']} {item['requested_tier']}→"
                    f"{item['effective_tier'] or '模型池空(下游兜底)'}"
                    for item in tier_degradations
                ),
            )

        # agent_subset：供现有执行器读取的 Agent 子集
        selected_agents = [a.to_dict() for a in plan.agents]
        agent_subset = {
            "selected": selected_agents,
            "selected_agents": selected_agents,  # 兼容 MultiAgentExecutor 读取的键名
            "aggregation_strategy": plan.aggregation_strategy,
            "source": "conductor",
        }

        # task_plan_summary：传递指挥官的完整计划
        task_plan_summary = {
            "intent": plan.intent,
            "complexity": plan.complexity,
            "reason": plan.reason,
            "direct_answer": plan.direct_answer,
            "agents": [a.to_dict() for a in plan.agents],
            "aggregation_strategy": plan.aggregation_strategy,
            "needs_clarification": plan.needs_clarification,
            "clarification_question": plan.clarification_question,
            "reject_reason": plan.reject_reason,
            "estimated_cost_tier": plan.estimated_cost_tier,
            # 档位降级证据：路由日志/task_plan_summary 可据此核对
            # 「推荐档位 = 实际执行档位」，不再出现静默伪装。
            "tier_resolution": {
                "degraded": bool(tier_degradations),
                "items": tier_degradations,
            },
        }

        return {
            "intent": plan.intent,
            "complexity": plan.complexity,
            "execution_mode": execution_mode,
            "needs_tools": needs_agent and bool(plan.agents),
            "needs_agent": needs_agent,
            "needs_multi_agent": is_multi_agent,
            "reasoning_effort": normalize_reasoning_effort(plan.reasoning_effort),
            "recommended_model_tier": recommended_tier,
            "risk_level": plan.risk_level,
            "reason": plan.reason,
            "agent_subset": agent_subset,
            # 工具子集不在指挥官层构建：由 OrchestratorService 消费本决策时经
            # build_tool_subset（唯一权威入口）按 cost_policy.max_tool_count 填充，
            # 指挥官始终不接触工具清单。
            "tool_subset": None,
            "cost_policy": {"allowed": True, "reason": "conductor_default_allow"},
            "billing_events": [],
            "task_plan_summary": task_plan_summary,
            "synthesis_summary": None,
        }

    def decide(
        self,
        query: str,
        *,
        budget_level: str = "normal",
        balance_credits: float = float("inf"),
        image_url_count: int = 0,
        allow_multi_agent: bool = True,
        conversation_summary: str | None = None,
    ) -> dict:
        """生成可直接消费的 RoutingDecision（补齐成本策略）。

        工具子集不在此构建——由 OrchestratorService 消费本决策时经
        build_tool_subset（唯一权威入口）统一填充，避免并行第二套实现。
        """
        plan = self.plan(
            query,
            conversation_summary=conversation_summary,
            budget_level=budget_level,
            balance_credits=balance_credits,
            image_url_count=image_url_count,
            allow_multi_agent=allow_multi_agent,
        )
        decision = self.to_routing_decision_dict(plan)
        decision["cost_policy"] = self._build_cost_policy(
            plan,
            budget_level=budget_level,
            balance_credits=balance_credits,
        )
        return decision

    def _build_cost_policy(
        self,
        plan: ConductorPlan,
        *,
        budget_level: str,
        balance_credits: float,
    ) -> dict:
        if self.cost_policy_service is None:
            return {"allowed": True, "reason": "no_cost_policy_service"}
        return self.cost_policy_service.build_policy(
            task_complexity=plan.complexity,
            budget_level=budget_level,
            balance_credits=balance_credits,
            reasoning_effort=plan.reasoning_effort,
        )
