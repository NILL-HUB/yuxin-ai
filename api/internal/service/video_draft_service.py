"""出片草稿服务：编辑计划的持久化 / 版本化 / 路径级编辑 / 渲染编排（单一权威）。

**产品语义（用户 2026-10-15 需求）**：小钰一键成片后，预览的应是**草稿**而非成片——
用户可以手动调整（右栏工作台），或让小钰精调微调；出片因此工具化/碎片化
（创建 → 查看 → 编辑 → 渲染），每一步有迹可循，可精准到单段/单条字幕/BGM 增益。

**设计要点**：
- ``plan`` 直接使用 ``normalize_plan`` 的 schema（唯一校验权威；每次编辑后必须再过它）；
- 编辑是**路径原语**（set/append/remove/move），不是整份替换——整份替换会让模型重写
  整个 plan 而丢字段（历史事故：`role` 丢失导致"计划有大标题、成片没有"）；
- 渲染走 ``VideoEditService.render_finish_plan``（与 video_finish 工具共用；渲染引擎唯一）；
- 每次编辑/回滚生成一条 revision（仅追加），支持按版本回滚（回滚也是新版本，不删历史）。
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from injector import inject

from internal.core.video.ffmpeg_finish import normalize_plan
from internal.entity.execution_target_entity import ExecutionTarget
from internal.exception import NotFoundException, ValidateErrorException
from internal.lib.helper import datetime_to_timestamp
from internal.model import Conversation, KnowledgeDocument, VideoDraft, VideoDraftRevision
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

__all__ = ["VideoDraftService", "DRAFT_STATUSES", "apply_edit_to_plan", "summarize_plan"]

# 草稿状态机：draft（可编辑）→ rendering（渲染中）→ rendered/failed；编辑后回到 draft
DRAFT_STATUSES = ("draft", "rendering", "rendered", "failed")

# 编辑原语上限（防一次提交过大）
_MAX_EDITS_PER_CALL = 200
# 版本历史返回条数上限
_MAX_REVISION_HISTORY = 50

_PATH_TOKEN_RE = re.compile(r"([A-Za-z0-9_]+)|\[(\d+)\]")


# ──────────────────────────────────────────────────────────────────────────── #
#  路径编辑原语（纯函数，可单测；工作台前端提交的 edits 与工具同一实现）
# ──────────────────────────────────────────────────────────────────────────── #


def _parse_edit_path(path: Any) -> list[tuple[str, Any]]:
    """解析 JSON 路径子集：``a.b[0].c`` → ``[("key","a"),("key","b"),("idx",0),("key","c")]``。"""
    text = str(path or "").strip()
    if not text:
        raise ValidateErrorException("path 不能为空")
    segments: list[tuple[str, Any]] = []
    pos = 0
    for match in _PATH_TOKEN_RE.finditer(text):
        gap = text[pos : match.start()]
        if gap not in ("", "."):
            raise ValidateErrorException(f"非法的编辑路径：{text}")
        if match.group(1) is not None:
            segments.append(("key", match.group(1)))
        else:
            segments.append(("idx", int(match.group(2))))
        pos = match.end()
    if pos != len(text) or not segments:
        raise ValidateErrorException(f"非法的编辑路径：{text}")
    if segments[0][0] != "key":
        raise ValidateErrorException(f"编辑路径必须以字段名开头：{text}")
    return segments


def _format_path(segments: list[tuple[str, Any]]) -> str:
    out = ""
    for kind, value in segments:
        if kind == "key":
            out = f"{out}.{value}" if out else str(value)
        else:
            out = f"{out}[{value}]"
    return out


def _resolve_value(plan: dict, segments: list[tuple[str, Any]]) -> Any:
    """按路径取值；任一层不存在时给可读错误。"""
    current: Any = plan
    for depth, (kind, value) in enumerate(segments):
        try:
            if kind == "key":
                if not isinstance(current, dict) or value not in current:
                    raise KeyError(value)
                current = current[value]
            else:
                if not isinstance(current, list) or value >= len(current):
                    raise IndexError(value)
                current = current[value]
        except (KeyError, IndexError):
            raise ValidateErrorException(
                f"编辑路径不存在：{_format_path(segments[: depth + 1])}"
            ) from None
    return current


def _get_leaf_parent(plan: dict, segments: list[tuple[str, Any]]) -> tuple[Any, tuple[str, Any]]:
    """返回 ``(父容器, 叶子段)``；父级不存在时给可读错误。"""
    if not segments:
        raise ValidateErrorException("path 不能为空")
    parent = _resolve_value(plan, segments[:-1]) if len(segments) > 1 else plan
    leaf = segments[-1]
    if leaf[0] == "key":
        if not isinstance(parent, dict):
            raise ValidateErrorException(f"编辑路径不存在：{_format_path(segments)}")
    else:
        if not isinstance(parent, list) or leaf[1] >= len(parent):
            raise ValidateErrorException(f"编辑路径不存在：{_format_path(segments)}")
    return parent, leaf


def _brief(value: Any, limit: int = 24) -> str:
    """值的短摘要（变更摘要展示用）。"""
    if value is None:
        return "（空）"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return f"{value:g}" if isinstance(value, float) else str(value)
    if isinstance(value, str):
        text = value.strip() or "（空）"
        return text if len(text) <= limit else f"{text[: limit - 1]}…"
    if isinstance(value, list):
        return f"[{len(value)} 项]"
    if isinstance(value, dict):
        keys = list(value.keys())[:3]
        return "{" + "、".join(str(k) for k in keys) + ("…" if len(value) > 3 else "") + "}"
    return str(value)


def apply_edit_to_plan(plan: dict, edit: dict) -> str:
    """把一条编辑应用到 plan（**原地修改**），返回人话摘要；非法编辑抛可读错误。

    支持的操作：
    - ``set``（默认）：``{"path": "clips[1].out_sec", "value": 5.0}``（也支持整表替换
      ``{"path": "clips", "value": [...]}``）；
    - ``append``：``{"path": "clips", "op": "append", "value": {...}}``（目标必须是数组）；
    - ``remove``：``{"path": "subtitles.cues[3]", "op": "remove"}``（仅数组元素）；
    - ``move``：``{"path": "clips", "op": "move", "from": 0, "to": 2}``（数组重排）。
    """
    if not isinstance(edit, dict):
        raise ValidateErrorException("每条编辑必须是对象")
    op = str(edit.get("op") or "set").strip().lower()
    if op not in {"set", "append", "remove", "move", "materialize"}:
        raise ValidateErrorException(
            f"不支持的编辑操作：{op}（可选 set/append/remove/move/materialize）"
        )

    if op == "materialize":
        # 把脚本（plan.script）落成可渲染的 clips（2026-12-09 新增，单向 script→clips）。
        #
        # 为什么需要：脚本态草稿是规划层，素材补齐后必须能「一键落成可渲染计划」；
        # 让模型逐条 append clips 既啰嗦又容易漏 in_sec/out_sec（实测要 4 条 edit）。
        # 规则：只用 material.status ∈ {ready, needs_edit} 且有 document_id 的镜次，
        # 按顺序各取素材开头 duration_sec 秒（用户可能后续精调 in/out，这只是一个
        # 合理的默认起点）；缺素材的镜次跳过并在摘要里报出，不做静默丢弃。
        script = plan.get("script")
        if not isinstance(script, dict) or not script.get("shots"):
            raise ValidateErrorException("plan 里没有 script.shots，无法物化为 clips")
        clips: list[dict] = []
        skipped: list[str] = []
        for shot in script.get("shots") or []:
            if not isinstance(shot, dict):
                continue
            material = shot.get("material") if isinstance(shot.get("material"), dict) else {}
            status = str(material.get("status") or "").strip().lower()
            document_id = str(material.get("document_id") or "").strip()
            if status not in {"ready", "needs_edit"} or not document_id:
                skipped.append(f"第 {shot.get('index')} 镜")
                continue
            try:
                duration = float(shot.get("duration_sec") or 0)
            except (TypeError, ValueError):
                duration = 0.0
            if duration <= 0:
                skipped.append(f"第 {shot.get('index')} 镜（时长非法）")
                continue
            clip = {
                "document_id": document_id,
                "in_sec": 0.0,
                "out_sec": round(duration, 2),
            }
            subtitle = str(shot.get("subtitle") or "").strip()
            if subtitle:
                clip["caption"] = subtitle
            clips.append(clip)
        if not clips:
            raise ValidateErrorException(
                "没有可用素材的镜次（material.status 需为 ready/needs_edit 且有 document_id）"
            )
        plan["clips"] = clips
        # 物化后取消「纯脚本态」标记：它现在有真实 clips 了
        script["only"] = False
        summary = f"按脚本物化 {len(clips)} 段 clips（各取素材开头时长）"
        if skipped:
            summary += f"；跳过缺素材的 {len(skipped)} 镜：{'、'.join(skipped[:5])}"
        return summary

    # 其余操作都需要 path
    segments = _parse_edit_path(edit.get("path"))

    if op == "append":
        array = _resolve_value(plan, segments)
        if not isinstance(array, list):
            raise ValidateErrorException(
                f"append 的目标必须是数组：{_format_path(segments)}"
            )
        array.append(copy.deepcopy(edit.get("value")))
        return f"{_format_path(segments)}：新增一项（共 {len(array)} 项）"

    if op == "move":
        array = _resolve_value(plan, segments)
        if not isinstance(array, list) or not array:
            raise ValidateErrorException(
                f"move 的目标必须是非空数组：{_format_path(segments)}"
            )
        try:
            frm = int(edit.get("from"))
            to = int(edit.get("to"))
        except (TypeError, ValueError):
            raise ValidateErrorException("move 需要整数 from 与 to") from None
        if not (0 <= frm < len(array)) or not (0 <= to < len(array)):
            raise ValidateErrorException(
                f"move 索引超出范围（0–{len(array) - 1}）：from={frm} to={to}"
            )
        if frm == to:
            return f"{_format_path(segments)}：位置未变"
        item = array.pop(frm)
        array.insert(to, item)
        return f"{_format_path(segments)}：第 {frm + 1} 项移到第 {to + 1} 位"

    parent, leaf = _get_leaf_parent(plan, segments)

    if op == "remove":
        if leaf[0] != "idx":
            raise ValidateErrorException(
                "remove 仅支持删除数组元素（如 subtitles.cues[2]）；删字段请用 set 置空"
            )
        removed = parent.pop(leaf[1])
        return f"{_format_path(segments)}：已删除（{_brief(removed)}）"

    # set
    value = copy.deepcopy(edit.get("value"))
    if leaf[0] == "key":
        old = parent.get(leaf[1])
        parent[leaf[1]] = value
    else:
        old = parent[leaf[1]]
        parent[leaf[1]] = value
    return f"{_format_path(segments)}：{_brief(old)} → {_brief(value)}"


def summarize_plan(plan: dict) -> str:
    """把 plan 汇总成一句人话（工作台顶部与小钰复述共用）。"""
    plan = plan or {}
    clips = plan.get("clips") or []
    total_sec = 0.0
    for clip in clips:
        if not isinstance(clip, dict):
            continue
        start = float(clip.get("in_sec") or 0.0)
        end = clip.get("out_sec")
        speed = float(clip.get("speed") or 1.0) or 1.0
        if end is not None and float(end) > start:
            total_sec += (float(end) - start) / speed
    parts: list[str] = [f"{len(clips)} 段 · 约 {total_sec:.1f} 秒"]

    cues = (plan.get("subtitles") or {}).get("cues") or []
    if cues:
        has_title = any(str(c.get("role") or "") == "title" for c in cues if isinstance(c, dict))
        parts.append(f"字幕 {len(cues)} 条" + ("（含开场大标题）" if has_title else ""))
    else:
        parts.append("无字幕")

    overlays = plan.get("overlays") or []
    if overlays:
        parts.append(f"画中画/贴纸 {len(overlays)} 处")

    bgm = (plan.get("audio") or {}).get("bgm")
    if bgm:
        gain = bgm.get("gain_db", -18)
        parts.append(f"BGM {gain}dB" + ("（自动压低原声）" if bgm.get("duck", True) else ""))
    else:
        parts.append("无 BGM")

    grades = {
        str(c.get("grade") or "none") for c in clips if isinstance(c, dict)
    }
    if len(grades) == 1 and "none" not in grades:
        parts.append(f"调色 {next(iter(grades))}")
    return "；".join(parts)


@inject
@dataclass
class VideoDraftService(BaseService):
    """出片草稿存取与渲染编排。"""

    def __init__(self, db: SQLAlchemy = None):
        self.db = db

    # ── 引用补齐（单一实现：创建 / 编辑 / 渲染三处共用） ────────────── #

    def fill_missing_item_knowledge_base(self, plan: dict, default_kb: str = "") -> None:
        """补齐 plan 里**缺失**的 items 级 knowledge_base_id（原地修改）。

        引用点：clips / overlays / audio.bgm。模型手写计划时常漏 items 级 kb
        （2026-10-16 实测：画中画 overlay 缺 kb → 渲染报「缺少知识库信息」、草稿置
        failed）。补齐优先级：① 按 document_id 查素材**真实归属**——跨库混用是常态
        （实测同一草稿 clip 在「抄经佛歌素材库」而画中画在「视频创作素材」库），用单一
        默认库猜测注入会注错；② 查不到（非 UUID / 已删除）时退 ``default_kb``。
        """
        refs: list[dict] = [x for x in (plan.get("clips") or []) if isinstance(x, dict)]
        refs.extend(x for x in (plan.get("overlays") or []) if isinstance(x, dict))
        bgm = (plan.get("audio") or {}).get("bgm")
        if isinstance(bgm, dict):
            refs.append(bgm)

        fallback = str(default_kb or "").strip()
        for item in refs:
            if str(item.get("knowledge_base_id") or "").strip():
                continue
            kb = ""
            try:
                doc_uuid = UUID(str(item.get("document_id") or "").strip())
            except (ValueError, TypeError, AttributeError):
                doc_uuid = None
            if doc_uuid is not None:
                doc = self.get(KnowledgeDocument, doc_uuid)
                if doc is not None:
                    kb = str(doc.knowledge_base_id or "")
            item["knowledge_base_id"] = kb or fallback

    # ── 读取 ──────────────────────────────────────────────────────────── #

    def get_owned_row(self, *, account_id: Any, draft_id: Any) -> VideoDraft:
        """取本人草稿行；不存在/非本人 → 404（不泄漏他人草稿存在性）。"""
        row = (
            self.db.session.query(VideoDraft)
            .filter(
                VideoDraft.id == draft_id,
                VideoDraft.owner_account_id == account_id,
            )
            .one_or_none()
        )
        if row is None:
            raise NotFoundException("出片草稿不存在")
        return row

    def _rendered_playback_url(self, draft: VideoDraft) -> str:
        """成片的播放直链（无成片/本地库/解析失败一律返回空串，不抛异常）。

        复用 `KnowledgeBaseService._enrich_document_previews`（知识库列表的同一注入器），
        避免「草稿详情另写一套 URL 拼装」。
        """
        if not draft.rendered_document_id or not draft.owner_account_id:
            return ""
        try:
            # 经 DI 容器取服务（KnowledgeBaseService 有多个注入依赖，不可直接构造）；
            # 直链注入复用知识库列表的同一实现（单一权威，不另写一套 URL 拼装）
            from app.http.module import injector
            from internal.service.knowledge_base_service import KnowledgeBaseService

            service = injector.get(KnowledgeBaseService)
            document = (
                self.db.session.query(KnowledgeDocument)
                .filter(
                    KnowledgeDocument.id == draft.rendered_document_id,
                    KnowledgeDocument.owner_account_id == draft.owner_account_id,
                )
                .one_or_none()
            )
            if document is None:
                return ""
            service._enrich_document_previews([document])
            return str(getattr(document, "playback_url", "") or "")
        except Exception:  # noqa: BLE001 - 直链是附加信息，失败不影响草稿载荷
            logger.warning("成片播放直链解析失败 draft=%s", draft.id, exc_info=True)
            return ""

    def build_payload(
        self, draft: VideoDraft, *, include_revisions: bool = False
    ) -> dict[str, Any]:
        """草稿的对外载荷（工具返回 / HTTP 响应共用）。"""
        plan = draft.plan or {}
        payload: dict[str, Any] = {
            "draft_id": str(draft.id),
            "title": draft.title or "",
            "version": int(draft.version or 1),
            "status": draft.status or "draft",
            "plan": plan,
            "summary": summarize_plan(plan),
            "rendered_document_id": (
                str(draft.rendered_document_id) if draft.rendered_document_id else ""
            ),
            "rendered_local_path": draft.rendered_local_path or "",
            # 成片的可播放/可下载直链：**已渲染的草稿必须有它**。
            # 2026-10-19 实测缺陷：载荷只给 document_id（云端库时连本地路径都没有），
            # Agent 想核验成片时长时无从下手，转而用终端在**磁盘上全盘 find *.mp4**、
            # 甚至按字节大小反查文件——13 分钟被搜盘耗尽，最终「未获确证」。
            # 复用知识库同一注入器（单一权威），本地库拿不到直链时留空。
            "rendered_url": self._rendered_playback_url(draft),
            "last_error": draft.last_error or "",
            "source_conversation_id": (
                str(draft.source_conversation_id) if draft.source_conversation_id else ""
            ),
            "created_at": datetime_to_timestamp(draft.created_at),
            "updated_at": datetime_to_timestamp(draft.updated_at),
        }
        if include_revisions:
            revisions = (
                self.db.session.query(VideoDraftRevision)
                .filter(VideoDraftRevision.draft_id == draft.id)
                .order_by(VideoDraftRevision.version.desc())
                .limit(_MAX_REVISION_HISTORY)
                .all()
            )
            payload["revisions"] = [
                {
                    "version": int(item.version or 0),
                    "change_summary": item.change_summary or "",
                    "edited_by": item.edited_by or "agent",
                    "created_at": datetime_to_timestamp(item.created_at),
                }
                for item in revisions
            ]
        return payload

    def list_payloads(
        self,
        *,
        account_id: Any,
        status: str = "",
        limit: int = 50,
        conversation_id: Any = None,
    ) -> list[dict[str, Any]]:
        """草稿列表。

        ``conversation_id`` 有值时只返回该会话创建的草稿——工作台按会话隔离，
        不允许把其他会话的旧草稿带进当前会话。
        """
        query = self.db.session.query(VideoDraft).filter(
            VideoDraft.owner_account_id == account_id
        )
        normalized_conversation_id = str(conversation_id or "").strip()
        if normalized_conversation_id:
            try:
                conversation_uuid = UUID(normalized_conversation_id)
            except (TypeError, ValueError, AttributeError):
                raise ValidateErrorException("conversation_id 不合法")
            query = query.filter(
                VideoDraft.source_conversation_id == conversation_uuid
            )
        normalized_status = str(status or "").strip()
        if normalized_status:
            if normalized_status not in DRAFT_STATUSES:
                raise ValidateErrorException(
                    f"未知状态：{normalized_status}（可选 {'/'.join(DRAFT_STATUSES)}）"
                )
            query = query.filter(VideoDraft.status == normalized_status)
        rows = query.order_by(VideoDraft.updated_at.desc()).limit(max(1, min(int(limit or 50), 100))).all()
        return [self.build_payload(row) for row in rows]

    # ── 写入 ──────────────────────────────────────────────────────────── #

    def create_draft(
        self,
        *,
        account_id: Any,
        title: str = "",
        plan: dict | None = None,
        knowledge_base_id: str = "",
        source_conversation_id: Any = None,
        source_message_id: Any = None,
    ) -> dict[str, Any]:
        """创建草稿。

        ``knowledge_base_id`` 会注入到各 clip / bgm / overlay 的空缺 knowledge_base_id 上，
        使 plan **自包含**（草稿可独立渲染，不依赖创建时的上下文）。
        """
        if not isinstance(plan, dict) or not plan:
            raise ValidateErrorException("plan 不能为空（至少需要 clips 或 script）")
        candidate = copy.deepcopy(plan)
        self.fill_missing_item_knowledge_base(candidate, knowledge_base_id)

        try:
            # 草稿允许「只有脚本、没有 clips」的规划态（script.only=true）：
            # 用户先看分镜、确认后再补素材是正确链路（2026-12-09 用户要求）。
            # 出片路径（video_finish）仍必须严格——没有素材必然渲染失败。
            normalized = normalize_plan(candidate, allow_script_only=True)
        except ValueError as exc:
            raise ValidateErrorException(f"编辑计划不合法：{exc}")

        row = self.create(
            VideoDraft,
            owner_account_id=account_id,
            title=str(title or "").strip() or str(normalized.get("output", {}).get("name") or "") or "未命名成片",
            plan=normalized,
            version=1,
            status="draft",
            source_conversation_id=source_conversation_id,
            source_message_id=source_message_id,
        )
        self.create(
            VideoDraftRevision,
            draft_id=row.id,
            version=1,
            plan=copy.deepcopy(normalized),
            change_summary="创建草稿",
            edited_by="agent",
        )
        # 写后重查：BaseService 的提交会 remove scoped session，旧实例可能已 detached/expired
        # （与 11F.2「改状态前必须重新查询作业对象」同源教训）
        return self.build_payload(self.get_owned_row(account_id=account_id, draft_id=row.id))

    def apply_edits(
        self,
        *,
        account_id: Any,
        draft_id: Any,
        edits: list[dict[str, Any]],
        edited_by: str = "agent",
        change_summary: str = "",
    ) -> dict[str, Any]:
        """应用路径编辑 → normalize_plan 校验 → 版本 +1 + 生成 revision。"""
        draft = self.get_owned_row(account_id=account_id, draft_id=draft_id)
        if draft.status == "rendering":
            raise ValidateErrorException("该草稿正在渲染中，请等渲染完成后再编辑")
        if not isinstance(edits, list) or not edits:
            raise ValidateErrorException("edits 不能为空")
        if len(edits) > _MAX_EDITS_PER_CALL:
            raise ValidateErrorException(f"单次编辑最多 {_MAX_EDITS_PER_CALL} 条")

        candidate = copy.deepcopy(draft.plan or {})
        summaries: list[str] = []
        for index, edit in enumerate(edits):
            try:
                summaries.append(apply_edit_to_plan(candidate, edit))
            except ValidateErrorException as exc:
                raise ValidateErrorException(f"edits[{index}]：{exc}") from None

        # 模型新增的引用（如 append overlays）可能漏 items 级 kb：按素材真实归属补齐
        self.fill_missing_item_knowledge_base(candidate)

        try:
            # 编辑是草稿态操作：脚本态草稿（clips 为空 + script.only）必须可改，
            # 否则「先看脚本 → 逐镜调整 → 再补素材」的链路在第一步就断了
            # （2026-12-09 实测：脚本态草稿调 video_edit_draft 会报「至少需要一段 clips」）。
            normalized = normalize_plan(candidate, allow_script_only=True)
        except ValueError as exc:
            raise ValidateErrorException(f"编辑后的计划不合法：{exc}")

        new_version = int(draft.version or 1) + 1
        auto_summary = "；".join(summaries)
        final_summary = (str(change_summary or "").strip() or auto_summary)[:500]
        actor = "user" if str(edited_by) == "user" else "agent" if str(edited_by) == "agent" else "system"

        row = self.update(
            draft,
            plan=normalized,
            version=new_version,
            # 编辑后回到可编辑态（已渲染的成片仍在成品库，不回滚）
            status="draft" if draft.status in ("rendered", "failed") else draft.status,
            last_error="",
        )
        self.create(
            VideoDraftRevision,
            draft_id=row.id,
            version=new_version,
            plan=copy.deepcopy(normalized),
            change_summary=final_summary,
            edited_by=actor,
        )
        refreshed = self.get_owned_row(account_id=account_id, draft_id=row.id)
        return {"draft": self.build_payload(refreshed), "change_summary": final_summary}

    def rollback(
        self, *, account_id: Any, draft_id: Any, version: int
    ) -> dict[str, Any]:
        """回滚到某历史版本（生成**新版本**，不删历史——轨迹保留）。"""
        draft = self.get_owned_row(account_id=account_id, draft_id=draft_id)
        if draft.status == "rendering":
            raise ValidateErrorException("该草稿正在渲染中，请等渲染完成后再回滚")
        try:
            target_version = int(version)
        except (TypeError, ValueError):
            raise ValidateErrorException("version 必须是整数") from None
        revision = (
            self.db.session.query(VideoDraftRevision)
            .filter(
                VideoDraftRevision.draft_id == draft.id,
                VideoDraftRevision.version == target_version,
            )
            .one_or_none()
        )
        if revision is None:
            raise NotFoundException(f"草稿没有 v{target_version} 版本")
        try:
            normalized = normalize_plan(copy.deepcopy(revision.plan or {}))
        except ValueError as exc:
            raise ValidateErrorException(f"历史版本计划不合法：{exc}")

        new_version = int(draft.version or 1) + 1
        row = self.update(
            draft,
            plan=normalized,
            version=new_version,
            status="draft" if draft.status in ("rendered", "failed") else draft.status,
            last_error="",
        )
        self.create(
            VideoDraftRevision,
            draft_id=row.id,
            version=new_version,
            plan=copy.deepcopy(normalized),
            change_summary=f"回滚到 v{target_version}",
            edited_by="system",
        )
        return self.build_payload(self.get_owned_row(account_id=account_id, draft_id=row.id))

    # ── 渲染 ──────────────────────────────────────────────────────────── #

    def start_render(
        self, *, account: Any, draft_id: Any, device_id: str = ""
    ) -> dict[str, Any]:
        """**提交**草稿渲染：校验 → 置 rendering → 派发 Celery → 立即返回（不等待）。

        渲染在用户桌面端执行（分钟级），服务端不再同步阻塞（历史缺陷：同步等待
        62s+，前端统一超时 100s；并发渲染会占满 API 线程）。进度看
        ``draft.status``（rendering → rendered/failed）；任务体见
        ``internal/task/video_edit_tasks.render_video_draft_task``。
        状态机保证同一草稿同时只有一个渲染（rendering 中拒绝重复提交）。

        `device_id`：从 Agent 工具调用时由 ExecutionTarget 注入，Celery 任务据此
        恢复「只走指定设备」；工作台直调时为空的 legacy 路径，保留默认设备解析。
        """
        draft = self.get_owned_row(account_id=account.id, draft_id=draft_id)
        if draft.status == "rendering":
            raise ValidateErrorException("该草稿正在渲染中，请稍候")
        # 脚本缺口校验（前置，防呆）：脚本态草稿或有缺镜时立刻拒绝，
        # 不等到 Celery 任务里才失败（用户点「渲染」后应立刻收到可读原因）
        gap_error = self._script_gap_error(dict(draft.plan or {}))
        if gap_error:
            raise ValidateErrorException(gap_error)
        if not str(device_id or "").strip() and draft.source_conversation_id:
            # 工作台手动渲染：沿用来源会话的执行位置，避免云端会话又隐式挑默认设备。
            conversation = self.get(Conversation, draft.source_conversation_id)
            target = (
                ExecutionTarget.from_conversation(conversation)
                if conversation is not None
                else None
            )
            if target is not None and target.is_cloud:
                from internal.service.desktop_bridge_resolver import (
                    CLOUD_DEVICE_REQUIRED_MESSAGE,
                )

                raise ValidateErrorException(CLOUD_DEVICE_REQUIRED_MESSAGE)
            if target is not None:
                device_id = target.device_id
        self.update(draft, status="rendering", last_error="")

        # 延迟导入：服务层 import 期不引入 Celery 任务链
        from internal.task.video_edit_tasks import render_video_draft_task

        render_video_draft_task.delay(
            str(draft.id), str(account.id), device_id=str(device_id or "")
        )

        refreshed = self.get_owned_row(account_id=account.id, draft_id=draft_id)
        return {"queued": True, "draft": self.build_payload(refreshed)}

    def _script_gap_error(self, plan: dict) -> str:
        """渲染前的「脚本缺口」校验：返回可读错误串，无缺口返回空串。

        ## 为什么必须在渲染前拦（2026-12-09 用户要求）

        脚本态草稿（`plan.script.only=true` + 空 clips）是规划层，不能直接渲染；
        即使有 clips，脚本里标了 `needs_generate`/`missing` 的镜次也说明素材没齐。
        渲染前明确报出「还有 N 镜缺素材」，比让 ffmpeg 跑一半失败、或静默出一条
        缺镜的成片要好（后者用户看不出来）。

        判据只看 script（存在 `script` 字段时才校验），历史草稿没有 script 不受影响。
        """
        script = (plan or {}).get("script")
        if not isinstance(script, dict):
            return ""
        shots = script.get("shots") or []
        if not isinstance(shots, list) or not shots:
            return ""
        missing: list[str] = []
        for shot in shots:
            if not isinstance(shot, dict):
                continue
            material = shot.get("material") if isinstance(shot.get("material"), dict) else {}
            status = str(material.get("status") or "").strip().lower()
            if status in {"needs_generate", "missing"}:
                label = str(shot.get("visual") or f"第 {shot.get('index')} 镜").strip()
                missing.append(f"第 {shot.get('index')} 镜（{label[:20]}）")
        if not missing:
            # 全 ready 但仍是脚本态（clips 为空）：不是「缺素材」，而是「还没物化」——
            # 也必须拦，否则渲染引擎会因空 clips 报一句无法理解的错
            if not (plan or {}).get("clips"):
                return (
                    "这条草稿还是脚本态（clips 为空），素材都已就位但还没落成剪辑计划。"
                    "请先调 video_edit_draft(op='materialize') 按脚本生成 clips，再渲染。"
                )
            return ""
        clips_count = len((plan or {}).get("clips") or [])
        if clips_count == 0:
            return (
                f"这条草稿还是脚本态（clips 为空），有 {len(missing)} 镜缺素材："
                + "、".join(missing[:5])
                + ("…" if len(missing) > 5 else "")
                + "。先把素材补齐并生成 clips 再渲染。"
            )
        return (
            f"脚本里仍有 {len(missing)} 镜素材没就位："
            + "、".join(missing[:5])
            + ("…" if len(missing) > 5 else "")
            + "。请先补这些镜头，或把它们从脚本里去掉，再渲染。"
        )

    def execute_render(self, *, account: Any, draft_id: Any) -> dict[str, Any]:
        """**执行**草稿渲染（Celery 任务体调用；不供 HTTP 直接调用）。

        与 ``video_finish`` 工具共用 ``render_finish_plan``（渲染引擎唯一）。
        不抛异常：失败把可读原因写入 ``draft.last_error`` 并置 failed。
        允许重入（status 已是 rendering 也可执行）——acks_late 重投场景下
        渲染本身幂等（重复执行覆盖成片），status 校验由 start_render 把关。
        """
        from .video_edit_service import VideoEditService

        draft = self.get_owned_row(account_id=account.id, draft_id=draft_id)

        # 渲染前自愈：历史草稿可能缺 items 级 kb（旧创建路径漏注入）——按素材真实归属
        # 补齐后渲染（不落库：自愈只补缺失引用字段，不改变用户可见的编辑语义）
        render_plan = copy.deepcopy(draft.plan or {})
        self.fill_missing_item_knowledge_base(render_plan)

        # 脚本缺口校验（防呆）：脚本态/素材未齐时明确拒绝，不产出缺镜成片
        gap_error = self._script_gap_error(render_plan)
        if gap_error:
            self.update(draft, status="failed", last_error=gap_error[:1000])
            refreshed = self.get_owned_row(account_id=account.id, draft_id=draft_id)
            return {
                "render": {"ok": False, "error": gap_error},
                "draft": self.build_payload(refreshed),
            }

        result = VideoEditService().render_finish_plan(
            account=account,
            knowledge_base_id="",  # plan 自包含（创建时已注入缺省知识库）
            plan=render_plan,
            name=draft.title or "",
        )

        if result.get("ok"):
            self.update(
                draft,
                status="rendered",
                rendered_document_id=result.get("document_id") or None,
                rendered_local_path=str(result.get("local_path") or ""),
                last_error="",
            )
        else:
            self.update(
                draft,
                status="failed",
                last_error=str(result.get("error") or "渲染失败")[:1000],
            )
        refreshed = self.get_owned_row(account_id=account.id, draft_id=draft_id)
        return {"render": result, "draft": self.build_payload(refreshed)}
