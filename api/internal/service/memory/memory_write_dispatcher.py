"""记忆写入分发器：对话结束后写记忆的**唯一派发入口**。

为什么收敛（2026-11-12）：三个入口此前各写一套——
`assistant_agent_service`（裸 daemon 线程）、`admin_agent_chat_service`（又复制一份）、
`web_app_service`（同步调用）。共同缺陷：无持久化（重启丢）、无重试（429 丢）、
无界并发（线程数无上限）。细节见 `internal/task/memory_write_tasks.py` 模块注释。

用法（调用方只需两行）::

    from internal.service.memory.memory_write_dispatcher import MemoryWriteDispatcher
    MemoryWriteDispatcher.enqueue_user(
        account_id=..., query=..., ai_response=..., conversation_id=..., message_id=...,
    )

**禁止**再在调用方起线程或直接 `write_from_conversation`：那会绕过持久化与重试。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class MemoryWriteDispatcher:
    """把「对话后写记忆」投递到持久队列（Celery `memory` 队列）。

    所有方法都是 classmethod（无状态）：调用方不需要持有实例，也就不存在
    「谁拿到的是不是同一个实例」这类问题。
    """

    # ------------------------------------------------------------------
    @classmethod
    def enqueue_user(
        cls,
        *,
        account_id: str,
        query: str,
        ai_response: str,
        conversation_id: str,
        allow_long_term: bool = True,
        message_id: str = "",
        invoke_from: str = "",
        source_kind: str = "user_message",
        fact_confidence: float = 0.9,
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
    ) -> str | None:
        """用户端（首页助手 / WebApp）对话结束后写记忆。

        Args:
            account_id: 账号 id（字符串，跨进程安全的唯一主体标识）
            allow_long_term: 后台执行产生的是运维日志，传 False 只写日记
            message_id: 本轮助手消息 id（技能涌现钩子用；可空）
            invoke_from: 会话来源（`schedule` 表示定时任务）。定时任务执行内容
                不属于用户经历，**整轮跳过**——必须随消息携带，不能只靠执行时
                回查会话行：定时任务会话可能已被清理，回查不到就会漏判并把
                「现在是定时任务的执行时刻…」写成日记（2026-11-13 实测）。
        """
        return cls._dispatch(
            {
                "subject": "user",
                "account_id": str(account_id),
                "query": query,
                "ai_response": ai_response,
                "conversation_id": str(conversation_id),
                "allow_long_term": bool(allow_long_term),
                "message_id": str(message_id or ""),
                "invoke_from": str(invoke_from or ""),
                "source_kind": str(source_kind or "user_message"),
                "fact_confidence": float(fact_confidence),
                "image_urls": list(image_urls or []),
                "audio_urls": list(audio_urls or []),
                "video_urls": list(video_urls or []),
            }
        )

    # ------------------------------------------------------------------
    @classmethod
    def enqueue_admin(
        cls,
        *,
        admin_user_id: str,
        agent_id: str | None,
        query: str,
        ai_response: str,
        conversation_id: str,
    ) -> str | None:
        """管理端 Agent 对话结束后写记忆（三层主体：admin / admin+agent）。"""
        return cls._dispatch(
            {
                "subject": "admin",
                "admin_user_id": str(admin_user_id),
                "agent_id": str(agent_id) if agent_id else None,
                "query": query,
                "ai_response": ai_response,
                "conversation_id": str(conversation_id),
            }
        )

    # ------------------------------------------------------------------
    @classmethod
    def _dispatch(cls, payload: dict) -> str | None:
        """投递到 Celery；broker 不可用时**降级为本地执行**（绝不静默丢记忆）。

        为什么允许这一条降级路径：记忆是用户资产，broker 抖动时直接丢弃等于
        「用户说的事没被记住」且无任何补偿。降级执行虽有进程退出丢的风险，
        但显著优于必然丢弃；同时记 error 便于运维发现 broker 故障。

        ## 为什么用 `send_task` 而不是 `.delay()`（2026-12-01 生产实测）

        `@shared_task` 在非 worker 进程里是 **Proxy**（惰性代理），未绑定到当前
        Celery app 时 `.delay()` **静默不发送、也不抛异常** —— 降级分支因此不会
        触发，记忆被无声丢弃。

        实测：30 分钟内用户发起了多轮对话，worker 只收到 **1 次**
        `write_conversation_memory`。一条 identity 陈述（GitHub 用户名）
        因此完全没落库，而 Agent 对用户说「记下了」。

        `celery_app.send_task(..., queue="memory")` 显式指定任务名与队列，
        不依赖 Proxy 的绑定状态。
        """
        try:
            from app.http.celery_app import celery_app

            sent = celery_app.send_task(
                "internal.task.memory_write_tasks.write_conversation_memory",
                kwargs=payload,
                queue="memory",
            )
            task_id = getattr(sent, "id", None)
            cls._bump_stat("dispatched")
            cls._record_stat(
                "dispatch",
                "dispatched",
                query=str(payload.get("query") or ""),
                conversation_id=str(payload.get("conversation_id") or ""),
                detail=str(task_id or "")[:8],
            )
            return task_id
        except Exception as exc:
            cls._bump_stat("failed")
            cls._record_stat(
                "dispatch",
                "dispatch_failed",
                query=str(payload.get("query") or ""),
                conversation_id=str(payload.get("conversation_id") or ""),
                detail=str(exc)[:40],
            )
            logger.error(
                "记忆写入任务投递失败（broker 不可用），降级为本地执行: subject=%s",
                payload.get("subject"),
                exc_info=True,
            )
            try:
                cls._run_local(payload)
            except Exception:
                logger.error("记忆写入本地降级执行失败（本条记忆丢失）", exc_info=True)
            return None

    # ------------------------------------------------------------------
    @staticmethod
    def _record_stat(stage: str, outcome: str, **kwargs) -> None:
        """把事件写入 `write_stats`（结构化观测，供 /memory/health 聚合）。

        与 `_bump_stat` 的分工：`_bump_stat` 是**低成本当日计数器**
        （`INCR` 单键，只回答「派发了几次」）；`write_stats` 记录**带 query/会话
        的事件流**，能回答「哪一轮丢了、什么原因」。两者共用同一份 Redis，
        不是第二套机制。
        """
        try:
            from internal.service.memory import write_stats

            write_stats.record_event(stage, outcome=outcome, **kwargs)
        except Exception:
            pass

    # ------------------------------------------------------------------
    @staticmethod
    def _bump_stat(kind: str) -> None:
        """派发计数留痕（`kind` 为 `dispatched` / `failed`）。

        为什么用 Redis 而非日志：项目 root logger 级别是 **WARNING**，代码里的
        `logger.info` 在生产**完全不可见**。排查「并发 10 条只写入 5 条」时，
        既无法确认派发了多少次，也无法排除「派发失败静默降级」——只能靠猜。

        键：`memory:dispatch:stat:{kind}:{YYYY-MM-DD}`，TTL 3 天。
        对照方式：`dispatched` 计数 vs `user_memory` 当日新增行数。
        差值持续存在 = 派发成功但任务没执行；计数本身偏低 = 派发点没走到。
        """
        try:
            from datetime import UTC, datetime

            from internal.context import current_app

            redis_client = current_app.extensions.get("redis")
            if redis_client is None:
                return
            day = datetime.now(UTC).strftime("%Y-%m-%d")
            key = f"memory:dispatch:stat:{kind}:{day}"
            pipe = redis_client.pipeline()
            pipe.incr(key)
            pipe.expire(key, 3 * 86400)
            pipe.execute()
        except Exception:
            logger.debug("派发计数失败（忽略）", exc_info=True)

    # ------------------------------------------------------------------
    @classmethod
    def _run_local(cls, payload: dict) -> None:
        """本地同步执行（仅 broker 故障降级用）。

        必须自带 `app_session_scope`：调用方可能是请求线程（已有 app context），
        也可能是后台线程（没有）——统一由作用域保证 session 归还，避免连接泄漏。
        """
        from internal.lib.runtime_context import app_session_scope
        from internal.task.memory_write_tasks import _write_memory_impl

        with app_session_scope():
            _write_memory_impl(**payload)
