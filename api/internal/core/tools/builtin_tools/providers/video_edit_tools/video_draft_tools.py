"""出片草稿工具（创建 / 查看 / 编辑 / 渲染）：把一键出片工具化、碎片化。

**用户需求（2026-10-15）**：小钰一键成片后，右侧工作台预览的应是**草稿**而非成片——
用户可以手动调整，或让小钰精调微调；每一个步骤都有迹可循（版本历史），可以精准
调节每一帧的参数（路径编辑原语）。

四件套构成出片草稿链（渲染与 video_finish 共用 ``VideoEditService.render_finish_plan``）：
- ``video_create_draft``：创建草稿（给编辑计划；或只给知识库 → 自动朴素初稿）
- ``video_get_draft``：读草稿（含版本历史）
- ``video_edit_draft``：路径编辑（set/append/remove/move）
- ``video_render_draft``：渲染成片（落到成品库/本地库）

工具返回均携带 ``workbench={type:"video_draft", id, title}`` 载荷——前端据此自动
打开右侧工作台作业面（与对话内 ``user_action`` 同一「工具声明 → 前端渲染」机制）。
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

# 朴素初稿的段长与段数上限（素材前 N 秒 × 最多 M 段）
_STARTER_CLIP_SECONDS = 8.0
_STARTER_MAX_CLIPS = 6


def _maybe_uuid(value: Any):
    """宽松转 UUID（列是 UUID 类型；非法值返回 None 而不是抛错误）。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return UUID(text)
    except (ValueError, TypeError):
        return None


def _error(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


def _workbench_payload(payload: dict[str, Any]) -> dict[str, Any]:
    payload["workbench"] = {
        "type": "video_draft",
        "id": payload.get("draft_id", ""),
        "title": payload.get("title", ""),
    }
    return payload


def _build_starter_plan(account_id: str, knowledge_base_id: str):
    """朴素初稿：知识库最近的视频素材各取开头 8 秒（最多 6 段，按时间正序拼接）。

    确定性规则、无 LLM——让「把库里的素材剪成片」有一份立即可编辑的起点，
    用户/小钰在工作台或 ``video_edit_draft`` 里再精调。

    Returns: ``(plan, None)`` 或 ``(None, <可读错误 JSON>)``。
    """
    from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
        resolve_kb_ref,
    )

    kb_id, err = resolve_kb_ref(account_id, knowledge_base_id)
    if err is not None:
        return None, err

    from internal.extension.database_extension import db
    from internal.model.knowledge import KnowledgeDocument

    documents = (
        db.session.query(KnowledgeDocument)
        .filter(
            KnowledgeDocument.knowledge_base_id == kb_id,
            KnowledgeDocument.media_type == "video",
        )
        .order_by(KnowledgeDocument.created_at.desc())
        .limit(_STARTER_MAX_CLIPS)
        .all()
    )
    if not documents:
        return None, _error("该知识库没有视频素材，无法生成初稿（请先上传素材或提供编辑计划）")

    clips = [
        {
            "document_id": str(document.id),
            "knowledge_base_id": str(kb_id),
            "in_sec": 0.0,
            "out_sec": _STARTER_CLIP_SECONDS,
            "speed": 1.0,
            "stabilize": False,
            "denoise": True,
            "grade": "none",
        }
        for document in reversed(documents)  # 按创建时间正序拼接更自然
    ]
    return (
        {
            "clips": clips,
            "transitions": {"type": "fade", "duration_sec": 0.3},
            "audio": {},
            "subtitles": {"cues": []},
            "overlays": [],
            "output": {"width": 1080, "height": 1920, "fps": 30, "name": "初稿"},
        },
        None,
    )


class VideoCreateDraftInput(BaseModel):
    """创建出片草稿的输入。"""

    title: str = Field("", description="草稿名称（缺省取计划 output.name）")
    knowledge_base_id: str = Field(
        "",
        description="素材知识库（名称或 UUID）；传入 plan 时作为其中空缺的知识库注入",
    )
    plan: dict = Field(
        default_factory=dict,
        description=(
            "编辑计划（与 video_finish 同 schema：clips/transitions/overlays/audio/"
            "subtitles/output）；留空时按 knowledge_base_id 自动生成朴素初稿"
            "（最近视频各取开头 8 秒，最多 6 段）"
        ),
    )


class VideoCreateDraftTool(BaseTool):
    """创建出片草稿（不立即渲染）。"""

    name: str = "video_create_draft"
    description: str = (
        "创建**出片草稿**：把编辑计划持久化为可编辑草稿（**不立即渲染**）。"
        "创建后用户可在右侧工作台查看/手动调整，或让你用 video_edit_draft 精调，"
        "确认后再用 video_render_draft 出片（每一步都有版本记录，可回滚）。"
        "两种用法：① 传完整 plan（同 video_finish 的计划 schema：clips/transitions/"
        "overlays/audio/subtitles/output）；② 只给 knowledge_base_id，自动取该库最近的"
        "视频素材生成朴素初稿（每段开头 8 秒、最多 6 段）。"
        "需要「先出草稿再调」时优先用本工具，而不是直接 video_finish。"
    )
    account_id: str = ""
    message_id: str = ""
    conversation_id: str = ""

    args_schema: type[BaseModel] = VideoCreateDraftInput

    def _run(
        self,
        title: str = "",
        knowledge_base_id: str = "",
        plan: dict | None = None,
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _error("缺少账号信息")
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err

        plan_obj = plan if isinstance(plan, dict) and plan else None
        if plan_obj is None:
            if not str(knowledge_base_id or "").strip():
                return _error(
                    "需要 plan 或 knowledge_base_id 之一：给计划创建草稿，"
                    "或给知识库自动生成朴素初稿"
                )
            plan_obj, starter_err = _build_starter_plan(
                account_id, str(knowledge_base_id).strip()
            )
            if starter_err is not None:
                return starter_err

        from internal.exception import ValidateErrorException
        from app.http.module import injector
        from internal.service.video_draft_service import VideoDraftService

        try:
            payload = injector.get(VideoDraftService).create_draft(
                account_id=account.id,
                title=str(title or "").strip(),
                plan=plan_obj,
                knowledge_base_id=str(knowledge_base_id or "").strip(),
                source_conversation_id=_maybe_uuid(self.conversation_id),
                source_message_id=_maybe_uuid(self.message_id),
            )
        except ValidateErrorException as exc:
            return _error(str(exc))

        payload["ok"] = True
        payload["message"] = (
            "草稿已创建（v1）。右侧工作台已可查看/手动调整；"
            "也可以直接让我改（video_edit_draft），确认后用 video_render_draft 出片。"
        )
        return json.dumps(_workbench_payload(payload), ensure_ascii=False)


class VideoGetDraftInput(BaseModel):
    """读草稿的输入。"""

    draft_id: str = Field(..., description="草稿 ID")
    include_revisions: bool = Field(True, description="是否包含版本历史")


class VideoGetDraftTool(BaseTool):
    """读取出片草稿（含版本历史）。"""

    name: str = "video_get_draft"
    description: str = (
        "读取出片草稿的当前计划（clips/字幕/贴纸/BGM 等全部参数）与版本历史。"
        "在改草稿前先用它看清现状；也用于回答「这个草稿现在是什么样」。"
    )
    account_id: str = ""

    args_schema: type[BaseModel] = VideoGetDraftInput

    def _run(self, draft_id: str = "", include_revisions: bool = True, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _error("缺少账号信息")
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err

        from internal.exception import NotFoundException
        from app.http.module import injector
        from internal.service.video_draft_service import VideoDraftService

        try:
            service = injector.get(VideoDraftService)
            row = service.get_owned_row(account_id=account.id, draft_id=draft_id)
            payload = service.build_payload(row, include_revisions=bool(include_revisions))
        except NotFoundException as exc:
            return _error(str(exc))

        payload["ok"] = True
        return json.dumps(_workbench_payload(payload), ensure_ascii=False)


class VideoEditDraftInput(BaseModel):
    """编辑草稿的输入。"""

    draft_id: str = Field(..., description="草稿 ID")
    edits: list[dict] = Field(
        ...,
        description=(
            "编辑列表，每条 {path, op?, value?, from?, to?}。path 示例："
            "clips[1].out_sec / subtitles.cues[0].text / audio.bgm.gain_db / "
            "overlays[0].width；op ∈ set(默认)/append/remove/move。"
            "改片段顺序用 {path:'clips', op:'move', from:0, to:2}；"
            "删一条字幕用 {path:'subtitles.cues[2]', op:'remove'}"
        ),
    )
    change_summary: str = Field("", description="本次变更的人话摘要（缺省自动生成）")


class VideoEditDraftTool(BaseTool):
    """按路径精调草稿（精准到单段/单条字幕/BGM 增益）。"""

    name: str = "video_edit_draft"
    description: str = (
        "按**路径**精调出片草稿（每次改动生成新版本，可回滚）。"
        "支持：改单段 in/out/speed/grade、改单条字幕文案/起止/role、"
        "改贴纸位置大小、改 BGM 增益/淡出、增删片段/字幕、重排片段顺序。"
        "**不要整份重写计划**（易丢字段）——只写要改的 path。"
        "每次调用返回变更摘要（可直接向用户复述）与最新草稿。"
    )
    account_id: str = ""

    args_schema: type[BaseModel] = VideoEditDraftInput

    def _run(
        self,
        draft_id: str = "",
        edits: list[dict] | None = None,
        change_summary: str = "",
        **kwargs: Any,
    ) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _error("缺少账号信息")
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err

        from internal.exception import NotFoundException, ValidateErrorException
        from app.http.module import injector
        from internal.service.video_draft_service import VideoDraftService

        try:
            result = injector.get(VideoDraftService).apply_edits(
                account_id=account.id,
                draft_id=draft_id,
                edits=list(edits or []),
                edited_by="agent",
                change_summary=str(change_summary or ""),
            )
        except NotFoundException as exc:
            return _error(str(exc))
        except ValidateErrorException as exc:
            return _error(str(exc))

        payload: dict[str, Any] = {
            "ok": True,
            "draft": result["draft"],
            "change_summary": result["change_summary"],
            "message": f"已更新到 v{result['draft'].get('version')}：{result['change_summary']}",
        }
        return json.dumps(_workbench_payload(payload), ensure_ascii=False)


class VideoRenderDraftInput(BaseModel):
    """渲染草稿的输入。"""

    draft_id: str = Field(..., description="草稿 ID")


class VideoRenderDraftTool(BaseTool):
    """把草稿渲染为成片（落到成品库/本地库）。"""

    name: str = "video_render_draft"
    description: str = (
        "把**出片草稿**提交渲染为成片（与 video_finish 同一渲染引擎；重活在你自己的电脑上"
        "执行，需桌面客户端在线）。**异步**：调用后立即返回「已提交」，渲染在后台进行——"
        "用 video_get_draft 查询进度（状态 rendering → rendered/failed），或在右侧工作台"
        "实时查看；渲染中不要重复提交。继续编辑会回到草稿态"
        "（已渲染的成片仍在成品库，不会被覆盖）。"
    )
    account_id: str = ""

    args_schema: type[BaseModel] = VideoRenderDraftInput

    def _run(self, draft_id: str = "", **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _error("缺少账号信息")
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err

        from internal.exception import NotFoundException, ValidateErrorException
        from app.http.module import injector
        from internal.service.video_draft_service import VideoDraftService
        from internal.core.agent.execution_target_context import (
            device_target_or_error,
        )

        device_id, target_error = device_target_or_error()
        if target_error:
            return json.dumps(target_error, ensure_ascii=False)

        try:
            result = injector.get(VideoDraftService).start_render(
                account=account, draft_id=draft_id, device_id=device_id
            )
        except NotFoundException as exc:
            return _error(str(exc))
        except ValidateErrorException as exc:
            return _error(str(exc))

        draft = result.get("draft") or {}
        payload: dict[str, Any] = {
            "ok": True,
            "queued": True,
            "draft": draft,
            "status": draft.get("status") or "rendering",
            "message": (
                "已提交渲染（在你自己的电脑上执行，通常 1–3 分钟，重素材会更久）。"
                "完成后草稿状态变为「已渲染」——用 video_get_draft 查询进度，"
                "或在右侧工作台实时查看。"
            ),
        }
        return json.dumps(_workbench_payload(payload), ensure_ascii=False)


def video_create_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：创建出片草稿（account/conversation/message 显式透传）。"""
    return VideoCreateDraftTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )


def video_get_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：读取出片草稿。"""
    return VideoGetDraftTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )


def video_edit_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：编辑出片草稿。"""
    return VideoEditDraftTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )


def video_render_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：渲染出片草稿。"""
    return VideoRenderDraftTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
    )
