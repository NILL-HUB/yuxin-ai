import logging
import mimetypes
import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from internal.context import current_app
from injector import inject
from sqlalchemy import desc, asc, func
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import FileStorage

# 模块级 logger：新增代码不得直接使用未定义的 logger（2026-10-13 实测：首次创建
# 风格画像库即报 name 'logger' is not defined，整条风格学习链路在首次使用时必失败）
logger = logging.getLogger(__name__)

from internal.entity.dataset_entity import DocumentStatus
from internal.entity.knowledge_entity import (
    DocumentMediaType,
    KnowledgeBaseType,
    KnowledgeCreatedFrom,
    KnowledgeScope,
    OperationContext,
    PartitionMode,
    VisibilityScope,
)
from internal.entity.storage_location_entity import StorageLocation
from internal.entity.upload_file_entity import allowed_extensions_for_base_type, media_type_for_extension
from internal.exception import ForbiddenException, FailException, NotFoundException, ValidateErrorException
from internal.lib.helper import datetime_to_timestamp, escape_like_pattern
from internal.model import (
    Account,
    AdminUser,
    FileCenterEntry,
    KnowledgeBase,
    KnowledgeBaseTag,
    KnowledgeDocument,
    KnowledgeImageGroupItem,
    KnowledgePartition,
    KnowledgeSegment,
    Tag,
    UploadFile,
)
from internal.model.knowledge import KNOWLEDGE_BASE_NAME_MAX_LENGTH
from internal.schema.knowledge_base_schema import (
    CreateKnowledgeBaseReq,
    UpdateKnowledgeBaseReq,
    GetKnowledgeBasesWithPageReq,
    HitReq,
    GetKnowledgeDocumentsWithPageReq,
    UpdateKnowledgeSegmentReq,
)
from pkg.paginator import Paginator
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .icon_generator_service import IconGeneratorService
from .retrieval_service import RetrievalService
from .upload_policy_service import UploadPolicyService, check_extension_allowed, normalize_upload_filename


# 系统预置成品库的固定名称（每用户唯一，系统托管，禁止手动上传）
RENDER_OUTPUT_BASE_NAME = "成品库"
# 系统托管「我的资产」库（小钰生成产物自动收录，每用户唯一）
MY_ASSETS_BASE_NAME = "我的资产"
# 风格画像库（mixed）：对标账号的画像与参考素材归集处（按需创建，见 get_or_create_style_profile_base）
STYLE_PROFILE_BASE_NAME = "风格画像"
# 全文检索命中的固定基础分：全文分支是关键词精确命中、没有向量距离可算，
# retrieval_service 该分支 metadata score 恒为 0。命中却显示 0 分会被用户/前端
# 误判为「不相关」，故在召回测试响应出口统一给可解释的基础分（语义分优先）。
FULL_TEXT_HIT_BASE_SCORE = 0.5


@inject
@dataclass
class KnowledgeBaseService(BaseService):
    """
    KnowledgeBase 是中期统一知识抽象。

    短期后台管理主线仍然是 datasets，现有 Dataset 后台入口在收敛设计完成前
    不应被直接替换为 KnowledgeBase 后台入口。与此同时，Document / Segment
    仍短期归属 Dataset 管理链路，user_memory 也不并入 Dataset 的深层后台。
    """
    db: SQLAlchemy
    retrieval_service: RetrievalService
    icon_generator_service: IconGeneratorService
    upload_policy_service: UploadPolicyService | None = field(default=None)

    @staticmethod
    def normalize_base_name(raw) -> str:
        """知识库名称的**单一校验入口**（创建与更新共用）。

        规则：trim 后长度 1..255（与 knowledge_base.name 的 varchar(255) 对齐），
        空名/纯空白/超长/控制字符一律抛业务校验异常。返回归一化后的名称，
        调用方必须使用返回值落库（避免「校验 trim 后、落库写原文」的口径分裂）。
        """
        name = str(raw or "").strip()
        if not name:
            raise ValidateErrorException("知识库名称不能为空", {"name": ["知识库名称不能为空"]})
        if any(unicodedata.category(char) == "Cc" for char in name):
            raise ValidateErrorException(
                "知识库名称不能包含换行、制表符等控制字符",
                {"name": ["知识库名称不能包含控制字符"]},
            )
        if len(name) > KNOWLEDGE_BASE_NAME_MAX_LENGTH:
            raise ValidateErrorException(
                f"知识库名称长度不能超过{KNOWLEDGE_BASE_NAME_MAX_LENGTH}个字符",
                {"name": [f"最长{KNOWLEDGE_BASE_NAME_MAX_LENGTH}个字符"]},
            )
        return name

    def get_user_content_base(self, knowledge_base_id, account: Account) -> KnowledgeBase:
        base = (
            self.db.session.query(KnowledgeBase)
            .filter_by(id=knowledge_base_id, owner_account_id=account.id)
            .one_or_none()
        )
        if base is None or base.knowledge_scope != KnowledgeScope.USER_CONTENT.value:
            raise NotFoundException("知识库不存在")
        return base

    def create_user_content_base(
        self,
        *,
        name: str,
        account: Account,
        admin_user: AdminUser | None = None,
        operation_context: str = "user",
        created_from: str = "manual_upload",
        description: str = "",
        base_type: str = KnowledgeBaseType.MIXED.value,
        partition_mode: str = PartitionMode.NONE.value,
        storage_location: str = StorageLocation.CLOUD.value,
        local_device_id: str = "",
        local_root: str = "",
    ) -> KnowledgeBase:
        if operation_context != OperationContext.USER.value:
            raise ForbiddenException("用户资料库必须在普通用户上下文创建")
        if base_type not in {member.value for member in KnowledgeBaseType}:
            raise ValidateErrorException(
                f"不支持的板块类型：{base_type}",
                {"base_type": [f"可选值：{[m.value for m in KnowledgeBaseType]}"]},
            )
        if partition_mode not in {member.value for member in PartitionMode}:
            raise ValidateErrorException(
                f"不支持的分区模式：{partition_mode}",
                {"partition_mode": [f"可选值：{[m.value for m in PartitionMode]}"]},
            )
        return self._create_base(
            name=name,
            description=description,
            knowledge_scope=KnowledgeScope.USER_CONTENT.value,
            owner_account_id=account.id,
            owner_admin_user_id=None,
            operation_context=OperationContext.USER.value,
            visibility_scope=VisibilityScope.PRIVATE.value,
            created_from=created_from,
            base_type=base_type,
            partition_mode=partition_mode,
            storage_location=storage_location,
            local_device_id=local_device_id,
            local_root=local_root,
        )

    def create_user_memory_base(
        self,
        *,
        name: str,
        account: Account,
        created_from: str = KnowledgeCreatedFrom.CONVERSATION_MEMORY.value,
        description: str = "",
    ) -> KnowledgeBase:
        return self._create_base(
            name=name,
            description=description,
            knowledge_scope=KnowledgeScope.USER_MEMORY.value,
            owner_account_id=account.id,
            owner_admin_user_id=None,
            operation_context=OperationContext.USER.value,
            visibility_scope=VisibilityScope.PRIVATE.value,
            created_from=created_from,
        )

    def create_system_base(
        self,
        *,
        name: str,
        admin_user: AdminUser | None,
        created_from: str = KnowledgeCreatedFrom.ADMIN_CONFIG.value,
        description: str = "",
        visibility_scope: str = VisibilityScope.INTERNAL.value,
    ) -> KnowledgeBase:
        if admin_user is None:
            raise ForbiddenException("普通用户不能创建系统级知识库")
        return self._create_base(
            name=name,
            description=description,
            knowledge_scope=KnowledgeScope.SYSTEM.value,
            owner_account_id=None,
            owner_admin_user_id=admin_user.id,
            operation_context=OperationContext.ADMIN.value,
            visibility_scope=visibility_scope,
            created_from=created_from,
        )

    def resolve_kb_and_document_refs(
        self,
        account: Account,
        knowledge_base_ref,
        document_ref,
    ) -> tuple[UUID, UUID]:
        """把「知识库 + 素材」引用解析为 UUID：**UUID 与名称都接受**。

        为什么需要（真实链路实测）：模型/用户天然按名称说话（"成品库"），而下游
        任务按 UUID 查询——把名称当 UUID 传会触发
        `invalid input syntax for type uuid: "成品库"`，且该错误会**中止事务**，
        后续语句全部 `InFailedSqlTransaction`，整个任务以不可读的方式失败。

        解析口径：
        - 知识库：合法 UUID → 校验归属；否则按名称在该账号的 user_content 库中查找
          （多个同名时优先系统预置成品库，避免误用用户手建的同名普通库）。
        - 素材：合法 UUID → 校验归属该库；否则按名称在该库内查找（取最新一条）。
        - 知识库引用**缺失** + 素材是 UUID：素材 id 全局唯一，按其真实归属定位知识库
          （校验该库属于当前账号）。场景：模型手写计划时漏填 items 级
          knowledge_base_id（2026-10-16 实测：画中画 overlay 缺 kb 导致草稿渲染失败）；
          名称无法全局定位，故仅 UUID 素材支持该分支。

        Raises:
            NotFoundException: 解析不到，异常文案列出可选项，便于模型自行纠正。
        """
        doc_id = self._coerce_uuid(document_ref)

        if not str(knowledge_base_ref or "").strip() and doc_id is not None:
            document = self.get(KnowledgeDocument, doc_id)
            if document is None:
                raise NotFoundException("素材不存在：请提供有效的素材 id")
            base = self.get_user_content_base(document.knowledge_base_id, account)
            return base.id, document.id

        base_id = self.resolve_knowledge_base_ref(account, knowledge_base_ref)

        if doc_id is not None:
            document = self.get(KnowledgeDocument, doc_id)
            if document is None or str(document.knowledge_base_id) != str(base_id):
                raise NotFoundException("素材不存在或不属于该知识库")
            return base_id, document.id

        doc_name = str(document_ref or "").strip()
        if not doc_name:
            raise NotFoundException("缺少素材信息：请提供素材 id 或名称")
        document = (
            self.db.session.query(KnowledgeDocument)
            .filter(
                KnowledgeDocument.knowledge_base_id == base_id,
                KnowledgeDocument.name == doc_name,
            )
            .order_by(KnowledgeDocument.created_at.desc())
            .first()
        )
        if document is None:
            base = self.get(KnowledgeBase, base_id)
            raise NotFoundException(
                f"知识库「{getattr(base, 'name', base_id)}」里找不到素材「{doc_name}」："
                "请确认素材名称，或直接提供素材 id"
            )
        return base_id, document.id

    def resolve_knowledge_base_ref(self, account: Account, knowledge_base_ref) -> UUID:
        """**仅**解析知识库引用（UUID 或名称）→ 归属校验后的 UUID。

        与 `resolve_kb_and_document_refs` 拆开的原因：拼接（video_concat）等
        场景只需要先确定知识库，素材是**列表**、逐个再解析；若复用「同时解析
        素材」的入口并传空素材，会被素材分支的可读错误挡住，工具第一步必然
        失败（2026-10-12 实测：`video_concat` 恒返回「缺少素材信息」）。
        两条入口共用同一份知识库解析逻辑，不存在第二套实现。

        Raises:
            NotFoundException: 缺少引用、找不到、或非本人 user_content 库。
        """
        kb_id = self._coerce_uuid(knowledge_base_ref)
        if kb_id is not None:
            return self.get_user_content_base(kb_id, account).id

        name = str(knowledge_base_ref or "").strip()
        if not name:
            raise NotFoundException("缺少知识库信息：请提供知识库 id 或名称")
        candidates = (
            self.db.session.query(KnowledgeBase)
            .filter(
                KnowledgeBase.owner_account_id == account.id,
                KnowledgeBase.knowledge_scope == KnowledgeScope.USER_CONTENT.value,
                KnowledgeBase.name == name,
            )
            .all()
        )
        if not candidates:
            raise NotFoundException(f"找不到知识库「{name}」：请确认名称，或直接提供知识库 id")
        # 同名时优先系统预置成品库（created_from=render_output）
        base = next(
            (
                item for item in candidates
                if str(getattr(item, "created_from", "") or "") == KnowledgeCreatedFrom.RENDER_OUTPUT.value
            ),
            candidates[0],
        )
        return base.id

    @staticmethod
    def _coerce_uuid(value) -> UUID | None:
        """把值转成 UUID；不是合法 UUID（如名称）时返回 None。"""
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value or "").strip())
        except (ValueError, TypeError, AttributeError):
            return None

    def get_or_create_style_profile_base(self, account: Account) -> KnowledgeBase:
        """取/建当前账号的「风格画像」库（mixed：容纳 .md 画像与参考视频）。

        为什么单独建库：素材库多为 video 板块（硬约束只允许视频扩展名），而画像要存
        .md 文档——混着放会被 `_assert_media_type_allowed` 拒绝；成品库又禁止上传。
        故按需建一个 mixed 库，参考视频与画像都归集在这里。

        定位方式：按 (owner, 名称, mixed) 查。与成品库不同，这里**不要求**系统不变量
        ——用户若已自建同名 mixed 库，复用它也符合直觉（画像本就是用户可见、可编辑的）。
        """
        existing = (
            self.db.session.query(KnowledgeBase)
            .filter_by(
                owner_account_id=account.id,
                name=STYLE_PROFILE_BASE_NAME,
                base_type=KnowledgeBaseType.MIXED.value,
            )
            .one_or_none()
        )
        if existing is not None:
            return existing
        knowledge_base = self.create(
            KnowledgeBase,
            name=STYLE_PROFILE_BASE_NAME,
            description="系统预置：对标账号的剪辑风格画像与参考素材（可编辑）",
            knowledge_scope=KnowledgeScope.USER_CONTENT.value,
            base_type=KnowledgeBaseType.MIXED.value,
            partition_mode=PartitionMode.NONE.value,
            owner_account_id=account.id,
            owner_admin_user_id=None,
            operation_context=OperationContext.USER.value,
            visibility_scope=VisibilityScope.PRIVATE.value,
            created_from=KnowledgeCreatedFrom.MANUAL_UPLOAD.value,
            settings={"operation_context": OperationContext.USER.value},
        )
        logger.info("已创建风格画像库 account=%s kb=%s", account.id, knowledge_base.id)
        return knowledge_base

    def get_or_create_render_output_base(self, account: Account) -> KnowledgeBase:
        """取当前账号的系统预置成品库，不存在则幂等创建。

        设计 §4.2：首次需要写成品时才建库，避免给从未出片的用户平白建库。

        并发安全：两个请求可能同时查不到而各建一个。DB 侧的
        `knowledge_base_render_output_uniq`（部分唯一索引）会拒绝第二个，
        此处捕获 IntegrityError 后 rollback 并重查，返回先建成的那个。

        按 `created_from` 查而非按名称查——用户完全可能已手建一个叫「成品库」
        的普通素材库，按名称查会错误地复用它。
        """
        def _find() -> KnowledgeBase | None:
            return (
                self.db.session.query(KnowledgeBase)
                .filter_by(
                    owner_account_id=account.id,
                    created_from=KnowledgeCreatedFrom.RENDER_OUTPUT.value,
                )
                .one_or_none()
            )

        existing = _find()
        if existing is not None:
            return existing

        try:
            knowledge_base = self.create(
                KnowledgeBase,
                name=RENDER_OUTPUT_BASE_NAME,
                description="系统预置：渲染成品的归集处（系统托管，不支持手动上传）",
                knowledge_scope=KnowledgeScope.USER_CONTENT.value,
                base_type=KnowledgeBaseType.VIDEO.value,
                partition_mode=PartitionMode.NONE.value,
                owner_account_id=account.id,
                owner_admin_user_id=None,
                operation_context=OperationContext.USER.value,
                visibility_scope=VisibilityScope.PRIVATE.value,
                created_from=KnowledgeCreatedFrom.RENDER_OUTPUT.value,
                settings={"operation_context": OperationContext.USER.value},
            )
        except IntegrityError:
            # 并发下已被另一请求建成：回滚后取既有库
            self.db.session.rollback()
            concurrent = _find()
            if concurrent is None:
                raise
            return concurrent

        # 与 create_user_content_base_with_req 同口径：自动选 embedding 模型，
        # 使成品可被检索复用（设计 §4.1「用户可让小钰从成品库翻旧片翻新」）
        selected_model = self.auto_select_embedding_model()
        return self.update(knowledge_base, embedding_model_id=selected_model.id)

    def get_or_create_my_assets_base(self, account: Account) -> KnowledgeBase:
        """取/建当前账号的系统托管「我的资产」库（幂等、并发安全）。"""
        def _find():
            return (
                self.db.session.query(KnowledgeBase)
                .filter_by(
                    owner_account_id=account.id,
                    created_from=KnowledgeCreatedFrom.MY_ASSETS.value,
                )
                .one_or_none()
            )

        existing = _find()
        if existing is not None:
            return existing
        try:
            knowledge_base = self.create(
                KnowledgeBase,
                name=MY_ASSETS_BASE_NAME,
                description="系统预置：小钰生成内容的归集处（系统托管，可关闭自动收录）",
                knowledge_scope=KnowledgeScope.USER_CONTENT.value,
                base_type=KnowledgeBaseType.MIXED.value,
                partition_mode=PartitionMode.NONE.value,
                owner_account_id=account.id,
                owner_admin_user_id=None,
                operation_context=OperationContext.USER.value,
                visibility_scope=VisibilityScope.PRIVATE.value,
                created_from=KnowledgeCreatedFrom.MY_ASSETS.value,
                settings={
                    "operation_context": OperationContext.USER.value,
                    "auto_collect_artifacts": True,
                },
            )
        except IntegrityError:
            self.db.session.rollback()
            concurrent = _find()
            if concurrent is None:
                raise
            return concurrent
        selected_model = self.auto_select_embedding_model()
        return self.update(knowledge_base, embedding_model_id=selected_model.id)

    def get_accessible_base(self, knowledge_base_id, account: Account) -> KnowledgeBase:
        """用户端可写/可管理入口的归属校验。

        **只允许本人 `user_content`（及历史 `user_memory`）库**：
        system / tenant / project 库属于平台或租户级资源，用户端不得通过
        上传/分片/分区/标签/reparse 等入口改写（否则可借泄露的 UUID 向
        系统知识库注入内容，进而污染所有 Agent 的系统提示词）。
        """
        knowledge_base = self.get(KnowledgeBase, knowledge_base_id)
        if knowledge_base is None or not getattr(knowledge_base, "enabled", True):
            raise NotFoundException("知识库不存在")
        scope = str(getattr(knowledge_base, "knowledge_scope", "") or "")
        if scope not in {
            KnowledgeScope.USER_MEMORY.value,
            KnowledgeScope.USER_CONTENT.value,
        } or knowledge_base.owner_account_id != account.id:
            raise NotFoundException("知识库不存在")
        return knowledge_base

    def ensure_document_in_base(
        self, knowledge_base_id, document_id, account: Account
    ) -> KnowledgeDocument:
        """归属校验：素材必须属于当前账号的 user_content 知识库。

        标签等按 document_id 操作的子资源接口必须先经过本方法，避免只会
        校验知识库归属却对任意 document_id 打/删/查标签（IDOR）。
        """
        self.get_user_content_base(knowledge_base_id, account)
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")
        return document

    def _create_base(
        self,
        *,
        name: str,
        description: str,
        knowledge_scope: str,
        owner_account_id,
        owner_admin_user_id,
        operation_context: str,
        visibility_scope: str,
        created_from: str,
        base_type: str = KnowledgeBaseType.MIXED.value,
        partition_mode: str = PartitionMode.NONE.value,
        storage_location: str = StorageLocation.CLOUD.value,
        local_device_id: str = "",
        local_root: str = "",
    ) -> KnowledgeBase:
        # 名称校验收敛在此处：所有建库路径（用户库/记忆库/系统库）都经过 _create_base
        name = self.normalize_base_name(name)
        if storage_location not in {member.value for member in StorageLocation}:
            raise ValidateErrorException(
                f"不支持的存储位置：{storage_location}",
                {"storage_location": [f"可选值：{[m.value for m in StorageLocation]}"]},
            )
        duplicated = self.db.session.query(KnowledgeBase).filter_by(
            name=name,
            knowledge_scope=knowledge_scope,
            owner_account_id=owner_account_id,
            owner_admin_user_id=owner_admin_user_id,
        ).one_or_none()
        if duplicated is not None:
            raise ValidateErrorException("知识库名称已存在")
        return self.create(
            KnowledgeBase,
            name=name,
            description=description,
            knowledge_scope=knowledge_scope,
            base_type=base_type,
            partition_mode=partition_mode,
            storage_location=storage_location,
            owner_account_id=owner_account_id,
            owner_admin_user_id=owner_admin_user_id,
            operation_context=operation_context,
            visibility_scope=visibility_scope,
            created_from=created_from,
            local_device_id=str(local_device_id or "").strip(),
            local_root=str(local_root or "").strip(),
            settings={"operation_context": operation_context},
        )

    @staticmethod
    def _upload_stream_size(file) -> int | None:
        """尽力取上传文件的字节数：优先 content_length，其次 seek 到流末尾。

        取不到（流不可 seek / 无 content_length）返回 None，由调用方按「未知」放行，
        避免把「无法判断」误判成「空文件」。
        """
        content_length = getattr(file, "content_length", None)
        if isinstance(content_length, int) and content_length > 0:
            return content_length
        stream = getattr(file, "stream", None)
        if stream is None:
            return None
        try:
            position = stream.tell()
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            stream.seek(position)
            return int(size)
        except (AttributeError, OSError, ValueError):
            return None

    def _resolve_document_partition(self, knowledge_base: KnowledgeBase, partition_id=None):
        """解析/自动创建素材分区（date_month/date_day 模式自动归档）。"""
        session = getattr(getattr(self, "db", None), "session", None)
        if partition_id is not None and str(partition_id).strip():
            try:
                pid = UUID(str(partition_id).strip())
            except (TypeError, ValueError):
                raise ValidateErrorException("分区不存在或不属于该知识库")
            if session is None:
                return pid
            exists = (
                session.query(KnowledgePartition)
                .filter(
                    KnowledgePartition.id == pid,
                    KnowledgePartition.knowledge_base_id == knowledge_base.id,
                )
                .one_or_none()
            )
            if exists is None:
                raise ValidateErrorException("分区不存在或不属于该知识库")
            return pid
        mode = str(getattr(knowledge_base, "partition_mode", "") or "").strip().lower()
        if mode not in {PartitionMode.DATE_MONTH.value, PartitionMode.DATE_DAY.value}:
            return None
        if session is None:
            return None
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        key = (
            now.strftime("%Y-%m")
            if mode == PartitionMode.DATE_MONTH.value
            else now.strftime("%Y-%m-%d")
        )
        existing = (
            self.db.session.query(KnowledgePartition)
            .filter(
                KnowledgePartition.knowledge_base_id == knowledge_base.id,
                KnowledgePartition.partition_key == key,
            )
            .one_or_none()
        )
        if existing is not None:
            return existing.id
        part = self.create(
            KnowledgePartition,
            knowledge_base_id=knowledge_base.id,
            name=key,
            partition_key=key,
            description="",
            sort_order=0,
            enabled=True,
            visibility_scope=str(getattr(knowledge_base, "visibility_scope", "") or "private"),
        )
        return part.id

    def update_document(
        self, knowledge_base_id, document_id, account: Account, updates: dict
    ) -> KnowledgeDocument:
        """更新素材名称/所属分区（用户端）。"""
        document = self.ensure_document_in_base(knowledge_base_id, document_id, account)
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)
        patch: dict = {}
        if "name" in updates and updates.get("name") is not None:
            patch["name"] = self.normalize_base_name(updates.get("name"))
        if "partition_id" in updates:
            raw = updates.get("partition_id")
            if raw in (None, ""):
                patch["partition_id"] = None
            else:
                patch["partition_id"] = self._resolve_document_partition(knowledge_base, raw)
        if patch:
            self.update(document, **patch)
        return document

    def upload_document(
            self,
            knowledge_base_id,
            file: FileStorage,
            account: Account,
            partition_id=None,
    ) -> KnowledgeDocument:
        """上传素材到知识库并触发索引构建。

        先按扩展名做板块类型硬约束校验（避免被拒绝的文件落盘占用配额），
        再执行上传与索引构建。
        """
        knowledge_base = self.get_accessible_base(knowledge_base_id, account)
        self._assert_not_render_output_base(knowledge_base)

        # 本机库的文件只存在用户电脑上：Web 直传会落云端并扣配额，必须拦下，
        # 由桌面客户端「从本机导入」走 local-import（复制到库根目录后登记）。
        if (getattr(knowledge_base, "storage_location", "") or "cloud") == "local":
            raise ValidateErrorException(
                "本机知识库的文件保存在你的电脑上：请在桌面客户端使用「从本机导入」上传；"
                "Web 端不能直接上传到本机库"
            )

        # 先校验后上传：被拒绝的文件不应写入存储、不应占用用户配额
        policy = getattr(self, "upload_policy_service", None)
        if policy is not None:
            filename, _size = policy.validate_direct_upload(file, account.id)
        else:
            filename = normalize_upload_filename(getattr(file, "filename", "") or "")
        try:
            file.filename = filename
        except Exception:
            pass
        incoming_extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        allowed, _ext, reason = check_extension_allowed(
            filename, base_type=getattr(knowledge_base, "base_type", None) or "mixed"
        )
        if not allowed:
            self._assert_media_type_allowed(knowledge_base, incoming_extension)
            raise ValidateErrorException(reason)

        # 空文件（0 字节）必须在落存储前拒绝：否则会留下 completed/0 字符的「成功」文档，
        # 既无法解析也无检索价值，用户只能看到一条永远为空的素材。
        if self._upload_stream_size(file) == 0:
            raise ValidateErrorException(
                "上传文件内容为空，请选择有内容的文件后再上传",
                {"file": ["文件内容为空"]},
            )

        cos_service = self._get_cos_service()
        upload_file = cos_service.upload_file(file=file, only_image=False, account=account)

        return self.create_document_from_upload_file(
            knowledge_base_id=knowledge_base.id,
            upload_file=upload_file,
            account=account,
            partition_id=partition_id,
        )

    def import_local_documents(
        self,
        knowledge_base_id,
        account: Account,
        *,
        paths: list[str],
        device_id: str = "",
        partition_id=None,
    ) -> list[KnowledgeDocument]:
        """桌面端本机导入：登记已复制到库根目录的文件，不上传云端、不计配额。

        调用方（桌面端）负责把文件复制到 ``local_root/知识库/<kb_id>/``；
        服务端经 bridge ``stat`` 校验存在/大小后再建 UploadFile + Document，
        随后触发索引（解析时经 bridge 按需读取，读取带 local_root）。
        """
        from internal.service.local_kb_storage_service import stat_local_kb_file

        knowledge_base = self.get_accessible_base(knowledge_base_id, account)
        self._assert_not_render_output_base(knowledge_base)
        if (getattr(knowledge_base, "storage_location", "") or "cloud") != StorageLocation.LOCAL.value:
            raise ValidateErrorException("云端知识库请使用普通上传")
        device = str(device_id or "").strip()
        if not device:
            raise ValidateErrorException("缺少设备标识：本机库只能在桌面客户端导入")
        owner_device = str(getattr(knowledge_base, "local_device_id", "") or "").strip()
        if owner_device and owner_device != device:
            raise ValidateErrorException("该本机知识库属于其他设备，当前设备不可导入")
        if owner_device != device:
            self.update(knowledge_base, local_device_id=device)

        normalized_paths = [str(item or "").strip() for item in (paths or []) if str(item or "").strip()]
        if not normalized_paths:
            raise ValidateErrorException("请选择要导入的本机文件")
        if len(normalized_paths) > 50:
            raise ValidateErrorException("单次最多导入 50 个本机文件")

        local_root = str(getattr(knowledge_base, "local_root", "") or "").strip()
        documents: list[KnowledgeDocument] = []
        for path_text in normalized_paths:
            stat = stat_local_kb_file(
                account_id=account.id,
                path=path_text,
                device_id=device,
                root=local_root,
            )
            if not stat.get("ok"):
                raise ValidateErrorException(
                    f"本机文件不可读（{stat.get('error') or '未知原因'}）：{path_text}"
                )
            if not stat.get("exists"):
                raise ValidateErrorException(f"本机文件不存在：{path_text}")
            if stat.get("is_dir"):
                raise ValidateErrorException(f"请选择文件而不是目录：{path_text}")
            # 空文件与本机导入同口径拒绝：0 字节素材无法解析，只会留下永远为空的记录
            if int(stat.get("size") or 0) <= 0:
                raise ValidateErrorException(f"本机文件内容为空：{path_text}")

            extension = path_text.rsplit(".", 1)[-1].lower() if "." in path_text else ""
            self._assert_media_type_allowed(knowledge_base, extension)
            mime_type = mimetypes.guess_type(path_text)[0] or "application/octet-stream"
            upload_file = self.create(
                UploadFile,
                account_id=account.id,
                name=Path(path_text).name or "本机文件",
                key=path_text,
                size=int(stat.get("size") or 0),
                extension=extension,
                mime_type=mime_type,
                hash="",
                storage_backend="desktop_local",
                device_id=device,
            )
            resolved_partition_id = self._resolve_document_partition(
                knowledge_base, partition_id
            )
            document = self.create(
                KnowledgeDocument,
                knowledge_base_id=knowledge_base.id,
                owner_account_id=account.id,
                name=upload_file.name,
                content_type="document",
                source_type=KnowledgeCreatedFrom.MANUAL_UPLOAD.value,
                source_id=str(upload_file.id),
                upload_file_id=upload_file.id,
                partition_id=resolved_partition_id,
                media_type=media_type_for_extension(extension),
                parse_profile={},
                metadata_={
                    "upload_file_id": str(upload_file.id),
                    "operation_context": OperationContext.USER.value,
                    "storage_location": StorageLocation.LOCAL.value,
                    "local_path": path_text,
                    "device_id": device,
                    "local_root": local_root,
                },
                character_count=0,
                status=DocumentStatus.WAITING.value,
            )
            self._dispatch_document_indexing(document.id, account)
            documents.append(document)
        return documents

    def _dispatch_document_indexing(self, document_id, account=None) -> bool:
        """异步派发文档索引（Celery 不可用时回退同步），返回是否异步派发成功。

        上传/分片/本机导入/成品入库都应立即返回，避免长视频 L1 解析
        阻塞 HTTP 请求；前端通过文档状态轮询看到进度。
        """
        try:
            from internal.context import has_app_context

            if getattr(self, "db", None) is None or not has_app_context():
                raise RuntimeError("缺少运行时上下文，无法派发 Celery")
            from internal.task.knowledge_indexing_tasks import build_document_task

            build_document_task.delay(
                str(document_id), str(getattr(account, "id", "") or "") or None
            )
            logger.info("文档索引已派发 Celery document_id=%s", document_id)
            return True
        except Exception:
            logger.warning(
                "文档索引 Celery 派发失败，回退同步执行 document_id=%s",
                document_id,
                exc_info=True,
            )
            self._get_knowledge_indexing_service().build_document(document_id, account)
            return False

    def create_document_from_upload_file(
            self,
            *,
            knowledge_base_id,
            upload_file: UploadFile,
            account: Account,
            partition_id=None,
            extra_metadata: dict | None = None,
            source_type: str = KnowledgeCreatedFrom.MANUAL_UPLOAD.value,
            reuse_existing_same_file: bool = False,
    ) -> KnowledgeDocument:
        """由已存在的 UploadFile 创建知识库文档并触发索引。

        用于分片上传完成后的建档；会做板块类型硬约束校验。
        """
        knowledge_base = self.get_accessible_base(knowledge_base_id, account)
        self._assert_not_render_output_base(knowledge_base)

        if reuse_existing_same_file:
            existing = (
                self.db.session.query(KnowledgeDocument)
                .filter(
                    KnowledgeDocument.knowledge_base_id == knowledge_base.id,
                    KnowledgeDocument.upload_file_id == upload_file.id,
                    KnowledgeDocument.owner_account_id == account.id,
                )
                .order_by(KnowledgeDocument.created_at.desc())
                .first()
            )
            if existing is not None:
                return existing

        extension = (upload_file.extension or "").lower()
        self._assert_media_type_allowed(knowledge_base, extension)
        media_type = media_type_for_extension(extension)

        # 空文件统一在此拒绝：普通上传在落存储前已拦，但分片上传/工具/媒体抓取
        # 也走这里建档，若尺寸为 0 仍会造出 completed/0 字符的空文档。
        if int(getattr(upload_file, "size", 0) or 0) <= 0:
            raise ValidateErrorException(
                "上传文件内容为空，请选择有内容的文件后再上传",
                {"file": ["文件内容为空"]},
            )

        resolved_partition_id = self._resolve_document_partition(
            knowledge_base, partition_id
        )
        document = self.create(
            KnowledgeDocument,
            knowledge_base_id=knowledge_base.id,
            owner_account_id=account.id,
            name=upload_file.name,
            content_type="document",
            source_type=source_type,
            source_id=str(upload_file.id),
            upload_file_id=upload_file.id,
            partition_id=resolved_partition_id,
            media_type=media_type,
            parse_profile={},
            metadata_={
                "upload_file_id": str(upload_file.id),
                "operation_context": OperationContext.USER.value,
                **dict(extra_metadata or {}),
            },
            character_count=0,
            status=DocumentStatus.WAITING.value,
        )

        self._dispatch_document_indexing(document.id, account)

        return document

    def store_generated_artifact(
        self,
        account: Account,
        upload_file: UploadFile,
        *,
        entry_id=None,
        name: str | None = None,
        force: bool = False,
    ) -> KnowledgeDocument | None:
        """把小钰生成产物收录进「我的资产」库（复用同一 UploadFile，不复制）。"""
        base = self.get_or_create_my_assets_base(account)
        settings = dict(getattr(base, "settings", None) or {})
        if not force and not bool(settings.get("auto_collect_artifacts", True)):
            return None
        existing = (
            self.db.session.query(KnowledgeDocument)
            .filter(
                KnowledgeDocument.knowledge_base_id == base.id,
                KnowledgeDocument.upload_file_id == upload_file.id,
                KnowledgeDocument.owner_account_id == account.id,
            )
            .order_by(KnowledgeDocument.created_at.desc())
            .first()
        )
        if existing is not None:
            return existing
        metadata = {
            "upload_file_id": str(upload_file.id),
            "operation_context": OperationContext.USER.value,
        }
        if entry_id is not None:
            metadata["file_center_entry_id"] = str(entry_id)
        extension = (getattr(upload_file, "extension", "") or "").lower()
        document = self.create(
            KnowledgeDocument,
            knowledge_base_id=base.id,
            owner_account_id=account.id,
            name=name or upload_file.name,
            content_type="document",
            source_type=KnowledgeCreatedFrom.AGENT_ARTIFACT.value,
            source_id=str(upload_file.id),
            upload_file_id=upload_file.id,
            partition_id=None,
            media_type=media_type_for_extension(extension),
            parse_profile={},
            metadata_=metadata,
            character_count=0,
            status=DocumentStatus.WAITING.value,
        )
        try:
            self._dispatch_document_indexing(document.id, account)
        except Exception:
            logging.warning(
                "我的资产产物索引派发失败 document_id=%s", document.id, exc_info=True
            )
        return document

    def backfill_my_assets(self, account: Account) -> dict:
        """把文件中心历史产物（source=artifact）补录进「我的资产」（幂等、忽略自动收录开关）。"""
        base = self.get_or_create_my_assets_base(account)
        entries = (
            self.db.session.query(FileCenterEntry)
            .filter(
                FileCenterEntry.account_id == account.id,
                FileCenterEntry.is_folder.is_(False),
                FileCenterEntry.source == "artifact",
                FileCenterEntry.upload_file_id.isnot(None),
            )
            .order_by(FileCenterEntry.created_at.asc())
            .all()
        )
        existing_upload_ids = {
            str(row[0])
            for row in self.db.session.query(KnowledgeDocument.upload_file_id)
            .filter(
                KnowledgeDocument.knowledge_base_id == base.id,
                KnowledgeDocument.owner_account_id == account.id,
                KnowledgeDocument.upload_file_id.isnot(None),
            )
            .all()
        }
        result = {"scanned": len(entries), "created": 0, "skipped": 0, "missing_source": 0}
        for entry in entries:
            upload_id_str = str(entry.upload_file_id)
            if upload_id_str in existing_upload_ids:
                result["skipped"] += 1
                continue
            upload_file = (
                self.db.session.query(UploadFile)
                .filter(
                    UploadFile.id == entry.upload_file_id,
                    UploadFile.account_id == account.id,
                )
                .one_or_none()
            )
            if upload_file is None:
                result["missing_source"] += 1
                continue
            document = self.store_generated_artifact(
                account,
                upload_file,
                entry_id=entry.id,
                name=entry.name,
                force=True,
            )
            if document is not None:
                existing_upload_ids.add(upload_id_str)
                result["created"] += 1
            else:
                result["skipped"] += 1
        return result

    def _store_local_desktop_artifact(
        self,
        *,
        account: Account,
        knowledge_base: KnowledgeBase,
        local_path: str,
        name: str,
        media_type: str,
        device_id: str,
        size_bytes: int,
    ) -> KnowledgeDocument:
        """登记「产物在用户电脑上」的文档记录（不传云端）。

        只建 `upload_file{storage_backend='desktop_local', key=本机绝对路径, device_id}`
        与文档记录（不触发云端索引——解析需要字节时按需从本机拉取，见 B3）。
        """
        path_text = str(local_path or "").strip()
        if not path_text:
            raise ValidateErrorException("本地库产物缺少本机路径，无法登记")
        extension = path_text.rsplit(".", 1)[-1].lower() if "." in path_text else ""
        upload_file = self.create(
            UploadFile,
            account_id=account.id,
            name=name,
            key=path_text,
            size=int(size_bytes or 0),
            extension=extension,
            mime_type="audio/mp4" if media_type == DocumentMediaType.AUDIO.value else "video/mp4",
            hash="",
            storage_backend="desktop_local",
            device_id=str(device_id or "").strip() or None,
        )
        document = self.create(
            KnowledgeDocument,
            knowledge_base_id=knowledge_base.id,
            owner_account_id=account.id,
            name=name,
            content_type="document",
            source_type=KnowledgeCreatedFrom.RENDER_OUTPUT.value,
            source_id=str(upload_file.id),
            upload_file_id=upload_file.id,
            partition_id=None,
            media_type=media_type,
            parse_profile={},
            metadata_={
                "upload_file_id": str(upload_file.id),
                "operation_context": OperationContext.USER.value,
                "storage_location": StorageLocation.LOCAL.value,
                "local_path": path_text,
                "device_id": str(device_id or ""),
                "local_root": str(getattr(knowledge_base, "local_root", "") or ""),
            },
            character_count=0,
            status=DocumentStatus.COMPLETED.value,
        )
        logger.info(
            "本地库产物已登记（未上传云端）kb=%s document=%s device=%s",
            knowledge_base.id,
            document.id,
            device_id,
        )
        return document

    def store_render_output(
        self,
        *,
        account: Account,
        video_path,
        name: str,
        base: KnowledgeBase | None = None,
        media_type: str = DocumentMediaType.VIDEO.value,
        device_local_path: str = "",
        device_id: str = "",
        size_bytes: int = 0,
    ) -> KnowledgeDocument:
        """把渲染/加工产物写入知识库并建索引（设计 §4）。

        这是**系统写入**路径，供渲染链路调用，因此**不**经过
        `_assert_not_render_output_base`（那条只拦用户手动上传）。

        `media_type` 决定素材类型标记：默认 video；**抽出的音频必须传 audio**
        （2026-10-13 实测缺陷：音频被标成 video，模型据此把音频当画面素材用，
        也看不出素材库里哪些是可作 BGM 的音频）。

        步骤：取/建目标库 → 文件落 COS → 建 KnowledgeDocument → 触发索引。
        索引不可省：不建索引的成品检索不到，「可复用」即落空。
        """
        path = Path(video_path)
        if not path.is_file():
            raise NotFoundException(f"渲染产物不存在：{path}")

        knowledge_base = base or self.get_or_create_render_output_base(account)

        # **本地库**（storage_location=local）：产物已生成在用户电脑上，直接登记本机路径，
        # **不上传云端**——这正是用户要的「存本地不占云端容量」；大文件（成片/草稿）也免去
        # 一次上传+一次下载。代价：文件只在设备上，解析需按需拉取、跨设备不可用。
        if (getattr(knowledge_base, "storage_location", "") or "cloud") == StorageLocation.LOCAL.value:
            return self._store_local_desktop_artifact(
                account=account,
                knowledge_base=knowledge_base,
                local_path=str(device_local_path or video_path),
                name=(name or path.stem),
                media_type=media_type,
                device_id=device_id,
                size_bytes=size_bytes,
            )

        content = path.read_bytes()
        # 成品是系统写入，按设计 §6.3 走「宽让」配额：剩余 > 0 即放行（允许溢出），
        # 避免因配额差一点让整轮渲染白干；恰好为 0 仍拒绝。
        mime_type = "audio/mp4" if media_type == DocumentMediaType.AUDIO.value else "video/mp4"
        upload_file = self._get_cos_service().upload_bytes(
            filename=path.name,
            content=content,
            account_id=account.id,
            mime_type=mime_type,
            allow_overflow=True,
        )

        document = self.create(
            KnowledgeDocument,
            knowledge_base_id=knowledge_base.id,
            owner_account_id=account.id,
            name=(name or path.stem),
            content_type="document",
            source_type=KnowledgeCreatedFrom.RENDER_OUTPUT.value,
            source_id=str(upload_file.id),
            upload_file_id=upload_file.id,
            partition_id=None,
            media_type=media_type,
            parse_profile={},
            metadata_={
                "upload_file_id": str(upload_file.id),
                "operation_context": OperationContext.USER.value,
            },
            character_count=0,
            status=DocumentStatus.WAITING.value,
        )

        self._dispatch_document_indexing(document.id, account)
        return document

    def build_output_artifact(self, document: KnowledgeDocument) -> dict:
        """把成品文档转成对话侧可播放的 artifact 载荷。

        为什么单独成方法：产物入库后需要「回给对话前端一个可播放地址」，
        而 store_render_output 的返回值（KnowledgeDocument）不含 URL，
        故在此按文档关联的 upload_file 生成访问地址。

        URL 生成**不传 download_name**：传了会带上
        `response-content-disposition: attachment`，浏览器会把视频当附件下载
        而不是内联播放——那正好与「成片预览」的目标相反。
        """
        upload_file = None
        upload_file_id = getattr(document, "upload_file_id", None)
        if upload_file_id:
            upload_file = self.db.session.query(UploadFile).filter(
                UploadFile.id == upload_file_id,
            ).one_or_none()
        if upload_file is None:
            return {}

        key = str(getattr(upload_file, "key", "") or "")
        if not key:
            return {}

        # **本地知识库**（desktop_local）：文件在用户电脑上，服务端**无法生成可访问 URL**——
        # 如实返回"本地文件"标记（含本机路径与设备），由前端/桌面端决定怎么呈现，
        # 而不是去存储代理里找一个不存在的后端（那会抛异常，把整条回填链路打断）。
        backend = (getattr(upload_file, "storage_backend", "") or "").strip()
        if backend == "desktop_local":
            return {
                "name": str(getattr(document, "name", "") or ""),
                "local": True,
                "local_path": key,
                "device_id": str(getattr(upload_file, "device_id", "") or ""),
                "size": int(getattr(upload_file, "size", 0) or 0),
                "mime_type": str(getattr(upload_file, "mime_type", "") or ""),
            }

        try:
            url = self._get_cos_service().get_file_url(key)
        except Exception:
            logging.warning(
                "成品访问地址生成失败 document_id=%s key=%s", document.id, key, exc_info=True,
            )
            return {}
        if not url:
            return {}

        name = str(getattr(document, "name", "") or "") or str(getattr(upload_file, "name", "") or "")
        artifact = {
            "id": str(document.id),
            "name": name,
            "url": url,
            "mime_type": str(getattr(upload_file, "mime_type", "") or "video/mp4"),
        }
        extension = str(getattr(upload_file, "extension", "") or "")
        if extension:
            artifact["extension"] = extension.lstrip(".")
        size = getattr(upload_file, "size", None)
        if size:
            try:
                artifact["size"] = int(size)
            except (TypeError, ValueError):
                pass
        return artifact

    @staticmethod
    def _assert_not_render_output_base(knowledge_base: KnowledgeBase) -> None:
        """成品库为系统托管，禁止任何手动上传（设计 §4.1）。

        系统自身的成品写入走 store_render_output()，不经此校验——
        本校验只拦「用户上传」这条路径。
        """
        created_from = getattr(knowledge_base, "created_from", None)
        if created_from in {
            KnowledgeCreatedFrom.RENDER_OUTPUT.value,
            KnowledgeCreatedFrom.MY_ASSETS.value,
        }:
            raise ForbiddenException(
                "该知识库为系统托管，不支持手动上传或加入素材，请在素材库中上传"
            )

    @staticmethod
    def _assert_media_type_allowed(knowledge_base: KnowledgeBase, extension: str) -> None:
        """板块类型硬约束：扩展名必须属于该板块允许的媒体类型。

        板块 base_type 为空时视为 mixed（兼容存量库）；扩展名为空时不拦截。
        """
        normalized = (extension or "").strip().lower()
        if not normalized:
            return
        base_type = getattr(knowledge_base, "base_type", None) or KnowledgeBaseType.MIXED.value
        allowed = allowed_extensions_for_base_type(base_type)
        if normalized not in allowed:
            raise ValidateErrorException(
                f"当前知识库不允许上传 .{normalized} 文件",
                {
                    "file": [
                        f"板块类型 {base_type} 允许的扩展名：{'/'.join(allowed)}",
                        "如需在同一库混放视频/音频/图片素材（剪辑素材、BGM、贴纸/画中画），"
                        "请改用 mixed（混合）板块的知识库，或新建混合库后再上传。",
                    ]
                },
            )

    def assert_upload_allowed(self, knowledge_base_id, extension: str, account: Account) -> KnowledgeBase:
        """预校验某扩展名能否上传到指定知识库；不合格抛 ValidateErrorException。

        供分片上传在合并前预校验使用，避免先落盘后拒绝造成的浪费与残留。
        """
        knowledge_base = self.get_accessible_base(knowledge_base_id, account)
        self._assert_not_render_output_base(knowledge_base)
        if (getattr(knowledge_base, "storage_location", "") or "cloud") == StorageLocation.LOCAL.value:
            raise ValidateErrorException(
                "本机知识库请使用桌面客户端「从本机导入」；分片/直传只支持云端库"
            )
        self._assert_media_type_allowed(knowledge_base, extension)
        return knowledge_base

    def trigger_document_l2(
            self,
            knowledge_base_id: UUID,
            document_id: UUID,
            account: Account,
            start_sec: float | None = None,
            end_sec: float | None = None,
    ) -> dict:
        """按需触发某素材的 L2 深度解析（用户显式要求）。

        L1 上传即跑、保证素材「能被找到」；L2 逐帧视觉详述最贵，故**只在显式要求时触发**，
        不做定时轮询。派发走 Celery，不可用时回退同步执行，避免请求静默丢失。

        `start_sec` / `end_sec` 均给出时按显式区间密抽（规格 §2「A+B」）；
        缺省时由 L1 命中帧的 `time_offset` 自动推导窗口。

        校验顺序与 `get_document_detail` 一致：先校验知识库归属，再校验文档是否属于该库，
        防止越权触发他人素材的付费解析。
        """
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.查询文档并校验归属
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")

        # 3.触发前置校验（单一权威，与任务层共用）：上一次仍在跑时立刻返回 409，
        #   避免「接口返回已触发、任务实际被 worker 拒绝」的静默失败。
        from .knowledge_indexing_service import ensure_l2_triggerable

        ensure_l2_triggerable(getattr(document, "parse_profile", None), document.id)

        # 4.派发 L2 任务（Celery 优先，不可用时同步兜底）
        return self._dispatch_document_l2(
            document.id, start_sec=start_sec, end_sec=end_sec
        )

    def reparse_document(self, knowledge_base_id, document_id, account) -> dict:
        """重新解析失败的文档（2026-11-24 I-021）。

        背景：解析失败只在列表显示「处理失败」，没有原因也没有重试入口，用户只能
        删掉重传。这里复用现有索引链路（build_document_task）重跑一次：
        - 只允许 ``status=error``（真失败）或 ``waiting``（任务丢失/卡在队列）的文档；
          解析中的文档返回 409，避免并发写分段；
        - 重置 status=waiting、清空 error（任务内部会切到 parsing→completed/error）；
        - Celery 不可用时回退同步，保证请求不会静默丢弃。
        - **归属校验**：必须属于当前账号的 user_content 知识库（此前只校验
          document 属于该 KB、不校验 KB 归属，且错误地从 knowledge_entity 导入
          DocumentStatus 导致首行必抛 ImportError）。
        """
        self.get_user_content_base(knowledge_base_id, account)
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")
        status_value = str(getattr(document, "status", "") or "")
        if status_value not in (
            DocumentStatus.COMPLETED.value,
            DocumentStatus.ERROR.value,
            DocumentStatus.WAITING.value,
        ):
            raise FailException("该文档正在处理中，请稍后再试")
        meta = getattr(document, "metadata_", None) or {}
        entry = None
        raw_entry_id = meta.get("file_center_entry_id")
        if raw_entry_id:
            try:
                entry = (
                    self.db.session.query(FileCenterEntry)
                    .filter(
                        FileCenterEntry.id == UUID(str(raw_entry_id)),
                        FileCenterEntry.account_id == account.id,
                    )
                    .one_or_none()
                )
            except (TypeError, ValueError):
                entry = None
        if entry is None and document.upload_file_id is not None:
            entry = (
                self.db.session.query(FileCenterEntry)
                .filter(
                    FileCenterEntry.account_id == account.id,
                    or_(
                        FileCenterEntry.upload_file_id == document.upload_file_id,
                        FileCenterEntry.original_upload_file_id == document.upload_file_id,
                    ),
                )
                .first()
            )
        outdated = bool(
            entry is not None
            and entry.upload_file_id is not None
            and str(entry.upload_file_id) != str(document.upload_file_id)
        )
        if outdated:
            old_upload_id = document.upload_file_id
            new_upload_id = entry.upload_file_id
            metadata = dict(meta)
            metadata["upload_file_id"] = str(new_upload_id)
            metadata["file_center_entry_id"] = str(entry.id)
            self.update(
                document,
                upload_file_id=new_upload_id,
                source_id=str(new_upload_id),
                metadata_=metadata,
                status=DocumentStatus.WAITING.value,
                error="",
            )
            try:
                from app.http.module import injector
                from internal.service.file_center_service import FileCenterService

                injector.get(FileCenterService).purge_unreferenced_upload_file(
                    account.id, old_upload_id
                )
            except Exception:
                logging.warning(
                    "清理过期旧版本失败 document_id=%s", document_id, exc_info=True
                )
        else:
            if status_value not in (
                DocumentStatus.ERROR.value,
                DocumentStatus.WAITING.value,
            ):
                raise FailException("该文档正在处理中或已完成，无需重新解析")
            self.update(document, status=DocumentStatus.WAITING.value, error="")
        try:
            from internal.task.knowledge_indexing_tasks import build_document_task

            build_document_task.delay(str(document_id), str(getattr(account, "id", "") or ""))
            logging.info("重新解析已派发 Celery document_id=%s", document_id)
            dispatched = True
        except Exception:
            logging.warning(
                "重新解析派发 Celery 失败，回退同步执行 document_id=%s",
                document_id,
                exc_info=True,
            )
            self._get_knowledge_indexing_service().build_document(document_id, account)
            dispatched = False
        return {"document_id": str(document_id), "dispatched": dispatched}

    def _dispatch_document_l2(
        self, document_id, *, start_sec: float | None = None, end_sec: float | None = None
    ) -> dict:
        """派发 L2 深度解析：优先 Celery 后台执行，不可用时回退同步，保证解析不丢失。"""
        try:
            from internal.task.knowledge_l2_tasks import build_document_l2_task

            build_document_l2_task.delay(
                str(document_id), start_sec=start_sec, end_sec=end_sec
            )
            logging.info("L2 深度解析已派发 Celery document_id=%s", document_id)
            return {"document_id": str(document_id), "dispatched": True}
        except Exception:
            logging.warning(
                "L2 派发 Celery 失败，回退同步执行 document_id=%s", document_id, exc_info=True,
            )
            return self._get_knowledge_indexing_service().build_document_l2(
                document_id, start_sec=start_sec, end_sec=end_sec
            )

    def _get_cos_service(self):
        from .cos_service import CosService
        return current_app.injector.get(CosService)

    def _get_knowledge_indexing_service(self):
        from .knowledge_indexing_service import KnowledgeIndexingService
        return current_app.injector.get(KnowledgeIndexingService)

    def _get_knowledge_vector_service(self):
        """延迟获取知识库向量服务，避免循环依赖"""
        from .knowledge_vector_service import KnowledgeVectorService
        return current_app.injector.get(KnowledgeVectorService)

    # ==================== Embedding 模型自动选择 ====================

    # 主维度优先：所有用户知识库优先绑定 1536 维模型，便于运维和存储压缩
    PRIMARY_EMBEDDING_DIMENSION = 1536

    def auto_select_embedding_model(self):
        """自动为新建知识库选择最优 embedding 模型。

        选择策略（按优先级）：
            1. 维度优先：优先 1536 维（主维度），其他维度按与 1536 的距离升序
            2. 同维度内：按 provider 健康度排序
               - 该 provider 下所有 active keys 的 failure_count 总和（升序）
               - 该 provider 下所有 active keys 的 used_credits 总和（升序，负载均衡）
               - ResourcePoolConfig.priority（降序，优先级高者优先）
            3. 必须有至少一条 active 状态的 API key

        Returns:
            ResourcePoolConfig 实例

        Raises:
            FailException: 系统无可用 embedding 模型
        """
        from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig

        # 1. 查询所有 active embedding 模型
        models = (
            self.db.session.query(ResourcePoolConfig)
            .filter_by(model_type="embedding", status="active")
            .all()
        )
        if not models:
            raise FailException("系统无可用 embedding 模型，请联系管理员在后台配置")

        # 2. 聚合每个 provider 的 active key 健康度
        providers = {m.provider for m in models}
        provider_health: dict[str, tuple[int, float]] = {}
        for provider in providers:
            row = (
                self.db.session.query(
                    func.coalesce(func.sum(ModelKeyConfig.failure_count), 0).label("total_failure"),
                    func.coalesce(func.sum(ModelKeyConfig.used_credits), 0).label("total_used"),
                )
                .filter(
                    ModelKeyConfig.provider == provider,
                    ModelKeyConfig.status == "active",
                )
                .one()
            )
            provider_health[provider] = (int(row.total_failure or 0), float(row.total_used or 0))

        # 3. 过滤掉无 active key 的模型
        candidates = [m for m in models if m.provider in provider_health]
        if not candidates:
            raise FailException("系统 embedding 模型无可用 API key，请联系管理员配置")

        # 4. 排序：维度优先 + 健康度
        def sort_key(m):
            failure, used = provider_health.get(m.provider, (float("inf"), float("inf")))
            dim = int(m.embedding_dimension or 0)
            # 维度优先级：1536=0，其他按距离 1536 的绝对值
            dim_distance = 0 if dim == self.PRIMARY_EMBEDDING_DIMENSION else abs(dim - self.PRIMARY_EMBEDDING_DIMENSION)
            # 返回元组：维度距离, failure, used, -priority
            return (dim_distance, failure, used, -int(m.priority or 0))

        candidates.sort(key=sort_key)
        return candidates[0]

    # ==================== 用户端 user_content 知识库管理接口 ====================

    def create_user_content_base_with_req(self, req: CreateKnowledgeBaseReq, account: Account) -> KnowledgeBase:
        """根据请求创建用户内容知识库（含板块类型、分区模式与图标设置）"""
        # 1.创建知识库基础记录
        # req 可能是 wtforms 表单，也可能是路由层构造的 SimpleNamespace，故用 _req_value 安全取值
        knowledge_base = self.create_user_content_base(
            name=req.name.data,
            account=account,
            description=req.description.data or "",
            base_type=self._req_value(req, "base_type", KnowledgeBaseType.MIXED.value),
            partition_mode=self._req_value(req, "partition_mode", PartitionMode.NONE.value),
            storage_location=self._req_value(req, "storage_location", StorageLocation.CLOUD.value),
            # 本地库归属设备与自定义目录（2026-10-17 用户设计；设备为空时路由层已拒绝）
            local_device_id=self._req_value(req, "local_device_id", ""),
            local_root=self._req_value(req, "local_root", ""),
        )

        # 2.将图标 URL 写入 settings JSONB 字段
        settings = dict(knowledge_base.settings or {})
        settings["icon"] = req.icon.data

        # 3.自动选择 embedding 模型（用户不能自选，由系统按维度优先+健康度选择）
        selected_model = self.auto_select_embedding_model()

        self.update(knowledge_base, settings=settings, embedding_model_id=selected_model.id)

        return knowledge_base

    @staticmethod
    def _req_value(req, field: str, default: str) -> str:
        """从请求对象安全取字段值（兼容 wtforms 的 .data 与 SimpleNamespace 裸值）。"""
        raw = getattr(req, field, None)
        if raw is None:
            return default
        value = getattr(raw, "data", raw)
        return value or default

    @staticmethod
    def _req_optional(req, field: str):
        """取**可选**字段：未提供（属性缺失或 None）返回 None，保留 False / "" 等假值。

        与 `_req_value` 的区别：后者用 `value or default` 合并，会把 False 吞成默认值，
        不适合 enabled 这类布尔可选字段。
        """
        raw = getattr(req, field, None)
        if raw is None:
            return None
        return getattr(raw, "data", raw)

    def list_user_content_bases(
            self,
            req: GetKnowledgeBasesWithPageReq,
            account: Account,
            requester_device_id: str = "",
    ) -> tuple[list[KnowledgeBase], Paginator]:
        """分页查询当前用户的 user_content 知识库列表。

        **设备可见性（2026-10-17 用户设计）**：本地库 = 设备私有——只列给
        「请求方设备 == 库归属设备」；云端库全设备可见。requester_device_id 为空
        （web/手机等无本机身份）时本地库一律不列出（"换设备看不到"）。
        Agent 侧不走本方法（工具直查，可跨设备访问——"手机控制本机"场景）。
        """
        # 1.构建分页查询器
        paginator = Paginator(db=self.db, req=req)

        # 2.构建筛选条件：归属当前用户 + scope 为 user_content
        filters = [
            KnowledgeBase.owner_account_id == account.id,
            KnowledgeBase.knowledge_scope == KnowledgeScope.USER_CONTENT.value,
        ]
        # 2.1 设备可见性过滤：云端放行；本地库须归属设备精确匹配——**空设备
        # （web/手机）不放行任何本地库**（含归属为空的遗留库，避免 `== ''` 误匹配）
        device = str(requester_device_id or "").strip()
        if device:
            filters.append(
                or_(
                    KnowledgeBase.storage_location != StorageLocation.LOCAL.value,
                    KnowledgeBase.local_device_id == device,
                )
            )
        else:
            filters.append(KnowledgeBase.storage_location != StorageLocation.LOCAL.value)
        if req.search_word.data:
            filters.append(
                KnowledgeBase.name.ilike(f"%{escape_like_pattern(req.search_word.data)}%")
            )

        # 3.执行分页查询
        knowledge_bases = paginator.paginate(
            self.db.session.query(KnowledgeBase).filter(*filters).order_by(desc("created_at"))
        )

        # 4.为每条知识库补充 document_count 和 character_count 动态字段
        for kb in knowledge_bases:
            self._fill_base_stats(kb)
        self._fill_base_tags(knowledge_bases)

        return knowledge_bases, paginator

    def get_user_content_base_detail(self, knowledge_base_id: UUID, account: Account) -> KnowledgeBase:
        """获取知识库详情（含动态统计字段）"""
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)
        self._fill_base_stats(knowledge_base)
        self._fill_base_tags([knowledge_base])
        return knowledge_base

    def _fill_base_tags(self, knowledge_bases: list[KnowledgeBase]) -> None:
        """批量补充知识库板块级标签（供列表/详情展示与编辑）。"""
        bases = [kb for kb in knowledge_bases if getattr(kb, "id", None) is not None]
        if not bases:
            return
        try:
            base_ids = [kb.id for kb in bases]
            rows = (
                self.db.session.query(KnowledgeBaseTag.knowledge_base_id, Tag)
                .join(Tag, Tag.id == KnowledgeBaseTag.tag_id)
                .filter(KnowledgeBaseTag.knowledge_base_id.in_(base_ids))
                .order_by(KnowledgeBaseTag.created_at.asc())
                .all()
            )
        except Exception:
            logger.debug("补充知识库标签失败，忽略", exc_info=True)
            for kb in bases:
                setattr(kb, "tags", [])
            return
        tags_by_base: dict[str, list[dict[str, str]]] = {}
        for base_id, tag in rows:
            if tag is None:
                continue
            tags_by_base.setdefault(str(base_id), []).append(
                {"id": str(tag.id), "name": str(tag.name or "")}
            )
        for kb in bases:
            setattr(kb, "tags", tags_by_base.get(str(kb.id), []))

    def update_user_content_base(
            self,
            knowledge_base_id: UUID,
            req: UpdateKnowledgeBaseReq,
            account: Account,
    ) -> KnowledgeBase:
        """更新 user_content 知识库的名称/描述/图标

        注意：embedding_model_id 不允许用户端修改，避免维度错位导致整个知识库向量失效。
        如需切换 embedding 模型，需 admin 端通过同维度切换接口操作。
        """
        # 1.校验知识库归属
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)

        # 2.名称校验（与创建同一入口）：空名/纯空白/超长/控制字符一律业务校验失败
        name = self.normalize_base_name(req.name.data)

        # 3.校验同名知识库（排除自身）
        duplicated = self.db.session.query(KnowledgeBase).filter(
            KnowledgeBase.owner_account_id == account.id,
            KnowledgeBase.knowledge_scope == KnowledgeScope.USER_CONTENT.value,
            KnowledgeBase.name == name,
            KnowledgeBase.id != knowledge_base_id,
        ).one_or_none()
        if duplicated is not None:
            raise ValidateErrorException(f"该知识库名称{name}已存在，请修改")

        # 4.合并 settings 并写入图标
        settings = dict(knowledge_base.settings or {})
        settings["icon"] = req.icon.data

        # 5.更新基础字段（不修改 embedding_model_id）
        # 存储位置允许建后切换：**只影响后续产物落点**，不搬既有文件
        # （切到本地后旧云端文件仍在云端；切回云端后本地文件仍需用户自行处理）。
        update_fields: dict = {
            "name": name,
            "description": req.description.data or "",
            "settings": settings,
        }
        auto_collect = self._req_optional(req, "auto_collect_artifacts")
        if auto_collect is not None:
            if str(getattr(knowledge_base, "created_from", "") or "") != (
                KnowledgeCreatedFrom.MY_ASSETS.value
            ):
                raise ValidateErrorException("只有「我的资产」支持自动收录开关")
            settings["auto_collect_artifacts"] = bool(auto_collect)
            update_fields["settings"] = settings
        enabled = self._req_optional(req, "enabled")
        if enabled is not None:
            update_fields["enabled"] = bool(enabled)
        requested_location = self._req_value(req, "storage_location", "")
        if requested_location in {member.value for member in StorageLocation}:
            update_fields["storage_location"] = requested_location
        self.update(knowledge_base, **update_fields)

        return knowledge_base

    def delete_user_content_base(self, knowledge_base_id: UUID, account: Account, *, retention_days: int | None = None, agent_id=None) -> KnowledgeBase:
        """删除 user_content 知识库：进入回收站（默认留存 30 天），用户/管理员可在回收站恢复。

        用户删除后资源立即从当前账号视角消失，底层存储文件在留存期内保留，
        由回收站定时任务在留存期结束后统一销毁。
        """
        # 1.校验知识库归属
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)
        if str(getattr(knowledge_base, "created_from", "") or "") == (
            KnowledgeCreatedFrom.MY_ASSETS.value
        ):
            raise ValidateErrorException(
                "「我的资产」是系统托管知识库，不支持删除；可在库内删除素材或关闭自动收录"
            )

        # 2.写入回收站并物理删除原记录（文档/分段/向量/上传文件记录一并清理）
        try:
            from internal.service.recycle_bin_service import RecycleBinService
            deleted = RecycleBinService().delete_resource(
                resource_type="knowledge_base",
                resource_id=knowledge_base.id,
                resource_key=str(knowledge_base.id),
                resource_name=knowledge_base.name,
                deleted_by=account.id,
                deleted_by_type="agent" if agent_id else "user",
                retention_days=retention_days,
                agent_id=agent_id,
            )
        except Exception as e:
            logging.exception(
                "删除知识库失败 knowledge_base_id=%s, 错误: %s",
                knowledge_base_id, str(e),
            )
            raise FailException("删除知识库失败，请稍后重试")
        if not deleted:
            raise NotFoundException("知识库不存在，请核实后重试")

        # 路由层据此提示“单条超过回收站上限、已直接永久删除”
        knowledge_base.recycle_delete_result = deleted
        return knowledge_base

    @staticmethod
    def _hit_retrieval_filter(req):
        """把召回测试请求里的 score 转成检索过滤阈值（0/None 视为不限）。"""
        raw = getattr(getattr(req, "score", None), "data", getattr(req, "score", None))
        try:
            threshold = float(raw) if raw is not None else None
        except (TypeError, ValueError):
            threshold = None
        if threshold is None or threshold <= 0:
            return None
        from internal.service.retrieval_service import RetrievalFilter

        return RetrievalFilter(score_threshold=min(threshold, 0.99))

    def hit_test(self, knowledge_base_id: UUID, req: HitReq, account: Account) -> list[dict]:
        """对 user_content 知识库执行召回测试"""
        # 1.校验知识库归属
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)

        # 2.调用检索服务执行检索（限定 user_content scope；score 阈值真实生效）
        lc_documents = self.retrieval_service.search_in_knowledge_base(
            knowledge_base_ids=[knowledge_base.id],
            query=req.query.data,
            account_id=account.id,
            k=req.k.data,
            retrieval_strategy=req.retrieval_strategy.data,
            knowledge_scope=KnowledgeScope.USER_CONTENT.value,
            retrieval_filter=self._hit_retrieval_filter(req),
        )

        # 3.组装响应数据
        return self._build_hit_result(lc_documents)

    @staticmethod
    def resolve_hit_score(lc_document) -> float:
        """把检索链路 metadata 里的 score 归一化为**可解释**的展示分数。

        - 语义/混合命中：直接用向量相似度（rerank 已覆盖时也是 rerank 分）；
        - 全文检索命中：关键词精确命中但无向量距离（retrieval_service 该分支
          metadata score 恒为 0），给固定基础分，避免「命中却 0 分」被误读为不相关；
        - 缺失/非法分数视为 0，不抛异常（响应组装不得因脏 metadata 中断）。
        """
        metadata = getattr(lc_document, "metadata", None) or {}
        try:
            score = float(metadata.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        if score > 0:
            return score
        if metadata.get("retrieval") == "full_text":
            return FULL_TEXT_HIT_BASE_SCORE
        return score

    def _build_hit_result(self, lc_documents) -> list[dict]:
        """将检索结果组装为命中测试响应数据（按检索顺序排序片段并携带匹配分数）"""
        # 1.提取 segment_id 列表并查询对应的片段与文档信息
        segment_id_list = [
            str(lc_document.metadata.get("segment_id"))
            for lc_document in lc_documents
            if lc_document.metadata.get("segment_id")
        ]
        if not segment_id_list:
            return []

        segments = self.db.session.query(KnowledgeSegment).filter(
            KnowledgeSegment.id.in_(segment_id_list),
        ).all()
        segment_dict = {str(segment.id): segment for segment in segments}

        # 2.按检索结果顺序排序片段
        sorted_segments = [
            segment_dict[str(lc_document.metadata["segment_id"])]
            for lc_document in lc_documents
            if str(lc_document.metadata["segment_id"]) in segment_dict
        ]

        # 3.组装响应数据
        hit_by_segment_id = {
            str(lc_document.metadata.get("segment_id", "")): lc_document
            for lc_document in lc_documents
        }
        hit_result = []
        for segment in sorted_segments:
            document = segment.knowledge_document
            score = self.resolve_hit_score(hit_by_segment_id.get(str(segment.id)))
            hit_result.append({
                "id": segment.id,
                "document": {
                    "id": document.id,
                    "name": document.name,
                    "extension": "",
                    "mime_type": "",
                },
                "knowledge_base_id": segment.knowledge_base_id,
                "score": score,
                "position": segment.position,
                "content": segment.content,
                "keywords": segment.keywords or [],
                "character_count": segment.character_count,
                "token_count": segment.token_count,
                "hit_count": segment.hit_count,
                "enabled": segment.enabled,
                "disabled_at": 0,
                "status": segment.status,
                "error": "",
                "updated_at": datetime_to_timestamp(segment.updated_at),
                "created_at": datetime_to_timestamp(segment.created_at),
            })

        return hit_result

    def get_documents_with_page(
            self,
            knowledge_base_id: UUID,
            req: GetKnowledgeDocumentsWithPageReq,
            account: Account,
    ) -> tuple[list[KnowledgeDocument], Paginator]:
        """分页获取知识库下的文档列表"""
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.构建分页查询器
        paginator = Paginator(db=self.db, req=req)

        # 3.构建筛选条件
        filters = [KnowledgeDocument.knowledge_base_id == knowledge_base_id]
        if req.search_word.data:
            filters.append(
                KnowledgeDocument.name.ilike(f"%{escape_like_pattern(req.search_word.data)}%")
            )
        partition_id = getattr(getattr(req, "partition_id", None), "data", None)
        if partition_id:
            filters.append(KnowledgeDocument.partition_id == partition_id)
        status_value = str(getattr(getattr(req, "status", None), "data", "") or "").strip()
        if status_value:
            filters.append(KnowledgeDocument.status == status_value)
        media_type_value = str(
            getattr(getattr(req, "media_type", None), "data", "") or ""
        ).strip()
        if media_type_value:
            filters.append(KnowledgeDocument.media_type == media_type_value)
        image_group_value = str(
            getattr(getattr(req, "image_group_id", None), "data", "") or ""
        ).strip()
        if image_group_value:
            try:
                group_uuid = UUID(image_group_value)
            except (TypeError, ValueError):
                group_uuid = None
            if group_uuid is not None:
                group_doc_ids = self.db.session.query(
                    KnowledgeImageGroupItem.knowledge_document_id
                ).filter(
                    KnowledgeImageGroupItem.knowledge_base_id == knowledge_base_id,
                    KnowledgeImageGroupItem.group_id == group_uuid,
                )
                filters.append(KnowledgeDocument.id.in_(group_doc_ids))

        # 4.执行分页查询
        documents = paginator.paginate(
            self.db.session.query(KnowledgeDocument).filter(*filters).order_by(desc("created_at"))
        )

        # 5.为每个文档补充 segment_count 动态字段
        for document in documents:
            segment_count = self.db.session.query(func.count(KnowledgeSegment.id)).filter(
                KnowledgeSegment.knowledge_document_id == document.id,
            ).scalar() or 0
            setattr(document, "segment_count", segment_count)

        # 6.为每个文档注入预览字段（缩略图 / 播放直链）
        self._enrich_document_previews(documents)
        self._enrich_document_source_state(documents, account)

        return documents, paginator

    def _enrich_document_source_state(self, documents, account) -> None:
        """注入来源整理记录 / 版本过期状态（列表与详情共用）。"""
        if not documents:
            return
        entry_ids = set()
        upload_ids = []
        for doc in documents:
            meta = getattr(doc, "metadata_", None) or {}
            raw_entry_id = meta.get("file_center_entry_id")
            if raw_entry_id:
                try:
                    entry_ids.add(UUID(str(raw_entry_id)))
                except (TypeError, ValueError):
                    pass
            if doc.upload_file_id:
                upload_ids.append(doc.upload_file_id)
        from internal.service.upload_file_service import collect_asset_profiles

        profiles = collect_asset_profiles(
            account.id,
            upload_ids,
            entry_ids=list(entry_ids),
            session=self.db.session,
        )
        by_id = profiles["entries_by_id"]
        by_upload = {}
        for upload_key, info in profiles["by_upload"].items():
            entries = info["file_center_entries"]
            if not entries:
                continue
            chosen = next(
                (item for item in entries if item.get("role") == "current"),
                entries[0],
            )
            by_upload[upload_key] = chosen
        for doc in documents:
            meta = getattr(doc, "metadata_", None) or {}
            entry = by_id.get(str(meta.get("file_center_entry_id") or ""))
            if entry is None and doc.upload_file_id is not None:
                entry = by_upload.get(str(doc.upload_file_id))
            latest_id = str(entry.get("upload_file_id") or "") if entry else ""
            outdated = bool(entry and latest_id and str(doc.upload_file_id) != latest_id)
            setattr(doc, "source_entry_id", str(entry.get("entry_id") or "") if entry else "")
            setattr(doc, "source_outdated", outdated)
            setattr(
                doc,
                "source_latest_upload_file_id",
                latest_id if outdated else str(doc.upload_file_id or ""),
            )

    def _enrich_document_previews(self, documents: list[KnowledgeDocument]) -> None:
        """给文档注入预览字段（frame_url 缩略图 / playback_url 视频播放地址）。

        数据源：分段的 `metadata->>'frame_url'`（COS key，需签名）与文档关联的
        `upload_file.key`（成品播放直链）。注入发生在 schema 序列化之前，schema 用
        getattr 读取，与既有 segment_count 注入同款模式。
        """
        if not documents:
            return
        cos_service = self._get_cos_service()
        doc_ids = [document.id for document in documents]

        frame_rows = (
            self.db.session.query(
                KnowledgeSegment.knowledge_document_id,
                KnowledgeSegment.metadata_["frame_url"].astext,
            )
            .filter(
                KnowledgeSegment.knowledge_document_id.in_(doc_ids),
                KnowledgeSegment.metadata_["frame_url"].astext != "",
            )
            .order_by(KnowledgeSegment.knowledge_document_id, KnowledgeSegment.position)
            .distinct(KnowledgeSegment.knowledge_document_id)
            .all()
        )
        frame_urls: dict[str, str] = {}
        for doc_id, key in frame_rows:
            try:
                url = cos_service.get_file_url(str(key))
            except Exception:
                logging.warning(
                    "帧缩略图地址生成失败 document_id=%s key=%s", doc_id, key, exc_info=True,
                )
                continue
            if url:
                frame_urls[str(doc_id)] = url

        upload_ids = [
            document.upload_file_id
            for document in documents
            if document.media_type == DocumentMediaType.VIDEO.value
            and document.upload_file_id
        ]
        uploads: dict[str, UploadFile] = {}
        if upload_ids:
            upload_rows = (
                self.db.session.query(UploadFile)
                .filter(UploadFile.id.in_(upload_ids))
                .all()
            )
            uploads = {str(row.id): row for row in upload_rows}

        for document in documents:
            setattr(document, "frame_url", frame_urls.get(str(document.id), ""))
            playback_url = ""
            upload = uploads.get(str(document.upload_file_id or ""))
            if upload is not None:
                key = str(getattr(upload, "key", "") or "")
                # 本地知识库：文件在用户电脑上，服务端给不出播放直链——跳过（不报错刷日志），
                # 由前端按 storage_location 呈现"本地文件"
                backend = (getattr(upload, "storage_backend", "") or "").strip()
                if key and backend != "desktop_local":
                    try:
                        playback_url = cos_service.get_file_url(key) or ""
                    except Exception:
                        logging.warning(
                            "播放直链生成失败 document_id=%s key=%s", document.id, key, exc_info=True,
                        )
                        playback_url = ""
            setattr(document, "playback_url", playback_url)

    def _enrich_segment_previews(self, segments: list[KnowledgeSegment]) -> None:
        """给分段注入预览字段（frame_url 缩略图 / 时间线元数据透出）。

        数据源：分段自身的 `metadata` JSONB——视觉时间线分段写入
        `source=vision_timeline`、`start_sec`/`end_sec`、`frame_url`（COS key）、
        `speech_text`。frame_url 需签名后注入，其余字段原样透出。
        """
        if not segments:
            return
        cos_service = self._get_cos_service()
        for segment in segments:
            metadata = getattr(segment, "metadata_", None) or {}
            key = str(metadata.get("frame_url", "") or "")
            frame_url = ""
            if key:
                try:
                    frame_url = cos_service.get_file_url(key) or ""
                except Exception:
                    logging.warning(
                        "分段帧缩略图地址生成失败 segment_id=%s key=%s",
                        getattr(segment, "id", None),
                        key,
                        exc_info=True,
                    )
                    frame_url = ""
            setattr(segment, "frame_url", frame_url)
            setattr(segment, "start_sec", float(metadata.get("start_sec", 0.0) or 0.0))
            setattr(segment, "end_sec", float(metadata.get("end_sec", 0.0) or 0.0))
            setattr(segment, "source", str(metadata.get("source", "") or ""))
            setattr(segment, "speech_text", str(metadata.get("speech_text", "") or ""))
            setattr(segment, "speaker", str(metadata.get("speaker", "") or ""))
            speaker_index = metadata.get("speaker_index")
            try:
                parsed_speaker_index = int(speaker_index) if speaker_index is not None else None
            except (TypeError, ValueError):
                parsed_speaker_index = None
            setattr(segment, "speaker_index", parsed_speaker_index)
            setattr(segment, "ocr_blocks", metadata.get("ocr_blocks") or [])
            setattr(segment, "ocr_text", str(metadata.get("ocr_text", "") or ""))
            setattr(segment, "image_width", int(metadata.get("image_width", 0) or 0))
            setattr(segment, "image_height", int(metadata.get("image_height", 0) or 0))

    def get_document_detail(
            self,
            knowledge_base_id: UUID,
            document_id: UUID,
            account: Account,
    ) -> KnowledgeDocument:
        """获取知识库下指定文档的详情"""
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.查询文档并校验归属
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")

        # 3.补充 segment_count 动态字段
        segment_count = self.db.session.query(func.count(KnowledgeSegment.id)).filter(
            KnowledgeSegment.knowledge_document_id == document.id,
        ).scalar() or 0
        setattr(document, "segment_count", segment_count)

        # 4.补充预览字段（缩略图 / 播放直链）
        self._enrich_document_previews([document])
        self._enrich_document_source_state([document], account)

        return document

    def delete_document(
            self,
            knowledge_base_id: UUID,
            document_id: UUID,
            account: Account,
            *,
            retention_days: int | None = None,
            agent_id=None,
    ) -> KnowledgeDocument:
        """删除知识库下指定文档：进入回收站（默认留存 30 天），用户/管理员可在回收站恢复。"""
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.查询文档并校验归属
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")

        # 3.写入回收站并物理删除原记录（向量/分段/文档/上传文件记录一并清理；
        #    底层存储对象在留存期结束后由回收站定时任务统一销毁，留存期内可恢复）
        try:
            from internal.service.recycle_bin_service import RecycleBinService
            deleted = RecycleBinService().delete_resource(
                resource_type="knowledge_document",
                resource_id=document.id,
                resource_key=str(document.id),
                resource_name=document.name,
                deleted_by=account.id,
                deleted_by_type="agent" if agent_id else "user",
                retention_days=retention_days,
                agent_id=agent_id,
            )
        except Exception as e:
            logging.exception(
                "删除知识库文档失败 document_id=%s, 错误: %s",
                document_id, str(e),
            )
            raise FailException("删除文档失败，请稍后重试")
        if not deleted:
            raise NotFoundException("该文档不存在，请核实后重试")

        # 路由层据此提示“单条超过回收站上限、已直接永久删除”
        document.recycle_delete_result = deleted
        return document

    def _upload_file_referenced_elsewhere(self, upload_file_id, *, exclude_document_id=None) -> bool:
        """物理文件是否仍被文件中心（当前/原始快照）或其他知识文档引用。"""
        from internal.service.upload_file_service import collect_upload_file_references

        refs = collect_upload_file_references(
            [upload_file_id],
            session=self.db.session,
            exclude_knowledge_document_ids=(
                [exclude_document_id] if exclude_document_id is not None else None
            ),
        )
        return bool(refs.get(str(upload_file_id), {}).get("referenced"))

    def _delete_document_data(self, document: KnowledgeDocument, *, delete_upload_file: bool = True) -> None:
        """物理删除文档的向量数据、分段记录与文档记录（不校验归属，供用户端与 admin 端复用）

        若文档关联了上传文件，默认同步删除文件记录与底层存储对象，
        避免删除文档后文件残留在存储文件列表中。
        """
        document_id = document.id
        upload_file_id = getattr(document, "upload_file_id", None)
        upload_file = None
        if delete_upload_file and upload_file_id is not None:
            upload_file = self.db.session.query(UploadFile).filter(
                UploadFile.id == upload_file_id,
            ).one_or_none()
            # 同一物理文件可能同时挂在文件中心（或另一条知识文档）上：
            # 删知识库文档不能把它连根拔掉，否则文件中心留下打不开的孤儿节点
            # （2026-11-03 实测：删除测试知识库后 docx entry 指向不存在的 UploadFile）。
            if upload_file is not None and self._upload_file_referenced_elsewhere(
                upload_file_id, exclude_document_id=document_id
            ):
                upload_file = None
        try:
            # 1.查询该文档下的所有片段，用于清理 pgvector 向量
            segments = self.db.session.query(KnowledgeSegment).filter(
                KnowledgeSegment.knowledge_document_id == document_id,
            ).all()

            # 2.清理 pgvector 中的向量数据
            knowledge_vector_service = self._get_knowledge_vector_service()
            for segment in segments:
                try:
                    knowledge_vector_service.remove_segment(segment)
                except Exception as e:
                    logging.warning(
                        "清理文档片段向量失败 segment_id=%s, 错误: %s",
                        segment.id, str(e),
                    )

            # 3.删除片段记录、文档记录与上传文件记录
            with self.db.auto_commit():
                self.db.session.query(KnowledgeSegment).filter(
                    KnowledgeSegment.knowledge_document_id == document_id,
                ).delete(synchronize_session=False)
                self.db.session.delete(document)
                if upload_file is not None:
                    self.db.session.delete(upload_file)

            # 4.删除底层存储对象（local 物理文件 / COS、OSS 对象）
            if upload_file is not None:
                try:
                    from internal.service.storage.storage_migration_service import _delete_object
                    backend = (upload_file.storage_backend or "local").strip() or "local"
                    _delete_object(backend, upload_file.key)
                except Exception as e:
                    logging.warning(
                        "删除文档关联的存储文件失败 key=%s, 错误: %s",
                        upload_file.key, str(e),
                    )
        except Exception as e:
            logging.exception(
                "删除知识库文档失败 document_id=%s, 错误: %s",
                document_id, str(e),
            )
            raise FailException("删除文档失败，请稍后重试")

    def get_segments_with_page(
            self,
            knowledge_base_id: UUID,
            document_id: UUID,
            req,
            account: Account,
    ) -> tuple[list[KnowledgeSegment], Paginator]:
        """分页获取文档下的片段列表"""
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.校验文档归属
        document = self.get(KnowledgeDocument, document_id)
        if document is None or str(document.knowledge_base_id) != str(knowledge_base_id):
            raise NotFoundException("该文档不存在，请核实后重试")

        # 3.构建分页查询器
        paginator = Paginator(db=self.db, req=req)

        # 4.构建筛选条件
        filters = [
            KnowledgeSegment.knowledge_base_id == knowledge_base_id,
            KnowledgeSegment.knowledge_document_id == document_id,
        ]
        if req.search_word.data:
            filters.append(
                KnowledgeSegment.content.ilike(f"%{escape_like_pattern(req.search_word.data)}%")
            )

        # 5.执行分页查询
        segments = paginator.paginate(
            self.db.session.query(KnowledgeSegment).filter(*filters).order_by(asc("position"))
        )

        # 6.注入时间线预览字段（帧缩略图 / start/end/source/speech_text）
        self._enrich_segment_previews(segments)

        return segments, paginator

    def update_segment(
            self,
            knowledge_base_id: UUID,
            document_id: UUID,
            segment_id: UUID,
            req: UpdateKnowledgeSegmentReq,
            account: Account,
    ) -> KnowledgeSegment:
        """更新文档片段的启用状态或内容"""
        # 1.校验知识库归属
        self.get_user_content_base(knowledge_base_id, account)

        # 2.查询片段并校验归属
        segment = self.get(KnowledgeSegment, segment_id)
        if (
                segment is None
                or str(segment.knowledge_base_id) != str(knowledge_base_id)
                or str(segment.knowledge_document_id) != str(document_id)
        ):
            raise NotFoundException("该文档片段不存在，或无权限修改，请核实后重试")

        # 3.组装更新字段（契约以 UpdateKnowledgeSegmentReq 为准：enabled / content；
        #    路由层构造的 SimpleNamespace 必须是同名 .data 字段，见 knowledge_mcp_routes）
        enabled = self._req_optional(req, "enabled")
        content = self._req_optional(req, "content")
        if enabled is not None and not isinstance(enabled, bool):
            raise ValidateErrorException(
                "片段启用状态必须是布尔值",
                {"enabled": ["必须是 true 或 false"]},
            )

        update_fields = {}
        if enabled is not None:
            update_fields["enabled"] = enabled
        if content is not None:
            if not isinstance(content, str):
                raise ValidateErrorException("片段内容必须是字符串", {"content": ["必须是字符串"]})
            content_text = content
            if not content_text.strip():
                raise ValidateErrorException("片段内容不能为空", {"content": ["片段内容不能为空"]})
            if len(content_text) > 10000:
                raise ValidateErrorException(
                    "片段内容长度不能超过10000字符",
                    {"content": ["最长10000个字符"]},
                )
            update_fields["content"] = content_text
            update_fields["character_count"] = len(content_text)
            # 内容变了关键词/token 统计必须同步重算，否则全文检索与统计停留在旧值
            try:
                from internal.service.jieba_service import JiebaService

                update_fields["keywords"] = JiebaService.extract_keywords(content_text, 10)
            except Exception:
                update_fields["keywords"] = []
            try:
                update_fields["token_count"] = (
                    self._get_knowledge_indexing_service()
                    .embeddings_service.calculate_token_count(content_text)
                )
            except Exception:
                update_fields["token_count"] = 0

        if not update_fields:
            return segment

        # 4.执行更新
        self.update(segment, **update_fields)

        # 5.如果内容变化，重新生成向量索引
        if "content" in update_fields:
            try:
                knowledge_base = self.get(KnowledgeBase, knowledge_base_id)
                knowledge_vector_service = self._get_knowledge_vector_service()
                knowledge_vector_service.index_segment(segment, knowledge_base)
            except Exception as e:
                logging.warning(
                    "更新片段向量失败 segment_id=%s, 错误: %s",
                    segment_id, str(e),
                )
                raise FailException("更新片段向量失败，请稍后重试")

        return segment

    def regenerate_icon(self, knowledge_base_id: UUID, account: Account) -> str:
        """重新生成知识库图标"""
        # 1.校验知识库归属
        knowledge_base = self.get_user_content_base(knowledge_base_id, account)

        # 2.调用图标生成服务
        try:
            logging.info(
                "重新生成知识库图标: knowledge_base_id=%s, name=%s",
                knowledge_base_id, knowledge_base.name,
            )
            icon_url = self.icon_generator_service.generate_icon(
                name=knowledge_base.name,
                description=knowledge_base.description or "",
            )
            logging.info("重新生成知识库图标成功: %s", icon_url)
        except Exception as e:
            logging.exception(
                "重新生成知识库图标失败 knowledge_base_id=%s", knowledge_base_id, exc_info=e
            )
            raise FailException("重新生成图标失败，请稍后重试")

        # 3.写入 settings JSONB 字段
        settings = dict(knowledge_base.settings or {})
        settings["icon"] = icon_url
        self.update(knowledge_base, settings=settings)

        return icon_url

    def generate_icon_preview(self, name: str, description: str) -> str:
        """生成图标预览（不保存到知识库）"""
        try:
            logging.info("生成知识库图标预览: name=%s", name)
            icon_url = self.icon_generator_service.generate_icon(
                name=name,
                description=description or "",
            )
            logging.info("生成图标预览成功: %s", icon_url)
            return icon_url
        except Exception as e:
            logging.exception("生成图标预览失败 name=%s", name, exc_info=e)
            raise FailException("生成图标预览失败，请稍后重试")

    def _fill_base_stats(self, knowledge_base: KnowledgeBase) -> None:
        """为 KnowledgeBase 实例补充 document_count 和 character_count 动态字段"""
        try:
            document_count, character_count = self.db.session.query(
                func.count(KnowledgeDocument.id),
                func.coalesce(func.sum(KnowledgeDocument.character_count), 0),
            ).filter(
                KnowledgeDocument.knowledge_base_id == knowledge_base.id,
            ).first()
            setattr(knowledge_base, "document_count", document_count or 0)
            setattr(knowledge_base, "character_count", int(character_count or 0))
        except Exception as e:
            logging.warning("填充知识库统计字段失败 kb_id=%s, 错误: %s", knowledge_base.id, str(e))
            setattr(knowledge_base, "document_count", 0)
            setattr(knowledge_base, "character_count", 0)
