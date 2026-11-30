"""LangGraph RedisSaver 工厂（AsyncRedisSaver 统一承载 + 跨事件循环自适应）。

为 Agent 图执行提供基于 Redis 的 checkpoint 持久化能力
（对话状态保存、断点恢复、进程级崩溃续跑的基础设施）。

设计原则：
- 懒加载 + 模块级单例：避免每次请求重复创建 Redis 连接
- 异常降级：Redis 不可用或依赖缺失时返回 None（不启用持久化，Agent 照常执行）
- **AsyncRedisSaver 统一承载**：langgraph-checkpoint-redis 的 AsyncRedisSaver
  同时实现 async（aget_tuple/aput…）与 sync（get_tuple/put…）方法，可被
  ``astream``（事件循环内）与 ``stream``（子线程 + ``asyncio.run``）两条链路复用。

跨事件循环问题与解决：
    base_agent 同步链路（``stream``）每请求在子线程内 ``asyncio.run`` 新建事件
    循环；AsyncRedisSaver 底层 redis.asyncio 连接绑定首个事件循环，跨循环复用
    会抛 "Event loop is closed"。``LoopAwareAsyncRedisSaver`` 继承
    AsyncRedisSaver（天然是 BaseCheckpointSaver，可通过 graph.compile 类型校验），
    在每次读写前检测当前事件循环是否变化，变化则先断开旧连接池再 ``asetup()``
    重建，使单例 saver 可在任意线程/循环安全复用（已用真实 Redis 8 验证）。
"""
import asyncio
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

_async_redis_saver: Any = None
_async_redis_saver_attempted: bool = False

# 顶层 import AsyncRedisSaver 作为子类基类（仅当依赖可用时；缺失时整个
# get_async_checkpointer 在 try 内降级，但类定义需要基类存在——因此 import
# 放在函数内不可行，这里用 try 兜底，缺依赖时降级到最小基类不可用标记）。
try:
    from langgraph.checkpoint.redis.aio import AsyncRedisSaver as _AsyncRedisSaverBase
except Exception:  # pragma: no cover - 依赖缺失时
    _AsyncRedisSaverBase = None  # type: ignore[assignment,misc]


def _redis_connection_args() -> dict[str, Any]:
    """从环境变量构造 Redis 连接参数（与 redis_extension 同源）。"""
    return {
        "host": os.getenv("REDIS_HOST", "localhost"),
        "port": int(os.getenv("REDIS_PORT", 6379) or 6379),
        "username": os.getenv("REDIS_USERNAME", None),
        "password": os.getenv("REDIS_PASSWORD", None),
        "db": int(os.getenv("REDIS_DB", 0) or 0),
        "socket_connect_timeout": 5,
        "socket_timeout": 5,
        "health_check_interval": 30,
        "decode_responses": False,
    }


def _checkpoint_ttl_config() -> dict[str, Any] | None:
    """读取 checkpoint TTL（分钟）；来源 admin context_budget，默认 3 天。

    ``AsyncRedisSaver`` 的 ttl 结构是 ``{"default_ttl": minutes}``；
    读不到配置时返回默认值，避免无 TTL 导致 Redis 单会话无上限增长。
    """
    minutes = 3 * 24 * 60
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        section = GlobalControlConfigService.get_config("context_budget") or {}
        value = section.get("checkpoint_ttl_minutes")
        if isinstance(value, (int, float)) and value > 0:
            minutes = int(value)
    except Exception:
        logger.debug("读取 checkpoint TTL 失败，使用默认值", exc_info=True)
    return {"default_ttl": minutes}


if _AsyncRedisSaverBase is not None:

    class LoopAwareAsyncRedisSaver(_AsyncRedisSaverBase):  # type: ignore[misc,valid-type]
        """AsyncRedisSaver 子类：checkpoint 读写前自适应当前事件循环。

        Agent 同步链路每个请求用独立 ``asyncio.run``（新事件循环），redis.asyncio
        连接绑定旧循环后在新循环复用会报 "Event loop is closed"。本子类在每次
        checkpoint 读写前比较当前 loop 与上次绑定的 loop，不一致则断开旧连接池
        并重新 ``asetup()``（幂等建索引），保证单例在跨线程/跨循环场景安全复用。
        """

        def __init__(self) -> None:
            connection_args = _redis_connection_args()
            connection_args.pop("decode_responses", None)
            import redis.asyncio as aioredis

            redis_client = aioredis.Redis(**connection_args)
            # TTL 是长会话的兜底：没有它，单会话 checkpoint 会永久累积。
            super().__init__(redis_client=redis_client, ttl=_checkpoint_ttl_config())
            # 强引用当前绑定的 loop：不能用 id(loop) 判等——loop 关闭后对象被回收，
            # 新 loop 可能分配到同一地址，导致误判「同一循环」而继续用已关闭连接
            # （实测：正是跨请求每次 prune 都报 Event loop is closed 的直接原因）。
            self._bound_loop: Any = None

        async def _rebind_loop(self) -> bool:
            """事件循环变化时断开旧连接池并重新绑定；返回是否发生了切换。

            只负责「换连接」，不建索引——建索引由调用方决定（``_ensure_loop``
            在切换后补一次 ``super().asetup()``；显式 ``asetup`` 自己会执行）。
            先记录新 loop 再断开，避免 ``asetup`` 内部再次进入本方法。
            """
            try:
                current = asyncio.get_running_loop()
            except RuntimeError:
                return False
            if self._bound_loop is current and not current.is_closed():
                return False
            previous = self._bound_loop
            self._bound_loop = current
            # 首次绑定：连接池还没建立任何连接，无需断开（也避免误伤 pool 状态）。
            if previous is None:
                return True
            redis_client = getattr(self, "_redis", None)
            if redis_client is not None:
                try:
                    pool = getattr(redis_client, "connection_pool", None)
                    if pool is not None:
                        await pool.disconnect()
                except Exception:
                    logger.debug("断开旧事件循环 Redis 连接池失败", exc_info=True)
            return True

        async def _ensure_loop(self) -> None:
            """读写前确保连接绑定在当前事件循环，并在切换后重建索引。"""
            if not await self._rebind_loop():
                return
            try:
                await super().asetup()
            except Exception:
                logger.debug("checkpoint asetup 重建失败（可能索引已存在）", exc_info=True)

        async def asetup(self, *args: Any, **kwargs: Any) -> Any:
            """建索引前先自适应当前事件循环。

            ⚠️ 必须覆盖：``prune_thread_checkpoints`` / ``delete_thread_checkpoints``
            的收尾闭包是「``asyncio.run`` + ``saver.asetup()``」——若 asetup 不
            自适应，闭包会拿绑定在**上一个已关闭 loop** 的 Redis 连接去查索引，
            每次收尾都抛 ``RedisSearchError: ... Event loop is closed``（实测：
            多轮对话每轮结束都刷一条，checkpoint 清理从未成功过）。
            """
            await self._rebind_loop()
            return await super().asetup(*args, **kwargs)

        async def aget_tuple(self, config: Any) -> Any:
            await self._ensure_loop()
            return await super().aget_tuple(config)

        async def aput(self, *args: Any, **kwargs: Any) -> Any:
            await self._ensure_loop()
            return await super().aput(*args, **kwargs)

        async def aput_writes(self, *args: Any, **kwargs: Any) -> Any:
            await self._ensure_loop()
            return await super().aput_writes(*args, **kwargs)

        async def aprune(self, *args: Any, **kwargs: Any) -> Any:
            await self._ensure_loop()
            return await super().aprune(*args, **kwargs)

        # ⚠️ 方法名必须是 ``adelete_thread``（BaseCheckpointSaver 的既有命名）；
        # 写成 ``a_delete_thread`` 会创建父类不存在的新方法，覆盖形同虚设。
        async def adelete_thread(self, *args: Any, **kwargs: Any) -> Any:
            await self._ensure_loop()
            return await super().adelete_thread(*args, **kwargs)

        def get_tuple(self, config: Any) -> Any:
            """同步读取 checkpoint（供 has_pending_checkpoint 等非事件循环上下文）。

            底层是 AsyncRedisSaver（连接绑定事件循环）。此处用独立 ``asyncio.run``
            一次性事件循环完成查询——避免跨循环复用；该路径非热路径（仅在执行
            开始/恢复判定时调用一两次），开销可接受。
            """
            return asyncio.run(self._async_get_tuple(config))

        async def _async_get_tuple(self, config: Any) -> Any:
            await self._ensure_loop()
            return await super().aget_tuple(config)

else:  # pragma: no cover - 依赖缺失
    LoopAwareAsyncRedisSaver = None  # type: ignore[assignment,misc]


def get_async_checkpointer() -> Any:
    """获取 LangGraph LoopAwareAsyncRedisSaver 单例（失败返回 None）。

    Redis 不可用/缺 RediSearch 时返回 None，Agent 照常执行（编译时不挂
    checkpointer，退化为无持久化）。这是全部执行链路（同步 stream 子线程 +
    异步 astream 事件循环）统一的 checkpoint 实现。
    """
    global _async_redis_saver, _async_redis_saver_attempted
    if _async_redis_saver_attempted:
        return _async_redis_saver
    _async_redis_saver_attempted = True
    try:
        _async_redis_saver = LoopAwareAsyncRedisSaver()
        logger.info("LangGraph LoopAwareAsyncRedisSaver 初始化成功（进程级 checkpoint 已启用，跨循环自适应）")
    except Exception:
        logger.warning("LangGraph AsyncRedisSaver 初始化失败，checkpoint 持久化未启用", exc_info=True)
        _async_redis_saver = None
    return _async_redis_saver


def _run_async_saver_call(coro_factory) -> bool:
    """在同步上下文执行一次 saver 协程；失败只记日志，不影响主流程。

    仅允许在**没有运行中事件循环**的上下文调用（请求收尾、回收站 purge、
    Celery 任务）；事件循环内调用会直接跳过，避免 ``asyncio.run`` 嵌套报错。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        logger.debug("跳过 checkpoint 清理：当前处于事件循环内")
        return False
    saver = get_async_checkpointer()
    if saver is None:
        return False
    try:
        asyncio.run(coro_factory(saver))
        return True
    except Exception:
        logger.warning("checkpoint 清理失败", exc_info=True)
        return False


def prune_thread_checkpoints(thread_id: str, keep_last: int = 50) -> bool:
    """每个 thread 只保留最近 N 个 checkpoint，避免超长会话线性增长。

    ⚠️ 这是**总量**上限（不区分大/小存档点）。需要分层裁剪时用
    ``prune_thread_checkpoints_layered``（大 10 / 小 50，2026-11-30 用户要求）。
    """
    thread_id = str(thread_id or "").strip()
    if not thread_id or keep_last <= 0:
        return False

    async def _prune(saver: Any) -> None:
        await saver.aprune(
            [thread_id], strategy="keep_latest", keep_last=keep_last
        )

    return _run_async_saver_call(_prune)


def prune_thread_checkpoints_layered(
    thread_id: str,
    *,
    keep_rounds: int = 0,
    keep_tool_steps: int = 0,
) -> bool:
    """按「大/小存档点」分层裁剪（大 = 每轮用户消息，小 = 每次工具调用）。

    2026-11-30 用户要求：
    > 「分大小存档点，小的精细化到每次工具调用，大的做到每次用户消息，
    > 大的上限 10 轮，小的上限 50 次，这样区分应该就可以比较好管理存档点
    > 的体积，单用户成本固定。」

    分类依据见 ``checkpoint_prune.classify_checkpoint``（最后一条消息类型）。
    ``keep_rounds`` / ``keep_tool_steps`` 传 0 表示读 admin 配置（默认 10 / 50）。

    返回是否执行成功；裁剪失败绝不影响对话。
    """
    thread_id = str(thread_id or "").strip()
    if not thread_id:
        return False

    async def _prune(saver: Any) -> None:
        from internal.core.agent.checkpoint_prune import prune_thread_checkpoints

        result = await prune_thread_checkpoints(
            saver,
            thread_id,
            keep_rounds=keep_rounds or None,
            keep_tool_steps=keep_tool_steps or None,
        )
        logger.info("checkpoint 分层裁剪 thread=%s result=%s", thread_id, result)

    return _run_async_saver_call(_prune)


def delete_thread_checkpoints(thread_id: str) -> bool:
    """物理删除一个 thread 的全部 checkpoint（会话彻底销毁时调用）。"""
    thread_id = str(thread_id or "").strip()
    if not thread_id:
        return False

    async def _delete(saver: Any) -> None:
        await saver.adelete_thread(thread_id)

    return _run_async_saver_call(_delete)


def thread_has_pending_checkpoint(thread_id: str) -> bool:
    """线程是否存在未完成的 checkpoint（pending_writes 非空）。

    用于「失败后从断点继续」：只有存在未完成执行时才能安全 ``ainvoke(None)``；
    正常跑完的 checkpoint 没有 pending_writes。
    """
    thread_id = str(thread_id or "").strip()
    if not thread_id:
        return False
    saver = get_async_checkpointer()
    if saver is None:
        return False
    try:
        snapshot = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        if snapshot is None:
            return False
        # 与 BaseAgent.has_pending_checkpoint 同语义：必须有待写数据 + 待执行节点
        pending_writes = getattr(snapshot, "pending_writes", None) or []
        next_nodes = getattr(snapshot, "next", None) or ()
        return bool(pending_writes) and bool(next_nodes)
    except Exception:
        logger.warning("查询 checkpoint 待续跑状态失败 thread_id=%s", thread_id, exc_info=True)
        return False
