"""本地文件存储后端实现。

依据 ``STORAGE_BACKEND=local`` 启用，将上传文件持久化到容器本地磁盘，
并通过 ``/storage/local/<path:key>`` HTTP 路由对外提供访问。

文件存储路径格式：``{LOCAL_STORAGE_ROOT}/{year}/{month}/{day}/[folder/]{uuid}.{ext}``
默认根目录 ``storage/uploads``，通过 docker volume ``./volumes/app/storage:/app/api/storage`` 持久化。
"""

import hashlib
import hmac
import logging
import mimetypes
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from urllib.parse import urlencode

from injector import inject
from werkzeug.datastructures import FileStorage

from internal.entity.upload_file_entity import (
    ALLOWED_IMAGE_EXTENSION,
    allowed_extensions_for_base_type,
)
from internal.exception import FailException
from internal.lib.helper import utc_now_naive
from internal.model import UploadFile
from internal.service.upload_file_service import UploadFileService

# 本地存储访问 URL 前缀（与 router.py 中注册的路由保持一致）
LOCAL_STORAGE_URL_PREFIX = "/storage/local"

# 签名 URL 默认有效期（秒）；可用 LOCAL_STORAGE_URL_EXPIRE_SECONDS 覆盖
DEFAULT_URL_EXPIRE_SECONDS = 3600


def _normalize_storage_key(key: str) -> str:
    """统一 key 表示（生成与校验签名必须使用同一口径）。"""
    return str(key or "").replace("\\", "/").lstrip("/")


def _get_url_signing_secret() -> str:
    """读取本地存储签名密钥。

    ``LOCAL_STORAGE_URL_SECRET`` 优先；未配置时复用 ``JWT_SECRET_KEY``（同为本服务
    私有、跨进程稳定的密钥）。两者都缺失时 fail-closed：宁可报错，也不暴露可猜签名。
    """
    secret = (
        (os.getenv("LOCAL_STORAGE_URL_SECRET") or os.getenv("JWT_SECRET_KEY") or "").strip()
    )
    if not secret:
        raise FailException(
            "本地存储签名密钥未配置（请设置 LOCAL_STORAGE_URL_SECRET 或 JWT_SECRET_KEY）"
        )
    return secret


def _get_url_expire_seconds() -> int:
    """签名 URL 有效期（秒），非法/过小值回退默认。"""
    try:
        value = int(os.getenv("LOCAL_STORAGE_URL_EXPIRE_SECONDS", str(DEFAULT_URL_EXPIRE_SECONDS)))
    except (TypeError, ValueError):
        return DEFAULT_URL_EXPIRE_SECONDS
    return max(60, value)


def _sign_local_storage_key(key: str, expires_at: int) -> str:
    """对「规范化 key + 过期时间戳」做 HMAC-SHA256，返回 hex 签名。"""
    message = f"{key}\n{int(expires_at)}".encode("utf-8")
    return hmac.new(
        _get_url_signing_secret().encode("utf-8"), message, hashlib.sha256
    ).hexdigest()


def verify_local_storage_url(key: str, *, exp, sig) -> tuple[bool, str]:
    """校验本地存储签名 URL；返回 ``(是否通过, 失败原因)``。"""
    normalized_key = _normalize_storage_key(key)
    try:
        expires_at = int(str(exp))
    except (TypeError, ValueError):
        return False, "签名参数无效"
    if expires_at < int(time.time()):
        return False, "签名已过期"
    sig_text = str(sig or "").strip()
    if not sig_text:
        return False, "签名缺失"
    # 先校验格式：compare_digest 对非 ASCII str 会抛 TypeError，不能让它变成 500
    if len(sig_text) != 64 or any(ch not in "0123456789abcdef" for ch in sig_text.lower()):
        return False, "签名无效"
    expected = _sign_local_storage_key(normalized_key, expires_at)
    if not hmac.compare_digest(expected, sig_text.lower()):
        return False, "签名无效"
    return True, ""


# 默认本地存储根目录（相对于容器工作目录 /app/api）
DEFAULT_LOCAL_STORAGE_ROOT = "storage/uploads"


def _load_storage_config_service():
    """惰性获取 StorageConfigService，避免循环导入与初始化顺序问题。"""
    from app.http.module import injector
    from internal.service.storage.storage_config_service import StorageConfigService

    return injector.get(StorageConfigService)


def _load_local_configs() -> dict:
    """读取 admin 存储配置表中 local 的配置（root/base_url）。

    优先 ``storage_config`` 表（admin 端 /admin/storage 可编辑，写入时已按
    ``_ALLOWED_CONFIG_KEYS`` 白名单剔除密钥类字段），未配置时返回空 dict，
    调用方降级到环境变量。
    """
    try:
        config = _load_storage_config_service().get_config("local")
        if config is not None and getattr(config, "configs", None):
            return dict(config.configs or {})
    except Exception:
        pass
    return {}


def _get_local_storage_root() -> str:
    """读取本地存储根目录。

    优先 admin 存储配置（storage_config["local"].root），未配置时降级到
    ``LOCAL_STORAGE_ROOT`` 环境变量，最后使用默认值。
    """
    root = _load_local_configs().get("root") or os.getenv("LOCAL_STORAGE_ROOT")
    return (root or DEFAULT_LOCAL_STORAGE_ROOT).strip() or DEFAULT_LOCAL_STORAGE_ROOT


# 分片暂存根目录（相对于容器工作目录）
DEFAULT_CHUNK_UPLOAD_ROOT = "storage/chunks"


def _get_chunk_upload_root(override: str | None = None) -> str:
    """读取分片暂存根目录，未配置时使用默认值。

    分片暂存目录属于内部实现细节，不进 admin 存储配置白名单，仍走环境变量。
    """
    if override:
        return override.strip() or DEFAULT_CHUNK_UPLOAD_ROOT
    return (os.getenv("CHUNK_UPLOAD_ROOT") or DEFAULT_CHUNK_UPLOAD_ROOT).strip() or DEFAULT_CHUNK_UPLOAD_ROOT


def _get_local_storage_base_url() -> str:
    """读取本地存储访问基础 URL。

    优先 admin 存储配置（storage_config["local"].base_url），未配置时降级到
    ``LOCAL_STORAGE_BASE_URL`` 环境变量，默认为空（使用相对路径）。
    """
    base_url = _load_local_configs().get("base_url") or os.getenv("LOCAL_STORAGE_BASE_URL")
    return (base_url or "").strip()


def _build_object_key(filename: str, folder: str = "") -> str:
    """生成对象存储 key，格式：{year}/{month}/{day}/[folder/]{uuid}.{ext}"""
    extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
    random_filename = str(uuid.uuid4()) + (f".{extension}" if extension else "")
    now = utc_now_naive()
    prefix = f"{now.year}/{now.month:02d}/{now.day:02d}"
    normalized_folder = folder.strip("/")
    if normalized_folder:
        return f"{prefix}/{normalized_folder}/{random_filename}"
    return f"{prefix}/{random_filename}"


def _ensure_parent_dir(file_path: str) -> None:
    """确保文件父目录存在。"""
    parent = os.path.dirname(file_path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def _safe_join(root: str, key: str) -> str:
    """安全拼接根目录与 key，防止路径穿越。"""
    normalized_key = key.replace("\\", "/").lstrip("/")
    if ".." in normalized_key.split("/"):
        raise FailException("非法存储路径")
    return os.path.join(root, *normalized_key.split("/"))


@inject
@dataclass
class LocalStorageService:
    """本地文件存储服务。

    通过依赖注入绑定到 ``ObjectStoragePort`` 与 ``CosService``，
    在 ``STORAGE_BACKEND=local`` 时接管所有上传/下载/URL 生成请求。

    类方法 ``upload_bytes_without_record`` / ``get_file_url`` 兼容
    ``CosService`` 中静态分发的调用约定。
    """

    upload_file_service: UploadFileService

    # ------------------------------------------------------------------
    # 文件上传
    # ------------------------------------------------------------------
    def upload_file(self, file: FileStorage, only_image: bool, account) -> UploadFile:
        """上传文件到本地磁盘，并创建 UploadFile 记录。"""
        filename = file.filename or "unnamed"
        extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        extension_lower = extension.lower()

        allowed_extensions = allowed_extensions_for_base_type("mixed")
        if extension_lower not in allowed_extensions:
            raise FailException(f"该.{extension}扩展的文件不允许上传")
        if only_image and extension_lower not in ALLOWED_IMAGE_EXTENSION:
            raise FailException(f"该.{extension}扩展的文件不支持上传，请上传正确的图片")

        upload_filename = _build_object_key(filename)
        # 与 CosService 共用同一校验（非空 + 15MB 上限），禁止本地实现另写一套
        from internal.service.cos_service import read_upload_file_content

        file_content = read_upload_file_content(file)

        try:
            storage_root = _get_local_storage_root()
            file_path = _safe_join(storage_root, upload_filename)
            _ensure_parent_dir(file_path)
            with open(file_path, "wb") as f:
                f.write(file_content)
        except Exception:
            logging.exception(
                "Local storage upload failed: key=%s account_id=%s",
                upload_filename,
                getattr(account, "id", None),
            )
            raise FailException("上传文件失败，请稍后重试")

        return self.upload_file_service.create_upload_file(
            account_id=account.id if account is not None else None,
            name=filename,
            key=upload_filename,
            size=len(file_content),
            extension=extension_lower,
            mime_type=file.mimetype,
            hash=hashlib.sha3_256(file_content).hexdigest(),
            storage_backend="local",
        )

    def upload_bytes(
        self,
        *,
        filename: str,
        content: bytes,
        account_id,
        mime_type: str | None = None,
        folder: str = "artifacts",
    ) -> UploadFile:
        """上传内存字节到本地磁盘，并创建 UploadFile 记录。"""
        upload_filename = _build_object_key(filename, folder=folder)
        resolved_mime_type = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"

        try:
            storage_root = _get_local_storage_root()
            file_path = _safe_join(storage_root, upload_filename)
            _ensure_parent_dir(file_path)
            with open(file_path, "wb") as f:
                f.write(content)
        except Exception:
            logging.exception(
                "Local storage bytes upload failed: key=%s account_id=%s",
                upload_filename,
                account_id,
            )
            raise FailException("上传产物文件失败，请稍后重试")

        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        return self.upload_file_service.create_upload_file(
            account_id=account_id,
            name=filename,
            key=upload_filename,
            size=len(content),
            extension=extension,
            mime_type=resolved_mime_type,
            hash=hashlib.sha3_256(content).hexdigest(),
            storage_backend="local",
        )

    @classmethod
    def upload_bytes_without_record(
        cls,
        *,
        filename: str,
        content: bytes,
        folder: str = "generated-images",
    ) -> str:
        """上传内存字节到本地磁盘，不创建 UploadFile 记录，返回可访问 URL。"""
        upload_filename = _build_object_key(filename, folder=folder)
        try:
            storage_root = _get_local_storage_root()
            file_path = _safe_join(storage_root, upload_filename)
            _ensure_parent_dir(file_path)
            with open(file_path, "wb") as f:
                f.write(content)
        except Exception:
            logging.exception(
                "Local storage bytes upload without record failed: key=%s",
                upload_filename,
            )
            raise FailException("上传产物文件失败，请稍后重试")
        return cls.get_file_url(upload_filename)

    # ------------------------------------------------------------------
    # 分片上传与对象管理
    # ------------------------------------------------------------------
    def _chunk_dir(self, session_id: str) -> str:
        """分片暂存目录（防路径穿越）。"""
        return _safe_join(_get_chunk_upload_root(), session_id)

    def _chunk_path(self, session_id: str, index: int) -> str:
        """单个分片的路径。"""
        return os.path.join(self._chunk_dir(session_id), f"{index:06d}.part")

    def _object_path(self, key: str) -> str:
        """对象在本地存储中的路径。"""
        return _safe_join(_get_local_storage_root(), key)

    def save_chunk(self, session_id: str, index: int, content: bytes) -> int:
        """把分片写入暂存目录，返回字节数（同下标覆盖）。"""
        path = self._chunk_path(session_id, index)
        _ensure_parent_dir(path)
        with open(path, "wb") as fh:
            fh.write(content)
        return len(content)

    def merge_chunks(self, session_id: str, total_chunks: int, target_key: str) -> tuple[int, str]:
        """按序流式合并分片为本地对象，返回 (总字节数, sha3_256)。

        仅用于 local 作为最终后端时的就地合并；跨后端场景请用
        ``merge_chunks_to_file`` 合并到临时文件后再由激活后端落盘。
        """
        return self.merge_chunks_to_file(
            session_id=session_id,
            total_chunks=total_chunks,
            target_path=self._object_path(target_key),
        )

    def merge_chunks_to_file(
        self, *, session_id: str, total_chunks: int, target_path: str
    ) -> tuple[int, str]:
        """按序流式合并分片到任意本地路径，返回 (总字节数, sha3_256)。

        全程分块读写，不把整个文件载入内存；缺任一必需分片时抛 FailException。
        合并中途失败时回收半成品目标文件，避免留下孤儿文件。
        与具体存储后端解耦：分片暂存永远在本地，产物由调用方决定落到哪个后端。
        """
        _ensure_parent_dir(target_path)
        hasher = hashlib.sha3_256()
        total = 0
        try:
            with open(target_path, "wb") as out:
                for index in range(total_chunks):
                    chunk_path = self._chunk_path(session_id, index)
                    if not os.path.isfile(chunk_path):
                        raise FailException(f"分片 {index} 缺失，无法完成合并")
                    with open(chunk_path, "rb") as src:
                        while True:
                            block = src.read(1024 * 1024)
                            if not block:
                                break
                            out.write(block)
                            hasher.update(block)
                            total += len(block)
        except Exception:
            logging.warning("分片合并失败，回收半成品 target=%s", target_path, exc_info=True)
            try:
                if os.path.isfile(target_path):
                    os.remove(target_path)
            except OSError:
                logging.warning("回收半成品失败 target=%s", target_path, exc_info=True)
            raise
        return total, hasher.hexdigest()

    def cleanup_session(self, session_id: str) -> None:
        """删除会话的分片暂存目录（幂等）。"""
        shutil.rmtree(self._chunk_dir(session_id), ignore_errors=True)

    def cleanup_stale_session_dirs(self, is_active) -> list[str]:
        """清理不再活跃的会话分片目录；is_active(session_id) 返回该会话是否仍有效。

        返回被清理的 session_id 列表。
        """
        root = _get_chunk_upload_root()
        if not os.path.isdir(root):
            return []
        cleaned: list[str] = []
        for name in os.listdir(root):
            session_dir = os.path.join(root, name)
            if not os.path.isdir(session_dir):
                continue
            try:
                active = is_active(name)
            except Exception:
                logging.warning("校验分片会话活跃性失败 session_id=%s", name, exc_info=True)
                continue
            if active:
                continue
            shutil.rmtree(session_dir, ignore_errors=True)
            cleaned.append(name)
        return cleaned

    def copy_object(self, source_key: str, target_key: str) -> int:
        """服务端复制对象（秒传用），返回目标字节数。"""
        source_path = self._object_path(source_key)
        if not os.path.isfile(source_path):
            raise FailException("源文件不存在，无法完成秒传")
        target_path = self._object_path(target_key)
        _ensure_parent_dir(target_path)
        shutil.copyfile(source_path, target_path)
        return os.path.getsize(target_path)

    def upload_local_file(
        self, *, source_path: str, target_key: str, mime_type: str | None = None
    ) -> str:
        """把本地磁盘文件落到本地存储的 target_key（保持 key 不变）。

        local 后端的语义是「移动/复制到最终位置」：源文件与目标为同一路径时
        直接返回（分片合并已就地写入的情形），否则同文件系统内原子 move，
        跨文件系统退回 copy+delete，避免把整文件读进内存。
        """
        target_path = self._object_path(target_key)
        _ensure_parent_dir(target_path)
        source_abs = os.path.abspath(source_path)
        target_abs = os.path.abspath(target_path)
        if source_abs == target_abs:
            return target_key
        try:
            os.replace(source_abs, target_abs)
        except OSError:
            shutil.move(source_abs, target_abs)
        return target_key

    def delete_object(self, key: str) -> bool:
        """删除本地对象（幂等）；不存在返回 False。"""
        path = self._object_path(key)
        if not os.path.isfile(path):
            return False
        try:
            os.remove(path)
            return True
        except OSError:
            logging.warning("删除本地对象失败 key=%s", key, exc_info=True)
            return False

    # ------------------------------------------------------------------
    # 文件下载
    # ------------------------------------------------------------------
    def download_file(self, key: str, target_file_path: str) -> None:
        """将本地存储的文件下载（复制）到指定路径。"""
        try:
            storage_root = _get_local_storage_root()
            src_path = _safe_join(storage_root, key)
            _ensure_parent_dir(target_file_path)
            with open(src_path, "rb") as src, open(target_file_path, "wb") as dst:
                dst.write(src.read())
        except FileNotFoundError:
            raise FailException("文件不存在")
        except Exception:
            logging.exception("Local storage download failed: key=%s target=%s", key, target_file_path)
            raise FailException("下载文件失败，请稍后重试")

    # ------------------------------------------------------------------
    # URL 生成
    # ------------------------------------------------------------------
    @classmethod
    def get_file_url(cls, key: str, download_name: str | None = None) -> str:
        """生成本地存储文件的**短时签名**访问 URL。

        - ``LOCAL_STORAGE_BASE_URL`` 配置时：``{base_url}/{key}``
        - 未配置时：相对路径 ``/storage/local/{key}``（由浏览器拼接当前域名）

        URL 必带 ``exp``（unix 秒）与 ``sig``（HMAC-SHA256），由
        ``/storage/local/<key>`` 路由校验；未签名/过期/篡改一律 403。
        ``<img>/<video>`` 直接使用该 URL 即可（签名在 query，不需要额外请求头）。
        """
        base_url = _get_local_storage_base_url()
        safe_key = _normalize_storage_key(key)
        expires_at = int(time.time()) + _get_url_expire_seconds()
        params = {
            "exp": str(expires_at),
            "sig": _sign_local_storage_key(safe_key, expires_at),
        }
        if download_name:
            params["download"] = download_name

        if base_url:
            path = f"{base_url.rstrip('/')}/{safe_key}"
        else:
            path = f"{LOCAL_STORAGE_URL_PREFIX}/{safe_key}"
        return f"{path}?{urlencode(params)}"
