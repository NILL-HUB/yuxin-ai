"""视频轻量剪辑服务（trim / concat / subtitle）。

职责边界：
- 本模块负责「下载素材 → 构造命令 → 执行 ffmpeg → 校验产物」；
- 命令构造是纯函数，见 `internal.core.video.ffmpeg_edit`；
- 分钟级/大批量场景由调用方（Celery 任务）承载，本模块自身是同步的。

为什么不做复杂重试/闸门：trim（-c copy）与 concat（-c copy）本质是封装操作（秒级），
subtitle 的重编码也仅对短视频耗时明显；故由 Celery 的 max_retries 兜底即可，
无需复制渲染链路的并发闸门（那是分钟级任务的成本，此处属过度设计）。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from injector import inject

from internal.core.video.ffmpeg_finish import (
    normalize_plan,
    render_ass,
)
from internal.core.video.ffmpeg_edit import (
    build_concat_command,
    build_trim_command,
    render_srt,
)

logger = logging.getLogger(__name__)

# 单条 ffmpeg 命令超时：剪辑是 IO 密集，但重编码可能较慢，留足余量
_EDIT_TIMEOUT_SEC = 600
# 产物体积下限：小于 1KB 基本可判定为「空壳产物」
_MIN_OUTPUT_BYTES = 1024


class VideoEditError(RuntimeError):
    """视频编辑失败。消息面向用户可直接展示，不进重试。"""


def _media_info_of(local: dict[str, Any]) -> dict[str, Any]:
    """透传 worker 探测到的成片元信息（时长/分辨率），供 Agent 自检与前端展示。

    白名单式重建返回体是「丢字段」高发点：剥离了它们，Agent 只能另起 shell 跑
    ffprobe 才能确认「15±0.5 秒」这类硬约束（2026-10-19 实测即因此反复重试）。
    """
    info: dict[str, Any] = {}
    duration = float(local.get("duration_sec") or 0.0)
    if duration > 0:
        info["duration_sec"] = round(duration, 3)
    width = int(local.get("width") or 0)
    height = int(local.get("height") or 0)
    if width and height:
        info["width"] = width
        info["height"] = height
    return info


@inject
@dataclass
class VideoEditService:
    """视频剪辑服务。依赖注入保持与既有 service 一致的写型注解。"""

    def _resolve_exe(self) -> str:
        """ffmpeg 可执行文件路径（系统优先，imageio 兜底）。"""
        from internal.core.vision.vision_invoke import _resolve_ffmpeg_exe

        return _resolve_ffmpeg_exe()

    def _probe_duration(self, path: str | Path) -> float:
        """探测时长（秒）；失败返回 0.0（调用方据此跳过边界校验）。"""
        from internal.core.vision.vision_invoke import probe_duration_sec

        return probe_duration_sec(str(path))

    def _run_ffmpeg(self, cmd: list[str], timeout: int = _EDIT_TIMEOUT_SEC) -> None:
        """执行 ffmpeg；失败抛 CalledProcessError（由调用方包装为可读错误）。"""
        from internal.lib.process_runner import run_command

        run_command(cmd, timeout=timeout, check=True)

    def _ensure_source(self, path: str | Path) -> Path:
        source = Path(path)
        if not source.is_file():
            raise VideoEditError(f"源视频不存在：{source}")
        return source

    def _ensure_output(self, output: str | Path) -> Path:
        out = Path(output)
        if not out.is_file() or out.stat().st_size < _MIN_OUTPUT_BYTES:
            # ffmpeg 退出码 0 不等于产物有效（既有渲染链路同样教训）
            raise VideoEditError("剪辑未产出有效文件")
        return out

    def _materialize_output(self, output: str | Path) -> Path:
        """产物后处理钩子（默认恒等）。

        单独抽成方法便于测试替换；执行 ffmpeg 的路径本身不在此处，
        故默认实现只回传路径，产物有效性统一由 `_ensure_output` 校验。
        """
        return Path(output)

    def trim(
        self,
        *,
        source_path: str | Path,
        output_path: str | Path,
        start_sec: float,
        end_sec: float | None,
        reencode: bool = False,
    ) -> Path:
        """按时间区间裁剪。默认流拷贝（无损、秒级）。"""
        source = self._ensure_source(source_path)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        # 边界校验：仅在能探到时长时启用（探测失败不阻断，交由 ffmpeg 自身报错）
        duration = self._probe_duration(source)
        if duration > 0:
            if float(start_sec) >= duration:
                raise VideoEditError(
                    f"开始时间 {float(start_sec):.2f}s 超出视频时长 {duration:.2f}s"
                )
            if end_sec is not None and float(end_sec) > duration + 0.5:
                raise VideoEditError(
                    f"结束时间 {float(end_sec):.2f}s 超出视频时长 {duration:.2f}s"
                )

        try:
            cmd = build_trim_command(
                self._resolve_exe(),
                source=str(source), output=str(out),
                start_sec=start_sec, end_sec=end_sec, reencode=reencode,
            )
            self._run_ffmpeg(cmd, _EDIT_TIMEOUT_SEC)
        except subprocess.CalledProcessError as exc:
            logger.warning("裁剪失败 source=%s", source, exc_info=True)
            detail = (exc.stderr or b"").decode("utf-8", errors="replace")[:200]
            raise VideoEditError(f"裁剪失败：{detail or exc}") from exc
        except ValueError as exc:
            raise VideoEditError(str(exc)) from exc
        return self._ensure_output(self._materialize_output(out))

    def concat(self, *, source_paths: list[str | Path], output_path: str | Path) -> Path:
        """按传入顺序拼接多段视频（concat demuxer + 流拷贝）。"""
        # 先校验段数（纯参数错误，无需触碰文件系统），再逐个校验素材存在
        if len(list(source_paths or [])) < 2:
            raise VideoEditError("拼接至少需要两段视频")
        paths = [self._ensure_source(p) for p in (source_paths or [])]

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="video-concat-") as work:
            list_file = Path(work) / "list.txt"
            # concat demuxer 清单：绝对路径 + 单引号（-safe 0 允许绝对路径）
            list_file.write_text(
                "".join(f"file '{p.resolve().as_posix()}'\n" for p in paths),
                encoding="utf-8",
            )
            try:
                cmd = build_concat_command(
                    self._resolve_exe(), list_file=str(list_file), output=str(out)
                )
                self._run_ffmpeg(cmd, _EDIT_TIMEOUT_SEC)
            except subprocess.CalledProcessError as exc:
                logger.warning("拼接失败 sources=%s", paths, exc_info=True)
                detail = (exc.stderr or b"").decode("utf-8", errors="replace")[:200]
                raise VideoEditError(f"拼接失败：{detail or exc}") from exc
        return self._ensure_output(out)
    # ── 编排层：document → 下载 → 剪辑 → 成品库 ───────────────────────────

    def _download_source(self, key: str, dest: str) -> None:
        """从对象存储下载素材到本地（独立方法便于测试替换）。"""
        from app.http.module import injector
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        injector.get(RuntimeStorageProxy).download_file(key, dest)

    def _load_source_documents(
        self, *, account: Any, knowledge_base_id: str, document_ids: list[str]
    ) -> list[Any]:
        """按 id 批量取素材文档（含 upload_file），保持传入顺序。

        归属校验复用 `get_document_detail`（内含知识库归属 + 文档归属双重校验），
        避免手写查询绕过权限。
        """
        from app.http.module import injector
        from internal.service.knowledge_base_service import KnowledgeBaseService

        service = injector.get(KnowledgeBaseService)
        docs = []
        for doc_id in document_ids:
            doc = service.get_document_detail(knowledge_base_id, doc_id, account)
            # get_document_detail 返回的 document 不带 upload_file 关系，按需补取
            upload_file = getattr(doc, "upload_file", None)
            if upload_file is None and getattr(doc, "upload_file_id", None):
                from internal.model.upload_file import UploadFile

                upload_file = service.db.session.query(UploadFile).filter(
                    UploadFile.id == doc.upload_file_id
                ).one_or_none()
                setattr(doc, "upload_file", upload_file)
            docs.append(doc)
        return docs

    def _store_output(
        self,
        *,
        account: Any,
        video_path: Path,
        name: str,
        base: Any = None,
        media_type: str = "video",
        device_local_path: str = "",
        device_id: str = "",
        size_bytes: int = 0,
    ) -> dict:
        """把剪辑产物写入知识库（默认成品库；`base` 可指定，用于把加工后的素材放回素材库）。

        复用 KB-P3.7 的 `store_render_output`（系统写入路径，含索引）。

        返回 `document_id` 与可播放的 `artifact`——后者是「对话内成片预览」
        的载荷来源（缺它则前端只能显示一条无链接的提示）。
        """
        from app.http.module import injector
        from internal.service.knowledge_base_service import KnowledgeBaseService

        service = injector.get(KnowledgeBaseService)
        document = service.store_render_output(
            account=account, video_path=video_path, name=name, base=base,
            media_type=media_type,
            device_local_path=device_local_path,
            device_id=device_id,
            size_bytes=size_bytes,
        )
        result = {"document_id": str(document.id)}
        artifact = service.build_output_artifact(document)
        if artifact:
            result["artifact"] = artifact
        return result

    def _prepare_source_file(self, doc: Any, work_dir: Path) -> Path:
        """把文档对应素材下载到工作目录，返回本地路径。"""
        upload_file = getattr(doc, "upload_file", None)
        key = getattr(upload_file, "key", "") if upload_file else ""
        if not key:
            raise VideoEditError(f"素材不存在或缺少存储对象：document_id={doc.id}")
        dest = work_dir / f"{doc.id}_{Path(key).name or 'source.mp4'}"
        try:
            self._download_source(key, str(dest))
        except Exception as exc:  # noqa: BLE001 - 统一成可读错误
            logger.warning("下载素材失败 key=%s", key, exc_info=True)
            raise VideoEditError(f"下载素材失败：{exc}") from exc
        return dest

    def trim_document(
        self, *, account: Any, knowledge_base_id: str, document_id: str,
        start_sec: float, end_sec: float | None, name: str, reencode: bool = False,
        segment_index: int | None = None,
    ) -> dict:
        """裁剪单个库内视频并存入成品库。

        `segment_index`（1-based）可选：指定时按该素材的 L1 时间线段落
        （`source=vision_timeline`）取第 N 段区间裁剪，忽略手填秒数——这是
        KB-P4.5 衔接点（段落即剪辑挂载点）；缺省则用 `start_sec/end_sec`。
        """
        docs = self._load_source_documents(
            account=account, knowledge_base_id=knowledge_base_id, document_ids=[document_id]
        )
        if not docs:
            raise VideoEditError(f"素材不存在：document_id={document_id}")
        doc = docs[0]

        start, end = self._resolve_trim_range(
            document=doc, segment_index=segment_index,
            start_sec=start_sec, end_sec=end_sec,
        )

        with tempfile.TemporaryDirectory(prefix="video-edit-") as work:
            work_dir = Path(work)
            source = self._prepare_source_file(doc, work_dir)
            output = work_dir / "output.mp4"
            self.trim(
                source_path=source, output_path=output,
                start_sec=start, end_sec=end, reencode=reencode,
            )
            return self._store_output(account=account, video_path=output, name=name)

    def concat_documents(
        self, *, account: Any, knowledge_base_id: str, document_ids: list[str],
        name: str,
    ) -> dict:
        """按给定顺序拼接多段库内视频并存入成品库。"""
        docs = self._load_source_documents(
            account=account, knowledge_base_id=knowledge_base_id, document_ids=document_ids
        )
        if len(docs) != len(document_ids):
            missing = set(document_ids) - {str(d.id) for d in docs}
            raise VideoEditError(f"素材不存在：document_id={sorted(missing)}")

        with tempfile.TemporaryDirectory(prefix="video-edit-") as work:
            work_dir = Path(work)
            sources = [self._prepare_source_file(doc, work_dir) for doc in docs]
            output = work_dir / "output.mp4"
            self.concat(source_paths=sources, output_path=output)
            return self._store_output(account=account, video_path=output, name=name)

    def reassemble_document(
        self, *, account: Any, knowledge_base_id: str, document_id: str,
        clips: list[dict[str, Any]], name: str,
    ) -> dict:
        """按时间线编排重建视频并存入成品库（成片编辑器后端）。

        `clips` 是有序编排片段，每项 `{"document_id": str, "segment_index": int}`：
        - `segment_index` > 0：取该素材第 N 个时间线段落（1-based，越界抛错，
          复用 `_resolve_trim_range` 的既有校验与日志）；
        - `segment_index` 为 0 / 缺省：取该素材完整视频（首尾全量）。
        同一文档可多次引用（重排/复用段落）；替换段落则引用其他素材——
        归属校验统一走 `_load_source_documents`（复用 get_document_detail 双重校验）。

        执行：下载涉及的素材 → 逐项本地 trim（流拷贝秒级）→ concat（仅 1 项
        跳过）→ 单次 `_store_output`。中间产物只存在于工作目录，不污染成品库。
        """
        if not clips:
            raise VideoEditError("编排至少需要一个片段")

        normalized: list[dict[str, Any]] = []
        for clip in clips:
            clip_doc_id = str((clip or {}).get("document_id") or "").strip()
            if not clip_doc_id:
                raise VideoEditError("编排片段缺少 document_id")
            try:
                raw_index = (clip or {}).get("segment_index") or 0
                if isinstance(raw_index, float) and not raw_index.is_integer():
                    raise VideoEditError("编排片段的段落序号必须是整数（0 表示整段）")
                seg_index = int(raw_index)
            except (TypeError, ValueError):
                raise VideoEditError("编排片段的段落序号必须是整数（0 表示整段）")
            if seg_index < 0:
                raise VideoEditError("编排片段的段落序号不能为负")
            normalized.append({"document_id": clip_doc_id, "segment_index": seg_index})

        # 去重加载涉及的素材（保持首见顺序），并确认主文档确实存在
        unique_ids: list[str] = []
        for clip in normalized:
            if clip["document_id"] not in unique_ids:
                unique_ids.append(clip["document_id"])
        docs = self._load_source_documents(
            account=account, knowledge_base_id=knowledge_base_id,
            document_ids=unique_ids,
        )
        docs_by_id = {str(doc.id): doc for doc in docs}
        if str(document_id) not in docs_by_id:
            raise VideoEditError(f"素材不存在：document_id={document_id}")

        with tempfile.TemporaryDirectory(prefix="video-reassemble-") as work:
            work_dir = Path(work)
            pieces: list[Path] = []
            for index, clip in enumerate(normalized, start=1):
                doc = docs_by_id.get(clip["document_id"])
                if doc is None:
                    raise VideoEditError(f"素材不存在：document_id={clip['document_id']}")
                start, end = self._resolve_trim_range(
                    document=doc, segment_index=clip["segment_index"] or None,
                    start_sec=0.0, end_sec=None,
                )
                source = self._prepare_source_file(doc, work_dir)
                piece = work_dir / f"piece_{index}.mp4"
                self.trim(
                    source_path=source, output_path=piece,
                    start_sec=start, end_sec=end,
                )
                pieces.append(piece)

            if len(pieces) == 1:
                output = pieces[0]
            else:
                output = work_dir / "output.mp4"
                self.concat(source_paths=pieces, output_path=output)
            return self._store_output(account=account, video_path=output, name=name)
    # ── 成片精修（编辑计划 → 一次编码出片）─────────────────────────────

    @staticmethod
    def _readable_ref_error(err: Any) -> str:
        """`_refs` 返回的错误是可读 JSON 信封，取出其中 error 文案。"""
        try:
            payload = json.loads(str(err))
            return str(payload.get("error") or err)
        except Exception:  # noqa: BLE001
            return str(err)

    def _resolve_item_refs(
        self, *, account_id: str, kb_ref: str, document_ref: str
    ) -> tuple[str, str]:
        """（知识库, 素材）引用 → UUID 元组。

        复用 `_refs.resolve_refs`（与四个既有剪辑工具同一权威，含归属校验）：
        模型/用户天然按名称说话（"抄经佛歌素材库"、"MV_20260922_145004561.mp4"），
        服务层此前只接受 UUID，把名称当 UUID 会触发
        `invalid input syntax for type uuid`（2026-10-13 实测）。
        """
        from internal.core.tools.builtin_tools.providers.video_edit_tools._refs import (
            resolve_refs,
        )

        resolved, err = resolve_refs(account_id, kb_ref, document_ref)
        if err is not None:
            raise VideoEditError(self._readable_ref_error(err))
        kb_uuid, doc_uuid = resolved  # type: ignore[misc]
        return str(kb_uuid), str(doc_uuid)

    def _document_download_url(self, doc: Any) -> str:
        """素材的可下载直链（本机 worker 据此落地素材）。"""
        from app.http.module import injector
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        upload_file = getattr(doc, "upload_file", None)
        key = getattr(upload_file, "key", "") if upload_file else ""
        if not key:
            raise VideoEditError(f"素材不存在或缺少存储对象：document_id={getattr(doc, 'id', '')}")
        return injector.get(RuntimeStorageProxy).get_file_url(key)

    @staticmethod
    def _source_media_kind(document: Any) -> str:
        """素材媒体类型（image / video / audio / document）。

        **单一权威**：优先读 ``knowledge_document.media_type``（上传时由
        ``media_type_for_extension`` 定档）；缺省或历史默认值 ``document``
        （该列上线时无回填，存量视频会停在这个默认值）时，回退到**同一个**
        ``media_type_for_extension`` 对 ``upload_file.extension`` 反查，
        不在这里另写一套扩展名表。
        """
        from internal.entity.upload_file_entity import media_type_for_extension

        kind = str(getattr(document, "media_type", "") or "").strip().lower()
        if kind in {"image", "video", "audio"}:
            return kind
        upload_file = getattr(document, "upload_file", None)
        return media_type_for_extension(str(getattr(upload_file, "extension", "") or ""))

    def build_finish_payload(
        self, *, account: Any, knowledge_base_id: str, plan: dict[str, Any], name: str = "",
    ) -> dict[str, Any]:
        """组装**本机执行**所需的精修负载：计划 + 素材直链 + ASS 字幕文本。

        服务端只做编排（解析引用、签名 URL、渲染 ASS）——重活（解码/编码/防抖/混音）
        在用户设备的 render worker 上执行（与 composition 渲染同通道）。
        段间响度增益由 worker 侧测量（服务端无需下载素材）。

        每个 clip 会按素材真实类型写入 ``source_kind``（image/video）：图片是静帧、
        没有自身时长，worker 必须按 ``out_sec-in_sec`` 循环铺满而不是 trim 单帧
        （2026-11 实测缺陷：纯图片草稿被 trim 成 ≈0.04s，报「成片时长过短」）。
        """
        normalized = normalize_plan(plan)
        account_id = str(getattr(account, "id", "") or "")
        default_kb = str(knowledge_base_id or "").strip()

        clip_urls: list[str] = []
        for index, clip in enumerate(normalized["clips"]):
            kb_uuid, doc_uuid = self._resolve_item_refs(
                account_id=account_id,
                kb_ref=str(clip.get("knowledge_base_id") or default_kb),
                document_ref=clip["document_id"],
            )
            docs = self._load_source_documents(
                account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
            )
            if not docs:
                raise VideoEditError(f"素材不存在：document_id={clip['document_id']}")
            document = docs[0]
            source_kind = self._source_media_kind(document)
            if source_kind not in {"video", "image"}:
                raise VideoEditError(
                    f"成片片段只支持视频或图片素材：document_id={clip['document_id']}"
                    f"（当前类型：{source_kind or '未知'}）"
                )
            if source_kind == "image":
                span = float(clip.get("out_sec") or 0.0) - float(clip.get("in_sec") or 0.0)
                if span <= 0:
                    raise VideoEditError(
                        f"图片素材没有自身时长：clips[{index}] 必须给出 out_sec"
                        f"（按该区间循环铺满），document_id={clip['document_id']}"
                    )
            normalized["clips"][index]["source_kind"] = source_kind
            clip_urls.append(self._document_download_url(document))

        bgm_url = ""
        bgm_plan = normalized["audio"]["bgm"]
        if bgm_plan:
            kb_uuid, doc_uuid = self._resolve_item_refs(
                account_id=account_id,
                kb_ref=str(bgm_plan.get("knowledge_base_id") or default_kb),
                document_ref=bgm_plan["document_id"],
            )
            docs = self._load_source_documents(
                account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
            )
            if not docs:
                raise VideoEditError(f"BGM 素材不存在：document_id={bgm_plan['document_id']}")
            bgm_url = self._document_download_url(docs[0])

        overlay_urls: list[str] = []
        for index, overlay in enumerate(normalized.get("overlays") or []):
            kb_uuid, doc_uuid = self._resolve_item_refs(
                account_id=account_id,
                kb_ref=str(overlay.get("knowledge_base_id") or default_kb),
                document_ref=overlay["document_id"],
            )
            docs = self._load_source_documents(
                account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
            )
            if not docs:
                raise VideoEditError(
                    f"贴纸/画中画素材不存在：document_id={overlay['document_id']}"
                )
            overlay_urls.append(self._document_download_url(docs[0]))

        ass_text = ""
        if normalized["subtitles"]["cues"]:
            ass_text = render_ass(
                normalized["subtitles"]["cues"],
                width=normalized["output"]["width"],
                height=normalized["output"]["height"],
            )

        return {
            "plan": normalized,
            "clips": clip_urls,
            "bgm": bgm_url,
            "overlays": overlay_urls,
            "ass": ass_text,
            "name": str(name or normalized["output"]["name"] or "成片").strip(),
        }

    # ------------------------------------------------------------------ #
    #  成片渲染编排（单一权威：video_finish 工具与出片草稿共用）
    # ------------------------------------------------------------------ #
    def render_finish_plan(
        self,
        *,
        account: Any,
        knowledge_base_id: str,
        plan: dict,
        name: str = "",
    ) -> dict[str, Any]:
        """「编辑计划 → 本机渲染 → 落库」的完整编排（不抛异常，失败返回可读 error）。

        调用方：``video_finish`` 工具（一次性出片）与 ``VideoDraftService.start_render``
        （草稿渲染）——两处共用这一份编排（禁止平行实现）。

        返回 ``{ok: True, document_id, artifact?, local_path?, message}`` 或
        ``{ok: False, error, unavailable?}``（unavailable=True 表示桌面端不可用，
        调用方可给出「打开桌面客户端」的可读指引）。

        成功结果附带成片元信息：``duration_sec``/``width``/``height``（worker 实测）与
        ``planned_sec``（按计划估算）——Agent 的「15±0.5 秒」类硬约束自检靠它们，
        没有就只能另起 shell 反复试（历史缺陷见 2026-10-19 验收报告）。
        """
        from internal.core.tools.builtin_tools.providers.video_render_tools.local_render_runner import (
            fetch_local_artifact,
            finish_on_local_device,
        )

        try:
            # 服务端只做编排：解析引用、签名素材直链、渲染 ASS 字幕
            finish_payload = self.build_finish_payload(
                account=account,
                knowledge_base_id=str(knowledge_base_id or "").strip(),
                plan=plan,
                name=str(name or "").strip(),
            )
        except VideoEditError as exc:
            return {"ok": False, "error": str(exc)}
        except ValueError as exc:  # normalize_plan 的可读校验错误
            return {"ok": False, "error": str(exc)}

        # 计划视角的成片时长（Σ段 − 转场重叠）：与实测 duration_sec 一起回给 Agent，
        # 让它一眼看出「差多少、差在哪」（转场重叠是最常见的短于预期原因）。
        from internal.core.video.ffmpeg_finish import estimate_output_seconds

        planned_sec = estimate_output_seconds(finish_payload.get("plan") or {})

        # 目标库是本地库时：先取设备上的本地库根目录，作为 persist_dir 交给 worker，
        # 让产物**落到稳定目录**（worker 的临时工作目录会被清扫，不能作为长期路径）。
        from app.http.module import injector as _injector
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.service.local_kb_storage_service import resolve_local_kb_root

        account_id = str(getattr(account, "id", "") or "")
        persist_dir = ""
        local_device_id = ""
        try:
            target_base = _injector.get(KnowledgeBaseService).get_or_create_render_output_base(account)
            if str(getattr(target_base, "storage_location", "") or "cloud") == "local":
                root_result = resolve_local_kb_root(
                    account_id=account_id,
                    # 库级自定义目录（建库时可选；空=桌面端默认根）
                    explicit_root=str(getattr(target_base, "local_root", "") or ""),
                )
                if not root_result.get("ok"):
                    return {
                        "ok": False,
                        "error": (
                            f"{root_result.get('error')}。"
                            "（本地知识库的成片保存在你的电脑上，需要桌面客户端在线）"
                        ),
                    }
                persist_dir = str(root_result.get("root") or "")
                local_device_id = str(root_result.get("device_id") or "")
        except Exception:  # noqa: BLE001 - 解析失败按云端路径处理
            logger.warning("解析本地库根目录失败（按云端路径处理）", exc_info=True)

        # **本机执行**（与 composition 渲染同通道）：重活不上服务器
        local = finish_on_local_device(
            finish_payload=finish_payload,
            account_id=account_id,
            name=finish_payload["name"],
            persist_dir=persist_dir,
        )
        if not local.get("ok"):
            if local.get("unavailable"):
                return {
                    "ok": False,
                    "unavailable": True,
                    "error": (
                        f"{local.get('error')}。成片精修是重任务，默认只在你自己的电脑上执行"
                        "（避免占满服务器）；请在电脑上打开桌面客户端后重试，"
                        "或先用 video_trim / video_concat 做轻量剪辑。"
                    ),
                }
            return {"ok": False, "error": local.get("error") or "本机成片精修失败"}

        # **本地库**（成品库/目标库 storage_location=local）：成片本来就在用户电脑上，
        # 直接登记本机路径——不取回字节、不上传云端（免一次上传+一次下载）。
        from internal.service.desktop_device_service import DesktopDeviceService

        target_base = None
        try:
            target_base = _injector.get(KnowledgeBaseService).get_or_create_render_output_base(account)
        except Exception:  # noqa: BLE001 - 解析失败按云端路径处理
            logger.warning("解析成品库失败（按云端路径处理）", exc_info=True)
        if target_base is not None and str(getattr(target_base, "storage_location", "") or "cloud") == "local":
            device = None
            try:
                device = _injector.get(DesktopDeviceService).resolve_active_device(account.id)
            except Exception:  # noqa: BLE001
                logger.warning("解析本机设备失败（device_id 留空）", exc_info=True)
            try:
                stored = self.store_local_artifact(
                    account=account,
                    name=finish_payload["name"],
                    base=target_base,
                    device_local_path=str(local.get("path") or ""),
                    device_id=local_device_id or str(getattr(device, "device_id", "") or ""),
                    size_bytes=int(local.get("size_bytes") or 0),
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("本机成片登记到本地库失败", exc_info=True)
                return {
                    "ok": False,
                    "error": f"成片已在本机生成，但登记到本地库失败：{exc}",
                }
            payload: dict[str, Any] = {
                "ok": True,
                "document_id": stored.get("document_id"),
                "message": "成片已在你的电脑上完成，并作为**本地文件**登记（未上传云端，不占云端容量）",
                "local_path": str(local.get("path") or ""),
                **_media_info_of(local),
                "planned_sec": planned_sec,
            }
            if stored.get("artifact"):
                payload["artifact"] = stored["artifact"]
            return payload

        fetched = fetch_local_artifact(
            account_id=account_id, artifact_path=str(local.get("path") or "")
        )
        if not fetched.get("ok"):
            return {"ok": False, "error": f"取回本机成片失败：{fetched.get('error')}"}
        try:
            stored = self.store_local_artifact(
                account=account, content=fetched["content"], name=finish_payload["name"]
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("本机成片落库失败", exc_info=True)
            return {"ok": False, "error": f"成片已在本机生成，但存入成品库失败：{exc}"}

        payload = {
            "ok": True,
            "document_id": stored.get("document_id"),
            "message": "成片已在你的电脑上完成并存入成品库",
            **_media_info_of(local),
            "planned_sec": planned_sec,
        }
        if stored.get("artifact"):
            payload["artifact"] = stored["artifact"]
        return payload

    def store_uploaded_bytes(
        self, *, account: Any, base: Any, name: str, content: bytes
    ) -> dict[str, Any]:
        """把字节内容作为**普通素材**上传进知识库（走用户上传路径，触发索引/L2 解析）。

        与 `store_local_artifact` 的区别：后者是「渲染产物」语义（走 store_render_output），
        本方法是「用户素材」语义（走 upload_document）——风格学习的参考视频与画像文档
        都属于后者：参考视频需要 L2 解析（ASR 转写 + 视觉时间线）才能支撑内容风格分析。
        """
        from io import BytesIO

        from werkzeug.datastructures import FileStorage

        from app.http.module import injector
        from internal.service.knowledge_base_service import KnowledgeBaseService

        if not content:
            raise VideoEditError("上传内容为空")
        service = injector.get(KnowledgeBaseService)
        file = FileStorage(stream=BytesIO(content), filename=name or "upload.bin")
        document = service.upload_document(base.id, file, account)
        result: dict[str, Any] = {"document_id": str(document.id)}
        artifact = service.build_output_artifact(document)
        if artifact:
            result["artifact"] = artifact
        return result

    def build_style_payload(
        self,
        *,
        account: Any,
        knowledge_base_id: str,
        document_ids: list[str] | None = None,
        link: str = "",
        frames: int = 3,
        scene_threshold: float = 0.25,
    ) -> dict[str, Any]:
        """组装风格探测负载（本机执行）：把参考素材解析成直链。

        两种输入：① 已在知识库里的参考素材（document_ids）；② 外部链接（link，已由
        调用方下载入库后再传 document_ids）。本方法只认 **document_ids**——下载与入库
        由工具层完成，服务端在这里只做「引用 → 签名直链」。
        """
        account_id = str(getattr(account, "id", "") or "")
        payloads: list[dict[str, Any]] = []
        for ref in document_ids or []:
            kb_uuid, doc_uuid = self._resolve_item_refs(
                account_id=account_id,
                kb_ref=str(knowledge_base_id or "").strip(),
                document_ref=str(ref),
            )
            docs = self._load_source_documents(
                account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
            )
            if not docs:
                raise VideoEditError(f"参考素材不存在：document_id={ref}")
            payloads.append(
                {
                    "document_id": str(docs[0].id),
                    "name": str(getattr(docs[0], "name", "") or ""),
                    "source": self._document_download_url(docs[0]),
                }
            )
        return {
            "samples": payloads,
            "link": str(link or ""),
            "frames": int(frames or 3),
            "scene_threshold": float(scene_threshold or 0.25),
        }

    def build_subtitle_payload(
        self,
        *,
        account: Any,
        knowledge_base_id: str,
        document_id: str,
        cues: list[dict[str, Any]] | None,
        name: str = "",
    ) -> dict[str, Any]:
        """组装**本机执行**所需的字幕烧录负载：源直链 + SRT 文本。

        服务端负责「引用解析 + 时间轴解析（复用入库时的 ASR 时间轴，缺失才重跑 ASR）+
        SRT 渲染」；**烧录（重编码）在本机执行**——设备自带中文字体，服务端不再依赖
        镜像里的 fonts-noto-cjk。
        """
        account_id = str(getattr(account, "id", "") or "")
        kb_uuid, doc_uuid = self._resolve_item_refs(
            account_id=account_id,
            kb_ref=str(knowledge_base_id or "").strip(),
            document_ref=str(document_id or "").strip(),
        )
        docs = self._load_source_documents(
            account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
        )
        if not docs:
            raise VideoEditError(f"素材不存在：document_id={document_id}")
        document = docs[0]
        # 时间轴：显式 cues > 复用入库时的 ASR 时间轴（零成本）> 兜底重跑 ASR
        # （ASR 依赖服务端模型，属平台既有能力，不在「视频加工重活」范畴）
        if cues:
            resolved_cues = list(cues)
        else:
            resolved_cues = self._load_stored_cues(document)
            if not resolved_cues:
                with tempfile.TemporaryDirectory(prefix="video-subtitle-cues-") as work:
                    source = self._prepare_source_file(document, Path(work))
                    resolved_cues = self._transcribe_source(source)
        if not resolved_cues:
            raise VideoEditError(
                "未能生成字幕时间轴：素材未留存语音时间戳，重新识别也未返回带时间轴的结果。"
                "请确认素材含清晰人声，或在调用时显式提供 cues。"
            )
        return {
            "source": self._document_download_url(document),
            "srt": render_srt(resolved_cues),
            "name": str(name or "").strip() or "字幕视频",
        }

    def build_clean_payload(
        self,
        *,
        account: Any,
        knowledge_base_id: str,
        document_id: str,
        ops: dict[str, Any],
        extract_audio: bool = False,
        name: str = "",
    ) -> dict[str, Any]:
        """组装**本机执行**所需的素材加工负载：源直链 + 加工计划。

        服务端只解析引用与签名直链；画面尺寸探测、裁切/水印框校验、重编码都在
        用户设备上完成（`ffmpeg_asset` 的纯函数由 worker 调用）。
        """
        account_id = str(getattr(account, "id", "") or "")
        kb_uuid, doc_uuid = self._resolve_item_refs(
            account_id=account_id,
            kb_ref=str(knowledge_base_id or "").strip(),
            document_ref=str(document_id or "").strip(),
        )
        docs = self._load_source_documents(
            account=account, knowledge_base_id=kb_uuid, document_ids=[doc_uuid]
        )
        if not docs:
            raise VideoEditError(f"素材不存在：document_id={document_id}")
        source_url = self._document_download_url(docs[0])
        return {
            "source": source_url,
            "ops": dict(ops or {}),
            "extract_audio": bool(extract_audio),
            "name": str(name or "").strip() or "素材加工",
        }

    def store_local_artifact(
        self,
        *,
        account: Any,
        content: bytes = b"",
        name: str,
        base: Any = None,
        media_type: str = "video",
        device_local_path: str = "",
        device_id: str = "",
        size_bytes: int = 0,
    ) -> dict[str, Any]:
        """把本机回传的产物写入知识库（默认成品库；`base` 可指定目标知识库）。

        `base` 用于素材加工：去水印/提清晰度/抽音频的产物应回到**用户素材库**，
        便于直接当剪辑素材或 BGM 复用（而非混进成品库）。

        **本地库（base.storage_location=local）**：产物本来就在用户电脑上，直接登记
        `device_local_path`（不传云端、不占云端容量）；此时 `content` 可以为空——
        调用方无需把大文件读回服务端。跨设备不可用、解析按需拉取，属既定取舍。
        """
        is_local_target = (
            str(getattr(base, "storage_location", "") or "cloud") == "local"
        )
        if is_local_target:
            if not str(device_local_path or "").strip():
                raise VideoEditError("本地库产物缺少本机路径（device_local_path）")
            with tempfile.TemporaryDirectory(prefix="video-finish-store-") as work:
                # 只为满足 store_render_output 的「路径存在」前置：登记的是本机真实路径，
                # 这里建占位文件仅为通过校验，不读它的内容。
                suffix = "m4a" if str(media_type) == "audio" else "mp4"
                placeholder = Path(work) / f"output.{suffix}"
                placeholder.write_bytes(b"")
                return self._store_output(
                    account=account,
                    video_path=placeholder,
                    name=name,
                    base=base,
                    media_type=media_type,
                    device_local_path=str(device_local_path).strip(),
                    device_id=device_id,
                    size_bytes=size_bytes,
                )
        if not content:
            raise VideoEditError("本机回传的产物为空")
        with tempfile.TemporaryDirectory(prefix="video-finish-store-") as work:
            # 扩展名随媒体类型：音频存 .m4a（标成 .mp4 会让下游把它当视频素材）
            suffix = "m4a" if str(media_type) == "audio" else "mp4"
            target = Path(work) / f"output.{suffix}"
            target.write_bytes(content)
            return self._store_output(
                account=account, video_path=target, name=name, base=base,
                media_type=media_type,
            )

    # ── 自动字幕：时间轴解析 ─────────────────────────────────────────────

    def _load_document_segments(self, document_id: Any) -> list[Any]:
        """取出该素材的全部片段（独立方法便于测试替换）。"""
        from app.http.module import injector
        from internal.model import KnowledgeSegment
        from internal.service.knowledge_base_service import KnowledgeBaseService

        session = injector.get(KnowledgeBaseService).db.session
        return session.query(KnowledgeSegment).filter(
            KnowledgeSegment.knowledge_document_id == document_id,
        ).all()

    def _load_stored_cues(self, document: Any) -> list[dict[str, Any]]:
        """读取 L1 解析时留存的 ASR 时间轴（`metadata.transcript_segments`）。

        优先复用已落库的时间轴：素材入库时已跑过一次 ASR，重跑既慢、又可能
        得到不一致的分段，还会多消耗一次 ASR 配额。
        """
        document_id = getattr(document, "id", None)
        if document_id is None:
            return []

        cues: list[dict[str, Any]] = []
        for row in self._load_document_segments(document_id):
            metadata = getattr(row, "metadata_", None) or {}
            raw = metadata.get("transcript_segments")
            if not isinstance(raw, list):
                continue
            cues.extend(cue for cue in raw if isinstance(cue, dict))
        # 多片段合并后必须按时间排序：SRT 时间码乱序会让部分播放器错位
        return sorted(cues, key=lambda cue: float(cue.get("start") or 0.0))

    def _transcribe_source(self, source_path: str | Path) -> list[dict[str, Any]]:
        """对本地视频重跑 ASR 得到时间轴（独立方法便于测试替换）。

        这是「素材入库时未留存时间轴」时的兜底路径：抽取音轨 → 带时间轴 ASR。
        音轨落在临时目录内，随上下文退出整体回收。
        """
        from io import BytesIO

        from werkzeug.datastructures import FileStorage

        from app.http.module import injector
        from internal.core.vision.vision_invoke import extract_video_audio
        from internal.service.audio_service import AudioService

        with tempfile.TemporaryDirectory(prefix="video-subtitle-asr-") as work:
            audio_path = os.path.join(work, f"{uuid4().hex}.wav")
            try:
                extract_video_audio(str(source_path), audio_path)
            except RuntimeError as exc:
                if "视频无音轨" in str(exc):
                    raise VideoEditError(
                        "该素材没有音轨，无法自动生成字幕：请改用带人声的素材，"
                        "或在调用时显式提供字幕内容（cues）。"
                    ) from exc
                raise
            with open(audio_path, "rb") as fh:
                content = fh.read()

        file_storage = FileStorage(
            stream=BytesIO(content),
            filename=os.path.basename(audio_path),
            content_type="audio/wav",
        )
        _, cues = injector.get(AudioService).audio_to_text_with_segments(file_storage)
        return [cue for cue in (cues or []) if isinstance(cue, dict)]

    def _load_timeline_segments(self, document: Any) -> list[dict[str, Any]]:
        """收集该素材的 L1 时间线段落（`metadata.source=vision_timeline`）。

        KB-P4.5 起 L1 视频解析把「批次化时间线叙述」段落写入
        `KnowledgeSegment.metadata`，字段含 `start_sec / end_sec /
        anchor_type / anchor_text / speech_text`。这些段落即 KB-P4 剪辑
        的定位挂载点——返回按 `start_sec` 升序的时间线段落清单，供选段。
        """
        document_id = getattr(document, "id", None)
        if document_id is None:
            return []

        timeline: list[dict[str, Any]] = []
        for row in self._load_document_segments(document_id):
            metadata = getattr(row, "metadata_", None) or {}
            if metadata.get("source") != "vision_timeline":
                continue
            start = metadata.get("start_sec")
            end = metadata.get("end_sec")
            if start is None or end is None:
                continue
            timeline.append({
                "start_sec": float(start),
                "end_sec": float(end),
                "anchor_type": metadata.get("anchor_type", ""),
                "anchor_text": metadata.get("anchor_text", ""),
                "speech_text": metadata.get("speech_text", ""),
            })
        # 段落必须按时间升序；剪第 N 段依此序号稳定定位
        return sorted(timeline, key=lambda seg: float(seg["start_sec"] or 0.0))

    def _resolve_trim_range(
        self, *, document: Any, segment_index: int | None,
        start_sec: float | None, end_sec: float | None,
    ) -> tuple[float, float | None]:
        """确定裁剪区间：按时间线段落选段优先，否则用调用方手填秒数。

        `segment_index` 为 1-based（用户说「裁第 2 段」对应 2）。越界/无段落
        时报可读错误，不静默截错段；未提供 `segment_index` 时维持既有
        手填秒数语义（`_load_document_segments` 零成本不触碰）。
        """
        if segment_index is None:
            return float(start_sec or 0.0), None if end_sec is None else float(end_sec)

        timeline = self._load_timeline_segments(document)
        if segment_index < 1 or segment_index > len(timeline):
            raise VideoEditError(
                f"时间线段落序号 {segment_index} 越界：该素材共有 {len(timeline)} 段。"
                "请提供有效序号，或用 start_sec/end_sec 直接指定秒数。"
            )
        target = timeline[segment_index - 1]
        logger.info(
            "按时间线段落选段 document_id=%s segment_index=%s (%.2f~%.2f, %s)",
            getattr(document, "id", None), segment_index,
            target["start_sec"], target["end_sec"], target.get("anchor_text", ""),
        )
        return float(target["start_sec"]), float(target["end_sec"])
