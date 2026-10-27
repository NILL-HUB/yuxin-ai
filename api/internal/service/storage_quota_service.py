"""存储配额服务。

统一负责：
- 解析账号的总配额（默认基线 vs 生效套餐权益 + 已购扩展包）
- 读取 / 累加账号已用存储
- 上传前的配额校验（所有上传路径的统一收口点）

配额规则：
    total_quota = max(基线 5GB, 生效套餐 storage_quota_gb) + sum(已购扩展包 GB)
"""
import logging
import math
from dataclasses import dataclass
from uuid import UUID

from injector import inject
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError

from internal.entity.storage_quota_entity import (
    BYTES_PER_GB,
    DEFAULT_MAX_SINGLE_FILE_BYTES,
    DEFAULT_STORAGE_QUOTA_GB,
    MAX_SINGLE_FILE_FEATURE_KEY,
    STORAGE_QUOTA_FEATURE_KEY,
    StorageAddonPlanType,
)
from internal.exception import ForbiddenException
from internal.model import (
    AccountStorageUsage,
    KnowledgeBase,
    PlanEntitlement,
    PurchaseOrder,
    RecycleBin,
)
from internal.service.membership_resolver import resolve_effective_membership
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

# 存储分类统计：以 upload_file.id 去重后按业务归属分桶（文件中心优先于知识库）。
# 云端总量仍以 account_storage_usage.used_bytes 为权威；本 SQL 只负责分类拆分。
# 本地文件（desktop_local）只在请求设备匹配时计入 local_*，避免跨设备泄漏。
_USAGE_BUCKET_SQL = """
WITH fc_ids AS (
    SELECT upload_file_id AS uf_id
    FROM file_center_entry
    WHERE account_id = CAST(:account_id AS uuid)
      AND is_folder = false
      AND upload_file_id IS NOT NULL
    UNION
    SELECT original_upload_file_id
    FROM file_center_entry
    WHERE account_id = CAST(:account_id AS uuid)
      AND is_folder = false
      AND original_upload_file_id IS NOT NULL
),
kb_ids AS (
    SELECT DISTINCT upload_file_id AS uf_id
    FROM knowledge_document
    WHERE owner_account_id = CAST(:account_id AS uuid)
      AND upload_file_id IS NOT NULL
),
kb_frame_keys AS (
    SELECT DISTINCT (s.metadata ->> 'frame_url') AS key
    FROM knowledge_segment s
    JOIN knowledge_document d ON d.id = s.knowledge_document_id
    WHERE d.owner_account_id = CAST(:account_id AS uuid)
      AND COALESCE(s.metadata ->> 'frame_url', '') <> ''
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
WHERE f.account_id = CAST(:account_id AS uuid)
  AND (
      COALESCE(f.storage_backend, '') <> 'desktop_local'
      OR (:device_id <> '' AND f.device_id = :device_id)
  )
GROUP BY 1
"""

_USAGE_COUNT_SQL = """
SELECT
    (SELECT count(*)
     FROM file_center_entry e
     JOIN upload_file f ON f.id = e.upload_file_id
     WHERE e.account_id = CAST(:account_id AS uuid)
       AND e.is_folder = false
       AND COALESCE(f.storage_backend, '') <> 'desktop_local') AS cloud_file_center_count,
    (SELECT count(*)
     FROM knowledge_document d
     LEFT JOIN upload_file f ON f.id = d.upload_file_id
     WHERE d.owner_account_id = CAST(:account_id AS uuid)
       AND (f.id IS NULL OR COALESCE(f.storage_backend, '') <> 'desktop_local')) AS cloud_knowledge_count,
    (SELECT count(*)
     FROM knowledge_document d
     JOIN upload_file f ON f.id = d.upload_file_id
     WHERE d.owner_account_id = CAST(:account_id AS uuid)
       AND f.storage_backend = 'desktop_local'
       AND (:device_id <> '' AND f.device_id = :device_id)) AS local_knowledge_count
"""


# 按知识库拆分：每个文件只计一次配额。
# - 独占：该库是该文件的唯一归属方（文件中心优先；跨库按最早创建的库归属）；
# - 共享：该库也引用、但归属在文件中心/其他库，仅展示，不重复计入总账；
# - 本机（desktop_local）单独计 local_*，不占云端配额。
# 以 file_key（upload_file.key，缺省回退 id）去重，兼容历史同 key 多记录。
_KB_USAGE_SQL = """
WITH refs AS (
    SELECT d.knowledge_base_id AS kb_id,
           f.id AS file_id,
           COALESCE(NULLIF(f.key, ''), f.id::text) AS file_key,
           COALESCE(f.size, 0) AS size,
           COALESCE(f.storage_backend, '') AS storage_backend,
           COALESCE(f.device_id, '') AS device_id
    FROM knowledge_document d
    JOIN upload_file f ON f.id = d.upload_file_id
    WHERE d.knowledge_base_id = ANY(CAST(:kb_ids AS uuid[]))
    UNION
    SELECT d.knowledge_base_id,
           f.id,
           COALESCE(NULLIF(f.key, ''), f.id::text),
           COALESCE(f.size, 0),
           COALESCE(f.storage_backend, ''),
           COALESCE(f.device_id, '')
    FROM knowledge_segment s
    JOIN knowledge_document d ON d.id = s.knowledge_document_id
    JOIN upload_file f ON f.key = (s.metadata ->> 'frame_url')
    WHERE d.knowledge_base_id = ANY(CAST(:kb_ids AS uuid[]))
      AND COALESCE(s.metadata ->> 'frame_url', '') <> ''
),
dedup AS (
    SELECT kb_id,
           MIN(file_id::text)::uuid AS file_id,
           file_key,
           MAX(size) AS size,
           MAX(storage_backend) AS storage_backend,
           MAX(device_id) AS device_id
    FROM refs
    GROUP BY kb_id, file_key
),
fc AS (
    SELECT DISTINCT upload_file_id AS file_id
    FROM file_center_entry
    WHERE account_id = CAST(:account_id AS uuid)
      AND upload_file_id IS NOT NULL
    UNION
    SELECT DISTINCT original_upload_file_id
    FROM file_center_entry
    WHERE account_id = CAST(:account_id AS uuid)
      AND original_upload_file_id IS NOT NULL
),
ranked AS (
    SELECT dd.*,
           ROW_NUMBER() OVER (
               PARTITION BY dd.file_key
               ORDER BY kb.created_at ASC, kb.id ASC
           ) AS rn
    FROM dedup dd
    JOIN knowledge_base kb ON kb.id = dd.kb_id
)
SELECT ranked.kb_id,
       COALESCE(SUM(CASE
           WHEN ranked.storage_backend <> 'desktop_local'
                AND fc.file_id IS NULL AND ranked.rn = 1
           THEN ranked.size ELSE 0 END), 0) AS cloud_bytes,
       COUNT(DISTINCT CASE
           WHEN ranked.storage_backend <> 'desktop_local'
                AND fc.file_id IS NULL AND ranked.rn = 1
           THEN ranked.file_key END) AS cloud_file_count,
       COALESCE(SUM(CASE
           WHEN ranked.storage_backend <> 'desktop_local'
                AND (fc.file_id IS NOT NULL OR ranked.rn > 1)
           THEN ranked.size ELSE 0 END), 0) AS shared_bytes,
       COUNT(DISTINCT CASE
           WHEN ranked.storage_backend <> 'desktop_local'
                AND (fc.file_id IS NOT NULL OR ranked.rn > 1)
           THEN ranked.file_key END) AS shared_file_count,
       COALESCE(SUM(CASE
           WHEN ranked.storage_backend = 'desktop_local'
                AND :device_id <> '' AND ranked.device_id = :device_id
           THEN ranked.size ELSE 0 END), 0) AS local_bytes,
       COUNT(DISTINCT CASE
           WHEN ranked.storage_backend = 'desktop_local'
                AND :device_id <> '' AND ranked.device_id = :device_id
           THEN ranked.file_key END) AS local_file_count
FROM ranked
LEFT JOIN fc ON fc.file_id = ranked.file_id
GROUP BY ranked.kb_id
"""


@inject
@dataclass
class StorageQuotaService(BaseService):
    """存储配额与用量服务。"""

    db: SQLAlchemy

    def resolve_total_quota_bytes(self, account_id: UUID) -> int:
        """解析账号的总配额（字节）。

        取「生效套餐的存储权益」与「默认基线」的较大值，再累加已购扩展包。
        """
        effective_base_gb = DEFAULT_STORAGE_QUOTA_GB
        plan_quota_gb = self._resolve_entitlement_gb(account_id, STORAGE_QUOTA_FEATURE_KEY)
        if plan_quota_gb > effective_base_gb:
            effective_base_gb = plan_quota_gb
        addon_gb = self._resolve_purchased_addon_gb(account_id)
        return (effective_base_gb + addon_gb) * BYTES_PER_GB

    def resolve_max_file_size_bytes(self, account_id: UUID) -> int:
        """解析账号的单文件上传上限（字节）。

        取「生效套餐的 max_single_file_gb 权益」，无权益时回退默认 15MB。
        分片上传的单个分片不受此限制；本上限约束单次上传的总字节数。
        """
        plan_quota_gb = self._resolve_entitlement_gb(account_id, MAX_SINGLE_FILE_FEATURE_KEY)
        if plan_quota_gb > 0:
            return plan_quota_gb * BYTES_PER_GB
        return DEFAULT_MAX_SINGLE_FILE_BYTES

    def _resolve_entitlement_gb(self, account_id: UUID, feature_key: str) -> int:
        """取当前生效会员套餐指定权益的整数值（GB）；无生效套餐返回 0。

        生效判定与解析口径统一走 membership_resolver：多会员并存时取价值最高档，
        避免「免费体验卡」的权益顶掉付费卡（2026-10-08 排查）。
        """
        membership = resolve_effective_membership(self.db.session, account_id)
        if membership is None:
            return 0
        entitlements = (
            self.db.session.query(PlanEntitlement)
            .filter_by(plan_id=membership.plan_id, feature_key=feature_key)
            .all()
        )
        if not entitlements:
            return 0
        return self._entitlement_gb(entitlements[0])

    @staticmethod
    def _entitlement_gb(entitlement) -> int:
        """把套餐权益解析为整数 GB；解析失败返回 0 并记日志。"""
        try:
            return int(entitlement.parsed_value)
        except (TypeError, ValueError, ArithmeticError):
            logger.warning(
                "解析 storage_quota_gb 权益失败，按 0 处理：feature_value=%r",
                getattr(entitlement, "feature_value", None),
            )
            return 0

    def _resolve_purchased_addon_gb(self, account_id: UUID) -> int:
        """累加账号所有已支付存储扩展包的容量（GB）。

        单次 JOIN 查询取回扩展包套餐的全部 storage_quota_gb 权益，避免 N+1。
        """
        entitlements = (
            self.db.session.query(PlanEntitlement)
            .join(PurchaseOrder, PurchaseOrder.plan_id == PlanEntitlement.plan_id)
            .filter(
                PurchaseOrder.account_id == account_id,
                PurchaseOrder.status == "paid",
                PurchaseOrder.plan_type == StorageAddonPlanType.STORAGE_ADDON.value,
                PlanEntitlement.feature_key == STORAGE_QUOTA_FEATURE_KEY,
            )
            .all()
        )
        total_gb = 0
        for entitlement in entitlements:
            total_gb += self._entitlement_gb(entitlement)
        return total_gb

    def get_used_bytes(self, account_id: UUID) -> int:
        """读取账号已用存储字节数；无记录视为 0。"""
        usage = (
            self.db.session.query(AccountStorageUsage)
            .filter_by(account_id=account_id)
            .one_or_none()
        )
        if usage is None:
            return 0
        return int(usage.used_bytes or 0)

    def get_usage_summary(self, account_id: UUID, device_id: str = "") -> dict:
        """返回配额概览，用于前端用量面板。

        顶层 4 字段保持向后兼容；`cloud` / `local` 是分类明细：
        - 云端总量以 `used_bytes` 为权威，分类字节只做拆分；
        - 本机只统计 `desktop_local` 且请求设备匹配的知识库文件；
        - 本机文件中心目录由桌面端直接列目录，不进服务端统计。
        """
        total = self.resolve_total_quota_bytes(account_id)
        used = self.get_used_bytes(account_id)
        device = str(device_id or "").strip()
        buckets, counts = self._collect_usage_breakdown(account_id, device)

        file_center_bytes = int(buckets.get("cloud_file_center", {}).get("bytes", 0) or 0)
        knowledge_bytes = int(buckets.get("cloud_knowledge", {}).get("bytes", 0) or 0)
        # 回收站留存中的字节仍计入 used_bytes（删除不释放、purge 才释放）；
        # 单独成分类后用户才能归因“空间被谁占了”，并从回收站一键释放。
        recycle_bytes = self._recycle_bytes(account_id)
        # 分类之和与 used 的差异显式暴露：used 还包含无 UploadFile 的占用
        # （外部数据源文本等），不能伪造「完全相等」。
        other_bytes = max(
            used - file_center_bytes - knowledge_bytes - recycle_bytes, 0
        )
        unaccounted_bytes = max(
            file_center_bytes + knowledge_bytes + recycle_bytes - used, 0
        )

        return {
            "total_bytes": total,
            "used_bytes": used,
            "remaining_bytes": max(total - used, 0),
            "usage_percent": round(used / total * 100, 2) if total > 0 else 0.0,
            "cloud": {
                "file_center_bytes": file_center_bytes,
                "file_center_count": int(counts.get("cloud_file_center", 0) or 0),
                "knowledge_bytes": knowledge_bytes,
                "knowledge_count": int(counts.get("cloud_knowledge", 0) or 0),
                "recycle_bytes": recycle_bytes,
                "other_bytes": other_bytes,
                "unaccounted_bytes": unaccounted_bytes,
            },
            "local": {
                "device_id": device,
                "available": bool(device),
                "knowledge_bytes": int(buckets.get("local_knowledge", {}).get("bytes", 0) or 0),
                "knowledge_count": int(counts.get("local_knowledge", 0) or 0),
                "other_bytes": int(buckets.get("local_other", {}).get("bytes", 0) or 0),
            },
        }

    def _recycle_bytes(self, account_id: UUID) -> int:
        """账号回收站中仍占用云端配额的字节（仅 pending、user/agent 来源）。

        admin 回收站里的条目属于系统资源，不属于当前账号的可见回收站；
        账号删除（account）也不计入，避免注销后资产被回收站上限提前清空。
        """
        try:
            value = (
                self.db.session.query(
                    func.coalesce(func.sum(RecycleBin.size_bytes), 0)
                )
                .filter(
                    RecycleBin.deleted_by == str(account_id),
                    RecycleBin.deleted_by_type.in_(("user", "agent")),
                    RecycleBin.status == "pending",
                )
                .scalar()
            )
            return int(value or 0)
        except Exception:
            logger.warning("读取回收站占用失败（降级为 0）", exc_info=True)
            return 0

    def _collect_usage_breakdown(
        self, account_id: UUID, device_id: str
    ) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
        """执行分类统计；任何异常降级为空分项，不能阻断用量概览。"""
        buckets: dict[str, dict[str, int]] = {}
        counts: dict[str, int] = {}
        params = {"account_id": str(account_id), "device_id": device_id}
        try:
            rows = self.db.session.execute(text(_USAGE_BUCKET_SQL), params).mappings().all()
            for row in rows:
                buckets[str(row["bucket"])] = {
                    "count": int(row["file_count"] or 0),
                    "bytes": int(row["bytes"] or 0),
                }
        except Exception:
            logger.warning("存储分类字节统计失败（降级为空分项）", exc_info=True)

        try:
            row = self.db.session.execute(text(_USAGE_COUNT_SQL), params).mappings().first()
            if row is not None:
                counts = {
                    "cloud_file_center": int(row["cloud_file_center_count"] or 0),
                    "cloud_knowledge": int(row["cloud_knowledge_count"] or 0),
                    "local_knowledge": int(row["local_knowledge_count"] or 0),
                }
        except Exception:
            logger.warning("存储分类数量统计失败（降级为 0）", exc_info=True)
        return buckets, counts

    def list_knowledge_base_usage(
        self,
        account_id: UUID,
        *,
        page: int = 1,
        page_size: int = 20,
        search_word: str = "",
        device_id: str = "",
    ) -> dict:
        """按知识库拆分云端/本机占用（用量卡片 drill-down）。

        只统计当前账号的 user_content 库；`cloud_bytes` 是真正计入配额的独占部分，
        `shared_bytes` 是“也被该库引用、但已计入文件中心/其他库”的部分，仅展示。
        两者的归属规则见 ``_KB_USAGE_SQL``（文件中心优先、跨库按最早创建库）。
        """
        page = max(int(page or 1), 1)
        page_size = max(min(int(page_size or 20), 100), 1)
        device = str(device_id or "").strip()

        query = self.db.session.query(
            KnowledgeBase.id,
            KnowledgeBase.name,
            KnowledgeBase.storage_location,
            KnowledgeBase.created_at,
        ).filter(
            KnowledgeBase.owner_account_id == account_id,
            KnowledgeBase.knowledge_scope == "user_content",
        )
        if search_word:
            query = query.filter(KnowledgeBase.name.ilike(f"%{search_word}%"))

        total = query.count()
        rows = (
            query.order_by(KnowledgeBase.created_at.desc(), KnowledgeBase.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        stats: dict[str, dict] = {}
        if rows:
            kb_ids = "{" + ",".join(str(row.id) for row in rows) + "}"
            try:
                result = self.db.session.execute(
                    text(_KB_USAGE_SQL),
                    {
                        "kb_ids": kb_ids,
                        "account_id": str(account_id),
                        "device_id": device,
                    },
                )
                for row in result.mappings().all():
                    stats[str(row["kb_id"])] = {
                        "cloud_bytes": int(row["cloud_bytes"] or 0),
                        "cloud_file_count": int(row["cloud_file_count"] or 0),
                        "shared_bytes": int(row["shared_bytes"] or 0),
                        "shared_file_count": int(row["shared_file_count"] or 0),
                        "local_bytes": int(row["local_bytes"] or 0),
                        "local_file_count": int(row["local_file_count"] or 0),
                    }
            except Exception:
                # 分类明细失败不能阻断卡片主视图：返回 0 并记 warning
                logger.warning("按知识库统计占用失败（降级为 0）", exc_info=True)

        items = []
        for row in rows:
            item_stats = stats.get(str(row.id), {})
            items.append(
                {
                    "id": str(row.id),
                    "name": row.name,
                    "storage_location": row.storage_location,
                    "cloud_bytes": int(item_stats.get("cloud_bytes", 0)),
                    "cloud_file_count": int(item_stats.get("cloud_file_count", 0)),
                    "shared_bytes": int(item_stats.get("shared_bytes", 0)),
                    "shared_file_count": int(item_stats.get("shared_file_count", 0)),
                    "local_bytes": int(item_stats.get("local_bytes", 0)),
                    "local_file_count": int(item_stats.get("local_file_count", 0)),
                }
            )

        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": math.ceil(total / page_size) if total else 0,
            "total_record": total,
            "attribution_rule": "file_center_first_earliest_kb",
        }

    def check_quota(self, account_id: UUID, incoming_bytes: int) -> None:
        """上传前校验：超出配额时抛 ForbiddenException。

        仅做读校验，校验与后续写入之间不持锁，**存在并发超卖窗口**；
        需要强一致的场景请改用 ``consume_quota``（校验+累加在同一行锁内完成）。
        所有上传路径（用户页面上传 / 小钰帮传 / 外部数据源同步）必须调用本方法
        或 ``consume_quota``。
        """
        total = self.resolve_total_quota_bytes(account_id)
        used = self.get_used_bytes(account_id)
        self._assert_within_quota(total, used, incoming_bytes)

    def check_quota_allow_overflow(self, account_id: UUID, incoming_bytes: int) -> None:
        """成品入库的**宽让**校验（设计 §6.3）：仅当剩余 <= 0 时拒绝，允许超量溢出。

        与 `check_quota` 的差别只在超限行为：
        - 素材上传（严格）：`used + incoming > total` 即拒绝；
        - 成品入库（宽让）：只要还有剩余就放行，写入后可能超额。

        为什么宽让：成品由系统写入，因配额差一点失败会让整轮渲染白干。
        为什么仍设闸：`remaining <= 0` 才拒绝，防止已超额用户无限产片。
        """
        total = self.resolve_total_quota_bytes(account_id)
        used = self.get_used_bytes(account_id)
        if total - used <= 0:
            raise ForbiddenException(
                "存储空间已满，可先到回收站彻底删除不再需要的内容，或购买存储扩展包后重试",
                {
                    "total_bytes": total,
                    "used_bytes": used,
                    "incoming_bytes": incoming_bytes,
                    "reason_code": "storage_quota_exceeded",
                },
            )

    def consume_quota(
        self, account_id: UUID, incoming_bytes: int, reserve_bytes: int = 0
    ) -> int:
        """原子预占：在同一把行锁内完成「校验 + 累加」，返回累加后的已用字节数。

        与 ``check_quota`` + ``add_usage`` 两步走的区别：本方法先对
        ``account_storage_usage`` 行加 ``FOR UPDATE`` 锁，再校验配额并写入，
        因此并发上传不会同时通过校验（关闭超卖窗口）。超配额时抛
        ``ForbiddenException`` 且不写入任何用量。

        ``reserve_bytes`` 是**准入预留**：参与超额校验，但**不计入已用**。
        用于素材上传时把「解析将产生的帧占用」一并纳入门槛——否则用户可传满
        配额，随后帧留存把用量顶穿。预留只是门槛，真实占用由帧落库时按实际
        字节 ``add_usage`` 计入。

        无用量记录时新建；并发创建撞唯一约束时回退为累加。
        """
        if incoming_bytes <= 0:
            return self.get_used_bytes(account_id)

        total = self.resolve_total_quota_bytes(account_id)
        usage = (
            self.db.session.query(AccountStorageUsage)
            .filter_by(account_id=account_id)
            .with_for_update()
            .one_or_none()
        )
        if usage is None:
            self._assert_within_quota(total, 0, incoming_bytes + reserve_bytes)
            try:
                created = self.create(
                    AccountStorageUsage, account_id=account_id, used_bytes=incoming_bytes
                )
                return int(created.used_bytes)
            except IntegrityError:
                # 并发下另一事务已创建该账号用量记录，回退为加锁累加
                self.db.session.rollback()
                usage = (
                    self.db.session.query(AccountStorageUsage)
                    .filter_by(account_id=account_id)
                    .with_for_update()
                    .one_or_none()
                )
                if usage is None:
                    return self.get_used_bytes(account_id)

        used = int(usage.used_bytes or 0)
        self._assert_within_quota(total, used, incoming_bytes + reserve_bytes)
        new_value = used + incoming_bytes
        self.update(usage, used_bytes=new_value)
        return new_value

    @staticmethod
    def _assert_within_quota(total: int, used: int, incoming_bytes: int) -> None:
        """校验 used + incoming 是否超总量；超出则抛 ForbiddenException。"""
        if used + incoming_bytes > total:
            raise ForbiddenException(
                "存储空间不足，可先到回收站彻底删除不再需要的内容，或购买存储扩展包后重试",
                {
                    "total_bytes": total,
                    "used_bytes": used,
                    "incoming_bytes": incoming_bytes,
                    "reason_code": "storage_quota_exceeded",
                },
            )

    def add_usage(self, account_id: UUID, bytes_delta: int) -> int:
        """累加账号已用存储；无记录时自动创建。返回累加后的已用字节数。"""
        if bytes_delta <= 0:
            return self.get_used_bytes(account_id)
        usage = (
            self.db.session.query(AccountStorageUsage)
            .filter_by(account_id=account_id)
            .with_for_update()
            .one_or_none()
        )
        if usage is None:
            try:
                created = self.create(AccountStorageUsage, account_id=account_id, used_bytes=bytes_delta)
                return int(created.used_bytes)
            except IntegrityError:
                # 并发下另一事务已创建该账号用量记录，回退为累加
                self.db.session.rollback()
                usage = (
                    self.db.session.query(AccountStorageUsage)
                    .filter_by(account_id=account_id)
                    .with_for_update()
                    .one_or_none()
                )
                if usage is None:
                    return self.get_used_bytes(account_id)
        new_value = int(usage.used_bytes or 0) + bytes_delta
        self.update(usage, used_bytes=new_value)
        return new_value

    def release_usage(self, account_id: UUID, bytes_delta: int) -> int:
        """释放账号已用存储（删除 / 销毁时调用）；下限为 0。返回释放后的字节数。"""
        if bytes_delta <= 0:
            return self.get_used_bytes(account_id)
        usage = (
            self.db.session.query(AccountStorageUsage)
            .filter_by(account_id=account_id)
            .with_for_update()
            .one_or_none()
        )
        if usage is None:
            return 0
        new_value = max(int(usage.used_bytes or 0) - bytes_delta, 0)
        self.update(usage, used_bytes=new_value)
        return new_value

