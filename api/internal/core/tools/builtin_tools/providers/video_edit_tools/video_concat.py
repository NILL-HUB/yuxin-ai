"""视频拼接工具（对话内改细节）。

把库内多段视频按给定顺序拼成一段，产物存入成品库。
要求各段编码参数一致（concat demuxer + 流拷贝），否则应改用重编码路径。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from ._refs import resolve_kb_ref, resolve_refs

logger = logging.getLogger(__name__)


def _load_task():
    from internal.task.video_edit_tasks import video_concat_task

    return video_concat_task


class VideoConcatInput(BaseModel):
    """拼接输入。"""

    knowledge_base_id: str = Field(..., description="素材所在知识库 id")
    document_ids: list[str] = Field(..., description="要拼接的视频素材 id 列表，按拼接顺序给出")
    name: str = Field("", description="成品名称，可选")


class VideoConcatTool(BaseTool):
    """把多段视频按顺序拼接并存入成品库。"""

    name: str = "video_concat"
    description: str = (
        "当用户要求把多段视频拼成一段/合并视频/串起来时调用。"
        "按传入的素材顺序拼接，产物存入成品库。"
        "**本工具只做原样拼接**（不调色/不防抖/不加 BGM/不掐头去尾）——"
        "要做「可发布的成片」（多段+转场+调色+防抖+BGM+字幕一次完成），请改用 video_finish。"
    )
    args_schema: type[BaseModel] = VideoConcatInput
    account_id: str = ""
    # 会话上下文：任务完成后据此把成品回填到原消息（对话内成片预览）。
    message_id: str = ""
    conversation_id: str = ""

    def _run(
        self,
        knowledge_base_id: str = "",
        document_ids: list[str] | None = None,
        name: str = "",
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return json.dumps({"ok": False, "error": "缺少当前账号信息，无法拼接"}, ensure_ascii=False)
        if not str(knowledge_base_id or "").strip():
            return json.dumps(
                {"ok": False, "error": "缺少知识库信息：需要 knowledge_base_id"}, ensure_ascii=False
            )

        # 引用解析：知识库支持 UUID 与名称；每个素材同样支持 id 与名称
        # （模型常直接给「成品库」「今天也要加油-8s竖屏」这类名称）
        #
        # 知识库**单独**解析：本工具要拼的是列表、素材逐个再解析；若复用
        # `resolve_refs`（它同时要求素材非空）并传空素材，第一步必然返回
        # 「缺少素材信息」，工具恒失败（2026-10-12 实测）。
        resolved_kb_id, ref_error = resolve_kb_ref(account_id, knowledge_base_id)
        if ref_error is not None:
            return ref_error
        knowledge_base_id = str(resolved_kb_id)

        ids = []
        for raw_ref in (document_ids or []):
            resolved_doc, doc_error = resolve_refs(account_id, knowledge_base_id, str(raw_ref))
            if doc_error is not None:
                return doc_error
            ids.append(str(resolved_doc[1]))
        if len(ids) < 2:
            return json.dumps(
                {"ok": False, "error": "拼接至少需要两段视频素材"}, ensure_ascii=False
            )
        if len(set(ids)) != len(ids):
            return json.dumps(
                {"ok": False, "error": "拼接素材不能重复：请检查 document_ids"}, ensure_ascii=False
            )

        try:
            async_result = _load_task().delay(
                str(knowledge_base_id), ids, str(name or "").strip(), account_id,
                message_id=str(kwargs.get("message_id") or self.message_id or ""),
                conversation_id=str(kwargs.get("conversation_id") or self.conversation_id or ""),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("拼接任务提交失败 account_id=%s", account_id, exc_info=True)
            return json.dumps(
                {"ok": False, "error": f"拼接任务提交失败：{exc}"}, ensure_ascii=False
            )

        return json.dumps(
            {
                "ok": True,
                "dispatched": True,
                "task_id": str(getattr(async_result, "id", "")),
                "message": "视频拼接已提交后台处理，完成后会自动存入成品库并在对话中展示",
            },
            ensure_ascii=False,
        )

    async def _arun(
        self, knowledge_base_id: str = "", document_ids: list[str] | None = None,
        name: str = "", **kwargs: Any
    ) -> str:
        return self._run(
            knowledge_base_id=knowledge_base_id, document_ids=document_ids, name=name, **kwargs
        )


def video_concat(**kwargs: Any) -> BaseTool:
    """工厂函数（函数名必须与工具名一致）。

    message_id / conversation_id 必须一并透传：任务完成后要据此把成品
    回填到原对话消息（遗漏则「对话内成片预览」静默失效）。
    """
    return VideoConcatTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )
