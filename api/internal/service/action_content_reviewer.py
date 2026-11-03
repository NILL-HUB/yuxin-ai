"""独立内容审查（B-7 第二道过滤）。

定位：规则引擎判不了「这段话该不该替用户说出去」时，用独立模型做语义审查。
约束：
    - 只看用户原话 + 待发内容 + 动作摘要，不拿主 Agent 的推理链（避免自辩）；
    - 只能升级风险（调用方只接受 low 放行），不能降低规则引擎的拒绝；
    - 任何失败（未绑定模型 / 超时 / 解析失败）返回 None，调用方按「需确认」处理。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

FEATURE_KEY = "action_content_review"
PROMPT_KEY = "action_content_review_prompt"
MAX_CONTENT_CHARS = 3000
VALID_RISKS = ("low", "medium", "high")


@dataclass
class ContentVerdict:
    risk: str
    categories: list[str] = field(default_factory=list)
    reason: str = ""


class ActionContentReviewer:
    """对外发送内容的独立语义审查。"""

    def review(
        self,
        *,
        user_query: str,
        content: str,
        tool_name: str,
    ) -> Optional[ContentVerdict]:
        text = str(content or "").strip()
        if not text:
            return None
        try:
            from internal.service.language_model_service import LanguageModelService

            model = LanguageModelService.get_feature_model(FEATURE_KEY)
        except Exception:
            logger.info("内容审查模型未绑定，按需确认处理 feature=%s", FEATURE_KEY)
            return None

        try:
            from internal.service.prompt_sync_service import PromptSyncService

            prompt = PromptSyncService.get_prompt(
                PROMPT_KEY,
                user_query=str(user_query or "")[:MAX_CONTENT_CHARS],
                tool_name=str(tool_name or ""),
                content=text[:MAX_CONTENT_CHARS],
            )
            if not prompt:
                logger.warning("内容审查 prompt 未找到 key=%s，按需确认处理", PROMPT_KEY)
                return None
            response = model.invoke(prompt)
            raw = getattr(response, "content", response)
            if isinstance(raw, list):
                raw = "\n".join(
                    str(part.get("text", "") if isinstance(part, dict) else part)
                    for part in raw
                )
            return self._parse(str(raw or ""))
        except Exception:
            logger.warning("内容审查调用失败，按需确认处理", exc_info=True)
            return None

    @staticmethod
    def _parse(raw: str) -> Optional[ContentVerdict]:
        match = re.search(r"\{.*\}", raw, re.S)
        if not match:
            return None
        try:
            data: Any = json.loads(match.group(0))
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        risk = str(data.get("risk") or "").strip().lower()
        if risk not in VALID_RISKS:
            return None
        categories = data.get("categories") or []
        if isinstance(categories, str):
            categories = [categories]
        if not isinstance(categories, list):
            categories = []
        return ContentVerdict(
            risk=risk,
            categories=[str(item)[:32] for item in categories][:8],
            reason=str(data.get("reason") or "")[:300],
        )
