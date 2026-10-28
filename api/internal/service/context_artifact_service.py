"""上下文 artifact 服务：超长工具结果全文的存取。"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from injector import inject

from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)


@inject
@dataclass
class ContextArtifactService(BaseService):
    db: SQLAlchemy

    def store(
        self,
        *,
        conversation_id: UUID,
        message_id: UUID | None = None,
        tool_call_id: str = "",
        tool_name: str = "",
        content: str,
    ):
        from internal.model import ContextArtifact

        return self.create(
            ContextArtifact,
            conversation_id=conversation_id,
            message_id=message_id,
            tool_call_id=str(tool_call_id or "")[:128],
            tool_name=str(tool_name or "")[:128],
            content=content,
            size_bytes=len(content.encode("utf-8")),
        )

    def read(
        self,
        artifact_id: UUID,
        *,
        conversation_id: UUID,
        offset: int = 0,
        limit: int = 4000,
    ) -> dict[str, Any] | None:
        from internal.model import ContextArtifact

        limit = max(1, min(int(limit or 4000), 20000))
        offset = max(0, int(offset or 0))
        artifact = (
            self.db.session.query(ContextArtifact)
            .filter(
                ContextArtifact.id == artifact_id,
                ContextArtifact.conversation_id == conversation_id,
            )
            .first()
        )
        if artifact is None:
            return None
        content = artifact.content or ""
        return {
            "artifact_id": str(artifact.id),
            "tool_name": artifact.tool_name,
            "total_chars": len(content),
            "offset": offset,
            "limit": limit,
            "content": content[offset : offset + limit],
            "truncated": offset + limit < len(content),
        }
