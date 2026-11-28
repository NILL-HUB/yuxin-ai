"""分身能力包目录。

用户看到的是「能力包」（面向结果），不是原始工具。能力包由管理员维护，
内部持有 AppConfig tools 结构；发布时解析为快照，运行时二次校验。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from injector import inject

from internal.exception import NotFoundException, ValidateErrorException
from internal.model import PersonaCapability
from internal.service.base_service import BaseService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


# 内置能力包：只补不删；管理员改过的记录不会被启动 seed 覆盖。
# tools 结构与 AppConfigVersion.tools 一致，发布时由 AppService 统一校验。
_BUILTIN_CAPABILITIES: list[dict[str, Any]] = [
    {
        "key": "web_search",
        "name": "联网搜索",
        "description": "搜索网页并给出摘要来源，适合查资料、看最新信息",
        "icon": "icon-search",
        "tools": [
            {"type": "builtin_tool", "provider_id": "web_tools", "tool_id": "web_search", "params": {}}
        ],
        "risk_level": "safe",
        "sort_order": 10,
    },
    {
        "key": "web_extract",
        "name": "网页正文提取",
        "description": "打开指定网页并提取正文，适合读文章、整理资料",
        "icon": "icon-file",
        "tools": [
            {"type": "builtin_tool", "provider_id": "web_tools", "tool_id": "web_extract", "params": {}}
        ],
        "risk_level": "safe",
        "sort_order": 20,
    },
    {
        "key": "arxiv_search",
        "name": "论文检索",
        "description": "检索 arXiv 论文，适合学术资料与前沿研究",
        "icon": "icon-book",
        "tools": [
            {"type": "builtin_tool", "provider_id": "arxiv", "tool_id": "arxiv_search", "params": {}}
        ],
        "risk_level": "safe",
        "sort_order": 30,
    },
    {
        "key": "weather",
        "name": "天气查询",
        "description": "查询城市天气，适合出行、活动安排",
        "icon": "icon-cloud",
        "tools": [
            {"type": "builtin_tool", "provider_id": "gaode", "tool_id": "gaode_weather", "params": {}}
        ],
        "risk_level": "safe",
        "sort_order": 40,
    },
    {
        "key": "document_read",
        "name": "读取文档",
        "description": "读取知识库/工作区中的文档内容，适合做摘要、问答",
        "icon": "icon-file",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "document_tools",
                "tool_id": "read_document",
                "params": {},
            }
        ],
        "risk_level": "safe",
        "sort_order": 50,
    },
    {
        "key": "document_export",
        "name": "导出文档",
        "description": "把整理结果导出为文档，适合交付成果",
        "icon": "icon-download",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "document_tools",
                "tool_id": "export_document",
                "params": {},
            }
        ],
        "risk_level": "medium",
        "sort_order": 60,
    },
    {
        "key": "document_edit",
        "name": "编辑文档",
        "description": "修改工作区文档内容，适合需要落稿的任务",
        "icon": "icon-edit",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "document_tools",
                "tool_id": "edit_document",
                "params": {},
            }
        ],
        "risk_level": "medium",
        "sort_order": 70,
    },
    {
        "key": "file_center",
        "name": "文件中心",
        "description": "读写个人文件中心的文件，适合整理与交付",
        "icon": "icon-folder",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "file_center",
                "tool_id": "file_center",
                "params": {},
            }
        ],
        "risk_level": "medium",
        "sort_order": 80,
    },
    {
        "key": "image_generate",
        "name": "生成图片",
        "description": "根据文字生成图片，适合配图、海报草稿",
        "icon": "icon-image",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "qwen",
                "tool_id": "qwen_image_text_to_image",
                "params": {"image_size": "1328x1328", "num_inference_steps": 50, "cfg": 4.0},
            }
        ],
        "risk_level": "medium",
        "sort_order": 90,
    },
    {
        "key": "audio_transcribe",
        "name": "音频转写",
        "description": "把录音转成文字，适合会议记录、访谈整理",
        "icon": "icon-file-audio",
        "tools": [
            {
                "type": "builtin_tool",
                "provider_id": "audio_tools",
                "tool_id": "audio_transcribe",
                "params": {},
            }
        ],
        "risk_level": "medium",
        "sort_order": 100,
    },
]


@inject
@dataclass
class PersonaCapabilityService(BaseService):
    db: SQLAlchemy

    def ensure_builtin_capabilities(self) -> int:
        """启动 seed：只补缺失 key，不覆盖管理员编辑。"""
        inserted = 0
        for item in _BUILTIN_CAPABILITIES:
            existing = (
                self.db.session.query(PersonaCapability)
                .filter(PersonaCapability.key == item["key"])
                .one_or_none()
            )
            if existing is not None:
                continue
            try:
                self.db.session.add(
                    PersonaCapability(
                        key=item["key"],
                        name=item["name"],
                        description=item["description"],
                        icon=item.get("icon", ""),
                        tools=item["tools"],
                        risk_level=item.get("risk_level", "safe"),
                        allowed_for_persona=True,
                        enabled=True,
                        sort_order=int(item.get("sort_order", 0)),
                    )
                )
                inserted += 1
            except Exception:
                self.db.session.rollback()
                logger.warning("persona capability seed failed key=%s", item.get("key"), exc_info=True)
        if inserted:
            self.db.session.commit()
        return inserted

    def list_for_user(self) -> list[PersonaCapability]:
        return (
            self.db.session.query(PersonaCapability)
            .filter(
                PersonaCapability.enabled == True,  # noqa: E712
                PersonaCapability.allowed_for_persona == True,  # noqa: E712
            )
            .order_by(PersonaCapability.sort_order.asc(), PersonaCapability.created_at.asc())
            .all()
        )

    def list_all(self) -> list[PersonaCapability]:
        return (
            self.db.session.query(PersonaCapability)
            .order_by(PersonaCapability.sort_order.asc(), PersonaCapability.created_at.asc())
            .all()
        )

    def get_by_key(self, key: str) -> PersonaCapability | None:
        return (
            self.db.session.query(PersonaCapability)
            .filter(PersonaCapability.key == str(key or "").strip())
            .one_or_none()
        )

    def resolve_for_draft(self, keys: list[str]) -> list[dict[str, Any]]:
        """校验并返回能力包快照（不存在/未启用/不允许 → 明确报错）。"""
        normalized = [str(key or "").strip() for key in (keys or []) if str(key or "").strip()]
        # 去重保序
        seen: set[str] = set()
        unique_keys = [key for key in normalized if not (key in seen or seen.add(key))]
        if not unique_keys:
            return []
        rows = (
            self.db.session.query(PersonaCapability)
            .filter(PersonaCapability.key.in_(unique_keys))
            .all()
        )
        by_key = {row.key: row for row in rows}
        snapshots: list[dict[str, Any]] = []
        for key in unique_keys:
            row = by_key.get(key)
            if row is None:
                raise ValidateErrorException(f"能力包不存在：{key}")
            if not bool(row.enabled):
                raise ValidateErrorException(f"能力包已下线：{row.name or key}")
            if not bool(row.allowed_for_persona):
                raise ValidateErrorException(f"能力包暂不允许分身使用：{row.name or key}")
            snapshots.append(
                {
                    "key": row.key,
                    "name": row.name,
                    "description": row.description,
                    "icon": row.icon,
                    "risk_level": row.risk_level,
                    "tools": list(row.tools or []),
                }
            )
        return snapshots

    @staticmethod
    def merge_tools(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """把能力包内的工具去重合并为 AppConfigVersion.tools。"""
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for snapshot in snapshots or []:
            for tool in snapshot.get("tools") or []:
                if not isinstance(tool, dict):
                    continue
                key = (
                    str(tool.get("type") or ""),
                    str(tool.get("provider_id") or ""),
                    str(tool.get("tool_id") or ""),
                )
                if key in seen:
                    continue
                seen.add(key)
                merged.append(
                    {
                        "type": key[0],
                        "provider_id": key[1],
                        "tool_id": key[2],
                        "params": dict(tool.get("params") or {}),
                    }
                )
        return merged

    def upsert(self, payload: dict[str, Any], *, key: str = "") -> PersonaCapability:
        """管理员新增/更新能力包。"""
        normalized_key = str(key or payload.get("key") or "").strip()
        if not normalized_key:
            raise ValidateErrorException("能力包 key 不能为空")
        row = self.get_by_key(normalized_key)
        if row is None:
            row = PersonaCapability(
                key=normalized_key,
                name=str(payload.get("name") or normalized_key)[:128],
                description=str(payload.get("description") or ""),
                icon=str(payload.get("icon") or "")[:64],
                tools=list(payload.get("tools") or []),
                risk_level=str(payload.get("risk_level") or "safe")[:16],
                allowed_for_persona=bool(payload.get("allowed_for_persona", True)),
                enabled=bool(payload.get("enabled", True)),
                sort_order=int(payload.get("sort_order") or 0),
            )
            self.db.session.add(row)
            self.db.session.commit()
            return row

        if "name" in payload:
            row.name = str(payload.get("name") or row.name)[:128]
        if "description" in payload:
            row.description = str(payload.get("description") or "")
        if "icon" in payload:
            row.icon = str(payload.get("icon") or "")[:64]
        if "tools" in payload:
            row.tools = list(payload.get("tools") or [])
        if "risk_level" in payload:
            row.risk_level = str(payload.get("risk_level") or "safe")[:16]
        if "allowed_for_persona" in payload:
            row.allowed_for_persona = bool(payload.get("allowed_for_persona"))
        if "enabled" in payload:
            row.enabled = bool(payload.get("enabled"))
        if "sort_order" in payload:
            row.sort_order = int(payload.get("sort_order") or 0)
        self.db.session.commit()
        return row

    def delete(self, key: str) -> None:
        row = self.get_by_key(key)
        if row is None:
            raise NotFoundException("能力包不存在")
        self.db.session.delete(row)
        self.db.session.commit()

    @staticmethod
    def serialize(row: PersonaCapability) -> dict[str, Any]:
        return {
            "key": row.key,
            "name": row.name,
            "description": row.description,
            "icon": row.icon,
            "tools": list(row.tools or []),
            "risk_level": row.risk_level,
            "allowed_for_persona": bool(row.allowed_for_persona),
            "enabled": bool(row.enabled),
            "sort_order": int(row.sort_order or 0),
        }
