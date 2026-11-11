from enum import Enum
from uuid import UUID
from pydantic import BaseModel, Field
from internal.entity.conversation_entity import MessageStatus

class QueueEvent(str, Enum):
    """队列事件枚举类型"""
    LONG_TERM_MEMORY_RECALL = "long_term_memory_recall"  # 长期记忆召回事件
    AGENT_THOUGHT = "agent_thought"  # 智能体观察事件
    AGENT_MESSAGE = "agent_message"  # 智能体消息事件
    AGENT_ACTION = "agent_action"  # 智能体动作
    # 流开始事件：仅承载本轮停止句柄（message_id / task_id / conversation_id），
    # 让前端在**生成中途**就能拿到 task_id 调用 stop；前端静默消费，不建卡片。
    AGENT_START = "agent_start"
    # 用户可见任务进度事件（用户面唯一权威）：口语化步骤/智能体卡片实时明细。
    # 技术事件（agent_thought 的 CoT、agent_action 的参数与原始结果、deep_step 的
    # technical_detail）只服务管理端/调试面，用户面不再渲染。载荷见
    # internal/core/agent/user_progress.py（tool_input.progress）。
    AGENT_PROGRESS = "agent_progress"
    DATASET_RETRIEVAL = "dataset_retrieval"  # 知识库检索事件
    DEEP_THINKING = "deep_thinking"  # 深度思考规划事件（DeepAgent 专用）
    DEEP_STEP = "deep_step"  # 深度思考时间线步骤事件
    DEEP_COMPLETE = "deep_complete"  # 深度思考执行完成事件
    DEEP_ARTIFACT_CREATED = "deep_artifact_created"  # 深度思考产物创建事件
    AGENT_END = "agent_end"  # 智能体结束事件
    STOP = "stop"  # 智能体停止事件
    ERROR = "error"  # 智能体错误事件
    TIMEOUT = "timeout"  # 智能体超时事件
    PING = "ping"  # ping联通事件
    BILLING_STARTED = "billing_started"
    BILLING_DELTA = "billing_delta"
    BILLING_SUMMARY = "billing_summary"
    BILLING_CANCELLED = "billing_cancelled"
    BILLING_FINAL = "billing_final"
    # 编排/路由决策事件：把 routing_decision 推给前端展示执行模式/模型档位/选中工具等
    # 与 QueueEvent.BILLING_* 同级，属于编排层事件，由 SingleAgentExecutor / MultiAgentExecutor 在入口发出
    ORCHESTRATOR_ROUTING = "orchestrator_routing"
    ORCHESTRATOR_REJECT = "orchestrator_reject"
    TOOL_CONFIRMATION_REQUIRED = "tool_confirmation_required"
    # 机密记忆读取确认（结构化确认卡片）：召回命中机密记忆但未获授权时，
    # 由对话入口在开流前发出；用户点「允许读取」后同一批记忆即可注入。
    MEMORY_CONFIRMATION_REQUIRED = "memory_confirmation_required"
    # 模糊提问澄清卡片（结构化三选一）：召回判不出用户指哪件事时，下发 A/B 候选，
    # 第三个入口是用户自定义输入（前端渲染，不落消息表）。
    MEMORY_CLARIFY_REQUIRED = "memory_clarify_required"
    # 子任务进度事件（多智能体 DAG 执行专用）
    SUBTASK_STARTED = "subtask_started"
    SUBTASK_RUNNING = "subtask_running"
    SUBTASK_COMPLETED = "subtask_completed"


class AgentThought(BaseModel):
    """智能体推理观察输出内容"""
    id: UUID  # 事件对应的id，同一个事件的id是一样的
    task_id: UUID  # 任务id

    # 事件的推理与观察
    event: QueueEvent
    thought: str = ""  # LLM推理内容
    observation: str = ""  # 观察内容
    confirmation_id: str = ""  # 高风险工具确认记录ID
    confirmation_status: str = ""  # 确认记录状态：pending/confirmed/cancelled
    execution_summary: str = ""  # 预览计划或执行结果摘要
    # 确认卡风险等级与「以后不再询问」资格。历史 SSE 白名单漏了这两个字段，
    # 前端只能按默认 high 渲染，导致中风险确认也显示“高风险”。
    risk_level: str = ""
    grantable: bool = False

    # 工具相关的字段
    tool: str = ""  # 调用工具的名字
    tool_input: dict = Field(default_factory=dict)  # 工具的输入
    # 标准工具标识（`{source_type}:{parts}`），由执行侧从工具 metadata 透传。
    # 缺失时审计只能退回 tool_name，与候选池/治理/统计的 tool_id 对不上。
    tool_id: str = ""
    source_type: str = ""

    # 消息相关的数据
    message: list[dict] = Field(default_factory=dict)  # 推理使用的消息列表
    message_token_count: int = 0  # 消息花费的token数
    cached_token_count: int = 0  # 输入中命中 provider 上下文缓存的 token 数（用于缓存价计费）
    prefix_fingerprint: str = ""  # 「系统提示 + 工具 schema」指纹：同会话相邻轮次不变=前缀稳定
    message_unit_price: float = 0  # 单价
    message_price_unit: float = 0  # 价格单位

    # 答案相关的数据
    answer: str = ""  # LLM生成的最终答案
    answer_token_count: int = 0  # LLM生成答案的token数
    answer_unit_price: float = 0  # 单价
    answer_price_unit: float = 0  # 价格单位

    # Agent推理统计相关
    total_token_count: int = 0  # 总token消耗数量
    total_price: float = 0  # 总价格
    latency: float = 0  # 步骤推理耗时


class AgentResult(BaseModel):
    """智能体推理观察最终结果"""
    query: str = ""  # 原始用户提问
    image_urls: list[str] = Field(default_factory=list)  # 用户的图片输入列表

    message: list[dict] = Field(default_factory=list)  # 产生最终答案的消息列表
    message_token_count: int = 0  # 消息花费的token数
    message_unit_price: float = 0  # 单价
    message_price_unit: float = 0  # 价格单位

    answer: str = ""  # Agent产生的最终答案
    answer_token_count: int = 0  # LLM生成答案的token数
    answer_unit_price: float = 0  # 单价
    answer_price_unit: float = 0  # 价格单位

    total_token_count: int = 0  # 总token消耗数量
    total_price: float = 0  # 总价格
    latency: float = 0  # 总耗时

    status: str = MessageStatus.NORMAL.value  # 消息的状态
    error: str = ""  # 错误信息

    agent_thoughts: list[AgentThought] = Field(default_factory=list)  # 产生答案的推理步骤
