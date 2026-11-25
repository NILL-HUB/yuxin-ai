"""素材封面帧服务：为工作台可视化（出片草稿时间轴等）提供素材首帧/封面。

**为什么需要（2026-10-16 用户反馈）**：时间轴此前是纯色数据条（"#1 5.0s"），
只有 Agent 看得懂 JSON 语义、人看不懂画面——升级为**画面轨道**需要每个
素材有缩略图；而 `knowledge_document` 没有封面字段，故按需生成：

- 视频：复用 `internal.core.vision.vision_invoke.extract_video_frames_in_range`
  抽 `[at, at+0.5s)` 的首帧，**直接喂签名 URL**（ffmpeg 支持 http 输入——
  避免把整段素材下载到服务端）；
- 图片：下载原字节直接返回（统一代理——前端拿不到内部签名 URL）；
- 音频等其他类型：不可视 → 抛可读错误（前端用图标兜底）。

磁盘缓存：`api/storage/poster-cache/`（容器卷内）——二次访问零成本；`at`
参与缓存键（不同时间点不同帧）。归属校验复用
`KnowledgeBaseService.get_document_detail`（知识库 + 文档双重校验，不绕权限）。
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
from typing import Any
from uuid import UUID

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import KnowledgeDocument
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

# 抽帧时间点（秒）：略大于 0，避开部分素材的首帧黑场
DEFAULT_AT_SEC = 0.5
# 胶片条（时间轴片段块的多帧底图）：每秒 1 帧、最多 12 帧（块宽有限，再密看不清）
STRIP_FRAMES_PER_SEC = 1.0
STRIP_MAX_FRAMES = 12
# 胶片帧高（像素）：取块高 44 的 2 倍，高清屏下不糊
STRIP_FRAME_HEIGHT = 88
# 缓存目录：绝对定位到 api 根（service 文件位于 api/internal/service/），
# 不依赖进程 cwd（api 容器 cd /app/api，celery 等入口未必一致）
_API_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_POSTER_CACHE_DIR = os.path.join(_API_ROOT, "storage", "poster-cache")

# 扩展名 → mime：素材的 upload_file.mime_type 常为 application/octet-stream
# （实测 2026-10-16：抄经素材 mime_type=octet-stream），必须按扩展名兜底判定
# 图片/视频，否则封面接口一律报"不支持该类型"。
_MIME_BY_EXT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}
# 图片 mime → 缓存文件扩展（仅图片走"原图直返"缓存）
_EXT_BY_IMAGE_MIME = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}


@inject
class DocumentPosterService(BaseService):
    """素材封面（视频首帧 / 图片原图）生成与缓存。"""

    def __init__(self, db: SQLAlchemy = None):
        # 手写 __init__：@inject 类若无自有构造，injector 会去装饰 object.__init__
        # （wrapper_descriptor）并抛 AttributeError（实测 2026-10-16 应用 import 崩）
        self.db = db

    def get_or_render_poster(
        self,
        *,
        account: Any,
        document_id: Any,
        at_sec: Any = None,
    ) -> tuple[bytes, str]:
        """返回 ``(content, mime)``；素材不可视（音频等）抛 ValidateErrorException。

        只接收 document_id：素材 id 全局唯一，服务端按文档**真实归属**解析知识库并
        校验归属（与 `resolve_kb_and_document_refs` 的 kb 缺省分支同哲学）——调用方
        （前端）拿到的 plan 里 items 级 kb 可能为空（模型漏填、落库不补），要求它传
        kb 会静默丢封面（实测：贴纸轨无缩略图）。
        """
        at = self._normalize_at(at_sec)
        document, upload_file, key, mime = self._load_target(
            account=account,
            document_id=document_id,
        )

        if mime.startswith("image/"):
            cache_path = os.path.join(_POSTER_CACHE_DIR, f"{document.id}_src{self._ext_of(key, mime)}")
            cached = self._read_cache(cache_path)
            if cached is not None:
                return cached, _MIME_BY_EXT.get(os.path.splitext(cache_path)[1].lower(), mime)
            content = self._download_bytes(key)
            self._write_cache(cache_path, content)
            return content, mime

        if mime.startswith("video/"):
            cache_path = os.path.join(_POSTER_CACHE_DIR, f"{document.id}_poster_{at}.jpg")
            cached = self._read_cache(cache_path)
            if cached is not None:
                return cached, "image/jpeg"
            content = self._extract_frame(key=key, at=at)
            self._write_cache(cache_path, content)
            return content, "image/jpeg"

        raise ValidateErrorException("该素材类型不支持封面预览（仅图片/视频）")

    def get_or_render_strip(
        self,
        *,
        account: Any,
        document_id: Any,
        start_sec: Any,
        duration_sec: Any,
    ) -> tuple[bytes, str]:
        """片段**多帧胶片条**（一张横向拼接长图；时间轴块底图 = 剪映式胶片）。

        frames = min(12, ceil(duration))（每秒 1 帧）；ffmpeg `tile=Nx1` 一次
        产出拼接图。仅视频素材支持（图片素材单帧即可——前端直接铺 poster）。
        """
        document, upload_file, key, mime = self._load_target(
            account=account, document_id=document_id
        )
        if not mime.startswith("video/"):
            raise ValidateErrorException("仅视频素材支持胶片条（图片请用 poster）")

        start = self._normalize_at(start_sec)
        try:
            duration = float(duration_sec)
        except (TypeError, ValueError):
            duration = 0.0
        duration = max(0.2, min(duration or 0.2, 600.0))
        frames = self._strip_frame_count(duration)

        cache_path = os.path.join(
            _POSTER_CACHE_DIR, f"{document.id}_strip_{start}_{duration:.1f}_{frames}.jpg"
        )
        cached = self._read_cache(cache_path)
        if cached is not None:
            return cached, "image/jpeg"
        content = self._extract_sprite(key=key, start=start, duration=duration, frames=frames)
        self._write_cache(cache_path, content)
        return content, "image/jpeg"

    # ── 内部 ──────────────────────────────────────────────────────────── #

    def _load_target(
        self, *, account: Any, document_id: Any
    ) -> tuple[KnowledgeDocument, Any, str, str]:
        """归属校验 + 取文档与其存储对象；返回 (document, upload_file, key, mime)。

        解析口径（与 `resolve_kb_and_document_refs` 缺省分支一致）：按 document_id
        取文档 → 其所属知识库必须是当前账号的 user_content 库（不绕权限）。
        """
        from app.http.module import injector
        from internal.model.upload_file import UploadFile
        from internal.service.knowledge_base_service import KnowledgeBaseService
        from internal.exception import NotFoundException as _NotFound

        kb_service = injector.get(KnowledgeBaseService)
        try:
            doc_uuid = UUID(str(document_id or "").strip())
        except (ValueError, TypeError, AttributeError):
            raise ValidateErrorException("素材 id 非法") from None
        document = self.get(KnowledgeDocument, doc_uuid)
        if document is None:
            raise _NotFound("素材不存在：请提供有效的素材 id")
        kb_service.get_user_content_base(document.knowledge_base_id, account)

        upload_file = getattr(document, "upload_file", None)
        if upload_file is None and getattr(document, "upload_file_id", None):
            upload_file = (
                self.db.session.query(UploadFile)
                .filter(UploadFile.id == document.upload_file_id)
                .one_or_none()
            )
        key = str(getattr(upload_file, "key", "") or "")
        if not key:
            raise NotFoundException("素材缺少存储对象，无法生成封面")
        mime = self._resolve_mime(str(getattr(upload_file, "mime_type", "") or ""), key)
        return document, upload_file, key, mime

    @staticmethod
    def _resolve_mime(upload_mime: str, key: str) -> str:
        """素材真实 mime：声明值可用则用；octet-stream/空 → 按扩展名兜底。

        实测（2026-10-16）素材 upload_file.mime_type 常为
        application/octet-stream——不兜底会让所有素材判成"不支持的类型"。
        """
        mime = str(upload_mime or "").lower().strip()
        if not mime or mime == "application/octet-stream":
            mime = _MIME_BY_EXT.get(os.path.splitext(key)[1].lower(), mime)
        return mime

    @staticmethod
    def _normalize_at(at_sec: Any) -> float:
        try:
            at = float(at_sec) if at_sec is not None and str(at_sec) != "" else DEFAULT_AT_SEC
        except (TypeError, ValueError):
            at = DEFAULT_AT_SEC
        return max(0.0, min(at, 4 * 3600))  # 上限 4h，防离谱入参

    @staticmethod
    def _ext_of(key: str, mime: str) -> str:
        ext = os.path.splitext(key)[1].lower()
        if ext in _EXT_BY_IMAGE_MIME:
            return ext
        return _EXT_BY_IMAGE_MIME.get(mime, ".png")

    def _download_bytes(self, key: str) -> bytes:
        from app.http.module import injector
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        tmp_dir = tempfile.mkdtemp(prefix="poster-dl-")
        target = os.path.join(tmp_dir, "src.bin")
        try:
            injector.get(RuntimeStorageProxy).download_file(key, target)
            with open(target, "rb") as fh:
                return fh.read()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _extract_frame(self, *, key: str, at: float) -> bytes:
        """视频首帧：**先下载到本地再抽帧**。

        为什么不给 ffmpeg 直接喂签名 URL（最初的实现）：实测 imageio-ffmpeg
        自带构建（v7.0.2）读 HTTPS 输入直接 SIGSEGV；而"下载 + 本地抽帧"实测
        13MB 素材 1.6s + 0.1s（服务器与 COS 同区域），叠加磁盘缓存后二次访问
        零成本——稳定性与速度都更好。
        """
        from app.http.module import injector
        from internal.core.vision.vision_invoke import extract_video_frames_in_range
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        work_dir = tempfile.mkdtemp(prefix="poster-")
        local_video = os.path.join(work_dir, "src.mp4")
        out_dir = os.path.join(work_dir, "frames")
        try:
            injector.get(RuntimeStorageProxy).download_file(key, local_video)
            frames = extract_video_frames_in_range(
                local_video, out_dir, start_sec=at, duration_sec=0.5, frame_count=1
            )
            if not frames:
                raise ValidateErrorException("抽帧失败（素材可能不可读）")
            with open(frames[0].path, "rb") as fh:
                return fh.read()
        except ValidateErrorException:
            raise
        except Exception as exc:  # noqa: BLE001 - ffmpeg 各类失败统一可读化
            logger.warning("视频抽帧失败 key=%s at=%s", key, at, exc_info=True)
            raise ValidateErrorException(f"视频封面生成失败：{exc}") from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def get_playback_url(self, *, account: Any, document_id: Any) -> dict[str, str]:
        """素材**可播放直链**（签名 URL）——时间轴预览播放器的 <video>/<audio> 用它。

        直连存储（不走服务端代理：素材 10MB+，代理每播一次都过服务器不划算）。
        CORS 说明：`<video>` 播放跨域资源无需 CORS 头；canvas.drawImage 跨域
        资源只会"污染画布"（不影响呈现，仅禁 readImageData/toBlob）——预览播放
        两条路径都不需要改存储桶配置。
        """
        from app.http.module import injector
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        _document, _upload_file, key, mime = self._load_target(
            account=account, document_id=document_id
        )
        url = injector.get(RuntimeStorageProxy).get_file_url(key)
        return {"url": str(url), "mime": mime}

    @staticmethod
    def _strip_frame_count(duration_sec: float) -> int:
        """胶片条帧数：每秒 1 帧向上取整，夹在 [1, STRIP_MAX_FRAMES]。"""
        return max(1, min(STRIP_MAX_FRAMES, int(duration_sec * STRIP_FRAMES_PER_SEC + 0.999)))

    def _extract_sprite(
        self, *, key: str, start: float, duration: float, frames: int
    ) -> bytes:
        """多帧胶片：下载素材 → ffmpeg `tile=Nx1` 一次拼出长条图。"""
        from app.http.module import injector
        from internal.core.vision.vision_invoke import _resolve_ffmpeg_exe
        from internal.lib.process_runner import run_command
        from internal.service.storage.runtime_storage_service import RuntimeStorageProxy

        work_dir = tempfile.mkdtemp(prefix="strip-")
        local_video = os.path.join(work_dir, "src.mp4")
        out_path = os.path.join(work_dir, "strip.jpg")
        try:
            injector.get(RuntimeStorageProxy).download_file(key, local_video)
            fps = frames / duration
            cmd = [
                _resolve_ffmpeg_exe(),
                "-y",
                "-ss", f"{start:.3f}",
                "-t", f"{duration:.3f}",
                "-i", local_video,
                "-vf", f"fps={fps:.6f},scale=-2:{STRIP_FRAME_HEIGHT},tile={frames}x1",
                "-frames:v", "1",
                "-q:v", "4",
                out_path,
            ]
            run_command(cmd, timeout=120, check=True)
            with open(out_path, "rb") as fh:
                return fh.read()
        except Exception as exc:  # noqa: BLE001 - ffmpeg 各类失败统一可读化
            logger.warning("胶片条生成失败 key=%s start=%s dur=%s", key, start, duration, exc_info=True)
            raise ValidateErrorException(f"胶片条生成失败：{exc}") from exc
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    @staticmethod
    def _read_cache(cache_path: str) -> bytes | None:
        try:
            if os.path.exists(cache_path) and os.path.getsize(cache_path) > 0:
                with open(cache_path, "rb") as fh:
                    return fh.read()
        except OSError:
            logger.debug("读取封面缓存失败 %s（忽略）", cache_path, exc_info=True)
        return None

    @staticmethod
    def _write_cache(cache_path: str, content: bytes) -> None:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "wb") as fh:
                fh.write(content)
        except OSError:
            logger.warning("写封面缓存失败 %s（忽略，不影响本次返回）", cache_path, exc_info=True)
