"""冷存储对象仓（ColdObjectStore）。

冷层数据只用于「显式深回忆 / 审计恢复」，访问频率极低，适合放独立对象存储桶
（COS 低频/归档存储类）。配置统一走 admin `/admin/storage` 的 cos configs：

    cold_bucket         独立冷桶名（为空则回退主存储，保持旧行为）
    cold_region         冷桶地域（默认复用 region）
    cold_domain         冷桶访问域名（可选）
    cold_storage_class  存储类：STANDARD_IA（默认）/ ARCHIVE / DEEP_ARCHIVE 等
    cold_prefix         对象前缀（默认 cold-memories/）

密钥不入库，仍读 COS_SECRET_ID / COS_SECRET_KEY 环境变量。
"""

from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


class ColdObjectStore:
    """冷桶读写（COS）。未配置 cold_bucket 时构造失败，由调用方回退主存储。"""

    def __init__(self, configs: dict) -> None:
        self._bucket = str(configs.get("cold_bucket") or "").strip()
        if not self._bucket:
            raise ValueError("cold_bucket 未配置")
        self._region = str(
            configs.get("cold_region")
            or configs.get("region")
            or os.getenv("COS_REGION")
            or ""
        ).strip()
        self._domain = str(configs.get("cold_domain") or "").strip().rstrip("/")
        self._storage_class = str(
            configs.get("cold_storage_class") or "STANDARD_IA"
        ).strip()
        self._prefix = str(
            configs.get("cold_prefix") or "cold-memories/"
        ).strip()
        if self._prefix and not self._prefix.endswith("/"):
            self._prefix += "/"
        self._client = None

    @property
    def prefix(self) -> str:
        return self._prefix

    def put(self, key: str, data: bytes) -> bool:
        client = self._get_client()
        if client is None:
            return False
        try:
            client.put_object(
                Bucket=self._bucket,
                Body=data,
                Key=key,
                StorageClass=self._storage_class,
            )
            return True
        except Exception:
            logger.warning(
                "ColdObjectStore.put 失败 bucket=%s key=%s", self._bucket, key, exc_info=True
            )
            return False

    def get(self, key: str) -> Optional[bytes]:
        client = self._get_client()
        if client is None:
            return None
        try:
            response = client.get_object(Bucket=self._bucket, Key=key)
            body = response.get("Body")
            if body is None:
                return None
            raw = getattr(body, "get_raw_stream", None)
            if callable(raw):
                return raw().read()
            if hasattr(body, "read"):
                return body.read()
            return bytes(body)
        except Exception:
            logger.warning(
                "ColdObjectStore.get 失败 bucket=%s key=%s", self._bucket, key, exc_info=True
            )
            return None

    def delete(self, key: str) -> bool:
        client = self._get_client()
        if client is None:
            return False
        try:
            client.delete_object(Bucket=self._bucket, Key=key)
            return True
        except Exception:
            logger.warning(
                "ColdObjectStore.delete 失败 bucket=%s key=%s", self._bucket, key, exc_info=True
            )
            return False

    def url(self, key: str) -> str:
        if self._domain:
            return f"{self._domain}/{key}"
        return f"https://{self._bucket}.cos.{self._region}.myqcloud.com/{key}"

    def _get_client(self):
        if self._client is not None:
            return self._client
        secret_id = os.getenv("COS_SECRET_ID")
        secret_key = os.getenv("COS_SECRET_KEY")
        if not secret_id or not secret_key:
            logger.warning("ColdObjectStore: 缺少 COS_SECRET_ID/COS_SECRET_KEY")
            return None
        try:
            from qcloud_cos import CosConfig, CosS3Client

            config = CosConfig(
                Region=self._region,
                SecretId=secret_id,
                SecretKey=secret_key,
                Scheme="https",
            )
            self._client = CosS3Client(config)
            return self._client
        except Exception:
            logger.warning("ColdObjectStore: 初始化 COS 客户端失败", exc_info=True)
            return None
