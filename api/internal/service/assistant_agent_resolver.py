"""assistant agent 应用 ID 解析。

负责从 DB（app 表按名称）解析 assistant agent 应用 ID，替代直接依赖
环境变量 ASSISTANT_AGENT_ID 的旧逻辑，避免 .env 中占位符导致主链路静默失败。

独立成模块以规避 assistant_agent_service ↔ conversation_service 的循环导入。
"""

import logging
from uuid import UUID

from internal.context import current_app, has_app_context
from internal.entity.assistant_agent_entity import ASSISTANT_AGENT_DISPLAY_NAME
from internal.exception import NotFoundException

logger = logging.getLogger(__name__)

# 环境变量 ASSISTANT_AGENT_ID 的占位值（.env.example 默认值），用于识别"未真实配置"。
_ASSISTANT_AGENT_ID_PLACEHOLDER = "your-assistant-agent-id"


def resolve_assistant_agent_app_id(db) -> UUID:
    """按名称从 DB 解析 assistant agent 应用 ID。

    解析优先级：
    1. 按 name == ASSISTANT_AGENT_DISPLAY_NAME 查询 app 表（DB 链路，权威）；
    2. 兜底：env 配置的 ASSISTANT_AGENT_ID —— **必须指向真实存在的应用**；
    3. 仍未解析到、env 为占位符、或 env 指向不存在的应用时抛出异常。

    env 兜底为什么要校验存在性（2026-10-12 修复）：此前直接返回 env 的 UUID，
    而生产 `.env` 里存的是一个**悬空 id**（app 表无该记录）—— 于是每次定时任务
    执行都把悬空 id 写进 `conversation.app_id`，会话列表里这些条目 `app_name`
    恒为空；`ASSISTANT_AGENT_ID` 另有 4 处直读也各自拿到同一个悬空值。这类
    "解析成功但指向空气"的静默失败极难自查，故改为**指向不存在即视为解析失败**，
    让"幽灵 id"不可能再静默生效。

    Args:
        db: SQLAlchemy 实例（含 session）。

    Returns:
        assistant agent 应用 id。

    Raises:
        NotFoundException: DB 与 env 均无法解析出**真实存在**的 assistant agent 应用 id。
    """
    if db is not None:
        try:
            from internal.model import App

            app = (
                db.session.query(App)
                .filter(App.name == ASSISTANT_AGENT_DISPLAY_NAME)
                .order_by(App.created_at.asc())
                .first()
            )
            if app is not None and app.id is not None:
                return app.id
        except Exception:
            logger.warning("按名称解析 assistant agent 应用失败，回退 env 配置", exc_info=True)

    configured = current_app.config.get("ASSISTANT_AGENT_ID") if has_app_context() else ""
    if configured and configured != _ASSISTANT_AGENT_ID_PLACEHOLDER:
        try:
            candidate = UUID(str(configured))
        except (ValueError, TypeError):
            logger.warning("ASSISTANT_AGENT_ID 不是合法 UUID: %s", configured)
        else:
            if _app_exists(db, candidate):
                return candidate
            logger.warning(
                "ASSISTANT_AGENT_ID 指向不存在的应用（幽灵 id），已忽略：%s；"
                "请创建名为「%s」的应用，或把 ASSISTANT_AGENT_ID 改为真实应用 ID",
                configured,
                ASSISTANT_AGENT_DISPLAY_NAME,
            )

    raise NotFoundException(
        f"未找到名称为「{ASSISTANT_AGENT_DISPLAY_NAME}」的 assistant agent 应用，"
        "请先在后台创建该应用，或在环境变量 ASSISTANT_AGENT_ID 中配置其真实应用 ID"
    )


def _app_exists(db, app_id: UUID) -> bool:
    """该 id 是否存在真实应用记录；db 不可用时**保守判定为存在**。

    保守放行的理由：无 db（测试替身 / 无 app context）时无法校验，此时按
    历史语义信任 env —— 校验的目的是挡住"生产环境指向空气"，而不是让缺 db
    的调用方失败。
    """
    if db is None:
        return True
    try:
        from internal.model import App

        return db.session.query(App).filter(App.id == app_id).first() is not None
    except Exception:
        logger.warning("校验 ASSISTANT_AGENT_ID 指向的应用失败，按存在处理", exc_info=True)
        return True


def try_resolve_assistant_agent_app_id(db) -> UUID | None:
    """安全版：解析失败时返回 None（用于展示类逻辑，不阻断主流程）。"""
    try:
        return resolve_assistant_agent_app_id(db)
    except Exception:
        logger.debug("assistant agent 应用 ID 解析失败，使用 None 兜底", exc_info=True)
        return None
