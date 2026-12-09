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
            "subtitles/output，另可选 **script** 分镜脚本）；"
            "**只给主题、还没定素材时**用 script 形态："
            '{"script": {"only": true, "hook": "...", "shots": [{"index":1,'
            '"duration_sec":3,"visual":"这一镜要什么画面","subtitle":"字幕",'
            '"material":{"status":"ready|needs_edit|needs_generate|missing",'
            '"document_id":"","generate_prompt":""}}], "cta": "..."}}'
            "——此时 clips 可为空（脚本态草稿，用户先看分镜再补素材）。"
            "留空 plan 且给了 knowledge_base_id 时按该库最近视频自动生成朴素初稿"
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
            "overlays[0].width；op ∈ set(默认)/append/remove/move/materialize。"
            "改片段顺序用 {path:'clips', op:'move', from:0, to:2}；"
            "删一条字幕用 {path:'subtitles.cues[2]', op:'remove'}；"
            "**脚本态草稿素材补齐后**用 {op:'materialize'} 把 script 落成 clips"
            "（各镜取素材开头 duration_sec 秒；缺素材的镜次会跳过并在摘要里报出）"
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


def _format_draft_ts(value: Any) -> str:
    """把 payload 里的 epoch 秒字符串转成可读时间（模型看不懂裸 epoch）。

    转换失败时原样返回，绝不因为时间格式问题让整个列表报错。
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return raw
    try:
        from datetime import datetime

        return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return raw


def _compact_draft_row(row: dict) -> dict:
    """把草稿 payload 收敛成列表用的精简条目（plan 体积大且对本用途无用）。"""
    return {
        "draft_id": str(row.get("draft_id") or row.get("id") or ""),
        "title": str(row.get("title") or ""),
        "status": str(row.get("status") or ""),
        "version": row.get("version"),
        "updated_at": _format_draft_ts(row.get("updated_at")),
        "summary": str(row.get("summary") or "")[:120],
    }


class VideoListDraftsInput(BaseModel):
    """列出草稿的输入。"""

    status: str = Field(
        "",
        description="按状态过滤（draft/rendering/rendered 等）；留空返回全部",
    )
    limit: int = Field(20, description="最多返回条数（默认 20）")


class VideoListDraftsTool(BaseTool):
    """列出当前账号的出片草稿。

    为什么需要（2026-12-09 AB 实测）：`video_create_draft` 会把草稿落库，但此前
    **没有任何工具能列出草稿**——只有 `video_get_draft(draft_id)` 要求已知 ID。
    用户在新会话说「把刚才那个草稿改一下」时，模型拿不到 draft_id，只能编造
    （实测 P0：声称改成第 3 版却无任何工具成功记录）或反复申请不存在的列表工具。
    这属于「有写入路径、缺读取路径」的断链。服务层 `VideoDraftService.list_payloads`
    早已存在（工作台在用），此处只是把它暴露给 Agent。
    """

    name: str = "video_list_drafts"
    description: str = (
        "列出当前账号的出片草稿（draft_id / 标题 / 状态 / 版本 / 更新时间），按更新时间倒序。"
        "用户说「刚才那个草稿」「改一下上次那个」而你不知道 draft_id 时，**先用它查**，"
        "不要猜 ID、也不要谎称已修改。"
    )
    account_id: str = ""

    args_schema: type[BaseModel] = VideoListDraftsInput

    def _run(self, status: str = "", limit: int = 20, **kwargs: Any) -> str:
        account_id = str(kwargs.get("account_id") or self.account_id or "").strip()
        if not account_id:
            return _error("缺少账号信息")
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            _load_account,
        )

        account, account_err = _load_account(account_id)
        if account_err is not None:
            return account_err

        from internal.exception import ValidateErrorException
        from app.http.module import injector
        from internal.service.video_draft_service import VideoDraftService

        try:
            service = injector.get(VideoDraftService)
            # 不传 conversation_id：用户在新会话里也要能找到此前创建的草稿
            # （工作台按会话隔离是 UI 需要，Agent 查找是账号级需求）。
            drafts = service.list_payloads(
                account_id=account.id,
                status=str(status or "").strip(),
                limit=max(1, min(int(limit or 20), 50)),
            )
        except ValidateErrorException as exc:
            return _error(str(exc))
        except Exception as exc:  # noqa: BLE001 - 查询失败要可解释，不要吞
            return _error(f"查询草稿列表失败：{exc}")

        # 只回必要字段，避免把整份 plan 塞进上下文（草稿 plan 可能很大）。
        # updated_at 转可读时间（模型看到「1796772103」无法判断是哪一条）。
        items = [_compact_draft_row(d) for d in drafts]
        payload = {
            "ok": True,
            "count": len(items),
            "drafts": items,
        }
        if not items:
            payload["message"] = (
                "当前账号还没有出片草稿。可以让我先用 video_create_draft 建一个，"
                "或用 video_finish 直接按素材剪一条。"
            )
        return json.dumps(payload, ensure_ascii=False)


def video_create_draft(**kwargs: Any) -> BaseTool:
    """工厂函数：创建出片草稿（account/conversation/message 显式透传）。"""
    return VideoCreateDraftTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
        message_id=str(kwargs.get("message_id") or "").strip(),
        conversation_id=str(kwargs.get("conversation_id") or "").strip(),
    )


def video_list_drafts(**kwargs: Any) -> BaseTool:
    """工厂函数：列出出片草稿。"""
    return VideoListDraftsTool(
        account_id=str(kwargs.get("account_id") or "").strip(),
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
