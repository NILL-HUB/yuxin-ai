import logging
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from injector import inject
from langchain_core.documents import Document as LCDocument
from sqlalchemy import func

from internal.core.file_extractor import FileExtractor
from internal.core.ports.storage_port import ObjectStoragePort
from internal.core.vision.frame_sampling import plan_l2_windows
from internal.core.vision.vision_invoke import path_to_data_uri, probe_duration_sec
from internal.entity.dataset_entity import DocumentStatus, SegmentStatus
from internal.entity.knowledge_entity import DocumentMediaType
from internal.exception import ConflictException, FailException, NotFoundException
from internal.model import KnowledgeDocument, KnowledgeSegment, UploadFile
from internal.service.embeddings_service import EmbeddingsService
from internal.service.jieba_service import JiebaService
from internal.service.knowledge_media_extractor_service import MediaSegment, KnowledgeMediaExtractorService
from internal.service.knowledge_vector_service import KnowledgeVectorService
from internal.service.visual_embedding_service import VisualEmbeddingService
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

_L2_FRAME_PROMPT = (
    "这是视频的一个关键帧。请做更详尽的画面分析：画面主体与动作、场景环境、"
    "镜头类型与构图、配色与光线、画面中出现的所有文字（OCR），"
    "以及该画面可能对应的剧情/叙事作用。用结构化中文段落输出。"
)

logger = logging.getLogger(__name__)

# L2 密抽窗口的临时子目录名
_L2_WINDOW_DIR = "l2_windows"

# L2 状态机僵尸判定阈值：`tier2.status=running` 超过该时长视为上次执行已中断
# （Celery worker 重启/任务丢失），允许重新触发。窗口化密抽本身只在命中帧附近
# 0.5 秒/帧抽样，正常远小于该阈值；阈值用于防止状态机永久卡死。
_L2_RUNNING_STALE_MINUTES = 30


def _parse_l2_started_at(value) -> datetime | None:
    """解析 `parse_profile.tier2.started_at`（ISO 字符串），失败返回 None。"""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def ensure_l2_triggerable(parse_profile: dict | None, document_id) -> None:
    """L2 触发前置校验（单一权威，接口层与任务层共用）。

    - 上一次 `running` 未超 `_L2_RUNNING_STALE_MINUTES` → 抛 ConflictException（409），
      防止用户重复点击/两个任务并发抽帧互相清理产物；
    - `running` 超时或缺 `started_at`（本字段引入前的旧记录 / Celery 重启导致任务丢失）
      → 打 WARNING 视为僵尸，允许继续执行（自愈）。

    接口层（`KnowledgeBaseService.trigger_document_l2`）在派发前调用，保证用户
    立即得到「正在进行中」的明确反馈；任务层（`build_document_l2`）再调用一次兜底，
    防止绕过接口直接派发。
    """
    previous = (parse_profile or {}).get("tier2") or {}
    if previous.get("status") != "running":
        return
    started_at = _parse_l2_started_at(previous.get("started_at"))
    if started_at is None:
        logger.warning(
            "L2 状态机自愈：running 缺少 started_at，视为僵尸状态重新执行 document_id=%s",
            document_id,
        )
        return
    age = datetime.now(timezone.utc) - started_at
    if age < timedelta(minutes=_L2_RUNNING_STALE_MINUTES):
        raise ConflictException("L2 深度解析正在进行中，请稍后再试")
    logger.warning(
        "L2 状态机自愈：上次 running 已超时 %.1f 分钟（阈值 %s），重新执行 document_id=%s",
        age.total_seconds() / 60,
        _L2_RUNNING_STALE_MINUTES,
        document_id,
    )

# 默认的处理规则（文档分割与预处理配置）
_DEFAULT_PROCESS_RULE = {
    "mode": "custom",
    "rule": {
        "pre_process_rules": [
            {"id": "remove_extra_space", "enabled": True},
            {"id": "remove_url_and_email", "enabled": True},
        ],
        "segment": {
            "separators": [
                # Markdown 标题边界优先：真实用户常上传规格书/合同/论文，按「## 第N章」
                # 切分才能让检索定位到章，而不是把 2 章塞进同一个 500 字符段
                # （2026-11-21 实测：20 章规格书切成 10 段，「REQ-005 几天」命中第 17 章）。
                r"\n#{1,6}\s",
                "\n\n",
                "\n",
                "。|！|？",
                r"\.\s|\!\s|\?\s",
                r"；|;\s",
                r"，|,\s",
                " ",
                ""
            ],
            # 320 而非 500：真实文档（规格书/合同/论文）的「条款/章节」通常 200~300 字符，
            # 500 会把相邻两章挤进同一段，检索到"第5章"实际返回第5+6章、目标编号被淹没
            # （2026-11-21 实测：20 章规格书 500 字/段命中率 0/4，调小后按章命中）。
            "chunk_size": 320,
            "chunk_overlap": 40,
        }
    }
}


# Markdown 块级切分用正则：
# - 围栏块（``` / ~~~）与表格行必须在同一分段内，不能在内部切断；
# - 标题作为块边界，避免标题与正文被拆到两段。
_MARKDOWN_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})(.*)$")
_MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_MARKDOWN_TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$",
)


@inject
@dataclass
class KnowledgeIndexingService(BaseService):
    db: SQLAlchemy
    file_extractor: FileExtractor
    embeddings_service: EmbeddingsService
    jieba_service: JiebaService
    knowledge_vector_service: KnowledgeVectorService
    media_extractor: KnowledgeMediaExtractorService
    # 关键帧视觉向量与帧文件下载；缺省为 None 时跳过视觉索引（向后兼容）。
    # 与 rerank_service 同范式：具体类型标注 + None 默认值，injector 仍会注入。
    visual_embedding_service: VisualEmbeddingService = None
    cos_service: ObjectStoragePort = None

    def build_document(self, document_id: UUID, account) -> None:
        document = self.get(KnowledgeDocument, document_id)
        if document is None:
            raise NotFoundException("知识库文档不存在")

        # update() 会 detach 实例，先快照失败上报所需字段（避免 DetachedInstanceError）
        document_snapshot = {
            "id": document.id,
            "owner_account_id": getattr(document, "owner_account_id", None),
            "name": getattr(document, "name", ""),
            "knowledge_base_id": getattr(document, "knowledge_base_id", None),
        }
        # 文档解析由用户上传/重解析触发（用户主动操作）：归用户承担并绑定文档活动；
        # 无归属账号的文档按平台成本事件记账（不误扣任何用户）。
        from internal.service.model_failover_context import (
            reset_model_failover_context,
            set_model_failover_context,
        )

        _owner = document_snapshot.get("owner_account_id")
        _scope_token = set_model_failover_context(
            account_id=_owner,
            invoke_from="knowledge_indexing",
            entrypoint="knowledge_document_indexing",
            trigger_kind="user_action" if _owner else "platform",
            activity_kind="knowledge_document",
            activity_id=str(document_id),
        )

        try:
            self.update(
                document,
                status=DocumentStatus.PARSING.value,
            )

            media_type = getattr(document, "media_type", None) or DocumentMediaType.DOCUMENT.value
            if media_type != DocumentMediaType.DOCUMENT.value:
                logger.info("开始解析多模态素材 document_id=%s media_type=%s", document_id, media_type)
                self._build_media_document(document)
            else:
                logger.info("开始解析知识库文档 document_id=%s", document_id)
                reused = self._reuse_text_segments(document)
                if reused is not None:
                    source_document_id, lc_segments = reused
                    logger.info(
                        "知识库文档复用跨库解析结果 document_id=%s source_document_id=%s",
                        document_id,
                        source_document_id,
                    )
                else:
                    lc_documents = self._parsing(document)

                    # 重解析/重试时必须先清掉旧分段（含向量）：否则每轮都会追加一份
                    # 重复分段，并把旧向量留在维度分表里（检索出现重复命中）。
                    self._clear_existing_text_segments(document)

                    logger.info("开始分割知识库文档 document_id=%s", document_id)
                    lc_segments = self._splitting(document, lc_documents)

                logger.info("开始构建知识库索引 document_id=%s", document_id)
                self._indexing(document, lc_segments)

                logger.info("开始完成知识库文档索引 document_id=%s", document_id)
                self._completed(document, lc_segments)
            logger.info("知识库文档处理完成 document_id=%s", document_id)

        except Exception as e:
            logger.exception("构建知识库文档发生错误 document_id=%s 错误信息:%s", document_id, str(e))
            self.update(
                document,
                status=DocumentStatus.ERROR.value,
                error=str(e),
            )
            self._report_index_failure(document_snapshot, str(e))
        finally:
            if _scope_token is not None:
                reset_model_failover_context(_scope_token)

    def _report_index_failure(self, snapshot: dict, error: str) -> None:
        """解析失败写一条主动动态（best-effort，通知不得影响索引用例与主流程）。"""
        try:
            account_id = snapshot.get("owner_account_id")
            if not account_id:
                return

            from internal.extension.redis_extension import redis_client
            from internal.service.proactive_event_service import ProactiveEventService

            ProactiveEventService(db=self.db, redis_client=redis_client).run_source(
                "document_index_failed",
                account_id=account_id,
                document_id=snapshot.get("id"),
                document_name=snapshot.get("name") or "",
                knowledge_base_id=snapshot.get("knowledge_base_id"),
                error=error,
            )
        except Exception:
            logger.warning("上报素材解析失败事件失败", exc_info=True)

    def reindex_document_vectors(self, document_id: UUID) -> dict:
        """恢复回收站文档后重建向量索引（不重新解析文件）。

        删除入回收站时向量已从维度分表移除；恢复只回填了分段记录与原始文件，
        语义检索通道因此缺失。这里**复用已恢复的分段内容**重新 embedding，
        不重新解析/切分，避免重复分段与帧配额抖动；带帧的分段同时重建视觉向量。

        Returns:
            ``{"document_id", "segments", "visual_reindexed"}`` 执行摘要；
            文档不存在或不可索引时返回 0 段。
        """
        document = self.get(KnowledgeDocument, document_id)
        if document is None:
            return {
                "document_id": str(document_id),
                "segments": 0,
                "visual_reindexed": False,
                "reason": "document_not_found",
            }

        knowledge_base = getattr(document, "knowledge_base", None)
        if knowledge_base is None:
            return {
                "document_id": str(document_id),
                "segments": 0,
                "visual_reindexed": False,
                "reason": "knowledge_base_not_found",
            }

        segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == document.id)
            .order_by(KnowledgeSegment.position.asc())
            .all()
        )
        self._index_segments_batch(segments, knowledge_base)

        has_frames = any(
            str((getattr(segment, "metadata_", None) or {}).get("frame_url") or "").strip()
            for segment in segments
        )
        visual_reindexed = False
        can_index_visual = (
            getattr(self, "visual_embedding_service", None) is not None
            and getattr(self, "cos_service", None) is not None
        )
        if segments and has_frames and can_index_visual:
            try:
                self._index_visual_vectors(document, segments)
                visual_reindexed = True
            except Exception:
                logger.warning(
                    "恢复后重建视觉向量失败 document_id=%s", document_id, exc_info=True
                )

        return {
            "document_id": str(document_id),
            "segments": len(segments),
            "visual_reindexed": visual_reindexed,
        }

    def build_documents(self, document_ids: list[UUID], account) -> None:
        for document_id in document_ids:
            try:
                self.build_document(document_id, account)
            except Exception as e:
                logger.exception("批量构建知识库文档单条失败 document_id=%s 错误信息:%s", document_id, str(e))

    def build_document_l2(
        self,
        document_id: UUID,
        start_sec: float | None = None,
        end_sec: float | None = None,
    ) -> dict:
        """对已完成的素材执行 L2 深度解析（按需触发）。

        L2 让素材「能被精细修改」：由 L1 命中帧定位窗口，只在窗口内按 0.5 秒/帧
        密抽并逐帧详述，**不重扫全片**（规格 §5.4）。窗口内新帧新建 Segment，
        与 L1 片段区分（`metadata.tier2_window=True`）。
        状态写入 parse_profile.tier2，失败只标记 error 不回滚 L1 产物——
        L1 的「能被找到」能力必须保留。

        `start_sec` / `end_sec` 均给出时按显式区间密抽（规格 §2「A+B」）；
        缺省时由 L1 命中帧自动推导窗口。

        Returns:
            {"document_id": ..., "tier2": {...}}，供任务侧记录。
        """
        document = self.get(KnowledgeDocument, document_id)
        if document is None:
            raise NotFoundException("知识库文档不存在")

        parse_profile = dict(getattr(document, "parse_profile", None) or {})
        ensure_l2_triggerable(parse_profile, document_id)
        parse_profile["tier2"] = {
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        self.update(document, parse_profile=parse_profile)

        explicit_range = (
            (float(start_sec), float(end_sec))
            if start_sec is not None and end_sec is not None
            else None
        )

        try:
            # L2 按需详情解析同样由用户触发/受益：归用户并绑定同一文档活动；
            # 无归属账号的素材按平台成本事件记账。
            from internal.service.model_failover_context import model_failover_scope

            _owner = getattr(document, "owner_account_id", None)
            with model_failover_scope(
                account_id=_owner,
                invoke_from="knowledge_indexing",
                entrypoint="knowledge_document_l2",
                trigger_kind="user_action" if _owner else "platform",
                activity_kind="knowledge_document",
                activity_id=str(document_id),
            ):
                result = self._enhance_l2(document, explicit_range=explicit_range)
        except Exception as exc:
            logger.exception("L2 深度解析失败 document_id=%s", document_id)
            parse_profile["tier2"] = {
                "status": "error",
                "error": str(exc),
                "started_at": parse_profile["tier2"]["started_at"],
                "finished_at": datetime.now(timezone.utc).isoformat(),
            }
            self.update(document, parse_profile=parse_profile)
            raise

        parse_profile["tier2"] = {
            "status": "completed",
            "started_at": parse_profile["tier2"]["started_at"],
            "finished_at": datetime.now(timezone.utc).isoformat(),
            **result,
        }
        self.update(document, parse_profile=parse_profile)
        return {"document_id": str(document_id), "tier2": parse_profile["tier2"]}

    def _enhance_l2(
        self, document: KnowledgeDocument, explicit_range: tuple[float, float] | None = None
    ) -> dict:
        """L2 增强主体：由 L1 命中帧定位窗口，只在窗口内密抽并详述。

        规格 §5.4：L2 是「放大镜」不是「重扫」。L1 帧的 `time_offset` 给出
        目标时刻，扩窗后仅在窗口内按 0.5 秒/帧抽取——这是成本从「整片逐帧」
        降到「按需区间」的关键。

        其余媒体类型（图片/音频）的 L2 增强仍是后续增量，此处直接返回。
        """
        media_type = getattr(document, "media_type", None) or DocumentMediaType.DOCUMENT.value
        if media_type != DocumentMediaType.VIDEO.value:
            return {"media_type": media_type, "window_frames": 0}

        segments = self.db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        ).all()

        # 窗口只能由 **L1 片段**推导：L2 自己产生的窗口帧若参与推导，会形成
        # 「上一轮窗口 → 下一轮更大窗口」的自我放大（帧数逐轮膨胀）。
        l1_segments = [
            s for s in segments if not (getattr(s, "metadata_", None) or {}).get("tier2_window")
        ]
        hit_offsets = [
            frame["time_offset"]
            for frame in (self._segment_frame(s) for s in l1_segments)
            if frame is not None
        ]

        # 重新触发 L2 前先清掉上一轮的窗口片段与帧：否则会累积重复片段，
        # 且旧帧对象永不释放（帧已计配额，等于配额泄漏）。
        self._clear_previous_l2_windows(document, segments)

        windows = plan_l2_windows(
            hit_offsets,
            duration_sec=self._resolve_document_duration(document),
            explicit_range=explicit_range,
        )
        if not windows:
            logger.info("L2 无可用窗口（无 L1 命中帧），跳过 document_id=%s", document.id)
            return {"media_type": media_type, "window_frames": 0, "windows": 0}

        created = 0
        for index, (window_start, window_end) in enumerate(windows, start=1):
            created += self._extract_and_persist_window(
                document, window_start, window_end - window_start, window_index=index
            )
        return {
            "media_type": media_type,
            "window_frames": created,
            "windows": len(windows),
        }

    def _clear_previous_l2_windows(self, document: KnowledgeDocument, segments) -> None:
        """删除上一轮 L2 窗口片段及其帧对象、记录与配额。

        L2 的窗口帧是**新建**的持久化产物（与 L1 帧不同，L1 每轮由
        `_release_stale_frames` 统一清理）。若不清理旧窗口，重复触发会：
        1. 累积重复片段（同一时间段出现多份详述）；
        2. 旧帧对象与配额永不释放（泄漏）。
        """
        stale = [
            s for s in segments if (getattr(s, "metadata_", None) or {}).get("tier2_window")
        ]
        if not stale:
            return

        keys: list[str] = []
        for segment in stale:
            metadata = getattr(segment, "metadata_", None) or {}
            if metadata.get("frame_is_source"):
                continue
            frame_url = str(metadata.get("frame_url") or "").strip()
            if frame_url and frame_url not in keys:
                keys.append(frame_url)

        rows = (
            self.db.session.query(UploadFile)
            .filter(UploadFile.key.in_(keys))
            .all()
            if keys
            else []
        )
        seen: set[str] = set()
        for row in rows:
            key = getattr(row, "key", None)
            if not key or key in seen:
                continue
            seen.add(key)
            try:
                self._delete_frame_object(key, getattr(row, "storage_backend", None))
            except Exception:
                logger.warning(
                    "清理旧 L2 帧对象失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )
            try:
                account_id = getattr(row, "account_id", None)
                size = int(getattr(row, "size", 0) or 0)
                if account_id is not None and size > 0:
                    self._release_frame_quota(account_id, size)
            except Exception:
                logger.warning(
                    "释放旧 L2 帧配额失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )
            try:
                self.delete(row)
            except Exception:
                logger.warning(
                    "删除旧 L2 帧记录失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )

        for segment in stale:
            try:
                self.knowledge_vector_service.remove_segment(segment)
            except Exception:
                logger.warning(
                    "清理旧 L2 片段向量失败 segment_id=%s", segment.id, exc_info=True,
                )
            try:
                self.delete(segment)
            except Exception:
                logger.warning(
                    "删除旧 L2 片段失败 segment_id=%s", segment.id, exc_info=True,
                )

    def _resolve_document_duration(self, document: KnowledgeDocument) -> float:
        """解析视频时长（独立方法便于测试替换）；探测失败返回 0.0（不裁剪上界）。

        注意：`probe_duration_sec` 需要**本地文件路径**，而 `upload_file.key`
        是对象存储 key——必须先下载到临时文件再探测，否则恒为 0.0（窗口上界失效）。
        本方法在 `_download_document_video` 之外单独下载，是为了保证「时长探测」
        与「实际抽帧」互不复用同一临时文件的生命周期。
        """
        try:
            upload_file = self._get_upload_file(document)
            with tempfile.TemporaryDirectory() as temp_dir:
                local_path = os.path.join(
                    temp_dir, os.path.basename(upload_file.key) or "material.mp4"
                )
                self.cos_service.download_file(upload_file.key, local_path)
                duration = probe_duration_sec(local_path)
        except Exception:
            logger.warning("L2 时长解析失败 document_id=%s", document.id, exc_info=True)
            duration = 0.0
        return float(duration or 0.0)

    def _extract_and_persist_window(
        self, document: KnowledgeDocument, start_sec: float, duration_sec: float, *, window_index: int
    ) -> int:
        """对单个窗口密抽并逐帧建 Segment；返回成功入库的帧数。

        单帧失败只跳过该帧——L2 是增强能力，不应因个别帧失败丢弃整个窗口。

        **必须同时写文本向量与视觉向量**：L2 的价值就是让窗口内的细节「能被搜到」。
        只建 Segment 不索引，用户永远检索不到这些片段，等于白跑。
        """
        knowledge_base = document.knowledge_base
        if knowledge_base is None:
            return 0

        video_path = self._download_document_video(document)
        if not video_path:
            return 0

        created = 0
        next_position = self._next_segment_position(document)
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                out_dir = os.path.join(temp_dir, _L2_WINDOW_DIR, str(window_index))
                frames = self.media_extractor._extract_frames_in_range(
                    video_path, out_dir, start_sec=start_sec, duration_sec=duration_sec
                )
                for frame in frames:
                    try:
                        frame_url = self._persist_window_frame(frame, document)
                    except Exception:
                        logger.warning(
                            "L2 窗口帧留存失败 document_id=%s offset=%s",
                            document.id, frame.time_offset, exc_info=True,
                        )
                        frame_url = ""
                    if not frame_url:
                        continue
                    try:
                        data_uri = self._load_frame_data_uri(frame_url)
                        detailed = self._invoke_l2_vision(data_uri)
                    except Exception:
                        logger.warning(
                            "L2 窗口帧视觉详述失败 document_id=%s frame_url=%s",
                            document.id, frame_url, exc_info=True,
                        )
                        continue
                    if not str(detailed or "").strip():
                        continue
                    segment = self.create(
                        KnowledgeSegment,
                        knowledge_base_id=document.knowledge_base_id,
                        knowledge_document_id=document.id,
                        owner_account_id=document.owner_account_id,
                        position=next_position,
                        content=detailed,
                        keywords=self.jieba_service.extract_keywords(detailed, 10),
                        metadata_={
                            "media_type": DocumentMediaType.VIDEO.value,
                            "scene_index": created + 1,
                            "frame_url": frame_url,
                            "time_offset": float(frame.time_offset or 0.0),
                            # 标记为 L2 窗口帧，区别于 L1 全片粗抽帧
                            "tier2_window": True,
                            "tier2_window_start": float(start_sec),
                            "tier2_window_duration": float(duration_sec),
                            "tier2_status": "completed",
                        },
                        character_count=len(detailed),
                        token_count=self.embeddings_service.calculate_token_count(detailed),
                        status=SegmentStatus.INDEXING.value,
                        enabled=False,
                    )
                    # 文本向量：让窗口细节可被文本检索命中
                    self.knowledge_vector_service.index_segment(segment, knowledge_base)
                    # 视觉向量：让窗口细节可被画面检索命中（与 L1 帧共用同一通道）
                    self._index_visual_vectors(document, [segment])
                    # 置为完成并启用（与 L1 收尾语义一致）
                    self.update(
                        segment,
                        status=SegmentStatus.COMPLETED.value,
                        enabled=True,
                    )
                    next_position += 1
                    created += 1
        except Exception:
            logger.warning(
                "L2 窗口抽帧失败 document_id=%s window=%s", document.id, start_sec, exc_info=True
            )
        return created

    def _next_segment_position(self, document: KnowledgeDocument) -> int:
        """返回该文档下一个可用的片段序号（L2 新片段接在既有片段之后）。"""
        existing = self.db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        ).all()
        return max((int(getattr(s, "position", 0) or 0) for s in existing), default=0) + 1

    def _download_document_video(self, document: KnowledgeDocument) -> str:
        """把素材视频下载到临时文件；失败返回空串（单窗口失败不中断整轮 L2）。"""
        try:
            upload_file = self._get_upload_file(document)
            directory = tempfile.mkdtemp()
            target = os.path.join(directory, os.path.basename(upload_file.key) or "material.mp4")
            self.cos_service.download_file(upload_file.key, target)
            return target
        except Exception:
            logger.warning("L2 素材下载失败 document_id=%s", document.id, exc_info=True)
            return ""

    def _load_frame_data_uri(self, frame_url: str) -> str:
        """把留存帧下载并转为 data URI（独立方法便于测试替换）。"""
        with tempfile.TemporaryDirectory() as temp_dir:
            local_path = os.path.join(temp_dir, os.path.basename(frame_url))
            self.cos_service.download_file(frame_url, local_path)
            return path_to_data_uri(local_path)

    def _persist_window_frame(self, frame, document: KnowledgeDocument) -> str:
        """把窗口帧留存为 UploadFile，返回对象 key（失败抛错由调用方降级）。"""
        return str(
            self.media_extractor._persist_frame(
                frame.path,
                account_id=getattr(document, "owner_account_id", None),
                document_id=document.id,
            ).key
            or ""
        )

    def _invoke_l2_vision(self, data_uri: str) -> str:
        """L2 视觉详述调用（独立方法便于测试替换）。"""
        from internal.core.vision.vision_invoke import invoke_vision_model

        return invoke_vision_model(data_uri, _L2_FRAME_PROMPT)

    def _get_upload_file(self, document: KnowledgeDocument) -> UploadFile:
        """取文档关联的上传文件，缺失时抛错。"""
        if not document.upload_file_id:
            raise NotFoundException("当前文档未关联上传文件，无法解析")
        upload_file = self.db.session.query(UploadFile).filter(
            UploadFile.id == document.upload_file_id,
        ).one_or_none()
        if upload_file is None:
            raise NotFoundException("上传文件不存在")
        return upload_file

    def _clear_existing_text_segments(self, document: KnowledgeDocument) -> None:
        """清理文本素材的既有分段与向量，供重解析/重试前重置。"""
        session = getattr(getattr(self, "db", None), "session", None)
        if session is None or not hasattr(session, "query"):
            return
        query = session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        )
        if not hasattr(query, "all"):
            return
        existing_segments = query.all()
        for existing in existing_segments:
            try:
                self.knowledge_vector_service.remove_segment(existing)
            except Exception:
                logger.warning(
                    "清理旧分段向量失败 segment_id=%s", getattr(existing, "id", None), exc_info=True
                )
            self.delete(existing)

    def _find_parse_reuse_source(self, document: KnowledgeDocument) -> KnowledgeDocument | None:
        """查找同一物理文件已完成解析的其他知识文档（跨知识库复用解析结果）。"""
        if not getattr(document, "upload_file_id", None):
            return None
        session = getattr(getattr(self, "db", None), "session", None)
        if session is None or not hasattr(session, "query"):
            return None
        try:
            source = (
                session.query(KnowledgeDocument)
                .filter(
                    KnowledgeDocument.upload_file_id == document.upload_file_id,
                    KnowledgeDocument.id != document.id,
                    KnowledgeDocument.owner_account_id
                    == getattr(document, "owner_account_id", None),
                    KnowledgeDocument.status == DocumentStatus.COMPLETED.value,
                    KnowledgeDocument.media_type
                    == (
                        getattr(document, "media_type", None)
                        or DocumentMediaType.DOCUMENT.value
                    ),
                )
                .order_by(KnowledgeDocument.created_at.asc())
                .first()
            )
            if source is None or str(
                getattr(source, "upload_file_id", "") or ""
            ) != str(document.upload_file_id):
                return None
            return source
        except Exception:
            return None

    def _reuse_media_segments(self, document: KnowledgeDocument):
        source = self._find_parse_reuse_source(document)
        if source is None:
            return None
        segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == source.id)
            .order_by(KnowledgeSegment.position.asc())
            .all()
        )
        if not segments:
            return None
        return str(source.id), [
            MediaSegment(
                content=str(getattr(seg, "content", "") or ""),
                metadata=dict(getattr(seg, "metadata_", None) or {}),
            )
            for seg in segments
        ]

    def _reuse_text_segments(self, document: KnowledgeDocument):
        """同一物理文件已在其他知识文档完成切分时，复用其片段文本免去提取/切分。"""
        source = self._find_parse_reuse_source(document)
        if source is None:
            return None
        source_segments = (
            self.db.session.query(KnowledgeSegment)
            .filter(KnowledgeSegment.knowledge_document_id == source.id)
            .order_by(KnowledgeSegment.position.asc())
            .all()
        )
        if not source_segments:
            return None
        self._clear_existing_text_segments(document)
        lc_segments: list[LCDocument] = []
        for position, source_segment in enumerate(source_segments, start=1):
            content = str(getattr(source_segment, "content", "") or "")
            segment = self.create(
                KnowledgeSegment,
                knowledge_base_id=document.knowledge_base_id,
                knowledge_document_id=document.id,
                owner_account_id=document.owner_account_id,
                position=position,
                content=content,
                keywords=[],
                metadata_={},
                character_count=len(content),
                token_count=self.embeddings_service.calculate_token_count(content),
                status=SegmentStatus.WAITING.value,
                enabled=False,
            )
            lc_segments.append(
                LCDocument(
                    page_content=content,
                    metadata={
                        "segment_id": str(segment.id),
                        "knowledge_base_id": str(document.knowledge_base_id),
                        "knowledge_document_id": str(document.id),
                        "node_id": str(segment.id),
                    },
                )
            )
        self.update(
            document,
            token_count=sum(
                self.embeddings_service.calculate_token_count(seg.page_content)
                for seg in lc_segments
            ),
            status=DocumentStatus.INDEXING.value,
        )
        return str(source.id), lc_segments

    def _build_media_document(self, document: KnowledgeDocument) -> None:
        """多模态素材：解析产物即片段，跳过文本切分。"""
        upload_file = self._get_upload_file(document)
        knowledge_base = document.knowledge_base
        if knowledge_base is None:
            raise NotFoundException("知识库不存在")
        existing_segments = self.db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        ).all()
        reused = self._reuse_media_segments(document)
        if reused is not None:
            source_document_id, media_segments = reused
            logger.info(
                "多模态素材复用跨库解析结果 document_id=%s source_document_id=%s",
                getattr(document, "id", None),
                source_document_id,
            )
        else:
            # 必须把归属信息传下去：视频关键帧要作为 UploadFile 落库（视觉向量的前置），
            # 不传则帧不留存、frame_url 恒空，视觉索引链路会静默失效。
            media_segments = self.media_extractor.extract(
                document,
                upload_file,
                account_id=getattr(document, "owner_account_id", None),
                document_id=document.id,
            )
        if not media_segments:
            raise NotFoundException("素材解析未产出可用内容")
        # 旧帧必须先释放：帧已计入存储配额，若只删片段不删帧文件，
        # 每轮重解析（编辑文档重建索引 / Celery 重试）都会多留一批永不释放的
        # 帧对象与记录，等于持续配额泄漏。
        self._release_stale_frames(document, existing_segments)
        for existing in existing_segments:
            self.knowledge_vector_service.remove_segment(existing)
            self.delete(existing)

        segment_ids = []
        created_segments = []
        for index, item in enumerate(media_segments, start=1):
            segment = self.create(
                KnowledgeSegment,
                knowledge_base_id=document.knowledge_base_id,
                knowledge_document_id=document.id,
                owner_account_id=document.owner_account_id,
                position=index,
                content=item.content,
                keywords=self.jieba_service.extract_keywords(item.content, 10),
                metadata_=item.metadata,
                character_count=len(item.content),
                token_count=self.embeddings_service.calculate_token_count(item.content),
                status=SegmentStatus.INDEXING.value,
                enabled=False,
            )
            segment_ids.append(segment.id)
            created_segments.append(segment)

        self._index_segments_batch(created_segments, knowledge_base)

        # 关键帧视觉向量：与文本片段向量并行的一条召回通道（文本与画面共享语义空间）
        self._index_visual_vectors(document, created_segments)

        self.update(document, status=DocumentStatus.INDEXING.value)
        self._finalize_segments(
            document,
            segment_ids,
            parse_profile={
                "tier1": {
                    "status": "completed",
                    "media_type": getattr(document, "media_type", None),
                    "segment_count": len(segment_ids),
                    "video_frame_count": self._count_frames(created_segments),
                },
                "frames": self._collect_frames(created_segments),
            },
        )

    @staticmethod
    def _segment_frame(segment) -> dict | None:
        """取出片段的帧信息；非视频帧片段返回 None。"""
        metadata = getattr(segment, "metadata_", None) or {}
        if metadata.get("media_type") != DocumentMediaType.VIDEO.value:
            return None
        frame_url = str(metadata.get("frame_url") or "")
        if not frame_url:
            return None
        # 时间偏移是帧的定位坐标：缺它则帧清单只能排序、无法换算时间轴位置，
        # 「改细节」与 L2 区间密抽都无从定位到具体片段。
        # 时间线叙述段不落 time_offset，但带 start_sec/end_sec 窗口，回退到窗口中点。
        time_offset = metadata.get("time_offset")
        if time_offset is None:
            start = metadata.get("start_sec")
            end = metadata.get("end_sec")
            time_offset = (
                (float(start) + float(end)) / 2.0
                if start is not None and end is not None
                else 0.0
            )
        return {
            "segment_id": str(getattr(segment, "id", "")),
            "frame_url": frame_url,
            "scene_index": int(metadata.get("scene_index") or 0),
            "time_offset": float(time_offset or 0.0),
        }

    @staticmethod
    def _segment_visual_frame(segment) -> dict | None:
        """取片段可用于视觉向量的帧信息：视频关键帧 + 图片源文件。"""
        metadata = getattr(segment, "metadata_", None) or {}
        media_type = metadata.get("media_type")
        frame_url = str(metadata.get("frame_url") or "")
        if not frame_url:
            return None
        if media_type == DocumentMediaType.IMAGE.value:
            return {
                "segment_id": str(getattr(segment, "id", "")),
                "frame_url": frame_url,
                "scene_index": int(metadata.get("scene_index") or 1),
                "time_offset": 0.0,
            }
        if media_type != DocumentMediaType.VIDEO.value:
            return None
        time_offset = metadata.get("time_offset")
        if time_offset is None:
            start = metadata.get("start_sec")
            end = metadata.get("end_sec")
            time_offset = (
                (float(start) + float(end)) / 2.0
                if start is not None and end is not None
                else 0.0
            )
        return {
            "segment_id": str(getattr(segment, "id", "")),
            "frame_url": frame_url,
            "scene_index": int(metadata.get("scene_index") or 0),
            "time_offset": float(time_offset or 0.0),
        }

    @classmethod
    def _collect_frames(cls, segments) -> list[dict]:
        """收集帧清单，写入 parse_profile.frames，供「改细节」定位与视觉向量后补。"""
        return [frame for frame in (cls._segment_frame(s) for s in segments) if frame]

    @classmethod
    def _count_frames(cls, segments) -> int:
        return len(cls._collect_frames(segments))

    def _frame_shared_elsewhere(self, frame_key: str, *, exclude_document_id=None) -> bool:
        """帧文件是否仍被其他知识文档引用（跨库解析复用共享帧时不得释放）。"""
        if not frame_key:
            return False
        session = getattr(getattr(self, "db", None), "session", None)
        if session is None or not hasattr(session, "query"):
            return False
        try:
            query = session.query(KnowledgeSegment.id).filter(
                KnowledgeSegment.metadata_["frame_url"].astext == str(frame_key)
            )
            if exclude_document_id is not None:
                query = query.filter(
                    KnowledgeSegment.knowledge_document_id != exclude_document_id
                )
            return query.first() is not None
        except Exception:
            return False

    def _release_stale_frames(self, document, segments) -> None:
        """删除上一轮解析留下的帧对象与 UploadFile 记录，并释放其配额。

        帧是持久化产物且计入存储配额。重解析（编辑文档重建索引、Celery 重试）
        若只清片段不清帧，会持续留下孤儿帧对象——既占对象存储，又因用户永不
        删除它们而永久占用配额。

        失败只记 warning 不中断：清理是补偿动作，不应让整轮解析失败。
        """
        keys: list[str] = []
        for segment in segments or []:
            metadata = getattr(segment, "metadata_", None) or {}
            # 图片源文件即 frame_url，不是解析产物：不得在这里删除源 UploadFile
            if metadata.get("frame_is_source"):
                continue
            frame_url = str(metadata.get("frame_url") or "").strip()
            if (
                frame_url
                and frame_url not in keys
                and not self._frame_shared_elsewhere(
                    frame_url, exclude_document_id=getattr(document, "id", None)
                )
            ):
                keys.append(frame_url)
        if not keys:
            return

        rows = (
            self.db.session.query(UploadFile)
            .filter(UploadFile.key.in_(keys))
            .all()
        )
        seen: set[str] = set()
        for row in rows:
            key = getattr(row, "key", None)
            if not key or key in seen:
                continue
            seen.add(key)
            try:
                self._delete_frame_object(key, getattr(row, "storage_backend", None))
            except Exception:
                logger.warning(
                    "清理旧帧对象失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )
            try:
                account_id = getattr(row, "account_id", None)
                size = int(getattr(row, "size", 0) or 0)
                if account_id is not None and size > 0:
                    self._release_frame_quota(account_id, size)
            except Exception:
                logger.warning(
                    "释放旧帧配额失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )
            try:
                self.delete(row)
            except Exception:
                logger.warning(
                    "删除旧帧记录失败 document_id=%s key=%s", document.id, key, exc_info=True,
                )

    @staticmethod
    def _delete_frame_object(key: str, storage_backend) -> None:
        """删除帧的底层存储对象（独立方法便于测试替换）。

        注意：`ObjectStoragePort` 协议没有删除操作，必须走既有的
        `_delete_object(backend, key)` 分发到 local/cos/oss 实现。
        """
        from internal.service.storage.storage_migration_service import _delete_object

        backend = (storage_backend or "local").strip() or "local"
        _delete_object(backend, key)

    def _release_frame_quota(self, account_id, size: int) -> None:
        """释放旧帧占用的存储配额（独立方法便于测试替换）。"""
        from app.http.module import injector
        from internal.service.storage_quota_service import StorageQuotaService

        injector.get(StorageQuotaService).release_usage(account_id, size)

    def _index_segments_batch(self, segments, knowledge_base) -> None:
        """批量写入文本片段向量（向量服务支持 index_segments 时走批量；测试替身回退逐段）。"""
        items = [segment for segment in (segments or []) if segment is not None]
        if not items:
            return
        batch = getattr(self.knowledge_vector_service, "index_segments", None)
        if callable(batch):
            batch(items, knowledge_base)
            return
        for segment in items:
            self.knowledge_vector_service.index_segment(segment, knowledge_base)

    def _index_visual_vectors(self, document, segments) -> None:
        """为带 frame_url 的视频帧片段建立视觉向量索引。

        先清空该素材旧视觉向量再重建——素材是「每次完整重新生成」的产物，
        与文本片段保持同一幂等语义。
        """
        service = getattr(self, "visual_embedding_service", None)
        storage = getattr(self, "cos_service", None)
        if service is None or storage is None:
            return

        try:
            service.delete_by_document(document.id)
        except Exception:
            logger.warning("清理旧视觉向量失败 document_id=%s", document.id, exc_info=True)

        for segment in segments:
            frame = self._segment_visual_frame(segment)
            if frame is None:
                continue
            try:
                with tempfile.TemporaryDirectory() as temp_dir:
                    local_path = os.path.join(temp_dir, os.path.basename(frame["frame_url"]))
                    storage.download_file(frame["frame_url"], local_path)
                    data_uri = path_to_data_uri(local_path)
                embedding = service.embed_image(data_uri)
                if not embedding:
                    logger.warning("帧视觉编码失败，跳过 segment_id=%s", segment.id)
                    continue
                service.index_frame(
                    knowledge_base_id=document.knowledge_base_id,
                    knowledge_document_id=document.id,
                    segment_id=segment.id,
                    account_id=document.owner_account_id,
                    frame_url=frame["frame_url"],
                    scene_index=frame["scene_index"],
                    embedding=embedding,
                )
            except Exception:
                logger.warning(
                    "帧视觉向量写入失败 segment_id=%s frame_url=%s",
                    segment.id, frame["frame_url"], exc_info=True,
                )

    def _finalize_segments(self, document, segment_ids, parse_profile=None) -> None:
        """统一收尾：片段置为完成并启用，文档置为完成。"""
        if segment_ids:
            with self.db.auto_commit():
                self.db.session.query(KnowledgeSegment).filter(
                    KnowledgeSegment.id.in_(segment_ids),
                ).update({
                    "status": SegmentStatus.COMPLETED.value,
                    "enabled": True,
                })

        update_fields = {"status": DocumentStatus.COMPLETED.value}
        if parse_profile is not None:
            update_fields["parse_profile"] = parse_profile
        self.update(document, **update_fields)

    def _parsing(self, document: KnowledgeDocument) -> list[LCDocument]:
        upload_file = self._get_upload_file(document)

        backend = str(getattr(upload_file, "storage_backend", "") or "").strip()
        if backend == "desktop_local":
            # 本机知识库文本素材：字节只在用户电脑上，必须经桌面 bridge 读取后再
            # 交给解析器（FileExtractor 默认走对象存储下载，不支持 desktop_local）。
            from internal.service.local_kb_storage_service import read_local_kb_file

            metadata = document.metadata_ if isinstance(document.metadata_, dict) else {}
            knowledge_base = getattr(document, "knowledge_base", None)
            local_root = str(
                metadata.get("local_root")
                or getattr(knowledge_base, "local_root", "")
                or ""
            ).strip()
            fetched = read_local_kb_file(
                account_id=getattr(upload_file, "account_id", None),
                path=str(getattr(upload_file, "key", "") or ""),
                device_id=str(getattr(upload_file, "device_id", "") or ""),
                root=local_root,
            )
            if not fetched.get("ok"):
                raise FailException(
                    f"本地素材无法读取（{fetched.get('error') or '未知原因'}）："
                    "该文件保存在你的电脑上，请确认桌面客户端在线且文件未被移动"
                )
            with tempfile.TemporaryDirectory() as temp_dir:
                file_path = os.path.join(
                    temp_dir, os.path.basename(str(upload_file.key or "")) or "material.bin"
                )
                with open(file_path, "wb") as fh:
                    fh.write(fetched["content"])
                lc_documents = self.file_extractor.load_from_file(file_path, False, True)
        else:
            lc_documents = self.file_extractor.load(upload_file, False, True)

        for lc_document in lc_documents:
            lc_document.page_content = self._clean_extra_text(lc_document.page_content)

        self.update(
            document,
            character_count=sum([len(lc_document.page_content) for lc_document in lc_documents]),
            status=DocumentStatus.SPLITTING.value,
        )

        return lc_documents

    def _splitting(self, document: KnowledgeDocument, lc_documents: list[LCDocument]) -> list[LCDocument]:
        rule = _DEFAULT_PROCESS_RULE["rule"]
        segment_rule = rule["segment"]

        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=segment_rule["chunk_size"],
            chunk_overlap=segment_rule["chunk_overlap"],
            separators=segment_rule["separators"],
            is_separator_regex=True,
            length_function=self.embeddings_service.calculate_token_count,
        )

        lc_segments: list[LCDocument] = []
        for lc_document in lc_documents:
            if self._is_markdown_document(lc_document):
                # Markdown 不走通用文本清洗与字符级切分：
                # - remove_url_and_email 会把 [文本](链接) 的链接删空、抹掉图片地址；
                # - remove_extra_space 会把代码围栏内的缩进压成单空格，破坏代码语义；
                # - 字符级切分会在围栏/表格内部下刀，导致前后半段都不是合法 Markdown。
                metadata = dict(lc_document.metadata or {})
                chunks = self._split_markdown_text(
                    lc_document.page_content,
                    chunk_size=segment_rule["chunk_size"],
                    chunk_overlap=segment_rule["chunk_overlap"],
                    length_function=self.embeddings_service.calculate_token_count,
                    fallback_separators=segment_rule["separators"],
                )
                lc_segments.extend(
                    LCDocument(page_content=chunk, metadata=dict(metadata)) for chunk in chunks
                )
                continue

            lc_document.page_content = self._clean_text_by_process_rule(
                lc_document.page_content, rule,
            )
            lc_segments.extend(text_splitter.split_documents([lc_document]))

        position = self.db.session.query(func.coalesce(func.max(KnowledgeSegment.position), 0)).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        ).scalar()

        for lc_segment in lc_segments:
            position += 1
            content = lc_segment.page_content
            segment = self.create(
                KnowledgeSegment,
                knowledge_base_id=document.knowledge_base_id,
                knowledge_document_id=document.id,
                owner_account_id=document.owner_account_id,
                position=position,
                content=content,
                keywords=[],
                metadata_={},
                character_count=len(content),
                token_count=self.embeddings_service.calculate_token_count(content),
                status=SegmentStatus.WAITING.value,
                enabled=False,
            )
            lc_segment.metadata = {
                "segment_id": str(segment.id),
                "knowledge_base_id": str(document.knowledge_base_id),
                "knowledge_document_id": str(document.id),
                "node_id": str(segment.id),
            }

        self.update(
            document,
            token_count=sum([self.embeddings_service.calculate_token_count(seg.page_content) for seg in lc_segments]),
            status=DocumentStatus.INDEXING.value,
        )
        return lc_segments

    @staticmethod
    def _is_markdown_document(lc_document: LCDocument) -> bool:
        """根据元数据识别 Markdown 文档，避免把通用清洗/切分套到结构化文本上。"""
        metadata = getattr(lc_document, "metadata", None) or {}
        extension = str(metadata.get("file_extension") or "").lower()
        if extension in (".md", ".markdown"):
            return True
        source = str(metadata.get("source") or "").lower()
        return source.endswith((".md", ".markdown"))

    @classmethod
    def _split_markdown_text(cls,
                             text: str,
                             chunk_size: int,
                             chunk_overlap: int,
                             length_function,
                             fallback_separators: list[str]) -> list[str]:
        """按 Markdown 块级元素切分，保证围栏/表格不被切断。

        切分顺序：围栏块、表格块、标题/段落块 → 超长块单独拆（围栏拆行后重新包裹
        围栏标记、表格拆行后重复表头）→ 块级贪心合并到 chunk_size。
        """
        if not text or not text.strip():
            return []

        blocks: list[str] = []
        for block in cls._markdown_blocks(text):
            blocks.extend(
                cls._fragment_oversized_markdown_block(
                    block,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                    length_function=length_function,
                    fallback_separators=fallback_separators,
                ),
            )

        overlap_limit = min(chunk_overlap, max(chunk_size // 2, 0))
        chunks: list[str] = []
        current: list[str] = []
        current_tokens = 0

        for block in blocks:
            block_tokens = max(length_function(block), 1)
            if current and current_tokens + block_tokens > chunk_size:
                chunks.append("\n\n".join(current))
                overlap_blocks: list[str] = []
                overlap_tokens = 0
                for previous in reversed(current):
                    previous_tokens = max(length_function(previous), 1)
                    if overlap_tokens + previous_tokens > overlap_limit:
                        break
                    overlap_blocks.insert(0, previous)
                    overlap_tokens += previous_tokens
                current = overlap_blocks
                current_tokens = overlap_tokens
            current.append(block)
            current_tokens += block_tokens

        if current:
            chunks.append("\n\n".join(current))

        return cls._merge_heading_only_chunks([chunk for chunk in chunks if chunk.strip()])

    @classmethod
    def _markdown_blocks(cls, text: str) -> list[str]:
        """把 Markdown 原文切成块：围栏块、表格块、段落/标题/列表块。"""
        lines = text.split("\n")
        blocks: list[str] = []
        index = 0
        total = len(lines)

        while index < total:
            line = lines[index]
            if not line.strip():
                index += 1
                continue

            fence = _MARKDOWN_FENCE_RE.match(line)
            if fence:
                index = cls._collect_fenced_block(lines, index, fence, blocks)
                continue

            if cls._is_table_start(lines, index):
                index = cls._collect_table_block(lines, index, blocks)
                continue

            start = index
            index += 1
            while index < total and lines[index].strip():
                if (
                    _MARKDOWN_FENCE_RE.match(lines[index])
                    or cls._is_table_start(lines, index)
                    or _MARKDOWN_HEADING_RE.match(lines[index])
                ):
                    break
                index += 1
            blocks.append("\n".join(lines[start:index]))

        return blocks

    @staticmethod
    def _collect_fenced_block(lines: list[str], index: int, fence: re.Match, blocks: list[str]) -> int:
        """收集完整围栏块（未闭合时吞到文末，保持原文不被拆散）。"""
        marker = fence.group(1)
        closing_re = re.compile(rf"^\s{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}\s*$")
        end = index + 1
        while end < len(lines):
            if closing_re.match(lines[end]):
                end += 1
                break
            end += 1
        blocks.append("\n".join(lines[index:end]))
        return end

    @classmethod
    def _collect_table_block(cls, lines: list[str], index: int, blocks: list[str]) -> int:
        end = index + 1
        while end < len(lines) and lines[end].strip() and "|" in lines[end]:
            if _MARKDOWN_FENCE_RE.match(lines[end]) or _MARKDOWN_HEADING_RE.match(lines[end]):
                break
            end += 1
        blocks.append("\n".join(lines[index:end]))
        return end

    @staticmethod
    def _is_table_separator(line: str) -> bool:
        return "|" in line and bool(_MARKDOWN_TABLE_SEPARATOR_RE.match(line))

    @classmethod
    def _is_table_start(cls, lines: list[str], index: int) -> bool:
        if index + 1 >= len(lines) or "|" not in lines[index]:
            return False
        return cls._is_table_separator(lines[index + 1])

    @classmethod
    def _fragment_oversized_markdown_block(cls,
                                           block: str,
                                           chunk_size: int,
                                           chunk_overlap: int,
                                           length_function,
                                           fallback_separators: list[str]) -> list[str]:
        """超长单块单独拆分：围栏/表格保持结构，普通段落沿用递归字符切分。"""
        if length_function(block) <= chunk_size:
            return [block]

        lines = block.split("\n")
        fence = _MARKDOWN_FENCE_RE.match(lines[0])
        if fence:
            return cls._split_fenced_markdown_block(lines, fence, chunk_size, length_function)

        if len(lines) >= 2 and "|" in lines[0] and cls._is_table_separator(lines[1]):
            return cls._split_markdown_table_block(lines, chunk_size, length_function)

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=min(chunk_overlap, max(chunk_size // 5, 0)),
            separators=fallback_separators,
            is_separator_regex=True,
            length_function=length_function,
        )
        pieces = [piece for piece in splitter.split_text(block) if piece.strip()]
        return pieces or [block]

    @staticmethod
    def _split_fenced_markdown_block(lines: list[str],
                                     fence: re.Match,
                                     chunk_size: int,
                                     length_function) -> list[str]:
        """超长围栏块按行拆分，每片都重新包上原围栏（保留语言标记）。"""
        opening = lines[0]
        marker = fence.group(1)
        closing_re = re.compile(rf"^\s{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}\s*$")
        closing = marker
        inner = lines[1:]
        if inner and closing_re.match(inner[-1]):
            closing = inner[-1]
            inner = inner[:-1]

        wrapper_tokens = max(length_function(f"{opening}\n{closing}") + 1, 1)
        budget = max(chunk_size - wrapper_tokens, 1)
        pieces: list[str] = []
        buffer: list[str] = []
        buffer_tokens = 0

        for line in inner:
            line_tokens = max(length_function(f"{line}\n"), 1)
            if buffer and buffer_tokens + line_tokens > budget:
                pieces.append("\n".join([opening, *buffer, closing]))
                buffer, buffer_tokens = [], 0
            buffer.append(line)
            buffer_tokens += line_tokens

        if buffer:
            pieces.append("\n".join([opening, *buffer, closing]))
        return pieces or [f"{opening}\n{closing}"]

    @classmethod
    def _split_markdown_table_block(cls, lines: list[str], chunk_size: int, length_function) -> list[str]:
        """超长表格按行拆分，每片重复表头与分隔行，保证仍是合法表格。"""
        header_lines = [lines[0]]
        rows = lines[1:]
        if rows and cls._is_table_separator(rows[0]):
            header_lines.append(rows[0])
            rows = rows[1:]
        header = "\n".join(header_lines)
        budget = max(chunk_size - max(length_function(f"{header}\n"), 1), 1)

        pieces: list[str] = []
        buffer: list[str] = []
        buffer_tokens = 0
        for row in rows:
            row_tokens = max(length_function(f"{row}\n"), 1)
            if buffer and buffer_tokens + row_tokens > budget:
                pieces.append(f"{header}\n" + "\n".join(buffer))
                buffer, buffer_tokens = [], 0
            buffer.append(row)
            buffer_tokens += row_tokens

        if buffer or not pieces:
            pieces.append(f"{header}\n" + "\n".join(buffer) if buffer else header)
        return pieces

    @classmethod
    def _merge_heading_only_chunks(cls, chunks: list[str]) -> list[str]:
        """避免出现只含标题的分段：把标题并到下一段（或上一段）。

        分段重叠可能让下一段已经以同一标题开头，此时直接复用，避免标题重复。
        """
        merged: list[str] = []
        pending = ""
        for chunk in chunks:
            if pending:
                text = chunk if chunk.startswith(pending) else f"{pending}\n\n{chunk}"
                pending = ""
            else:
                text = chunk
            if cls._is_heading_only_markdown(text):
                pending = text
                continue
            merged.append(text)
        if pending:
            if merged:
                merged[-1] = f"{merged[-1]}\n\n{pending}"
            else:
                merged.append(pending)
        return merged

    @staticmethod
    def _is_heading_only_markdown(text: str) -> bool:
        lines = [line for line in text.split("\n") if line.strip()]
        return bool(lines) and all(_MARKDOWN_HEADING_RE.match(line) for line in lines)

    def _indexing(self, document: KnowledgeDocument, lc_segments: list[LCDocument]) -> None:
        knowledge_base = document.knowledge_base
        if knowledge_base is None:
            raise NotFoundException("知识库不存在")

        indexed_segments = []
        for lc_segment in lc_segments:
            keywords = self.jieba_service.extract_keywords(lc_segment.page_content, 10)

            segment = self.db.session.query(KnowledgeSegment).filter(
                KnowledgeSegment.id == lc_segment.metadata["segment_id"],
            ).one_or_none()
            if segment is None:
                continue

            self.update(
                segment,
                keywords=keywords,
                status=SegmentStatus.INDEXING.value,
            )
            segment.keywords = keywords
            indexed_segments.append(segment)

        self._index_segments_batch(indexed_segments, knowledge_base)

        self.update(
            document,
            status=DocumentStatus.INDEXING.value,
        )

    def _completed(self, document: KnowledgeDocument, lc_segments: list[LCDocument]) -> None:
        segment_ids = [lc_segment.metadata["segment_id"] for lc_segment in lc_segments]

        self.update(
            document,
            character_count=sum([len(seg.page_content) for seg in lc_segments]),
        )
        self._finalize_segments(document, segment_ids)

    @staticmethod
    def _clean_text_by_process_rule(text: str, rule: dict) -> str:
        """根据处理规则清除多余的字符串"""
        # 循环遍历所有预处理规则
        for pre_process_rule in rule["pre_process_rules"]:
            # 删除多余空格
            if pre_process_rule["id"] == "remove_extra_space" and pre_process_rule["enabled"] is True:
                pattern = r'\n{3,}'
                text = re.sub(pattern, '\n\n', text)
                pattern = r'[\t\f\r\x20\u00a0\u1680\u180e\u2000-\u200a\u202f\u205f\u3000]{2,}'
                text = re.sub(pattern, ' ', text)
            # 删除多余的URL链接及邮箱
            if pre_process_rule["id"] == "remove_url_and_email" and pre_process_rule["enabled"] is True:
                pattern = r'([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)'
                text = re.sub(pattern, '', text)
                pattern = r'https?://[^\s]+'
                text = re.sub(pattern, '', text)

        return text

    @staticmethod
    def _clean_extra_text(text: str) -> str:
        text = re.sub(r'<\|', '<', text)
        text = re.sub(r'\|>', '>', text)
        text = re.sub(r'[\x00-\x08\x0B\x0C\x0E-\x1F\x7F\xEF\xBF\xBE]', '', text)
        text = re.sub('\uFFFE', '', text)
        return text
