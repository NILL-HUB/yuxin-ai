import uuid
from wtforms import Form
from urllib.parse import urlparse
from marshmallow import Schema, fields, pre_dump
from wtforms import StringField, IntegerField, BooleanField
from wtforms.validators import DataRequired, Optional, NumberRange, ValidationError
from internal.lib.asset_url_resolver import refresh_asset_urls_in_text
from internal.lib.task_query_display import display_task_query
from internal.lib.helper import datetime_to_timestamp, build_input_parts, build_output_payload
from internal.core.backend_privacy import (
    neutralize_tool_name,
    sanitize_progress_payload,
    sanitize_tool_observation,
)
from internal.core.agent.work_log import enrich_work_log_tool_input
from internal.model import Conversation, Message
from pkg.paginator import PaginatorReq
from .schema import ListField


class AssistantAgentChat(Form):
    """辅助Agent会话请求结构体"""
    reasoning_effort = StringField("reasoning_effort", default="", validators=[Optional()])
    image_urls = ListField("image_urls", default=[])
    # 音频/语音附件：ASR 转写后**同时**进本轮上下文（模型据此直接回答）与记忆（2026-12-04）
    audio_urls = ListField("audio_urls", default=[])
    video_urls = ListField("video_urls", default=[])
    # 文档附件（pdf/doc/ppt/xls/...）：存 upload_file.key —— `/upload-files/file` 返回的是
    # 对象存储 key 而非可访问 URL。服务端解析/视觉描述后注入本轮上下文（2026-12-04）。
    file_urls = ListField("file_urls", default=[])
    conversation_id = StringField("conversation_id", default="", validators=[Optional()])
    # 会话级设备绑定（桌面设备 device_id）：
    # - 缺省/None：不改动现有绑定；- 空串：解绑回自动解析；- 非空：绑定该校验通过的设备
    device_id = StringField("device_id", default="", validators=[Optional()])
    # 显式新建会话：前端「新建会话」只清路由时，后端仍会复用账号当前会话；
    # 该标志让后端强制创建新会话（2026-11-04 真实走查修复）。
    new_conversation = BooleanField("new_conversation", default=False, validators=[Optional()])
    query = StringField("query", validators=[
        DataRequired("用户提问query不能为空")
    ])

    def validate_conversation_id(self, field: StringField) -> None:
        """校验传递的会话id是否是UUID"""
        if not field.data:
            return

        try:
            uuid.UUID(str(field.data))
        except Exception as _:
            raise ValidationError("会话id格式必须为UUID")

    def validate_image_urls(self, field: ListField) -> None:
        """校验传递的图片URL链接列表"""
        # 1.校验数据类型如果为None则设置默认值空列表
        if not isinstance(field.data, list):
            return []

        # 2.校验数据的长度，最多不能超过5条URL记录
        if len(field.data) > 5:
            raise ValidationError("上传的图片数量不能超过5，请核实后重试")

        # 3.循环校验image_url是否为URL
        for image_url in field.data:
            result = urlparse(image_url)
            if not all([result.scheme, result.netloc]):
                raise ValidationError("上传的图片URL地址格式错误，请核实后重试")

    def validate_audio_urls(self, field: ListField) -> None:
        """校验音频附件 URL：最多 3 条，格式必须带 scheme 与 host。"""
        if not isinstance(field.data, list):
            return []

        if len(field.data) > 3:
            raise ValidationError("上传的音频数量不能超过3，请核实后重试")

        for audio_url in field.data:
            result = urlparse(str(audio_url or ""))
            if not all([result.scheme, result.netloc]):
                raise ValidationError("上传的音频URL地址格式错误，请核实后重试")

    def validate_video_urls(self, field: ListField) -> None:
        """校验视频附件 URL：最多 2 条（与 MediaCaptionService.MAX_VIDEO_ITEMS 对齐）。

        此前只有音频/图片有校验器、视频没有——而聊天主路径**根本不会调用 validate()**，
        所以数量上限一直形同虚设。补上校验器只是第一步，真正生效见
        `internal/lib/attachment_limits.py::enforce_attachment_limits`。
        """
        if not isinstance(field.data, list):
            return []

        if len(field.data) > 2:
            raise ValidationError("上传的视频数量不能超过2，请核实后重试")

        for video_url in field.data:
            result = urlparse(str(video_url or ""))
            if not all([result.scheme, result.netloc]):
                raise ValidationError("上传的视频URL地址格式错误，请核实后重试")

    def validate_file_urls(self, field: ListField) -> None:
        """校验文档附件 key：最多 5 条。

        允许两种形态（解析器自行判定）：
        - 本系统 upload_file 的存储 key（如 `2026/12/04/uuid.pdf`）；
        - 带 scheme+host 的 URL（兼容未来接外部存储）。
        key 的**归属校验**在解析阶段做（必须属于当前账号），此处只做形态与数量。
        """
        if not isinstance(field.data, list):
            return []

        if len(field.data) > 5:
            raise ValidationError("上传的文档数量不能超过5，请核实后重试")

        for item in field.data:
            value = str(item or "").strip()
            if not value:
                raise ValidationError("文档附件标识不能为空")
            # 既不是 URL、也不像对象存储 key（含扩展名或以 / 开头）→ 拒绝
            parsed = urlparse(value)
            looks_like_key = "/" in value or "." in value
            if not (all([parsed.scheme, parsed.netloc]) or looks_like_key):
                raise ValidationError("文档附件标识格式错误")



class GetAssistantAgentMessagesWithPageReq(PaginatorReq):
    """获取辅助智能体消息列表分页请求"""
    created_at = IntegerField("created_at", default=0, validators=[
        Optional(),
        NumberRange(min=0, message="created_at游标最小值为0")
    ])
    conversation_id = StringField("conversation_id", default="", validators=[Optional()])

    def validate_conversation_id(self, field: StringField) -> None:
        """校验传递的会话id是否是UUID"""
        if not field.data:
            return

        try:
            uuid.UUID(str(field.data))
        except Exception as _:
            raise ValidationError("会话id格式必须为UUID")


class GetAssistantAgentConversationsReq(Form):
    """获取辅助Agent最近会话列表请求结构"""
    limit = IntegerField("limit", default=20, validators=[
        Optional(),
        NumberRange(min=1, max=50, message="limit范围必须在1~50之间"),
    ])


class GetAssistantAgentMessagesWithPageResp(Schema):
    """获取辅助智能体消息列表分页响应结构"""
    id = fields.UUID(dump_default="")
    conversation_id = fields.UUID(dump_default="")
    query = fields.String(dump_default="")
    image_urls = fields.List(fields.String, dump_default=[])
    input_parts = fields.List(fields.Dict, dump_default=[])
    answer = fields.String(dump_default="")
    answer_parts = fields.List(fields.Dict, dump_default=[])
    # 消息终态（normal/stop/timeout/error）：前端据此显示「已停止/已中断」（I-014）
    status = fields.String(dump_default="normal")
    artifacts = fields.List(fields.Dict, dump_default=[])
    total_token_count = fields.Integer(dump_default=0)
    latency = fields.Float(dump_default=0)
    outcome = fields.String(dump_default="pending")
    end_reason = fields.String(dump_default="")
    # 当前账号对该条消息的评价（1-5 星 + 文字），供评价卡片回显
    feedback = fields.Dict(dump_default=None, allow_none=True)
    agent_thoughts = fields.List(fields.Dict, dump_default=[])
    suggested_questions = fields.List(fields.String, dump_default=[])
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: Message, **kwargs):
        import logging
        try:
            # 安全地访问agent_thoughts，处理可能的lazy loading异常
            agent_thoughts_list = []
            try:
                for agent_thought in data.agent_thoughts:
                    agent_thoughts_list.append({
                        "id": agent_thought.id,
                        "position": agent_thought.position,
                        "event": agent_thought.event,
                        "thought": agent_thought.thought,
                        "observation": sanitize_tool_observation(agent_thought.observation),
                        "tool": neutralize_tool_name(agent_thought.tool),
                        # 历史进度载荷可能写于黑盒约束之前（tool_label=千问文生图）：
                        # 读取时统一去供应商名，避免刷新旧会话又看到后端信息。
                        "tool_input": enrich_work_log_tool_input(
                            sanitize_progress_payload(
                                agent_thought.tool_input,
                                tool_name=str(agent_thought.tool or ""),
                            ),
                            turn_id=str(data.id),
                            row_id=str(agent_thought.id),
                        ),
                        "latency": agent_thought.latency,
                        "created_at": datetime_to_timestamp(agent_thought.created_at),
                    })
            except Exception as e:
                logging.warning(f"Failed to load agent_thoughts for message {data.id}: {e}")
                agent_thoughts_list = []
            output_payload = build_output_payload(data.answer, agent_thoughts_list)

            return {
                "id": data.id,
                "conversation_id": data.conversation_id,
                "query": display_task_query(data.query),
                "image_urls": data.image_urls,
                "input_parts": build_input_parts(display_task_query(data.query), data.image_urls),
                "answer": refresh_asset_urls_in_text(data.answer),
                "answer_parts": output_payload["answer_parts"],
                "artifacts": output_payload["artifacts"],
                "status": getattr(data, "status", "normal") or "normal",
                "total_token_count": data.total_token_count,
                "latency": data.latency,
                "agent_thoughts": agent_thoughts_list,
                "suggested_questions": data.suggested_questions if data.suggested_questions else [],
                "feedback": getattr(data, "feedback", None),
                "created_at": datetime_to_timestamp(data.created_at),
            }
        except Exception as e:
            logging.error(f"Error processing message data: {e}", exc_info=True)
            raise


class AssistantAgentGenerateIntroduction(Form):
    """生成辅助Agent个性化介绍请求结构体"""
    pass


class GetAssistantAgentConversationsResp(Schema):
    """获取辅助Agent最近会话列表响应结构"""
    id = fields.UUID(dump_default="")
    name = fields.String(dump_default="")
    is_active = fields.Boolean(dump_default=False)
    updated_at = fields.Integer(dump_default=0)
    created_at = fields.Integer(dump_default=0)

    @pre_dump
    def process_data(self, data: Conversation | dict, **kwargs):
        if isinstance(data, dict):
            return data

        return {
            "id": data.id,
            "name": data.name,
            "is_active": False,
            "updated_at": datetime_to_timestamp(data.updated_at),
            "created_at": datetime_to_timestamp(data.created_at),
        }
