"""list_knowledge_base_documents 工具（小钰看素材：列出知识库里的素材与时间线段落）。

为什么必须有：`video_trim` / `video_concat` / `video_subtitle` / `video_reassemble`
都要求传**素材名或 id**（`video_trim` 还要 `segment_index` 选段），而小钰此前没有
任何"列素材"的入口——2026-10-13 实测：让它剪一条抄经短视频，它只能**猜**素材名
（"MV_20260922_01.mp4" 等），`video_concat` 连续 4 次返回「找不到素材」，迭代耗尽后
以「当前Agent迭代次数已超过限制」收场，整条剪辑链路不可用。

返回内容除素材名/id/类型/大小外，还带每个素材的**时间线段落**（position、起止秒、
画面/语音摘要）——视频段落的 `vision_timeline` 元数据里已有画面描述，模型据此
按内容选段，而不是盲选。

知识库解析复用 `_refs.resolve_kb_ref`（名称/UUID 解析的单一权威，与四个视频工具同源），
归属校验也在其中完成。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


def _load_account(account_id: Any):
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    normalized = str(account_id or "").strip()
    if not normalized:
        return None
    try:
        return injector.get(AccountService).get_account(UUID(normalized))
    except Exception:
        logger.warning("加载账号失败 account_id=%s", normalized, exc_info=True)
        return None


def _segment_brief(segment: Any) -> dict[str, Any]:
    """把段落压成「够选段」的最小信息：序号 + 起止秒 + 摘要。"""
    # 注意：模型属性是 metadata_（列名 metadata 与 SQLAlchemy Base.metadata 冲突，故改名）
    metadata = getattr(segment, "metadata_", None)
    if not isinstance(metadata, dict):
        metadata = {}
    start = metadata.get("start_sec")
    end = metadata.get("end_sec")
    if start is None or end is None:
        # 语音段落用 transcript_segments 的区间兜底
        transcript = metadata.get("transcript_segments") or []
        if transcript and isinstance(transcript[0], dict):
            start = transcript[0].get("start")
            end = transcript[-1].get("end")
    content = str(segment.content or "").strip()
    return {
        "segment_index": int(segment.position or 0),
        "start_sec": start,
        "end_sec": end,
        "summary": content[:120],
    }


class ListKnowledgeBaseDocumentsInput(BaseModel):
    """列出知识库素材的输入模型。"""

    knowledge_base_id: str = Field(
        ...,
        description="知识库名称或 UUID（如「抄经佛歌素材库」「成品库」）",
    )
    search: str = Field("", description="按素材名称模糊过滤，可选")
    limit: int = Field(20, description="返回条数上限（1-50）")
    with_segments: bool = Field(
        True, description="是否附带每个素材的时间线段落（剪辑选段需要）"
    )


class ListKnowledgeBaseDocumentsTool(BaseTool):
    """列出知识库（素材库/成品库）里的素材与时间线段落。"""

    name: str = "list_knowledge_base_documents"
    description: str = (
        "列出知识库（素材库/成品库）里的素材清单：名称、素材 id、媒体类型、大小、"
        "以及每个素材的时间线段落（序号、起止秒、画面/语音摘要）。"
        "剪辑/拼接/加字幕/重排前**必须**先用本工具拿到真实素材名或 id，"
        "禁止凭猜测传名称（猜名会以「找不到素材」失败）。"
    )
    args_schema: type[BaseModel] = ListKnowledgeBaseDocumentsInput
    account_id: str = ""

    def _run(
        self,
        knowledge_base_id: str = "",
        search: str = "",
        limit: int = 20,
        with_segments: bool = True,
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少账号信息"}, ensure_ascii=False)
        if _load_account(account_id) is None:
            return json.dumps(
                {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
            )

        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            resolve_kb_ref,
        )

        kb_id, err = resolve_kb_ref(account_id, knowledge_base_id)
        if err is not None:
            return err

        try:
            from internal.extension.database_extension import db
            from internal.model.knowledge import (
                KnowledgeBase,
                KnowledgeDocument,
                KnowledgeSegment,
            )
            from internal.model.upload_file import UploadFile

            base = (
                db.session.query(KnowledgeBase)
                .filter(KnowledgeBase.id == kb_id)
                .one_or_none()
            )
            query = db.session.query(KnowledgeDocument).filter(
                KnowledgeDocument.knowledge_base_id == kb_id
            )
            keyword = str(search or "").strip()
            if keyword:
                query = query.filter(KnowledgeDocument.name.ilike(f"%{keyword}%"))
            documents = (
                query.order_by(KnowledgeDocument.created_at.desc())
                .limit(max(1, min(int(limit or 20), 50)))
                .all()
            )

            sizes: dict[str, int] = {}
            upload_ids = [
                metadata.get("upload_file_id")
                for metadata in (
                    document.metadata_ if isinstance(document.metadata_, dict) else {}
                    for document in documents
                )
                if metadata
            ]
            if upload_ids:
                rows = (
                    db.session.query(UploadFile.id, UploadFile.size)
                    .filter(UploadFile.id.in_([str(item) for item in upload_ids]))
                    .all()
                )
                sizes = {str(row[0]): int(row[1] or 0) for row in rows}

            segments_by_document: dict[str, list[dict[str, Any]]] = {}
            if with_segments and documents:
                rows = (
                    db.session.query(KnowledgeSegment)
                    .filter(
                        KnowledgeSegment.knowledge_document_id.in_(
                            [document.id for document in documents]
                        )
                    )
                    .order_by(KnowledgeSegment.knowledge_document_id, KnowledgeSegment.position)
                    .all()
                )
                for segment in rows:
                    segments_by_document.setdefault(
                        str(segment.knowledge_document_id), []
                    ).append(_segment_brief(segment))

            items = []
            for document in documents:
                metadata = document.metadata_ if isinstance(document.metadata_, dict) else {}
                item: dict[str, Any] = {
                    "document_id": str(document.id),
                    "name": document.name,
                    "media_type": document.media_type,
                    "status": document.status,
                    "size_bytes": sizes.get(str(metadata.get("upload_file_id") or "")),
                }
                if with_segments:
                    item["segments"] = segments_by_document.get(str(document.id), [])
                items.append(item)

            return json.dumps(
                {
                    "ok": True,
                    "knowledge_base": {
                        "id": str(kb_id),
                        "name": getattr(base, "name", "") or "",
                        "base_type": getattr(base, "base_type", "") or "",
                        # 存储位置（cloud/local）：本地库的文件在用户电脑上、不占云端容量，
                        # 小钰据此决定取料方式（本机任务直接吃本机路径，省一次往返）
                        "storage_location": getattr(base, "storage_location", "") or "cloud",
                    },
                    "count": len(items),
                    "documents": items,
                },
                ensure_ascii=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("列出知识库素材失败 kb=%s", kb_id, exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"列出素材失败：{exc}"}, ensure_ascii=False
            )


def list_knowledge_base_documents(**kwargs: Any) -> BaseTool:
    """工厂函数：返回列出知识库素材的工具。

    ``account_id`` 必须显式透传：`build_builtin_tool` 只负责把账号传进工厂，
    工厂不转发则工具实例拿不到账号（2026-10-13 实测：工具挂载成功但恒报
    「缺少账号信息」，与 create_knowledge_base / video_* 工厂同一约定）。
    """
    return ListKnowledgeBaseDocumentsTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )
