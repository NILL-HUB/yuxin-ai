"""上传入口统一策略：文件名归一、扩展名白名单、按账号解析单文件上限。

直传（文件中心/知识库普通上传）与分片上传共用同一套餐权益
`StorageQuotaService.resolve_max_file_size_bytes`；直传另外受存储层
`MAX_DIRECT_UPLOAD_BYTES` 单请求上限约束。CosService / LocalStorageService /
FileCenterService / KnowledgeBaseService / ChunkedUploadService 都必须走这里。
"""
import os
import re
import unicodedata

from injector import inject

from internal.entity.upload_file_entity import (
    ALLOWED_IMAGE_EXTENSION,
    MAX_DIRECT_UPLOAD_BYTES,
    allowed_extensions_for_base_type,
)
from internal.exception import ValidateErrorException
from internal.service.storage_quota_service import StorageQuotaService
from dataclasses import dataclass


def normalize_upload_filename(filename, *, max_len: int = 255) -> str:
    """统一上传文件名：去路径、控制字符、首尾点与空格，超长保留扩展名截断。"""
    raw = unicodedata.normalize("NFKC", str(filename or "").strip())
    raw = raw.replace("\\", "/").split("/")[-1]
    raw = re.sub(r"[\x00-\x1f\x7f]", "", raw).strip().strip(". ")
    if not raw:
        return "未命名"
    if len(raw) <= max_len:
        return raw
    dot = raw.rfind(".")
    if 0 < dot and len(raw) - dot <= 16:
        stem, extension = raw[:dot], raw[dot:]
    else:
        stem, extension = raw, ""
    keep = max(1, max_len - len(extension))
    return (stem[:keep] + extension)[:max_len]


def measure_upload_stream(file) -> int | None:
    """尽力取上传流字节数：优先正数 content_length，否则 seek 到末尾再复位。"""
    content_length = getattr(file, "content_length", None)
    if isinstance(content_length, int) and content_length > 0:
        return content_length
    stream = getattr(file, "stream", None)
    if stream is None:
        return content_length if isinstance(content_length, int) else None
    try:
        position = stream.tell()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(position)
        return int(size)
    except (AttributeError, OSError, ValueError):
        return content_length if isinstance(content_length, int) else None


def check_extension_allowed(
    filename: str,
    *,
    base_type: str = "mixed",
    only_image: bool = False,
) -> tuple[bool, str, str]:
    """按板块类型统一校验扩展名：返回 (是否允许, 扩展名, 不允许原因)。"""
    extension = str(filename or "").rsplit(".", 1)[-1].lower() if "." in str(filename or "") else ""
    allowed = allowed_extensions_for_base_type(base_type)
    if extension not in allowed:
        return False, extension, f"该.{extension}扩展的文件不允许上传"
    if only_image and extension not in ALLOWED_IMAGE_EXTENSION:
        return False, extension, f"该.{extension}扩展的文件不支持上传，请上传正确的图片"
    return True, extension, ""


@inject
@dataclass
class UploadPolicyService:
    """上传入口统一策略（文件名/类型/大小上限）。"""

    storage_quota_service: StorageQuotaService

    def resolve_account_file_limit(self, account_id) -> int:
        return int(self.storage_quota_service.resolve_max_file_size_bytes(account_id))

    def resolve_direct_upload_limit(self, account_id) -> int:
        return min(self.resolve_account_file_limit(account_id), MAX_DIRECT_UPLOAD_BYTES)

    def validate_direct_upload(self, file, account_id) -> tuple[str, int | None]:
        filename = normalize_upload_filename(getattr(file, "filename", "") or "")
        size = measure_upload_stream(file)
        if size == 0:
            raise ValidateErrorException(
                "上传文件内容为空，请选择有内容的文件后再上传",
                {"file": ["文件内容为空"]},
            )
        limit = self.resolve_direct_upload_limit(account_id)
        if size is not None and size > limit:
            limit_mb = max(1, limit // (1024 * 1024))
            raise ValidateErrorException(
                f"单个文件不能超过 {limit_mb}MB，请升级套餐或使用分片上传",
                {"file": [f"当前上限 {limit} 字节"]},
            )
        return filename, size
