import logging
from dataclasses import dataclass
from uuid import UUID

from injector import inject

from internal.entity.knowledge_entity import KnowledgeScope
from internal.entity.tool_inventory_entity import RiskLevel, ToolSourceType, normalize_tool_metadata
from internal.entity.tool_pool_entity import ToolSubPoolRegistry
from internal.entity.workflow_entity import WorkflowStatus
from internal.extension.database_extension import db
from internal.model import ApiTool, CliProvider, ExternalDataSource, KnowledgeBase, McpProvider, SkillPackage, UserMemory, Workflow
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
    """
    return ":".join([source_type, *[str(part) for part in parts]])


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

    与 AgentInventory 之于 AgentSubPoolRegistry 的角色对称：作为子池注册表的轻量封装，
    提供子池查询和归一化能力，供 ToolCandidateCollector 在收集候选时使用。
    ToolInventory 不直接暴露给 Agent，只作为候选来源（架构 8.4.2）。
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

    def is_pool_visible(self, name: str | None) -> bool:
        """判断子池是否对普通用户可见（system_admin 子池默认不可见）。"""
        pool = self.get_pool(name)
        return pool.get("visible_to_user", True)

    def is_pool_enabled(self, name: str | None) -> bool:
        """判断子池是否启用。"""
        pool = self.get_pool(name)
        return pool.get("default_enabled", True)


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

    def collect(self, account_id: UUID) -> list[dict[str, object]]:
        candidates = []
        candidates.extend(self._collect_api_tools(account_id))
        candidates.extend(self._collect_mcp_tools(account_id))
        candidates.extend(self._collect_cli_tools(account_id))
        candidates.extend(self._collect_builtin_tools())
        candidates.extend(self._collect_knowledge_tools(account_id))
        candidates.extend(self._collect_user_memory_tools(account_id))
        candidates.extend(self._collect_external_data_tools(account_id))
        candidates.extend(self._collect_skill_tools(account_id))
        candidates.extend(self._collect_workflow_tools(account_id))
        return candidates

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
        providers = (
            self.session.query(McpProvider)
            .filter((McpProvider.account_id == account_id) | (McpProvider.is_public == True))
            .all()
        )
        mcp_pool = self.inventory.normalize_pool_name("mcp")
        result = []
        for provider in providers:
            # MCP provider 级别的 task_keywords 作为所有 tool 的关键词候选
            provider_keywords = list(provider.task_keywords or [])
            for tool_name in provider.tool_names or []:
                metadata = normalize_tool_metadata({
                    **(getattr(provider, "metadata_", None) or {}),
                    "tool_pool": mcp_pool,
                    "capabilities": [tool_name],
                    "permission_scope": "public" if provider.is_public else "user",
                })
                if not self._is_available(metadata):
                    continue
                result.append({
                    "id": build_tool_id(ToolSourceType.MCP.value, str(provider.id), tool_name),
                    "name": tool_name,
                    "description": provider.description,
                    "source_type": ToolSourceType.MCP.value,
                    "provider_id": str(provider.id),
                    "provider_name": provider.label or provider.name,
                    "inputs": [],
                    "metadata": metadata,
                    "visibility": "public" if provider.is_public else "private",
                    "enabled": True,
                    # 关键词快速匹配通道（方案A）：MCP 工具的关键词 = provider.task_keywords + tool_name
                    "task_keywords": provider_keywords + [tool_name] if tool_name else provider_keywords,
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
        SkillPackage 为系统级共享，无 account_id 字段，不做账号过滤。
        """
        packages = self.session.query(SkillPackage).filter(
            SkillPackage.enabled.is_(True),
        ).all()

        result = []
        for package in packages:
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
                # 关键词快速匹配通道（方案A）：Skill 的关键词 = task_keywords + capabilities 的 key
                "task_keywords": list(package.task_keywords or []) + [
                    str(c) for c in (package.capabilities or []) if c
                ],
                # 技能分类（如「协作」「开发」「GitHub」）：能力域目录按它分组，
                # 否则 150+ 技能会挤成一行「技能」，Agent 无法据此定位
                "category": str(getattr(package, "category", "") or "").strip(),
                # 执行类型：prompt = 提示词型技能（本质是"教模型自己写脚本/按步骤做"，
                # 常落到沙箱或本机命令），scf = 可执行型（真在沙箱里跑实现）。
                # 供选择器在**同能力**时让原生工具优先（提示词型技能会让"有原生工具却绕远路"）。
                "executor_type": str(getattr(package, "executor_type", "") or ""),
            })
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
    @staticmethod
    def build_capability_index(candidates: list[dict[str, object]]) -> list[dict[str, object]]:
        """把候选工具按「能力域」聚合成目录索引（供系统提示词披露平台能力全貌）。

        域口径（按来源取最贴近用户理解的分组键）：
        - builtin / api_tool → provider 名（如「文档工具」「千问图像」「高德工具包」）
        - skill → 技能分类（如「协作」「办公」）；缺分类时退回「技能」
        - mcp → MCP 服务名；workflow → 「工作流」；cli → 「命令行工具」

        为什么需要：工具池每轮只挂载极少数工具，Agent 看不到"平台还有什么"，
        于是缺能力时不会去申请，而是用通用工具（沙箱/终端）绕远路。
        本索引以「域 + 数量 + 代表工具名」一行一条披露，约几百 token 覆盖全部候选。
        """
        buckets: dict[str, dict[str, object]] = {}
        for candidate in candidates or []:
            if not isinstance(candidate, dict):
                continue
            source_type = str(candidate.get("source_type") or "").lower()
            if source_type in ("builtin", "builtin_tool", "api", "api_tool"):
                domain = str(candidate.get("provider_name") or candidate.get("provider_id") or "内置工具")
            elif source_type == "skill":
                metadata = candidate.get("metadata") or {}
                domain = (
                    str(candidate.get("category") or "").strip()
                    or str(metadata.get("category") or "").strip()
                    or "技能"
                )
            elif source_type == "mcp":
                domain = str(candidate.get("provider_name") or "MCP 服务")
            elif source_type == "workflow":
                domain = "工作流"
            elif source_type == "cli":
                domain = "命令行工具"
            elif source_type == "knowledge":
                domain = "知识库"
            else:
                domain = "其他工具"
            bucket = buckets.setdefault(domain, {"domain": domain, "count": 0, "names": []})
            bucket["count"] = int(bucket["count"]) + 1
            name = str(candidate.get("name") or "").strip()
            if name and len(bucket["names"]) < 4:  # 每域最多列 4 个代表工具名
                bucket["names"].append(name)

        return sorted(buckets.values(), key=lambda item: (-int(item["count"]), str(item["domain"])))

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
        tool_pool: str | None = None,
        agent_pool: str | None = None,
        allow_confirmation: bool = False,
    ) -> dict[str, object]:
        filtered = self.policy_filter.filter(
            candidates,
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
