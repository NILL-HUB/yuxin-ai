"""视频编辑工具共用的引用解析：知识库/素材支持 UUID 与名称。

模型与用户天然按名称说话（"成品库里的那段视频"），而任务按 UUID 查询；
把名称当 UUID 传会触发 `invalid input syntax for type uuid` 并**中止事务**，
让整条剪辑任务以不可读的方式失败（实测）。此处收敛到 KnowledgeBaseService 的
单一解析入口，四个工具共用，避免各写一套。
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)


def _load_account(account_id: str):
    """按 id 取账号；失败返回 (None, 可读错误 JSON)。"""
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService

    try:
        return injector.get(AccountService).get_account(UUID(str(account_id))), None
    except Exception:
        return None, json.dumps(
            {"ok": False, "error": f"账号不可用：{account_id}"}, ensure_ascii=False
        )


def resolve_kb_ref(account_id: str, knowledge_base_id: str):
    """**仅**解析知识库引用（UUID 或名称）；失败返回可读错误 JSON 字符串。

    拼接场景需要先确定知识库、再逐个解析**列表**里的素材，因此不能用
    `resolve_refs`（它同时要求素材非空）——否则第一步必然返回
    「缺少素材信息」，工具恒失败（2026-10-12 实测 video_concat）。

    Returns:
        ``(kb_uuid, None)``；解析失败返回 ``(None, <错误 JSON 字符串>)``。
    """
    from app.http.module import injector
    from internal.service.knowledge_base_service import KnowledgeBaseService

    account, err = _load_account(account_id)
    if err is not None:
        return None, err
    try:
        kb_id = injector.get(KnowledgeBaseService).resolve_knowledge_base_ref(
            account, knowledge_base_id
        )
        return kb_id, None
    except Exception as exc:  # noqa: BLE001
        logger.info("视频编辑知识库引用解析失败 kb=%s: %s", knowledge_base_id, exc)
        return None, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


def resolve_refs(account_id: str, knowledge_base_id: str, document_id: str):
    """把（知识库, 素材）引用解析成 UUID；失败返回可读错误 JSON 字符串。

    Returns:
        (kb_uuid, doc_uuid) 元组；解析失败时返回 ``(None, <错误 JSON 字符串>)``。
    """
    from app.http.module import injector
    from internal.service.knowledge_base_service import KnowledgeBaseService

    account, err = _load_account(account_id)
    if err is not None:
        return None, err
    try:
        kb_id, doc_id = injector.get(KnowledgeBaseService).resolve_kb_and_document_refs(
            account, knowledge_base_id, document_id
        )
        return (kb_id, doc_id), None
    except Exception as exc:  # noqa: BLE001
        logger.info(
            "视频编辑引用解析失败 kb=%s doc=%s: %s", knowledge_base_id, document_id, exc
        )
        return None, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
