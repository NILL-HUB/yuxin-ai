import logging
from uuid import UUID

import httpx
from celery import shared_task
from openai import APIConnectionError

logger = logging.getLogger(__name__)

_PUBLIC_APP_REGISTRY_RETRY_BASE_SECONDS = 30
_PUBLIC_APP_REGISTRY_RETRY_MAX_SECONDS = 300
_MCP_TOOL_SNAPSHOT_RETRY_BASE_SECONDS = 20
_MCP_TOOL_SNAPSHOT_RETRY_MAX_SECONDS = 300


def _public_app_registry_retry_countdown(retries: int) -> int:
    normalized_retries = max(int(retries or 0), 0)
    return min(
        _PUBLIC_APP_REGISTRY_RETRY_BASE_SECONDS * (2 ** normalized_retries),
        _PUBLIC_APP_REGISTRY_RETRY_MAX_SECONDS,
    )


def _mcp_tool_snapshot_retry_countdown(retries: int) -> int:
    normalized_retries = max(int(retries or 0), 0)
    return min(
        _MCP_TOOL_SNAPSHOT_RETRY_BASE_SECONDS * (2 ** normalized_retries),
        _MCP_TOOL_SNAPSHOT_RETRY_MAX_SECONDS,
    )


@shared_task
def auto_create_app(
        name: str,
        description: str,
        account_id: UUID,
) -> None:
    """根据传递的名称、描述、账号id创建一个Agent"""
    from app.http.module import injector
    from internal.service import AppService
    from internal.service.notification_service import NotificationService
    from internal.schema.agent_notification_schema import AgentNotificationSchema
    from internal.service.realtime_signal_service import (
        SIGNAL_AGENT_NOTIFICATION,
        publish_realtime_signal,
    )

    app_service = injector.get(AppService)
    notification_service = injector.get(NotificationService)

    # 用户主动发起创建应用：提示词/开场白/图标等衍生 LLM 调用由该用户承担，
    # 归因到本次创建活动；缺账号时按平台成本事件记账。
    from internal.service.model_failover_context import (
        reset_model_failover_context,
        set_model_failover_context,
    )

    _scope_token = set_model_failover_context(
        account_id=account_id,
        invoke_from="auto_create_app",
        entrypoint="auto_create_app",
        trigger_kind="user_action" if account_id else "platform",
        activity_kind="auto_create_app",
        activity_id=str(account_id),
    )

    try:
        logger.info(
            "Starting auto_create_app task, account_id=%s, name=%s",
            account_id,
            name,
        )
        # 创建应用（既有 AI 生成链路：提示词/图标/开场白）
        app = app_service.auto_create_app(name, description, account_id)

        # 登记为分身草稿：用户端「我的分身」可见、可编辑/试跑/提交审核。
        # 不再让创建结果停留在「无入口的 draft」。
        from internal.model import Account
        from internal.service.persona_service import PersonaService

        # auto_create_app 的 auto_commit 会 remove scoped session，app 已游离；
        # 不能懒加载 app.account，按 id 重新取账号。
        account = app_service.db.session.query(Account).get(account_id)
        if account is not None:
            injector.get(PersonaService).create_listing_for_app(app, account)

        # 创建Agent通知
        notification = notification_service.create_agent_notification(
            user_id=account_id,
            app_id=app.id,
            app_name=app.name,
        )

        # 统一实时信号（前端所有会话级通知共用一条连接）
        schema = AgentNotificationSchema()
        notification_data = schema.dump(notification)
        publish_realtime_signal(
            account_id, SIGNAL_AGENT_NOTIFICATION, notification_data
        )

        logger.info("Created and emitted notification for agent %s", app.id)
    except Exception as e:
        logger.exception("Error in auto_create_app task: %s", str(e))
        raise
    finally:
        reset_model_failover_context(_scope_token)


@shared_task(bind=True, max_retries=5)
def prewarm_mcp_tool_snapshots(self, app_id: str, config_type: str) -> None:
    """预热指定应用配置的 MCP 工具快照。"""
    from app.http.module import injector
    from internal.service import AppService

    app_service = injector.get(AppService)
    normalized_app_id = UUID(str(app_id))
    normalized_config_type = str(config_type)

    try:
        logger.info(
            "Starting prewarm_mcp_tool_snapshots task, app_id=%s, config_type=%s",
            normalized_app_id,
            normalized_config_type,
        )
        snapshots = app_service.refresh_mcp_tool_snapshots(normalized_app_id, normalized_config_type)
        retryable_snapshots = [
            snapshot
            for snapshot in snapshots
            if isinstance(snapshot, dict) and bool(snapshot.get("retryable", False))
        ]
        needs_retry = bool(retryable_snapshots)
    except Exception as exc:
        logger.exception(
            "Error in prewarm_mcp_tool_snapshots task: app_id=%s, config_type=%s, error=%s",
            normalized_app_id,
            normalized_config_type,
            str(exc),
        )
        raise

    if needs_retry:
        countdown = _mcp_tool_snapshot_retry_countdown(getattr(self.request, "retries", 0))
        logger.warning(
            "MCP 快照仍有待重试项，准备再次尝试: app_id=%s, config_type=%s, retry_in=%ss",
            normalized_app_id,
            normalized_config_type,
            countdown,
        )
        raise self.retry(
            exc=RuntimeError("MCP 工具快照尚未就绪"),
            countdown=countdown,
        )

    logger.info(
        "Finished prewarm_mcp_tool_snapshots task, app_id=%s, config_type=%s",
        normalized_app_id,
        normalized_config_type,
    )


@shared_task(bind=True, max_retries=3)
def sync_public_app_registry(self, app_id: str) -> None:
    """根据应用当前状态同步公共Agent索引。"""
    from app.http.module import injector
    from internal.service import PublicAgentRegistryService

    registry_service = injector.get(PublicAgentRegistryService)
    normalized_app_id = UUID(str(app_id))

    try:
        logger.info("Starting sync_public_app_registry task, app_id=%s", normalized_app_id)
        registry_service.sync_public_app(normalized_app_id)
        logger.info("Finished sync_public_app_registry task, app_id=%s", normalized_app_id)
    except (APIConnectionError, httpx.TransportError) as exc:
        countdown = _public_app_registry_retry_countdown(getattr(self.request, "retries", 0))
        logger.warning(
            "Transient connection error in sync_public_app_registry task, app_id=%s, retry_in=%ss",
            normalized_app_id,
            countdown,
            exc_info=True,
        )
        raise self.retry(exc=exc, countdown=countdown)
    except Exception as e:
        logger.exception("Error in sync_public_app_registry task: %s", str(e))
        raise
