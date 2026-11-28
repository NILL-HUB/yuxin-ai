"""合伙人分身服务：草稿、版本、发布、审核、市场与收益统计。

边界：
- `App` 是运行时定义，本服务通过 `AppService` 的同一发布链路生成运行时配置；
- `PersonaListing` 只承载市场/商业状态；
- 所有写操作在后端校验创作者归属与状态机，前端隐藏不算权限。
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from injector import inject
from sqlalchemy import or_

from internal.entity.app_entity import DEFAULT_APP_CONFIG, AppConfigType, AppStatus
from internal.entity.workflow_entity import WorkflowStatus
from internal.exception import (
    ForbiddenException,
    NotFoundException,
    ValidateErrorException,
)
from internal.model import (
    Account,
    App,
    AppConfigVersion,
    KnowledgeBase,
    PersonaCall,
    PersonaListing,
    PersonaReview,
    PersonaVersion,
    SkillPackage,
    Workflow,
)
from internal.service.app_config_service import AppConfigService
from internal.service.app_service import AppService
from internal.service.base_service import BaseService
from internal.service.global_control_config_service import GlobalControlConfigService
from internal.service.persona_capability_service import PersonaCapabilityService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

DEFAULT_PERSONA_CONFIG: dict[str, Any] = {
    "enabled": True,
    "auto_publish_safe": True,
    "platform_fee_percent": 20,
    "min_price_credits": 1,
    "max_price_credits": 50,
    "cold_start_calls": 10,
    "max_calls_per_day": 100,
}

_STATUS_DRAFT = "draft"
_STATUS_PENDING = "pending_review"
_STATUS_PUBLISHED = "published"
_STATUS_REJECTED = "rejected"
_STATUS_OFFLINE = "offline"
_VERSION_STATUSES_EDITABLE = {_STATUS_DRAFT, _STATUS_REJECTED}

_METHOD_LIST_FIELDS = ("scenarios", "not_scenarios", "steps", "rules")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _timestamp(value: datetime | None) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return int(value.replace(tzinfo=UTC).timestamp())
    return int(value.timestamp())


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        # 表单可能以换行/中英文逗号提交
        normalized = value.replace("，", ",").replace("\r", "\n")
        parts: list[str] = []
        for line in normalized.split("\n"):
            parts.extend(part.strip() for part in line.split(",") if part.strip())
        return parts
    return []


def _normalize_methodology(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    flow: list[dict[str, str]] = []
    for item in data.get("flow") or []:
        if not isinstance(item, dict):
            continue
        step = str(item.get("step") or item.get("instruction") or "").strip()
        if not step:
            continue
        flow.append(
            {
                "step": step,
                "capability": str(item.get("capability") or "").strip(),
                "output": str(item.get("output") or "").strip(),
            }
        )
    examples: list[dict[str, str]] = []
    for item in data.get("examples") or []:
        if not isinstance(item, dict):
            continue
        input_text = str(item.get("input") or "").strip()
        output_text = str(item.get("output") or "").strip()
        if input_text or output_text:
            examples.append({"input": input_text, "output": output_text})
    methodology: dict[str, Any] = {
        "goal": str(data.get("goal") or "").strip(),
        "inputs": str(data.get("inputs") or "").strip(),
        "outputs": str(data.get("outputs") or "").strip(),
        "prompt_append": str(data.get("prompt_append") or "").strip(),
        "flow": flow,
        "examples": examples,
    }
    for field in _METHOD_LIST_FIELDS:
        methodology[field] = _as_list(data.get(field))
    return methodology


@inject
@dataclass
class PersonaService(BaseService):
    db: SQLAlchemy
    app_service: AppService
    app_config_service: AppConfigService
    capability_service: PersonaCapabilityService

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def get_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_PERSONA_CONFIG)
        try:
            remote = GlobalControlConfigService(self.db.session).get_config("persona")
            for key, default in DEFAULT_PERSONA_CONFIG.items():
                if key in remote:
                    cfg[key] = remote[key]
        except Exception:
            logger.warning("读取分身配置失败，使用默认值", exc_info=True)
        return cfg

    def _price_range(self) -> tuple[int, int]:
        cfg = self.get_config()
        low = max(0, int(cfg.get("min_price_credits", 1) or 0))
        high = max(low, int(cfg.get("max_price_credits", 50) or low))
        return low, high

    # ------------------------------------------------------------------
    # 查询与权限
    # ------------------------------------------------------------------
    def _get_listing(self, listing_id: UUID | str) -> PersonaListing:
        try:
            normalized = UUID(str(listing_id))
        except (ValueError, TypeError):
            raise NotFoundException("分身不存在")
        listing = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.id == normalized)
            .one_or_none()
        )
        if listing is None:
            raise NotFoundException("分身不存在")
        return listing

    @staticmethod
    def _ensure_owner(listing: PersonaListing, account: Account) -> None:
        if str(listing.creator_account_id) != str(account.id):
            raise ForbiddenException("无权限操作该分身")

    def _get_creator(self, listing: PersonaListing) -> Account:
        account = self.db.session.query(Account).get(listing.creator_account_id)
        if account is None:
            raise NotFoundException("分身创建者不存在")
        return account

    def _latest_version(self, listing: PersonaListing) -> PersonaVersion | None:
        return (
            self.db.session.query(PersonaVersion)
            .filter(PersonaVersion.listing_id == listing.id)
            .order_by(PersonaVersion.version.desc())
            .first()
        )

    def _published_version(self, listing: PersonaListing) -> PersonaVersion | None:
        return (
            self.db.session.query(PersonaVersion)
            .filter(
                PersonaVersion.listing_id == listing.id,
                PersonaVersion.status == _STATUS_PUBLISHED,
            )
            .order_by(PersonaVersion.version.desc())
            .first()
        )

    def _effective_version(self, listing: PersonaListing) -> PersonaVersion | None:
        """创作者视角应看到的版本：可编辑草稿/待审优先，否则当前线上版本。"""
        latest = self._latest_version(listing)
        if latest is None:
            return None
        if latest.status in _VERSION_STATUSES_EDITABLE or latest.status == _STATUS_PENDING:
            return latest
        if latest.status == "superseded":
            return self._published_version(listing)
        return latest

    def _editable_version(self, listing: PersonaListing) -> PersonaVersion:
        latest = self._latest_version(listing)
        if latest is not None and latest.status in _VERSION_STATUSES_EDITABLE:
            if latest.status == _STATUS_REJECTED:
                latest.status = _STATUS_DRAFT
                self.db.session.commit()
            return latest
        if latest is not None and latest.status == _STATUS_PENDING:
            raise ValidateErrorException("分身正在审核中，暂不能修改")
        base = self._published_version(listing)
        version_number = (latest.version + 1) if latest is not None else 1
        draft = self._draft_config_version(listing)
        draft_skill_ids = [
            str(item.get("skill_id") or "")
            for item in (getattr(draft, "skills", []) or [])
            if isinstance(item, dict)
        ]
        # 新草稿必须继承上一发布版本的全部用户可见状态；
        # 只复制方法论会造成「编辑一下价格，知识库/技能/开场白被清空」。
        version = PersonaVersion(
            listing_id=listing.id,
            version=version_number,
            name=(base.name if base else listing.app.name),
            description=(base.description if base else (listing.app.description or "")),
            icon=(base.icon if base else (listing.app.icon or "")),
            methodology=copy.deepcopy((base.methodology if base else {}) or {}),
            capabilities=copy.deepcopy((base.capabilities if base else []) or []),
            skills=copy.deepcopy((list(base.skills or []) if base else draft_skill_ids)),
            workflows=copy.deepcopy(
                (list(base.workflows or []) if base else list(getattr(draft, "workflows", []) or []))
            ),
            knowledge_base_ids=copy.deepcopy(
                (
                    list(base.knowledge_base_ids or [])
                    if base
                    else list(getattr(draft, "knowledge_base_ids", []) or [])
                )
            ),
            opening_statement=(
                str(base.opening_statement or "")
                if base
                else str(getattr(draft, "opening_statement", "") or "")
            ),
            opening_questions=copy.deepcopy(
                (
                    list(base.opening_questions or [])
                    if base
                    else list(getattr(draft, "opening_questions", []) or [])
                )
            ),
            price_credits=int((base.price_credits if base else listing.price_credits) or 0),
            status=_STATUS_DRAFT,
        )
        self.db.session.add(version)
        self.db.session.commit()
        return version

    # ------------------------------------------------------------------
    # 创建 / 更新
    # ------------------------------------------------------------------
    def create_draft(self, account: Account, payload: dict[str, Any]) -> PersonaListing:
        cfg = self.get_config()
        if not bool(cfg.get("enabled", True)):
            raise ValidateErrorException("分身功能暂未开放")

        name = str(payload.get("name") or "").strip()
        description = str(payload.get("description") or "").strip()
        if not name:
            raise ValidateErrorException("请填写分身名称")
        if len(name) > 50:
            raise ValidateErrorException("分身名称不能超过 50 个字符")
        if len(description) > 1024:
            raise ValidateErrorException("分身简介不能超过 1024 个字符")

        methodology = _normalize_methodology(payload.get("methodology"))
        if not methodology.get("goal"):
            methodology["goal"] = description or name
        capability_keys = _as_list(payload.get("capability_keys"))
        snapshots = self.capability_service.resolve_for_draft(capability_keys)
        tools = self.capability_service.merge_tools(snapshots)
        knowledge_base_ids = self._validate_knowledge_bases(
            _as_list(payload.get("knowledge_base_ids")), account
        )
        skill_ids = self._validate_skills(_as_list(payload.get("skill_ids")), account)
        workflow_ids = self._validate_workflows(_as_list(payload.get("workflow_ids")))
        price = self._validate_price(payload.get("price_credits"))
        opening_statement = str(payload.get("opening_statement") or "").strip()
        opening_questions = _as_list(payload.get("opening_questions"))

        with self.db.auto_commit():
            app = App(
                account_id=account.id,
                name=name,
                icon=str(payload.get("icon") or ""),
                description=description,
                status=AppStatus.DRAFT.value,
            )
            self.db.session.add(app)
            self.db.session.flush()

            draft = AppConfigVersion(
                app_id=app.id,
                version=0,
                config_type=AppConfigType.DRAFT.value,
                **self._build_app_config(
                    name=name,
                    description=description,
                    methodology=methodology,
                    snapshots=snapshots,
                    tools=tools,
                    knowledge_base_ids=knowledge_base_ids,
                    skill_ids=skill_ids,
                    workflow_ids=workflow_ids,
                    opening_statement=opening_statement,
                    opening_questions=opening_questions,
                ),
            )
            self.db.session.add(draft)
            self.db.session.flush()
            app.draft_app_config_id = draft.id

            listing = PersonaListing(
                app_id=app.id,
                creator_account_id=account.id,
                status=_STATUS_DRAFT,
                visibility="cold",
                price_credits=price,
                quality_score=70.0,
                current_version=0,
            )
            self.db.session.add(listing)
            self.db.session.flush()

            version = PersonaVersion(
                listing_id=listing.id,
                version=1,
                name=name,
                description=description,
                icon=str(payload.get("icon") or ""),
                methodology=methodology,
                capabilities=snapshots,
                skills=skill_ids,
                workflows=workflow_ids,
                knowledge_base_ids=knowledge_base_ids,
                opening_statement=opening_statement,
                opening_questions=opening_questions,
                price_credits=price,
                status=_STATUS_DRAFT,
            )
            self.db.session.add(version)

        return listing

    def update_draft(
        self, listing_id: UUID | str, account: Account, payload: dict[str, Any]
    ) -> PersonaListing:
        listing = self._get_listing(listing_id)
        self._ensure_owner(listing, account)
        version = self._editable_version(listing)

        # 名称/简介/图标：草稿版本持有待发布值；已发布分身只写快照，
        # 等审核通过发布时才真正改变市场可见信息（防止绕过审核改名字）。
        name = str(version.name or "").strip()
        if "name" in payload:
            name = str(payload.get("name") or "").strip()
            if not name:
                raise ValidateErrorException("请填写分身名称")
            if len(name) > 50:
                raise ValidateErrorException("分身名称不能超过 50 个字符")
        description = str(version.description or "").strip()
        if "description" in payload:
            description = str(payload.get("description") or "").strip()
            if len(description) > 1024:
                raise ValidateErrorException("分身简介不能超过 1024 个字符")
        icon = str(version.icon or "")
        if "icon" in payload:
            icon = str(payload.get("icon") or "")
        if int(listing.current_version or 0) == 0:
            # 从未发布过的草稿：列表只读 App 元数据，这里同步一份保证可见。
            listing.app.name = name
            listing.app.description = description
            listing.app.icon = icon

        methodology = _normalize_methodology(
            payload.get("methodology") if "methodology" in payload else version.methodology
        )
        if not methodology.get("goal"):
            methodology["goal"] = description or name
        capability_keys = (
            _as_list(payload.get("capability_keys"))
            if "capability_keys" in payload
            else [str(item.get("key") or "") for item in (version.capabilities or [])]
        )
        snapshots = self.capability_service.resolve_for_draft(capability_keys)
        tools = self.capability_service.merge_tools(snapshots)
        knowledge_base_ids = self._validate_knowledge_bases(
            _as_list(payload.get("knowledge_base_ids"))
            if "knowledge_base_ids" in payload
            else [str(item or "") for item in (version.knowledge_base_ids or [])],
            account,
        )
        skill_ids = self._validate_skills(
            _as_list(payload.get("skill_ids"))
            if "skill_ids" in payload
            else [str(item or "") for item in (version.skills or [])],
            account,
        )
        workflow_ids = self._validate_workflows(
            _as_list(payload.get("workflow_ids"))
            if "workflow_ids" in payload
            else [str(item or "") for item in (version.workflows or [])]
        )
        price = self._validate_price(
            payload.get("price_credits")
            if "price_credits" in payload
            else version.price_credits
        )
        opening_statement = str(
            payload.get("opening_statement")
            if "opening_statement" in payload
            else (version.opening_statement or "")
        ).strip()
        opening_questions = (
            _as_list(payload.get("opening_questions"))
            if "opening_questions" in payload
            else list(version.opening_questions or [])
        )

        version.name = name
        version.description = description
        version.icon = icon
        version.methodology = methodology
        version.capabilities = snapshots
        version.skills = skill_ids
        version.workflows = workflow_ids
        version.knowledge_base_ids = knowledge_base_ids
        version.opening_statement = opening_statement
        version.opening_questions = opening_questions
        version.price_credits = price
        version.status = _STATUS_DRAFT
        listing.price_credits = price

        draft = self._draft_config_version(listing)
        config = self._build_app_config(
            name=name,
            description=description,
            methodology=methodology,
            snapshots=snapshots,
            tools=tools,
            knowledge_base_ids=knowledge_base_ids,
            skill_ids=skill_ids,
            workflow_ids=workflow_ids,
            opening_statement=opening_statement,
            opening_questions=opening_questions,
        )
        for field, value in config.items():
            if hasattr(draft, field):
                setattr(draft, field, value)
        self.db.session.commit()
        return listing

    # ------------------------------------------------------------------
    # 提交 / 审核 / 发布
    # ------------------------------------------------------------------
    def submit(self, listing_id: UUID | str, account: Account) -> dict[str, Any]:
        listing = self._get_listing(listing_id)
        self._ensure_owner(listing, account)
        version = self._latest_version(listing)
        if version is None or version.status not in _VERSION_STATUSES_EDITABLE:
            raise ValidateErrorException("当前版本不可提交审核")

        reasons = self._validate_publish_ready(listing, version)
        if reasons:
            raise ValidateErrorException("；".join(reasons))

        self._revalidate_capabilities(version)
        self._validate_skills(
            [str(item or "") for item in (version.skills or [])], account
        )
        risk_levels = {
            str(item.get("risk_level") or "safe") for item in (version.capabilities or [])
        }
        if getattr(version, "workflows", None):
            # 工作流是可执行的多步资产，默认需要人工确认（即使能力包都是 safe）
            risk_levels.add("medium")
        cfg = self.get_config()
        auto_publish = bool(cfg.get("auto_publish_safe", True)) and risk_levels.issubset({"safe"})

        if auto_publish:
            listing = self._publish_version(listing, version, account)
            self._record_review(listing, version, stage="auto", decision="approved", reasons=["自动审核通过"])
            return {"status": listing.status, "auto_published": True}

        version.status = _STATUS_PENDING
        listing.status = _STATUS_PENDING
        listing.review_note = ""
        self.db.session.commit()
        self._record_review(listing, version, stage="auto", decision="pending", reasons=["需要人工审核"])
        return {"status": listing.status, "auto_published": False}

    def review(
        self,
        listing_id: UUID | str,
        *,
        decision: str,
        note: str = "",
        admin_id: UUID | str | None = None,
    ) -> PersonaListing:
        listing = self._get_listing(listing_id)
        version = self._latest_version(listing)
        if version is None or version.status != _STATUS_PENDING:
            raise ValidateErrorException("该分身没有待审核版本")
        normalized = str(decision or "").strip().lower()
        if normalized not in {"approve", "reject"}:
            raise ValidateErrorException("审核决定只能是 approve 或 reject")

        if normalized == "approve":
            self._revalidate_capabilities(version)
            listing = self._publish_version(listing, version, self._get_creator(listing))
            self._record_review(
                listing,
                version,
                stage="human",
                decision="approved",
                reasons=[note] if note else [],
                admin_id=admin_id,
            )
            return listing

        version.status = _STATUS_REJECTED
        published = self._published_version(listing)
        listing.status = _STATUS_PUBLISHED if published is not None else _STATUS_REJECTED
        listing.review_note = note or "审核未通过"
        self.db.session.commit()
        self._record_review(
            listing,
            version,
            stage="human",
            decision="rejected",
            reasons=[note] if note else [],
            admin_id=admin_id,
        )
        return listing

    def offline(
        self,
        listing_id: UUID | str,
        account: Account | None = None,
        *,
        admin: bool = False,
        note: str = "",
    ) -> PersonaListing:
        listing = self._get_listing(listing_id)
        if not admin:
            if account is None:
                raise ForbiddenException("无权限操作该分身")
            self._ensure_owner(listing, account)
        listing.status = _STATUS_OFFLINE
        listing.review_note = note or listing.review_note
        app = listing.app
        app.is_public = False
        app.is_routable = False
        self.db.session.commit()
        self._sync_registry(app.id)
        return listing

    def _publish_version(
        self, listing: PersonaListing, version: PersonaVersion, account: Account
    ) -> PersonaListing:
        listing_id = listing.id
        version_id = version.id
        app = listing.app
        # 版本说明由发布时自动对比上一线上版本生成，避免版本列表只有编号没有信息。
        base = self._published_version(listing)
        version.changelog = self._describe_changes(base, version)
        # 发布时才把待发布版本的元数据落到 App：编辑已发布分身不会提前改市场卡片，
        # 也避免未审核的新名称/简介直接对外可见。
        app.name = version.name
        app.description = version.description
        app.icon = version.icon
        # 分身是「内部广场可调用、但商店不可 fork」：通过 is_public 进入路由索引，
        # 在 PublicAppService 的商店列表/fork 处按 persona_listing 排除。
        app.is_public = True
        app.is_routable = True
        self.db.session.commit()

        published_app = self.app_service.publish_draft_app_config(
            app.id, account, share_to_square=False
        )
        app_config_version = (
            self.db.session.query(AppConfigVersion)
            .filter(
                AppConfigVersion.app_id == published_app.id,
                AppConfigVersion.config_type == AppConfigType.PUBLISHED.value,
            )
            .order_by(AppConfigVersion.version.desc())
            .first()
        )

        # publish 链路的 auto_commit 会 remove scoped session，之前的 ORM 对象已游离；
        # 必须按 id 重新加载后再写市场状态，否则更新不会落库（表现为“提交成功但仍是草稿”）。
        listing = self.db.session.query(PersonaListing).get(listing_id)
        version = self.db.session.query(PersonaVersion).get(version_id)
        if listing is None or version is None:
            raise NotFoundException("分身版本不存在")

        # 旧发布版本标记为 superseded，保证同一时间只有一个线上版本
        self.db.session.query(PersonaVersion).filter(
            PersonaVersion.listing_id == listing.id,
            PersonaVersion.status == _STATUS_PUBLISHED,
            PersonaVersion.id != version.id,
        ).update({PersonaVersion.status: "superseded"}, synchronize_session=False)

        first_publish = listing.current_version == 0
        version.status = _STATUS_PUBLISHED
        version.published_at = _now()
        version.app_config_version_id = (
            app_config_version.id if app_config_version is not None else None
        )
        listing.current_version = version.version
        listing.status = _STATUS_PUBLISHED
        listing.price_credits = int(version.price_credits or 0)
        listing.review_note = ""
        if first_publish:
            listing.visibility = "cold"
            listing.published_at = _now()
        self.db.session.commit()
        return listing

    def _record_review(
        self,
        listing: PersonaListing,
        version: PersonaVersion,
        *,
        stage: str,
        decision: str,
        reasons: list[str],
        admin_id: UUID | str | None = None,
    ) -> None:
        review = PersonaReview(
            listing_id=listing.id,
            version_id=version.id,
            stage=stage,
            decision=decision,
            reasons=[str(item) for item in (reasons or []) if str(item).strip()],
            reviewer_admin_id=UUID(str(admin_id)) if admin_id else None,
        )
        self.db.session.add(review)
        self.db.session.commit()

    @staticmethod
    def _describe_changes(
        base: PersonaVersion | None, version: PersonaVersion
    ) -> str:
        """自动生成版本说明：只描述用户能理解的变化，不记录内部 id。"""
        if base is None:
            return "首次发布"
        changes: list[str] = []
        if (
            base.name,
            base.description,
            base.icon,
        ) != (
            version.name,
            version.description,
            version.icon,
        ):
            changes.append("更新名称/简介")
        if (base.methodology or {}) != (version.methodology or {}):
            changes.append("更新方法论")
        base_caps = [str(item.get("key") or "") for item in (base.capabilities or [])]
        caps = [str(item.get("key") or "") for item in (version.capabilities or [])]
        if base_caps != caps:
            changes.append("更新能力包")
        if list(base.skills or []) != list(version.skills or []):
            changes.append("更新 Skills")
        if list(base.workflows or []) != list(version.workflows or []):
            changes.append("更新工作流")
        if list(base.knowledge_base_ids or []) != list(version.knowledge_base_ids or []):
            changes.append("更新知识库")
        if (
            base.opening_statement,
            list(base.opening_questions or []),
        ) != (
            version.opening_statement,
            list(version.opening_questions or []),
        ):
            changes.append("更新开场白")
        if int(base.price_credits or 0) != int(version.price_credits or 0):
            changes.append(
                f"价格 {int(base.price_credits or 0)}→{int(version.price_credits or 0)} 算力"
            )
        return "；".join(changes) or "配置无变化"

    # ------------------------------------------------------------------
    # 校验与配置构建
    # ------------------------------------------------------------------
    def _validate_price(self, raw: Any) -> int:
        low, high = self._price_range()
        try:
            price = int(raw if raw is not None else low)
        except (TypeError, ValueError):
            raise ValidateErrorException("价格必须是整数")
        if price < low or price > high:
            raise ValidateErrorException(f"价格需在 {low}-{high} 算力/次之间")
        return price

    def _validate_knowledge_bases(self, ids: list[str], account: Account) -> list[str]:
        if not ids:
            return []
        normalized: list[UUID] = []
        for item in ids:
            try:
                normalized.append(UUID(str(item)))
            except (ValueError, TypeError):
                raise ValidateErrorException("知识库 id 非法")
        rows = (
            self.db.session.query(KnowledgeBase)
            .filter(KnowledgeBase.id.in_(normalized))
            .all()
        )
        owned = {str(row.id) for row in rows if str(row.owner_account_id) == str(account.id)}
        missing = [str(item) for item in normalized if str(item) not in owned]
        if missing:
            raise ValidateErrorException("只能绑定自己的知识库")
        return [str(item) for item in normalized]

    def _validate_workflows(self, ids: list[str]) -> list[str]:
        if not ids:
            return []
        normalized: list[UUID] = []
        for item in ids:
            try:
                normalized.append(UUID(str(item)))
            except (ValueError, TypeError):
                raise ValidateErrorException("工作流 id 非法")
        rows = (
            self.db.session.query(Workflow)
            .filter(
                Workflow.id.in_(normalized),
                Workflow.status == WorkflowStatus.PUBLISHED.value,
            )
            .all()
        )
        allowed = {str(row.id) for row in rows}
        missing = [str(item) for item in normalized if str(item) not in allowed]
        if missing:
            raise ValidateErrorException("只能绑定已发布的工作流")
        return [str(item) for item in normalized]

    def list_workflows(self) -> list[dict[str, Any]]:
        rows = (
            self.db.session.query(Workflow)
            .filter(Workflow.status == WorkflowStatus.PUBLISHED.value)
            .order_by(Workflow.updated_at.desc())
            .limit(100)
            .all()
        )
        return [
            {
                "id": str(row.id),
                "name": row.name,
                "description": row.description or "",
                "icon": row.icon or "",
            }
            for row in rows
        ]

    def _validate_skills(self, ids: list[str], account: Account) -> list[str]:
        if not ids:
            return []
        normalized: list[UUID] = []
        for item in ids:
            try:
                normalized.append(UUID(str(item)))
            except (ValueError, TypeError):
                raise ValidateErrorException("技能 id 非法")
        rows = (
            self.db.session.query(SkillPackage)
            .filter(SkillPackage.id.in_(normalized))
            .all()
        )
        allowed = {
            str(row.id)
            for row in rows
            if bool(row.enabled)
            and (
                row.owner_account_id is None
                or str(row.owner_account_id) == str(account.id)
            )
        }
        missing = [str(item) for item in normalized if str(item) not in allowed]
        if missing:
            raise ValidateErrorException("只能绑定自己的技能或平台技能")
        return [str(item) for item in normalized]

    def _validate_publish_ready(self, listing: PersonaListing, version: PersonaVersion) -> list[str]:
        reasons: list[str] = []
        methodology = _normalize_methodology(version.methodology)
        if not str(version.name or "").strip():
            reasons.append("请填写分身名称")
        if not methodology.get("goal"):
            reasons.append("请填写分身目标")
        if not methodology.get("scenarios"):
            reasons.append("请至少填写一个适用场景")
        if not methodology.get("not_scenarios"):
            reasons.append("请至少填写一个不适用场景")
        if not methodology.get("steps") and not methodology.get("flow"):
            reasons.append("请至少填写一个处理步骤")
        low, high = self._price_range()
        if int(version.price_credits or 0) < low or int(version.price_credits or 0) > high:
            reasons.append(f"价格需在 {low}-{high} 算力/次之间")
        return reasons

    def _revalidate_capabilities(self, version: PersonaVersion) -> None:
        keys = [str(item.get("key") or "") for item in (version.capabilities or [])]
        snapshots = self.capability_service.resolve_for_draft(keys)
        # 目录可能被管理员改过：以当前目录为准刷新快照与草稿工具
        version.capabilities = snapshots
        listing = self._get_listing(version.listing_id)
        draft = self._draft_config_version(listing)
        draft.tools = self.capability_service.merge_tools(snapshots)
        self.db.session.commit()

    def _draft_config_version(self, listing: PersonaListing) -> AppConfigVersion:
        draft = (
            self.db.session.query(AppConfigVersion)
            .filter(
                AppConfigVersion.app_id == listing.app_id,
                AppConfigVersion.config_type == AppConfigType.DRAFT.value,
            )
            .order_by(AppConfigVersion.version.asc())
            .first()
        )
        if draft is None:
            draft = AppConfigVersion(
                app_id=listing.app_id,
                version=0,
                config_type=AppConfigType.DRAFT.value,
                **copy.deepcopy(DEFAULT_APP_CONFIG),
            )
            self.db.session.add(draft)
            self.db.session.commit()
            listing.app.draft_app_config_id = draft.id
            self.db.session.commit()
        return draft

    @staticmethod
    def _copy_config_into_draft(
        snapshot: AppConfigVersion, draft: AppConfigVersion
    ) -> None:
        """把发布快照逐列回写到草稿配置（回滚后的编辑基线）。"""
        skip = {"id", "app_id", "version", "config_type", "created_at", "updated_at"}
        for column in AppConfigVersion.__table__.columns:
            if column.name in skip:
                continue
            setattr(draft, column.name, copy.deepcopy(getattr(snapshot, column.name)))

    def _build_app_config(
        self,
        *,
        name: str,
        description: str,
        methodology: dict[str, Any],
        snapshots: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        knowledge_base_ids: list[str],
        skill_ids: list[str],
        workflow_ids: list[str],
        opening_statement: str,
        opening_questions: list[str],
    ) -> dict[str, Any]:
        config = copy.deepcopy(DEFAULT_APP_CONFIG)
        config.update(
            {
                "preset_prompt": self._render_preset_prompt(
                    name=name,
                    description=description,
                    methodology=methodology,
                    snapshots=snapshots,
                ),
                "tools": tools,
                "knowledge_base_ids": knowledge_base_ids,
                "skills": [{"skill_id": skill_id} for skill_id in (skill_ids or [])],
                "workflows": list(workflow_ids or []),
                # 分身按创作者身份运行：长期记忆在运行时由 PersonaRuntimeService 注入
                "long_term_memory": {"enable": True},
                "opening_statement": opening_statement or description or f"你好，我是{name}。",
                "opening_questions": opening_questions,
            }
        )
        return config

    @staticmethod
    def _render_preset_prompt(
        *,
        name: str,
        description: str,
        methodology: dict[str, Any],
        snapshots: list[dict[str, Any]],
    ) -> str:
        lines = [
            f"你是「{name}」，一位由合伙人沉淀出来的分身。",
            f"【定位】{description or methodology.get('goal') or name}",
        ]
        if methodology.get("goal"):
            lines.append(f"【目标】{methodology['goal']}")
        if methodology.get("scenarios"):
            lines.append("【适用场景】" + "；".join(methodology["scenarios"]))
        if methodology.get("not_scenarios"):
            lines.append(
                "【不适用场景】"
                + "；".join(methodology["not_scenarios"])
                + "。遇到这些场景要明确说明不适用，并建议用户改用通用助手或转人工。"
            )
        flow = list(methodology.get("flow") or [])
        if flow:
            lines.append("【处理步骤（编排）】")
            for index, item in enumerate(flow):
                capability = str(item.get("capability") or "").strip()
                suffix = f"（能力：{capability}）" if capability else ""
                lines.append(f"{index + 1}. {item.get('step', '')}{suffix}")
        elif methodology.get("steps"):
            lines.append("【处理步骤】")
            lines.extend(f"{index + 1}. {step}" for index, step in enumerate(methodology["steps"]))
        if methodology.get("rules"):
            lines.append("【判断规则】")
            lines.extend(f"- {rule}" for rule in methodology["rules"])
        if methodology.get("inputs"):
            lines.append(f"【输入要求】{methodology['inputs']}")
        if methodology.get("outputs"):
            lines.append(f"【输出要求】{methodology['outputs']}")
        if methodology.get("examples"):
            lines.append("【示例】")
            for item in methodology["examples"]:
                lines.append(f"输入：{item.get('input', '')}\n输出：{item.get('output', '')}")
        if snapshots:
            lines.append("【可用能力】" + "、".join(item.get("name", "") for item in snapshots))
        if methodology.get("prompt_append"):
            lines.append("【补充指令】" + str(methodology["prompt_append"]))
        lines.append("不要编造事实；信息不足时先提问；超出能力边界时明确拒绝并给出下一步建议。")
        return "\n".join(line for line in lines if str(line).strip())

    # ------------------------------------------------------------------
    # 技能来源
    # ------------------------------------------------------------------
    def list_my_skills(self, account: Account, limit: int = 20) -> list[dict[str, Any]]:
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.skill_emergence import SkillEmergence

            owner_key = MemoryOwnerKey.for_user(account.id).to_key()
            skills = SkillEmergence().list_owner_skills(owner_key, limit=max(1, min(limit, 50)))
        except Exception:
            logger.warning("读取涌现技能失败", exc_info=True)
            return []
        capabilities = self.capability_service.list_for_user()
        return [self._serialize_skill(skill, capabilities) for skill in skills]

    def create_from_skill(self, account: Account, skill_id: str) -> PersonaListing:
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.skill_emergence import SkillEmergence

            owner_key = MemoryOwnerKey.for_user(account.id).to_key()
            skills = SkillEmergence().list_owner_skills(owner_key, limit=50)
        except Exception:
            raise NotFoundException("技能不存在")
        skill = next((item for item in skills if str(item.skill_id) == str(skill_id)), None)
        if skill is None:
            raise NotFoundException("技能不存在或未成熟")
        capabilities = self.capability_service.list_for_user()
        matched_keys = self._match_skill_capabilities(skill, capabilities)
        steps = [
            line.strip(" -·\t")
            for line in str(skill.template or "").splitlines()
            if line.strip()
        ][:10]
        payload = {
            "name": str(skill.name or "未命名分身")[:50],
            "description": str(skill.description or ""),
            "methodology": {
                "goal": str(skill.description or skill.name or ""),
                "scenarios": [str(skill.description)] if skill.description else [],
                "not_scenarios": [],
                "steps": steps or ["理解用户需求", "按你的经验给出可执行方案"],
                "rules": ["不编造事实；不确定时先提问", "超出能力边界时明确说明并建议转人工"],
                "inputs": "",
                "outputs": "",
                "examples": [],
            },
            "capability_keys": matched_keys,
            "knowledge_base_ids": [],
            "price_credits": self._price_range()[0],
        }
        return self.create_draft(account, payload)

    @staticmethod
    def _serialize_skill(skill: Any, capabilities: list[Any]) -> dict[str, Any]:
        matched = PersonaService._match_skill_capabilities(skill, capabilities)
        return {
            "skill_id": str(getattr(skill, "skill_id", "") or ""),
            "name": str(getattr(skill, "name", "") or ""),
            "description": str(getattr(skill, "description", "") or ""),
            "maturity": float(getattr(skill, "maturity", 0.0) or 0.0),
            "use_count": int(getattr(skill, "use_count", 0) or 0),
            "required_tools": list(getattr(skill, "required_tools", []) or []),
            "suggested_capability_keys": matched,
        }

    @staticmethod
    def _match_skill_capabilities(skill: Any, capabilities: list[Any]) -> list[str]:
        required = {str(item).strip() for item in (getattr(skill, "required_tools", []) or [])}
        if not required:
            return []
        matched: list[str] = []
        for capability in capabilities:
            tool_names = {
                str(tool.get("tool_id") or "")
                for tool in (capability.tools or [])
                if isinstance(tool, dict)
            }
            if tool_names & required:
                matched.append(str(capability.key))
        return matched

    def create_listing_for_app(self, app: App, account: Account) -> PersonaListing:
        """把已由 auto_create_app 生成的应用登记为分身草稿（小钰创建入口）。

        App 的提示词/图标/开场白由既有 AI 生成链路产出，本方法只补市场状态，
        避免再造一套应用创建逻辑。
        """
        if str(app.account_id) != str(account.id):
            raise ForbiddenException("无权限操作该应用")
        existing = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.app_id == app.id)
            .one_or_none()
        )
        if existing is not None:
            return existing
        methodology = {
            "goal": str(app.description or app.name or ""),
            "scenarios": [str(app.description)] if app.description else [],
            "not_scenarios": ["超出能力范围或需要人工判断的事项"],
            "steps": ["理解用户需求", "按你的经验给出可执行方案"],
            "rules": ["不编造事实；不确定时先提问", "超出能力边界时明确说明并建议转人工"],
            "inputs": "",
            "outputs": "",
            "examples": [],
        }
        price = self._price_range()[0]
        draft = (
            self.db.session.query(AppConfigVersion)
            .filter(
                AppConfigVersion.app_id == app.id,
                AppConfigVersion.config_type == AppConfigType.DRAFT.value,
            )
            .order_by(AppConfigVersion.version.asc())
            .first()
        )
        skill_ids = [
            str(item.get("skill_id") or "")
            for item in (getattr(draft, "skills", []) or [])
            if isinstance(item, dict)
        ]
        listing = PersonaListing(
            app_id=app.id,
            creator_account_id=account.id,
            status=_STATUS_DRAFT,
            visibility="cold",
            price_credits=price,
            quality_score=70.0,
            current_version=0,
        )
        self.db.session.add(listing)
        self.db.session.flush()
        self.db.session.add(
            PersonaVersion(
                listing_id=listing.id,
                version=1,
                name=app.name,
                description=app.description or "",
                icon=app.icon or "",
                methodology=methodology,
                capabilities=[],
                skills=skill_ids,
                knowledge_base_ids=list(getattr(draft, "knowledge_base_ids", []) or []),
                opening_statement=str(getattr(draft, "opening_statement", "") or ""),
                opening_questions=list(getattr(draft, "opening_questions", []) or []),
                price_credits=price,
                status=_STATUS_DRAFT,
            )
        )
        self.db.session.commit()
        return listing

    # ------------------------------------------------------------------
    # 序列化
    # ------------------------------------------------------------------
    def list_my(self, account: Account) -> list[dict[str, Any]]:
        rows = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.creator_account_id == account.id)
            .order_by(PersonaListing.updated_at.desc())
            .all()
        )
        return [self.serialize_summary(row) for row in rows]

    def list_market(self, search: str = "", limit: int = 50) -> list[dict[str, Any]]:
        query = (
            self.db.session.query(PersonaListing)
            .join(App, App.id == PersonaListing.app_id)
            .filter(PersonaListing.status == _STATUS_PUBLISHED)
        )
        keyword = str(search or "").strip()
        if keyword:
            like = f"%{keyword}%"
            query = query.filter(or_(App.name.ilike(like), App.description.ilike(like)))
        rows = (
            query.order_by(
                PersonaListing.visibility.desc(),
                PersonaListing.quality_score.desc(),
                PersonaListing.published_at.desc(),
            )
            .limit(max(1, min(limit, 100)))
            .all()
        )
        return [self.serialize_summary(row) for row in rows]

    def get_detail(
        self, listing_id: UUID | str, account: Account | None = None, *, admin: bool = False
    ) -> dict[str, Any]:
        listing = self._get_listing(listing_id)
        is_owner = bool(
            admin or (account is not None and str(listing.creator_account_id) == str(account.id))
        )
        if not is_owner and listing.status != _STATUS_PUBLISHED:
            raise NotFoundException("分身不存在或未发布")
        version = self._effective_version(listing)
        if not is_owner:
            version = self._published_version(listing)
        return self.serialize_detail(listing, version, is_owner=is_owner)

    def list_admin(
        self, search: str = "", status: str = "all", limit: int = 100
    ) -> list[dict[str, Any]]:
        query = self.db.session.query(PersonaListing).join(App, App.id == PersonaListing.app_id)
        normalized_status = str(status or "all").strip()
        if normalized_status and normalized_status != "all":
            query = query.filter(PersonaListing.status == normalized_status)
        keyword = str(search or "").strip()
        if keyword:
            like = f"%{keyword}%"
            query = query.filter(or_(App.name.ilike(like), App.description.ilike(like)))
        rows = (
            query.order_by(PersonaListing.updated_at.desc())
            .limit(max(1, min(limit, 200)))
            .all()
        )
        return [self.serialize_summary(row) for row in rows]

    def serialize_summary(self, listing: PersonaListing) -> dict[str, Any]:
        app = listing.app
        creator = listing.creator
        return {
            "id": str(listing.id),
            "app_id": str(listing.app_id),
            "name": app.name if app else "",
            "description": app.description if app else "",
            "icon": app.icon if app else "",
            "status": listing.status,
            "visibility": listing.visibility,
            "price_credits": int(listing.price_credits or 0),
            "quality_score": round(float(listing.quality_score or 0), 1),
            "total_calls": int(listing.total_calls or 0),
            "total_revenue_credits": int(listing.total_revenue_credits or 0),
            "review_note": listing.review_note or "",
            "creator_name": creator.name if creator else "",
            "creator_avatar": creator.avatar if creator else "",
            "published_at": _timestamp(listing.published_at),
            "created_at": _timestamp(listing.created_at),
            "updated_at": _timestamp(listing.updated_at),
        }

    def serialize_detail(
        self,
        listing: PersonaListing,
        version: PersonaVersion | None,
        *,
        is_owner: bool,
    ) -> dict[str, Any]:
        data = self.serialize_summary(listing)
        methodology = _normalize_methodology(version.methodology if version else {})
        snapshots = list(version.capabilities or []) if version else []
        if not is_owner:
            snapshots = [
                {
                    "key": item.get("key", ""),
                    "name": item.get("name", ""),
                    "description": item.get("description", ""),
                    "icon": item.get("icon", ""),
                    "risk_level": item.get("risk_level", "safe"),
                }
                for item in snapshots
                if isinstance(item, dict)
            ]
        published = self._published_version(listing)
        draft = self._latest_version(listing)
        data.update(
            {
                # 详情以展示中的版本快照为准：编辑已发布分身但尚未发布时，
                # 创作者看到的是待发布名称，市场卡片仍是线上名称。
                "name": (version.name if version else data.get("name", "")),
                "description": (
                    version.description if version else data.get("description", "")
                ),
                "icon": version.icon if version else data.get("icon", ""),
                "methodology": methodology,
                "capabilities": snapshots,
                "capability_keys": [str(item.get("key") or "") for item in snapshots],
                # 以版本快照为唯一事实源：草稿配置只是发布前的暂存，
                # 回滚后它会被回写成目标版本，不能反过来读它覆盖版本语义。
                "knowledge_base_ids": list(
                    (version.knowledge_base_ids if version else []) or []
                ),
                "skill_ids": [str(item or "") for item in ((version.skills if version else []) or [])],
                "workflow_ids": [str(item or "") for item in ((version.workflows if version else []) or [])],
                "opening_statement": str(
                    (version.opening_statement if version else "") or ""
                ),
                "opening_questions": list(
                    (version.opening_questions if version else []) or []
                ),
                "current_version": int(listing.current_version or 0),
                "draft_version": int(draft.version) if draft else 0,
                "has_draft": bool(
                    draft
                    and published
                    and draft.id != published.id
                    and draft.status in _VERSION_STATUSES_EDITABLE
                ),
                "published_version": int(published.version) if published else 0,
                "is_owner": is_owner,
            }
        )
        if not is_owner:
            data.pop("review_note", None)
            data.pop("knowledge_base_ids", None)
            data.pop("skill_ids", None)
        return data

    def revenue(self, listing_id: UUID | str, account: Account) -> dict[str, Any]:
        listing = self._get_listing(listing_id)
        self._ensure_owner(listing, account)
        since = _now() - timedelta(days=30)
        calls = (
            self.db.session.query(PersonaCall)
            .filter(
                PersonaCall.listing_id == listing.id,
                PersonaCall.created_at >= since,
            )
            .all()
        )
        success = [call for call in calls if call.status == "success"]
        rated = [call for call in calls if int(call.rating or 0) != 0]
        thumbs_up = [call for call in rated if int(call.rating or 0) > 0]
        return {
            "total_calls": int(listing.total_calls or 0),
            "total_revenue_credits": int(listing.total_revenue_credits or 0),
            "last_30d_calls": len(calls),
            "last_30d_success": len(success),
            "last_30d_revenue_credits": sum(int(call.creator_credits or 0) for call in success),
            "last_30d_rating_count": len(rated),
            "last_30d_rating_up_ratio": (len(thumbs_up) / len(rated)) if rated else 0.0,
            "recent_calls": [
                {
                    "id": str(call.id),
                    "status": call.status,
                    "credits_charged": int(call.credits_charged or 0),
                    "creator_credits": int(call.creator_credits or 0),
                    "rating": int(call.rating or 0),
                    "query_preview": call.query_preview or "",
                    "created_at": _timestamp(call.created_at),
                }
                for call in sorted(calls, key=lambda item: item.created_at, reverse=True)[:20]
            ],
        }

    def list_versions(self, listing_id: UUID | str, account: Account) -> list[dict[str, Any]]:
        listing = self._get_listing(listing_id)
        self._ensure_owner(listing, account)
        rows = (
            self.db.session.query(PersonaVersion)
            .filter(PersonaVersion.listing_id == listing.id)
            .order_by(PersonaVersion.version.desc())
            .all()
        )
        return [
            {
                "version": int(row.version),
                "status": row.status,
                "price_credits": int(row.price_credits or 0),
                "changelog": row.changelog or "",
                "created_at": _timestamp(row.created_at),
                "published_at": _timestamp(row.published_at),
            }
            for row in rows
        ]

    def rollback(
        self, listing_id: UUID | str, target_version: int, account: Account
    ) -> PersonaListing:
        """一键回滚到历史发布版本（运行时配置 + 市场状态原子切换）。"""
        listing = self._get_listing(listing_id)
        self._ensure_owner(listing, account)
        try:
            version_number = int(target_version)
        except (TypeError, ValueError):
            raise ValidateErrorException("目标版本号非法")
        target = (
            self.db.session.query(PersonaVersion)
            .filter(
                PersonaVersion.listing_id == listing.id,
                PersonaVersion.version == version_number,
            )
            .one_or_none()
        )
        if target is None or not target.app_config_version_id:
            raise NotFoundException("目标版本不存在或没有可回滚的发布配置")
        if target.status in {_STATUS_DRAFT, _STATUS_PENDING}:
            raise ValidateErrorException("该版本尚未发布，不能回滚")
        if int(listing.current_version or 0) == version_number and target.status == _STATUS_PUBLISHED:
            return listing

        app = listing.app
        app.is_public = True
        app.is_routable = True
        self.db.session.commit()
        self.app_service.activate_published_version(
            listing.app_id, target.app_config_version_id, account
        )

        # activate 会 remove scoped session，按 id 重新加载
        listing = self._get_listing(listing.id)
        target = (
            self.db.session.query(PersonaVersion)
            .filter(
                PersonaVersion.listing_id == listing.id,
                PersonaVersion.version == version_number,
            )
            .one_or_none()
        )
        if target is None:
            raise NotFoundException("目标版本不存在")

        # 运行时配置已经由 activate_published_version 切回目标版本；
        # 同步恢复用户可见元数据，并把草稿配置回写成目标版本，
        # 否则回滚后再次编辑会带着「最新版本」的知识库/技能/开场白。
        app = listing.app
        app.name = target.name
        app.description = target.description
        app.icon = target.icon
        snapshot = (
            self.db.session.query(AppConfigVersion)
            .filter(AppConfigVersion.id == target.app_config_version_id)
            .one_or_none()
        )
        if snapshot is None:
            raise NotFoundException("目标版本的发布配置不存在")
        self._copy_config_into_draft(snapshot, self._draft_config_version(listing))

        self.db.session.query(PersonaVersion).filter(
            PersonaVersion.listing_id == listing.id,
            PersonaVersion.id != target.id,
        ).update({PersonaVersion.status: "superseded"}, synchronize_session=False)
        target.status = _STATUS_PUBLISHED
        target.published_at = target.published_at or _now()
        listing.current_version = target.version
        listing.status = _STATUS_PUBLISHED
        listing.price_credits = int(target.price_credits or 0)
        listing.review_note = ""
        self.db.session.commit()
        self._record_review(
            listing,
            target,
            stage="auto",
            decision="approved",
            reasons=[f"回滚到 v{version_number}"],
        )
        return listing

    def _sync_registry(self, app_id: UUID) -> None:
        try:
            from internal.task.app_task import sync_public_app_registry

            sync_public_app_registry.delay(str(app_id))
        except Exception:
            logger.warning("分身索引同步派发失败 app_id=%s", app_id, exc_info=True)
