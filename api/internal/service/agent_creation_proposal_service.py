"""Agent 创建提案：写提案 / 列表 / 审批 / 自动创建发布。

产品决策（2026-10-25）：
- Agent 归平台，用户只使用；
- 指挥官只写提案，管理员审批后由系统自动创建并发布；
- 首建需审批，后续进化免审批（P1-D）。
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import AgentCreationProposal, App, TaskEpisode
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from internal.lib.helper import naive_utc_epoch

logger = logging.getLogger(__name__)

PROPOSAL_PENDING = "pending"
PROPOSAL_REJECTED = "rejected"
PROPOSAL_CREATED = "created"
PROPOSAL_FAILED = "failed"
_APPROVABLE = {PROPOSAL_PENDING, PROPOSAL_FAILED}
# 相似度达到该阈值视为「重复能力」，提案标记为建议改进既有 Agent
_DUPLICATE_THRESHOLD = 0.9


def build_capability_fingerprint(draft_config: dict[str, Any] | None) -> dict[str, Any]:
    """能力指纹：capabilities + task_types + 工具名 + prompt 摘要。

    P2 先用可解释的集合表示，不上向量（P3 可换 pgvector）。
    """
    config = draft_config or {}
    meta = config.get("agent_metadata") or {}
    capabilities = sorted(
        {
            str(item).strip().lower()
            for item in (meta.get("capabilities") or [])
            if str(item).strip()
        }
    )
    task_types = sorted(
        {
            str(item).strip().lower()
            for item in (meta.get("task_types") or [])
            if str(item).strip()
        }
    )
    tools: set[str] = set()
    for item in config.get("tools") or []:
        if not isinstance(item, dict):
            continue
        name = (item.get("tool") or {}).get("name") or item.get("name")
        if name:
            tools.add(str(name).strip().lower())
    prompt = str(config.get("preset_prompt") or "").strip()
    return {
        "capabilities": capabilities,
        "task_types": task_types,
        "tools": sorted(tools),
        "prompt_hash": hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16] if prompt else "",
    }


def capability_similarity(left: dict[str, Any], right: dict[str, Any]) -> float:
    """能力相似度：capabilities 0.6 + task_types 0.4 的集合 Jaccard。"""

    def jaccard(a, b) -> float:
        sa = {str(item).strip().lower() for item in (a or []) if str(item).strip()}
        sb = {str(item).strip().lower() for item in (b or []) if str(item).strip()}
        if not sa or not sb:
            return 0.0
        return len(sa & sb) / len(sa | sb)

    return round(
        jaccard(left.get("capabilities"), right.get("capabilities")) * 0.6
        + jaccard(left.get("task_types"), right.get("task_types")) * 0.4,
        4,
    )


@inject
@dataclass
class AgentCreationProposalService(BaseService):
    db: SQLAlchemy

    # ── 写提案 ────────────────────────────────────────────────────

    def create_proposal(
        self,
        *,
        requirement: str,
        draft_config: dict[str, Any] | None = None,
        account_id: UUID | None = None,
        proposer_agent: str = "conductor",
        capability_fingerprint: dict[str, Any] | None = None,
        similar_agents: list[dict[str, Any]] | None = None,
    ) -> AgentCreationProposal:
        text = str(requirement or "").strip()
        if not text:
            raise ValidateErrorException("提案需求说明不能为空")
        # 同一需求已有待审批提案时直接复用，避免指挥官重复刷提案
        existing = (
            self.db.session.query(AgentCreationProposal)
            .filter(
                AgentCreationProposal.status == PROPOSAL_PENDING,
                AgentCreationProposal.requirement == text,
            )
            .first()
        )
        if existing is not None:
            return existing

        draft = dict(draft_config or {})
        fingerprint = dict(capability_fingerprint or {}) or build_capability_fingerprint(draft)
        similar = list(similar_agents or []) or self.find_similar_agents(fingerprint)
        # 高度相似时不阻止提案，但明确标记「建议改进既有」，由管理员决定合并/驳回
        if similar and float(similar[0].get("similarity") or 0) >= _DUPLICATE_THRESHOLD:
            draft.setdefault("suggest_improve_existing", similar[0])

        return self.create(
            AgentCreationProposal,
            status=PROPOSAL_PENDING,
            proposer_agent=str(proposer_agent or "conductor")[:64],
            account_id=account_id,
            requirement=text[:4000],
            capability_fingerprint=fingerprint,
            similar_agents=similar,
            draft_config=draft,
        )

    def find_similar_agents(        self, fingerprint: dict[str, Any], *, limit: int = 200, top_k: int = 5
    ) -> list[dict[str, Any]]:
        """在已发布公开 Agent 中找能力相近的，供管理员判断是否重复建设。"""
        try:
            apps = (
                self.db.session.query(App)
                .filter(App.status == "published", App.is_public.is_(True))
                .order_by(App.updated_at.desc())
                .limit(max(int(limit or 200), 1))
                .all()
            )
        except Exception:
            logger.warning("相似 Agent 检索失败（提案继续）", exc_info=True)
            return []
        results: list[dict[str, Any]] = []
        for app in apps:
            meta = getattr(app, "normalized_agent_metadata", None) or {}
            other = {
                "capabilities": list(meta.get("capabilities") or []),
                "task_types": list(meta.get("task_types") or []),
            }
            similarity = capability_similarity(fingerprint, other)
            if similarity <= 0:
                continue
            results.append(
                {
                    "app_id": str(app.id),
                    "name": str(app.name or ""),
                    "similarity": similarity,
                }
            )
        return sorted(results, key=lambda item: item["similarity"], reverse=True)[: max(int(top_k), 1)]

    # ── 查询 ──────────────────────────────────────────────────────

    def list_proposals(
        self, *, status: str = "", current_page: int = 1, page_size: int = 20
    ) -> dict[str, Any]:
        page = max(int(current_page or 1), 1)
        size = max(min(int(page_size or 20), 100), 1)
        query = self.db.session.query(AgentCreationProposal)
        if status:
            query = query.filter(AgentCreationProposal.status == str(status))
        total = query.count()
        rows = (
            query.order_by(AgentCreationProposal.created_at.desc())
            .offset((page - 1) * size)
            .limit(size)
            .all()
        )
        return {
            "list": [self._serialize(item) for item in rows],
            "paginator": {
                "total_record": total,
                "current_page": page,
                "page_size": size,
                "total_page": (total + size - 1) // size,
            },
        }

    def get_proposal(self, proposal_id: UUID) -> dict[str, Any]:
        return self._serialize(self._get(proposal_id))

    # ── 审批 ──────────────────────────────────────────────────────

    def approve(
        self, proposal_id: UUID, *, admin_user_id=None, comment: str = ""
    ) -> dict[str, Any]:
        proposal = self._get(proposal_id)
        # 幂等：已创建过的提案直接返回，不再重复创建
        if proposal.created_app_id:
            return self._result(proposal, "created")
        if str(proposal.status) not in _APPROVABLE:
            raise ValidateErrorException(
                f"提案当前状态为 {proposal.status}，不可审批"
            )

        draft = dict(proposal.draft_config or {})
        now = datetime.now(UTC).replace(tzinfo=None)
        # 除显式字段外的其余可配置面（skills / mcp / agent_bindings / retrieval_config 等）
        # 一并随提案落库，避免“草稿有、创建链路丢字段”的断链。
        from internal.service.app_service import EVOLVABLE_APP_CONFIG_FIELDS

        explicit = {
            "preset_prompt",
            "model_config",
            "tools",
            "knowledge_base_ids",
            "workflows",
        }
        extra_config = {
            key: draft[key]
            for key in EVOLVABLE_APP_CONFIG_FIELDS
            if key in draft and key not in explicit
        }
        # 名称兜底：提案 draft_config 可能不带 name（模型生成的 draft 常常只有
        # preset_prompt / description）。直接落「未命名 Agent」会让这个 App 已发布
        # 进路由池却看不出是干什么的——管理端列表一排「未命名 Agent」无法分辨。
        # 退而用 requirement（用户原始诉求）截断派生，比占位符有用得多。
        raw_name = str(draft.get("name") or "").strip()
        if not raw_name:
            derived = str(proposal.requirement or "").strip().replace("\n", " ")
            raw_name = derived[:24] or "未命名 Agent"
        try:
            app = self._app_service().create_and_publish_platform_agent(
                name=raw_name[:255],
                description=str(draft.get("description") or proposal.requirement)[:1024],
                preset_prompt=str(draft.get("preset_prompt") or ""),
                model_config=draft.get("model_config") or {},
                tools=draft.get("tools") or [],
                knowledge_base_ids=draft.get("knowledge_base_ids") or [],
                workflows=draft.get("workflows") or [],
                agent_metadata=draft.get("agent_metadata") or {},
                created_by_admin=admin_user_id,
                extra_config=extra_config or None,
            )
            self.update(
                proposal,
                status=PROPOSAL_CREATED,
                created_app_id=app.id,
                reviewed_by=admin_user_id,
                review_comment=str(comment or "")[:2000],
                reviewed_at=now,
                failure_reason="",
            )
            # 审批即回填进化状态：Conductor 的签名快路径按 app_id 命中，
            # 若等下一次每日巩固才同步，管理员刚批的 App 当天不会被使用。
            try:
                from internal.model.agent_evolution_state import AgentEvolutionState

                with self.db.auto_commit():
                    self.db.session.query(AgentEvolutionState).filter(
                        AgentEvolutionState.last_proposal_id == proposal.id,
                        AgentEvolutionState.app_id.is_(None),
                    ).update(
                        {"app_id": app.id}, synchronize_session=False
                    )
            except Exception:
                logger.warning(
                    "回填进化状态失败（下次巩固会补） proposal=%s", proposal.id,
                    exc_info=True,
                )
            self._audit(
                admin_user_id=admin_user_id,
                action="agent_proposal_approve",
                proposal_id=proposal.id,
                after={"app_id": str(app.id), "status": "created"},
            )
            return self._result(proposal, "created")
        except Exception as exc:
            self.update(
                proposal,
                status=PROPOSAL_FAILED,
                reviewed_by=admin_user_id,
                review_comment=str(comment or "")[:2000],
                reviewed_at=now,
                failure_reason=str(exc)[:500],
            )
            logger.warning(
                "提案自动创建失败 proposal=%s: %s", proposal.id, exc, exc_info=True
            )
            self._release_evolution_state(proposal.id, f"提案创建失败：{exc}")
            raise

    def _release_evolution_state(self, proposal_id, reason: str) -> None:
        """释放进化状态对提案的占用，让下一轮可以重新提案。

        只处理 `app_id IS NULL` 的状态：已建 App 的状态不能被失败/驳回清掉。
        """
        try:
            from internal.model.agent_evolution_state import AgentEvolutionState

            with self.db.auto_commit():
                self.db.session.query(AgentEvolutionState).filter(
                    AgentEvolutionState.last_proposal_id == proposal_id,
                    AgentEvolutionState.app_id.is_(None),
                ).update(
                    {
                        "last_proposal_id": None,
                        "last_error": str(reason or "")[:500],
                    },
                    synchronize_session=False,
                )
        except Exception:
            logger.warning(
                "释放进化状态失败 proposal=%s", proposal_id, exc_info=True
            )

    def reject(
        self, proposal_id: UUID, *, admin_user_id=None, comment: str = ""
    ) -> dict[str, Any]:
        proposal = self._get(proposal_id)
        if str(proposal.status) != PROPOSAL_PENDING:
            raise ValidateErrorException(
                f"提案当前状态为 {proposal.status}，不可驳回"
            )
        self.update(
            proposal,
            status=PROPOSAL_REJECTED,
            reviewed_by=admin_user_id,
            review_comment=str(comment or "")[:2000],
            reviewed_at=datetime.now(UTC).replace(tzinfo=None),
        )
        self._audit(
            admin_user_id=admin_user_id,
            action="agent_proposal_reject",
            proposal_id=proposal.id,
            after={"status": "rejected"},
        )
        self._release_evolution_state(proposal.id, "提案被驳回")
        return self._result(proposal, "rejected")

    # ── 内部 ──────────────────────────────────────────────────────

    def _get(self, proposal_id: UUID) -> AgentCreationProposal:
        proposal = self.get(AgentCreationProposal, proposal_id)
        if proposal is None:
            raise NotFoundException("提案不存在")
        return proposal

    def _app_service(self):
        from app.http.app import injector
        from .app_service import AppService

        return injector.get(AppService)

    @staticmethod
    def _result(proposal: AgentCreationProposal, status: str) -> dict[str, Any]:
        return {
            "proposal_id": str(proposal.id),
            "status": status,
            "app_id": str(proposal.created_app_id) if proposal.created_app_id else "",
        }

    @staticmethod
    def _serialize(item: AgentCreationProposal) -> dict[str, Any]:
        return {
            "id": str(item.id),
            "status": str(item.status or ""),
            "proposer_agent": str(item.proposer_agent or ""),
            "account_id": str(item.account_id) if item.account_id else "",
            "requirement": str(item.requirement or ""),
            "capability_fingerprint": item.capability_fingerprint or {},
            "similar_agents": item.similar_agents or [],
            "draft_config": item.draft_config or {},
            "created_app_id": str(item.created_app_id) if item.created_app_id else "",
            "reviewed_by": str(item.reviewed_by) if item.reviewed_by else "",
            "review_comment": str(item.review_comment or ""),
            "reviewed_at": naive_utc_epoch(item.reviewed_at),
            "failure_reason": str(item.failure_reason or ""),
            "created_at": naive_utc_epoch(item.created_at),
        }

    @staticmethod
    def _audit(*, admin_user_id, action: str, proposal_id, after: dict) -> None:
        try:
            from internal.service.audit_log_service import AuditLogService

            AuditLogService().record(
                admin_user_id=admin_user_id,
                action=action,
                resource_type="agent_proposal",
                resource_id=str(proposal_id),
                after_data=after,
            )
        except Exception:
            logger.warning("提案审计写入失败（不影响审批）", exc_info=True)