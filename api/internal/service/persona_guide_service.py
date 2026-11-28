"""L1 对话式创作导师：把问答记录整理成分身草稿。"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from injector import inject
from langchain_core.messages import SystemMessage

from internal.exception import ValidateErrorException
from internal.model import Account, PersonaListing
from internal.service.base_service import BaseService
from internal.service.language_model_service import LanguageModelService
from internal.service.persona_capability_service import PersonaCapabilityService
from internal.service.persona_service import PersonaService
from internal.service.prompt_sync_service import PromptSyncService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


@inject
@dataclass
class PersonaGuideService(BaseService):
    db: SQLAlchemy
    language_model_service: LanguageModelService
    persona_service: PersonaService
    capability_service: PersonaCapabilityService

    def generate(self, account: Account, messages: list[dict[str, Any]]) -> PersonaListing:
        normalized = [
            item
            for item in (messages or [])
            if isinstance(item, dict)
            and str(item.get("content") or "").strip()
            and str(item.get("role") or "").strip() in {"user", "assistant"}
        ]
        if len(normalized) < 2:
            raise ValidateErrorException("请先完成创作导师的问答")

        conversation = "\n".join(
            f"{'用户' if item.get('role') == 'user' else '导师'}：{str(item.get('content')).strip()}"
            for item in normalized
        )
        capabilities = self.capability_service.list_for_user()
        capability_text = "\n".join(
            f"- {row.key} | {row.name} | {row.description}" for row in capabilities
        )
        template = PromptSyncService.get_prompt("persona_creation_draft") or ""
        if not template:
            raise ValidateErrorException("创作导师提示词未配置")
        # 提示词里含 JSON 示例的花括号，不能用 .format()；只替换两个具名占位符。
        prompt_text = template.replace("{conversation}", conversation).replace(
            "{capabilities}", capability_text or "（当前没有可用能力包）"
        )
        try:
            llm = self.language_model_service.get_feature_model("persona_guide")
            raw = llm.invoke([SystemMessage(content=prompt_text)])
        except Exception as exc:
            logger.warning("分身创作导师调用失败", exc_info=True)
            raise ValidateErrorException("创作导师暂时不可用，请稍后重试或改用手动创建") from exc

        payload = self._parse_payload(raw)
        if not payload:
            logger.warning("分身创作导师返回无法解析的草稿 preview=%s", str(raw or "")[:600])
            raise ValidateErrorException("创作导师没有生成有效草稿，请补充描述后重试")

        allowed_keys = {row.key for row in capabilities}
        payload["capability_keys"] = [
            key for key in payload.get("capability_keys") or [] if key in allowed_keys
        ][:3]
        payload["price_credits"] = self.persona_service._price_range()[0]
        return self.persona_service.create_draft(account, payload)

    @staticmethod
    def _parse_payload(raw: Any) -> dict[str, Any] | None:
        content = getattr(raw, "content", raw)
        if isinstance(content, list):
            content = "".join(
                str(block.get("text") or "") if isinstance(block, dict) else str(block)
                for block in content
            )
        text = str(content or "").strip()
        if not text:
            return None
        if text.startswith("```"):
            text = text.strip("`")
            if text.lower().startswith("json"):
                text = text[4:].strip()
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(text[start : end + 1])
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        name = str(data.get("name") or "").strip()
        description = str(data.get("description") or "").strip()
        methodology = data.get("methodology")
        if not name or not isinstance(methodology, dict):
            return None
        return {
            "name": name[:50],
            "description": description[:1024],
            "methodology": methodology,
            "capability_keys": data.get("capability_keys") or [],
            "knowledge_base_ids": [],
        }
