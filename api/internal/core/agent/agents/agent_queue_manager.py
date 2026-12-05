import asyncio
import json
import logging
import queue
import os
import time
import uuid
from queue import Queue
from typing import AsyncGenerator, Generator
from uuid import UUID
from redis import Redis
from internal.core.agent.entities.queue_entity import AgentThought, QueueEvent
from internal.core.agent.failure_utils import build_failure_observation, classify_failure_event
from internal.entity.conversation_entity import InvokeFrom


logger = logging.getLogger(__name__)

_QUEUE_WAIT = object()

#: 监听超时（`listen_timeout` 到达）时下发给用户的说明文案。
#:
#: 2026-12-05 审计补：此前 TIMEOUT 事件的 `observation` 为空，前端
#: `shared/views/chat-stream.ts` 只能硬编码中文兜底。而同一链路的 `error`
#: 事件是从 `data.observation` 读后端文案——两条终态口径不一致，且硬编码
#: 中文无法随语言切换。现改由后端下发，前端优先使用（无文案时才兜底）。
TIMEOUT_OBSERVATION = (
    "本次执行等待超时，没能拿到结果。可以重试，或把任务拆小一些再试。"
)


class AgentQueueManager:
    """智能体队列管理器"""
    user_id: UUID
    invoke_from: InvokeFrom
    redis_client: Redis
    _queues: dict[str, Queue]
    _async_queues: dict[str, asyncio.Queue]
    _terminal_events: dict[str, set[str]]
    _DEFAULT_LISTEN_TIMEOUT_SECONDS: int = 86400
    _EVENT_TTL_SECONDS: int = 86400

    def __init__(
            self,
            user_id: UUID,
            invoke_from: InvokeFrom,
    ) -> None:
        """构造函数，初始化智能体队列管理器"""
        # 1.初始化数据
        self.user_id = user_id
        self.invoke_from = invoke_from
        self._queues = {}
        self._async_queues = {}
        self._terminal_events = {}

        # 2.内部初始化redis_client
        from app.http.module import injector
        self.redis_client = injector.get(Redis)

    def _next_event(self, task_id: UUID):
        """读取下一个事件；内存或 Redis 模式都返回统一语义。"""
        if self._redis_consume_enabled():
            status, item = self._read_persisted_event(task_id)
            if status == "empty":
                return _QUEUE_WAIT
            if status == "stop":
                return None
            if status == "event":
                return item
            if status == "error":
                logger.warning("Redis 事件读取失败，回退内存队列", exc_info=True)
        try:
            item = self.queue(task_id).get(timeout=1)
            return item
        except queue.Empty:
            return _QUEUE_WAIT

    def _emit_heartbeats(
        self,
        task_id: UUID,
        start_time: float,
        last_ping_time: int,
        listen_timeout: int,
    ) -> int:
        elapsed_time = time.time() - start_time
        if elapsed_time // 10 > last_ping_time:
            self.publish(task_id, AgentThought(
                id=uuid.uuid4(),
                task_id=task_id,
                event=QueueEvent.PING.value,
            ))
            last_ping_time = int(elapsed_time // 10)
        if elapsed_time >= listen_timeout:
            # 用户可读文案由后端下发（2026-12-05 补）：此前 observation 为空，
            # 前端 `chat-stream.ts` 只能硬编码中文兜底——同一条链路上 `error`
            # 事件取 `data.observation`（后端权威），只有 timeout 走前端常量，
            # 口径不一致且无法 i18n。
            self.publish(task_id, AgentThought(
                id=uuid.uuid4(),
                task_id=task_id,
                event=QueueEvent.TIMEOUT.value,
                observation=TIMEOUT_OBSERVATION,
            ))
        if self._is_stopped(task_id):
            self.publish(task_id, AgentThought(
                id=uuid.uuid4(),
                task_id=task_id,
                event=QueueEvent.STOP.value,
            ))
        return last_ping_time

    @classmethod
    def _redis_consume_enabled(cls) -> bool:
        return str(os.getenv("AGENT_QUEUE_REDIS_CONSUME", "")).strip().lower() in {
            "1",
            "true",
            "yes",
        }

    def _read_persisted_event(self, task_id: UUID) -> tuple[str, object | None]:
        """从 Redis 事件日志读取下一条事件。"""
        try:
            key = self._event_stream_key(task_id)
            raw = self.redis_client.lpop(key)
            if raw is None:
                return "empty", None
            data = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
            if data.get("__stop__"):
                return "stop", None
            if data.get("event"):
                data["event"] = QueueEvent(str(data["event"]))
            if not isinstance(data.get("message"), list):
                data["message"] = []
            return "event", AgentThought.model_validate(data)
        except Exception as exc:
            logger.warning("Redis 事件读取失败: %s", exc)
            return "error", None

    def listen(self, task_id: UUID) -> Generator:
        """监听队列返回的生成式数据"""
        # 1.定义基础数据记录超时时间、开始时间、最后一次ping通时间
        listen_timeout = self._read_listen_timeout_seconds()
        start_time = time.time()
        last_ping_time = 0

        # 2.创建循环队列执行死循环读取数据，直到超时或者数据读取完毕
        while True:
            item = self._next_event(task_id)
            last_ping_time = self._emit_heartbeats(
                task_id,
                start_time,
                last_ping_time,
                listen_timeout,
            )
            if item is _QUEUE_WAIT:
                continue
            if item is None:
                break
            yield item

    async def alisten(self, task_id: UUID) -> AsyncGenerator:
        """async 监听队列，供异步 Agent 执行流消费事件（与 listen 语义一致）。

        Agent 在事件循环中执行（asyncio 任务），节点通过 publish 发布事件，
        事件经 asyncio.Queue 桥接，本生成器在循环中消费并周期性
        检测 ping / 超时 / 停止状态。
        """
        # 1.定义基础数据记录超时时间、开始时间、最后一次ping通时间
        listen_timeout = self._read_listen_timeout_seconds()
        start_time = time.time()
        last_ping_time = 0

        # 2.获取（或创建）该任务的异步队列
        async_q = self._get_or_create_async_queue(task_id)

        # 3.创建循环队列执行死循环读取数据，直到超时或者数据读取完毕
        while True:
            if self._redis_consume_enabled():
                item = self._next_event(task_id)
            else:
                try:
                    item = await asyncio.wait_for(async_q.get(), timeout=1)
                except asyncio.TimeoutError:
                    item = _QUEUE_WAIT
            last_ping_time = self._emit_heartbeats(
                task_id,
                start_time,
                last_ping_time,
                listen_timeout,
            )
            if item is _QUEUE_WAIT:
                continue
            if item is None:
                break
            yield item

    def _get_or_create_async_queue(self, task_id: UUID) -> asyncio.Queue:
        """获取（或创建）任务对应的异步队列。"""
        async_q = self._async_queues.get(str(task_id))
        if async_q is None:
            async_q = asyncio.Queue()
            self._async_queues[str(task_id)] = async_q
        return async_q

    @classmethod
    def _read_listen_timeout_seconds(cls) -> int:
        """读取监听超时时间，默认放宽到长任务可完成的范围。

        优先级：admin 全局控制配置 runtime_limits.agent_listen_timeout_seconds
        > 环境变量 AGENT_LISTEN_TIMEOUT_SECONDS（首启兜底）> 内置默认。
        """
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            admin_value = GlobalControlConfigService.get_runtime_limit(
                "agent_listen_timeout_seconds"
            )
        except Exception:
            admin_value = None
        if admin_value is not None:
            return admin_value

        raw_value = str(os.getenv("AGENT_LISTEN_TIMEOUT_SECONDS", "")).strip()
        if not raw_value:
            return cls._DEFAULT_LISTEN_TIMEOUT_SECONDS

        try:
            parsed_value = int(raw_value)
        except ValueError:
            return cls._DEFAULT_LISTEN_TIMEOUT_SECONDS

        return parsed_value if parsed_value > 0 else cls._DEFAULT_LISTEN_TIMEOUT_SECONDS

    def stop_listen(self, task_id: UUID) -> None:
        """停止监听队列信息"""
        self.queue(task_id).put(None)

    def publish_error(self, task_id: UUID, error) -> None:
        """发布错误信息到队列"""
        if isinstance(error, BaseException):
            self.publish_failure(task_id, error)
            return

        self.publish(task_id, AgentThought(
            id=uuid.uuid4(),
            task_id=task_id,
            event=QueueEvent.ERROR.value,
            observation=str(error),
        ))

    def publish_failure(self, task_id: UUID, error, context: str = "") -> None:
        """发布已归类的异常终态事件。"""
        failure_event = classify_failure_event(error)
        observation = build_failure_observation(error, context)
        self.publish(task_id, AgentThought(
            id=uuid.uuid4(),
            task_id=task_id,
            event=failure_event.value,
            observation=observation,
        ))

    def _is_stopped(self, task_id: UUID) -> bool:
        """检测任务是否停止"""
        task_stopped_cache_key = self.generate_task_stopped_cache_key(task_id)
        result = self.redis_client.get(task_stopped_cache_key)

        if result is not None:
            return True
        return False

    def publish(self, task_id: UUID, agent_thought: AgentThought, *, ephemeral: bool = False) -> None:
        """发布事件信息到队列

        ``ephemeral``：只走实时通道（进程内同步/异步队列），**不写 Redis 事件日志**。
        长任务的增量输出帧频率高、只服务当前 SSE 会话，走 Redis 会让事件日志膨胀；
        终态事件仍按原逻辑持久化，跨进程/恢复场景不受影响。
        """
        event_value = str(getattr(agent_thought.event, "value", agent_thought.event) or "")
        terminal_events = {
            QueueEvent.STOP.value,
            QueueEvent.ERROR.value,
            QueueEvent.TIMEOUT.value,
            QueueEvent.AGENT_END.value,
        }
        billing_passthrough_events = {
            QueueEvent.BILLING_FINAL.value,
            QueueEvent.BILLING_CANCELLED.value,
            QueueEvent.BILLING_SUMMARY.value,
        }
        if self._terminal_events.get(str(task_id)):
            if event_value not in self._terminal_events.get(str(task_id), set()) and event_value not in billing_passthrough_events:
                return
        if event_value in terminal_events:
            task_terminal_events = self._terminal_events.setdefault(str(task_id), set())
            if event_value in task_terminal_events:
                return
            task_terminal_events.add(event_value)

        # 1.将事件添加到同步队列（兼容同步消费路径 listen）
        self.queue(task_id).put(agent_thought)

        # 1.1 同时写入异步队列（供异步消费路径 alisten 消费；未创建则跳过）
        # 异步 Agent 在事件循环中执行，publish 处于同一 loop 线程，put_nowait 安全；
        # 同步路径跨线程写入时兜底忽略（异步队列仅在 alisten 创建后使用）。
        # 使用 getattr 兼容 __new__ 构造的测试实例（未运行 __init__）。
        async_queues = getattr(self, "_async_queues", None)
        async_q = async_queues.get(str(task_id)) if async_queues else None
        if async_q is not None:
            try:
                async_q.put_nowait(agent_thought)
            except RuntimeError:
                pass

        # 2.检测事件类型是否为需要停止的类型，涵盖STOP、ERROR、TIMEOUT、AGENT_END
        if event_value in terminal_events:
            self.stop_listen(task_id)
            # 2.1 异步队列同步发送终止信号（None）
            async_q = async_queues.get(str(task_id)) if async_queues else None
            if async_q is not None:
                try:
                    async_q.put_nowait(None)
                except RuntimeError:
                    pass

        # 3.事件日志持久化：Redis 可用时追加事件，供跨进程/恢复场景使用
        #    ephemeral（增量输出帧）只走实时通道，不落 Redis。
        if not ephemeral:
            self._persist_event(task_id, agent_thought)

    def _persist_event(self, task_id: UUID, agent_thought: AgentThought) -> None:
        """把事件追加到 Redis 流式日志；Redis 不可用时静默跳过。"""
        try:
            key = self._event_stream_key(task_id)
            # 落盘前剥离 `message`（推理用的完整消息列表）：它是 Agent 内部循环的
            # 输入快照，含 system prompt + 全量历史，实测单个事件因此达 **537KB**
            # （整个事件 538KB，99.8% 来自这一个字段）。事件日志供「前端展示 /
            # 跨进程回放」使用，消费方只读 thought / observation / tool /
            # tool_input，从不读 message。
            # 不剥离的后果（2026-12-04 实测）：一个长任务的事件 list 涨到 68MB，
            # 宿主机内存打满 → 容器反复重启 → 对话提交 503。
            event_payload = agent_thought.model_dump(mode="json")
            event_payload.pop("message", None)
            payload = json.dumps(event_payload, ensure_ascii=False)
            self.redis_client.rpush(key, payload)
            self.redis_client.expire(key, self._EVENT_TTL_SECONDS)
            event_value = str(
                getattr(agent_thought.event, "value", agent_thought.event) or ""
            )
            if event_value in {
                QueueEvent.STOP.value,
                QueueEvent.ERROR.value,
                QueueEvent.TIMEOUT.value,
                QueueEvent.AGENT_END.value,
            }:
                self.redis_client.rpush(key, json.dumps({"__stop__": True}))
        except Exception:
            pass

    @classmethod
    def _event_stream_key(cls, task_id: UUID) -> str:
        return f"agent:queue:{task_id}:events"

    def queue(self, task_id: UUID) -> Queue:
        """根据传递的task_id获取对应的任务队列信息"""
        # 1.从队列字典中获取对应的任务队列
        q = self._queues.get(str(task_id))

        # 2.检测队列是否存在，如果不存在则创建队列，并添加缓存键标识
        if not q:
            # 3.添加缓存键标识
            user_prefix = "account" if self.invoke_from in [
                InvokeFrom.WEB_APP, InvokeFrom.DEBUGGER, InvokeFrom.ASSISTANT_AGENT
            ] else "end-user"

            # 4.设置任务对应的缓存键，代表这次任务已经开始了
            self.redis_client.setex(
                self.generate_task_belong_cache_key(task_id),
                1800,
                f"{user_prefix}-{str(self.user_id)}",
            )

            # 5.将任务队列添加到队列字典中
            q = Queue()
            self._queues[str(task_id)] = q

        return q

    @classmethod
    def set_stop_flag(
        cls,
        task_id: UUID,
        invoke_from: InvokeFrom,
        user_id: UUID,
        *,
        force: bool = False,
    ) -> None:
        """根据传递的任务id+调用来源停止某次会话。

        ``force``：任务刚提交、Celery 尚未发布首帧时 belong key 还不存在；
        此时显式停止仍必须落停止标记，否则跨进程取消令牌看不到，任务会继续跑。
        调用方须先校验消息归属，再传 ``force=True``。
        """
        # 1.获取redis_client客户端
        from app.http.module import injector
        redis_client = injector.get(Redis)

        stopped_cache_key = cls.generate_task_stopped_cache_key(task_id)

        # 2.获取当前任务的缓存键
        result = redis_client.get(cls.generate_task_belong_cache_key(task_id))
        if not result:
            # 3.任务尚未开始：非强制调用保持原语义（没有执行中的任务可停）；
            #    显式停止（已校验归属）则直接落停止标记，供执行侧启动时立即退出。
            if force:
                redis_client.setex(stopped_cache_key, 600, 1)
            return

        # 4.计算对应缓存键的结果
        user_prefix = "account" if invoke_from in [
            InvokeFrom.WEB_APP, InvokeFrom.DEBUGGER, InvokeFrom.ASSISTANT_AGENT
        ] else "end-user"
        if result.decode("utf-8") != f"{user_prefix}-{str(user_id)}":
            return

        # 5.生成停止键标识
        redis_client.setex(stopped_cache_key, 600, 1)

    @classmethod
    def generate_task_belong_cache_key(cls, task_id: UUID) -> str:
        """生成任务专属的缓存键"""
        return f"generate_task_belong:{str(task_id)}"

    @classmethod
    def generate_task_stopped_cache_key(cls, task_id: UUID) -> str:
        """生成任务已停止的缓存键"""
        return f"generate_task_stopped:{str(task_id)}"
