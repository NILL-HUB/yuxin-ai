import asyncio
import uuid
from abc import abstractmethod
from contextlib import nullcontext
import logging
from threading import Thread
from typing import Optional, Any, Iterator, AsyncIterator
from internal.context import is_active_app
from langchain_core.load import Serializable
from pydantic import ConfigDict, PrivateAttr
from langchain_core.runnables import Runnable, RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from internal.core.agent.entities.agent_entity import AgentConfig, AgentState
from internal.core.agent.entities.queue_entity import AgentResult, AgentThought, QueueEvent
from internal.core.agent.usage_utils import summarize_agent_thoughts
from internal.exception import FailException
from internal.lib.runtime_context import session_scope
from .agent_queue_manager import AgentQueueManager


def merge_authorized_tools(input_authorized, pre_authorized, *, task_marker: str = "") -> list[str]:
    """合并「本轮已授权工具」与「预授权工具」（审批确认后续跑注入），去重保序。

    预授权来源：用户已在审批中心确认过的工具（ApprovalResumeService 续跑时经
    AgentConfig.pre_authorized_tools 注入），使 Agent 直接执行、不再重复弹确认。

    ``task_marker``（阶段 2b）：传入当前轮的 ``@{task_id}`` 后，预授权项以
    「工具名@本轮task」写入——与工具节点的本轮授权判定口径一致，既保证复活轮
    直接执行，又保证授权不跨轮残留（checkpoint 会把该名单带回后续轮）。
    """
    merged: list[str] = []
    for name in list(input_authorized or []):
        text = str(name or "").strip()
        if text and text not in merged:
            merged.append(text)
    for name in list(pre_authorized or []):
        text = str(name or "").strip()
        if not text:
            continue
        scoped = f"{text}{task_marker}" if task_marker else text
        if scoped not in merged:
            merged.append(scoped)
    return merged


class BaseAgent(Serializable, Runnable):
    """基于Runnable的基础智能体基类"""
    name: str = "default_agent"  # 添加默认名称
    llm: Any
    agent_config: AgentConfig
    _agent: CompiledStateGraph = PrivateAttr(None)
    _agent_queue_manager: AgentQueueManager = PrivateAttr(None)

    model_config = ConfigDict(arbitrary_types_allowed=True)

    def __init__(
            self,
            llm: Any,
            agent_config: AgentConfig,
            *args,
            **kwargs,
    ):
        """构造函数，初始化智能体图结构程序"""
        super().__init__(*args, llm=llm, agent_config=agent_config, **kwargs)
        self._agent = self._build_agent()
        self._agent_queue_manager = AgentQueueManager(
            user_id=agent_config.user_id,
            invoke_from=agent_config.invoke_from,
        )

    @abstractmethod
    def _build_agent(self) -> CompiledStateGraph:
        """构建智能体函数，等待子类实现"""
        raise NotImplementedError("_build_agent()未实现")

    def _resolve_checkpoint_config(self, config: Optional[RunnableConfig] = None) -> Optional[RunnableConfig]:
        """确保启用了 checkpointer 时 config 携带 thread_id。

        优先级：
        1. 调用方显式传入的 thread_id（跨请求恢复）——原样透传；
        2. agent_config.checkpoint_thread_id（进程级 checkpoint 的稳定线程标识，
           如 conversation_id）——崩溃后以同一 thread_id 续跑的关键；
        3. 兜底生成随机 thread_id 保证图可正常执行（单请求内不跨请求恢复）。
        未启用 checkpointer 时原样返回。
        """
        if not getattr(self.agent_config, "enable_checkpoint", False):
            return config
        if config is not None and (config.get("configurable") or {}).get("thread_id"):
            return config
        stable_thread_id = (
            getattr(self.agent_config, "checkpoint_thread_id", "") or ""
        ).strip()
        effective = dict(config or {})
        configurable = dict(effective.get("configurable") or {})
        thread_id = stable_thread_id or str(uuid.uuid4())
        # 同一会话内**不同 Agent 类型必须分线程**：FunctionCallAgent 与 DeepThinkingAgent
        # 的图结构不同（节点集合不一致），共用一个 thread_id 会互相恢复对方的状态
        # （2026-10-19 排查：同一会话的普通轮与深度思考轮共用 conv:<id>，属跨模式串状态）。
        # 追加 agent 名既隔离类型，又保证「同一类型崩溃后仍能续跑」。
        agent_name = str(getattr(self, "name", "") or "").strip()
        if stable_thread_id and agent_name:
            thread_id = f"{stable_thread_id}:{agent_name}"
        configurable["thread_id"] = thread_id
        effective["configurable"] = configurable
        return effective

    def invoke(self, input: AgentState, config: Optional[RunnableConfig] = None) -> AgentResult:
        """块内容响应，一次性生成完整内容后返回"""
        # 1.调用stream方法获取流式事件输出数据
        content = input["messages"][0].content
        query = ""
        image_urls = []
        if isinstance(content, str):
            query = content
        elif isinstance(content, list):
            query = content[0]["text"]
            image_urls = [chunk["image_url"]["url"] for chunk in content if chunk.get("type") == "image_url"]
        agent_result = AgentResult(query=query, image_urls=image_urls)
        agent_thoughts = {}
        for agent_thought in self.stream(input, config):
            # 2.提取事件id并转换成字符串
            event_id = str(agent_thought.id)

            # 3.除了ping事件，其他事件全部记录
            if agent_thought.event != QueueEvent.PING:
                # 4.单独处理agent_message事件，因为该事件为数据叠加
                if agent_thought.event == QueueEvent.AGENT_MESSAGE:
                    # 5.检测是否已存储了事件
                    if event_id not in agent_thoughts:
                        # 6.初始化智能体消息事件
                        agent_thoughts[event_id] = agent_thought
                    else:
                        # 7.叠加智能体消息事件
                        agent_thoughts[event_id] = agent_thoughts[event_id].model_copy(update={
                            "thought": agent_thoughts[event_id].thought + agent_thought.thought,
                            "answer": agent_thoughts[event_id].answer + agent_thought.answer,
                            "latency": agent_thought.latency,
                        })
                    # 8.更新智能体消息答案
                    agent_result.answer += agent_thought.answer
                else:
                    # 9.处理其他类型的智能体事件，类型均为覆盖
                    agent_thoughts[event_id] = agent_thought

                    # 10.单独判断是否为异常消息类型，如果是则修改状态并记录错误
                    if agent_thought.event in [QueueEvent.STOP, QueueEvent.TIMEOUT, QueueEvent.ERROR]:
                        agent_result.status = agent_thought.event
                        agent_result.error = agent_thought.observation if agent_thought.event == QueueEvent.ERROR else ""

        # 11.将推理字典转换成列表并存储
        agent_result.agent_thoughts = [agent_thought for agent_thought in agent_thoughts.values()]

        # 12.完善message
        agent_result.message = next(
            (agent_thought.message for agent_thought in agent_thoughts.values()
             if agent_thought.event == QueueEvent.AGENT_MESSAGE),
            []
        )

        # 13.更新消息级统计
        usage_summary = summarize_agent_thoughts(agent_thoughts.values())
        agent_result.total_token_count = usage_summary.total_token_count
        agent_result.total_price = usage_summary.total_price
        agent_result.latency = usage_summary.latency

        return agent_result

    def stream(
            self,
            input: AgentState,
            config: Optional[RunnableConfig] = None,
            **kwargs: Optional[Any],
    ) -> Iterator[AgentThought]:
        """流式输出，每个Not节点或者LLM每生成一个token时则会返回相应内容"""
        # 1.检测子类是否已构建Agent智能体，如果未构建则抛出错误
        if not self._agent:
            raise FailException("智能体未成功构建，请核实后尝试")

        # 2.构建对应的任务id及数据初始化
        input["task_id"] = input.get("task_id", uuid.uuid4())
        input["history"] = input.get("history", [])
        input["iteration_count"] = input.get("iteration_count", 0)
        input["pending_skill_prompts"] = input.get("pending_skill_prompts", [])
        input["authorized_tools"] = merge_authorized_tools(
            input.get("authorized_tools"),
            getattr(self.agent_config, "pre_authorized_tools", None),
            task_marker=f"@{input['task_id']}",
        )

        # 3.创建子线程并执行；子线程不会继承 Flask app context，因此需要在运行时显式补上下文
        runtime_flask_app = getattr(self.agent_config, "runtime_flask_app", None)

        def _invoke_agent() -> None:
            app_context = nullcontext()
            if runtime_flask_app is not None and not is_active_app(runtime_flask_app):
                app_context = runtime_flask_app.app_context()
            # session_scope 与 app_context 组合：线程退出时归还 scoped_session，
            # 否则图执行期间开启的事务会以 idle in transaction 悬空占用连接。
            with app_context, session_scope():
                try:
                    # 图节点已 async 化（_llm_node 使用 astream），同步 invoke 无法执行
                    # async 节点，因此在子线程内用 asyncio.run 驱动 ainvoke（每线程独立事件循环）
                    asyncio.run(self._agent.ainvoke(input, self._resolve_checkpoint_config(config)))
                except Exception as error:
                    logging.exception("智能体执行线程发生异常: %s", error)
                    self._agent_queue_manager.publish_failure(
                        input["task_id"],
                        error,
                        context="智能体执行异常",
                    )

        thread = Thread(target=_invoke_agent)
        thread.start()

        # 4.调用队列管理器监听数据并返回迭代器
        try:
            yield from self._agent_queue_manager.listen(input["task_id"])
        finally:
            is_alive = getattr(thread, "is_alive", None)
            if callable(is_alive) and is_alive():
                join = getattr(thread, "join", None)
                if callable(join):
                    join(timeout=10)
                if callable(is_alive) and is_alive():
                    logging.warning("Agent 子线程在 join(10s) 后仍在运行，task_id=%s", input.get("task_id"))

    async def astream(
            self,
            input: AgentState,
            config: Optional[RunnableConfig] = None,
            **kwargs: Optional[Any],
    ) -> AsyncIterator[AgentThought]:
        """异步流式输出。

        LangGraph 编译图在事件循环中直接执行（``ainvoke``，节点若为 async 可并行），
        节点发布的事件经 AgentQueueManager 的 asyncio.Queue 桥接回本生成器。
        相比同步 ``stream``（子线程 + 线程队列），本方法不占用额外线程，
        是 asyncio 化链路（uvicorn/Quart/Async SSE）的推荐入口。
        """
        # 1.检测子类是否已构建Agent智能体，如果未构建则抛出错误
        if not self._agent:
            raise FailException("智能体未成功构建，请核实后尝试")

        # 2.构建对应的任务id及数据初始化
        input["task_id"] = input.get("task_id", uuid.uuid4())
        input["history"] = input.get("history", [])
        input["iteration_count"] = input.get("iteration_count", 0)
        input["pending_skill_prompts"] = input.get("pending_skill_prompts", [])
        input["authorized_tools"] = merge_authorized_tools(
            input.get("authorized_tools"),
            getattr(self.agent_config, "pre_authorized_tools", None),
            task_marker=f"@{input['task_id']}",
        )

        # 3.先创建异步队列，确保后续节点 publish 的事件都能被异步消费捕获
        self._agent_queue_manager._get_or_create_async_queue(input["task_id"])

        # 4.在事件循环中创建 Agent 执行任务（LangGraph 原生 async 执行）
        task = asyncio.create_task(self._run_agent_async(input, config))

        # 5.异步监听队列并返回数据
        try:
            async for item in self._agent_queue_manager.alisten(input["task_id"]):
                yield item
        finally:
            try:
                await asyncio.wait_for(task, timeout=10)
            except asyncio.TimeoutError:
                logging.warning("Agent 异步任务在 await(10s) 后仍在运行，task_id=%s", input.get("task_id"))

    async def _run_agent_async(self, input: AgentState, config: Optional[RunnableConfig] = None) -> None:
        """在事件循环中执行 LangGraph 图，异常时发布失败事件（与同步子线程语义一致）。"""
        try:
            await self._agent.ainvoke(input, self._resolve_checkpoint_config(config))
        except Exception as error:
            logging.exception("智能体异步执行发生异常: %s", error)
            self._agent_queue_manager.publish_failure(
                input["task_id"],
                error,
                context="智能体执行异常",
            )

    def has_pending_checkpoint(self) -> bool:
        """该 agent 的稳定 thread（checkpoint_thread_id）是否存在未完成的 checkpoint。

        进程崩溃会留下「checkpoint 已保存、但图有 pending 节点未执行完」的中间态。
        恢复方据此判断：同会话重发请求时应「从断点续跑」而不是追加新输入重新开始。
        未启用 checkpoint / 无稳定 thread_id / 无法查询时返回 False（退化为全新执行）。
        """
        if not getattr(self.agent_config, "enable_checkpoint", False):
            return False
        thread_id = (
            getattr(self.agent_config, "checkpoint_thread_id", "") or ""
        ).strip()
        if not thread_id:
            return False
        # 与 _resolve_checkpoint_config 保持同一命名：稳定 thread 还需追加 agent 类型，
        # 否则查的是不存在的裸 thread，永远判定「无断点」。
        agent_name = str(getattr(self, "name", "") or "").strip()
        if agent_name:
            thread_id = f"{thread_id}:{agent_name}"
        checkpointer = getattr(self._agent, "checkpointer", None)
        if checkpointer is None:
            return False
        try:
            snapshot = checkpointer.get_tuple(
                {"configurable": {"thread_id": thread_id}}
            )
            if snapshot is None:
                return False
            # 必须同时满足：有待写数据，且 checkpoint 里有**待执行节点**（next 非空）。
            # 节点内部抛错会留下 pending_writes（如 __error__），但 next 可能为空——
            # 这种状态 ``ainvoke(None)`` 不会重新执行任何节点，续跑会空等；
            # 只有崩溃发生在 super-step 边界（next 非空）才是真正可续跑的断点。
            pending_writes = getattr(snapshot, "pending_writes", None) or []
            next_nodes = getattr(snapshot, "next", None) or ()
            return bool(pending_writes) and bool(next_nodes)
        except Exception:
            logging.warning(
                "查询 checkpoint 待续跑状态失败 thread_id=%s", thread_id, exc_info=True
            )
            return False

    def resume(
        self,
        config: Optional[RunnableConfig] = None,
        **kwargs: Optional[Any],
    ) -> Iterator[AgentThought]:
        """从断点续跑：驱动 LangGraph 继续执行上次中断后 pending 的节点。

        与 ``stream`` 的区别：不注入新输入（``ainvoke(None)``），LangGraph 从
        checkpoint 记录的最后稳定状态继续执行尚未完成的节点——已执行完的
        工具/LLM 轮不会重放，用户可见内容不会重复。仅当
        :meth:`has_pending_checkpoint` 为 True 时调用才有意义。

        事件流与 ``stream`` 一致（经 AgentQueueManager 桥接），调用方无需区分
        普通执行与续跑执行。
        """
        if not self._agent:
            raise FailException("智能体未成功构建，请核实后尝试")

        input: AgentState = {
            "task_id": uuid.uuid4(),
            "history": [],
            "iteration_count": 0,
            "pending_skill_prompts": [],
            "authorized_tools": [],
            "messages": [],
        }
        runtime_flask_app = getattr(self.agent_config, "runtime_flask_app", None)

        def _resume_agent() -> None:
            app_context = nullcontext()
            if runtime_flask_app is not None and not is_active_app(runtime_flask_app):
                app_context = runtime_flask_app.app_context()
            # 同上：续跑线程同样需要退出时归还 session。
            with app_context, session_scope():
                try:
                    # ainvoke(None)：不追加新输入，续跑 checkpoint 中 pending 的节点
                    asyncio.run(self._agent.ainvoke(None, self._resolve_checkpoint_config(config)))
                except Exception as error:
                    logging.exception("智能体续跑线程发生异常: %s", error)
                    self._agent_queue_manager.publish_failure(
                        input["task_id"],
                        error,
                        context="智能体续跑异常",
                    )

        thread = Thread(target=_resume_agent)
        thread.start()

        try:
            yield from self._agent_queue_manager.listen(input["task_id"])
        finally:
            is_alive = getattr(thread, "is_alive", None)
            if callable(is_alive) and is_alive():
                join = getattr(thread, "join", None)
                if callable(join):
                    join(timeout=10)
                if callable(is_alive) and is_alive():
                    logging.warning("Agent 续跑子线程在 join(10s) 后仍在运行")

    async def ainvoke(self, input: AgentState, config: Optional[RunnableConfig] = None) -> AgentResult:
        """异步块内容响应，一次性生成完整内容后返回（与 invoke 语义一致）。"""
        # 1.调用astream方法获取流式事件输出数据
        content = input["messages"][0].content
        query = ""
        image_urls = []
        if isinstance(content, str):
            query = content
        elif isinstance(content, list):
            query = content[0]["text"]
            image_urls = [chunk["image_url"]["url"] for chunk in content if chunk.get("type") == "image_url"]
        agent_result = AgentResult(query=query, image_urls=image_urls)
        agent_thoughts = {}
        async for agent_thought in self.astream(input, config):
            # 2.提取事件id并转换成字符串
            event_id = str(agent_thought.id)

            # 3.除了ping事件，其他事件全部记录
            if agent_thought.event != QueueEvent.PING:
                # 4.单独处理agent_message事件，因为该事件为数据叠加
                if agent_thought.event == QueueEvent.AGENT_MESSAGE:
                    # 5.检测是否已存储了事件
                    if event_id not in agent_thoughts:
                        # 6.初始化智能体消息事件
                        agent_thoughts[event_id] = agent_thought
                    else:
                        # 7.叠加智能体消息事件
                        agent_thoughts[event_id] = agent_thoughts[event_id].model_copy(update={
                            "thought": agent_thoughts[event_id].thought + agent_thought.thought,
                            "answer": agent_thoughts[event_id].answer + agent_thought.answer,
                            "latency": agent_thought.latency,
                        })
                    # 8.更新智能体消息答案
                    agent_result.answer += agent_thought.answer
                else:
                    # 9.处理其他类型的智能体事件，类型均为覆盖
                    agent_thoughts[event_id] = agent_thought

                    # 10.单独判断是否为异常消息类型，如果是则修改状态并记录错误
                    if agent_thought.event in [QueueEvent.STOP, QueueEvent.TIMEOUT, QueueEvent.ERROR]:
                        agent_result.status = agent_thought.event
                        agent_result.error = agent_thought.observation if agent_thought.event == QueueEvent.ERROR else ""

        # 11.将推理字典转换成列表并存储
        agent_result.agent_thoughts = [agent_thought for agent_thought in agent_thoughts.values()]

        # 12.完善message
        agent_result.message = next(
            (agent_thought.message for agent_thought in agent_thoughts.values()
             if agent_thought.event == QueueEvent.AGENT_MESSAGE),
            []
        )

        # 13.更新消息级统计
        usage_summary = summarize_agent_thoughts(agent_thoughts.values())
        agent_result.total_token_count = usage_summary.total_token_count
        agent_result.total_price = usage_summary.total_price
        agent_result.latency = usage_summary.latency

        return agent_result

    @property
    def agent_queue_manager(self) -> AgentQueueManager:
        """只读属性，返回智能体队列管理器"""
        return self._agent_queue_manager
