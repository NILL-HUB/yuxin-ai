import logging
import time
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from injector import inject

from internal.entity.knowledge_entity import KnowledgeScope
from internal.entity.tool_inventory_entity import RiskLevel, ToolSourceType, normalize_tool_metadata
from internal.entity.tool_pool_entity import ToolSubPoolRegistry
from internal.entity.workflow_entity import WorkflowStatus
from internal.extension.database_extension import db
from internal.lib.tool_identity import make_tool_id
from internal.model import ApiTool, CliProvider, ExternalDataSource, KnowledgeBase, McpProvider, McpTool, SkillPackage, UserMemory, Workflow
from .builtin_tool_service import BuiltinToolService
from .mcp_runtime_adapter import McpRuntimeAdapter

logger = logging.getLogger(__name__)

# 知识库 knowledge_scope 到工具子池的映射（架构文档 11.6）
# 将原单一 "knowledge" 池拆分为 5 个子池，按 scope 精细化治理
KNOWLEDGE_SCOPE_TO_TOOL_POOL: dict[str, str] = {
    KnowledgeScope.SYSTEM.value: "system_knowledge_retriever",
    KnowledgeScope.USER_CONTENT.value: "user_content_retriever",
    KnowledgeScope.TENANT.value: "tenant_knowledge_retriever",
    KnowledgeScope.PROJECT.value: "project_knowledge_retriever",
    KnowledgeScope.USER_MEMORY.value: "user_memory_retriever",
}

# 所有知识类工具子池集合（含旧池 "knowledge" 以保持向后兼容）
KNOWLEDGE_TOOL_POOLS = frozenset({
    "knowledge",  # 旧池，向后兼容
    "system_knowledge_retriever",
    "user_memory_retriever",
    "user_content_retriever",
    "tenant_knowledge_retriever",
    "project_knowledge_retriever",
})


def build_tool_id(source_type: str, *parts) -> str:
    """生成标准 tool_id，格式为 '{source_type}:{parts}'，各 part 用冒号拼接。

    用于建立 ToolGovernancePolicy.tool_id 与运行时工具的强映射。前缀使用
    tool_id 标准格式（如 'api_tool'、'builtin'、'mcp'、'knowledge'），其中
    api_tool 前缀与 ToolSourceType.API.value('api') 不同，需用字面量 'api_tool'。

    示例：
        build_tool_id("api_tool", str(tool.id)) -> "api_tool:{uuid}"
        build_tool_id("mcp", str(provider.id), tool_name) -> "mcp:{provider_id}:{tool_name}"
        build_tool_id("builtin", provider, tool_name) -> "builtin:{provider}:{tool_name}"
        build_tool_id("knowledge", str(base.id)) -> "knowledge:{dataset_id}"

    实现委托给 `internal.lib.tool_identity.make_tool_id`（无依赖层，工厂可直接用）。
    """
    return make_tool_id(source_type, *parts)


def parse_tool_id(tool_id: str) -> tuple[str, str]:
    """解析 tool_id，返回 (source_type, entity_id)。

    只拆第一个冒号，entity_id 可能本身含冒号（如 mcp 的 'provider_id:tool_name'）。

    示例：
        parse_tool_id("api_tool:abc") -> ("api_tool", "abc")
        parse_tool_id("mcp:p1:t1") -> ("mcp", "p1:t1")
        parse_tool_id("knowledge:dataset-1") -> ("knowledge", "dataset-1")
    """
    if not isinstance(tool_id, str) or ":" not in tool_id:
        return "", tool_id if isinstance(tool_id, str) else ""
    source_type, _, entity_id = tool_id.partition(":")
    return source_type, entity_id


def _mcp_risk_level(annotations: dict) -> str:
    """从 MCP 工具注解推断风险等级（保守：只升不降）。

    - destructiveHint=True → high（工具自述有破坏性）
    - readOnlyHint=False → medium（有副作用）
    - 其余（含未声明）→ low
    """
    if not isinstance(annotations, dict):
        return RiskLevel.LOW.value
    if annotations.get("destructiveHint") is True:
        return RiskLevel.HIGH.value
    if annotations.get("readOnlyHint") is False:
        return RiskLevel.MEDIUM.value
    return RiskLevel.LOW.value


def _mcp_inputs(input_schema) -> list[dict]:
    """把 MCP inputSchema 的 properties 转成统一的 inputs 列表（供披露与选择使用）。"""
    if not isinstance(input_schema, dict):
        return []
    properties = input_schema.get("properties") or {}
    if not isinstance(properties, dict):
        return []
    required = set(input_schema.get("required") or [])
    result = []
    for name, schema in properties.items():
        if not isinstance(schema, dict):
            schema = {}
        result.append({
            "name": str(name),
            "type": str(schema.get("type") or "str"),
            "required": name in required,
            "description": str(schema.get("description") or ""),
        })
    return result


def with_runtime_fields(candidates: list[dict]) -> list[dict]:
    adapter = McpRuntimeAdapter()
    result = []
    for candidate in candidates:
        item = dict(candidate)
        descriptor = adapter.to_runtime_tool(item)
        item["runtime_name"] = descriptor.runtime_name if descriptor else ""
        item["mounted"] = False
        item["mount_reason"] = "not_mounted"
        result.append(item)
    return result


def filter_candidates(
    candidates: list[dict], *, tool_pool: str, risk_level: str
) -> list[dict]:
    result = []
    for candidate in candidates:
        metadata = candidate.get("metadata") or {}
        if tool_pool and metadata.get("tool_pool") != tool_pool:
            continue
        if risk_level and metadata.get("risk_level") != risk_level:
            continue
        result.append(candidate)
    return result


class ToolInventory:
    """从 ToolSubPoolRegistry 读取可治理工具清单（架构 5.3 Phase 3）。

    作为子池注册表的轻量封装，提供子池查询和归一化能力，供 ToolCandidateCollector
    在收集候选时使用。ToolInventory 不直接暴露给 Agent，只作为候选来源（架构 8.4.2）。
    """

    def __init__(self, registry: ToolSubPoolRegistry | None = None):
        self.registry = registry or ToolSubPoolRegistry()

    def list_pools(self) -> list[dict]:
        """列出所有已注册的工具子池。"""
        try:
            return self.registry.list_pools()
        except Exception:
            logger.warning("工具子池列表查询失败", exc_info=True)
            return []

    def get_pool(self, name: str | None) -> dict:
        """获取指定名称的工具子池定义，不存在时回退到 general。"""
        return self.registry.get_pool(name)

    def normalize_pool_name(self, name: str | None) -> str:
        """将子池名称归一化为 registry 中定义的标准名称。

        用于 ToolCandidateCollector 在收集候选时确保子池名与 registry 一致，
        避免硬编码子池名与 registry 定义脱节。
        """
        return self.registry.normalize_pool_name(name)


@inject
class ToolCandidateCollector:
    """工具候选收集器：跨池收集 api_tool/mcp/builtin/knowledge/skill/workflow 候选。

    使用 @inject 让 injector 自动注入 BuiltinToolService，
    避免内置工具因 builtin_tool_service=None 被静默跳过。
    """
    def __init__(
        self,
        session=None,
        builtin_tool_service: BuiltinToolService | None = None,
        inventory: ToolInventory | None = None,
    ):
        self.session = session or db.session
        self.builtin_tool_service = builtin_tool_service
        self.inventory = inventory or ToolInventory()

    # 候选收集的进程内短缓存（对齐 agent/tool 池注册表的 60s 惯例；工具集合秒级不变）。
    _COLLECT_CACHE_TTL = 30.0
    _COLLECT_CACHE_MAX_ENTRIES = 64
    _collect_cache: dict[str, tuple[float, list]] = {}

    def collect(self, account_id: UUID) -> list[dict[str, object]]:
        """收集全部候选工具（**30s 进程内缓存**）。

        为什么加缓存：`build_tool_subset` 在「一条消息路由」「每个子任务自检索」
        「每次 request_more_tools 申请」三处都会调用它，而它每次要打 9 类数据源。
        工具集合在秒级内不会变，重复全量查询纯属浪费。TTL 兜底；返回**浅拷贝**，
        避免调用方排序污染缓存；工具元数据变更最多 30s 生效（与既有缓存口径一致）。
        """
        cache_key = str(account_id or "")
        now = time.monotonic()
        cached = ToolCandidateCollector._collect_cache.get(cache_key)
        if cached is not None and (now - cached[0]) < ToolCandidateCollector._COLLECT_CACHE_TTL:
            return list(cached[1])

        candidates = []
        candidates.extend(self._collect_api_tools(account_id))
        candidates.extend(self._collect_mcp_tools(account_id))
        candidates.extend(self._collect_cli_tools(account_id))
        candidates.extend(self._collect_builtin_tools())
        candidates.extend(self._collect_knowledge_tools(account_id))
        candidates.extend(self._collect_user_memory_tools(account_id))
        candidates.extend(self._collect_external_data_tools(account_id))
        candidates.extend(self._collect_skill_tools(account_id))
        candidates.extend(self._collect_emerged_skills(account_id))
        candidates.extend(self._collect_workflow_tools(account_id))
        # 统一补全工具身份与效果数据（单一入口，避免 9 个 _collect_* 各写一遍）：
        # tool_id 是治理策略/调用统计/淘汰/审批的唯一定位键；
        # 统计回填让 ToolRanker 的 success_rate/health/latency 三项权重真正生效。
        self._attach_tool_identity(candidates)
        self._attach_usage_stats(candidates)
        cache = ToolCandidateCollector._collect_cache
        if len(cache) >= ToolCandidateCollector._COLLECT_CACHE_MAX_ENTRIES:
            # 淘汰**最旧的一条**而不是整体清空：清空会把所有活跃账号的缓存同时打掉，
            # 紧接着每个请求都要重跑 9 类数据源查询——一旦其中某个查询接近
            # statement_timeout，就会从「偶发慢」放大成「全站变慢」
            # （2026-11-30 生产实测：工具候选收集 30s 超时 → 事务中毒 41 次）。
            oldest_key = min(cache, key=lambda key: cache[key][0])
            cache.pop(oldest_key, None)
        cache[cache_key] = (now, candidates)
        return list(candidates)

    @classmethod
    def reset_collect_cache(cls) -> None:
        """清空候选收集缓存（测试隔离 / 运维手动刷新用）。"""
        cls._collect_cache.clear()

    @staticmethod
    def _attach_tool_identity(candidates: list[dict[str, object]]) -> None:
        """把每个候选的 `id`（标准 tool_id）写入 metadata，供治理门/统计/审批消费。"""
        for candidate in candidates:
            metadata = candidate.get("metadata")
            if not isinstance(metadata, dict):
                metadata = {}
            metadata["tool_id"] = str(candidate.get("id") or "")
            candidate["metadata"] = metadata

    def _attach_usage_stats(
        self,
        candidates: list[dict[str, object]],
        *,
        days: int = 30,
    ) -> None:
        """回填最近 N 天调用统计。

        小样本（成功+失败 < 5）只回填延迟，不改写 success_rate / health_status：
        否则一个工具一次失败就会被打成 unhealthy，反而比「没有数据」更失真。
        """
        if not candidates:
            return
        try:
            from .tool_usage_service import ToolUsageService

            stats = ToolUsageService(self.session).load_stats(
                [str(item.get("id") or "") for item in candidates], days=days
            )
        except Exception:
            # 统计表未迁移 / 查询异常不得阻断候选收集（工具可用性优先）。
            # ⚠️ 必须 rollback：DB 错误会把事务置为 aborted，吞掉异常却不回滚会让
            # 后续所有 SQL 报 InFailedSqlTransaction（2026-11-30 生产实测：
            # statement timeout 后整轮对话失败）。fail-open 的前提是事务可用。
            logger.warning("tool usage stats load failed", exc_info=True)
            try:
                self.session.rollback()
            except Exception:
                logger.warning("回滚统计查询事务失败（忽略）", exc_info=True)
            return
        for candidate in candidates:
            item = stats.get(str(candidate.get("id") or ""))
            if not item:
                continue
            metadata = candidate.get("metadata")
            if not isinstance(metadata, dict):
                metadata = {}
            sample = int(item.get("success_count") or 0) + int(item.get("failure_count") or 0)
            if sample >= 5:
                metadata["success_rate"] = float(item.get("success_rate") or 0.0)
                metadata["health_status"] = str(item.get("health_status") or "healthy")
            if int(item.get("avg_latency") or 0) > 0:
                metadata["avg_latency"] = int(item.get("avg_latency") or 0)
            candidate["metadata"] = metadata

    def _collect_api_tools(self, account_id: UUID) -> list[dict[str, object]]:
        tools = self.session.query(ApiTool).filter(ApiTool.account_id == account_id).all()
        api_pool = self.inventory.normalize_pool_name("api")
        result = []
        for tool in tools:
            provider = tool.provider
            metadata = normalize_tool_metadata({
                **(getattr(tool, "metadata_", None) or {}),
                "tool_pool": api_pool,
                "capabilities": [tool.name],
                "permission_scope": "user",
            })
            if not self._is_available(metadata):
                continue
            # task_keywords 优先级：tool.task_keywords（用户配置） + tool.name（兜底）
            tool_keywords = list(tool.task_keywords or [])
            if tool.name and tool.name not in tool_keywords:
                tool_keywords.append(tool.name)
            result.append({
                "id": build_tool_id("api_tool", str(tool.id)),
                "name": tool.name,
                "description": tool.description,
                "source_type": ToolSourceType.API.value,
                "provider_id": str(provider.id),
                "provider_name": provider.name,
                "inputs": [
                    {key: value for key, value in item.items() if key != "in"}
                    for item in tool.parameters
                ],
                "metadata": metadata,
                "visibility": "private",
                "enabled": True,
                # 关键词快速匹配通道（方案A）：API 工具的关键词 = tool.task_keywords + tool.name
                "task_keywords": tool_keywords,
            })
        return result

    def _collect_mcp_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集 MCP 工具候选，**以 `mcp_tool` 为唯一事实源**。

        为什么不再读 `provider.tool_names`：
        - `tool_names` 只有名字，没有工具级描述/输入 schema/关键词/启用状态，
          导致一个挂 50 个工具的 provider 在候选池里就是 50 条相同描述的条目；
        - 同步后消失的工具不会被移除（stale 工具仍进候选，选择必失败）；
        - 真正 `ready` 的工具可能因 `tool_names` 为空而进不来。

        `mcp_tool` 由 `McpService.sync_mcp_tools` 写入（schema_hash 去重），
        带 `enabled` / `sync_status` / `description` / `task_keywords` / `input_schema`。
        只收 `enabled=True` 且 `sync_status='ready'` 的工具；provider 级 `failed`
        （探测/同步失败）整体跳过，等 P1 淘汰扫描置为禁用。
        """
        providers = (
            self.session.query(McpProvider)
            .filter((McpProvider.account_id == account_id) | (McpProvider.is_public == True))  # noqa: E712
            .all()
        )
        mcp_pool = self.inventory.normalize_pool_name("mcp")
        result = []
        for provider in providers:
            if str(getattr(provider, "sync_status", "") or "").lower() == "failed":
                continue
            if int(getattr(provider, "consecutive_probe_failures", 0) or 0) >= 3:
                continue
            tools = (
                self.session.query(McpTool)
                .filter(
                    McpTool.provider_id == provider.id,
                    McpTool.enabled.is_(True),
                    McpTool.sync_status == "ready",
                )
                .all()
            )
            if not tools:
                continue
            # MCP provider 级别的 task_keywords 作为所有 tool 的关键词候选
            provider_keywords = list(provider.task_keywords or [])
            for tool in tools:
                annotations = tool.annotations if isinstance(tool.annotations, dict) else {}
                metadata = normalize_tool_metadata({
                    **(getattr(provider, "metadata_", None) or {}),
                    "tool_pool": mcp_pool,
                    "capabilities": [tool.name],
                    "permission_scope": "public" if provider.is_public else "user",
                    "risk_level": _mcp_risk_level(annotations),
                    "requires_confirmation": bool(annotations.get("destructiveHint")),
                })
                if not self._is_available(metadata):
                    continue
                tool_keywords = list(tool.task_keywords or [])
                if tool.name and tool.name not in tool_keywords:
                    tool_keywords.append(tool.name)
                result.append({
                    "id": build_tool_id(ToolSourceType.MCP.value, str(provider.id), tool.name),
                    "name": tool.name,
                    "description": tool.description or tool.title or provider.description,
                    "source_type": ToolSourceType.MCP.value,
                    "provider_id": str(provider.id),
                    "provider_name": provider.label or provider.name,
                    "inputs": _mcp_inputs(tool.input_schema),
                    "metadata": metadata,
                    "visibility": "public" if provider.is_public else "private",
                    "enabled": True,
                    # 关键词快速匹配通道：provider 关键词 + 工具级关键词 + 工具名
                    "task_keywords": provider_keywords + tool_keywords,
                })
        return result

    def _collect_cli_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集 CLI 工具来源（source_type=cli）。

        候选来自 `cli_tool`（注册/更新时由 `cli_provider.tool_schema` 展开写入的
        唯一事实源），并携带**工具级 description**——这是 CLI 能被选择器正确
        命中的关键（此前 CLI 工具根本没有进入候选池）。
        """
        providers = (
            self.session.query(CliProvider)
            .filter((CliProvider.account_id == account_id) | (CliProvider.is_public == True))  # noqa: E712
            .all()
        )
        cli_pool = self.inventory.normalize_pool_name("cli")
        result: list[dict[str, object]] = []
        for provider in providers:
            if not bool(getattr(provider, "enabled", True)):
                continue
            provider_keywords = list(provider.task_keywords or [])
            for tool in provider.tools or []:
                if not bool(getattr(tool, "enabled", True)):
                    continue
                metadata = normalize_tool_metadata({
                    "tool_pool": cli_pool,
                    "capabilities": [tool.name],
                    "permission_scope": "public" if provider.is_public else "user",
                })
                if not self._is_available(metadata):
                    continue
                tool_keywords = list(tool.task_keywords or [])
                if tool.name and tool.name not in tool_keywords:
                    tool_keywords.append(tool.name)
                result.append({
                    "id": build_tool_id(ToolSourceType.CLI.value, str(provider.id), tool.name),
                    "name": tool.name,
                    "description": tool.description,
                    "source_type": ToolSourceType.CLI.value,
                    "provider_id": str(provider.id),
                    "provider_name": provider.label or provider.name,
                    "inputs": [],
                    "metadata": metadata,
                    "visibility": "public" if provider.is_public else "private",
                    "enabled": True,
                    "task_keywords": provider_keywords + tool_keywords,
                })
        return result

    def _collect_builtin_tools(self) -> list[dict[str, object]]:
        if self.builtin_tool_service is None:
            return []
        builtin_pool = self.inventory.normalize_pool_name("builtin")
        result = []
        for provider in self.builtin_tool_service.get_builtin_tools():
            # 凭证未配置的内置 provider（如未配 NEWSAPI_API_KEY 的 newsapi）
            # 不能进入候选池：它会被关键词/LLM 选中并挂载，调用时必然返回
            # “未配置 KEY”，既浪费一轮工具调用，也可能让模型误以为“平台没有联网能力”。
            # 统一在候选收集层过滤，避免每个选择/挂载入口各写一遍。
            if (
                provider.get("has_credential_requirements")
                and str(provider.get("credential_status") or "ready") == "not_configured"
            ):
                continue
            for tool in provider.get("tools", []):
                metadata = normalize_tool_metadata({
                    **(provider.get("metadata") or {}),
                    **(tool.get("metadata") or {}),
                    "tool_pool": builtin_pool,
                    "capabilities": [tool.get("name", "")],
                    # builtin 工具由系统提供但对所有用户公开可用，使用 "public" 而非 "system"
                    # 否则 ToolPolicyFilter 会以 "permission_scope_denied" 将其全部过滤掉
                    "permission_scope": "public",
                    "user_scope": "public",
                    "owner": "system",
                })
                if not self._is_available(metadata):
                    continue
                # task_keywords 来自 YAML 配置（tool_entity.task_keywords）+ tool.name（兜底）
                # tool dict 由 BuiltinToolService.get_builtin_tools 通过 tool_entity.model_dump() 生成，
                # 已包含 task_keywords 字段（ToolEntity.task_keywords 默认为 []）
                tool_keywords = list(tool.get("task_keywords") or [])
                tool_name = tool.get("name", "")
                if tool_name and tool_name not in tool_keywords:
                    tool_keywords.append(tool_name)
                result.append({
                    "id": build_tool_id(
                        ToolSourceType.BUILTIN.value,
                        provider.get("name", ""),
                        tool.get("name", ""),
                    ),
                    "name": tool.get("name", ""),
                    "description": tool.get("description", ""),
                    "source_type": ToolSourceType.BUILTIN.value,
                    "provider_id": provider.get("name", ""),
                    "provider_name": provider.get("label") or provider.get("name", ""),
                    "inputs": tool.get("inputs", []),
                    "metadata": metadata,
                    "visibility": "system",
                    "enabled": True,
                    # 关键词快速匹配通道（方案A）：builtin 工具的关键词 = YAML.task_keywords + tool.name
                    "task_keywords": tool_keywords,
                })
        return result

    def _collect_knowledge_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集 KnowledgeBase 作为知识检索工具候选。

        按 knowledge_scope 拆分为 4 个子池（架构文档 11.6）：
        - system → system_knowledge_retriever
        - user_content → user_content_retriever
        - tenant → tenant_knowledge_retriever
        - project → project_knowledge_retriever
        user_memory 子池由 _collect_user_memory_tools 单独收集。
        """
        bases = (
            self.session.query(KnowledgeBase)
            .filter(
                KnowledgeBase.enabled.is_(True),
                (KnowledgeBase.owner_account_id == account_id) | (KnowledgeBase.knowledge_scope == "system"),
            )
            .all()
        )
        result = []
        for base in bases:
            # 按 knowledge_scope 映射到对应子池，未知 scope 回退到旧池 "knowledge"
            tool_pool = KNOWLEDGE_SCOPE_TO_TOOL_POOL.get(
                base.knowledge_scope, "knowledge"
            )
            metadata = normalize_tool_metadata({
                **(getattr(base, "metadata_", {}) or {}),
                "tool_pool": tool_pool,
                "capabilities": [base.knowledge_scope],
                "risk_level": RiskLevel.SAFE.value,
                "permission_scope": "system" if base.knowledge_scope == "system" else "user",
                "knowledge_scope": base.knowledge_scope,
                "enabled": getattr(base, "enabled", True),
            })
            if not self._is_available(metadata):
                continue
            result.append({
                "id": build_tool_id(ToolSourceType.KNOWLEDGE.value, str(base.id)),
                "name": base.name,
                "description": base.description,
                "source_type": ToolSourceType.KNOWLEDGE.value,
                "provider_id": str(base.id),
                "provider_name": "knowledge_base",
                "inputs": [
                    {
                        "name": "query",
                        "type": "str",
                        "required": True,
                        "description": "检索问题",
                    }
                ],
                "metadata": metadata,
                "visibility": "system" if base.knowledge_scope == "system" else "private",
                "enabled": True,
            })
        return result

    def _collect_user_memory_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集当前用户的 UserMemory 作为 user_memory_retriever 工具候选。

        按账号过滤，仅当用户存在有效记忆时收集为一个候选工具。
        """
        # 排除设置标记记录（memory_type == "__settings__"），只收集有效记忆
        memories = (
            self.session.query(UserMemory)
            .filter(
                UserMemory.owner_account_id == account_id,
                UserMemory.status == "active",
                UserMemory.memory_type != "__settings__",
            )
            .all()
        )
        if not memories:
            return []
        metadata = normalize_tool_metadata({
            "tool_pool": "user_memory_retriever",
            "capabilities": ["user_memory"],
            "risk_level": RiskLevel.SAFE.value,
            "permission_scope": "user",
            "knowledge_scope": KnowledgeScope.USER_MEMORY.value,
            "cost_level": "low",
            "owner": str(account_id),
            "user_scope": "owner",
            "enabled": True,
        })
        if not self._is_available(metadata):
            return []
        return [{
            "id": build_tool_id(
                ToolSourceType.KNOWLEDGE.value, "user_memory", str(account_id)
            ),
            "name": "user_memory_retriever",
            "description": "检索当前用户的历史记忆（偏好、事实等）",
            "source_type": ToolSourceType.KNOWLEDGE.value,
            "provider_id": str(account_id),
            "provider_name": "user_memory",
            "inputs": [
                {
                    "name": "query",
                    "type": "str",
                    "required": True,
                    "description": "检索问题",
                }
            ],
            "metadata": metadata,
            "visibility": "private",
            "enabled": True,
        }]

    def _collect_external_data_tools(self, account_id: UUID) -> list[dict[str, object]]:
        data_sources = (
            self.session.query(ExternalDataSource)
            .filter(
                ExternalDataSource.owner_account_id == account_id,
                ExternalDataSource.authorization_status == "granted",
            )
            .all()
        )
        result = []
        for ds in data_sources:
            if ds.knowledge_base_id is None:
                continue
            metadata = normalize_tool_metadata({
                "tool_pool": "external_data",
                "capabilities": [ds.source_type],
                "risk_level": RiskLevel.LOW.value,
                "permission_scope": "user",
                "knowledge_scope": "user_content",
                "cost_level": "low",
                "enabled": True,
            })
            if not self._is_available(metadata):
                continue
            result.append({
                "id": build_tool_id(ToolSourceType.KNOWLEDGE.value, str(ds.id)),
                "name": "external_data_retrieval",
                "description": "检索用户连接的外部数据源内容",
                "source_type": ToolSourceType.KNOWLEDGE.value,
                "provider_id": str(ds.id),
                "provider_name": ds.source_name or ds.source_type,
                "inputs": [
                    {
                        "name": "query",
                        "type": "str",
                        "required": True,
                        "description": "检索问题",
                    }
                ],
                "metadata": metadata,
                "visibility": "private",
                "enabled": True,
            })
        return result

    def _collect_skill_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集 skill 工具包作为候选工具。

        治理粒度：skill:{skill_package_id} 整体治理，每个 skill_package 作为一个候选，
        不展开内部 tool（细粒度 skill:{id}:{tool_name} 留给远期）。

        可见范围：平台技能（owner 为空）+ **本人**涌现技能（`owner_account_id`）；
        他人的个人技能不进候选池（个人技能只给本人/其发布 App 使用）。
        """
        filters = [SkillPackage.enabled.is_(True)]
        if account_id is not None:
            from sqlalchemy import or_

            # 可见范围 = 平台公共 ∪ 本人私有 ∪ **分身公开的他人技能**
            #
            # 为什么有第三类（2026-12-03 用户决策）：
            # > 「技能当然是跟着分身走的，不然分身就没有意义」
            #
            # 用户把自己的技能绑到分身并发布后，**使用该分身的人**应当能用这份技能；
            # 否则分身只是一个换了 prompt 的空壳。技能的归属仍属原作者（用户端看不到
            # "这是谁的技能"），但运行时可用。
            shared_skill_ids = self._skill_ids_shared_by_published_apps(account_id)
            visibility = or_(
                SkillPackage.owner_account_id.is_(None),
                SkillPackage.owner_account_id == account_id,
            )
            if shared_skill_ids:
                visibility = or_(
                    visibility,
                    SkillPackage.id.in_(shared_skill_ids),
                )
            filters.append(visibility)
        else:
            filters.append(SkillPackage.owner_account_id.is_(None))
        packages = self.session.query(SkillPackage).filter(*filters).all()

        result = []
        for package in packages:
            # 可执行性门禁：SCF 技能必须先部署成功，否则调用必然失败。
            # 未部署的 21 个 SCF 种子包此前全部进候选池，是「看着多实际不可用」的主要来源之一。
            if not self._is_skill_runnable(package):
                continue
            metadata = normalize_tool_metadata({
                **(getattr(package, "metadata_", None) or {}),
                "tool_pool": "skill",
                "capabilities": package.capabilities or [],
                "risk_level": RiskLevel.LOW.value,
                "permission_scope": "user",
                "cost_level": "low",
                "owner": "system",
                "enabled": package.enabled,
            })
            if not self._is_available(metadata):
                continue
            result.append({
                "id": build_tool_id(ToolSourceType.SKILL.value, str(package.id)),
                "name": package.name,
                "description": package.description,
                "source_type": ToolSourceType.SKILL.value,
                "provider_id": str(package.id),
                "provider_name": package.label or package.name,
                "inputs": [],
                "metadata": metadata,
                "visibility": "system",
                "enabled": True,
                # 能力指纹（2026-12-03）：选择器据此判断「用户的说法该不该选它」。
                # 空 dict = 尚未生成，选择器回退到 name/description 旧口径。
                "fingerprint": getattr(package, "fingerprint", None) or {},
                # 关键词快速匹配通道（方案A）：Skill 的关键词 = task_keywords + capabilities 的 key
                "task_keywords": list(package.task_keywords or []) + [
                    str(c) for c in (package.capabilities or {}) if c
                ],
                # 技能分类（如「协作」「开发」「GitHub」）：能力域目录按它分组，
                # 否则 150+ 技能会挤成一行「技能」，Agent 无法据此定位
                "category": str(getattr(package, "category", "") or "").strip(),
                # 执行类型：prompt = 提示词型技能（本质是"教模型自己写脚本/按步骤做"，
                # 常落到沙箱或本机命令），scf = 可执行型（真在沙箱里跑实现）。
                # 供选择器在**同能力**时让原生工具优先（提示词型技能会让"有原生工具却绕远路"）。
                "executor_type": str(getattr(package, "executor_type", "") or ""),
                # 工具包归属：NULL = 平台公共技能（全体可见）；
                # 非空 = 用户私有（仅本人 + 其发布的分身可用）。
                "owner_account_id": (
                    str(package.owner_account_id)
                    if getattr(package, "owner_account_id", None)
                    else None
                ),
            })
        return result

    def _collect_emerged_skills(self, account_id: UUID) -> list[dict[str, object]]:
        """收集**该账号自己涌现**的技能作为候选（2026-12-03）。

        设计依据（用户明确要求）：
        > 「涌现和系统的 Skills 应该并列，一起交给 LLM 自己判断怎么用。
        >  例如用户自己有一份 A-B-C 的涌现技能，系统也有一份 A-C-B-D，
        >  Agent 实际应该按 A-B-C-D 做，补全用户缺少的 D，同时按用户的偏好做」

        实现要点：
        - **并列**：与 `_collect_skill_tools` 的 catalog 技能进同一张候选表，
          不加优先级权重、不预排序——谁被选中由 LLM 看到两份手册后自行判断；
        - **私有性**：只查该账号（Neo4j `user_id` 谓词由
          `MemoryOwnerKey.neo4j_filter_condition` 保证），他人技能绝不出现；
        - **失败静默**：Neo4j 不可用/无技能时返回空列表，不影响主链路。
        """
        if not account_id:
            return []
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.skill_emergence import SkillEmergence

            owner_key = MemoryOwnerKey.for_user(account_id).to_key()
            # **active + emerging 都取**（2026-12-04 修正死锁）。
            #
            # 此前进的是只取 active，但成熟度门槛是 `maturity >= 0.7`，而
            # maturity 只由**真实使用次数**抬升（`bump_use`）。于是形成死锁：
            #   只有 active 进候选池 → 进池才能被使用 → 被使用才涨 maturity
            #   → 永远升不到 active → 涌现技能从未被召回（实测 20 个全卡 emerging）。
            #
            # emerging 的含义是「模板已提取完成、待验证」，让它进池正是让
            # LLM 在真实请求里判断它是否适用；命中后 `bump_use` 会自然抬升
            # maturity，最终升 ACTIVE。candidate 仍排除（模板可能为空/不可用）。
            skills = SkillEmergence().list_owner_skills(
                owner_key, statuses=("active", "emerging"), limit=20
            )
        except Exception:
            logger.debug("涌现技能收集失败（跳过该通道）", exc_info=True)
            return []

        result: list[dict[str, object]] = []
        for skill in skills:
            fingerprint = dict(getattr(skill, "fingerprint", None) or {})
            # 没有指纹的涌现技能尚未升级（老数据）：用名称+描述兜底，
            # 仍参与并列召回，只是匹配精度低一档（与 catalog 老技能同口径）。
            if not fingerprint and skill.description:
                fingerprint = {"positioning": str(skill.description)[:200]}
            metadata = normalize_tool_metadata(
                {
                    "tool_pool": "skill",
                    "risk_level": RiskLevel.LOW.value,
                    "permission_scope": "user",
                    "cost_level": "low",
                    "owner": "user_emerged",
                    "enabled": True,
                    # 涌现技能的执行步骤模板就是它的「手册」，选中后注入上下文
                    "template": str(getattr(skill, "template", "") or ""),
                    "source_signature": str(getattr(skill, "source_signature", "") or ""),
                    "maturity": float(getattr(skill, "maturity", 0.0) or 0.0),
                }
            )
            result.append(
                {
                    "id": build_tool_id(
                        ToolSourceType.SKILL.value, str(skill.skill_id or "")
                    ),
                    "name": str(skill.name or ""),
                    "description": str(skill.description or ""),
                    # 与 catalog 技能同 source_type：选择器不需要区分来源，
                    # 「并列」的语义在这里体现——同池、同权重。
                    "source_type": ToolSourceType.SKILL.value,
                    "provider_id": str(skill.skill_id or ""),
                    "provider_name": str(skill.name or ""),
                    "inputs": [],
                    "metadata": metadata,
                    "visibility": "user",
                    "enabled": True,
                    "fingerprint": fingerprint,
                    "task_keywords": [],
                    "category": "我的经验",
                    "executor_type": "emerged",
                    "owner_account_id": str(account_id),
                }
            )
        return result

    def _collect_workflow_tools(self, account_id: UUID) -> list[dict[str, object]]:
        """收集 workflow 作为候选工具（组合工具）。

        治理粒度：workflow:{workflow_id} 整体治理
        workflow 是组合工具，CompositeToolResolver 会递归解析其内部 ToolNode + DatasetRetrievalNode
        Workflow 为账号级资源，按 account_id 过滤；仅收集 PUBLISHED 状态。
        """
        workflows = self.session.query(Workflow).filter(
            Workflow.status == WorkflowStatus.PUBLISHED.value,
            Workflow.account_id == account_id,
        ).all()

        result = []
        for wf in workflows:
            metadata = normalize_tool_metadata({
                "tool_pool": "workflow",
                "capabilities": [wf.tool_call_name or wf.name],
                "risk_level": RiskLevel.MEDIUM.value,
                "permission_scope": "user",
                "cost_level": "medium",
                "owner": str(wf.account_id),
                "enabled": True,
            })
            if not self._is_available(metadata):
                continue
            result.append({
                "id": build_tool_id(ToolSourceType.WORKFLOW.value, str(wf.id)),
                "name": wf.name,
                "description": wf.description,
                "source_type": ToolSourceType.WORKFLOW.value,
                "provider_id": str(wf.id),
                "provider_name": wf.name,
                "inputs": [],
                "metadata": metadata,
                "visibility": "private",
                "enabled": True,
                # 关键词快速匹配通道（方案A）：Workflow 的关键词 = task_keywords + tool_call_name + name
                "task_keywords": list(wf.task_keywords or []) + [
                    k for k in [wf.tool_call_name, wf.name] if k
                ],
            })
        return result

    def _skill_ids_shared_by_published_apps(self, account_id: UUID) -> list[str]:
        """该账号可用分身所绑定的**他人私有技能** id 列表（2026-12-03）。

        语义（用户明确决策）：
        > 「技能当然是跟着分身走的，不然分身就没有意义」

        分身（App）把自己的技能一起打包给别人用：
        - 只算**已发布/可路由**的分身（草稿不对外）；
        - 只统计 owner 非空且**不是本人**的技能（本人技能已由主谓词覆盖）；
        - 分身的归属不要求是本人——**别人发布的公共分身**同样生效，
          这正是"分身=能力打包"的含义。

        失败一律返回空列表：可见性查询不应让整个候选收集失败。
        """
        try:
            from internal.entity.app_entity import AppStatus
            from internal.model import App, AppConfig

            # 「可用分身」= 已发布（有 app_config + published）
            app_query = self.session.query(App).filter(
                App.app_config_id.isnot(None),
                App.status == AppStatus.PUBLISHED.value,
            )
            skill_refs: list[str] = []
            for app in app_query.all():
                config = (
                    self.session.query(AppConfig)
                    .filter(AppConfig.id == app.app_config_id)
                    .first()
                )
                if config is None:
                    continue
                for item in getattr(config, "skills", None) or []:
                    skill_id = self._extract_skill_ref_id(item)
                    if skill_id:
                        skill_refs.append(skill_id)
            return list(dict.fromkeys(skill_refs))
        except Exception:
            logger.debug("分身共享技能查询失败（按无共享处理）", exc_info=True)
            return []

    @staticmethod
    def _extract_skill_ref_id(item: Any) -> str:
        """从 app_config.skills 的一项里取出 skill id（兼容 dict / 裸字符串）。"""
        if isinstance(item, dict):
            for key in ("id", "skill_id", "source_key", "value"):
                value = item.get(key)
                if value is not None and str(value).strip():
                    return str(value).strip()
            return ""
        text = str(item or "").strip()
        return text

    @staticmethod
    def _is_skill_runnable(package) -> bool:
        """技能是否真的能跑：SCF 必须已部署，prompt 型无需部署。"""
        executor_type = str(getattr(package, "executor_type", "") or "").strip().lower()
        if executor_type != "scf":
            return True
        return str(getattr(package, "sync_status", "") or "").strip().lower() == "synced"

    @staticmethod
    def _is_available(metadata: dict[str, object]) -> bool:
        return metadata.get("enabled") is True and metadata.get("health_status") != "unhealthy"


@inject
@dataclass
class ToolPolicyFilter:
    def filter(
        self,
        candidates: list[dict[str, object]],
        *,
        account_id: str | None = None,
        agent_pool: str | None = None,
        budget_level: str = "medium",
        allow_confirmation: bool = False,
    ) -> dict[str, object]:
        accepted = []
        filtered_out = []
        for candidate in candidates:
            metadata = normalize_tool_metadata(candidate.get("metadata"))
            candidate["metadata"] = metadata
            reason = self._reject_reason(
                metadata,
                account_id=account_id,
                agent_pool=agent_pool,
                budget_level=budget_level,
                allow_confirmation=allow_confirmation,
            )
            if reason:
                filtered_out.append({
                    "id": candidate["id"],
                    "name": candidate["name"],
                    "reason": reason,
                })
                continue
            accepted.append(candidate)
        return {"candidates": accepted, "filtered_out_tools": filtered_out}

    def _reject_reason(
        self,
        metadata: dict[str, object],
        *,
        account_id: str | None,
        agent_pool: str | None,
        budget_level: str,
        allow_confirmation: bool,
    ) -> str | None:
        if metadata.get("enabled") is False:
            return "tool_disabled"
        if metadata.get("health_status") == "unhealthy":
            return "tool_unhealthy"
        # dangerous 工具禁止自动挂载（架构文档 10.3：dangerous 禁止普通用户自动触发；
        # 10.2.3：dangerous 工具不可自动触发）。该项不受 allow_confirmation 影响。
        if metadata["risk_level"] == RiskLevel.DANGEROUS.value:
            return "dangerous_tool_not_allowed"
        if metadata.get("tool_pool") in KNOWLEDGE_TOOL_POOLS and not self._owner_allowed(
            metadata, account_id
        ):
            return "knowledge_scope_denied"
        if metadata.get("permission_scope") == "system":
            return "permission_scope_denied"
        if not self._owner_allowed(metadata, account_id):
            return "user_scope_denied"
        if (
            metadata["risk_level"] in {RiskLevel.HIGH.value, RiskLevel.SENSITIVE.value}
            and metadata["requires_confirmation"]
            and not allow_confirmation
        ):
            return "high_risk_requires_confirmation"
        if not self._cost_allowed(str(metadata.get("cost_level")), budget_level):
            return "cost_level_exceeds_budget"
        allowed_agent_pools = metadata.get("allowed_agent_pools") or []
        if agent_pool and allowed_agent_pools and agent_pool not in allowed_agent_pools:
            return "agent_pool_not_allowed"
        return None

    @staticmethod
    def _owner_allowed(metadata: dict[str, object], account_id: str | None) -> bool:
        if metadata.get("user_scope") != "owner":
            return True
        owner = metadata.get("owner")
        return owner in {"system", account_id}

    @staticmethod
    def _cost_allowed(cost_level: str, budget_level: str) -> bool:
        order = {"low": 1, "medium": 2, "high": 3}
        return order.get(cost_level, 2) <= order.get(budget_level, 2)


class ToolRanker:
    def rank(
        self,
        candidates: list[dict[str, object]],
        *,
        required_capabilities: list[str] | None = None,
    ) -> list[dict[str, object]]:
        ranked = []
        for candidate in candidates:
            item = dict(candidate)
            metadata = normalize_tool_metadata(item.get("metadata"))
            item["metadata"] = metadata
            breakdown = self._score_breakdown(
                metadata, required_capabilities=required_capabilities or []
            )
            item["score_breakdown"] = breakdown
            item["score"] = round(
                breakdown["capability_score"] * 0.35
                + breakdown["success_rate"] * 0.25
                + breakdown["health_score"] * 0.20
                + breakdown["cost_score"] * 0.10
                + breakdown["latency_score"] * 0.10,
                4,
            )
            ranked.append(item)
        return sorted(
            ranked,
            key=lambda item: (
                -item["score"],
                item.get("name", ""),
                item.get("id", ""),
            ),
        )

    def _score_breakdown(
        self, metadata: dict[str, object], *, required_capabilities: list[str]
    ) -> dict[str, float]:
        return {
            "capability_score": self._capability_score(
                metadata.get("capabilities", []), required_capabilities
            ),
            "success_rate": float(metadata.get("success_rate") or 0.0),
            "health_score": self._health_score(str(metadata.get("health_status"))),
            "cost_score": self._cost_score(str(metadata.get("cost_level"))),
            "latency_score": self._latency_score(int(metadata.get("avg_latency") or 0)),
        }

    @staticmethod
    def _capability_score(capabilities: list[str], required: list[str]) -> float:
        if not required:
            return 0.5
        if all(capability in capabilities for capability in required):
            return 1.0
        if any(capability in capabilities for capability in required):
            return 0.5
        return 0.0

    @staticmethod
    def _health_score(health_status: str) -> float:
        return {"healthy": 1.0, "degraded": 0.5, "unhealthy": 0.0}.get(
            health_status, 1.0
        )

    @staticmethod
    def _cost_score(cost_level: str) -> float:
        return {"low": 1.0, "medium": 0.6, "high": 0.2}.get(cost_level, 0.6)

    @staticmethod
    def _latency_score(avg_latency: int) -> float:
        if avg_latency <= 0:
            return 0.5
        if avg_latency <= 500:
            return 1.0
        if avg_latency <= 1500:
            return 0.6
        return 0.2


@inject
@dataclass
class CrossPoolToolSubsetBuilder:
    # DI 注入的 dataclass 字段（不是自建实例）。
    # 2026-10-19 删除 build_capability_index 时曾把这两行一并删掉（它们位于被删方法与
    # build() 之间）→ build() 连续抛 AttributeError、工具候选静默变空列表。
    # 恢复并前置；另加 test_tool_subset_builder_has_injected_fields 结构守卫。
    collector: ToolCandidateCollector
    policy_filter: ToolPolicyFilter

    def build(
        self,
        account_id: UUID,
        *,
        tool_pool: str | None = None,
        agent_pool: str | None = None,
        allow_confirmation: bool = False,
    ) -> dict[str, object]:
        return self.build_subset(
            self.collector.collect(account_id),
            account_id=str(account_id or ""),
            tool_pool=tool_pool,
            agent_pool=agent_pool,
            allow_confirmation=allow_confirmation,
        )

    def build_ranked_subset(
        self,
        candidates: list[dict[str, object]],
        *,
        filtered_out_tools: list[dict] | None = None,
        required_capabilities: list[str] | None = None,
        max_tool_count: int = 5,
    ) -> dict[str, object]:
        ranked = ToolRanker().rank(
            candidates, required_capabilities=required_capabilities or []
        )
        selected_tools = ranked[:max_tool_count]
        backup_tools = ranked[max_tool_count:]
        return {
            "selected_tools": selected_tools,
            "backup_tools": backup_tools,
            "filtered_out_tools": filtered_out_tools or [],
            "selection_reason": "ranked_by_capability_success_health_cost_latency",
        }

    def build_subset(
        self,
        candidates: list[dict[str, object]],
        *,
        account_id: str | None = None,
        tool_pool: str | None = None,
        agent_pool: str | None = None,
        allow_confirmation: bool = False,
    ) -> dict[str, object]:
        filtered = self.policy_filter.filter(
            candidates,
            account_id=account_id,
            allow_confirmation=allow_confirmation,
        )
        result = []
        for candidate in filtered["candidates"]:
            metadata = candidate["metadata"]
            if tool_pool and metadata["tool_pool"] != tool_pool:
                continue
            allowed_agent_pools = metadata.get("allowed_agent_pools") or []
            if agent_pool and allowed_agent_pools and agent_pool not in allowed_agent_pools:
                continue
            result.append(candidate)
        return {
            "candidates": result,
            "filtered_out_tools": filtered["filtered_out_tools"],
        }


# 工具名 → 标准 tool_id 的反查缓存（审计兜底用；60s TTL，与候选收集同口径）
_TOOL_ID_RESOLVE_CACHE: dict[str, tuple[float, str]] = {}
_TOOL_ID_RESOLVE_TTL = 60.0


def resolve_standard_tool_id(runtime_name: str, *, session=None) -> str:
    """按运行时工具名反查标准 tool_id（审计兜底，非首选路径）。

    首选仍是构建处注入 metadata（`internal.lib.tool_identity.stamp_tool_id`）；
    本函数只覆盖「工具对象没带 metadata」的漏网路径（如第三方包装器、
    自定义预挂载分支），保证 audit_log/统计/淘汰至少能归因到正确工具，
    而不是退化成裸工具名。

    匹配顺序：builtin（provider.name + tool.name）→ mcp（provider_id + tool.name）。
    """
    name = str(runtime_name or "").strip()
    if not name:
        return ""
    now = time.monotonic()
    cached = _TOOL_ID_RESOLVE_CACHE.get(name)
    if cached is not None and (now - cached[0]) < _TOOL_ID_RESOLVE_TTL:
        return cached[1]
    resolved = ""
    try:
        session = session or db.session
        from internal.model import BuiltinTool, BuiltinToolProvider, McpTool

        builtin_row = (
            session.query(BuiltinTool, BuiltinToolProvider)
            .join(BuiltinToolProvider, BuiltinTool.provider_id == BuiltinToolProvider.id)
            .filter(BuiltinTool.name == name)
            .order_by(BuiltinTool.created_at.asc())
            .first()
        )
        if builtin_row is not None:
            provider, tool = builtin_row[1], builtin_row[0]
            resolved = build_tool_id("builtin", provider.name, tool.name)
        else:
            mcp_row = (
                session.query(McpTool)
                .filter(McpTool.name == name)
                .order_by(McpTool.created_at.asc())
                .first()
            )
            if mcp_row is not None:
                resolved = build_tool_id("mcp", str(mcp_row.provider_id), mcp_row.name)
    except Exception:
        logger.debug("tool_id 反查失败 name=%s", name, exc_info=True)
        resolved = ""
    if resolved:
        if len(_TOOL_ID_RESOLVE_CACHE) > 512:
            _TOOL_ID_RESOLVE_CACHE.clear()
        _TOOL_ID_RESOLVE_CACHE[name] = (now, resolved)
    return resolved
