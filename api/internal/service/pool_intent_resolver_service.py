import logging

from injector import inject
from pydantic import BaseModel, Field

from internal.entity.agent_pool_entity import AgentSubPoolRegistry
from internal.service.language_model_service import LanguageModelService


logger = logging.getLogger(__name__)


INTENT_TO_POOL = {
    "deep_thinking_task": "general",
    "vertical_agent_task": "general",
    "multi_agent_task": "general",
    "tool_task": "general",
    "general_qa": "general",
    "high_risk_operation": "internal_admin",
}


class PoolMatchResult(BaseModel):
    """LLM 子池匹配结构化输出。"""

    matched_pools: list[str] = Field(
        description="匹配的子池标识名列表，按相关度从高到低排列"
    )
    reason: str = Field(default="", description="简短匹配理由")


@inject
class PoolIntentResolver:
    def __init__(self, registry=None, language_model_service: LanguageModelService = None):
        self.registry = registry or AgentSubPoolRegistry()
        self.language_model_service = language_model_service

    def resolve(self, query: str, classifier_result: dict | None = None) -> dict:
        matched_pools: list[str] = []
        pool_reasons: list[dict] = []

        # 第 0 步：基于 TaskClassifier 的 intent 做初步映射
        if classifier_result and classifier_result.get("intent"):
            intent = classifier_result["intent"]
            intent_pool = INTENT_TO_POOL.get(intent)
            if intent_pool and intent_pool not in matched_pools:
                normalized = self.registry.normalize_pool_name(intent_pool)
                if normalized not in matched_pools:
                    matched_pools.append(normalized)
                    pool_reasons.append(
                        {"pool": normalized, "reason": f"intent:{intent}"}
                    )

        # 第 1 步：关键词匹配优先（命中即返回，速度快、零成本）
        text = query or ""
        for pool in self.registry.list_pools():
            pool_name = pool["name"]
            if pool_name in matched_pools:
                continue
            keywords = pool.get("task_keywords") or []
            keyword = self._first_keyword(text, keywords)
            if keyword is None:
                continue
            matched_pools.append(pool_name)
            pool_reasons.append({"pool": pool_name, "reason": f"keyword:{keyword}"})

        # 第 2 步：LLM 语义匹配兜底（仅在 intent 映射与关键词均零命中时调用，处理模糊 query）
        # 注意：intent 已映射或关键词已命中任何池时跳过 LLM，避免冗余调用与 30s 超时阻塞
        has_keyword_hit = any(
            r.get("reason", "").startswith("keyword:") for r in pool_reasons
        )
        has_intent_hit = any(
            r.get("reason", "").startswith("intent:") for r in pool_reasons
        )
        if not has_keyword_hit and not has_intent_hit and self.language_model_service is not None:
            try:
                llm_pools = self._resolve_with_llm(query)
                if llm_pools:
                    for pool_name in llm_pools:
                        if pool_name not in matched_pools:
                            normalized = self.registry.normalize_pool_name(pool_name)
                            if normalized not in matched_pools:
                                matched_pools.append(normalized)
                                pool_reasons.append(
                                    {"pool": normalized, "reason": "llm:semantic"}
                                )
            except Exception:
                logger.warning("LLM 子池匹配失败，降级到关键词匹配结果", exc_info=True)

        if not matched_pools:
            matched_pools = ["general"]
            pool_reasons = [{"pool": "general", "reason": "fallback:general"}]
        return {"matched_pools": matched_pools, "pool_reasons": pool_reasons}

    def _resolve_with_llm(self, query: str) -> list[str]:
        """用 LLM 判断用户消息应归入哪些子池。

        LLM 调用为非关键路径，使用较短超时（10s）避免阻塞主流程。
        超时/失败时返回空列表，由上层降级到 general 池。
        """
        pools = self.registry.list_pools()
        visible_pools = [p for p in pools if p.get("visible_to_user", True)]
        if not visible_pools:
            return []

        pool_descriptions = "\n".join(
            f"- {p['name']}：{p.get('label', p['name'])}，{p.get('description', '')}"
            f"（能力：{', '.join(p.get('default_capabilities') or [])}）"
            for p in visible_pools
        )

        import concurrent.futures
        llm = self.language_model_service.get_feature_model("pool_intent_resolution")
        from internal.lib.structured_output import with_structured_output_fallback
        structured = with_structured_output_fallback(llm, PoolMatchResult)
        prompt = self._build_prompt(query, pool_descriptions, visible_pools)

        # LLM 子池匹配为优化项，10 秒未返回则放弃，避免阻塞主流程
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                from internal.service.model_failover_context import propagate_context

                future = executor.submit(propagate_context(structured.invoke), prompt)
                result = future.result(timeout=10.0)
        except concurrent.futures.TimeoutError:
            logger.warning("_resolve_with_llm: LLM 调用 10s 超时，返回空列表")
            return []
        valid_names = {p["name"] for p in visible_pools}
        return [name for name in result.matched_pools if name in valid_names]

    @staticmethod
    def _build_prompt(query: str, pool_descriptions: str, pools: list[dict]) -> str:
        from internal.service.system_prompt_library_service import SystemPromptLibraryService

        pool_names = "、".join(p["name"] for p in pools)
        template = SystemPromptLibraryService().get_prompt_or_default(
            "pool_intent_resolver_prompt"
        )
        return template.format(
            pool_descriptions=pool_descriptions,
            query=query,
            pool_names=pool_names,
        )

    @staticmethod
    def _first_keyword(text: str, keywords: list[str]) -> str | None:
        lowered = text.lower()
        for keyword in keywords:
            if keyword.lower() in lowered:
                return keyword
        return None
