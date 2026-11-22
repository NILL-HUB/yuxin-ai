"""视频分析工具（对齐 Hermes `vision_tools.py::video_analyze_tool`）。

Hermes 把整个视频 base64 打包为 ``video_url`` 直传多模态模型；本平台多数视觉
模型只支持图片输入，因此采用“抽帧 + 逐帧视觉分析 + 汇总”的降级路径：

- 下载视频（SSRF 防护 + 大小上限）；
- 抽取 3 个代表帧（首/中/尾），优先用 ffmpeg CLI，其次 imageio_ffmpeg；
- 每个关键帧调用平台视觉模型，最后汇总分析结果。

无抽帧后端可用时返回明确错误提示，避免静默失败。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import shutil
import socket
import tempfile
import urllib.request
from typing import Any
from urllib.parse import urlparse

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from internal.core.vision.vision_invoke import (
    extract_video_frames_with_offsets,
    invoke_vision_model,
    invoke_vision_model_multi,
    path_to_data_uri,
    probe_duration_sec,
)

logger = logging.getLogger(__name__)

_MAX_VIDEO_BYTES = 50 * 1024 * 1024


def _is_safe_video_url(url: str) -> tuple[bool, str]:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False, "URL 无法解析"
    if parsed.scheme not in {"http", "https"}:
        return False, "仅支持 http/https"
    host = (parsed.hostname or "").lower()
    if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
        return False, "禁止访问本地地址"
    try:
        ips = {item[4][0] for item in socket.getaddrinfo(host, None)}
    except OSError:
        return False, "域名无法解析"
    for ip in ips:
        try:
            if ipaddress.ip_address(ip).is_private or ipaddress.ip_address(ip).is_loopback:
                return False, "禁止访问内网地址"
        except ValueError:
            continue
    return True, ""


def _download_video(url: str, destination: str) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0",
            "Accept": "video/*,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as resp:
        raw = resp.read(_MAX_VIDEO_BYTES + 1)
    if len(raw) > _MAX_VIDEO_BYTES:
        raise ValueError("视频超过大小限制（50MB）")
    with open(destination, "wb") as fh:
        fh.write(raw)


class VideoAnalyzeInput(BaseModel):
    video_url: str = Field(..., description="视频的 http(s) URL")
    prompt: str = Field(
        default="请分析这段视频的内容：描述画面主体、场景变化、字幕文字与关键动作。",
        description="分析要求",
    )


def _resolve_kb_video_url(value: str) -> tuple[str, str]:
    """把知识库 document_id / 文件名解析为可下载的签名 URL；返回 (url, error)。

    实测缺陷（2026-11-21）：用户让小钰「把知识库素材做成成片」时，她按
    list_knowledge_base_documents 拿到的 document_id 调 video_analyze，被
    「仅支持 http/https」直接拒绝 → 读不到素材时长/画面内容，整条创作链路断在
    第一步。知识库素材的规范入口就是 document_id/文件名，这里补齐解析。
    """
    import uuid as _uuid

    from internal.extension.database_extension import db
    from internal.model import KnowledgeDocument, UploadFile
    from internal.service.cos_service import CosService

    try:
        doc = None
        try:
            doc = (
                db.session.query(KnowledgeDocument)
                .filter(KnowledgeDocument.id == _uuid.UUID(value))
                .first()
            )
        except (ValueError, TypeError):
            doc = None
        if doc is None:
            doc = (
                db.session.query(KnowledgeDocument)
                .filter(KnowledgeDocument.name == value)
                .order_by(KnowledgeDocument.created_at.desc())
                .first()
            )
        if doc is None:
            return "", (
                f"知识库里找不到该素材：{value}。请先用 list_knowledge_base_documents "
                "取准确的 document_id 或文件名。"
            )
        file_id = (doc.metadata_ or {}).get("upload_file_id")
        if not file_id:
            return "", f"素材缺少文件记录：{value}"
        record = db.session.query(UploadFile).filter(UploadFile.id == file_id).first()
        if record is None or not record.key:
            return "", f"素材文件不存在：{value}"
        return CosService.get_file_url(record.key), ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("解析知识库素材地址失败 value=%s", value, exc_info=True)
        return "", f"解析素材地址失败：{exc}"


class VideoAnalyzeTool(BaseTool):
    name: str = "video_analyze"
    description: str = (
        "看视频并理解内容：按时间均匀抽多帧（默认 8，可 3–12 帧，带时间戳）**一次性喂给多模态模型**，"
        "按时间轴描述画面、划分段落与转场、逐字抄录画面文字（字幕/书法/招牌）、判断镜头语言。"
        "用于审阅成片、核对字幕、回答「这条视频讲什么 / 由几段组成 / 有没有字幕」。"
        "**video_url 可直接传知识库素材的 document_id 或文件名**（内部解析为下载地址），"
        "也可传 http(s) URL。"
    )
    args_schema: type[BaseModel] = VideoAnalyzeInput
    # 主 run 的停止令牌（FunctionCallAgent 注入）：用户点终止后不再白跑抽帧/VLM 调用
    cancel_token: Any = None

    def _cancelled(self) -> bool:
        """用户是否已请求停止（令牌缺失/异常时视为未停止）。"""
        token = getattr(self, "cancel_token", None)
        if token is None:
            return False
        try:
            return bool(token.is_cancelled())
        except Exception:  # noqa: BLE001
            return False

    def _run(
        self,
        video_url: str,
        prompt: str = "",
        frame_count: int = 8,
        **kwargs: Any,
    ) -> str:
        normalized_url = str(video_url or "").strip()
        if not normalized_url:
            return json.dumps({"ok": False, "error": "视频 URL 不能为空"}, ensure_ascii=False)
        # 知识库素材（document_id / 文件名）→ 签名 URL；http(s) 原样使用
        if not normalized_url.lower().startswith(("http://", "https://")):
            resolved, resolve_error = _resolve_kb_video_url(normalized_url)
            if resolve_error:
                return json.dumps({"ok": False, "error": resolve_error}, ensure_ascii=False)
            normalized_url = resolved
        safe, reason = _is_safe_video_url(normalized_url)
        if not safe:
            return json.dumps({"ok": False, "error": reason}, ensure_ascii=False)
        user_ask = str(prompt or "").strip()

        if self._cancelled():
            return json.dumps(
                {"ok": False, "cancelled": True, "error": "已按用户请求停止（未开始分析）"},
                ensure_ascii=False,
            )
        video_path = tempfile.mktemp(suffix=os.path.splitext(urlparse(normalized_url).path)[1] or ".mp4")
        frames_dir = tempfile.mkdtemp(prefix="video_frames_")
        try:
            _download_video(normalized_url, video_path)
            duration = probe_duration_sec(video_path)
            # 关键改造（2026-11-21 实测）：旧实现**逐帧单独调用**视觉模型，每次只给一张
            # 静态图，模型明确回答「无法判断时间顺序」——等于看不见视频。这里按时间均匀
            # 抽多帧（默认 8，可 3–12）**一次调用**喂给多模态模型，并给出每帧时间戳，
            # 让它能做时间轴叙述、段落划分、转场判断与画面文字逐字抄录。
            extracted = extract_video_frames_with_offsets(
                video_path, frames_dir, max(3, min(int(frame_count or 8), 12))
            )
            if not extracted:
                return json.dumps(
                    {"ok": False, "error": "视频抽帧失败（无可分析画面）"}, ensure_ascii=False
                )
            if self._cancelled():
                return json.dumps(
                    {
                        "ok": False,
                        "cancelled": True,
                        "error": "已按用户请求停止（已完成抽帧，跳过视觉分析）",
                    },
                    ensure_ascii=False,
                )
            timeline = "、".join(
                f"第{i + 1}帧≈{frame.time_offset:.1f}s" for i, frame in enumerate(extracted)
            )
            vision_prompt = (
                f"下面是同一条视频按时间顺序均匀抽取的 {len(extracted)} 帧"
                f"（全片约 {duration:.1f} 秒）：{timeline}。"
                "请把它们当作**一条连续视频**来理解（不是若干张无关图片），按以下结构回答：\n"
                "1) 时间轴：从 0 秒到结尾逐段描述画面（人物/物体/动作/场景/光线），标注每段大致起止秒；\n"
                "2) 段落与转场：这条视频由几段画面/镜头组成？段落边界在哪些秒？段落间是否有内容突变"
                "（换了主体/场景/色调）；\n"
                "3) 画面文字：**逐字抄录**画面里出现的一切文字（字幕/唱词/书法/招牌/包装），"
                "看不清就写「第X帧文字模糊」，不要编造；\n"
                "4) 镜头语言：景别（特写/中景/全景）、运镜（固定/推移/手持）、构图与色调；\n"
                "5) 若用户给了具体问题，先直接回答它，再给上面结构。\n"
                + (f"用户问题：{user_ask}" if user_ask else "")
            )
            image_uris = [path_to_data_uri(frame.path) for frame in extracted]
            fallback_note = ""
            try:
                analysis = invoke_vision_model_multi(image_uris, vision_prompt)
            except Exception as exc:  # noqa: BLE001
                logger.warning("多帧联合分析失败，回退逐帧", exc_info=True)
                fallback_note = f"（多帧联合调用失败，已回退逐帧：{exc}）\n"
                analysis = "\n\n".join(
                    f"帧 {i}（{frame.time_offset:.1f}s）："
                    f"{invoke_vision_model(path_to_data_uri(frame.path), vision_prompt)}"
                    for i, frame in enumerate(extracted, 1)
                )
            return json.dumps(
                {
                    "ok": True,
                    "frame_count": len(extracted),
                    "duration_sec": round(duration, 2),
                    "timeline": [round(frame.time_offset, 2) for frame in extracted],
                    "analysis": (fallback_note + str(analysis or "")).strip(),
                },
                ensure_ascii=False,
            )
        except Exception as exc:
            logger.warning("视频分析失败", exc_info=True)
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        finally:
            try:
                os.remove(video_path)
            except OSError:
                pass
            try:
                shutil.rmtree(frames_dir, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass

    async def _arun(
        self, video_url: str, prompt: str = "", frame_count: int = 8, **kwargs: Any
    ) -> str:
        return self._run(
            video_url=video_url, prompt=prompt, frame_count=frame_count, **kwargs
        )


def video_analyze(**kwargs: Any) -> BaseTool:
    return VideoAnalyzeTool()
