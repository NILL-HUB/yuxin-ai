"""对话后记忆写入的 Celery 任务（记忆写入的唯一执行入口）。

为什么需要（2026-11-12 收敛）：此前三个入口各自实现「对话结束后写记忆」——
首页助手与 admin 各起一个**裸 daemon 线程**，WebApp 是**同步**调用。共同问题：

1. **无持久化**：进程重启/崩溃时 daemon 线程直接消失，该用户这一轮记忆静默丢失；
2. **无重试**：LLM 429/超时被 `except: logger.warning` 吞掉，同样丢；
3. **无界并发**：每个会话结束都开线程，用户量上来线程数与连接池被打满；
4. **三套写法**：行为不一致（例如 WebApp 漏了 `app_session_scope`）。

收敛后：`MemoryWriteDispatcher.enqueue_*`（单一入口）→ 本任务（持久队列 + 有限重试
+ 固定并发 worker）。`acks_late=True` 保证 worker 崩溃时消息重投——宁可重跑一次
（写入侧有幂等键），也不丢用户记忆。

队列：`memory`（独立专用 worker，见 docker-compose 的 `llmops-celery-memory`）。
不能复用现有 `llmops-celery`：它默认 `-c 1`，记忆写入（单条约 50s、含三次 LLM）
会把其它任务全部堵死。
"""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger(__name__)

TASK_NAME = "internal.task.memory_write_tasks.write_conversation_memory"


def _invoke_write(**kwargs) -> dict:
    """调用写入服务（按主体分派；这是**唯一**的写入调用点）。"""
    from app.http.app import injector
    from internal.service.memory.memory_write_service import MemoryWriteService

    service = injector.get(MemoryWriteService)
    subject = kwargs.pop("subject")

    if subject == "user":
        return service.write_from_conversation(
            account=kwargs["account"],
            query=kwargs["query"],
            ai_response=kwargs["ai_response"],
            conversation_id=kwargs["conversation_id"],
            allow_long_term=kwargs.get("allow_long_term", True),
            source_kind=str(kwargs.get("source_kind") or "user_message"),
            fact_confidence=float(kwargs.get("fact_confidence", 0.9)),
            image_urls=list(kwargs.get("image_urls") or []),
            audio_urls=list(kwargs.get("audio_urls") or []),
            video_urls=list(kwargs.get("video_urls") or []),
            message_id=str(kwargs.get("message_id") or ""),
        )
    return service.write_admin_conversation(
        admin_user_id=kwargs["admin_user_id"],
        agent_id=kwargs.get("agent_id"),
        query=kwargs["query"],
        ai_response=kwargs["ai_response"],
        conversation_id=kwargs["conversation_id"],
    )


def _write_memory_impl(
    *,
    subject: str,
    query: str,
    ai_response: str,
    conversation_id: str,
    account_id: str | None = None,
    admin_user_id: str | None = None,
    agent_id: str | None = None,
    allow_long_term: bool = True,
    message_id: str = "",
    invoke_from: str = "",
    source_kind: str = "user_message",
    fact_confidence: float = 0.9,
    image_urls: list[str] | None = None,
    audio_urls: list[str] | None = None,
    video_urls: list[str] | None = None,
) -> dict:
    """任务主体（可单测：不依赖 Celery 运行时）。

    运行期才做的校验必须留在这里（派发时无法知道）：
    - **账号已删** → 跳过（不重试）；
    - **子会话（任务会话）** → 跳过：任务会话的过程不属于用户画像，只有
      `session_kind=chat` 的主会话事实才写记忆（2026-11-09 规则）；
    - **定时任务来源** → 整轮跳过（含日记）。此前只靠回查会话行判断，而定时
      任务会话可能已被清理 → 回查不到 → 把「现在是定时任务的执行时刻…」
      写成日记并进入日记摘要（2026-11-13 实测）。来源随消息携带后不再依赖回查。
    """
    from internal.extension.database_extension import db
    from internal.model.account import Account
    from internal.model.conversation import Conversation

    if subject not in {"user", "admin"}:
        raise ValueError(f"未知记忆写入主体：{subject}")

    def _clear_curated_marker() -> None:
        """跳过分支清理 agent_curated 标记，避免下一轮被它误跳过。"""
        try:
            from internal.context import current_app

            redis_client = current_app.extensions.get("redis")
            if redis_client is None:
                return
            keys = [f"memory:agent_curated:{conversation_id}"]
            if str(message_id or "").strip():
                keys.append(
                    f"memory:agent_curated:{conversation_id}:{str(message_id).strip()}"
                )
            redis_client.delete(*keys)
        except Exception:
            logger.debug("清理 agent_curated 标记失败（忽略）", exc_info=True)

    def _non_chat() -> bool:
        if not conversation_id:
            return False
        conv = db.session.get(Conversation, conversation_id)
        return conv is not None and str(
            getattr(conv, "session_kind", "chat") or "chat"
        ) != "chat"

    if subject == "user":
        if str(invoke_from or "").strip() == "schedule":
            logger.info("定时任务来源，跳过记忆写入 conv=%s", conversation_id)
            _clear_curated_marker()
            return {"skipped": "schedule_session"}
        account_obj = db.session.get(Account, account_id)
        if account_obj is None:
            _clear_curated_marker()
            return {"skipped": "account_missing"}
        if _non_chat():
            _clear_curated_marker()
            return {"skipped": "non_chat_conversation"}
        # 记忆写入由用户对话派生（含抽取/评分/冲突判定等全部 LLM 调用）：
        # 归用户承担并绑定到触发消息；上下文缺失会让 worker 内的 LLM 记成平台成本。
        from internal.service.model_failover_context import (
            TRIGGER_USER_DELEGATED,
            model_failover_scope,
        )

        with model_failover_scope(
            account_id=getattr(account_obj, "id", account_id),
            message_id=str(message_id or "") or None,
            conversation_id=str(conversation_id or "") or None,
            invoke_from="memory_write",
            entrypoint="memory_write_worker",
            trigger_kind=TRIGGER_USER_DELEGATED,
            activity_kind="conversation_memory",
            activity_id=str(message_id or conversation_id or "") or None,
        ):
            result = _invoke_write(
                subject="user",
                account=account_obj,
                query=query,
                ai_response=ai_response,
                conversation_id=conversation_id,
                allow_long_term=allow_long_term,
                source_kind=source_kind,
                fact_confidence=fact_confidence,
                image_urls=list(image_urls or []),
                audio_urls=list(audio_urls or []),
                video_urls=list(video_urls or []),
                message_id=str(message_id or ""),
            )
            _maybe_trigger_emergence(
                user_id=str(account_id),
                query=query,
                ai_response=ai_response,
                conversation_id=str(conversation_id),
                message_id=str(message_id or ""),
            )
            return result

    # admin：三层主体（admin / admin+agent）由写入服务按 admin_user_id + agent_id 构造
    # 管理端 Agent 属于平台治理能力，其记忆写入同样是平台成本（不扣任何用户）。
    if _non_chat():
        return {"skipped": "non_chat_conversation"}
    from internal.service.model_failover_context import TRIGGER_PLATFORM, model_failover_scope

    with model_failover_scope(
        account_id=None,
        conversation_id=str(conversation_id or "") or None,
        invoke_from="memory_write_admin",
        entrypoint="memory_write_worker",
        trigger_kind=TRIGGER_PLATFORM,
        activity_kind="admin_conversation_memory",
        activity_id=str(conversation_id or "") or None,
    ):
        return _invoke_write(
            subject="admin",
            admin_user_id=admin_user_id,
            agent_id=agent_id,
            query=query,
            ai_response=ai_response,
            conversation_id=conversation_id,
        )


def _maybe_trigger_emergence(
    *, user_id: str, query: str, ai_response: str, conversation_id: str, message_id: str
) -> None:
    """对话后即时技能涌现 + Nudge 评估（失败不影响写入）。"""
    try:
        from internal.config.memory_settings import settings as memory_settings
        from internal.service.memory.post_execution_hook import PostExecutionHook

        PostExecutionHook(
            config=memory_settings.skill,
            write_config=memory_settings.write,
        ).maybe_trigger_emergence(
            user_id=user_id,
            query=query,
            ai_response=ai_response,
            conversation_id=conversation_id,
            current_message_id=message_id,
        )
    except Exception:
        logger.warning("即时技能涌现钩子调度失败，不影响主流程", exc_info=True)


@shared_task(
    name=TASK_NAME,
    bind=True,
    max_retries=3,
    default_retry_delay=10,
    acks_late=True,
)
def write_conversation_memory(self, **payload) -> dict:
    """对话后记忆写入任务。

    重试策略：指数退避 5/10/20s（最多 3 次）。只对**可恢复**失败重试——
    LLM 429/超时、DB 连接抖动；写入服务内部对「无内容可写」等语义失败返回
    None，不会抛异常，因此不会无意义重试。
    """
    try:
        return _write_memory_impl(**payload)
    except Exception as exc:
        countdown = min(60, 5 * (2 ** int(getattr(self.request, "retries", 0) or 0)))
        logger.warning(
            "记忆写入任务失败，%ss 后重试（第 %s 次）：%s",
            countdown,
            getattr(self.request, "retries", 0) + 1,
            str(exc)[:120],
        )
        raise self.retry(exc=exc, countdown=countdown)


@shared_task(
    name="internal.task.memory_write_tasks.refresh_memory_digest",
    bind=True,
    max_retries=2,
    default_retry_delay=15,
)
def refresh_memory_digest(self, owner_key: str, **attribution) -> dict:
    """后台刷新画像 Digest（编译层），供 System 1 快路径命中。

    ``attribution`` 为派发方捕获的计费归因上下文（账号/消息/触发类别/活动）。
    没有归因时按平台触发记账（不扣用户，但保留平台成本事件）；有用户归因时
    会自动归属到触发消息/会话。

    为什么独立任务（2026-11-14 实测）：`get_digest` 缓存 miss 时同步重建要
    14–21s，而它在召回主路径上——必须把重建移出请求链路。

    2026-12-01 接线修复：`DigestManager.invalidate()` 此前**只删缓存不派发**
    （`schedule_refresh` 参数声明未用），本任务注册了却没有任何调用方——典型
    「任务无派发点」断链。实测：写入后缓存被清空且无人重建，召回链路
    （`allow_rebuild=False`）读到空画像 → Agent 回答「我这边没有记录」。

    现在由 `invalidate()` 派发本任务，秒级完成，赶在用户下一轮提问前填好缓存。
    """
    _scope_token = None
    try:
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.model_failover_context import (
            TRIGGER_PLATFORM,
            reset_model_failover_context,
            set_model_failover_context,
        )

        data = dict(attribution or {})
        _scope_token = set_model_failover_context(
            account_id=data.get("account_id") or None,
            message_id=data.get("message_id") or None,
            conversation_id=data.get("conversation_id") or None,
            invoke_from=str(data.get("invoke_from") or "memory_digest"),
            entrypoint="memory_digest_refresh",
            trigger_kind=str(data.get("trigger_kind") or TRIGGER_PLATFORM),
            activity_kind=str(data.get("activity_kind") or "memory_digest"),
            activity_id=data.get("activity_id") or None,
        )
        from app.http.app import injector

        manager = injector.get(DigestManager)
        text = manager.update_digest(owner_key)
        return {"ok": True, "chars": len(text or "")}
    except Exception as exc:
        # 区分可重试与不可重试（2026-12-01 生产实测缺陷）。
        #
        # 原实现对**任何**异常都 `self.retry()`。实测后果：主体键非法（如
        # `MemoryOwnerKeyError`）这类**输入错误永远不可能成功**，却被重试
        # 2 次 × 指数退避——而 worker 是 `-P threads -c 4` 的小池子，
        # 几条僵尸重试就能把池子占满，导致真正该刷新的任务排不上队
        # （实测：错误 owner 的任务各重试 12 次，正常任务一直 PENDING）。
        #
        # 判据：`MemoryOwnerKeyError` / `ValueError` 属输入/契约错误，
        # 重试无意义；其余（DB 抖动、超时）仍重试。
        from internal.entity.memory_owner_entity import MemoryOwnerKeyError

        if isinstance(exc, (MemoryOwnerKeyError, ValueError)):
            logger.error(
                "Digest 刷新的主体键非法，不重试（避免占满 worker 池）owner=%s",
                str(owner_key)[:24],
            )
            return {"ok": False, "error": f"invalid_owner: {type(exc).__name__}"}
        logger.warning("Digest 刷新失败 owner=%s", str(owner_key)[:12], exc_info=True)
        raise self.retry(exc=exc)
    finally:
        # 无论成功失败都释放 `invalidate()` 的去重锁（key 与释放逻辑都收在
        # DigestManager，单一权威）：重建完成后到来的新写入应能立刻再次触发
        # 刷新，否则 30s 窗口内的写入会被静默吞掉、画像滞后。
        try:
            from app.http.app import injector as _injector
            from internal.service.memory.digest_manager import DigestManager as _DM

            _injector.get(_DM).release_refresh_lock(owner_key)
        except Exception:
            logger.debug("释放 Digest 刷新去重锁失败（锁会自然过期）", exc_info=True)
        if _scope_token is not None:
            try:
                from internal.service.model_failover_context import (
                    reset_model_failover_context,
                )

                reset_model_failover_context(_scope_token)
            except Exception:
                logger.debug("重置 Digest 刷新计费上下文失败", exc_info=True)
