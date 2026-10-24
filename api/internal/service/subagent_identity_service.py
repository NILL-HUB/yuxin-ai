"""子代理执行身份解析（单一权威）。

指挥官的 `TaskPlanItem.agent_id` 指向一个已发布 App 时，执行侧需要把它翻译成
「子代理的角色与模型」，而不是继续复用宿主主助手的身份。

边界：
- 只认 `status=published` 且 `is_public=true` 的 App（与指挥官摘要同口径）；
- `agent_metadata.enabled=false` 视为不可用；
- 任何解析失败都返回 None，由调用方回退宿主（**不阻断子任务**）；
- 本期只解析角色/模型；工具仍由子任务自检索（AppConfig.tools 结构不统一，
  过早白名单化会让子任务缺工具）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from injector import inject

from internal.model import App, AppConfig
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService

logger = logging.getLogger(__name__)

_ROLE_PROMPT_HEADER = "# 你当前的角色"
_TASK_PROMPT_HEADER = "# 本次子任务"


@dataclass
class SubAgentIdentity:
    app_id: str
    name: str
    description: str = ""
    system_prompt: str = ""
    capabilities: list[str] = field(default_factory=list)
    model_id: str = ""
    model_tier: str = ""
    # 按 AppConfig 构建的运行时工具（builtin/api + 知识库 + 工作流）。
    # 非空时执行侧以它为子代理的严格工具边界；为空回退子任务自检索。
    runtime_tools: list = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.name or self.app_id


def build_role_section(identity: SubAgentIdentity, *, task_description: str = "", expected_output: str = "") -> str:
    """组合「角色段 + 子任务段」。

    只追加，不替换宿主 system prompt——宿主里的工具使用规范、记忆规范、输出格式
    必须保留，否则子代理会失去基础约束。
    """
    lines = [_ROLE_PROMPT_HEADER, f"你是「{identity.display_name}」。"]
    if identity.description:
        lines.append(identity.description)
    if identity.capabilities:
        lines.append(f"你的能力标签：{', '.join(identity.capabilities)}")
    if identity.system_prompt:
        lines.append(f"角色设定：{identity.system_prompt.strip()}")

    lines.append("")
    lines.append(_TASK_PROMPT_HEADER)
    if task_description:
        lines.append(task_description.strip())
    if expected_output:
        lines.append(f"期望输出：{expected_output.strip()}")
    lines.append("")
    lines.append("严格遵守上面的工具使用与输出规范；只完成本次子任务，不要扩大范围。")
    return "\n".join(lines)


@inject
@dataclass
class SubAgentIdentityService(BaseService):
    db: SQLAlchemy

    def resolve(
        self,
        agent_id: str,
        *,
        account=None,
        flask_app=None,
        app_config_service=None,
        retrieval_service=None,
    ) -> SubAgentIdentity | None:
        """按 agent_id 解析执行身份；不存在/不可用返回 None。

        传入 account + service 时一并构建该 Agent 的运行时工具；依赖缺失或构建失败
        只降级为「无工具」（子任务回退自检索），不影响角色/模型。
        """
        raw = str(agent_id or "").strip()
        if not raw:
            return None
        try:
            app = (
                self.db.session.query(App)
                .filter(
                    App.id == raw,
                    App.status == "published",
                    App.is_public.is_(True),
                )
                .first()
            )
            if app is None:
                logger.info("子代理身份未命中（不存在/未发布/非公开） agent_id=%s", raw[:8])
                return None
            meta = getattr(app, "normalized_agent_metadata", None) or {}
            if meta.get("enabled") is False:
                logger.info("子代理身份已停用 agent_id=%s", raw[:8])
                return None

            preset_prompt = ""
            config_id = getattr(app, "app_config_id", None)
            if config_id:
                config = self.db.session.query(AppConfig).filter(AppConfig.id == config_id).first()
                if config is not None:
                    preset_prompt = str(getattr(config, "preset_prompt", "") or "")

            return SubAgentIdentity(
                app_id=str(app.id),
                name=str(app.name or ""),
                description=str(app.description or "").replace("\n", " ").strip()[:200],
                system_prompt=preset_prompt.strip()[:2000],
                capabilities=list(meta.get("capabilities") or []),
                model_id=str(meta.get("model_id") or "").strip(),
                model_tier=str(meta.get("model_tier") or "").strip(),
                runtime_tools=self._build_runtime_tools(
                    app=app,
                    account=account,
                    flask_app=flask_app,
                    app_config_service=app_config_service,
                    retrieval_service=retrieval_service,
                ),
            )
        except Exception:
            logger.warning("子代理身份解析失败，回退宿主 agent_id=%s", raw[:8], exc_info=True)
            return None

    def _build_runtime_tools(
        self,
        *,
        app,
        account,
        flask_app,
        app_config_service,
        retrieval_service,
    ) -> list:
        """按 AppConfig 构建子代理工具（复用唯一入口，只放开 tools/知识库/工作流）。

        mcp_bindings / skills / agent_bindings 显式置空：
        - MCP 需要工具快照，离线构建条件更严；
        - skills 需要 app 级 runtime_context；
        - agent_bindings 在调用期会递归创建子 Agent（深度/循环风险）。
        这些留给 P1 逐项放开。
        """
        if account is None or app_config_service is None or retrieval_service is None:
            return []
        try:
            from internal.service.app_runtime_service import AppRuntimeService

            config = app_config_service.get_app_config(app, persist_changes=False)
            if not isinstance(config, dict):
                return []
            truncated = {
                "tools": list(config.get("tools") or []),
                "workflows": list(config.get("workflows") or []),
                "knowledge_base_ids": list(config.get("knowledge_base_ids") or []),
                "mcp_bindings": [],
                "mcp_tool_snapshots": [],
                "skills": [],
                "agent_bindings": [],
            }
            return list(
                AppRuntimeService.build_runtime_tools_for_config(
                    app_config_service=app_config_service,
                    retrieval_service=retrieval_service,
                    skill_service=None,
                    app_service=None,
                    account=account,
                    app_id=app.id,
                    draft_app_config=truncated,
                    flask_app=flask_app,
                    runtime_context={
                        "app_id": str(app.id),
                        "account_id": str(account.id),
                    },
                    governance_gate=None,
                )
                or []
            )
        except Exception:
            logger.warning(
                "子代理工具构建失败，回退子任务自检索 agent=%s",
                str(getattr(app, "id", ""))[:8],
                exc_info=True,
            )
            return []
