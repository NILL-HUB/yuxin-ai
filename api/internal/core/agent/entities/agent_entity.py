from typing import Any
from uuid import UUID
from langchain_core.messages import AnyMessage
from pydantic import BaseModel, Field
from langchain_core.tools import BaseTool
from langgraph.graph import MessagesState

from internal.entity.app_entity import DEFAULT_APP_CONFIG
from internal.entity.conversation_entity import InvokeFrom
from internal.core.agent.entities.tool_policy_entity import DATASET_RETRIEVAL_TOOL_NAME, ToolPolicy


def get_agent_system_prompt_template(template_key: str = "agent_system_prompt_template") -> str:
    """从系统提示词库读取 Agent 身份模板（可管理版本），未命中回退 YAML 内置默认。

    模板包含 ``{preset_prompt}`` / ``{long_term_memory}`` / ``{user_memory}`` /
    ``{tool_description}`` 等占位符，由调用方负责 ``.format()`` 填充。
    提示词默认文本集中在 ``internal/core/prompts/system_prompts.yaml``，
    代码中不再硬编码系统提示词。
    """
    from internal.service.system_prompt_library_service import SystemPromptLibraryService
    return SystemPromptLibraryService().get_prompt_or_default(template_key)


def get_max_iteration_response() -> str:
    """读取 Agent 迭代次数超限回复文案（系统提示词库可管理，YAML 兜底）。"""
    from internal.service.system_prompt_library_service import SystemPromptLibraryService
    return SystemPromptLibraryService().get_prompt_or_default("max_iteration_response")


DEFAULT_AGENT_MAX_ITERATIONS = 60
DEFAULT_AGENT_MAX_ITERATIONS_LIMIT = 500


def resolve_agent_max_iterations() -> int:
    """单轮 Agent 最大工具循环步数（admin runtime_limits 权威）。

    - ``agent_max_iterations``：实际步数，默认 60；
    - ``agent_max_iterations_limit``：管理员允许的上限，默认 500；
    - 实际步数始终被管理员上限钳制（DB 里即使出现越界值也不会突破上限）。

    历史默认 10 步：一个「网页登录 + 读取余额」会被 10 步耗尽，用户看到
    「迭代次数超限」被迫回来说继续。步数上限应交运营按成本/任务复杂度调，
    而不是写死在代码里。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        limit = GlobalControlConfigService.get_runtime_limit(
            "agent_max_iterations_limit"
        )
        if not limit or limit <= 0:
            limit = DEFAULT_AGENT_MAX_ITERATIONS_LIMIT
        value = GlobalControlConfigService.get_runtime_limit("agent_max_iterations")
        if not value or value <= 0:
            value = DEFAULT_AGENT_MAX_ITERATIONS
        return max(1, min(int(value), int(limit)))
    except Exception:
        pass
    return DEFAULT_AGENT_MAX_ITERATIONS


DEFAULT_AGENT_STALL_WARNING_SECONDS = 900


def resolve_agent_hard_runtime_seconds() -> int:
    """单轮 Agent 的绝对硬上限（秒）；0 = 不设上限（默认，对齐 ZCode）。

    硬顶不可靠：长程任务（构建、仿真、批量抓取）会被误杀。只在部署方明确
    需要「到点强制收口」时，由 admin runtime_limits.agent_hard_runtime_seconds
    配一个 >0 的值作为最后防线。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        raw = GlobalControlConfigService().get_config("runtime_limits").get(
            "agent_hard_runtime_seconds"
        )
        if raw is None:
            return 0
        return max(0, min(int(raw), 86400))
    except Exception:
        return 0


def resolve_agent_stall_warning_seconds() -> int:
    """无进展提醒阈值（秒，默认 15 分钟）：只提醒，不终止任务。

    进展 = 新的模型请求/回复、工具开始或结束；等待用户审批不算停滞。
    """
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        value = GlobalControlConfigService.get_runtime_limit(
            "agent_stall_warning_seconds"
        )
        if value and value > 0:
            return max(60, min(int(value), 86400))
    except Exception:
        pass
    return DEFAULT_AGENT_STALL_WARNING_SECONDS


class AgentConfig(BaseModel):
    """智能体配置信息，涵盖：LLM大语言模型、预设prompt、关联插件、知识库、工作流、是否开启长期记忆等内容，后期可以随时扩展"""
    # 代表用户的唯一标识及调用来源，默认来源是WEB_APP
    user_id: UUID
    invoke_from: InvokeFrom = InvokeFrom.WEB_APP

    # 最大迭代次数（admin runtime_limits.agent_max_iterations 可调，受
    # agent_max_iterations_limit 钳制；Agent 构造时应传 resolve_agent_max_iterations()）
    max_iteration_count: int = DEFAULT_AGENT_MAX_ITERATIONS

    # 智能体预设提示词
    # 注意：系统提示词模板不再硬编码在代码中，统一从系统提示词库读取
    # （get_agent_system_prompt_template），Agent 执行时经模板 .format() 注入。
    # 此字段保留为空串以兼容历史调用方，实际模板由各 Agent 内部从系统提示词库解析。
    system_prompt: str = ""
    preset_prompt: str = ""  # 预设prompt，默认为空，该值由前端用户在编排的时候记录，并填充到system_prompt中

    # 智能体长期记忆是否开启
    enable_long_term_memory: bool = False  # 是否开启会话信息汇总/长期记忆

    # 推理强度：none | low | medium | high | max（由指挥官/调用方按任务决定）
    reasoning_effort: str = "medium"

    # LangGraph checkpoint 持久化（对话状态/断点恢复/time travel 基础设施）
    # 启用后需通过 astream/ainvoke 并携带 thread_id（跨请求恢复对话状态）
    enable_checkpoint: bool = False

    # 进程级 checkpoint 的稳定线程标识（thread_id）。
    # 为空时由 _resolve_checkpoint_config 生成随机 thread_id（仅单请求内有效）；
    # 传入稳定标识（如 conversation_id）后，崩溃/重启后以同一 thread_id 重新
    # ainvoke 即从最后 checkpoint 续跑（进程级断点续传）。
    checkpoint_thread_id: str = ""

    # —— 审批挂起-复活（阶段 2）上下文 ——
    # 会话标识：审批记录来源定位与复活重建的输入（assistant_agent 服务可注入；
    # 未注入时由编排层经 checkpoint_thread_id `conv:<id>` 兜底解析）
    conversation_id: UUID | None = None
    # 消息标识：后台任务完成后把终态进度补写到该消息（本轮已结束的兜底落库）
    message_id: UUID | None = None
    # 预授权工具：确认后续跑时注入，让 Agent 直接执行已确认的工具（不再重复弹确认）
    pre_authorized_tools: list[str] = Field(default_factory=list)

    # 运行时 Flask application，用于线程内补充 app context（如附件持久化）
    runtime_flask_app: Any = None

    # 运行时语言模型服务，用于模型请求失败时获取默认兜底模型
    language_model_service: Any = None

    # 运行时停止令牌（CancelToken）：用户点击「停止」时由上层取消。
    # LLM 流式节点逐 chunk 检查，命中后立即结束本轮生成（不再继续工具轮）。
    # 仅进程内使用，不参与序列化/落库。
    cancel_token: Any = None

    # 本轮执行目标（ExecutionTarget）：云端/设备。工具调用期间写入
    # execution_target_context，设备解析器据此禁止云端隐式选默认设备。
    # None=legacy（非对话后台调用保留旧的默认设备解析）。
    execution_target: Any = None

    # 软时间预算（time.monotonic 值）：到点后向工具结果追加「优先收尾」提示，
    # 但不打断执行；真正的硬截止由 CancelToken/运行看门狗负责。0=未设置。
    soft_deadline: float = 0.0

    # 子代理标记：多智能体派发的子任务为 True。子代理仍可召回记忆供推理，
    # 但不发布用户面「我记得你…」进度行（主代理已有一条，重复展示会让用户困惑）。
    is_subagent: bool = False

    # 子代理宿主上下文（SubagentHostContext）：只由主链路装配期注入，
    # 随 AgentConfig 进入 Agent 执行线程；FunctionCallAgent 在每次工具调用前
    # set 到 ContextVar（与 execution_target 同模式），工具侧只读。
    subagent_host: Any = None

    # 子代理掌控的 subagent_id（仅 is_subagent 的掌控链路注入）：挂起审批时写入
    # 确认记录 resume_context，审批确认后据此「复活」该子代理而不是重开主对话轮。
    subagent_id: str = ""

    # 智能体使用的工具列表
    tools: list[BaseTool] = Field(default_factory=list)

    # 工具运行时策略
    tool_policy: ToolPolicy = Field(default_factory=ToolPolicy)

    # 审核配置
    review_config: dict = Field(default_factory=lambda: DEFAULT_APP_CONFIG["review_config"])


class AgentState(MessagesState):
    """智能体状态类"""
    task_id: UUID  # 该次状态对应的任务id，每次运行时会使用独立的任务id
    iteration_count: int  # 迭代次数，默认为0
    history: list[AnyMessage]  # 短期记忆(历史记录)
    long_term_memory: str  # 长期记忆
    pending_skill_prompts: list[dict[str, Any]]  # 已按需加载、等待在本轮注入的 prompt-only skill 正文
    user_memory: str  # 用户长期记忆召回内容
    user_goals: str  # 活跃用户长期目标（TurnContext 独立 section；由 UserGoalService 提供）
    turn_context_sections: list[dict[str, Any]]  # 本轮扩展动态来源 section（待办/日程/后台任务/主动动态/工作台）
    # 本轮 LLM 的前言/推理摘要：作为下一条「思考/汇报」叙述与工具卡的口语线索。
    # 由 _llm_node 写入，_tools_node 读取；没有时为空串（前端走通用文案）。
    narration_cue: str
    authorized_tools: list[str] = Field(default_factory=list)  # 用户本轮已授权的高风险工具
    # 本轮已被用户取消 / 等待超时的高风险工具：再次调用时不再弹审批卡、不再等 600s
    # （历史缺陷：模型被拒后会重试，每次重新等待授权，实测把一轮拖到 21 分钟）
    denied_tools: list[str] = Field(default_factory=list)
    # 阶段 2b 挂起标记：等待确认窗口耗尽且续跑功能开启时置 True，
    # 工具节点据此结束本轮（释放 worker/流），不再回到 LLM 继续推理。
    approval_suspended: bool = False
    # 本轮最新待办（todo 工具结果的权威全量清单）：LLM 给出最终回答时据此把
    # 「任务拆解」卡收口为已完成（error/cancelled 保留），与深度路径最终快照同语义。
    todo_steps: list[dict[str, Any]] = Field(default_factory=list)
    # 本轮是否真的更新过 todo（checkpoint 会跨轮带 todo_steps；没有这个标记时
    # 最终快照会把上一轮的清单重新发一遍，用户会看到与本轮无关的“计划”卡）。
    todo_steps_updated: bool = False
    # 模型已调用 request_clarification：本轮到此结束，等用户补充信息后再开新一轮。
    clarification_pending: bool = False
    # 工具结果声明 hard_stop（如桌面端离线）：本轮立即结束，禁止模型继续用
    # 终端/沙箱/静态抓取绕路。由 _tools_node 置位，_tools_after_condition 收口。
    # 注意：hard_stop 只用于「依赖能力不可用」与绝对安全上限，验证码/瞬时失败
    # 必须走 agent_directive（作用域停止），不得让单个工具结束整个任务。
    hard_stop: bool = False
    # 循环守卫：同一动作签名（tool + 规范化参数）在本轮出现的次数。
    # 第 MAX_REPEATED_ACTIONS 次起不再执行，改为把「没有新进展」回灌模型。
    action_counts: dict[str, int] = Field(default_factory=dict)
    # 本轮被 agent_directive 停用的工具（工具名 → 原因码，如 captcha）。
    blocked_tools: dict[str, str] = Field(default_factory=dict)
    # 同轮检索预算（search/extract/total 计数，按 guard_task_id 复位）。
    # 见 internal/core/agent/retrieval_budget.py：用尽后不再发起网络检索。
    retrieval_counts: dict[str, int] = Field(default_factory=dict)
    # 软时间预算提示是否已发送（避免每批重复提示）。
    budget_warning_sent: bool = False
    # 循环守卫所属任务 id：checkpoint（thread_id=conv:<id>）会跨轮恢复 AgentState，
    # 计数/停用工具必须按「当轮 task_id」重置，否则上一轮的验证码停用会带到下一轮。
    guard_task_id: str = ""
    # 本轮已完成的工具动作台账（异步思考摘要的快照来源；跨批累积，整轮可见）
    narration_actions: list[dict[str, Any]] = Field(default_factory=list)
    # 异步摘要版本号（每批递增；前端只接受更高 revision，防乱序覆盖）
    narration_revision: int = 0
