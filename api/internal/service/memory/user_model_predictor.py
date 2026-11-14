"""用户模型预测（先验）：从记忆推断「用户此刻可能要什么」。

## 这是什么 / 不是什么

- **是**：把「画像 + 近 7 天记忆主题 + 时间/星期」压成 ≤3 个**粗粒度候选**
  （提醒 / 建议排程 / 建议购买 / 建议看看 / 状态检查），每个候选**必须带证据记忆 id**，
  且置信度 < 0.6 一律不给——宁可不说，也不猜错。
- **不是**：不生成文案（由现有 conductor 生成）、不替代主动式 Agent 的规则决策、
  不做跨用户学习、不写任何记忆。

## 为什么单独一层（与「主题聚合/编译层」的关系）

- 主题聚合解决「**记得准**」（密度蒸馏）；
- 编译层（DigestManager）解决「**取得快**」（画像预热）；
- 本层解决「**从回忆升级为先验**」：不只回答「用户说过什么」，而是给出
  「基于他说过的，我猜他下一步要什么」——这是「外置大脑」真正区别于检索库的地方。

## 为什么不直接接入 `ProactiveDecisionService.decide`

该决策入口当前**没有生产调用点**（grep 全仓仅 orchestrator 的同名方法）。
在预测准确率未离线验证前接入，等于把猜测直接变成用户可见的打扰。
所以本层先以**只读能力**交付（服务 + API + 离线回放脚本），
接入决策链作为后续独立改动，并需过 `confidence ≥ 0.6` 与负反馈降权两道门。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

# 动作类型：先只支持 5 类粗粒度（越细越容易假阳性）
ACTION_REMIND = "remind"
ACTION_SUGGEST_SCHEDULE = "suggest_schedule"
ACTION_SUGGEST_PURCHASE = "suggest_purchase"
ACTION_SUGGEST_CONTENT = "suggest_content"
ACTION_CHECK_STATUS = "check_status"
ACTION_TYPES = frozenset(
    {
        ACTION_REMIND,
        ACTION_SUGGEST_SCHEDULE,
        ACTION_SUGGEST_PURCHASE,
        ACTION_SUGGEST_CONTENT,
        ACTION_CHECK_STATUS,
    }
)

# 置信度门控：低于此值不输出（防呆：猜测不作为建议展示）
MIN_CONFIDENCE = 0.6


@dataclass(frozen=True)
class PredictedNeed:
    """一个预测候选（不可变，便于审计与快照对比）。"""

    action_type: str
    label: str
    confidence: float
    evidence: tuple[str, ...]


def sanitize_predictions(
    raw: Any,
    *,
    valid_memory_ids: Iterable[str],
    limit: int = 3,
    min_confidence: float = MIN_CONFIDENCE,
) -> list[PredictedNeed]:
    """把 LLM 输出清洗成**可安全使用**的候选列表（纯函数，可单测）。

    四条硬约束（任一不满足即丢弃该候选，不做「修补」）：
    1. `action_type` 必须是 5 类之一（不允许模型自造类型）；
    2. `confidence` 必须是数字且 ≥ `min_confidence`；
    3. `evidence` 非空，且**每个 id 都必须在 `valid_memory_ids` 里**
       （否则就是编造证据——宁可丢掉整个候选）；
    4. `label` 非空且 ≤40 字（防止注入整段文案）。

    为什么证据必须校验：预测的价值是「能说出因为你说过 X」。
    证据 id 不在库里，说明模型在编理由，这类候选一旦展示就是误导。
    """
    if not isinstance(raw, list):
        return []
    valid = {str(x) for x in valid_memory_ids}
    out: list[PredictedNeed] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        action_type = str(item.get("action_type") or "").strip()
        if action_type not in ACTION_TYPES or action_type in seen:
            continue
        label = str(item.get("label") or "").strip()
        if not label or len(label) > 40:
            continue
        try:
            confidence = float(item.get("confidence"))
        except (TypeError, ValueError):
            continue
        if confidence < float(min_confidence) or confidence > 1.0:
            continue
        raw_evidence = item.get("evidence")
        if not isinstance(raw_evidence, (list, tuple)):
            continue
        # 模型常把 id 包成 "[m1]" / "（m1）" / "m1," —— 统一剥掉包装再校验，
        # 否则「格式差异」会被误判成「编造证据」，把好候选整条丢掉（实测返回 0 条）。
        evidence = tuple(
            cleaned
            for cleaned in (
                str(x).strip().strip("[]（）()「」,，.。'\"") for x in raw_evidence
            )
            if cleaned
        )
        if not evidence or any(e not in valid for e in evidence):
            continue
        seen.add(action_type)
        out.append(
            PredictedNeed(
                action_type=action_type,
                label=label,
                confidence=round(confidence, 3),
                evidence=evidence[:5],
            )
        )
        if len(out) >= max(int(limit), 1):
            break
    return out


def parse_predictions(raw_text: str) -> Any:
    """从模型输出里抠出 JSON 数组（容忍 ```json 围栏与前后废话）。"""
    text = str(raw_text or "").strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except Exception:
        return None


class UserModelPredictor:
    """把记忆压成「下一步可能要什么」的先验（只读，不写任何数据）。"""

    #: 近 N 天的流水参与预测（更早的由主题聚合压缩成阶段事实，粒度已够）
    RECENT_DAYS = 7
    #: 画像类记忆最多取多少条作为信号
    MAX_PROFILE_SIGNALS = 20

    def __init__(self, db=None, llm=None) -> None:
        self._db = db
        self._llm = llm

    # ------------------------------------------------------------------
    def predict(
        self,
        owner_key: str,
        *,
        now: Optional[Any] = None,
        limit: int = 3,
        as_of: Optional[Any] = None,
    ) -> list[PredictedNeed]:
        """返回 ≤`limit` 个候选；任何环节失败都返回空列表（绝不抛给调用方）。

        Args:
            as_of: **历史时刻快照**（严谨离线回放用）。非空时只读
                ``created_at <= as_of`` 的记忆，模拟「当时的记忆状态」——
                否则用最终记忆去预测历史某轮会泄漏未来信息，指标虚高。
        """
        try:
            signals = self._collect_signals(owner_key, now=now, as_of=as_of)
        except Exception:
            logger.warning("user_model_predict: 收集信号失败", exc_info=True)
            return []
        if not signals["memories"]:
            return []

        raw = self._ask_llm(signals)
        return sanitize_predictions(
            raw, valid_memory_ids=signals["ids"], limit=limit
        )

    # ------------------------------------------------------------------
    def _collect_signals(
        self,
        owner_key: str,
        *,
        now: Optional[Any] = None,
        as_of: Optional[Any] = None,
    ) -> dict:
        """收集三类信号：画像记忆、近期流水、时间上下文。

        ``as_of`` 非空时：只取 ``created_at <= as_of`` 的记忆（历史切片），
        且「近 N 天」也以 as_of 为基准——这是离线回放不泄漏未来信息的唯一保证。
        """
        from datetime import UTC, datetime, timedelta

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.extension.database_extension import db as _db
        from sqlalchemy import text as _sql

        db = self._db or _db
        owner = MemoryOwnerKey.parse(owner_key)
        where, binds = owner.pg_sql_predicate("um")
        current = now or datetime.now(UTC)
        cutoff = as_of or current

        rows = db.session.execute(
            _sql(
                f"""SELECT um.id::text, um.content, um.memory_type,
                           coalesce(um.metadata->>'memory_point','') AS point
                    FROM user_memory um
                    WHERE {where}
                      AND um.status = 'active'
                      AND um.created_at <= :cutoff
                      AND (um.memory_type IN
                             ('preference','habit','identity','goal','capability','aversion')
                           OR um.created_at >= :since)
                    ORDER BY (um.metadata->>'salience_score')::float8 DESC NULLS LAST,
                             um.created_at DESC
                    LIMIT :limit"""
            ),
            {
                **binds,
                "cutoff": cutoff,
                "since": cutoff - timedelta(days=self.RECENT_DAYS),
                "limit": self.MAX_PROFILE_SIGNALS,
            },
        ).fetchall()

        memories = [
            {
                "id": str(r[0]),
                "content": str(r[1] or ""),
                "memory_type": str(r[2] or ""),
                "point": str(r[3] or ""),
            }
            for r in rows
            if str(r[1] or "").strip()
        ]
        return {
            "memories": memories,
            "ids": [m["id"] for m in memories],
            "local_time": current.isoformat(),
            "weekday": current.strftime("%A"),
            "hour": current.hour,
        }

    # ------------------------------------------------------------------
    def _ask_llm(self, signals: dict) -> Any:
        """调模型产出候选（prompt 走提示词库，不硬编码）。"""
        try:
            from internal.service.language_model_service import LanguageModelService
            from internal.service.memory.llm_activity_probe import LLMActivityProbe
            from internal.service.system_prompt_library_service import SystemPromptLibraryService

            body = "\n".join(
                f"[{m['id']}] ({m['memory_type']}) {m['content'][:160]}"
                for m in signals["memories"]
            )
            prompt = SystemPromptLibraryService().get_prompt_or_default(
                "memory_user_model_predict_prompt"
            ).format(
                memories=body,
                local_time=signals["local_time"],
                weekday=signals["weekday"],
                hour=signals["hour"],
            )
            llm = self._llm or LanguageModelService.get_feature_model(
                "memory_consolidation"
            )
            result = LLMActivityProbe.invoke_with_probe(
                llm, prompt, feature_key="memory_consolidation"
            )
            return parse_predictions(str(getattr(result, "content", "") or ""))
        except Exception:
            logger.warning("user_model_predict: 模型调用失败（返回空预测）", exc_info=True)
            return None
