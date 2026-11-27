"""能力缺口 → 工具获取提案 → 分级审批 → 安装 → 观察期 → 转正/回滚。

设计要点（2026-11-05 用户确认）：
- **不设每日自动通过配额**；改为「关键词精确防重 + 语义向量防重」，命中即拒绝；
- 审批由规则引擎定档（A 自动通过 / B 自动通过+观察期 / C 人工 / D 拒绝），
  LLM 不参与结论（只在人工审批时提供证据摘要）；
- 自动通过的安装是**带观察期的临时授权**，到期按真实调用数据转正或回滚。

单一权威：所有「缺工具」信号最终都写成 `capability_gap_event`，所有「装什么」都
走本服务的 `create_proposal` → `apply`，禁止各入口自己装工具。
"""

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_

from internal.extension.database_extension import db
from internal.lib.tool_identity import make_tool_id
from internal.model import (
    BuiltinTool,
    CapabilityGapEvent,
    McpProvider,
    McpTool,
    SkillPackage,
    ToolAcquisitionProposal,
    ToolSourceCatalog,
)

logger = logging.getLogger(__name__)

# 提案状态机
STATUS_PENDING = "pending"
STATUS_AUTO_APPROVED = "auto_approved"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_DENIED_DUPLICATE = "denied_duplicate"
STATUS_APPLIED = "applied"
STATUS_ROLLED_BACK = "rolled_back"
STATUS_EXPIRED = "expired"

ACTIVE_STATUSES = (
    STATUS_PENDING,
    STATUS_AUTO_APPROVED,
    STATUS_APPROVED,
    STATUS_APPLIED,
)

# 审批档位
TIER_AUTO = "A"          # 自动通过（只读/远程/无凭证/单工具）
TIER_AUTO_OBSERVE = "B"  # 自动通过 + 观察期（本地执行等中风险）
TIER_MANUAL = "C"        # 人工审批
TIER_DENY = "D"          # 直接拒绝

OBSERVATION_DAYS = {TIER_AUTO: 7, TIER_AUTO_OBSERVE: 14}
SEMANTIC_DUPLICATE_THRESHOLD = 0.92
CHARACTER_DUPLICATE_THRESHOLD = 0.6  # 向量服务不可用时的字面兜底（Jaccard）
SEMANTIC_WINDOW = 200
# 观察期转正门槛
PROMOTE_MIN_CALLS = 10
PROMOTE_MIN_SUCCESS_RATE = 0.8

_GAP_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "需要", "一个", "帮我",
    "可以", "当前", "没有", "无法", "工具", "功能", "能力", "任务",
    # 泛化词：会命中一切 MCP 目录项（实测「sequential thinking」被匹配到无关的
    # 「格格物 GGW」并触发自动安装失败），不能让它们参与检索/排序。
    "mcp", "tool", "tools", "server", "servers", "plugin", "api",
}


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _split_skill_frontmatter(text: str) -> tuple[dict, str]:
    """拆分魔搭 SKILL.md 的 YAML frontmatter（name/description）与正文。"""
    import yaml

    raw = str(text or "")
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except Exception:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), parts[2].lstrip("\n")


def normalize_gap_key(text: str) -> str:
    """能力描述归一化：小写、去标点、压缩空白、截断 512。

    这是**关键词防重**的主键；语义防重由 `_find_semantic_duplicate` 补充。
    """
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    chars = [char if (char.isalnum() or char == " ") else " " for char in raw]
    normalized = " ".join("".join(chars).split())
    return normalized[:512]


def extract_keywords(text: str, *, limit: int = 8) -> list[str]:
    """提取检索关键词（中文按 2-gram，英文按词）。"""
    import re

    raw = str(text or "").lower()
    # 中文标点必须切开：`（sequential` 这类粘连 token 含 CJK，会被后续「只探测英文」
    # 与「中文 2-gram」双重逻辑丢掉（实测 sequential thinking 因此探测不到）。
    tokens = re.split(
        r"[\s,.;:!?/\\|()\[\]{}<>\"'`~@#$%^&*+=_、，。；：！？（）【】《》「」『』“”‘’…-]+",
        raw,
    )
    result: list[str] = []
    cjk_expansions: list[str] = []
    for token in tokens:
        token = token.strip()
        if not token or token in _GAP_STOPWORDS:
            continue
        if len(token) <= 2 and _is_cjk(token):
            continue
        # 英文/包名优先占名额：中文长句会展开大量 2-gram 把限额吃满，
        # 导致同句里的 `sequential` / `playwright` 等**最有用**的检索词被截掉
        # （实测：sequential thinking 探测不到官方包）。
        if _is_cjk(token):
            cjk_expansions.append(token)
            if len(token) >= 4:
                for index in range(len(token) - 1):
                    cjk_expansions.append(token[index:index + 2])
        else:
            result.append(token)
    result.extend(cjk_expansions)
    deduped: list[str] = []
    for item in result:
        if item and item not in deduped:
            deduped.append(item)
        if len(deduped) >= limit:
            break
    return deduped


def _normalize_text(value: Any) -> str:
    return str(value or "").strip()


def _runtime_command(kind: str, identifier: str) -> tuple[str, list[str]]:
    """按包类型给出本地启动命令（与 McpSourceResolver 的映射保持一致）。"""
    if kind == "npm":
        return "npx", ["-y", identifier]
    if kind == "pypi":
        return "uvx", [identifier]
    return "", []


def _is_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in text)


def _bigram_overlap(left: str, right: str) -> float:
    """中文友好字面相似度（向量服务不可用时的兜底）。

    用 Jaccard（交集/并集）而非「交集/较短串」：后者会让「天气查询」与
    「企业工商信息查询」因为共享「查询」得到 0.33 的虚高相似度。
    """
    def bigrams(text: str) -> set[str]:
        compact = "".join(char for char in str(text or "") if char.isalnum())
        return {compact[index:index + 2] for index in range(max(len(compact) - 1, 0))}

    a, b = bigrams(left), bigrams(right)
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _cosine(left: Any, right: Any) -> float:
    try:
        a = [float(item) for item in left]
        b = [float(item) for item in right]
        if len(a) != len(b):
            return 0.0
        dot = sum(x * y for x, y in zip(a, b))
        norm_a = math.sqrt(sum(x * x for x in a))
        norm_b = math.sqrt(sum(y * y for y in b))
        if norm_a <= 0 or norm_b <= 0:
            return 0.0
        return dot / (norm_a * norm_b)
    except Exception:
        return 0.0


class ToolAcquisitionService:
    def __init__(self, session=None):
        self.session = session or db.session

    # ------------------------------------------------------------------ 缺口证据

    def record_gap(
        self,
        *,
        capability_descriptor: str,
        source: str,
        account_id=None,
        conversation_id=None,
        message_id=None,
        task_episode_id=None,
        tool_hint: str = "",
        reason: str = "",
        evidence: dict | None = None,
        auto_probe: bool = False,
    ) -> Any:
        """记录一次「当前工具池无法满足」。所有入口最终都写这里。

        ``auto_probe=True``：用户当场申请补充工具时，记录后立即走一次自动开源探测
        （探测 → 定档 → 自动安装/转人工），不等每日聚合任务。重复请求由提案防重兜住。
        """
        gap_key = normalize_gap_key(capability_descriptor)
        if not gap_key:
            return None
        event = CapabilityGapEvent(
            gap_key=gap_key,
            capability_descriptor=str(capability_descriptor or "")[:4000],
            source=str(source or "unknown")[:64],
            account_id=account_id,
            conversation_id=conversation_id,
            message_id=message_id,
            task_episode_id=task_episode_id,
            tool_hint=str(tool_hint or "")[:256],
            reason=str(reason or "")[:4000],
            evidence=evidence or {},
        )
        self.session.add(event)
        self.session.commit()
        if auto_probe:
            try:
                self.create_proposal(
                    gap_key=gap_key,
                    gap_descriptor=capability_descriptor,
                    evidence=evidence or {},
                    auto_decide=True,
                )
            except Exception:
                # 自动探测失败不影响缺口记录本身（每日聚合任务仍会兜底重试）
                logger.warning(
                    "缺口自动探测提案失败 gap=%s", gap_key, exc_info=True
                )
        return event

    def list_gap_clusters(self, *, days: int = 14, min_count: int = 3, limit: int = 20) -> list[dict]:
        """按 gap_key 聚合缺口事件，返回达到阈值的簇（提案来源）。"""
        cutoff = _utcnow_naive() - timedelta(days=max(int(days), 1))
        rows = (
            self.session.query(
                CapabilityGapEvent.gap_key,
                func.max(CapabilityGapEvent.capability_descriptor).label("descriptor"),
                func.count().label("count"),
                func.count(func.distinct(CapabilityGapEvent.account_id)).label("accounts"),
                func.max(CapabilityGapEvent.created_at).label("last_seen"),
            )
            .filter(CapabilityGapEvent.created_at >= cutoff)
            .group_by(CapabilityGapEvent.gap_key)
            .having(func.count() >= max(int(min_count), 1))
            .order_by(func.count().desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "gap_key": str(row.gap_key),
                "descriptor": str(row.descriptor or ""),
                "count": int(row.count or 0),
                "accounts": int(row.accounts or 0),
                "last_seen": row.last_seen,
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ 提案

    def create_proposal(
        self,
        *,
        gap_key: str,
        gap_descriptor: str = "",
        evidence: dict | None = None,
        proposer_agent: str = "tool_acquisition",
        auto_decide: bool = True,
        preferred_catalog_id: str | None = None,
    ) -> dict:
        """创建获取提案。**防重命中直接拒绝并返回既有提案**，不设配额上限。

        ``preferred_catalog_id``：管理端人工收录后发起提案时传入，把该目录项放到
        候选首位（人工选择优先于自动开源探测，避免刚收录的工具被探测候选顶掉）。
        """
        gap_key = normalize_gap_key(gap_key)
        if not gap_key:
            raise ValueError("gap_key 不能为空")
        descriptor = str(gap_descriptor or gap_key)

        duplicate = self._find_duplicate(gap_key, descriptor)
        if duplicate is not None:
            reason, similarity, dup_row = duplicate
            return {
                "status": STATUS_DENIED_DUPLICATE,
                "reason": reason,
                "similarity": similarity,
                "duplicate_of": str(getattr(dup_row, "id", "")),
            }

        candidates = self._search_candidates(descriptor)
        if preferred_catalog_id:
            candidates = self._prioritize_catalog(candidates, preferred_catalog_id)
        best = candidates[0] if candidates else None
        tier, risk, decision_reason = self.assess_tier(best)
        embedding = self._embed(descriptor)

        proposal = ToolAcquisitionProposal(
            status=STATUS_PENDING,
            gap_key=gap_key,
            gap_descriptor=descriptor[:4000],
            evidence=evidence or {},
            candidates=candidates,
            recommended_action=str((best or {}).get("action") or "self_build"),
            selected_candidate=best or {},
            approval_tier=tier,
            risk_level=risk,
            decision_reason=decision_reason,
            gap_embedding=embedding,
            proposer_agent=str(proposer_agent or "tool_acquisition")[:64],
        )
        if tier == TIER_DENY:
            proposal.status = STATUS_REJECTED
            proposal.review_comment = decision_reason
        self.session.add(proposal)
        self.session.commit()

        if auto_decide and tier in {TIER_AUTO, TIER_AUTO_OBSERVE}:
            self._auto_approve(proposal)
        return self._serialize(proposal)

    def _find_duplicate(self, gap_key: str, descriptor: str) -> tuple[str, float, Any] | None:
        """关键词 + 语义双重防重。命中返回 (原因, 相似度, 提案)。"""
        exact = (
            self.session.query(ToolAcquisitionProposal)
            .filter(
                ToolAcquisitionProposal.gap_key == gap_key,
                ToolAcquisitionProposal.status.in_(ACTIVE_STATUSES),
            )
            .order_by(ToolAcquisitionProposal.created_at.desc())
            .first()
        )
        if exact is not None:
            return ("keyword_duplicate", 1.0, exact)
        embedding = self._embed(descriptor)
        rows = (
            self.session.query(ToolAcquisitionProposal)
            .filter(
                ToolAcquisitionProposal.status.in_(ACTIVE_STATUSES),
                ToolAcquisitionProposal.status != STATUS_REJECTED,
            )
            .order_by(ToolAcquisitionProposal.created_at.desc())
            .limit(SEMANTIC_WINDOW)
            .all()
        )
        best_row = None
        best_score = 0.0
        for row in rows:
            if embedding and row.gap_embedding:
                score = _cosine(embedding, row.gap_embedding)
            else:
                score = _bigram_overlap(descriptor, row.gap_descriptor or row.gap_key)
            if score > best_score:
                best_row, best_score = row, score
        if best_row is not None:
            if embedding and best_score >= SEMANTIC_DUPLICATE_THRESHOLD:
                return ("semantic_duplicate", round(best_score, 4), best_row)
            if not embedding and best_score >= CHARACTER_DUPLICATE_THRESHOLD:
                return ("semantic_duplicate_fallback", round(best_score, 4), best_row)
        return None

    def _search_candidates(self, descriptor: str) -> list[dict]:
        """候选来源优先级：本地已有未启用 → 已审目录 → 自造建议。"""
        keywords = extract_keywords(descriptor)
        candidates: list[dict] = []

        # L0：本地已安装但被禁用/未同步
        local = self._search_local_disabled(keywords)
        candidates.extend(local)

        # L1：已收录目录
        catalog_candidates = self._search_catalog(keywords)

        # L1.2：魔搭按需检索（MCP + Skills）。目录无命中才触发，命中即收录为目录项
        # （status=discovered），供审批后装配；外部 API 失败降级为空，不阻断提案。
        if not catalog_candidates:
            catalog_candidates = self._search_modelscope(keywords)

        # L1.5：**自动开源探测**（不依赖人工点按钮）。
        # 用户决策：能收录就收录；开源本地候选排在远端目录候选之前。
        open_source_candidates = self._search_open_source(keywords)
        candidates.extend(open_source_candidates)
        candidates.extend(catalog_candidates)

        # L2：自造建议（目录、开源包与本地都无命中时的兜底）
        if not candidates:
            candidates.append({
                "source": "self_build",
                "action": "self_build",
                "title": "自建 Skill / Workflow / OpenAPI 工具",
                "description": "目录无命中，建议用 Skill 编写或 workflow 编排实现该能力",
                "risk_hints": {"local_execution": False, "requires_credentials": False},
            })
        return candidates[:10]

    def _search_local_disabled(self, keywords: list[str]) -> list[dict]:
        if not keywords:
            return []
        pattern = f"%{keywords[0]}%"
        results: list[dict] = []
        disabled_mcp = (
            self.session.query(McpTool, McpProvider)
            .join(McpProvider, McpTool.provider_id == McpProvider.id)
            .filter(McpTool.enabled.is_(False))
            .filter(or_(McpTool.name.ilike(pattern), McpTool.description.ilike(pattern)))
            .limit(3)
            .all()
        )
        for tool, provider in disabled_mcp:
            results.append({
                "source": "local_existing",
                "action": "enable_existing",
                "source_type": "mcp",
                "provider_id": str(provider.id),
                "tool_id": make_tool_id("mcp", str(provider.id), tool.name),
                "title": tool.name,
                "description": tool.description or "",
                "risk_hints": {"local_execution": provider.transport == "stdio", "requires_credentials": False},
            })
        disabled_skill = (
            self.session.query(SkillPackage)
            .filter(SkillPackage.enabled.is_(False))
            .filter(or_(SkillPackage.name.ilike(pattern), SkillPackage.description.ilike(pattern)))
            .limit(3)
            .all()
        )
        for package in disabled_skill:
            results.append({
                "source": "local_existing",
                "action": "enable_existing",
                "source_type": "skill",
                "provider_id": str(package.id),
                "tool_id": make_tool_id("skill", str(package.id)),
                "title": package.label or package.name,
                "description": package.description or "",
                "risk_hints": {"local_execution": False, "requires_credentials": False},
            })
        return results

    # 描述里出现这些短语 → 大概率要 API Key，不能自动装（转人工确认凭据）
    _CREDENTIAL_HINTS = (
        "api key",
        "apikey",
        "api_key",
        "access token",
        "api token",
        "credentials",
        "需要密钥",
        "需要授权",
    )

    def _search_open_source(self, keywords: list[str]) -> list[dict]:
        """自动探测开源包（工具进化的 L1.5 候选来源，无需人工触发）。

        只探测**英文关键词**：npm/PyPI 检索对中文几乎无效，中文缺口交给目录/自建。
        只把名字或描述含 `mcp` 的包当作 MCP 候选（过滤同名 SDK/库）。
        """
        tokens = [
            k for k in keywords if not _is_cjk(k) and len(k) >= 3 and k.lower() != "mcp"
        ][:3]
        if not tokens:
            return []
        installed = self._installed_package_identifiers()
        try:
            from internal.service.mcp_source_resolver import McpSourceResolver

            resolver = McpSourceResolver()
        except Exception:
            logger.debug("开源探测初始化失败，跳过", exc_info=True)
            return []

        results: list[dict] = []
        seen: set[str] = set()
        # 单词之外再试词组（`sequential thinking`）：官方包名是词组拼接，
        # 单词搜索命中不到时词组能命中。
        queries: list[str] = []
        for item in [tokens[0], " ".join(tokens[:2]), " ".join(tokens)]:
            if item and item not in queries:
                queries.append(item)
        for token in queries:
            try:
                decision = resolver.resolve({"name": token})
            except Exception:
                logger.debug("开源探测失败 token=%s", token, exc_info=True)
                continue
            for package in (decision.get("candidates") or [])[:3]:
                identifier = _normalize_text(package.get("identifier"))
                if not identifier or identifier in seen:
                    continue
                if identifier.lower() in installed:
                    # 已经装过（含本地收录的 CLI 名/args 标识）就不再重复提案
                    continue
                blob = f"{identifier} {package.get('description') or ''}".lower()
                if "mcp" not in blob:
                    continue
                seen.add(identifier)
                kind = _normalize_text(package.get("kind")) or "npm"
                command, args = _runtime_command(kind, identifier)
                if not command:
                    continue
                requires_credentials = any(
                    hint in blob for hint in self._CREDENTIAL_HINTS
                )
                source_url = _normalize_text(package.get("repository"))
                trusted = identifier.lower().startswith("@modelcontextprotocol/") or (
                    "modelcontextprotocol/" in source_url.lower()
                )
                results.append(
                    {
                        "source": "open_source",
                        "action": "install_local_package",
                        "title": identifier,
                        "description": _normalize_text(package.get("description"))[:500],
                        "package": {
                            "identifier": identifier,
                            "kind": kind,
                            "version": _normalize_text(package.get("version")),
                            "runtime": "npx" if kind == "npm" else "uvx",
                        },
                        "command": command,
                        "args": args,
                        "source_url": source_url,
                        "open_source": True,
                        "preferred_policy": "local",
                        "risk_hints": {
                            "local_execution": True,
                            "requires_credentials": requires_credentials,
                            # 无仓库 = 无法核验来源：不能自动装（转人工）
                            "unverified_source": not bool(source_url),
                            # 只有官方 scope / 官方仓库的包才允许自动安装；
                            # 其他社区包转人工（自动装错实现的代价远大于省一步审批）。
                            "trusted_source": trusted,
                        },
                    }
                )
        # 可信度排序：官方 scope > 有仓库 > 其余（同名社区包很多，选错会装进不可信实现）
        results.sort(key=self._open_source_rank)
        return results[:2]

    @staticmethod
    def _open_source_rank(candidate: dict) -> tuple:
        identifier = _normalize_text((candidate.get("package") or {}).get("identifier")).lower()
        source_url = _normalize_text(candidate.get("source_url"))
        official = 1 if identifier.startswith("@modelcontextprotocol/") else 0
        has_repo = 1 if source_url else 0
        return (-official, -has_repo, identifier)

    def _installed_package_identifiers(self) -> set[str]:
        """已安装包标识（name / source_key / args 中的包名），用于跳过重复收录。"""
        try:
            rows = (
                self.session.query(
                    McpProvider.name, McpProvider.source_key, McpProvider.args
                )
                # 只算同步成功（真正可用）的 provider：历史遗留的「有记录但从未
                # 同步」实例不应阻止收录，否则会把已存在的包误判为已装。
                .filter(McpProvider.sync_status == "ready")
                .all()
            )
        except Exception:
            return set()
        identifiers: set[str] = set()
        for name, source_key, args in rows:
            for value in (name, source_key):
                text = _normalize_text(value).lower()
                if text:
                    identifiers.add(text)
            for arg in args or []:
                text = _normalize_text(arg).lower()
                if text:
                    identifiers.add(text)
        return identifiers

    def _search_catalog(self, keywords: list[str]) -> list[dict]:
        """目录检索：先按关键词粗筛，再按**命中质量**排序。

        历史问题：只按 `last_seen_at` 排序，`keyword="search"` 会命中上万个条目，
        最新同步的无关条目排在真正目标前面（实测把 "exa web search" 匹配到
        `fr.missionmuseaux/annonces`）。这里改为：
        1) external_id 命中关键词（强信号）优先；
        2) 命中关键词数量多者优先；
        3) 远程可直连（has_remote）优先于本地包；
        4) 最后才看最近同步时间。
        """
        if not keywords:
            return []
        lowered = [keyword.lower() for keyword in keywords[:6]]
        clause = or_(*[
            or_(
                ToolSourceCatalog.external_id.ilike(f"%{keyword}%"),
                ToolSourceCatalog.title.ilike(f"%{keyword}%"),
                ToolSourceCatalog.name.ilike(f"%{keyword}%"),
                ToolSourceCatalog.description.ilike(f"%{keyword}%"),
            )
            for keyword in keywords[:6]
        ])
        rows = (
            self.session.query(ToolSourceCatalog)
            .filter(
                clause,
                ToolSourceCatalog.status.in_(("discovered", "approved")),
                ToolSourceCatalog.is_latest.is_(True),
            )
            .limit(300)
            .all()
        )

        def _score(row: ToolSourceCatalog) -> tuple:
            external_id = (row.external_id or "").lower()
            title = (row.title or row.name or "").lower()
            description = (row.description or "").lower()
            external_hits = sum(1 for keyword in lowered if keyword in external_id)
            title_hits = sum(1 for keyword in lowered if keyword in title)
            body_hits = sum(1 for keyword in lowered if keyword in description)
            hints = row.risk_hints or {}
            spec = row.transport_spec or {}
            has_package = bool(spec.get("packages"))
            # 开源优先（2026-11-23 用户决策）：有可安装包 → 本地收录，优先于远端直连
            prefers_local = 1 if has_package else 0
            # 强→弱：engine_id 命中 > 标题命中 > 描述命中 > 可本地收录 > 最近同步
            return (external_hits, title_hits, body_hits, prefers_local, row.last_seen_at)

        scored = [(row, _score(row)) for row in rows]
        scored = [item for item in scored if item[1][0] + item[1][1] + item[1][2] > 0]
        scored.sort(key=lambda item: item[1], reverse=True)
        return [self._catalog_candidate(row) for row, _score_value in scored[:8]]

    @staticmethod
    def _catalog_candidate(row) -> dict:
        """目录行（ORM 行或序列化 dict）→ 获取提案候选。

        MCP 走 ``install_mcp``，Skill 走 ``install_skill``；两种类型共用目录与审批链。
        """

        def _get(key: str, default=None):
            if isinstance(row, dict):
                return row.get(key, default)
            return getattr(row, key, default)

        kind = _get("kind") or "mcp"
        spec = _get("transport_spec") or {}
        has_packages = bool(spec.get("packages"))
        return {
            "source": "catalog",
            "kind": kind,
            "action": "install_skill" if kind == "skill" else "install_mcp",
            "catalog_id": _get("id") if isinstance(row, dict) else str(_get("id")),
            "external_id": _get("external_id"),
            "title": _get("title") or _get("name") or _get("external_id"),
            "description": _get("description") or "",
            "transport_kind": _get("transport_kind") or "",
            "transport_spec": spec,
            "open_source": has_packages or bool(_get("repository_url")),
            "preferred_policy": "local" if has_packages else "remote",
            "risk_hints": {
                **(_get("risk_hints") or {}),
                # 本地收录=平台内执行：档位评估必须知道（决定 B 档观察期）
                "local_execution": has_packages,
            },
        }

    def _prioritize_catalog(self, candidates: list[dict], catalog_id: str) -> list[dict]:
        """把指定目录项放到候选首位（管理端人工收录优先于自动开源探测）。"""
        target = str(catalog_id or "").strip()
        if not target:
            return candidates
        preferred = next(
            (c for c in candidates if str(c.get("catalog_id") or "") == target),
            None,
        )
        if preferred is None:
            try:
                row = (
                    self.session.query(ToolSourceCatalog)
                    .filter(ToolSourceCatalog.id == UUID(target))
                    .one_or_none()
                )
            except (ValueError, TypeError):
                row = None
            if row is not None:
                preferred = self._catalog_candidate(row)
        if preferred is None:
            return candidates
        return [preferred, *[c for c in candidates if c is not preferred]]

    def _search_modelscope(self, keywords: list[str]) -> list[dict]:
        """魔搭按需检索：MCP + Skills 各取前 2 条，收录为目录项后返回候选。

        只在目录（已收录条目）无命中时调用；外部接口失败/超时降级为空，
        不阻断缺口记录与提案（每日聚合任务仍会兜底）。
        """
        if not keywords:
            return []
        query = " ".join(keywords[:3]).strip()
        if not query:
            return []
        try:
            from internal.service.external_tool_search_service import (
                ExternalToolSearchService,
            )
            from internal.service.tool_catalog_service import ToolCatalogService

            search = ExternalToolSearchService()
            catalog = ToolCatalogService(self.session)
        except Exception:
            logger.debug("魔搭按需检索初始化失败，跳过", exc_info=True)
            return []

        candidates: list[dict] = []
        for kind in ("mcp", "skill"):
            try:
                entries = search.search(kind=kind, query=query, page=1, page_size=5)
            except Exception:
                logger.debug("魔搭检索失败 kind=%s query=%s", kind, query, exc_info=True)
                continue
            if not entries:
                continue
            try:
                imported = catalog.import_entries(entries[:2], status="discovered")
            except Exception:
                logger.warning("魔搭检索结果收录失败 kind=%s", kind, exc_info=True)
                continue
            candidates.extend(self._catalog_candidate(row) for row in imported)
        return candidates

    def assess_tier(self, candidate: dict | None) -> tuple[str, str, str]:
        """规则引擎定档。LLM 不参与结论。

        A：远程 + 无凭证 + 非本地执行（只读型目录工具）
        B：本地执行但无凭证（有代码执行面，需观察期）
        C：需凭证 / 自造 / 社区来源（人工审批）
        D：明确禁止聚合的源或危险标记
        """
        if not candidate:
            return TIER_MANUAL, "medium", "无候选，转人工评估自建方案"
        hints = candidate.get("risk_hints") or {}
        requires_credentials = bool(hints.get("requires_credentials"))
        local_execution = bool(hints.get("local_execution"))
        source = str(candidate.get("source") or "")
        action = str(candidate.get("action") or "")

        if action == "self_build":
            return TIER_MANUAL, "medium", "目录与本地均无命中，需人工决定自建方案"
        if hints.get("blocked_source") or hints.get("dangerous"):
            return TIER_DENY, "high", "来源被标记为禁止聚合"
        if hints.get("unverified_source"):
            return TIER_MANUAL, "medium", "开源包无可核验的代码仓库，需人工确认来源"
        if action == "install_local_package" and not hints.get("trusted_source"):
            return TIER_MANUAL, "medium", "社区开源包未经信任标记，需人工确认后再装"
        if action == "enable_existing":
            return TIER_AUTO, "low", "启用本地已有工具，零外部依赖"
        if hints.get("reference_only") or candidate.get("transport_kind") == "reference":
            return (
                TIER_MANUAL,
                "medium",
                "目录仅提供参考信息（无直连 endpoint），安装方式需人工确认",
            )
        if candidate.get("kind") == "skill" or action == "install_skill":
            return (
                TIER_MANUAL,
                "medium",
                "Skill 属提示词/脚本能力（可能含可执行脚本），需人工确认后装配",
            )
        if requires_credentials:
            return TIER_MANUAL, "high", "需要凭证/授权，必须人工确认密钥来源"
        if local_execution:
            return TIER_AUTO_OBSERVE, "medium", "本地执行第三方包，自动通过但进入 14 天观察期"
        if source == "catalog":
            return TIER_AUTO, "low", "远程目录工具、无凭证要求，自动通过并进入 7 天观察期"
        return TIER_MANUAL, "medium", "来源或动作不满足自动通过条件"

    # ------------------------------------------------------------------ 审批与执行

    def _auto_approve(self, proposal: ToolAcquisitionProposal) -> None:
        proposal.status = STATUS_AUTO_APPROVED
        proposal.reviewer_agent = "tool_acquisition_agent"
        proposal.reviewed_at = _utcnow_naive()
        proposal.review_comment = f"规则引擎自动通过（{proposal.approval_tier} 档）"
        self.session.commit()
        try:
            self.apply(proposal.id)
        except Exception as exc:
            logger.exception("自动审批安装失败 proposal=%s", proposal.id)
            proposal.status = STATUS_PENDING
            proposal.review_comment = f"自动安装失败，转人工：{exc}"[:4000]
            self.session.commit()

    def approve(self, proposal_id, *, admin_user_id=None, reviewer_agent: str = "") -> dict:
        proposal = self._get_or_raise(proposal_id)
        if proposal.status in {STATUS_APPLIED, STATUS_ROLLED_BACK}:
            return self._serialize(proposal)
        if proposal.status == STATUS_REJECTED:
            raise ValueError("已拒绝的提案不能审批通过")
        before = self._serialize(proposal)
        proposal.status = STATUS_APPROVED
        proposal.reviewer_agent = (reviewer_agent or "admin_agent")[:64]
        proposal.reviewed_at = _utcnow_naive()
        self.session.commit()
        self._audit("tool_acquisition.approve", proposal, before, admin_user_id=admin_user_id)
        try:
            return self.apply(proposal.id, admin_user_id=admin_user_id)
        except Exception as exc:
            # 安装失败不能停在「已通过」：回滚为待处理并写入可操作原因，
            # 否则页面显示通过、实际未安装（reference 条目实测）。
            proposal = self.session.merge(proposal)
            proposal.status = STATUS_PENDING
            proposal.review_comment = f"安装失败，待处理：{exc}"[:4000]
            self.session.commit()
            raise

    def reject(self, proposal_id, *, admin_user_id=None, reason: str = "") -> dict:
        proposal = self._get_or_raise(proposal_id)
        before = self._serialize(proposal)
        proposal.status = STATUS_REJECTED
        proposal.review_comment = str(reason or "")[:4000]
        proposal.reviewed_at = _utcnow_naive()
        self.session.commit()
        self._audit("tool_acquisition.reject", proposal, before, admin_user_id=admin_user_id)
        return self._serialize(proposal)

    def apply(self, proposal_id, *, admin_user_id=None) -> dict:
        """执行安装。幂等：已 applied 直接返回。"""
        proposal = self._get_or_raise(proposal_id)
        if proposal.status == STATUS_APPLIED:
            return self._serialize(proposal)
        candidate = proposal.selected_candidate or {}
        action = str(candidate.get("action") or proposal.recommended_action or "")
        before = self._serialize(proposal)

        if action == "enable_existing":
            self._enable_existing(proposal, candidate)
        elif action == "install_mcp":
            self._install_mcp(proposal, candidate)
        elif action == "install_skill":
            self._install_skill(proposal, candidate)
        elif action == "install_local_package":
            self._install_local_package(proposal, candidate)
        else:
            proposal.status = STATUS_PENDING
            proposal.review_comment = "该候选需要人工设计自建方案，未自动安装"
            self.session.commit()
            return self._serialize(proposal)

        # 安装过程可能调用会 remove scoped session 的服务（如 SkillService 的
        # auto_commit），proposal 可能已 detached；先 merge 再写终态，避免
        # 「接口返回 applied、DB 仍是 approved」的静默丢失（2026-11-28 实测）。
        proposal = self.session.merge(proposal)
        proposal.status = STATUS_APPLIED
        proposal.applied_at = _utcnow_naive()
        days = OBSERVATION_DAYS.get(proposal.approval_tier)
        proposal.observation_until = _utcnow_naive() + timedelta(days=days) if days else None
        self.session.commit()
        self._audit("tool_acquisition.apply", proposal, before, admin_user_id=admin_user_id)
        # Skill→Tool 闭环：安装成功后异步刷新关联技能模板（不阻塞审批响应）
        try:
            from internal.task.consolidation_tasks import (
                refresh_skills_for_capability,
            )

            tool_name = str(
                candidate.get("tool_id")
                or candidate.get("tool_name")
                or candidate.get("title")
                or ""
            )
            refresh_skills_for_capability.delay(proposal.gap_key, tool_name)
        except Exception:
            logger.warning(
                "技能刷新任务派发失败 gap=%s", getattr(proposal, "gap_key", ""), exc_info=True
            )
        return self._serialize(proposal)

    def _enable_existing(
        self, proposal: ToolAcquisitionProposal, candidate: dict
    ) -> None:
        source_type = str(candidate.get("source_type") or "")
        provider_id = str(candidate.get("provider_id") or "")
        tool_name = str(candidate.get("title") or "")
        enabled = False
        if source_type == "mcp":
            row = (
                self.session.query(McpTool)
                .filter(McpTool.provider_id == UUID(provider_id), McpTool.name == tool_name)
                .one_or_none()
            )
            if row is not None:
                row.enabled = True
                enabled = True
        elif source_type == "skill":
            row = self.session.query(SkillPackage).filter(SkillPackage.id == UUID(provider_id)).one_or_none()
            if row is not None:
                row.enabled = True
                enabled = True
        if not enabled:
            raise ValueError("候选工具已不存在，无法启用")
        # 回填安装标识：观察期判定读的是 `installed_tool_id`，缺失会恒判「未达标→回滚」
        proposal.installed_source_type = source_type
        proposal.installed_provider_id = provider_id
        proposal.installed_tool_id = str(candidate.get("tool_id") or "")
        self.session.commit()

    def _install_mcp(self, proposal: ToolAcquisitionProposal, candidate: dict) -> None:
        catalog_id = candidate.get("catalog_id")
        catalog_row = (
            self.session.query(ToolSourceCatalog)
            .filter(ToolSourceCatalog.id == UUID(str(catalog_id)))
            .one_or_none()
        )
        if catalog_row is None:
            raise ValueError("目录项不存在")
        spec = catalog_row.transport_spec or {}
        remotes = [item for item in (spec.get("remotes") or []) if isinstance(item, dict)]

        # 开源优先（2026-11-23 用户决策）：目录里有可安装包就本地收录，
        # 只有无包可用时才远端直连。决策收敛在 McpSourceResolver（单一权威），
        # 这里不再各写一套 packages/remotes 选择规则。
        from internal.service.mcp_source_resolver import McpSourceResolver

        decision = McpSourceResolver().resolve_spec(spec)
        if decision.get("policy") == "unavailable":
            raise ValueError("目录项没有可用的 transport 配置")
        logger.info(
            "工具获取安装决策 catalog=%s policy=%s reason=%s",
            catalog_row.external_id,
            decision.get("policy"),
            decision.get("reason"),
        )
        self._create_and_sync_provider(
            proposal,
            name=catalog_row.name or catalog_row.external_id,
            label=(catalog_row.title or catalog_row.name or catalog_row.external_id)[:128],
            description=(catalog_row.description or "")[:2000],
            transport=str(decision.get("transport") or ""),
            url=str(decision.get("url") or ""),
            command=str(decision.get("command") or ""),
            args=list(decision.get("args") or []),
            source_type="catalog",
            source_key=catalog_row.external_id,
            source_url=catalog_row.repository_url or "",
            remotes=remotes if decision.get("policy") == "local" else [],
            catalog_row=catalog_row,
        )

    def _install_skill(
        self, proposal: ToolAcquisitionProposal, candidate: dict
    ) -> None:
        """魔搭 Skill 装配：clone 仓库 → SKILL.md → prompt 型 SkillPackage。

        **只装配提示词内容，不执行仓库里的脚本**（含脚本时在目录 risk_hints 标注，
        提案理由由人工审阅）；后续如要沙箱执行，另行接入 scf 与信任审核。
        """
        catalog_id = candidate.get("catalog_id")
        catalog_row = (
            self.session.query(ToolSourceCatalog)
            .filter(ToolSourceCatalog.id == UUID(str(catalog_id)))
            .one_or_none()
        )
        if catalog_row is None:
            raise ValueError("目录项不存在")
        spec = catalog_row.transport_spec or {}
        git_url = str(spec.get("git_url") or "").strip()
        path = str(spec.get("path") or "").strip()
        name = str(spec.get("name") or "").strip()
        source_key = f"modelscope:skill:{path}:{name}"[:128]

        existing = (
            self.session.query(SkillPackage)
            .filter(SkillPackage.source_key == source_key)
            .one_or_none()
        )
        has_scripts: bool | None = None
        if existing is None:
            readme, readme_name, readme_desc, has_scripts = self._fetch_modelscope_skill(
                path, name, git_url
            )
            from internal.extension.database_extension import db as _db
            from internal.service.skill_service import SkillService

            SkillService(_db).create_skill_package_for_admin(
                {
                    "source_key": source_key,
                    "name": (readme_name or name or catalog_row.name)[:128],
                    "label": (catalog_row.title or catalog_row.name or name)[:128],
                    "description": (readme_desc or catalog_row.description or "")[:2000],
                    "category": "魔搭",
                    "executor_type": "prompt",
                    "enabled": True,
                    "readme": readme,
                }
            )
            existing = (
                self.session.query(SkillPackage)
                .filter(SkillPackage.source_key == source_key)
                .one_or_none()
            )
        if existing is None:
            raise ValueError("Skill 装配失败：SkillPackage 未落库")

        # SkillService 创建时 BaseService 的 auto_commit 会 remove scoped session，
        # catalog_row 可能已 detached；先 merge 再回填，避免状态静默丢失（实测 bug）。
        catalog_row = self.session.merge(catalog_row)
        risk_hints = dict(catalog_row.risk_hints or {})
        if has_scripts is not None:
            risk_hints["has_scripts"] = bool(has_scripts)
        catalog_row.risk_hints = risk_hints
        catalog_row.status = "installed"
        catalog_row.installed_provider_id = str(existing.id)
        self.session.commit()

    @staticmethod
    def _fetch_modelscope_skill(
        path: str, name: str, git_url: str = ""
    ) -> tuple[str, str, str, bool | None]:
        """取魔搭 Skill 的 SKILL.md：优先详情接口（API 容器无 git，不依赖 clone）。

        返回 ``(正文, name, description, has_scripts)``；``has_scripts`` 为 None 表示
        无法从详情判断（脚本是否执行由人工审核，首版一律不执行）。
        """
        from internal.service.external_tool_search_service import (
            ExternalToolSearchService,
        )

        detail = ExternalToolSearchService().fetch_skill_readme(path, name)
        text = str(detail.get("ReadMeContent") or "").strip()
        if text:
            meta, body = _split_skill_frontmatter(text)
            return (
                body or text,
                str(meta.get("name") or detail.get("DisplayName") or detail.get("Name") or ""),
                str(meta.get("description") or detail.get("Description") or ""),
                None,
            )

        # 详情无正文时的兜底：开发机可 clone 仓库读 SKILL.md；容器无 git 则转人工
        if not git_url:
            raise ValueError("魔搭 Skill 详情缺少 SKILL.md 正文，且无仓库地址可拉取")
        import tempfile
        from pathlib import Path

        from internal.lib.process_runner import run_command

        with tempfile.TemporaryDirectory(prefix="modelscope-skill-") as tmp:
            result = run_command(
                ["git", "clone", "--depth", "1", git_url, tmp],
                timeout=90,
            )
            if result.returncode != 0:
                raise ValueError(f"Skill 仓库拉取失败：{(result.stderr or '')[:300]}")
            skill_file = Path(tmp) / "SKILL.md"
            if not skill_file.exists():
                raise ValueError("Skill 仓库缺少 SKILL.md")
            text = skill_file.read_text(encoding="utf-8", errors="ignore")
            has_scripts = any(
                p.is_file() and p.suffix.lower() in {".py", ".sh", ".js", ".ts", ".ps1"}
                for p in Path(tmp).rglob("*")
                if ".git" not in p.parts
            )
        meta, body = _split_skill_frontmatter(text)
        return (
            body or text,
            str(meta.get("name") or ""),
            str(meta.get("description") or ""),
            has_scripts,
        )

    def _install_local_package(
        self, proposal: ToolAcquisitionProposal, candidate: dict
    ) -> None:
        """自动开源探测命中后的本地收录（无需人工配置目录项）。

        只接受探测阶段已确认存在的包；安装前再探测一次（带缓存），避免上游下架后
        仍按旧提案安装出一个必然失败的 provider。
        """
        from internal.service.mcp_source_resolver import McpSourceResolver

        package = candidate.get("package") or {}
        identifier = _normalize_text(package.get("identifier"))
        kind = _normalize_text(package.get("kind")) or "npm"
        if not identifier:
            raise ValueError("候选缺少包标识，无法安装")
        resolver = McpSourceResolver()
        probe = resolver.probe_npm(identifier) if kind == "npm" else resolver.probe_pypi(identifier)
        if not probe.get("exists"):
            raise ValueError(f"开源包已不可用（{kind}:{identifier}），请重新探测")
        command, args = _runtime_command(kind, identifier)
        if not command:
            raise ValueError(f"暂不支持该包类型的本地运行（{kind}:{identifier}）")
        if self._reuse_existing_package_provider(proposal, identifier):
            return
        self._create_and_sync_provider(
            proposal,
            name=identifier,
            label=f"{identifier}（本地收录）"[:128],
            description=_normalize_text(candidate.get("description"))[:2000]
            or f"开源 MCP 包 {identifier}，平台内本地运行",
            transport="stdio",
            url="",
            command=command,
            args=args,
            source_type="open_source",
            source_key=identifier,
            source_url=_normalize_text(probe.get("repository"))
            or _normalize_text(candidate.get("source_url")),
        )

    def _reuse_existing_package_provider(
        self, proposal: ToolAcquisitionProposal, identifier: str
    ) -> bool:
        """同包已有 provider（含从未同步过的历史记录）→ 直接同步复用，不再建重复实例。"""
        from app.http.module import injector
        from internal.service.mcp_service import McpService

        try:
            row = (
                self.session.query(McpProvider)
                .filter(
                    or_(
                        McpProvider.name == identifier,
                        McpProvider.args.contains([identifier]),
                    )
                )
                .order_by(McpProvider.created_at.asc())
                .first()
            )
        except Exception:
            logger.debug("复用已有 provider 查询失败", exc_info=True)
            return False
        if row is None:
            return False
        sync_result = injector.get(McpService).sync_mcp_tools(row.id)
        if str(sync_result.get("status") or "") in {"failed", "not_configured"}:
            logger.warning(
                "复用已有 provider 同步失败 provider=%s error=%s",
                row.id,
                (sync_result.get("error") or "")[:200],
            )
            return False
        proposal.installed_source_type = "mcp"
        proposal.installed_provider_id = str(row.id)
        proposal.installed_tool_id = make_tool_id("mcp", str(row.id))
        self.session.commit()
        self._ensure_governance_policies(row, sync_result)
        logger.info(
            "复用已有 MCP provider proposal=%s provider=%s package=%s sync=%s",
            proposal.id,
            row.id,
            identifier,
            sync_result,
        )
        return True

    def _create_and_sync_provider(
        self,
        proposal: ToolAcquisitionProposal,
        *,
        name: str,
        label: str,
        description: str,
        transport: str,
        url: str,
        command: str,
        args: list[str],
        source_type: str,
        source_key: str,
        source_url: str,
        remotes: list[dict] | None = None,
        catalog_row: ToolSourceCatalog | None = None,
    ) -> McpProvider:
        """创建 MCP provider → 同步工具 → 失败回滚 → 治理建档（两条安装路径共用）。

        `remotes` 仅用于「本地收录启动失败时显式降级远端」；无远端则直接失败回滚。
        """
        from app.http.module import injector
        from internal.service.mcp_service import McpService

        provider = McpProvider(
            account_id=None,
            name=name,
            label=label,
            description=description,
            transport=transport,
            url=url,
            command=command,
            args=args,
            env={},
            headers=[],
            is_public=True,
            source_type=source_type,
            source_key=source_key,
            source_url=source_url,
        )
        self.session.add(provider)
        self.session.commit()

        sync_result = injector.get(McpService).sync_mcp_tools(provider.id)
        sync_failed = str(sync_result.get("status") or "") in {"failed", "not_configured"}
        if sync_failed and transport == "stdio" and remotes:
            # 本地收录启动失败（镜像未预装/网络不可达）→ 显式降级远端，保证能力可用。
            # 这是「降级」不是「兼容分支」：原因写进日志与提案备注，运维可据此补镜像。
            remote = remotes[0]
            logger.warning(
                "本地收录同步失败，降级远端 provider=%s error=%s",
                source_key,
                (sync_result.get("error") or "")[:200],
            )
            provider.transport = str(remote.get("type") or "streamable_http")
            provider.url = str(remote.get("url") or "")
            provider.command = ""
            provider.args = []
            self.session.commit()
            sync_result = injector.get(McpService).sync_mcp_tools(provider.id)
            sync_failed = str(sync_result.get("status") or "") in {"failed", "not_configured"}
            if not sync_failed:
                proposal.review_comment = (
                    (proposal.review_comment or "") + " [本地收录失败，已降级远端]"
                )[:4000]
        if sync_failed:
            # 同步失败 = 实际不可用（常见于目录未声明但服务端要 OAuth/Key）。
            # 必须回滚已创建的 provider，否则会留下「已安装但不可用」的脏实例。
            self.session.delete(provider)
            self.session.commit()
            raise ValueError(
                "MCP 同步失败（{status}）：{error}".format(
                    status=sync_result.get("status") or "",
                    error=(sync_result.get("error") or "")[:300],
                )
            )
        # 同步过程可能 remove scoped session：合并后再回填，避免状态静默丢失
        proposal = self.session.merge(proposal)
        proposal.installed_source_type = "mcp"
        proposal.installed_provider_id = str(provider.id)
        proposal.installed_tool_id = make_tool_id("mcp", str(provider.id))
        if catalog_row is not None:
            catalog_row = self.session.merge(catalog_row)
            catalog_row.status = "installed"
            catalog_row.installed_provider_id = str(provider.id)
        self.session.commit()
        self._ensure_governance_policies(provider, sync_result)
        logger.info(
            "工具获取安装完成 proposal=%s provider=%s source=%s sync=%s",
            proposal.id,
            provider.id,
            source_type,
            sync_result,
        )
        return provider

    def _ensure_governance_policies(self, provider: McpProvider, sync_result: dict) -> None:
        """为新装工具补默认治理策略（否则运行时无策略可命中，自动审批无抓手）。"""
        from internal.model import ToolGovernancePolicy
        from internal.service.tool_inventory_service import _mcp_risk_level

        tools = (
            self.session.query(McpTool)
            .filter(McpTool.provider_id == provider.id, McpTool.enabled.is_(True))
            .all()
        )
        for tool in tools:
            tool_id = make_tool_id("mcp", str(provider.id), tool.name)
            existing = (
                self.session.query(ToolGovernancePolicy)
                .filter(ToolGovernancePolicy.tool_id == tool_id)
                .one_or_none()
            )
            if existing is not None:
                continue
            annotations = tool.annotations if isinstance(tool.annotations, dict) else {}
            self.session.add(ToolGovernancePolicy(
                tool_id=tool_id,
                tool_name=tool.name,
                source_type="mcp",
                provider_id=str(provider.id),
                risk_level=_mcp_risk_level(annotations),
                enabled=True,
                require_confirmation=bool(annotations.get("destructiveHint")),
                description="工具获取流程自动建档",
            ))
        self.session.commit()

    # ------------------------------------------------------------------ 观察期

    def finalize_observations(self, *, limit: int = 50) -> dict:
        """观察期到期：按真实调用数据转正或回滚。"""
        now = _utcnow_naive()
        rows = (
            self.session.query(ToolAcquisitionProposal)
            .filter(
                ToolAcquisitionProposal.status == STATUS_APPLIED,
                ToolAcquisitionProposal.observation_until.isnot(None),
                ToolAcquisitionProposal.observation_until <= now,
                ToolAcquisitionProposal.observation_result == "",
            )
            .limit(limit)
            .all()
        )
        promoted, rolled_back = [], []
        for proposal in rows:
            metrics = self._observation_metrics(proposal)
            if (
                metrics["call_count"] >= PROMOTE_MIN_CALLS
                and metrics["success_rate"] >= PROMOTE_MIN_SUCCESS_RATE
            ):
                proposal.observation_result = "promoted"
                promoted.append(str(proposal.id))
            else:
                proposal.observation_result = "rolled_back"
                rolled_back.append(str(proposal.id))
                self.session.commit()
                try:
                    self.rollback(proposal.id, reason=f"观察期未达标：{metrics}")
                except Exception:
                    logger.exception("观察期回滚失败 proposal=%s", proposal.id)
            self.session.commit()
        return {"promoted": promoted, "rolled_back": rolled_back, "metrics_checked": len(rows)}

    def _observation_metrics(self, proposal: ToolAcquisitionProposal) -> dict:
        from internal.service.tool_usage_service import ToolUsageService

        tool_id = proposal.installed_tool_id or ""
        if not tool_id:
            return {"call_count": 0, "success_rate": 0.0}
        service = ToolUsageService(self.session)
        stats = service.tool_summary(tool_id, days=14)
        # MCP 安装是 provider 粒度（mcp:{provider_id}），真实调用是工具粒度
        # （mcp:{provider_id}:{tool}）：精确匹配为空时改按前缀聚合。
        if (
            int(stats.get("call_count") or 0) == 0
            and tool_id.startswith("mcp:")
            and tool_id.count(":") == 1
        ):
            stats = service.summary_for_prefix(f"{tool_id}:", days=14)
        return {
            "call_count": int(stats.get("call_count") or 0),
            "success_rate": float(stats.get("success_rate") or 0.0),
        }

    def rollback(self, proposal_id, *, reason: str = "", admin_user_id=None) -> dict:
        """真回滚：禁用已安装实例/工具，并标记提案。"""
        proposal = self._get_or_raise(proposal_id)
        before = self._serialize(proposal)
        if proposal.installed_provider_id and proposal.installed_source_type == "mcp":
            provider = (
                self.session.query(McpProvider)
                .filter(McpProvider.id == UUID(str(proposal.installed_provider_id)))
                .one_or_none()
            )
            if provider is not None:
                provider.sync_status = "failed"
                provider.sync_error = f"获取提案回滚：{reason}"[:2000]
                self.session.query(McpTool).filter(
                    McpTool.provider_id == provider.id
                ).update({McpTool.enabled: False}, synchronize_session=False)
            if proposal.installed_tool_id:
                from internal.model import ToolGovernancePolicy

                self.session.query(ToolGovernancePolicy).filter(
                    ToolGovernancePolicy.tool_id.like(f"mcp:{proposal.installed_provider_id}:%")
                ).update({ToolGovernancePolicy.enabled: False}, synchronize_session=False)
        proposal.status = STATUS_ROLLED_BACK
        proposal.rolled_back_at = _utcnow_naive()
        proposal.rollback_reason = str(reason or "")[:4000]
        self.session.commit()
        self._audit("tool_acquisition.rollback", proposal, before, admin_user_id=admin_user_id)
        return self._serialize(proposal)

    # ------------------------------------------------------------------ 查询

    def list_proposals(
        self,
        *,
        current_page: int = 1,
        page_size: int = 20,
        status: str = "",
        tier: str = "",
        keyword: str = "",
    ) -> dict:
        current_page = max(int(current_page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        query = self.session.query(ToolAcquisitionProposal)
        if status:
            query = query.filter(ToolAcquisitionProposal.status == status)
        if tier:
            query = query.filter(ToolAcquisitionProposal.approval_tier == tier)
        keyword = (keyword or "").strip()
        if keyword:
            like_value = f"%{keyword}%"
            query = query.filter(
                or_(
                    ToolAcquisitionProposal.gap_key.ilike(like_value),
                    ToolAcquisitionProposal.gap_descriptor.ilike(like_value),
                )
            )
        total = query.count()
        rows = (
            query.order_by(ToolAcquisitionProposal.created_at.desc())
            .offset((current_page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "list": [self._serialize(row) for row in rows],
            "paginator": {
                "total_record": total,
                "total_page": (total + page_size - 1) // page_size if total else 0,
                "current_page": current_page,
                "page_size": page_size,
            },
        }

    def get_proposal(self, proposal_id) -> dict:
        return self._serialize(self._get_or_raise(proposal_id))

    def get_stats(self) -> dict:
        status_rows = (
            self.session.query(ToolAcquisitionProposal.status, func.count())
            .group_by(ToolAcquisitionProposal.status)
            .all()
        )
        tier_rows = (
            self.session.query(ToolAcquisitionProposal.approval_tier, func.count())
            .group_by(ToolAcquisitionProposal.approval_tier)
            .all()
        )
        return {
            "status_distribution": {str(status): int(count) for status, count in status_rows},
            "tier_distribution": {str(tier): int(count) for tier, count in tier_rows},
        }

    # ------------------------------------------------------------------ 内部

    def _get_or_raise(self, proposal_id) -> ToolAcquisitionProposal:
        row = (
            self.session.query(ToolAcquisitionProposal)
            .filter(ToolAcquisitionProposal.id == UUID(str(proposal_id)))
            .one_or_none()
        )
        if row is None:
            raise ValueError("获取提案不存在")
        return row

    def _embed(self, text: str) -> list[float]:
        try:
            from app.http.module import injector
            from internal.service.embeddings_service import EmbeddingsService

            service = injector.get(EmbeddingsService)
            vector = service.cache_backed_embeddings.embed_query(text)
            return [float(item) for item in vector]
        except Exception:
            logger.debug("语义防重向量不可用，回退字面相似度", exc_info=True)
            return []

    def _audit(self, action: str, proposal, before: dict, *, admin_user_id=None) -> None:
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(
                admin_user_id=admin_user_id,
                action=action,
                resource_type="tool_acquisition_proposal",
                resource_id=str(proposal.id),
                before_data=before,
                after_data=self._serialize(proposal),
                actor_type="agent" if admin_user_id is None else "human",
            )
        except Exception:
            logger.warning("工具获取提案审计失败 action=%s", action, exc_info=True)

    @staticmethod
    def _serialize(row: ToolAcquisitionProposal) -> dict:
        return {
            "id": str(row.id),
            "status": row.status,
            "gap_key": row.gap_key,
            "gap_descriptor": row.gap_descriptor or "",
            "evidence": row.evidence or {},
            "candidates": row.candidates or [],
            "recommended_action": row.recommended_action or "",
            "selected_candidate": row.selected_candidate or {},
            "approval_tier": row.approval_tier or "",
            "risk_level": row.risk_level or "",
            "decision_reason": row.decision_reason or "",
            "proposer_agent": row.proposer_agent or "",
            "reviewer_agent": row.reviewer_agent or "",
            "reviewed_at": _ts(row.reviewed_at),
            "review_comment": row.review_comment or "",
            "installed_source_type": row.installed_source_type or "",
            "installed_provider_id": row.installed_provider_id or "",
            "installed_tool_id": row.installed_tool_id or "",
            "applied_at": _ts(row.applied_at),
            "observation_until": _ts(row.observation_until),
            "observation_result": row.observation_result or "",
            "rolled_back_at": _ts(row.rolled_back_at),
            "rollback_reason": row.rollback_reason or "",
            "created_at": _ts(row.created_at),
        }


def _ts(value) -> int | None:
    if value is None:
        return None
    try:
        return int(value.replace(tzinfo=UTC).timestamp())
    except Exception:
        return None
