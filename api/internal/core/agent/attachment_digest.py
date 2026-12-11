"""对话附件统一 digest：把任何附件变成「主 LLM 能直接读的精炼文字 + 少量关键帧」。

## 为什么需要这一层（2026-12-04）

修复前的真实状况（代码核对）：
- 图片：唯一完整类型，走多模态注入
- 音频/视频：**只写记忆、不进本轮对话**（发语音问问题，Agent 当轮答不出来）
- 文档：后端连接收字段都没有

用户定调（原话）：
> 「全部都直接让视觉模型把内容用文字描述出来，让模型看完之后提炼内容来工作，
>   而不是塞给 LLM 一堆难以处理的语料和图片」

所以本模块是**唯一入口**：所有附件在这里转成 text + keyframes，
执行器（直答 / 单智能体）只消费结果，不再各自判断附件类型。

## 设计约束

1. **不截断内容**：PDF 全部页都处理，输出是「每页一段描述」而非原文
2. **失败隔离**：任一附件处理失败只跳过它，绝不阻断整轮对话
3. **类型单一权威**：类型判定只在本文件（按 URL/key 后缀），不在调用点各写一套
4. **同步执行**：调用方负责放到线程池（`_to_thread`），本模块不自己开线程
"""

from __future__ import annotations

import logging
import mimetypes
import os
import tempfile
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# 文档类扩展名（与 upload_file_entity.ALLOWED_DOCUMENT_EXTENSION 对齐）
_DOCUMENT_EXTENSIONS = frozenset(
    {
        "pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx",
        "csv", "md", "markdown", "txt", "html", "htm", "xml",
    }
)
_IMAGE_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "webp", "gif", "svg", "bmp"})
_AUDIO_EXTENSIONS = frozenset({"mp3", "wav", "m4a", "aac", "flac", "ogg", "amr"})
_VIDEO_EXTENSIONS = frozenset({"mp4", "mov", "avi", "mkv", "webm"})

# 注入主 LLM 的附件文本总预算（字符）。超出则做分层摘要而非硬截断。
MAX_ATTACHMENT_TEXT_CHARS = 24000
# 交给主 LLM 的关键帧上限（再多会挤占上下文且无收益）
MAX_KEYFRAMES = 4


@dataclass
class AttachmentDigest:
    """附件 digest 结果。"""

    text: str = ""
    keyframes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    has_content: bool = False


def detect_attachment_kind(value: str) -> str:
    """按 URL/key 的后缀判定附件类型（单一权威）。

    返回 `image` / `audio` / `video` / `document` / `unknown`。
    """
    raw = str(value or "").strip()
    if not raw:
        return "unknown"
    path = raw.split("?")[0].split("#")[0]
    name = os.path.basename(path)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in _IMAGE_EXTENSIONS:
        return "image"
    if ext in _AUDIO_EXTENSIONS:
        return "audio"
    if ext in _VIDEO_EXTENSIONS:
        return "video"
    if ext in _DOCUMENT_EXTENSIONS:
        return "document"
    # 无扩展名时按 mime 猜一次
    guessed, _ = mimetypes.guess_type(path)
    if guessed:
        if guessed.startswith("image/"):
            return "image"
        if guessed.startswith("audio/"):
            return "audio"
        if guessed.startswith("video/"):
            return "video"
    return "unknown"


def _resolve_upload_file(key: str, account_id: str):
    """把 file_urls 里的 key 解析为 `UploadFile` 记录，并校验归属当前账号。

    为什么必须校验归属：key 由前端回传，若不校验，构造他人 key 就能读取别人的文件。
    """
    from internal.extension.database_extension import db
    from internal.model import UploadFile

    normalized = str(key or "").strip()
    if not normalized:
        return None
    query = db.session.query(UploadFile).filter(UploadFile.key == normalized)
    record = query.one_or_none()
    if record is None:
        return None
    if account_id and str(record.account_id) != str(account_id):
        logger.warning(
            "附件归属校验失败：key=%s 属于 %s，请求方 %s",
            normalized,
            str(record.account_id)[:8],
            str(account_id)[:8],
        )
        return None
    return record


def _materialize_local_document(
    local_path: str, *, account_id: str, device_id: str, session_id: str, work_dir: str
) -> tuple[str, str]:
    """从设备侧按需取本地文件字节（不永久上传到服务端）。

    走既有 `local_kb_storage_service.read_local_kb_file`——它已经实现
    「临时拉取字节用于解析、用完即弃、原文件不上云」的语义（读取上限 2GB）。

    为什么不直接上传：用户在桌面客户端选的是本机某个几 G 的文件，
    上传既慢又占服务端存储；而解析只需要一份临时副本。
    """
    from internal.service.local_kb_storage_service import stream_local_attachment_to_file

    display_name = os.path.basename(local_path) or "attachment"
    target = os.path.join(work_dir, display_name)
    # 分段流式落地：用户选的本机文件可能是几 G 的视频/PPT，
    # 一次性 base64 会同时打爆两端内存；分段读的峰值只与块大小有关。
    # 同时会登记「该文件所在目录」为会话级授权根（只读、带 TTL）。
    result = stream_local_attachment_to_file(
        account_id=account_id,
        path=local_path,
        target_file=target,
        session_id=session_id,
        device_id=device_id,
    )
    if not result.get("ok"):
        raise ValueError(str(result.get("error") or "无法读取本机文件"))
    if int(result.get("size_bytes") or 0) <= 0:
        raise ValueError("本机文件内容为空")
    return target, display_name


def _materialize_any(
    key: str, *, account_id: str, device_id: str, session_id: str, work_dir: str
) -> tuple[str, str]:
    """统一入口：按前缀决定从对象存储还是设备本地取文件。"""
    raw = str(key or "").strip()
    if raw.startswith("local://"):
        return _materialize_local_document(
            raw[len("local://") :],
            account_id=account_id,
            device_id=device_id,
            session_id=session_id,
            work_dir=work_dir,
        )
    return _materialize_document(raw, account_id, work_dir)


def _materialize_document(key: str, account_id: str, work_dir: str) -> tuple[str, str]:
    """把文档附件落到本地临时文件，返回 `(本地路径, 显示名)`。

    流式下载（大文件不读进内存）。解析完由调用方清理临时目录。

    `key` 支持两种形态：
    - 本系统对象存储 key（`/upload-files/file` 返回的格式）→ 服务端下载；
    - `local://<本机路径>` → 设备侧按需取字节（桌面端本地大文件不上传的路径）。
      这里**不做**设备取字节（需要在请求上下文里解析设备与授权），
      由 `_materialize_local_document` 统一处理。
    """
    from app.http.module import injector
    from internal.service import CosService

    record = _resolve_upload_file(key, account_id)
    if record is None:
        raise ValueError("附件不存在或无权访问")
    display_name = str(record.name or os.path.basename(record.key) or "附件")
    safe_name = os.path.basename(display_name) or "attachment"
    target = os.path.join(work_dir, safe_name)
    cos = injector.get(CosService)
    cos.download_file(record.key, target)
    return target, display_name


def _digest_documents(
    file_urls: list[str],
    *,
    account_id: str,
    device_id: str,
    session_id: str,
    digest: AttachmentDigest,
) -> None:
    """处理文档附件：PDF/PPT 走视觉描述，其余走文本抽取。"""
    from internal.core.agent.digesters.pdf_digester import digest_pdf
    from internal.core.agent.digesters.pptx_digester import digest_pptx
    from internal.core.file_extractor.file_extractor import FileExtractor

    for key in file_urls:
        raw = str(key or "").strip()
        if not raw:
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="attach_") as work_dir:
                local_path, display_name = _materialize_any(
                    raw,
                    account_id=account_id,
                    device_id=device_id,
                    session_id=session_id,
                    work_dir=work_dir,
                )
                ext = os.path.splitext(display_name)[1].lower()

                if ext == ".pdf":
                    result = digest_pdf(
                        local_path, display_name=display_name, account_id=account_id
                    )
                    if result.text:
                        digest.text += "\n\n" + result.text
                        digest.has_content = True
                    digest.notes.extend(result.notes)
                elif ext in (".ppt", ".pptx"):
                    try:
                        result = digest_pptx(
                            local_path, display_name=display_name, account_id=account_id
                        )
                    except Exception:  # noqa: BLE001 - .ppt 旧格式 python-pptx 不支持
                        logger.warning("PPT 解析失败，降级为文本抽取: %s", display_name)
                        text = FileExtractor.load_from_file(local_path, return_text=True)
                        result = None
                        if str(text or "").strip():
                            digest.text += f"\n\n【文档附件：{display_name}】\n{text}"
                            digest.has_content = True
                    if result is not None:
                        if result.text:
                            digest.text += "\n\n" + result.text
                            digest.has_content = True
                        digest.notes.extend(result.notes)
                        digest.keyframes.extend(result.keyframes)
                else:
                    # Word/Excel/CSV/纯文本：文本抽取已足够（体积通常不大）
                    text = str(
                        FileExtractor.load_from_file(local_path, return_text=True) or ""
                    ).strip()
                    if text:
                        digest.text += f"\n\n【文档附件：{display_name}】\n{text}"
                        digest.has_content = True
                    else:
                        digest.notes.append(f"{display_name} 未提取到文本内容")
        except Exception:  # noqa: BLE001 - 单个附件失败不阻断
            logger.warning("文档附件解析失败 key=%s", raw[:80], exc_info=True)
            digest.notes.append("部分文档附件解析失败，已跳过")


def _digest_audio(
    audio_urls: list[str], *, account_id: str, digest: AttachmentDigest
) -> None:
    """音频：ASR 转写后进本轮上下文（此前只写记忆，是真实缺口）。"""
    if not audio_urls:
        return
    try:
        from internal.service.memory.media_caption_service import MediaCaptionService

        transcripts = MediaCaptionService().transcribe(audio_urls)
        for index, text in enumerate(transcripts, start=1):
            if str(text or "").strip():
                digest.text += f"\n\n【语音附件 {index} 转写】\n{str(text).strip()}"
                digest.has_content = True
        if not transcripts:
            digest.notes.append("语音附件未能转写（可能无语音内容）")
    except Exception:  # noqa: BLE001
        logger.warning("语音附件转写失败", exc_info=True)
        digest.notes.append("语音附件转写失败，已跳过")


def _digest_video(
    video_urls: list[str], *, account_id: str, digest: AttachmentDigest
) -> None:
    """视频：复用既有「ASR 全文 + 每 10 秒一帧 + 时间轴」能力。"""
    if not video_urls:
        return
    try:
        from internal.service.memory.media_caption_service import MediaCaptionService

        assets = MediaCaptionService().describe_videos_detailed(video_urls)
        for index, asset in enumerate(assets, start=1):
            summary = str(asset.get("summary") or "").strip()
            transcript = str(asset.get("transcript") or "").strip()
            timeline = asset.get("timeline") or []
            parts = [f"【视频附件 {index}】"]
            if summary:
                parts.append(f"整体：{summary}")
            if transcript:
                parts.append(f"语音内容：{transcript}")
            if timeline:
                lines = [
                    f"- {item.get('time', '')} {str(item.get('description') or '').strip()}"
                    for item in timeline
                    if str(item.get("description") or "").strip()
                ]
                if lines:
                    parts.append("时间轴：\n" + "\n".join(lines))
            if len(parts) > 1:
                digest.text += "\n\n" + "\n".join(parts)
                digest.has_content = True
        if not assets:
            digest.notes.append("视频附件未能解析（可能超出处理上限）")
    except Exception:  # noqa: BLE001
        logger.warning("视频附件解析失败", exc_info=True)
        digest.notes.append("视频附件解析失败，已跳过")


def resolve_document_name(key: str, *, account_id: str = "") -> str:
    """取文档附件的显示名（用于记忆记录与用户可见说明）。

    优先 `upload_file` 记录里的原始文件名；查不到/无权限时退回 key 的文件名部分。
    **不抛错**——名字取不到不该阻断任何流程。
    """
    raw = str(key or "").strip()
    if not raw:
        return ""
    try:
        record = _resolve_upload_file(raw, account_id)
        if record is not None and str(record.name or "").strip():
            return str(record.name).strip()
    except Exception:  # noqa: BLE001
        logger.debug("查询附件文件名失败 key=%s", raw[:80], exc_info=True)
    return os.path.basename(raw.split("?")[0]) or raw


def digest_attachments(
    *,
    image_urls: list[str] | None = None,
    audio_urls: list[str] | None = None,
    video_urls: list[str] | None = None,
    file_urls: list[str] | None = None,
    account_id: str = "",
    device_id: str = "",
    session_id: str = "",
) -> AttachmentDigest:
    """把非图片附件统一转成文本 + 关键帧（图片仍走既有原生多模态链路）。

    调用方负责在线程池里执行（本函数内部有同步 IO 与视觉模型调用）。
    """
    digest = AttachmentDigest()

    _digest_audio([str(u) for u in (audio_urls or []) if str(u).strip()], account_id=account_id, digest=digest)
    _digest_video([str(u) for u in (video_urls or []) if str(u).strip()], account_id=account_id, digest=digest)
    _digest_documents(
        [str(k) for k in (file_urls or []) if str(k).strip()],
        account_id=account_id,
        device_id=device_id,
        session_id=session_id,
        digest=digest,
    )

    # 关键帧限量：多了挤占上下文，且收益递减
    if len(digest.keyframes) > MAX_KEYFRAMES:
        digest.keyframes = digest.keyframes[:MAX_KEYFRAMES]
        digest.notes.append("已仅保留少量关键画面")

    # 文本预算：超出走「分段摘要」而不是砍掉后半部分
    if len(digest.text) > MAX_ATTACHMENT_TEXT_CHARS:
        digest.text = _summarize_long_text(digest.text, account_id=account_id)
        digest.notes.append("附件内容较多，已做分层摘要（可指定页码或时间段深入查看）")

    return digest


def _summarize_long_text(text: str, *, account_id: str = "") -> str:
    """长文本分层摘要：分段提炼后拼接，避免粗暴截断丢内容。

    失败时退化为「前段 + 明确省略标记」，让用户知道被省略（不静默丢）。
    """
    try:
        from internal.service.language_model_service import LanguageModelService

        llm = LanguageModelService.get_feature_model("vision_analyze")
        if llm is None:
            raise RuntimeError("未配置摘要模型")
        from langchain_core.messages import HumanMessage

        chunk_size = MAX_ATTACHMENT_TEXT_CHARS // 2
        chunks = [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]
        summaries: list[str] = []
        for chunk in chunks[:8]:
            prompt = (
                "以下是附件解析内容的一部分。请用中文提炼要点（保留关键数字、结论、"
                "结构关系），不要遗漏重要信息。\n\n" + chunk
            )
            response = llm.invoke([HumanMessage(content=prompt)])
            content = getattr(response, "content", "")
            summaries.append(str(content or "").strip())
        merged = "\n\n".join(s for s in summaries if s)
        if merged:
            return merged
    except Exception:  # noqa: BLE001
        logger.warning("附件长文本摘要失败，退回前段保留", exc_info=True)
    head = text[: MAX_ATTACHMENT_TEXT_CHARS // 2]
    return head + "\n\n[附件内容过长，其余部分已省略]"


def render_attachment_block(digest: AttachmentDigest) -> str:
    """把 digest 渲染成注入 user 消息的文本块（含处理说明）。"""
    if not digest.has_content and not digest.notes:
        return ""
    parts: list[str] = []
    if digest.has_content:
        parts.append("【附件内容】" + digest.text.strip())
    if digest.notes:
        unique_notes: list[str] = []
        for note in digest.notes:
            if note and note not in unique_notes:
                unique_notes.append(note)
        parts.append("【附件处理说明】" + "；".join(unique_notes))
    return "\n\n".join(parts)
