"""子池定义的启动幂等补齐（2026-12-05）。

## 为什么需要

`sub_pool_definition` 里的 Agent 池在 2026-07-24 被重写为
`tenant/general/code/translation/knowledge`，**丢掉了迁移 `i5d6e7f8a9b2`
seed 的 `research`/`coding`/`office`/`data`**。

而代码里三处仍然假设 `research` 存在：

| 位置 | 内容 |
|---|---|
| `agent_pool_entity.BUILTIN_AGENT_SUB_POOLS` | 定义了 `research` 池及 `task_keywords` |
| `agent_pool_service._BUILTIN_AGENTS` | `builtin:strong_reasoning` 的 `primary_pool="research"` |
| `conductor_service._live_info_plan` | `pool = "research" if "research" in pools else "general"` |

**断链后果**：`AgentSubPoolRegistry._load_pools_from_db()` 一旦查到行就
**完全替代**内置常量（`pools = db_pools if db_pools is not None else BUILTIN_AGENT_SUB_POOLS`），
所以 DB 缺 research 时内置常量里的定义彻底失效 → 搜索请求永远派给 `general`。

## 为什么用「启动幂等补齐」而不是数据迁移

与 `PublicAIFeatureService.ensure_builtin_features()` 同模式：
- 迁移只跑一次，本地/生产/新环境的时间点不同，容易出现「某环境漏了」
- 启动 seed 每次启动都对齐，且**只补不删**（不覆盖管理员改过的行）
- 避免迁移链多 head / revision id 冲突（本仓库历史事故）

## 只补 `research`，不补其他

`coding`/`office`/`data` 在 DB 里没有对应物，但**代码里也没有引用它们**
（`_live_info_plan` 只用 research；`_BUILTIN_AGENTS` 只有 strong_reasoning 用 research）。
补它们等于凭空造池，且没有对应 Agent 会落进去——属于「生成了却没人用」的孤儿数据。
将来需要时再补。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from internal.extension.database_extension import db
from internal.model.sub_pool_definition import SubPoolDefinition

logger = logging.getLogger(__name__)

#: 必须在 DB 里存在的 Agent 池（与 `agent_pool_entity.BUILTIN_AGENT_SUB_POOLS`
#: 的定义保持一致；该常量是**兜底**，DB 有行时以 DB 为准）。
REQUIRED_AGENT_POOLS: tuple[dict, ...] = (
    {
        "name": "research",
        "label": "研究",
        "description": "搜索、行业研究、竞品分析、事实核实",
        "default_capabilities": ["research", "search"],
        "task_keywords": [
            # 与 `agent_pool_entity.BUILTIN_AGENT_SUB_POOLS` 的 research 项对齐，
            # 并补上「搜索垂类 Agent」实际会遇到的入口说法（热搜/资讯/最新）。
            "调研", "搜索", "搜一下", "搜搜", "查一下", "竞品", "行业", "报告",
            "新闻", "热搜", "资讯", "事实核实", "最新", "进展", "动态",
        ],
        "visible_to_user": True,
        "is_system": True,
        "sort_order": 4,
    },
)


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def ensure_required_agent_pools(session=None) -> int:
    """补齐缺失的 Agent 池，返回**新增**条数（已存在的不动）。

    Args:
        session: 可选的 SQLAlchemy session（测试注入）；默认用全局 `db.session`。

    Returns:
        实际新增的行数（0 = 全部已存在，幂等）。
    """
    sess = session or db.session
    inserted = 0
    for spec in REQUIRED_AGENT_POOLS:
        exists = (
            sess.query(SubPoolDefinition.id)
            .filter(
                SubPoolDefinition.pool_type == "agent",
                SubPoolDefinition.name == spec["name"],
            )
            .first()
        )
        if exists is not None:
            # **不覆盖**：管理员可能改过 label/keywords/enabled，覆盖等于冲掉配置。
            # 与 `PublicAIFeatureService.ensure_builtin_features()` 的只增不删同口径。
            continue
        now = _utcnow_naive()
        sess.add(
            SubPoolDefinition(
                pool_type="agent",
                name=spec["name"],
                label=spec["label"],
                description=spec["description"],
                visible_to_user=spec["visible_to_user"],
                default_capabilities=list(spec["default_capabilities"]),
                task_keywords=list(spec["task_keywords"]),
                is_system=spec["is_system"],
                sort_order=spec["sort_order"],
                enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
        inserted += 1
    if inserted:
        try:
            sess.commit()
        except Exception:
            sess.rollback()
            raise
        # 池注册表有 60s 进程内缓存，写完必须失效，否则同一进程内
        # `resolve_valid_agent_pools()` 仍读到旧的 5 个池。
        try:
            from internal.entity.agent_pool_entity import refresh_cache

            refresh_cache()
        except Exception:
            logger.warning("刷新 Agent 池缓存失败（忽略）", exc_info=True)
        logger.info("已补齐缺失的 Agent 池：%d 个", inserted)
    return inserted
