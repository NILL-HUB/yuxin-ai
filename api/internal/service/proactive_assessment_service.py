"""主动事件模型研判（P3）。

定位：规则 Gate 之后、真正打扰用户之前的一道轻量判断。只回答
``accept / ignore / unavailable``，不执行动作、不改写事件。模型未绑定或失败时
一律 unavailable（不投递），由规则决策兜底，绝不放宽安全边界。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from injector import inject
from pydantic import BaseModel, Field

from internal.service.base_service import BaseService
from internal.service.language_model_service import LanguageModelService
from internal.service.prompt_sync_service import PromptSyncService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)

FEATURE_KEY = "proactive_assessment"
PROMPT_KEY = "proactive_assessment_prompt"
VALID_ACTIONS = ("accept", "ignore", "unavailable")


class ProactiveAssessmentResult(BaseModel):
    action: str = Field(default="unavailable")
    confidence: float = Field(default=0.0)
    reason_code: str = Field(default="")
    user_value: str = Field(default="")


@dataclass(frozen=True)
class ProactiveAssessmentVerdict:
    action: str
    confidence: float = 0.0
    reason_code: str = ""
    user_value: str = ""
    error: str = ""


@inject
@dataclass
class ProactiveAssessmentService(BaseService):
    db: SQLAlchemy

    def assess(self, item, *, level: str) -> ProactiveAssessmentVerdict:
        try:
            model = LanguageModelService.get_feature_model(FEATURE_KEY)
        except Exception as exc:
            logger.info("主动研判模型不可用 feature=%s", FEATURE_KEY)
            return ProactiveAssessmentVerdict("unavailable", error=str(exc or "model_unavailable"))

        payload = dict(getattr(item, "payload", None) or {})
        event = {
            "kind": str(getattr(item, "kind", "") or ""),
            "title": str(getattr(item, "title", "") or ""),
            "summary": str(getattr(item, "summary", "") or ""),
            "reason": str(getattr(item, "reason", "") or ""),
            "confidence": payload.get("confidence", 0.5),
        }
        trust = {}
        try:
            from internal.service.proactive_feed_service import ProactiveFeedService

            trust = ProactiveFeedService(db=self.db).trust_stats(
                getattr(item, "owner_account_id", None), days=30
            )
        except Exception:
            logger.debug("读取主动研判信任统计失败，按空统计处理", exc_info=True)

        prompt = PromptSyncService.get_prompt(
            PROMPT_KEY,
            event=json.dumps(event, ensure_ascii=False),
            level=str(level or "results_only"),
            trust=json.dumps(trust or {}, ensure_ascii=False, default=str),
        )
        if not prompt:
            return ProactiveAssessmentVerdict("unavailable", error="prompt_missing")

        try:
            from internal.lib.structured_output import with_structured_output_fallback

            structured = with_structured_output_fallback(model, ProactiveAssessmentResult)
            raw = structured.invoke(prompt)
            if isinstance(raw, dict):
                result = ProactiveAssessmentResult(**raw)
            elif isinstance(raw, ProactiveAssessmentResult):
                result = raw
            else:
                result = ProactiveAssessmentResult(
                    action=str(getattr(raw, "action", "unavailable") or "unavailable"),
                    confidence=float(getattr(raw, "confidence", 0.0) or 0.0),
                    reason_code=str(getattr(raw, "reason_code", "") or ""),
                    user_value=str(getattr(raw, "user_value", "") or ""),
                )
            action = str(result.action or "").strip().lower()
            if action not in VALID_ACTIONS:
                action = "unavailable"
            confidence = min(max(float(result.confidence or 0.0), 0.0), 1.0)
            return ProactiveAssessmentVerdict(
                action=action,
                confidence=confidence,
                reason_code=str(result.reason_code or "")[:120],
                user_value=str(result.user_value or "")[:500],
            )
        except Exception as exc:
            logger.warning("主动研判调用失败，按 unavailable 处理", exc_info=True)
            return ProactiveAssessmentVerdict("unavailable", error=str(exc or "invoke_failed"))
