"""媒体资产（原文保真层）：图片完整描述 / 音频全文 / 视频时间轴的存储与读取。

为什么单独一层
--------------
记忆正文只放摘要参与召回；追问「视频里第 3 分钟讲了什么」时必须读原文，
否则模型只能编。资产按需读取，不参与每轮召回（避免上下文膨胀）。

检索口径
--------
- 浅检索：正常记忆召回命中摘要；
- 深检索：``read()`` 按 media_id + 时间段切片，或按 query 对时间轴段打分取 topN。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional
from uuid import uuid4

from injector import inject
from pkg.sqlalchemy import SQLAlchemy

from internal.entity.memory_owner_entity import MemoryOwnerKey
from internal.model.knowledge import MemoryMediaAsset

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]")

# 用户问法里出现这些词时，优先对应类型的资产（"那个视频"不该命中图片）
_KIND_HINTS = {
    "video": ("视频", "预告片", "动画", "录像", "片子"),
    "audio": ("录音", "语音", "音频", "播客", "磁带"),
    "image": ("图片", "照片", "截图", "画面", "图里"),
}


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in _TOKEN_RE.findall(str(text or ""))}


def _overlap_score(query: str, text: str) -> float:
    """轻量相关性：查询词的命中比例（避免为读时间轴再启动一次 embedding 服务）。"""
    query_tokens = _tokens(query)
    if not query_tokens:
        return 0.0
    text_tokens = _tokens(text)
    return len(query_tokens & text_tokens) / len(query_tokens)


class MediaMemoryService:
    @inject
    def __init__(self, db: SQLAlchemy):
        self.db = db

    # ------------------------------------------------------------------
    def save_assets(
        self,
        *,
        owner_key: MemoryOwnerKey,
        memory_id: Optional[str],
        assets: list[dict],
    ) -> list[str]:
        """落库媒体资产并回填 memory_id，返回资产 id 列表（失败逐条跳过）。"""
        saved: list[str] = []
        owner_columns = owner_key.pg_kwargs()
        for asset in assets or []:
            asset_id = str(asset.get("id") or uuid4())
            try:
                # SAVEPOINT 隔离：单条失败不连带回滚同批已成功的资产
                # （2026-11-28 审计：此前 rollback 会把前序 flush 的行丢光）。
                with self.db.session.begin_nested():
                    row = MemoryMediaAsset(
                        id=asset_id,
                        **owner_columns,
                        memory_id=str(memory_id) if memory_id else None,
                        kind=str(asset.get("kind") or "image"),
                        url=str(asset.get("url") or ""),
                        duration_sec=float(asset["duration"]) if asset.get("duration") else None,
                        summary=str(asset.get("summary") or ""),
                        detail_text=str(asset.get("detail_text") or ""),
                        transcript=str(asset.get("transcript") or ""),
                        timeline=list(asset.get("timeline") or []),
                    )
                    self.db.session.add(row)
                    self.db.session.flush()
                saved.append(asset_id)
            except Exception:
                logger.warning("媒体资产落库失败（跳过该条）", exc_info=True)
        try:
            self.db.session.commit()
        except Exception:
            logger.warning("媒体资产提交失败", exc_info=True)
            self.db.session.rollback()
        return saved

    # ------------------------------------------------------------------
    def read(
        self,
        *,
        owner_key: MemoryOwnerKey,
        query: str = "",
        media_id: str = "",
        start_sec: float | None = None,
        end_sec: float | None = None,
        limit: int = 3,
    ) -> dict:
        """读取媒体资产：无 id 先定位资产，有 id 按时间段/问题取原文。"""
        asset = self._locate(owner_key, media_id=media_id, query=query)
        if asset is None:
            return {"found": False, "error": "未找到匹配的媒体资产"}

        # 源记忆已删除/失效时不可读：否则「删除记忆」会被资产读取绕过
        # （2026-11-28 审计 P1：软删/硬删/GDPR 都不清这张表）。
        if asset.memory_id:
            from internal.model.knowledge import UserMemory

            alive = (
                self.db.session.query(UserMemory.id)
                .filter(
                    UserMemory.id == asset.memory_id,
                    UserMemory.status == "active",
                )
                .first()
            )
            if alive is None:
                return {"found": False, "error": "源记忆已删除或失效"}

        timeline = list(asset.timeline or [])
        picked = timeline
        if start_sec is not None or end_sec is not None:
            low = float(start_sec or 0.0)
            high = float(end_sec) if end_sec is not None else float("inf")
            picked = [
                item
                for item in timeline
                if float(item.get("start") or 0) < high
                and float(item.get("end") or 0) > low
            ]
        elif query and timeline:
            scored = sorted(
                (
                    (
                        _overlap_score(
                            query,
                            f"{item.get('caption') or ''} {item.get('transcript') or ''}",
                        ),
                        item,
                    )
                    for item in timeline
                ),
                key=lambda pair: pair[0],
                reverse=True,
            )
            picked = [item for score, item in scored[:limit] if score > 0] or picked[:limit]

        return {
            "found": True,
            "media_id": str(asset.id),
            "kind": asset.kind,
            "url": asset.url,
            "duration_sec": asset.duration_sec,
            "summary": asset.summary,
            "detail_text": asset.detail_text,
            "transcript": asset.transcript,
            "timeline": picked,
            "timeline_total": len(timeline),
        }

    def _locate(
        self, owner_key: MemoryOwnerKey, *, media_id: str, query: str
    ) -> MemoryMediaAsset | None:
        base = self.db.session.query(MemoryMediaAsset)
        if owner_key.owner_account_id is not None:
            base = base.filter(
                MemoryMediaAsset.owner_account_id == owner_key.owner_account_id
            )
        elif owner_key.owner_admin_user_id is not None:
            base = base.filter(
                MemoryMediaAsset.owner_admin_user_id == owner_key.owner_admin_user_id
            )
        else:
            return None

        if media_id:
            return base.filter(MemoryMediaAsset.id == media_id).one_or_none()

        candidates: list[MemoryMediaAsset] = (
            base.order_by(MemoryMediaAsset.created_at.desc()).limit(30).all()
        )
        if not candidates:
            return None
        if not query:
            return candidates[0]

        # 用户明确说「录音/视频/照片」时先按类型收窄候选：
        # 只靠文字重叠会被其他资产的通用词（画面/说话）带偏。
        query_kind = next(
            (
                kind
                for kind, hints in _KIND_HINTS.items()
                if any(hint in query for hint in hints)
            ),
            "",
        )
        if query_kind:
            typed = [asset for asset in candidates if str(asset.kind or "") == query_kind]
            if typed:
                candidates = typed

        return max(
            candidates,
            key=lambda asset: _overlap_score(
                query, f"{asset.summary} {asset.detail_text}"
            ),
        )

    # ------------------------------------------------------------------
    def list_recent(self, *, owner_key: MemoryOwnerKey, limit: int = 5) -> list[dict]:
        base = self.db.session.query(MemoryMediaAsset)
        if owner_key.owner_account_id is not None:
            base = base.filter(
                MemoryMediaAsset.owner_account_id == owner_key.owner_account_id
            )
        rows = base.order_by(MemoryMediaAsset.created_at.desc()).limit(limit).all()
        return [
            {
                "media_id": str(row.id),
                "kind": row.kind,
                "summary": row.summary[:200],
                "duration_sec": row.duration_sec,
            }
            for row in rows
        ]
