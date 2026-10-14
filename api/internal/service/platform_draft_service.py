"""平台发布草稿服务（成片 → 待发布内容 → 审批后发布）。

**产品语义（用户 2026-10-14 需求）**：
- 成片默认落在**用户本机**（本地知识库），并以**草稿**形式存在（本表）；
- 用户可以自由预览、让小钰改进（改标题/正文/话题、重新出片）；
- 确认没问题后，**通过审批弹窗**让小钰发布到平台（半自动：填好内容停在发布按钮前，
  是否真的点发布由用户设置决定）。

本服务只管草稿的**数据与状态机**；真正的"打开发布页、上传、填表"在用户电脑上执行
（桌面端 `/platform` op=publish，登录态来自 persist 分区）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import PlatformDraft
from internal.service.base_service import BaseService
from internal.service.platform_session_service import get_platform_spec
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

__all__ = ["PlatformDraftService", "DRAFT_STATUSES"]

DRAFT_STATUSES = ("draft", "published", "failed")

# 话题数量与长度上限：平台侧普遍限制 10 个左右；超量由模型先精简（给可读错误而非静默截断）
_MAX_TOPICS = 10
_MAX_TOPIC_LEN = 32
_MAX_TITLE_LEN = 60
_MAX_CAPTION_LEN = 2000


@inject
@dataclass
class PlatformDraftService(BaseService):
    """草稿存取（含状态机）。"""

    def __init__(self, db: SQLAlchemy = None):
        self.db = db

    # ── 写入 ────────────────────────────────────────────────────────────

    def save_draft(
        self,
        *,
        account_id: Any,
        platform: str,
        document_id: Any = None,
        local_path: str = "",
        device_id: str = "",
        title: str = "",
        caption: str = "",
        topics: list[str] | None = None,
        cover_document_id: Any = None,
        draft_id: Any = None,
    ) -> dict[str, Any]:
        """创建或更新草稿（给 draft_id 即更新，便于"让小钰改进"）。"""
        spec = get_platform_spec(platform)

        normalized_title = str(title or "").strip()
        if len(normalized_title) > _MAX_TITLE_LEN:
            raise ValidateErrorException(f"标题过长（最多 {_MAX_TITLE_LEN} 字）")
        normalized_caption = str(caption or "").strip()
        if len(normalized_caption) > _MAX_CAPTION_LEN:
            raise ValidateErrorException(f"正文过长（最多 {_MAX_CAPTION_LEN} 字）")

        cleaned_topics: list[str] = []
        for raw in topics or []:
            topic = str(raw or "").strip().lstrip("#").strip()
            if not topic:
                continue
            if len(topic) > _MAX_TOPIC_LEN:
                raise ValidateErrorException(f"话题过长：{topic}（最多 {_MAX_TOPIC_LEN} 字）")
            if topic not in cleaned_topics:
                cleaned_topics.append(topic)
        if len(cleaned_topics) > _MAX_TOPICS:
            raise ValidateErrorException(
                f"话题过多（{len(cleaned_topics)} 个，最多 {_MAX_TOPICS} 个）：请先精简"
            )

        if draft_id:
            row = self._get_owned_row(account_id=account_id, draft_id=draft_id)
            row = self.update(
                row,
                title=normalized_title or row.title,
                caption=normalized_caption or row.caption,
                topics=cleaned_topics or list(row.topics or []),
                document_id=document_id or row.document_id,
                local_path=str(local_path or "").strip() or row.local_path,
                device_id=str(device_id or "").strip() or row.device_id,
                cover_document_id=cover_document_id or row.cover_document_id,
                status="draft",  # 内容改过 → 回到待发布
                last_error="",
            )
            return self.to_public_dict(row)

        if not document_id and not str(local_path or "").strip():
            raise ValidateErrorException(
                "草稿必须关联成片（document_id）或本机路径（local_path）"
            )
        row = self.create(
            PlatformDraft,
            owner_account_id=account_id,
            platform=spec.key,
            document_id=document_id,
            local_path=str(local_path or "").strip(),
            device_id=str(device_id or "").strip(),
            title=normalized_title,
            caption=normalized_caption,
            topics=cleaned_topics,
            cover_document_id=cover_document_id,
            status="draft",
        )
        return self.to_public_dict(row)

    def mark_published(self, *, account_id: Any, draft_id: Any, published_url: str = "") -> dict[str, Any]:
        """标记已发布（由发布执行方在成功后调用）。"""
        from internal.lib.helper import utc_now_naive

        row = self._get_owned_row(account_id=account_id, draft_id=draft_id)
        row = self.update(
            row,
            status="published",
            published_url=str(published_url or "").strip(),
            published_at=utc_now_naive(),
            last_error="",
        )
        return self.to_public_dict(row)

    def mark_failed(self, *, account_id: Any, draft_id: Any, reason: str = "") -> dict[str, Any]:
        """标记发布失败（保留草稿，用户可改后重发）。"""
        row = self._get_owned_row(account_id=account_id, draft_id=draft_id)
        row = self.update(row, status="failed", last_error=str(reason or "发布失败")[:500])
        return self.to_public_dict(row)

    def delete_draft(self, *, account_id: Any, draft_id: Any) -> bool:
        row = self._get_owned_row(account_id=account_id, draft_id=draft_id)
        self.delete(row)
        return True

    # ── 读取 ────────────────────────────────────────────────────────────

    def get_draft(self, *, account_id: Any, draft_id: Any) -> dict[str, Any]:
        return self.to_public_dict(self._get_owned_row(account_id=account_id, draft_id=draft_id))

    def list_drafts(
        self, *, account_id: Any, platform: str = "", status: str = "", limit: int = 20
    ) -> list[dict[str, Any]]:
        query = self.db.session.query(PlatformDraft).filter(
            PlatformDraft.owner_account_id == account_id
        )
        if str(platform or "").strip():
            query = query.filter(PlatformDraft.platform == str(platform).strip().lower())
        if str(status or "").strip():
            query = query.filter(PlatformDraft.status == str(status).strip().lower())
        rows = query.order_by(PlatformDraft.created_at.desc()).limit(max(1, min(100, int(limit or 20)))).all()
        return [self.to_public_dict(row) for row in rows]

    # ── 内部 ────────────────────────────────────────────────────────────

    def _get_owned_row(self, *, account_id: Any, draft_id: Any) -> PlatformDraft:
        row = (
            self.db.session.query(PlatformDraft)
            .filter(
                PlatformDraft.id == draft_id,
                PlatformDraft.owner_account_id == account_id,
            )
            .one_or_none()
        )
        if row is None:
            raise NotFoundException("草稿不存在或不属于当前账号")
        return row

    @staticmethod
    def to_public_dict(row: PlatformDraft) -> dict[str, Any]:
        spec = None
        try:
            spec = get_platform_spec(row.platform)
        except ValidateErrorException:
            spec = None
        return {
            "draft_id": str(row.id),
            "platform": row.platform,
            "platform_name": spec.name if spec else row.platform,
            "document_id": str(row.document_id) if row.document_id else "",
            "local_path": row.local_path or "",
            "device_id": row.device_id or "",
            "title": row.title or "",
            "caption": row.caption or "",
            "topics": list(row.topics or []),
            "cover_document_id": str(row.cover_document_id) if row.cover_document_id else "",
            "status": row.status,
            "published_url": row.published_url or "",
            "last_error": row.last_error or "",
            "published_at": row.published_at.isoformat() if row.published_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
