"""内容存储配置服务。

管理 ``storage_config`` 表中的存储后端配置：
- 列出所有后端配置（local / cos / oss）与激活状态
- 运行时切换激活后端：仅影响新上传文件，历史文件按 storage_backend 路由
- 更新各后端的密钥/桶等配置项（configs JSON）
- 环境变量 ``STORAGE_BACKEND`` 作为未配置时的降级方案

配置项明文存储仅用于内存中转，服务端不记录完整密钥，仅保留
可展示的脱敏信息（如桶名、区域、域名）。
"""
import logging
import os
from dataclasses import dataclass

from injector import inject
from sqlalchemy import func, text, true

from internal.exception import ValidateErrorException
from internal.model import Account, StorageConfig, UploadFile
from internal.model.recycle_bin import RecycleBin
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

# 支持的后端列表
SUPPORTED_BACKENDS = ("local", "cos", "oss")

# 各后端允许持久化的配置键（其余键不入库，避免密钥泄露）
_ALLOWED_CONFIG_KEYS = {
    "local": ("root", "base_url"),
    "cos": (
        "bucket",
        "region",
        "scheme",
        "domain",
        "enable_internal_domain",
        "auto_switch_domain_on_retry",
        # 冷存储（独立冷桶；空 cold_bucket 时回退主存储）
        "cold_bucket",
        "cold_region",
        "cold_domain",
        "cold_storage_class",
        "cold_prefix",
    ),
    "oss": ("bucket", "endpoint", "domain"),
}


_ADMIN_USAGE_BUCKET_SQL = """
WITH fc_ids AS (
    SELECT upload_file_id AS uf_id
    FROM file_center_entry
    WHERE is_folder = false AND upload_file_id IS NOT NULL
    UNION
    SELECT original_upload_file_id
    FROM file_center_entry
    WHERE is_folder = false AND original_upload_file_id IS NOT NULL
),
kb_ids AS (
    SELECT DISTINCT upload_file_id AS uf_id
    FROM knowledge_document
    WHERE upload_file_id IS NOT NULL
),
kb_frame_keys AS (
    SELECT DISTINCT (s.metadata ->> 'frame_url') AS key
    FROM knowledge_segment s
    JOIN knowledge_document d ON d.id = s.knowledge_document_id
    WHERE COALESCE(s.metadata ->> 'frame_url', '') <> ''
)
SELECT
    CASE
        WHEN f.storage_backend = 'desktop_local' AND fc.uf_id IS NOT NULL
            THEN 'local_file_center'
        WHEN f.storage_backend = 'desktop_local'
             AND (kb.uf_id IS NOT NULL OR kf.key IS NOT NULL)
            THEN 'local_knowledge'
        WHEN f.storage_backend = 'desktop_local'
            THEN 'local_other'
        WHEN fc.uf_id IS NOT NULL
            THEN 'cloud_file_center'
        WHEN kb.uf_id IS NOT NULL OR kf.key IS NOT NULL
            THEN 'cloud_knowledge'
        ELSE 'cloud_other'
    END AS bucket,
    COUNT(DISTINCT f.id) AS file_count,
    COALESCE(SUM(f.size), 0) AS bytes
FROM upload_file f
LEFT JOIN fc_ids fc ON fc.uf_id = f.id
LEFT JOIN kb_ids kb ON kb.uf_id = f.id
LEFT JOIN kb_frame_keys kf ON kf.key = f.key
GROUP BY 1
"""


def _sanitize_configs(backend: str, configs: dict | None) -> dict:
    """仅保留后端允许的配置键，剔除密钥类字段。"""
    if not isinstance(configs, dict):
        return {}
    allowed = _ALLOWED_CONFIG_KEYS.get(backend, ())
    return {k: v for k, v in configs.items() if k in allowed}


@inject
@dataclass
class StorageConfigService:
    """内容存储配置服务。"""

    db: SQLAlchemy

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def get_active_backend(self) -> str:
        """获取当前激活的存储后端。

        优先读取 ``storage_config`` 表中激活的记录，未配置时降级到
        ``STORAGE_BACKEND`` 环境变量（默认 local）。
        """
        active = (
            self.db.session.query(StorageConfig)
            .filter(StorageConfig.is_active == true())
            .order_by(StorageConfig.updated_at.desc())
            .first()
        )
        if active is not None:
            return active.backend
        return (os.getenv("STORAGE_BACKEND") or "local").strip().lower()

    def list_configs(self) -> list[StorageConfig]:
        """列出所有存储后端配置。"""
        return (
            self.db.session.query(StorageConfig)
            .order_by(StorageConfig.created_at.asc())
            .all()
        )

    def get_config(self, backend: str) -> StorageConfig | None:
        """按后端名获取配置记录。"""
        return (
            self.db.session.query(StorageConfig)
            .filter(StorageConfig.backend == backend)
            .order_by(StorageConfig.created_at.asc())
            .first()
        )

    def get_storage_stats(self) -> dict:
        """统计各后端下的文件数量与体积（upload_file 表聚合）。"""
        rows = (
            self.db.session.query(
                UploadFile.storage_backend,
                func.count(UploadFile.id),
                func.coalesce(func.sum(UploadFile.size), 0),
            )
            .group_by(UploadFile.storage_backend)
            .all()
        )
        stats = {}
        for backend, count, size in rows:
            key = backend or "local"
            stats[key] = {"count": count, "size": int(size or 0)}
        return stats

    def get_usage_summary(self) -> dict:
        """平台级存储占用概览（管理端，不做容量计费）。

        对象统计口径与用户端分类一致：文件中心优先于知识库，upload_file.id 去重；
        回收站留存期间的对象（upload_file 行已物理移除）单独统计为 ``recycle``，
        由管理端展示「彻底删除后可释放」的占用，不并入 ``total_bytes`` 口径。
        """
        by_backend = self.get_storage_stats()
        buckets: dict[str, dict[str, int]] = {}
        try:
            rows = self.db.session.execute(text(_ADMIN_USAGE_BUCKET_SQL)).mappings().all()
            for row in rows:
                buckets[str(row["bucket"])] = {
                    "count": int(row["file_count"] or 0),
                    "bytes": int(row["bytes"] or 0),
                }
        except Exception:
            logger.warning("平台存储分类统计失败（降级为空分项）", exc_info=True)

        cloud_keys = ("cloud_file_center", "cloud_knowledge", "cloud_other")
        cloud_total_bytes = sum(int(buckets.get(key, {}).get("bytes", 0)) for key in cloud_keys)
        cloud_total_files = sum(int(buckets.get(key, {}).get("count", 0)) for key in cloud_keys)
        total_files = sum(int(item.get("count") or 0) for item in by_backend.values())
        total_bytes = sum(int(item.get("size") or 0) for item in by_backend.values())

        account_count = 0
        top_accounts: list[dict] = []
        try:
            account_count = int(
                self.db.session.query(func.count(func.distinct(UploadFile.account_id)))
                .filter(UploadFile.account_id.isnot(None))
                .scalar()
                or 0
            )
            top_rows = (
                self.db.session.query(
                    UploadFile.account_id,
                    Account.name,
                    func.count(UploadFile.id),
                    func.coalesce(func.sum(UploadFile.size), 0),
                )
                .outerjoin(Account, Account.id == UploadFile.account_id)
                .filter(UploadFile.account_id.isnot(None))
                .group_by(UploadFile.account_id, Account.name)
                .order_by(func.coalesce(func.sum(UploadFile.size), 0).desc())
                .limit(5)
                .all()
            )
            top_accounts = [
                {
                    "account_id": str(account_id),
                    "name": str(name or ""),
                    "files": int(files or 0),
                    "bytes": int(bytes_total or 0),
                }
                for account_id, name, files, bytes_total in top_rows
            ]
        except Exception:
            logger.warning("平台存储账号统计失败（降级为空）", exc_info=True)

        # 回收站留存占用：对象已从 upload_file 移除（不计入 total_bytes），
        # 但仍占存储，管理端需要看到这部分可释放空间。
        recycle_bytes = 0
        recycle_count = 0
        try:
            recycle_total, recycle_rows = (
                self.db.session.query(
                    func.coalesce(func.sum(RecycleBin.size_bytes), 0),
                    func.count(RecycleBin.id),
                )
                .filter(RecycleBin.status == "pending")
                .one()
            )
            recycle_bytes = int(recycle_total or 0)
            recycle_count = int(recycle_rows or 0)
        except Exception:
            logger.warning("平台回收站占用统计失败（降级为 0）", exc_info=True)

        desktop = by_backend.get("desktop_local", {})
        server_local = by_backend.get("local", {})
        return {
            "total_bytes": total_bytes,
            "total_files": total_files,
            "account_count": account_count,
            "cloud": {
                "file_center_bytes": int(buckets.get("cloud_file_center", {}).get("bytes", 0)),
                "file_center_count": int(buckets.get("cloud_file_center", {}).get("count", 0)),
                "knowledge_bytes": int(buckets.get("cloud_knowledge", {}).get("bytes", 0)),
                "knowledge_count": int(buckets.get("cloud_knowledge", {}).get("count", 0)),
                "other_bytes": int(buckets.get("cloud_other", {}).get("bytes", 0)),
                "other_count": int(buckets.get("cloud_other", {}).get("count", 0)),
                "total_bytes": cloud_total_bytes,
                "total_files": cloud_total_files,
            },
            "recycle": {
                "bytes": recycle_bytes,
                "count": recycle_count,
            },
            "local": {
                "desktop_bytes": int(desktop.get("size") or 0),
                "desktop_count": int(desktop.get("count") or 0),
                "server_local_bytes": int(server_local.get("size") or 0),
                "server_local_count": int(server_local.get("count") or 0),
            },
            "by_backend": by_backend,
            "top_accounts": top_accounts,
        }

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def upsert_config(self, backend: str, configs: dict | None = None) -> StorageConfig:
        """新增或更新后端配置（仅保存白名单键）。"""
        self._validate_backend(backend)
        config = self.get_config(backend)
        sanitized = _sanitize_configs(backend, configs)
        if config is None:
            config = StorageConfig(backend=backend, configs=sanitized)
            with self.db.auto_commit():
                self.db.session.add(config)
        else:
            with self.db.auto_commit():
                config.configs = sanitized
        logger.info("storage config upsert backend=%s keys=%s", backend, list(sanitized.keys()))
        return config

    def set_active_backend(self, backend: str) -> StorageConfig:
        """激活指定后端：同一时间仅一个后端处于激活状态。

        仅影响新上传文件；历史文件按 ``upload_file.storage_backend`` 路由。
        """
        self._validate_backend(backend)
        with self.db.auto_commit():
            for config in self.db.session.query(StorageConfig).all():
                config.is_active = config.backend == backend
        active = self.get_config(backend)
        if active is None:
            active = StorageConfig(backend=backend, configs={})
            with self.db.auto_commit():
                self.db.session.add(active)
        if not active.is_active:
            with self.db.auto_commit():
                active.is_active = True
        logger.info("storage backend switched to %s", backend)
        return active

    def ensure_default_config(self) -> None:
        """确保系统至少有一个可用的后端配置（幂等，供启动时调用）。

        无任何激活记录时，将 ``STORAGE_BACKEND`` 环境变量指定的后端（或
        默认 local）在 DB 中标记激活，保证 Admin 界面与运行时一致。
        """
        existing = {c.backend for c in self.list_configs()}
        for backend in SUPPORTED_BACKENDS:
            if backend in existing:
                continue
            with self.db.auto_commit():
                self.db.session.add(StorageConfig(backend=backend, configs={}))
        if not any(c.is_active for c in self.list_configs()):
            default_backend = (os.getenv("STORAGE_BACKEND") or "local").strip().lower()
            if default_backend not in SUPPORTED_BACKENDS:
                default_backend = "local"
            active = self.get_config(default_backend)
            if active is not None:
                with self.db.auto_commit():
                    active.is_active = True

    @staticmethod
    def _validate_backend(backend: str) -> None:
        if backend not in SUPPORTED_BACKENDS:
            raise ValidateErrorException(
                f"不支持的存储后端: {backend}（可选值: {'/'.join(SUPPORTED_BACKENDS)}）"
            )
