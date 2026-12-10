"""搜索垂类 Agent 的启动幂等 seed（2026-12-05）。

## 为什么需要

`research` 池恢复后（见 `sub_pool_seed_service`），搜索请求会被
`ConductorService._live_info_plan` 派给 `research` 池。但**池只是路由标签，
真正的执行者是一个 App**——`AgentPoolService.collect()` 收集的是已发布 App，
按 `metadata.primary_pool` 匹配到池。没有 App，池就是空的。

本服务负责幂等创建一个「小钰搜索」平台 Agent：
- `metadata.primary_pool = "research"` → 被搜索请求命中
- `metadata.capabilities = ["search", "research", "web_search", "fact_check"]`
  → 也参与 `capabilities` 匹配（不只靠池名）
- `preset_prompt` = `search_agent_system_prompt`（检索方法论）
- `tools` = 检索三件套（`web_search` / `web_extract` / `browser_action`）
- `long_term_memory` / `retrieval_config` 关闭：搜索任务不混入个人资料

## 为什么用「启动幂等 seed」而不是数据迁移

与 `PublicAIFeatureService.ensure_builtin_features()`、
`PersonaCapabilityService.ensure_builtin_capabilities()` 同模式：
- 迁移只跑一次，各环境时间点不同容易漏；
- 启动 seed 每次对齐，**只补不删**（不覆盖管理员改过的 Agent）；
- 避免迁移链多 head / revision id 冲突。

## 幂等判据

用 `App.name == "小钰搜索"` + `account_id IS NULL`（平台级）作为识别键。
管理员若改名或删除，seed 会**重新创建一个**——这是刻意的：
搜索垂类是路由链路的前提，缺失会让搜索请求退回 general，
属于「必须存在」的系统组件（与 `builtin:strong_reasoning` 同性质）。
如需停用，应通过 `enabled=False` 而非删除（文件名保留给后续扩展）。
"""

from __future__ import annotations

import logging

from internal.extension.database_extension import db

logger = logging.getLogger(__name__)

#: 搜索垂类 Agent 的识别名（平台级 App，account_id IS NULL）
SEARCH_AGENT_NAME = "小钰搜索"

#: 预挂载的检索工具（**只挂检索必需**，不挂无关工具）。
#: 结构对齐 `AppService.AUTO_CREATE_DEFAULT_TOOLS` 的 dict 形态：
#: `{type, provider_id, tool_id, params}`。
SEARCH_AGENT_TOOLS: tuple[dict, ...] = (
    {
        "type": "builtin_tool",
        "provider_id": "web_tools",
        "tool_id": "web_search",
        "params": {},
    },
    {
        "type": "builtin_tool",
        "provider_id": "web_tools",
        "tool_id": "web_extract",
        "params": {},
    },
    {
        "type": "builtin_tool",
        "provider_id": "browser_automation",
        "tool_id": "browser_action",
        "params": {},
    },
)


def _build_preset_prompt() -> str:
    """从系统提示词库取检索方法论（YAML seed，管理员可覆盖）。"""
    try:
        from internal.service.system_prompt_library_service import (
            SystemPromptLibraryService,
        )

        text = SystemPromptLibraryService().get_prompt_or_default(
            "search_agent_system_prompt"
        )
        if text:
            return text.strip()
    except Exception:
        logger.warning("读取 search_agent_system_prompt 失败，用内置兜底", exc_info=True)
    # 兜底：不依赖提示词库也能跑（YAML 丢失/库未迁移时）。
    return (
        "你是一名专职检索员。把信息查准、查全、可溯源。\n"
        "1. 复合问题拆成 2–4 个独立检索点分别查；\n"
        "2. 关键事实至少两个来源，单一来源要标注；\n"
        "3. 每条结论标注发布日期与来源；\n"
        "4. 检索失败就说明无法获取，绝不用训练数据补全。"
    )


def _resolve_model_config() -> dict:
    """为搜索 Agent 选一个可用模型（tier 升序取第一个 active 的 chat/multimodal）。

    ## 为什么不硬编码 provider/model

    模型池是运营配置面（admin `/admin/model-pool` 可增删改），硬编码会在
    模型下线后让 seed 永久失败。这里**运行时查池**，取最低档可用模型：
    - 搜索任务的成本大头在检索（按次计费），推理用低档模型即可；
    - 管理员后续可在管理端改这个 App 的模型配置。

    失败返回 `{}`——调用方据此**跳过创建**（`_publish_app_draft` 要求
    `model_config` 有 provider + model，提前判掉比抛异常干净）。
    """
    try:
        from internal.model.resource_pool_entity import ResourcePoolConfig

        row = (
            db.session.query(ResourcePoolConfig)
            .filter(
                ResourcePoolConfig.status == "active",
                ResourcePoolConfig.model_type.in_(("chat", "multimodal")),
            )
            .order_by(ResourcePoolConfig.tier.asc(), ResourcePoolConfig.created_at.asc())
            .first()
        )
        if row is None:
            logger.warning("模型池无可用 chat/multimodal 模型，跳过搜索 Agent 创建")
            return {}
        return {
            "provider": str(row.provider or ""),
            "model": str(row.model_name or ""),
        }
    except Exception:
        logger.warning("解析搜索 Agent 的模型配置失败", exc_info=True)
        return {}


def ensure_search_agent() -> bool:
    """确保搜索垂类 Agent 存在（幂等）。返回是否**新建**。

    失败返回 False 并记 warning——搜索垂类缺失不应阻断服务启动
    （`_live_info_plan` 会回落到 general，功能降级但可用）。
    """
    try:
        from internal.model.app import App

        existing = (
            db.session.query(App.id)
            .filter(
                App.name == SEARCH_AGENT_NAME,
                App.account_id.is_(None),
            )
            .first()
        )
        if existing is not None:
            # 已存在：不覆盖（管理员可能改过提示词/工具，覆盖等于冲掉配置）。
            return False

        model_config = _resolve_model_config()
        if not model_config:
            logger.warning(
                "无可解析的模型配置，跳过搜索 Agent 创建（搜索将回落 general）"
            )
            return False

        from internal.service.app_service import AppService

        # 用 injector 取（`AppService.db` 是 `SQLAlchemy` 依赖，不是 session）；
        # 与 `AgentCreationProposalService._app_service()` 同一模式。
        from app.http.app import injector

        app_service = injector.get(AppService)
        app = app_service.create_and_publish_platform_agent(
            name=SEARCH_AGENT_NAME,
            description="专职检索：新闻资讯、行业调研、事实核实。会自动拆解问题、多源交叉验证并标注来源。",
            preset_prompt=_build_preset_prompt(),
            model_config=model_config,
            tools=[dict(t) for t in SEARCH_AGENT_TOOLS],
            agent_metadata={
                # primary_pool 是路由匹配的第一优先级（semantic_score=1.0）
                "primary_pool": "research",
                "capabilities": ["search", "research", "web_search", "fact_check"],
                "task_types": ["搜索", "检索", "调研", "事实核实"],
                "routing_priority": 100,
            },
            extra_config={
                # 搜索任务只面向外部事实：不检索用户知识库、不用长期记忆，
                # 否则「查最新 AI 新闻」会混入用户自己的历史片段（记忆污染）。
                "long_term_memory": {"enabled": False},
                "retrieval_config": {
                    "retrieval_strategy": "off",
                    "k": 0,
                    "score_threshold": 0.0,
                },
            },
        )
        logger.info("已创建搜索垂类 Agent app_id=%s name=%s", app.id, SEARCH_AGENT_NAME)
        return True
    except Exception:
        logger.warning("创建搜索垂类 Agent 失败（搜索请求将回落 general）", exc_info=True)
        return False
