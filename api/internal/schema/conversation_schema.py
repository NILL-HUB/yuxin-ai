import unicodedata

from wtforms import Form
from marshmallow import Schema, fields, pre_dump
from wtforms import IntegerField, StringField, BooleanField
from wtforms.validators import Optional, NumberRange, DataRequired, Length, ValidationError
from internal.lib.asset_url_resolver import refresh_asset_urls_in_text
from internal.lib.task_query_display import display_task_query
from internal.lib.helper import datetime_to_timestamp
from internal.lib.helper import build_input_parts, build_output_payload
from internal.core.agent.work_log import enrich_work_log_tool_input
from internal.model import Message
from pkg.paginator import PaginatorReq


# 会话名称/分页参数的唯一校验口径：路由、schema、service 均复用这里，
# 避免「路由一套、schema 一套、service 又夹一次」的多套平行规则。
CONVERSATION_NAME_MAX_LENGTH = 255
MESSAGES_PAGE_SIZE_MAX = 50
RECENT_PAGE_SIZE_MAX = 1000
# 最近会话列表是「扫描消息后去重」的实现，深翻页成本高，限制单次扫描上限。
RECENT_MAX_SCAN = 1000


def validate_conversation_name(raw_name) -> str:
    """校验并归一化会话名称：trim 后 1..255，拒绝控制字符。"""
    name = str(raw_name or "").strip()
    if not name:
        raise ValueError("会话名称不能为空")
    if len(name) > CONVERSATION_NAME_MAX_LENGTH:
        raise ValueError(
            f"会话名称长度不能超过{CONVERSATION_NAME_MAX_LENGTH}个字符"
        )
    if any(unicodedata.category(char) == "Cc" for char in name):
        raise ValueError("会话名称不能包含控制字符")
    return name


def normalize_pagination(
    current_page,
    page_size,
    *,
    default_page_size: int = 20,
    max_page_size: int = MESSAGES_PAGE_SIZE_MAX,
    max_offset: int | None = None,
) -> tuple[int, int]:
    """统一分页参数口径：非法值（0/负数/非整数）报错，超上限夹取。

    为什么非法值报错而不是静默改成默认值：历史实现里 page_size=0 被当成 20、
    page_size=-5 被夹到 1，两端行为不一致且难以排查。现在统一由调用方返回 400。
    """
    try:
        page = int(current_page) if current_page is not None else 1
        size = int(page_size) if page_size is not None else default_page_size
    except (TypeError, ValueError):
        raise ValueError("分页参数必须为整数")
    if page < 1:
        raise ValueError("current_page 必须为大于 0 的整数")
    if size < 1:
        raise ValueError("page_size 必须为大于 0 的整数")
    size = min(size, max_page_size)
    if max_offset is not None and page * size > max_offset:
        raise ValueError(f"分页范围过大，单次最多返回 {max_offset} 条")
    return page, size


class GetConversationMessagesWithPageReq(PaginatorReq):
    """获取指定会话消息列表分页数据请求结构"""
    created_at = IntegerField("created_at", default=0, validators=[
        Optional(),
        NumberRange(min=0, message="created_at游标最小值为0")
    ])
    # 历史消息游标：传上一页最后一条消息的 id，本页返回**早于**该消息（更旧）的
    # 消息；服务端按 (created_at, id) 双键倒序做 keyset 分页，避免 offset 深翻页。
    last_id = StringField("last_id", default="", validators=[Optional()])


class GetConversationMessagesWithPageResp(Schema):
    """获取指定会话消息列表分页数据响应结构"""
    id = fields.UUID(dump_default="")
    conversation_id = fields.UUID(dump_default="")
    invoke_from = fields.String(dump_default="")
    query = fields.String(dump_default="")
    image_urls = fields.List(fields.String, dump_default=[])
    input_parts = fields.List(fields.Dict, dump_default=[])
    answer = fields.String(dump_default="")
    answer_parts = fields.List(fields.Dict, dump_default=[])
    status = fields.String(dump_default="normal")
    artifacts = fields.List(fields.Dict, dump_default=[])
    total_token_count = fields.Integer(dump_default=0)
    latency = fields.Float(dump_default=0)
    agent_thoughts = fields.List(fields.Dict, dump_default=[])
    suggested_questions = fields.List(fields.String, dump_default=[])
    # 当前账号对该消息的评价回显（评价卡片「已评价 N 星」依赖它）；
    # 未评价时为 null。历史缺陷：service 侧已补齐 feedback，但该响应结构未声明，
    # marshmallow dump 会把未声明字段全部丢弃 → 前端永远收不到。
    feedback = fields.Dict(dump_default=None, allow_none=True)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: Message, **kwargs):
        output_payload = build_output_payload(data.answer, getattr(data, "agent_thoughts", []) or [])
        return {
            "id": data.id,
            "conversation_id": data.conversation_id,
            "invoke_from": data.invoke_from,
            "query": display_task_query(data.query),
            "image_urls": data.image_urls,
            "input_parts": build_input_parts(display_task_query(data.query), data.image_urls),
            "answer": refresh_asset_urls_in_text(data.answer),
            "answer_parts": output_payload["answer_parts"],
            "status": getattr(data, "status", "normal") or "normal",
            "artifacts": output_payload["artifacts"],
            "total_token_count": data.total_token_count,
            "latency": data.latency,
            "agent_thoughts": [{
                "id": agent_thought.id,
                "position": agent_thought.position,
                "event": agent_thought.event,
                "thought": agent_thought.thought,
                "observation": agent_thought.observation,
                "tool": agent_thought.tool,
                "tool_input": enrich_work_log_tool_input(
                    agent_thought.tool_input,
                    turn_id=str(data.id),
                    row_id=str(agent_thought.id),
                ),
                "latency": agent_thought.latency,
                "created_at": datetime_to_timestamp(agent_thought.created_at),
            } for agent_thought in data.agent_thoughts],
            "suggested_questions": data.suggested_questions if data.suggested_questions else [],
            "feedback": getattr(data, "feedback", None),
            "created_at": datetime_to_timestamp(data.created_at),
        }


class UpdateConversationNameReq(Form):
    """更新会话名字请求结构体（长度/控制字符口径见 validate_conversation_name）"""
    name = StringField("name", validators=[
        DataRequired(message="会话名字不能为空"),
        Length(max=CONVERSATION_NAME_MAX_LENGTH,
               message=f"会话名字长度不能超过{CONVERSATION_NAME_MAX_LENGTH}个字符"),
    ])

    def validate_name(self, field) -> None:
        try:
            validate_conversation_name(field.data)
        except ValueError as exc:
            raise ValidationError(str(exc))


class UpdateConversationIsPinnedReq(Form):
    """更新会话置顶选项请求请求结构体"""
    is_pinned = BooleanField("is_pinned", default=False)


class GetRecentConversationsReq(Form):
    """获取最近会话列表请求结构体"""
    limit = IntegerField("limit", default=20, validators=[
        Optional(),
        NumberRange(min=1, max=1000, message="limit范围必须在1~1000之间"),
    ])


class SearchConversationsReq(Form):
    """搜索会话请求结构体"""
    query = StringField("query", default="", validators=[
        Optional(),
        Length(max=500, message="搜索词长度不能超过500个字符")
    ])
    limit = IntegerField("limit", default=50, validators=[
        Optional(),
        NumberRange(min=1, max=100, message="limit范围必须在1~100之间"),
    ])


class SearchConversationsResp(Schema):
    """搜索会话响应结构体"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    source_type = fields.String(dump_default="")
    invoke_from = fields.String(dump_default="")
    app_id = fields.UUID(dump_default="")
    app_name = fields.String(dump_default="")
    agent_name = fields.String(dump_default="")
    message_id = fields.UUID(dump_default="")
    is_active = fields.Boolean(dump_default=False)
    # 置顶状态回显（前端列表/搜索需要据此展示置顶标记）
    is_pinned = fields.Boolean(dump_default=False)
    latest_message_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)
    human_message = fields.String(dump_default="")
    ai_message = fields.String(dump_default="")
    matched_fields = fields.List(fields.String(), dump_default=[])
