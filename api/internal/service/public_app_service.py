"""公共应用服务 - 处理应用广场相关逻辑"""
import logging
import math
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from injector import inject
from sqlalchemy import or_, select

from internal.core.tools.builtin_tools.providers import BuiltinProviderManager
from internal.entity.app_entity import AppStatus, AppType
from internal.entity.workflow_entity import WorkflowStatus
from internal.entity.tag_entity import (
    TAG_KEYWORDS_MAPPING,
    get_tag_name,
    sort_tags_by_priority,
)
from internal.lib.helper import utc_now_naive, escape_like_pattern
from internal.task.app_task import sync_public_app_registry
from internal.service.tag_assignment_service import TagAssignmentService
from internal.exception import NotFoundException, ForbiddenException, ValidateErrorException, FailException
from internal.model import (
    App,
    AppConfigVersion,
    Account,
    ApiToolProvider,
    ApiTool,
    Workflow,
    PersonaListing,
)
from internal.schema.public_app_schema import GetPublicAppsWithPageReq
from pkg.paginator import Paginator
from pkg.sqlalchemy import SQLAlchemy
from .base_service import BaseService
from .app_config_service import AppConfigService
from .app_service import AppService
from .credit_service import CreditService
from .language_model_service import LanguageModelService
from .public_agent_registry_service import PublicAgentRegistryService
from internal.lib.asset_url_resolver import refresh_asset_url


_FORK_SUFFIX_PATTERN = re.compile(r"\s*\(副本\)\s*$")


def build_forked_app_name(name: str | None) -> str:
    """生成个人副本名：已带「(副本)」的来源不再重复追加。"""
    base = _FORK_SUFFIX_PATTERN.sub("", str(name or "").strip()) or "应用"
    return f"{base} (副本)"


@inject
@dataclass
class PublicAppService(BaseService):
    """公共应用服务"""
    db: SQLAlchemy
    builtin_provider_manager: BuiltinProviderManager
    credit_service: CreditService | None = None
    app_config_service: AppConfigService | None = None
    language_model_service: LanguageModelService | None = None
    public_agent_registry_service: PublicAgentRegistryService | None = None
    # 发布副本复用 AppService 的既有发布链路（不另写一套"发布"逻辑）。
    # 仅用于 fork 后把个人副本置为可用，见 `fork_public_app`。
    app_service: AppService | None = None

    @classmethod
    def _enqueue_public_app_registry_sync(cls, app_id: UUID) -> None:
        """后台同步公共Agent索引，失败时仅记录日志，不阻塞分享主流程。"""
        try:
            sync_public_app_registry.delay(str(app_id))
        except Exception:
            logging.exception("公共Agent索引同步任务入队失败: app_id=%s", app_id)

    @staticmethod
    def _resolve_public_app_tags(app: App) -> list[str]:
        """优先使用已保存标签；缺失时根据名称和描述自动兜底。"""
        if app.tags:
            return sort_tags_by_priority(list(app.tags))
        return TagAssignmentService.auto_assign_tags(app.name, app.description)

    @staticmethod
    def _normalize_tool_reference(tool: dict) -> dict:
        """兼容工具两种存储格式：raw（provider_id/tool_id）与 display（provider.id/tool.name）。"""
        provider_id = str(
            tool.get("provider_id")
            or tool.get("provider", {}).get("id")
            or ""
        ).strip()
        tool_id = str(
            tool.get("tool_id")
            or tool.get("tool", {}).get("id")
            or tool.get("tool", {}).get("name")
            or ""
        ).strip()
        params = tool.get("params")
        if params is None:
            params = tool.get("tool", {}).get("params", {})
        return {
            **tool,
            "provider_id": provider_id,
            "tool_id": tool_id,
            "params": params or {},
        }

    def _enrich_tools(self, tools: list[dict]) -> list[dict]:
        """填充工具的完整信息（provider 和 tool 的 label、icon 等）"""
        enriched_tools = []

        for tool in tools:
            tool = self._normalize_tool_reference(tool)
            if tool["type"] == "builtin_tool":
                # 获取内置工具提供者
                provider = self.builtin_provider_manager.get_provider(tool.get("provider_id", ""))
                if not provider:
                    continue

                # 获取工具实体
                tool_entity = provider.get_tool_entity(tool.get("tool_id", ""))
                if not tool_entity:
                    continue

                # 组装完整信息
                provider_entity = provider.provider_entity
                enriched_tools.append({
                    "type": "builtin_tool",
                    "provider": {
                        "id": provider_entity.name,
                        "name": provider_entity.name,
                        "label": provider_entity.label,
                        "icon": f"/builtin-tools/{provider_entity.name}/icon",
                        "description": provider_entity.description,
                    },
                    "tool": {
                        "id": tool_entity.name,
                        "name": tool_entity.name,
                        "label": tool_entity.label,
                        "description": tool_entity.description,
                        "params": tool.get("params", {}),
                    }
                })
            elif tool["type"] == "api_tool":
                # 查询 API 工具
                api_tool = self.db.session.query(ApiTool).filter(
                    ApiTool.id == tool.get("tool_id")
                ).one_or_none()

                if not api_tool:
                    continue

                # 查询 API 提供者
                api_provider = self.db.session.query(ApiToolProvider).filter(
                    ApiToolProvider.id == tool.get("provider_id")
                ).one_or_none()

                if not api_provider:
                    continue

                # 组装完整信息
                enriched_tools.append({
                    "type": "api_tool",
                    "provider": {
                        "id": str(api_provider.id),
                        "name": api_provider.name,
                        "label": api_provider.name,
                        "icon": refresh_asset_url(api_provider.icon),
                        "description": api_provider.description,
                    },
                    "tool": {
                        "id": str(api_tool.id),
                        "name": api_tool.name,
                        "label": api_tool.name,
                        "description": api_tool.description,
                        "params": tool.get("params", {}),
                    }
                })

        return enriched_tools

    def _enrich_workflows(self, workflows: list[Any] | None) -> list[dict]:
        """填充工作流完整信息（name/icon/description），保持原始顺序。"""
        if not workflows:
            return []

        workflow_entries: list[dict[str, str]] = []
        workflow_ids: list[str] = []

        for workflow in workflows:
            if workflow is None:
                continue

            workflow_id = ""
            workflow_name = ""
            workflow_icon = ""
            workflow_description = ""

            if isinstance(workflow, dict):
                workflow_id = str(workflow.get("id", "")).strip()
                workflow_name = str(workflow.get("name", "")).strip()
                workflow_icon = str(workflow.get("icon", "")).strip()
                workflow_description = str(workflow.get("description", "")).strip()
            else:
                workflow_id = str(workflow).strip()

            if not workflow_id:
                continue

            workflow_entries.append(
                {
                    "id": workflow_id,
                    "name": workflow_name,
                    "icon": workflow_icon,
                    "description": workflow_description,
                }
            )
            workflow_ids.append(workflow_id)

        if not workflow_entries:
            return []

        # 仅补齐已发布工作流信息，避免暴露非发布工作流详情。
        workflow_records = (
            self.db.session.query(Workflow)
            .filter(
                Workflow.id.in_(workflow_ids),
                Workflow.status == WorkflowStatus.PUBLISHED.value,
            )
            .all()
        )
        workflow_record_map = {str(workflow.id): workflow for workflow in workflow_records}

        enriched_workflows: list[dict] = []
        for workflow_entry in workflow_entries:
            workflow = workflow_record_map.get(workflow_entry["id"])
            if workflow:
                enriched_workflows.append(
                    {
                        "id": str(workflow.id),
                        "name": workflow.name,
                        "icon": refresh_asset_url(workflow.icon),
                        "description": workflow.description,
                    }
                )
                continue

            enriched_workflows.append(workflow_entry)

        return enriched_workflows

    def share_app_to_square(self, app_id: UUID, tags: str, account: Account) -> App:
        """将应用共享到广场"""
        # 1.获取应用并校验权限
        app = self.db.session.query(App).filter(App.id == app_id).one_or_none()
        if not app:
            raise NotFoundException("应用不存在")

        if app.account_id != account.id:
            raise ForbiddenException("无权限操作该应用")

        if getattr(app, "is_system", False):
            raise FailException(f"系统内置应用禁止更改公开状态：{app.name}")

        # 2.校验应用是否已发布
        if app.status != AppStatus.PUBLISHED.value:
            raise ValidateErrorException("只有已发布的应用才能共享到广场")

        # 3.处理标签
        if tags:
            # 如果提供了标签，使用提供的标签
            tag_list = [t.strip() for t in tags.split(',') if t.strip()]
            tag_list = sort_tags_by_priority(tag_list)
        else:
            # 如果没有提供标签，自动分配
            tag_list = TagAssignmentService.auto_assign_tags(
                app.name, app.description,
                credit_service=self.credit_service,
                account_id=account.id,
            )

        # 4.更新应用为公开状态
        self.update(app, **{
            "is_public": True,
            "tags": tag_list,
            "published_at": utc_now_naive(),
        })

        if self.public_agent_registry_service:
            self._enqueue_public_app_registry_sync(app.id)
        logging.info(f"应用已共享到广场: app_id={app_id}, tags={tag_list}")
        return app

    def unshare_app_from_square(self, app_id: UUID, account: Account) -> App:
        """取消应用从广场的共享"""
        # 1.获取应用并校验权限
        app = self.db.session.query(App).filter(App.id == app_id).one_or_none()
        if not app:
            raise NotFoundException("应用不存在")

        if app.account_id != account.id:
            raise ForbiddenException("无权限操作该应用")

        if getattr(app, "is_system", False):
            raise FailException(f"系统内置应用禁止更改公开状态：{app.name}")

        # 2.更新应用为非公开状态
        self.update(app, **{
            "is_public": False,
            "published_at": None,
        })

        if self.public_agent_registry_service:
            self._enqueue_public_app_registry_sync(app.id)
        logging.info(f"应用已从广场取消共享: app_id={app_id}")
        return app

    def share_app_to_square_for_admin(self, app_id: UUID, tags: str) -> App:
        """管理员将应用共享到广场（不校验账号归属，以应用归属账号执行）"""
        account = self._get_app_owner_account(app_id)
        return self.share_app_to_square(app_id, tags, account)

    def unshare_app_from_square_for_admin(self, app_id: UUID) -> App:
        """管理员取消应用从广场的共享（不校验账号归属，以应用归属账号执行）"""
        account = self._get_app_owner_account(app_id)
        return self.unshare_app_from_square(app_id, account)

    def _get_app_owner_account(self, app_id: UUID) -> Account:
        """获取应用归属账号（管理员视角，不校验归属）"""
        app = self.db.session.query(App).filter(App.id == app_id).one_or_none()
        if not app:
            raise NotFoundException("应用不存在")
        account = self.db.session.query(Account).filter(Account.id == app.account_id).one_or_none()
        if not account:
            raise NotFoundException("资源所属账号不存在")
        return account

    def get_public_apps_with_page(
            self,
            req: GetPublicAppsWithPageReq,
            account: Account = None
    ) -> tuple[list[dict[str, Any]], Paginator]:
        """获取公共应用广场列表(支持标签、排序、搜索)"""
        # 1.构建分页器
        paginator = Paginator(db=self.db, req=req)

        # 2.构建筛选条件
        filters = [
            App.is_public == True,
            App.status == AppStatus.PUBLISHED.value,
        ]
        requested_tags = [t.strip() for t in req.tags.data.split(',') if t.strip()] if req.tags.data else []
        # 前端按 tag id 筛选（general/coding…），而存量 App.tags 是历史自由关键词
        # （常见「通用/助手/代码/编程/TDD/调试」）。把请求的 tag 展开成
        # {id, 规范名, 目录关键词...} 再求交集：既能命中规范名，也能命中历史关键词，
        # 且不需要迁移数据（否则一个应用的 5-6 个标签会被压成 1-2 个，信息损失）。
        requested_tag_tokens: set[str] = set()
        for _tag in requested_tags:
            requested_tag_tokens.add(_tag)
            requested_tag_tokens.add(get_tag_name(_tag))
            _info = TAG_KEYWORDS_MAPPING.get(_tag) or {}
            for _kw in _info.get("keywords") or ():
                requested_tag_tokens.add(str(_kw))

        # 搜索词筛选
        if req.search_word.data:
            filters.append(
                or_(
                    App.name.ilike(f"%{escape_like_pattern(req.search_word.data)}%"),
                    App.description.ilike(f"%{escape_like_pattern(req.search_word.data)}%")
                )
            )

        query = (
            self.db.session.query(
                App,
                Account.name.label("creator_name"),
                Account.avatar.label("creator_avatar"),
            )
            .join(Account, Account.id == App.account_id)
            .filter(*filters)
            .order_by(App.published_at.desc(), App.created_at.desc())
        )

        user_rows = query.all()
        if requested_tag_tokens:
            user_rows = [
                row for row in user_rows
                if requested_tag_tokens & set(self._resolve_public_app_tags(row[0]))
            ]

        total_user_apps = len(user_rows)
        end = req.current_page.data * req.page_size.data
        user_rows = user_rows[:end]

        forked_app_ids: set[UUID] = set()

        # 先构建所有应用的ID集合（用于批量查询）
        all_app_ids = [app.id for app, _creator_name, _creator_avatar in user_rows]
        persona_map: dict[str, PersonaListing] = {}
        if all_app_ids:
            persona_map = {
                str(row.app_id): row
                for row in self.db.session.query(PersonaListing)
                .filter(PersonaListing.app_id.in_(all_app_ids))
                .all()
            }

        if account and all_app_ids:
            # 查询用户是否fork过这些应用（包括草稿状态）
            forked_app_ids = {
                row[0]
                for row in self.db.session.query(App.original_app_id).filter(
                    App.account_id == account.id,
                    App.original_app_id.in_(all_app_ids),
                    App.original_app_id.isnot(None),
                ).all()
        }

        # 5.构建用户共享应用数据
        user_app_list = []
        for app, creator_name, creator_avatar in user_rows:
            creator_name = creator_name or "未知用户"
            resolved_tags = self._resolve_public_app_tags(app)

            app_dict = {
                "id": str(app.id),
                "name": app.name,
                "icon": refresh_asset_url(app.icon),
                "description": app.description,
                "tags": resolved_tags,
                "creator_name": creator_name,  # 添加发布者名称
                "creator_avatar": refresh_asset_url(creator_avatar) or "",  # 添加发布者头像
                "published_at": int(app.published_at.timestamp()) if app.published_at else 0,
                "created_at": int(app.created_at.timestamp()),
                "is_forked": False,  # 是否已fork
                "is_persona": False,
                "persona_id": "",
                "price_credits": 0,
                "quality_score": 0,
            }
            persona = persona_map.get(str(app.id))
            if persona is not None:
                app_dict.update(
                    {
                        "is_persona": True,
                        "persona_id": str(persona.id),
                        "price_credits": int(persona.price_credits or 0),
                        "quality_score": round(float(persona.quality_score or 0), 1),
                    }
                )

            # 如果用户已登录，使用批量查询结果设置点赞/收藏/fork状态。
            if account:
                app_dict["is_forked"] = app.id in forked_app_ids

            user_app_list.append(app_dict)

        # 6.手动分页
        total = total_user_apps
        start = (req.current_page.data - 1) * req.page_size.data
        page_end = start + req.page_size.data
        paginated_apps = user_app_list[start:page_end]

        # 7.更新分页器的总数与总页数
        if hasattr(paginator, "total_record"):
            paginator.total_record = total
        if hasattr(paginator, "total_page"):
            paginator.total_page = math.ceil(total / req.page_size.data) if req.page_size.data else 0

        # 兼容旧测试中的 _Paginator(total) 伪对象。
        if hasattr(paginator, "total"):
            paginator.total = total

        return paginated_apps, paginator

    def fork_public_app(self, app_id: str, account: Account) -> App:
        """Fork公共应用到个人空间"""
        # 1.解析应用ID并按用户共享应用处理
        try:
            app_uuid = UUID(app_id)
        except ValueError:
            raise NotFoundException("应用不存在")

        # 2.获取公共应用
        public_app = self.db.session.query(App).filter(
            App.id == app_uuid,
            App.is_public == True,
            App.status == AppStatus.PUBLISHED.value
        ).one_or_none()

        if not public_app:
            raise NotFoundException("公共应用不存在或未公开")

        # 分身仅供调用，不允许 fork 成个人副本（保护创作者资产与计费语义）。
        persona_listing = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.app_id == public_app.id)
            .one_or_none()
        )
        if persona_listing is not None:
            raise FailException("分身仅供调用，不能添加到个人空间")

        # 应用类型是 App 级属性（不在 AppConfigVersion 里）：fork 必须一并复制，
        # 否则 agent 型副本会退化成 chatbot（工具/子代理虽然复制了却不生效），
        # workflow 型副本则根本没有可绑定的工作流（workflow 属平台资产，无法随应用复制）。
        app_type = str(getattr(public_app, "app_type", None) or AppType.CHATBOT.value)
        if app_type == AppType.WORKFLOW.value:
            raise FailException("工作流型应用为平台资产，暂不支持添加到个人空间，请直接使用该应用")

        # 3.获取应用的发布配置
        app_config = public_app.app_config
        if not app_config:
            raise FailException("应用配置不存在,无法Fork")

        # 4.复制应用基础信息
        app_dict = {
            "account_id": account.id,
            "name": build_forked_app_name(public_app.name),
            "icon": refresh_asset_url(public_app.icon),
            "description": public_app.description,
            "status": AppStatus.DRAFT.value,
            "app_type": app_type,
            # agent 型应用的能力画像（主池/能力/模型档位/风险等级等）随副本复制，
            # 否则副本在路由池里退化为通用 chatbot。
            "agent_metadata": dict(getattr(public_app, "agent_metadata", None) or {}),
            "tags": self._resolve_public_app_tags(public_app),
            "original_app_id": public_app.id,  # 记录原始应用ID
        }

        # 5.复制应用配置：与 AppConfigVersion 的可编辑字段对齐（publish 时逐项复校验）
        config_dict = {
            "model_config": app_config.model_config,
            "dialog_round": app_config.dialog_round,
            "preset_prompt": app_config.preset_prompt,
            "tools": [
                self._normalize_tool_reference(tool)
                for tool in (app_config.tools or [])
            ],
            "mcp_bindings": getattr(app_config, "mcp_bindings", []),
            # MCP 工具快照是自包含的工具定义（含参数 schema），必须与绑定一起复制，
            # 否则副本运行时会因缺少快照而看不到 MCP 工具。
            "mcp_tool_snapshots": getattr(app_config, "mcp_tool_snapshots", []),
            "skills": getattr(app_config, "skills", []),
            "agent_bindings": getattr(app_config, "agent_bindings", []),
            "workflows": app_config.workflows,
            # 直接复制 knowledge_base_ids 到草稿配置
            "knowledge_base_ids": getattr(app_config, "knowledge_base_ids", []),
            # 按嵌入维度路由向量存储所需的模型绑定（模型池为平台级，副本可复用）
            "embedding_model_id": getattr(app_config, "embedding_model_id", None),
            "retrieval_config": app_config.retrieval_config,
            "long_term_memory": app_config.long_term_memory,
            "opening_statement": app_config.opening_statement,
            "opening_questions": app_config.opening_questions,
            "speech_to_text": app_config.speech_to_text,
            "text_to_speech": app_config.text_to_speech,
            "suggested_after_answer": app_config.suggested_after_answer,
            "review_config": app_config.review_config,
        }

        # 6.开启数据库自动提交上下文
        with self.db.auto_commit():
            # 7.创建新应用
            new_app = App(**app_dict)
            self.db.session.add(new_app)
            self.db.session.flush()

            # 8.创建草稿配置
            new_draft_config = AppConfigVersion(
                **config_dict,
                app_id=new_app.id,
                version=0,
                config_type="draft",
            )
            self.db.session.add(new_draft_config)
            self.db.session.flush()

            # 9.更新应用的草稿配置ID
            new_app.draft_app_config_id = new_draft_config.id

        # 10.发布个人副本（私有：share_to_square=False）
        #
        # 为什么 fork 必须发布：用户获取应用的唯一入口是「应用商店添加」，而
        # `MyAppService.get_user_app` / `list_my_apps` 都要求 `status=published`
        # （草稿态副本不可对话）。历史上 fork 只建草稿且**没有任何可达的发布入口**
        # ——`POST /apps/<id>/publish` 是唯一调用方，而该路径对用户 JWT 被
        # `_USER_API_BLOCKED_WRITE_PREFIXES`（"/apps"）封禁、对管理员 JWT 被
        # `_resolve_account`（"管理员账号不可访问用户端接口"）拒绝，用户端也没有
        # 发布按钮 ⇒ 添加成功却进不了「我的应用」、无法对话（2026-10-12 实测）。
        # 个人副本是**使用物**而非管理物，复制即用才符合商店「添加成功」的语义。
        #
        # 走 `publish_draft_app_config` 而非自建发布逻辑：它同时生成运行时
        # `app_config`、发布历史版本并同步公共索引（is_public=False 时索引侧
        # `sync_public_app` 会移除，不会把私有副本泄漏到广场）。
        if self.app_service is not None:
            self.app_service.publish_draft_app_config(
                new_app.id, account, share_to_square=False
            )
        else:
            # 无 AppService（直接构造服务的测试场景）时如实告警：副本停留在草稿，
            # 不可用。生产由 injector 注入，不会走到这里。
            logging.warning(
                "fork 未发布个人副本（缺少 AppService 依赖）: new_app_id=%s", new_app.id
            )

        logging.info(f"应用已Fork: original_app_id={app_id}, new_app_id={new_app.id}, account_id={account.id}")
        return new_app

    def get_public_app_detail(self, app_id: str, account: Account = None) -> dict[str, Any]:
        """获取公共应用详情（包括配置信息）"""
        # 1.查询用户共享应用
        try:
            app_uuid = UUID(app_id)
        except ValueError:
            raise NotFoundException("应用不存在")

        # 2.获取公共应用
        app = self.db.session.query(App).filter(
            App.id == app_uuid,
            App.is_public == True,
            App.status == AppStatus.PUBLISHED.value
        ).one_or_none()

        if not app:
            raise NotFoundException("公共应用不存在或未公开")

        # 3.获取发布者信息
        creator = self.db.session.query(Account).filter(Account.id == app.account_id).one_or_none()
        creator_name = creator.name if creator else "未知用户"
        creator_avatar = getattr(creator, "avatar", "") if creator else ""

        # 4.构建应用详情
        app_detail = {
            "id": str(app.id),
            "name": app.name,
            "icon": refresh_asset_url(app.icon),
            "description": app.description,
            "tags": self._resolve_public_app_tags(app),
            "status": app.status,
            "is_public": app.is_public,
            "creator_name": creator_name,
            "creator_avatar": creator_avatar,
            "published_at": int(app.published_at.timestamp()) if app.published_at else 0,
            "created_at": int(app.created_at.timestamp()),
            "is_forked": False,  # 是否已fork
            "is_persona": False,
            "persona_id": "",
            "price_credits": 0,
            "quality_score": 0,
        }
        persona = (
            self.db.session.query(PersonaListing)
            .filter(PersonaListing.app_id == app.id)
            .one_or_none()
        )
        if persona is not None:
            app_detail.update(
                {
                    "is_persona": True,
                    "persona_id": str(persona.id),
                    "price_credits": int(persona.price_credits or 0),
                    "quality_score": round(float(persona.quality_score or 0), 1),
                }
            )

        # 5.如果用户已登录，查询用户的 fork 状态
        if account:
            # 查询用户是否fork过该应用（包括草稿状态）
            is_forked = self.db.session.query(App).filter(
                App.account_id == account.id,
                App.original_app_id == app.id,
                App.original_app_id.isnot(None),
            ).first() is not None

            app_detail["is_forked"] = is_forked

        # 6.获取应用配置信息
        app_config = app.app_config
        if app_config:
            agent_bindings = []
            if self.app_config_service is not None:
                agent_bindings, _ = self.app_config_service.process_and_validate_agent_bindings(
                    getattr(app_config, "agent_bindings", []),
                    current_account_id=None,
                    current_app_id=app.id,
                )
            else:
                agent_bindings = [
                    {
                        "app_id": str(binding.get("app_id", "")).strip(),
                        "invoke_mode": str(binding.get("invoke_mode", "tool")).strip().lower() or "tool",
                    }
                    for binding in getattr(app_config, "agent_bindings", [])
                    if isinstance(binding, dict) and str(binding.get("app_id", "")).strip()
                ]

            app_detail["draft_app_config"] = {
                "model_config": app_config.model_config,
                "capabilities": (
                    self.language_model_service.describe_runtime_capabilities(
                        app_config.model_config,
                        entrypoint=LanguageModelService.ENTRYPOINT_PUBLIC_A2A,
                        allow_image_input=False,
                    )
                    if self.language_model_service is not None
                    else {}
                ),
                "dialog_round": app_config.dialog_round,
                "preset_prompt": app_config.preset_prompt,
                "tools": self._enrich_tools(app_config.tools),  # 填充完整的 tool 信息
                "mcp_bindings": getattr(app_config, "mcp_bindings", []),
                "workflows": self._enrich_workflows(app_config.workflows),
                "knowledge_base_ids": [],  # 公共应用不暴露知识库详情
                "retrieval_config": app_config.retrieval_config,
                "long_term_memory": app_config.long_term_memory,
                "opening_statement": app_config.opening_statement,
                "opening_questions": app_config.opening_questions,
                "speech_to_text": app_config.speech_to_text,
                "text_to_speech": app_config.text_to_speech,
                "suggested_after_answer": app_config.suggested_after_answer,
                "review_config": app_config.review_config,
            }

        return app_detail
