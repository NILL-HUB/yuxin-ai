from wtforms import Form
from marshmallow import Schema, fields, pre_dump
from wtforms import StringField, IntegerField, FloatField, BooleanField
from wtforms.validators import (
    DataRequired,
    Length,
    URL,
    Optional,
    AnyOf,
    NumberRange,
)

from internal.entity.dataset_entity import RetrievalStrategy
from internal.entity.knowledge_entity import KnowledgeBaseType, PartitionMode
from internal.lib.helper import datetime_to_timestamp
from internal.model import KnowledgeBase, KnowledgeDocument, KnowledgeSegment
from internal.model.knowledge import KNOWLEDGE_BASE_NAME_MAX_LENGTH
from pkg.paginator import PaginatorReq


def _get_icon(data) -> str:
    """从知识库的 settings JSONB 字段中读取图标 URL"""
    settings = getattr(data, "settings", None) or {}
    if isinstance(settings, dict):
        return settings.get("icon", "") or ""
    return ""


class CreateKnowledgeBaseReq(Form):
    """创建知识库请求"""
    name = StringField("name", validators=[
        DataRequired("知识库名称不能为空"),
        Length(
            max=KNOWLEDGE_BASE_NAME_MAX_LENGTH,
            message=f"知识库名称长度不能超过{KNOWLEDGE_BASE_NAME_MAX_LENGTH}字符",
        ),
    ])
    # icon 非必填：生产环境使用 OSS 存储，未配置时允许为空，由前端显示默认占位图标
    icon = StringField("icon", default="", validators=[
        Optional(),
        URL("知识库图标必须是图片URL地址"),
    ])
    description = StringField("description", default="", validators=[
        Optional(),
        Length(max=2000, message="知识库描述长度不能超过2000字符"),
    ])
    # 板块类型：决定该知识库允许上传的媒体类型（服务端硬约束），默认 mixed 兼容通用库
    base_type = StringField("base_type", default=KnowledgeBaseType.MIXED.value, validators=[
        Optional(),
        AnyOf([member.value for member in KnowledgeBaseType], message="不支持的板块类型"),
    ])
    # 分区模式：none / date_month / date_day / custom
    partition_mode = StringField("partition_mode", default=PartitionMode.NONE.value, validators=[
        Optional(),
        AnyOf([member.value for member in PartitionMode], message="不支持的分区模式"),
    ])
    # embedding_model_id 由后端自动选择（维度优先+健康度），用户不能自选
    # 避免维度错位导致整个知识库向量失效

    # 存储位置：cloud（云端，默认）| local（用户本机磁盘，不占云端容量）
    storage_location = StringField(
        "storage_location",
        default="cloud",
        validators=[Optional(), AnyOf(["cloud", "local"], message="存储位置仅支持 cloud / local")],
    )


class UpdateKnowledgeBaseReq(Form):
    """更新知识库请求"""
    name = StringField("name", validators=[
        DataRequired("知识库名称不能为空"),
        Length(
            max=KNOWLEDGE_BASE_NAME_MAX_LENGTH,
            message=f"知识库名称长度不能超过{KNOWLEDGE_BASE_NAME_MAX_LENGTH}字符",
        ),
    ])
    # icon 非必填：生产环境使用 OSS 存储，未配置时允许为空
    icon = StringField("icon", default="", validators=[
        Optional(),
        URL("知识库图标必须是图片URL地址"),
    ])
    description = StringField("description", default="", validators=[
        Optional(),
        Length(max=2000, message="知识库描述长度不能超过2000字符"),
    ])

    # 存储位置：cloud（云端，默认）| local（用户本机磁盘，不占云端容量）
    # 允许建后切换：从云端切到本地**不会**自动搬文件（仅影响后续产物落点），
    # 切到云端后既有本地文件仍需用户自行处理——接口语义需在 UI 说明。
    storage_location = StringField(
        "storage_location",
        default="cloud",
        validators=[Optional(), AnyOf(["cloud", "local"], message="存储位置仅支持 cloud / local")],
    )
    # embedding_model_id 不允许用户端修改，避免维度错位导致整个知识库向量失效
    # 如需切换 embedding 模型，需 admin 端通过同维度切换接口操作


class GetKnowledgeBasesWithPageReq(PaginatorReq):
    """获取知识库分页列表请求数据"""
    search_word = StringField("search_word", default="", validators=[
        Optional(),
    ])


class GetKnowledgeBaseResp(Schema):
    """获取知识库详情响应结构"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    icon = fields.String(dump_default="")
    description = fields.String(dump_default="")
    base_type = fields.String(dump_default="mixed")
    partition_mode = fields.String(dump_default="none")
    # 存储位置（cloud/local）：用户端「本机/云端」标识与切换的读路径
    storage_location = fields.String(dump_default="cloud")
    created_from = fields.String(dump_default="")
    enabled = fields.Boolean(dump_default=True)
    system_managed = fields.Boolean(dump_default=False)
    auto_collect_artifacts = fields.Boolean(dump_default=False)
    local_root = fields.String(dump_default="")
    document_count = fields.Integer(dump_default=0)
    character_count = fields.Integer(dump_default=0)
    embedding_model_id = fields.String(dump_default="")
    tags = fields.List(fields.Dict(), dump_default=list)
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: KnowledgeBase, **kwargs):
        return {
            "id": data.id,
            "name": data.name,
            "icon": _get_icon(data),
            "description": data.description,
            "base_type": getattr(data, "base_type", None) or KnowledgeBaseType.MIXED.value,
            "partition_mode": getattr(data, "partition_mode", None) or PartitionMode.NONE.value,
            "storage_location": getattr(data, "storage_location", None) or "cloud",
            "created_from": str(getattr(data, "created_from", "") or ""),
            "enabled": bool(getattr(data, "enabled", True)),
            "system_managed": str(getattr(data, "created_from", "") or "")
            in {"render_output", "my_assets"},
            "auto_collect_artifacts": bool(
                (getattr(data, "settings", None) or {}).get(
                    "auto_collect_artifacts", True
                )
            )
            if str(getattr(data, "created_from", "") or "") == "my_assets"
            else False,
            "local_root": str(getattr(data, "local_root", "") or ""),
            "document_count": getattr(data, "document_count", 0) or 0,
            "character_count": getattr(data, "character_count", 0) or 0,
            "embedding_model_id": str(getattr(data, "embedding_model_id", "") or "") or "",
            "tags": getattr(data, "tags", []) or [],
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class GetKnowledgeBasesWithPageResp(Schema):
    """获取知识库分页列表响应数据"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    icon = fields.String(dump_default="")
    description = fields.String(dump_default="")
    base_type = fields.String(dump_default="mixed")
    partition_mode = fields.String(dump_default="none")
    # 存储位置（cloud/local）：用户端「本机/云端」标识与切换的读路径
    storage_location = fields.String(dump_default="cloud")
    created_from = fields.String(dump_default="")
    enabled = fields.Boolean(dump_default=True)
    system_managed = fields.Boolean(dump_default=False)
    auto_collect_artifacts = fields.Boolean(dump_default=False)
    local_root = fields.String(dump_default="")
    document_count = fields.Integer(dump_default=0)
    character_count = fields.Integer(dump_default=0)
    creator_name = fields.String(dump_default="")
    creator_avatar = fields.String(dump_default="")
    embedding_model_id = fields.String(dump_default="")
    tags = fields.List(fields.Dict(), dump_default=list)
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: KnowledgeBase, **kwargs):
        owner_account = getattr(data, "owner_account", None)
        return {
            "id": data.id,
            "name": data.name,
            "icon": _get_icon(data),
            "description": data.description,
            "base_type": getattr(data, "base_type", None) or KnowledgeBaseType.MIXED.value,
            "partition_mode": getattr(data, "partition_mode", None) or PartitionMode.NONE.value,
            "storage_location": getattr(data, "storage_location", None) or "cloud",
            "created_from": str(getattr(data, "created_from", "") or ""),
            "enabled": bool(getattr(data, "enabled", True)),
            "system_managed": str(getattr(data, "created_from", "") or "")
            in {"render_output", "my_assets"},
            "auto_collect_artifacts": bool(
                (getattr(data, "settings", None) or {}).get(
                    "auto_collect_artifacts", True
                )
            )
            if str(getattr(data, "created_from", "") or "") == "my_assets"
            else False,
            "local_root": str(getattr(data, "local_root", "") or ""),
            "document_count": getattr(data, "document_count", 0) or 0,
            "character_count": getattr(data, "character_count", 0) or 0,
            "creator_name": owner_account.name if owner_account else "",
            "creator_avatar": owner_account.avatar if owner_account else "",
            "embedding_model_id": str(getattr(data, "embedding_model_id", "") or "") or "",
            "tags": getattr(data, "tags", []) or [],
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class HitReq(Form):
    """知识库召回测试请求"""
    query = StringField("query", validators=[
        DataRequired("查询语句不能为空"),
        Length(max=200, message="查询语句的最大长度不能超过200"),
    ])
    retrieval_strategy = StringField("retrieval_strategy", validators=[
        DataRequired("检索策略不能为空"),
        AnyOf([item.value for item in RetrievalStrategy], message="检索策略格式错误"),
    ])
    k = IntegerField("k", validators=[
        DataRequired("最大召回数量不能为空"),
        NumberRange(min=1, max=10, message="最大召回数量的范围在1~10"),
    ])
    score = FloatField("score", validators=[
        NumberRange(min=0, max=0.99, message="最小匹配度范围在0~0.99"),
    ])


class GetKnowledgeDocumentsWithPageReq(PaginatorReq):
    """获取知识库文档分页列表请求"""
    search_word = StringField("search_word", default="", validators=[
        Optional(),
    ])
    status = StringField("status", default="", validators=[
        Optional(),
    ])
    media_type = StringField("media_type", default="", validators=[
        Optional(),
    ])
    image_group_id = StringField("image_group_id", default="", validators=[
        Optional(),
    ])


class GetKnowledgeDocumentsWithPageResp(Schema):
    """获取知识库文档分页列表响应结构"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    media_type = fields.String(dump_default="document")
    content_type = fields.String(dump_default="document")
    upload_file_id = fields.String(dump_default="")
    source_type = fields.String(dump_default="")
    source_entry_id = fields.String(dump_default="")
    source_outdated = fields.Boolean(dump_default=False)
    source_latest_upload_file_id = fields.String(dump_default="")
    partition_id = fields.String(allow_none=True, dump_default=None)
    parse_profile = fields.Dict(dump_default=dict)
    character_count = fields.Integer(dump_default=0)
    segment_count = fields.Integer(dump_default=0)
    segment_character_count = fields.Integer(dump_default=0)
    frame_url = fields.String(dump_default="")
    playback_url = fields.String(dump_default="")
    status = fields.String(dump_default="")
    error = fields.String(dump_default="")
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: KnowledgeDocument, **kwargs):
        # segment_count/segment_character_count 由 admin 列表实时统计后 setattr 注入，
        # 未注入时回退到文档自身字段（兼容用户端）
        return {
            "id": data.id,
            "name": data.name,
            "media_type": getattr(data, "media_type", "document"),
            "content_type": getattr(data, "content_type", "document"),
            "upload_file_id": str(getattr(data, "upload_file_id", "") or ""),
            "source_type": str(getattr(data, "source_type", "") or ""),
            "source_entry_id": str(getattr(data, "source_entry_id", "") or ""),
            "source_outdated": bool(getattr(data, "source_outdated", False)),
            "source_latest_upload_file_id": str(
                getattr(data, "source_latest_upload_file_id", "") or ""
            ),
            "partition_id": str(getattr(data, "partition_id", "") or "") or None,
            "parse_profile": getattr(data, "parse_profile", None) or {},
            "character_count": data.character_count,
            "segment_count": getattr(data, "segment_count", 0),
            "segment_character_count": getattr(data, "segment_character_count", data.character_count or 0),
            "frame_url": getattr(data, "frame_url", "") or "",
            "playback_url": getattr(data, "playback_url", "") or "",
            "status": data.status,
            "error": data.error,
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class GetKnowledgeDocumentResp(Schema):
    """获取知识库文档详情响应结构"""
    id = fields.UUID(dump_default="")
    knowledge_base_id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    media_type = fields.String(dump_default="document")
    content_type = fields.String(dump_default="document")
    upload_file_id = fields.String(dump_default="")
    source_type = fields.String(dump_default="")
    source_entry_id = fields.String(dump_default="")
    source_outdated = fields.Boolean(dump_default=False)
    source_latest_upload_file_id = fields.String(dump_default="")
    partition_id = fields.String(allow_none=True, dump_default=None)
    parse_profile = fields.Dict(dump_default=dict)
    character_count = fields.Integer(dump_default=0)
    segment_count = fields.Integer(dump_default=0)
    frame_url = fields.String(dump_default="")
    playback_url = fields.String(dump_default="")
    status = fields.String(dump_default="")
    error = fields.String(dump_default="")
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: KnowledgeDocument, **kwargs):
        return {
            "id": data.id,
            "knowledge_base_id": data.knowledge_base_id,
            "name": data.name,
            "media_type": getattr(data, "media_type", "document"),
            "content_type": getattr(data, "content_type", "document"),
            "upload_file_id": str(getattr(data, "upload_file_id", "") or ""),
            "source_type": str(getattr(data, "source_type", "") or ""),
            "source_entry_id": str(getattr(data, "source_entry_id", "") or ""),
            "source_outdated": bool(getattr(data, "source_outdated", False)),
            "source_latest_upload_file_id": str(
                getattr(data, "source_latest_upload_file_id", "") or ""
            ),
            "partition_id": str(getattr(data, "partition_id", "") or "") or None,
            "parse_profile": getattr(data, "parse_profile", None) or {},
            "character_count": data.character_count,
            "segment_count": getattr(data, "segment_count", 0) or 0,
            "frame_url": getattr(data, "frame_url", "") or "",
            "playback_url": getattr(data, "playback_url", "") or "",
            "status": data.status,
            "error": data.error,
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class GetKnowledgeSegmentsWithPageReq(PaginatorReq):
    """获取文档片段分页列表请求"""
    search_word = StringField("search_word", default="", validators=[
        Optional(),
    ])


class GetKnowledgeSegmentsWithPageResp(Schema):
    """获取文档片段分页列表响应结构"""
    id = fields.UUID(dump_default="")
    knowledge_base_id = fields.UUID(dump_default="")
    knowledge_document_id = fields.UUID(dump_default="")
    position = fields.Integer(dump_default=0)
    content = fields.String(dump_default="")
    keywords = fields.List(fields.String, dump_default=[])
    character_count = fields.Integer(dump_default=0)
    token_count = fields.Integer(dump_default=0)
    hit_count = fields.Integer(dump_default=0)
    enabled = fields.Boolean(dump_default=False)
    status = fields.String(dump_default="")
    frame_url = fields.String(dump_default="")
    start_sec = fields.Float(dump_default=0.0)
    end_sec = fields.Float(dump_default=0.0)
    source = fields.String(dump_default="")
    speech_text = fields.String(dump_default="")
    speaker = fields.String(dump_default="")
    speaker_index = fields.Integer(allow_none=True, dump_default=None)
    ocr_blocks = fields.List(fields.Dict(), dump_default=list)
    ocr_text = fields.String(dump_default="")
    image_width = fields.Integer(dump_default=0)
    image_height = fields.Integer(dump_default=0)
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: KnowledgeSegment, **kwargs):
        return {
            "id": data.id,
            "knowledge_base_id": data.knowledge_base_id,
            "knowledge_document_id": data.knowledge_document_id,
            "position": data.position,
            "content": data.content,
            "keywords": data.keywords or [],
            "character_count": data.character_count,
            "token_count": data.token_count,
            "hit_count": data.hit_count,
            "enabled": data.enabled,
            "status": data.status,
            "frame_url": getattr(data, "frame_url", "") or "",
            "start_sec": getattr(data, "start_sec", 0.0) or 0.0,
            "end_sec": getattr(data, "end_sec", 0.0) or 0.0,
            "source": getattr(data, "source", "") or "",
            "speech_text": getattr(data, "speech_text", "") or "",
            "speaker": getattr(data, "speaker", "") or "",
            "speaker_index": getattr(data, "speaker_index", None),
            "ocr_blocks": getattr(data, "ocr_blocks", []) or [],
            "ocr_text": getattr(data, "ocr_text", "") or "",
            "image_width": int(getattr(data, "image_width", 0) or 0),
            "image_height": int(getattr(data, "image_height", 0) or 0),
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class UpdateKnowledgeSegmentReq(Form):
    """更新文档片段请求"""
    enabled = BooleanField("enabled", validators=[
        Optional(),
    ])
    content = StringField("content", validators=[
        Optional(),
        Length(max=10000, message="片段内容长度不能超过10000字符"),
    ])
