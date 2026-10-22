"""LLM 实体/关系抽取与摘要生成器。

为记忆写入路径（FULL / SUMMARY）提供：
    - 实体与三元组关系抽取（供 LedgerWriter 写入 Neo4j TKG）
    - 内容摘要生成（SUMMARY 路径用）

降级策略:
    LLM 调用失败时返回空列表或空字符串，主流程不中断。
"""

import logging
import re
from typing import Any, Optional

from pydantic import BaseModel, Field

from internal.service.language_model_service import LanguageModelService

logger = logging.getLogger(__name__)


# LLM 调用超时（秒）—— 实体抽取比简单确认更耗时，留 30s
_LLM_TIMEOUT_SECONDS = 30.0


# 实体名黑名单：**对话角色与通用指代**在知识图谱里没有记忆价值，而 LLM 从
# `User: ... Assistant: ...` 这类对话文本里会稳定地把它们抽成"实体"
# （实测 785 个实体节点中 user/User 29 个、assistant 18 个、用户 10 个）。
# 它们既不可检索、又让图谱看起来"一堆看不懂的东西"，故在**抽取出口**统一剔除。
# 只剔除明确的角色/指代噪音，不剔除概念词（如"长期记忆""身份信息"）。
_ENTITY_NAME_DENYLIST = frozenset({
    "user", "assistant", "system", "ai", "bot", "human", "agent",
    "用户", "助手", "系统", "机器人", "我", "你", "他", "她", "它",
    "我们", "你们", "他们", "本人", "对方",
})

# 实体名长度上限：超长多半是 LLM 把整句话当成了实体名
_ENTITY_NAME_MAX_LENGTH = 40


def normalize_entity_name(name: str) -> str:
    """归一实体名：去首尾空白与包裹引号（LLM 常给实体名套引号）。"""
    cleaned = str(name or "").strip()
    for left, right in (('"', '"'), ("'", "'"), ("「", "」"), ("“", "”")):
        if len(cleaned) >= 2 and cleaned.startswith(left) and cleaned.endswith(right):
            cleaned = cleaned[1:-1].strip()
    return cleaned


def _strip_parenthetical(name: str) -> str:
    """去掉括号补充（中英文括号）后的主干：`我（Assistant）` → `我`。

    LLM 给角色/指代加括号注解是常见形态（实测存在 `我（Assistant）`
    这类节点），只判原始串会漏过黑名单。
    """
    import re

    return re.sub(r"[（(][^）)]*[）)]", "", name).strip()


# UUID / 32/40/64 位十六进制串是标识符而非语义实体；LLM 抽取偶尔会把它们
# 当实体写入，导致图谱出现「005b51eb-...」这类不可读节点。
_IDENTIFIER_LIKE = re.compile(
    r"^(?:"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}"
    r")$"
)


def is_meaningful_entity_name(name: str) -> bool:
    """实体名是否值得入库：非空、不超长、不是对话角色/指代、含实际字符。

    为什么必须过滤：写入侧原本**零过滤**，LLM 抽什么就写什么，于是
    `user` / `Assistant` / `用户` 这类角色标记占满图谱，用户看到的就是
    "实体存了一堆看不懂的东西"。
    """
    if not name or len(name) > _ENTITY_NAME_MAX_LENGTH:
        return False
    if _IDENTIFIER_LIKE.match(name.strip()):
        return False
    candidates = {name.lower(), _strip_parenthetical(name).lower()}
    if any(candidate in _ENTITY_NAME_DENYLIST for candidate in candidates):
        return False
    # 纯标点/空白（如 "---"、"..."）没有实体语义
    return any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in name)


# ============================================================
# LLM 结构化输出辅助模型
# ============================================================


class _EntityItem(BaseModel):
    """单个实体抽取结果。"""

    name: str = Field(..., min_length=1, description="实体名称")
    type: str = Field(default="unknown", description="实体类型（人/组织/概念/地点等）")
    summary: str = Field(default="", description="实体简要描述")


class _RelationItem(BaseModel):
    """单个三元组关系。"""

    subject: str = Field(..., description="主体实体名称")
    relation: str = Field(..., description="关系类型（大写字母+下划线，如 WORKS_AT）")
    object: str = Field(..., description="客体实体名称")


class _ExtractionResult(BaseModel):
    """实体/关系抽取结构化输出。"""

    entities: list[_EntityItem] = Field(default_factory=list, description="抽取的实体列表")
    relations: list[_RelationItem] = Field(default_factory=list, description="抽取的关系列表")


class _SummaryResult(BaseModel):
    """摘要生成结构化输出。"""

    summary: str = Field(..., description="内容摘要（不超过 200 字）")


# ============================================================
# 实体抽取器
# ============================================================


class MemoryEntityExtractor:
    """LLM 驱动的实体/关系抽取与摘要生成。

    无外部依赖注入，``LanguageModelService`` 通过类方法调用获取 LLM。
    遵循项目同步调用模式，使用带兜底的结构化输出实现实体提取。
    """

    def _call_llm_structured_with_timeout(
        self, llm: Any, response_model: type, prompt: str, timeout: float = _LLM_TIMEOUT_SECONDS
    ) -> Any:
        """带探针的 LLM 结构化调用。

        使用 LLMActivityProbe 探针包装，检测模型活性，死机时抛出 LLMActivityTimeoutError。
        由调用方 catch 后走降级路径（返回空列表/空字符串，不写入垃圾）。
        """
        from internal.service.memory.llm_activity_probe import LLMActivityProbe

        return LLMActivityProbe.invoke_structured_with_probe(
            llm, response_model, prompt, feature_key="memory_entity_extraction"
        )

    def extract_entities_and_relations(
        self,
        text: str,
        max_entities: Optional[int] = None,
    ) -> tuple[list[dict], list[dict]]:
        """从文本中抽取实体与三元组关系。

        Args:
            text: 待抽取的文本内容（对话内容或摘要）。
            max_entities: 实体数量上限（SUMMARY 路径传 5），None 表示不截断。

        Returns:
            ``(entities, relations)`` 二元组，每项为字典列表：
            - entities: ``[{"name", "type", "summary"}, ...]``
            - relations: ``[{"subject", "relation", "object"}, ...]``
            LLM 失败时返回空列表。
        """
        if not text or not text.strip():
            return [], []

        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_entity_extraction_prompt"
        ).format(text=text)

        try:
            llm = LanguageModelService.get_feature_model("memory_entity_extraction")
            result: _ExtractionResult = self._call_llm_structured_with_timeout(
                llm, _ExtractionResult, prompt
            )
        except Exception:
            logger.warning("实体/关系抽取失败，返回空列表", exc_info=True)
            return [], []

        # 出口归一 + 去噪：写什么由这里定，而不是由 LLM 抽到什么定
        entities, relations = self._normalize_extraction(
            result.entities, result.relations
        )

        if max_entities is not None and len(entities) > max_entities:
            entities = entities[:max_entities]
            # 截断关系：仅保留两端实体均在截断后列表中的关系
            valid_names = {e["name"] for e in entities}
            relations = [
                r
                for r in relations
                if r["subject"] in valid_names and r["object"] in valid_names
            ][:max_entities]

        return entities, relations

    @staticmethod
    def _normalize_extraction(
        raw_entities: list[_EntityItem], raw_relations: list[_RelationItem]
    ) -> tuple[list[dict], list[dict]]:
        """归一实体名、剔除噪音实体、按名去重，并丢弃指向被剔除实体的关系。

        去重口径：同名（大小写不敏感、去首尾空白）视为同一实体，保留**信息更全**
        的一条（summary/type 非空优先）——LLM 常把同一实体抽多次，重复写会让
        `MERGE` 反复命中同一节点却携带不同质量的摘要。
        """
        by_key: dict[str, dict] = {}
        for item in raw_entities:
            name = normalize_entity_name(item.name)
            if not is_meaningful_entity_name(name):
                continue
            key = name.lower()
            candidate = {
                "name": name,
                "type": (item.type or "unknown").strip() or "unknown",
                "summary": (item.summary or "").strip(),
            }
            existing = by_key.get(key)
            if existing is None:
                by_key[key] = candidate
                continue
            # 合并：优先保留带 summary 的、type 更具体的
            if not existing["summary"] and candidate["summary"]:
                existing["summary"] = candidate["summary"]
            if existing["type"] in ("", "unknown") and candidate["type"] not in ("", "unknown"):
                existing["type"] = candidate["type"]

        entities = list(by_key.values())
        kept_names = {item["name"].lower() for item in entities}
        relations = [
            {
                "subject": normalize_entity_name(r.subject),
                "relation": (r.relation or "").strip(),
                "object": normalize_entity_name(r.object),
            }
            for r in raw_relations
            if normalize_entity_name(r.subject).lower() in kept_names
            and normalize_entity_name(r.object).lower() in kept_names
        ]
        return entities, relations

    def generate_summary(self, text: str) -> str:
        """生成文本摘要（SUMMARY 路径用）。

        Args:
            text: 原始对话内容。

        Returns:
            不超过 200 字的摘要；LLM 失败时返回空字符串。
        """
        if not text or not text.strip():
            return ""

        from internal.service.system_prompt_library_service import SystemPromptLibraryService
        prompt = SystemPromptLibraryService().get_prompt_or_default(
            "memory_entity_summary_prompt"
        ).format(text=text)

        try:
            llm = LanguageModelService.get_feature_model("memory_entity_extraction")
            result: _SummaryResult = self._call_llm_structured_with_timeout(
                llm, _SummaryResult, prompt
            )
            return result.summary or ""
        except Exception:
            logger.warning("摘要生成失败，返回空字符串", exc_info=True)
            return ""
