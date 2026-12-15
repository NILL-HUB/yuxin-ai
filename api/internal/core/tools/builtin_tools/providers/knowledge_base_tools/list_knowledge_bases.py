"""列出当前账号可用的知识库（名称/ID/类型/分区），供小钰精确选定检索范围。"""
from __future__ import annotations

import json
import logging
from typing import Any, Type

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _load_account(account_id: str):
    from internal.model import Account
    from internal.extension.database_extension import db

    try:
        return db.session.get(Account, account_id)
    except Exception:
        return None


class ListKnowledgeBasesInput(BaseModel):
    include_system: bool = Field(
        True, description="是否包含系统级知识库（仅展示对 Agent 可读的启用库）"
    )


class ListKnowledgeBasesTool(BaseTool):
    name: str = "list_knowledge_bases"
    description: str = (
        "列出当前账号可用的知识库（名称、ID、板块类型、分区模式、存储位置与分区列表）。"
        "检索前若不确定目标库，先调用本工具确认；随后把返回的 knowledge_base.id 或名称"
        "作为 search_knowledge_base 的入参，按需限定分区/媒体类型。"
    )
    args_schema: Type[BaseModel] = ListKnowledgeBasesInput
    account_id: str = ""

    def _run(self, include_system: bool = True, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        if _load_account(account_id) is None:
            return json.dumps({"ok": False, "error": "账号不可用"}, ensure_ascii=False)
        try:
            from internal.extension.database_extension import db
            from internal.model import (
                KnowledgeBase,
                KnowledgeBaseTag,
                KnowledgeImageGroup,
                KnowledgePartition,
                Tag,
            )
            from sqlalchemy import or_

            conditions = [
                KnowledgeBase.enabled.is_(True),
                or_(
                    (KnowledgeBase.owner_account_id == account_id)
                    & (KnowledgeBase.knowledge_scope == "user_content"),
                    KnowledgeBase.knowledge_scope == "system",
                ),
            ]
            if not include_system:
                conditions = [
                    KnowledgeBase.enabled.is_(True),
                    KnowledgeBase.owner_account_id == account_id,
                    KnowledgeBase.knowledge_scope == "user_content",
                ]
            bases = (
                db.session.query(KnowledgeBase)
                .filter(*conditions, KnowledgeBase.name != "系统提示词库")
                .order_by(KnowledgeBase.created_at.desc())
                .all()
            )
            partitions_by_base: dict[str, list[dict[str, Any]]] = {}
            tags_by_base: dict[str, list[dict[str, str]]] = {}
            groups_by_base: dict[str, list[dict[str, str]]] = {}
            if bases:
                rows = (
                    db.session.query(KnowledgePartition)
                    .filter(KnowledgePartition.knowledge_base_id.in_([b.id for b in bases]))
                    .order_by(KnowledgePartition.sort_order.asc(), KnowledgePartition.created_at.asc())
                    .all()
                )
                for part in rows:
                    partitions_by_base.setdefault(str(part.knowledge_base_id), []).append(
                        {
                            "id": str(part.id),
                            "name": part.name,
                            "partition_key": part.partition_key,
                            "parent_id": str(part.parent_id) if part.parent_id else "",
                        }
                    )
                try:
                    tag_rows = (
                        db.session.query(KnowledgeBaseTag.knowledge_base_id, Tag)
                        .join(Tag, Tag.id == KnowledgeBaseTag.tag_id)
                        .filter(KnowledgeBaseTag.knowledge_base_id.in_([b.id for b in bases]))
                        .all()
                    )
                    for base_id, tag in tag_rows:
                        if tag is None:
                            continue
                        tags_by_base.setdefault(str(base_id), []).append(
                            {"id": str(tag.id), "name": str(tag.name or "")}
                        )
                except Exception:
                    logger.debug("列库工具补充标签失败，忽略", exc_info=True)
                try:
                    group_rows = (
                        db.session.query(KnowledgeImageGroup)
                        .filter(KnowledgeImageGroup.knowledge_base_id.in_([b.id for b in bases]))
                        .order_by(KnowledgeImageGroup.created_at.desc())
                        .all()
                    )
                    for group in group_rows:
                        groups_by_base.setdefault(str(group.knowledge_base_id), []).append(
                            {
                                "id": str(group.id),
                                "name": group.name,
                                "cover_document_id": (
                                    str(group.cover_document_id) if group.cover_document_id else ""
                                ),
                            }
                        )
                except Exception:
                    logger.debug("列库工具补充图片组失败，忽略", exc_info=True)
            items = [
                {
                    "id": str(base.id),
                    "name": base.name,
                    "description": base.description or "",
                    "knowledge_scope": base.knowledge_scope,
                    "base_type": base.base_type,
                    "partition_mode": base.partition_mode,
                    "storage_location": base.storage_location,
                    "partitions": partitions_by_base.get(str(base.id), []),
                    "tags": tags_by_base.get(str(base.id), []),
                    "image_groups": groups_by_base.get(str(base.id), []),
                }
                for base in bases
            ]
            return json.dumps({"ok": True, "count": len(items), "knowledge_bases": items}, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("列出知识库失败: %s", exc, exc_info=True)
            return json.dumps({"ok": False, "error": f"列出知识库失败：{exc}"}, ensure_ascii=False)

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return self._run(*args, **kwargs)


def list_knowledge_bases(**kwargs: Any) -> BaseTool:
    return ListKnowledgeBasesTool(account_id=str(kwargs.get("account_id") or "").strip())
