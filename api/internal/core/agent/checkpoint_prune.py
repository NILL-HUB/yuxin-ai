"""两层 checkpoint 裁剪（大存档点 10 个 / 小存档点 50 个）。

## 用户需求（2026-11-30 原话）

> 「会话存档点做两层吧，分大小存档点，小的精细化到每次工具调用，大的做到
> 每次用户消息，大的上限 10 轮，小的上限 50 次，这样区分应该就可以比较好
> 管理存档点的体积，单用户成本固定。」

## 什么是 checkpoint（先说清楚这个）

LangGraph 每执行完一个**图节点**就写一次存档点。节点分两类：

| 类型 | 触发时机 | 单轮量级 | 保留上限 |
|---|---|---|---|
| **大**（用户消息 → 一轮推理结束） | 最后一条消息是 `AIMessage`（无待执行 tool_calls） | 1 个/轮 | **10 个** |
| **小**（每次工具调用） | 最后一条消息是 `ToolMessage` | N 个/轮 | **50 个** |

**为什么分层能固定成本**：
```
上限 = 10 × (一轮完整状态) + 50 × (单次工具状态)
```
不随对话轮数增长。原来单会话可累积 1000+ 个，现在是固定上界。

## 如何区分大/小（实测依据）

`aprune` 只按 namespace 分组，无法区分节点类型。但我们从 checkpoint 内容
可以精确判断——**看 `channel_values.messages` 最后一条消息的类型**：

| 最后一条 | 含义 |
|---|---|
| `ToolMessage` | 工具刚执行完 → **小存档点** |
| `AIMessage`（无 tool_calls） | 一轮推理结束 → **大存档点** |
| `AIMessage`（有 tool_calls） | 工具即将执行 → 中间态，按小存档点计 |

生产实测验证：4 个连续 checkpoint 的 last_type 分别是
`ToolMessage` / `AIMessage(有 tool_calls)` / `AIMessage` / `AIMessage`，与上述判断一致。

## 实现

不用 `aprune`（它不支持按类型分），改为：列出该 thread 全部 checkpoint →
按类型分组 → 各组超限时删最旧的（保留最新 N 个）。

删除用 saver 的 `adelete_for_runs` 或直接 Redis DEL（按 checkpoint_id）。
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# 大存档点（每轮用户消息）保留上限
DEFAULT_KEEP_ROUNDS = 10
# 小存档点（每次工具调用）保留上限
DEFAULT_KEEP_TOOL_STEPS = 50


def _resolve_limits() -> tuple[int, int]:
    """从 admin 配置读上限；缺省用内置默认。

    走 `context_budget` 段（与 checkpoint TTL 同源），不新增平行配置入口。
    """
    rounds = DEFAULT_KEEP_ROUNDS
    steps = DEFAULT_KEEP_TOOL_STEPS
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        section = GlobalControlConfigService().get_config("context_budget") or {}
        value = section.get("checkpoint_keep_rounds")
        if isinstance(value, (int, float)) and value > 0:
            rounds = int(value)
        value = section.get("checkpoint_keep_tool_steps")
        if isinstance(value, (int, float)) and value > 0:
            steps = int(value)
    except Exception:
        logger.debug("读取 checkpoint 分层上限失败，用默认值", exc_info=True)
    return rounds, steps


def classify_checkpoint(payload: dict | None) -> str:
    """按 checkpoint 内容的最后一条消息类型，判定「大」还是「小」存档点。

    Returns:
        ``"round"``（一轮结束，大）｜``"step"``（工具调用后，小）｜``"unknown"``
    """
    if not isinstance(payload, dict):
        return "unknown"
    try:
        channel_values = ((payload.get("checkpoint") or {}).get("channel_values")) or {}
        messages = channel_values.get("messages") or []
        if not messages:
            return "unknown"
        last = messages[-1]
        if not isinstance(last, dict):
            return "unknown"
        lc_id = last.get("id")
        type_name = ""
        if isinstance(lc_id, list) and lc_id:
            type_name = str(lc_id[-1])
        elif isinstance(lc_id, str):
            type_name = lc_id
        kwargs = last.get("kwargs") or {}
        if type_name == "ToolMessage":
            return "step"
        if type_name == "AIMessage":
            # 有 tool_calls → 工具即将执行（中间态，按小计）
            if kwargs.get("tool_calls"):
                return "step"
            return "round"
        return "unknown"
    except Exception:
        return "unknown"


async def prune_thread_checkpoints(
    saver: Any,
    thread_id: str,
    *,
    keep_rounds: int | None = None,
    keep_tool_steps: int | None = None,
) -> dict[str, Any]:
    """按「大/小存档点」分层裁剪某个 thread 的 checkpoint。

    Args:
        saver: ``LoopAwareAsyncRedisSaver`` 实例（需有 ``alist`` 与 ``redis`` 客户端）
        thread_id: LangGraph thread id（本项目为 ``conv:<conversation_id>:<agent>``）
        keep_rounds: 大存档点保留数（默认读 admin 配置，缺省 10）
        keep_tool_steps: 小存档点保留数（默认读 admin 配置，缺省 50）

    Returns:
        ``{rounds_before, rounds_kept, steps_before, steps_kept, deleted}``；
        失败返回含 ``error`` 的字典（**裁剪失败绝不阻断对话**）。
    """
    if saver is None or not thread_id:
        return {"error": "saver_or_thread_missing"}

    rounds_limit, steps_limit = _resolve_limits()
    if keep_rounds and keep_rounds > 0:
        rounds_limit = keep_rounds
    if keep_tool_steps and keep_tool_steps > 0:
        steps_limit = keep_tool_steps

    try:
        # 1) 列出该 thread 全部 checkpoint（按时间升序，alist 默认返回新→旧）
        entries: list[tuple[str, str]] = []  # (checkpoint_id, kind)
        async for item in saver.alist({"configurable": {"thread_id": thread_id}}):
            checkpoint_id = ""
            try:
                cfg = getattr(item, "config", None) or {}
                checkpoint_id = str(
                    (cfg.get("configurable") or {}).get("checkpoint_id") or ""
                )
            except Exception:
                checkpoint_id = ""
            if not checkpoint_id:
                continue
            payload = getattr(item, "checkpoint", None) or {}
            # alist 返回的 checkpoint 是已反序列化的 dict（含 channel_values）
            entries.append((checkpoint_id, classify_checkpoint(payload)))

        if not entries:
            return {"rounds_before": 0, "rounds_kept": 0, "steps_before": 0,
                    "steps_kept": 0, "deleted": 0}

        # 2) 分组：alist 已按「新→旧」返回，下标 >= limit 的就是要删的旧存档
        rounds = [cid for cid, kind in entries if kind == "round"]
        steps = [cid for cid, kind in entries if kind == "step"]
        to_delete: list[str] = []
        to_delete.extend(rounds[rounds_limit:])
        to_delete.extend(steps[steps_limit:])

        # 3) 逐个删除（saver 没有「按 checkpoint_id 删」的公开接口，
        #    用它的 redis 客户端直接 DEL；key 由 saver 内部规则生成）
        deleted = 0
        if to_delete:
            deleted = await _delete_checkpoint_keys(saver, thread_id, to_delete)

        return {
            "rounds_before": len(rounds),
            "rounds_kept": min(len(rounds), rounds_limit),
            "steps_before": len(steps),
            "steps_kept": min(len(steps), steps_limit),
            "deleted": deleted,
        }
    except Exception as exc:  # noqa: BLE001 - 裁剪失败绝不影响对话
        logger.warning("checkpoint 分层裁剪失败 thread=%s", thread_id, exc_info=True)
        return {"error": str(exc)[:200]}


async def _delete_checkpoint_keys(saver: Any, thread_id: str, checkpoint_ids: list[str]) -> int:
    """删除指定 checkpoint 的 Redis key（含 write 与 latest 索引）。

    key 命名（与 langgraph-checkpoint-redis 一致，实测确认）：
        ``checkpoint:<thread_id>:<ns>:<checkpoint_id>``
        ``checkpoint_write:<thread_id>:<ns>:<checkpoint_id>:<idx>``
        ``checkpoint_latest:<thread_id>:<ns>``（需更新，不能直接删）
    """
    redis_client = getattr(saver, "_redis", None)
    if redis_client is None:
        return 0
    deleted = 0
    for cid in checkpoint_ids:
        try:
            # 用 SCAN 匹配（ns 不确定，可能是 __empty__ 或子图名）
            pattern = f"checkpoint:*:{cid}"
            keys: list[str] = []
            async for key in redis_client.scan_iter(match=pattern, count=200):
                keys.append(key.decode() if isinstance(key, bytes) else str(key))
            # 补 write 键（格式 checkpoint_write:<thread>:<ns>:<cid>:<idx>）
            async for key in redis_client.scan_iter(
                match=f"checkpoint_write:*:{cid}:*", count=200
            ):
                keys.append(key.decode() if isinstance(key, bytes) else str(key))
            if keys:
                await redis_client.delete(*keys)
                deleted += 1
        except Exception:
            logger.debug("删除 checkpoint 失败 cid=%s", cid[:12], exc_info=True)
    return deleted
