import logging
import hashlib
import mimetypes
import os
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from injector import inject
from qcloud_cos import CosS3Client, CosConfig
from werkzeug.datastructures import FileStorage

from internal.entity.upload_file_entity import (
    ALLOWED_IMAGE_EXTENSION,
    allowed_extensions_for_base_type,
)
from internal.exception import FailException, ValidateErrorException
from internal.lib.helper import utc_now_naive
from internal.model import UploadFile, Account
from .upload_file_service import UploadFileService

# 用户上传的统一硬上限：与 nginx client_max_body_size 15M 对齐
# （docker/nginx/nginx.conf）。代码层必须自己拦截：直连 API 端口时 nginx
# 不参与，且超过 nginx 上限的请求会先被 nginx 用 HTML 413 截断——这是
# 代码层无法越过的部署边界（见报告「遗留/风险」）。
# 单文件直传上限（2026-11-22 从 15MB 提到 200MB）：视频素材 1080p/30s 常见
# 30–90MB，15MB 硬顶让「上传素材」这个核心动作对视频场景不可用（实测 413）。
# 超过该值的超大文件走 chunked_upload_service 的分片通道，不受此限制。
MAX_UPLOAD_FILE_BYTES = 200 * 1024 * 1024
UPLOAD_SIZE_LIMIT_MB = MAX_UPLOAD_FILE_BYTES // (1024 * 1024)

# 预签名失败告警只打一次，避免列表页批量生成 URL 时刷屏
_presign_fallback_warned = False

# 第三方拉取服务（小狐狸口型驱动）不接受带签名的预签名 URL：其创建任务时
# 会返回 errno=1「创建任务失败」。临时公开副本统一放在该前缀下，调用方用完即删。
_PUBLIC_TEMP_PREFIX = "tmp-public/"


def read_upload_file_content(file) -> bytes:
    """读取用户上传流并执行统一校验（非空 + 大小上限），返回字节内容。

    **单一权威入口**：CosService / LocalStorageService 的用户上传都必须走这里，
    禁止在各自实现里再写一套「空文件 / 大小」判断。多读 1 字节即可判断超限，
    不把超大文件完整读进内存。
    """
    content = file.stream.read(MAX_UPLOAD_FILE_BYTES + 1)
    if not content:
        raise ValidateErrorException("不能上传空文件")
    if len(content) > MAX_UPLOAD_FILE_BYTES:
        raise ValidateErrorException(f"文件大小不能超过 {UPLOAD_SIZE_LIMIT_MB}MB")
    return content


def _warn_presign_fallback_once(key: str) -> None:
    """预签名失败时回退匿名 URL，但只告警一次（含堆栈，便于定位凭证问题）。"""
    global _presign_fallback_warned
    if _presign_fallback_warned:
        return
    _presign_fallback_warned = True
    logging.warning(
        "COS 预签名失败，回退匿名 URL（请检查 COS 凭证，并把 bucket ACL 设为私有读）key=%s",
        key,
        exc_info=True,
    )


def _load_storage_config_service():
    """惰性获取 StorageConfigService，避免循环导入与初始化顺序问题。"""
    from app.http.module import injector
    from internal.service.storage.storage_config_service import StorageConfigService

    return injector.get(StorageConfigService)


def _load_cos_configs() -> dict:
    """读取 admin 存储配置表中 cos 的配置（bucket/region/domain 等）。

    优先 ``storage_config`` 表（admin 端 /admin/storage 可编辑，写入时已按
    ``_ALLOWED_CONFIG_KEYS`` 白名单剔除密钥类字段），未配置时返回空 dict，
    调用方降级到环境变量。密钥（SecretId/SecretKey）不入库，仍读环境变量。
    """
    try:
        config = _load_storage_config_service().get_config("cos")
        if config is not None and getattr(config, "configs", None):
            return dict(config.configs or {})
    except Exception:
        pass
    return {}


def _load_active_backend() -> str:
    """读取 admin 激活的存储后端（storage_config.is_active 唯一）。

    与 ``StorageConfigService.get_active_backend()`` 语义一致：优先激活记录，
    未配置时降级到 ``STORAGE_BACKEND`` 环境变量。运行时以后端分发一律走这里，
    避免绕过 admin 存储配置直接读环境变量。
    """
    try:
        return _load_storage_config_service().get_active_backend()
    except Exception:
        return (os.getenv("STORAGE_BACKEND") or "cos").strip().lower()


@inject
@dataclass
class CosService:
    """腾讯云cos对象存储服务"""
    upload_file_service: UploadFileService

    @staticmethod
    def _build_object_key(filename: str, folder: str = "") -> str:
        """生成对象存储 key。"""
        extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        random_filename = str(uuid.uuid4()) + (f".{extension}" if extension else "")
        now = utc_now_naive()
        prefix = f"{now.year}/{now.month:02d}/{now.day:02d}"
        normalized_folder = folder.strip("/")
        if normalized_folder:
            return f"{prefix}/{normalized_folder}/{random_filename}"
        return f"{prefix}/{random_filename}"

    @classmethod
    def publish_release_asset(cls, *, key: str, content: bytes) -> str:
        """把发布产物写到**固定 key**（覆盖式），返回可长期分发的匿名直链。

        为什么不用 upload_file：它按 `年/月/日/uuid.ext` 生成随机 key，每次
        发布会换地址，下载页/App 更新渠道必须能指向稳定地址（2026-11-29）。
        对象同时置为 public-read：安装包要允许匿名下载。
        """
        normalized = str(key or "").strip().lstrip("/")
        if not normalized:
            raise FailException("发布产物 key 不能为空")
        client = cls._get_client()
        bucket = cls._get_bucket()
        # 注意：_upload_with_retry 不接受 content_type，MIME 由扩展名推断
        cls._upload_with_retry(client, bucket, content, normalized)
        try:
            client.put_object_acl(Bucket=bucket, Key=normalized, ACL="public-read")
        except Exception:
            logging.warning("发布产物置公开读失败（可能桶 ACL 已允许）key=%s", normalized)
        return cls.build_anonymous_url(normalized)

    def upload_file(self, file: FileStorage, only_image: bool, account: Account) -> UploadFile:
        """上传文件到腾讯云cos对象存储，上传后返回文件的信息"""
        # 1.提取文件扩展名并检测是否可以上传
        filename = file.filename
        extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        extension_lower = extension.lower()
        # 安装包（apk/exe/dmg…）单列放行：它们不并入 mixed（避免用户把安装包
        # 当知识库素材上传），但管理员上传 App 安装包必须能过。
        from internal.entity.upload_file_entity import ALLOWED_PACKAGE_EXTENSION

        allowed_extensions = allowed_extensions_for_base_type("mixed")
        if extension_lower in ALLOWED_PACKAGE_EXTENSION:
            allowed_extensions = list(allowed_extensions) + list(ALLOWED_PACKAGE_EXTENSION)
        if extension_lower not in allowed_extensions:
            raise FailException(f"该.{extension}扩展的文件不允许上传")
        elif only_image and extension_lower not in ALLOWED_IMAGE_EXTENSION:
            raise FailException(f"该.{extension}扩展的文件不支持上传，请上传正确的图片")

        # 3.生成一个随机的名字
        upload_filename = self._build_object_key(filename)

        # 4.流式读取上传的数据并将其上传到cos中（非空 + 15MB 统一上限）
        file_content = read_upload_file_content(file)
        bucket = None
        try:
            # 2.获取客户端+存储桶名字
            client = self._get_client()
            bucket = self._get_bucket()

            # 5.将数据上传到cos存储桶中
            self._upload_with_retry(client, bucket, file_content, upload_filename)
            stored_key = upload_filename
        except Exception:
            logging.exception(
                "COS upload failed: bucket=%s key=%s account_id=%s",
                bucket,
                upload_filename,
                getattr(account, "id", None),
            )
            raise FailException("上传文件失败，请稍后重试")

        # 6.创建upload_file记录
        return self.upload_file_service.create_upload_file(
            account_id=account.id if account is not None else None,
            name=filename,
            key=stored_key,
            size=len(file_content),
            extension=extension_lower,
            mime_type=file.mimetype,
            hash=hashlib.sha3_256(file_content).hexdigest(),
            storage_backend="cos",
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
        """上传内存中的字节内容，用于持久化沙箱产物。"""
        upload_filename = self._build_object_key(filename, folder=folder)
        resolved_mime_type = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
        bucket = None
        try:
            client = self._get_client()
            bucket = self._get_bucket()
            self._upload_with_retry(client, bucket, content, upload_filename)
            stored_key = upload_filename
        except Exception:
            logging.exception(
                "COS bytes upload failed: bucket=%s key=%s account_id=%s",
                bucket,
                upload_filename,
                account_id,
            )
            raise FailException("上传产物文件失败，请稍后重试")

        extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        return self.upload_file_service.create_upload_file(
            account_id=account_id,
            name=filename,
            key=stored_key,
            size=len(content),
            extension=extension,
            mime_type=resolved_mime_type,
            hash=hashlib.sha3_256(content).hexdigest(),
            storage_backend="cos",
        )

    @staticmethod
    def _is_object_already_exists_error(error: Exception) -> bool:
        """检测异常是否属于对象已存在，作为幂等上传成功处理。"""
        error_message = str(error).lower()
        idempotent_keywords = (
            "already exists",
            "alreadyexists",
            "objectalreadyexists",
            "filealreadyexists",
            "file exist",
            "key already exists",
        )
        return any(keyword in error_message for keyword in idempotent_keywords)

    @classmethod
    def _upload_with_retry(
            cls,
            client: CosS3Client,
            bucket: str,
            file_content: bytes,
            upload_filename: str,
            max_attempts: int | None = None,
    ) -> None:
        """上传文件并在失败时重试，遇到对象已存在视为幂等成功。"""
        if max_attempts is None:
            max_attempts = cls._get_upload_max_attempts()

        for attempt in range(1, max_attempts + 1):
            try:
                client.put_object(bucket, file_content, upload_filename)
                return
            except Exception as e:
                if cls._is_object_already_exists_error(e):
                    return

                if attempt == max_attempts:
                    raise

                logging.warning(
                    "COS upload attempt failed: attempt=%s/%s bucket=%s key=%s error=%s",
                    attempt,
                    max_attempts,
                    bucket,
                    upload_filename,
                    e,
                )

                # 轻量线性退避，降低瞬时网络抖动导致的失败概率。
                time.sleep(0.1 * attempt)

    @classmethod
    def upload_bytes_without_record(
        cls,
        *,
        filename: str,
        content: bytes,
        folder: str = "generated-images",
    ) -> str:
        """上传内存字节到 COS，但不创建 UploadFile 记录。

        根据当前激活的存储后端分发到对应实现（来源：admin ``storage_config``
        激活记录，未配置时降级 ``STORAGE_BACKEND`` 环境变量）：
        - ``local``: 本地文件存储
        - ``oss``:   阿里云 OSS
        - ``cos``:   腾讯云 COS（默认）
        """
        backend = _load_active_backend()
        if backend == "local":
            from internal.service.storage.local_storage_service import LocalStorageService
            return LocalStorageService.upload_bytes_without_record(
                filename=filename, content=content, folder=folder
            )
        if backend == "oss":
            from internal.service.storage.aliyun_oss_service import AliyunOSSService
            return AliyunOSSService.upload_bytes_without_record(
                filename=filename, content=content, folder=folder
            )

        # 默认走 COS
        upload_filename = cls._build_object_key(filename, folder=folder)
        bucket = None
        try:
            client = cls._get_client()
            bucket = cls._get_bucket()
            cls._upload_with_retry(client, bucket, content, upload_filename)
            stored_key = upload_filename
        except Exception:
            logging.exception(
                "COS bytes upload without record failed: bucket=%s key=%s",
                bucket,
                upload_filename,
            )
            raise FailException("上传产物文件失败，请稍后重试")
        return cls.get_file_url(stored_key)

    def download_file(self, key: str, target_file_path: str):
        """下载cos云端的文件到本地的指定路径"""
        if str(key or "").startswith("local/"):
            raise FailException("本地文件存储已禁用，请重新上传")

        client = self._get_client()
        bucket = self._get_bucket()

        client.download_file(bucket, key, target_file_path)

    def upload_local_file(
        self, *, source_path: str, target_key: str, mime_type: str | None = None
    ) -> str:
        """把本地磁盘文件**流式**上传到 COS（保持 target_key 不变）。

        用 SDK 的 ``upload_file`` 多分片上传：文件不读进内存，适合 GB 级视频素材。
        """
        client = self._get_client()
        bucket = self._get_bucket()
        try:
            client.upload_file(
                Bucket=bucket,
                Key=target_key,
                LocalFilePath=source_path,
                PartSize=1,
                MAXThread=5,
                EnableMD5=False,
            )
        except Exception:
            logging.exception(
                "COS local-file upload failed: bucket=%s key=%s source=%s",
                bucket,
                target_key,
                source_path,
            )
            raise FailException("上传文件失败，请稍后重试")
        return target_key

    def copy_object(self, source_key: str, target_key: str) -> int:
        """服务端复制同桶对象，返回目标字节数。"""
        client = self._get_client()
        bucket = self._get_bucket()
        region = _load_cos_configs().get("region") or os.getenv("COS_REGION")
        client.copy_object(
            Bucket=bucket,
            Key=target_key,
            CopySource={"Bucket": bucket, "Key": source_key, "Region": region},
        )
        head = client.head_object(bucket, target_key)
        return int(head.get("Content-Length", 0) or 0)

    def delete_object(self, key: str) -> bool:
        """删除 COS 对象（幂等）；对象不存在返回 False。"""
        client = self._get_client()
        bucket = self._get_bucket()
        try:
            client.delete_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            logging.warning("删除 COS 对象失败 key=%s", key, exc_info=True)
            return False

    @staticmethod
    def _build_download_filename(filename: str) -> str:
        """构建用于 Content-Disposition 的安全文件名。"""
        normalized = (filename or "").strip()
        if not normalized:
            return "download"

        ascii_fallback = unicodedata.normalize("NFKD", normalized).encode("ascii", "ignore").decode("ascii")
        ascii_fallback = ascii_fallback.replace("\\", "_").replace("\"", "_").strip(" .")
        fallback_base, fallback_extension = os.path.splitext(ascii_fallback)
        if ascii_fallback and any(char.isalpha() for char in fallback_base):
            return ascii_fallback

        normalized_base, normalized_extension = os.path.splitext(normalized)
        extension = fallback_extension or normalized_extension
        return f"download{extension}" if extension else "download"

    @classmethod
    def get_file_url(cls, key: str, download_name: str | None = None) -> str:
        """根据 COS key 获取文件 URL。

        根据当前激活的存储后端分发到对应实现（来源：admin ``storage_config``
        激活记录，未配置时降级 ``STORAGE_BACKEND`` 环境变量）：
        - ``local``: 本地文件存储（``/storage/local/{key}``）
        - ``oss``:   阿里云 OSS
        - ``cos``:   腾讯云 COS（默认）

        默认返回**短时预签名 URL**（``COS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS``，
        默认 3600 秒），避免 bucket 公开读时裸 URL 永久可访问。显式设为 0 可关闭。
        预签名失败（凭证缺失/非法）时回退匿名 URL 并告警一次——此时是否仍可匿名
        读取取决于 bucket ACL，**必须**把 bucket 设为私有读才算真正收口。
        """
        backend = _load_active_backend()
        if backend == "local":
            from internal.service.storage.local_storage_service import LocalStorageService
            return LocalStorageService.get_file_url(key, download_name)
        if backend == "oss":
            from internal.service.storage.aliyun_oss_service import AliyunOSSService
            return AliyunOSSService.get_file_url(key, download_name)

        # 默认走 COS
        if str(key or "").startswith("local/"):
            raise FailException("本地文件存储已禁用，请重新上传")

        url = cls.build_anonymous_url(key)

        # 默认 24 小时（2026-11-30 用户决定）：原默认 3600s 太短——
        # 用户在会话里点开文件正常，但「手动复制链接、1 小时后再点」会撞上
        # `AccessDenied` 原始 XML 错误页（实测 P2-9）。
        # 安全性权衡：链接泄漏窗口从 1 小时延长到 24 小时；但正常读路径有
        # `asset_url_resolver` 每次返回消息时重签，本就长期有效——这里的
        # 24h 只是让「被复制出去的裸链接」不至于立刻失效。
        # 需要更短窗口的部署用 env 覆盖即可（minimum=0 = 完全关闭预签名，走匿名 URL）。
        presigned_expires = cls._get_int_env(
            "COS_PRESIGNED_DOWNLOAD_URL_EXPIRE_SECONDS",
            86400,
            minimum=0,
        )
        if presigned_expires <= 0:
            return url

        params: dict = {}
        if download_name:
            fallback_name = cls._build_download_filename(download_name)
            utf8_name = quote(download_name, safe="")
            params["response-content-disposition"] = (
                f"attachment; filename=\"{fallback_name}\"; "
                f"filename*=UTF-8''{utf8_name}"
            )
        try:
            return cls._get_client().get_presigned_download_url(
                Bucket=cls._get_bucket(),
                Key=key,
                Expired=presigned_expires,
                Params=params,
            )
        except Exception:
            _warn_presign_fallback_once(key)
            return url

    @classmethod
    def _resolve_cos_domain(cls, configs: dict | None = None) -> str:
        """解析 COS 公网域名：admin 存储配置优先 → 环境变量 → 按 bucket/region 拼装。"""
        configs = _load_cos_configs() if configs is None else configs
        cos_domain = configs.get("domain") or os.getenv("COS_DOMAIN")
        if cos_domain:
            return str(cos_domain).rstrip("/")
        bucket = configs.get("bucket") or os.getenv("COS_BUCKET")
        scheme = configs.get("scheme") or os.getenv("COS_SCHEME", "https")
        region = configs.get("region") or os.getenv("COS_REGION")
        return f"{scheme}://{bucket}.cos.{region}.myqcloud.com"

    @classmethod
    def build_anonymous_url(cls, key: str) -> str:
        """构造无签名对象直链（是否可匿名读取取决于对象 / 桶 ACL）。"""
        return f"{cls._resolve_cos_domain()}/{str(key or '').lstrip('/')}"

    @classmethod
    def create_public_temp_copy(cls, key: str) -> tuple[str, str]:
        """把私有对象复制成「临时公有读副本」，返回 `(匿名直链, 临时 key)`。

        第三方拉取服务（小狐狸口型驱动）不接受带 query 的预签名 URL：实测预签名
        直链会让 `POST /api/v1/lipsync` 返回 errno=1「创建任务失败」，无签名直链
        可正常建任务（2026-11-13）。副本按对象级 ACL 置为 public-read，调用方
        **必须**在使用结束后调用 `delete_public_temp_copy` 把公开窗口压到最短。
        """
        if _load_active_backend() != "cos":
            raise FailException("小狐狸通道需要 COS 临时公开直链，请改用百炼通道")
        source_key = str(key or "").strip().lstrip("/")
        if not source_key:
            raise FailException("素材对象 key 为空，无法生成小狐狸可访问直链")

        temp_key = f"{_PUBLIC_TEMP_PREFIX}{uuid.uuid4().hex}{Path(source_key).suffix.lower()}"
        client = cls._get_client()
        bucket = cls._get_bucket()
        region = _load_cos_configs().get("region") or os.getenv("COS_REGION")
        client.copy_object(
            Bucket=bucket,
            Key=temp_key,
            CopySource={"Bucket": bucket, "Key": source_key, "Region": region},
        )
        try:
            client.put_object_acl(Bucket=bucket, Key=temp_key, ACL="public-read")
        except Exception:
            # 副本已创建但未公开：立即清理，避免留下无用对象。
            cls.delete_public_temp_copy(temp_key)
            raise
        return cls.build_anonymous_url(temp_key), temp_key

    @classmethod
    def delete_public_temp_copy(cls, temp_key: str) -> bool:
        """删除临时公开副本（幂等）；删除即撤销匿名访问。"""
        key = str(temp_key or "").strip()
        if not key:
            return False
        try:
            cls._get_client().delete_object(Bucket=cls._get_bucket(), Key=key)
            return True
        except Exception:
            logging.warning("删除临时公开素材失败 key=%s", key, exc_info=True)
            return False

    @classmethod
    def _get_client(cls) -> CosS3Client:
        """获取腾讯云cos对象存储客户端"""
        configs = _load_cos_configs()
        timeout_seconds = cls._get_timeout_seconds()
        sdk_retry = cls._get_sdk_retry()
        conf = CosConfig(
            Region=configs.get("region") or os.getenv("COS_REGION"),
            SecretId=os.getenv("COS_SECRET_ID"),
            SecretKey=os.getenv("COS_SECRET_KEY"),
            Token=None,
            Scheme=configs.get("scheme") or os.getenv("COS_SCHEME", "https"),
            Timeout=timeout_seconds,
            AutoSwitchDomainOnRetry=cls._to_bool(
                configs.get("auto_switch_domain_on_retry"),
                cls._get_bool_env("COS_AUTO_SWITCH_DOMAIN_ON_RETRY", True),
            ),
            EnableOldDomain=cls._get_bool_env("COS_ENABLE_OLD_DOMAIN", True),
            EnableInternalDomain=cls._to_bool(
                configs.get("enable_internal_domain"),
                cls._get_bool_env("COS_ENABLE_INTERNAL_DOMAIN", False),
            ),
        )
        return CosS3Client(conf, retry=sdk_retry)

    @classmethod
    def _get_bucket(cls) -> str:
        """获取存储桶的名字（admin 配置优先，环境变量兜底）"""
        return _load_cos_configs().get("bucket") or os.getenv("COS_BUCKET")

    @classmethod
    def _get_upload_max_attempts(cls) -> int:
        """获取业务层上传最大重试次数。"""
        return cls._get_int_env("COS_UPLOAD_MAX_ATTEMPTS", 3, minimum=1)

    @classmethod
    def _get_timeout_seconds(cls) -> int:
        """获取 COS 请求超时时间。"""
        return cls._get_int_env("COS_TIMEOUT_SECONDS", 10)

    @classmethod
    def _get_sdk_retry(cls) -> int:
        """获取 COS SDK 自身重试次数。"""
        return cls._get_int_env("COS_SDK_RETRY", 1, minimum=0)

    @staticmethod
    def _to_bool(value, default: bool) -> bool:
        """将配置值（bool 或字符串）解析为布尔，非法值时回退默认值。"""
        if value is None:
            return default
        if isinstance(value, bool):
            return value

        normalized = str(value).strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        return default

    @staticmethod
    def _get_bool_env(key: str, default: bool) -> bool:
        """读取布尔环境变量，非法值时回退默认值。"""
        return CosService._to_bool(os.getenv(key), default)

    @staticmethod
    def _get_int_env(key: str, default: int, minimum: int = 1) -> int:
        """读取整型环境变量，非法值时回退默认值。"""
        value = os.getenv(key)
        if value is None:
            return default

        try:
            return max(minimum, int(value))
        except (TypeError, ValueError):
            return default
