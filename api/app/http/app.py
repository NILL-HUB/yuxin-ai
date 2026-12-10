import logging
import os

from config import Config
from internal.server import Http
from internal.context import init_runtime
from pkg.env_loader import load_project_env
from .module import injector

load_project_env()


def _graceful_disable_invalid_langsmith_tracing() -> None:
    """LangSmith 链路追踪 graceful 降级。"""
    if os.getenv("LANGCHAIN_TRACING_V2", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        return

    api_key = (os.getenv("LANGCHAIN_API_KEY") or "").strip()
    if api_key and not api_key.lower().startswith("your-") and "-here" not in api_key.lower():
        return

    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    logging.warning(
        "LangSmith tracing disabled: LANGCHAIN_API_KEY is empty or placeholder. "
        "Configure a valid API key in .env to enable tracing."
    )


_graceful_disable_invalid_langsmith_tracing()


conf = Config()

# 纯容器（无 Flask 依赖）：承载配置 + db/mail/redis/neo4j/logging 扩展单例
app = Http(
    __name__,
    conf=conf,
)
# 将 injector 挂载到容器，供 service 层获取依赖（上传/索引等链路必需）
app.injector = injector

# 注册全局运行时上下文（替代 Flask current_app）
init_runtime(app)


def _should_sync_skill_catalog_on_startup() -> bool:
    mode = os.getenv("MODE", "api")
    if mode == "celery":
        return False
    # 优先 admin「全局控制配置 → 技能目录同步」开关（global_control_config 表），
    # 读取失败时降级到环境变量 SKILL_CATALOG_SYNC_ENABLED（默认关）。
    try:
        from internal.service.global_control_config_service import (
            GlobalControlConfigService,
        )

        return bool(
            injector.get(GlobalControlConfigService)
            .get_config("skill_catalog_sync")
            .get("enabled", False)
        )
    except Exception:
        return bool(app.config.get("SKILL_CATALOG_SYNC_ENABLED", False))


def _is_truthy_env(env_name: str, default: str = "0") -> bool:
    """把常见布尔型环境变量归一化为 Python bool。"""
    return os.getenv(env_name, default).strip().lower() in {"1", "true", "yes", "on"}


def _should_enable_direct_run_debug() -> bool:
    value = os.getenv("APP_DEBUG")
    if value is None:
        return True
    normalized = value.strip().lower()
    if normalized == "0" and os.getenv("MODE") == "celery":
        return False
    if normalized in {"1", "true", "yes", "on"}:
        return True
    return True


def run_startup_sync_initialization() -> None:
    """启动时的同步初始化（skill/builtin/prompt/RBAC/存储/记忆降级管理等）。

    使用同步 session（db.sync_session_factory），不依赖任何 Web 框架上下文。
    """
    # 启动时同步技能目录（MODE=api 且开启时）
    if _should_sync_skill_catalog_on_startup():
        try:
            from internal.service import SkillService

            synced_count = injector.get(SkillService).ensure_local_catalog_synced()
            logging.info("启动时同步技能目录完成，共同步 %s 个技能包", synced_count)
        except Exception:
            logging.exception("启动时同步技能目录失败")

    # 启动时同步 builtin 工具 YAML→DB 镜像表
    if os.getenv("MODE", "api") != "celery" and _is_truthy_env("BUILTIN_TOOL_SYNC_ENABLED", "1"):
        try:
            from internal.service import BuiltinToolSyncService

            sync_stats = injector.get(BuiltinToolSyncService).sync_yaml_to_db()
            logging.info("启动时同步 builtin 工具元数据完成: %s", sync_stats)
        except Exception:
            logging.exception("启动时同步 builtin 工具元数据失败")

    # 启动时补齐系统预置的 public_ai_feature_config 记录
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.public_ai_feature_service import PublicAIFeatureService

            inserted = injector.get(PublicAIFeatureService).ensure_builtin_features()
            if inserted > 0:
                logging.info("启动时补齐公共 AI 功能配置 %d 条", inserted)
        except Exception:
            logging.exception("启动时补齐公共 AI 功能配置失败")

    # 启动时补齐分身能力包目录（只补缺失 key，不覆盖管理员编辑）
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.persona_capability_service import PersonaCapabilityService

            inserted = injector.get(PersonaCapabilityService).ensure_builtin_capabilities()
            if inserted > 0:
                logging.info("启动时补齐分身能力包 %d 条", inserted)
        except Exception:
            logging.exception("启动时补齐分身能力包失败")

    # 启动时补齐必需的 Agent 池定义（只补缺失，不覆盖管理员编辑）
    # 2026-12-05：DB 的 agent 池曾被重写为 tenant/general/code/translation/knowledge，
    # 丢掉了代码里仍在引用的 `research`（strong_reasoning 的 primary_pool +
    # _live_info_plan 的搜索池），导致搜索请求永久回落 general。
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.sub_pool_seed_service import ensure_required_agent_pools

            inserted = ensure_required_agent_pools()
            if inserted > 0:
                logging.info("启动时补齐 Agent 池定义 %d 条", inserted)
        except Exception:
            logging.exception("启动时补齐 Agent 池定义失败")

    # 启动时补齐搜索垂类 Agent（research 池的执行者；缺失则搜索退回 general）
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.search_agent_seed_service import ensure_search_agent

            if ensure_search_agent():
                logging.info("启动时已创建搜索垂类 Agent")
        except Exception:
            logging.exception("启动时创建搜索垂类 Agent 失败")

    # 启动时补齐并同步编排 Feature Flag 默认元数据
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.orchestration_feature_flag_service import (
                OrchestrationFeatureFlagService,
            )

            injector.get(OrchestrationFeatureFlagService).ensure_defaults()
        except Exception:
            logging.exception("启动时同步编排 Feature Flag 失败")

    # 启动时同步 prompt 模板 YAML→DB
    if os.getenv("MODE", "api") != "celery" and _is_truthy_env("PROMPT_SYNC_ENABLED", "1"):
        try:
            from internal.service.prompt_sync_service import PromptSyncService

            sync_stats = injector.get(PromptSyncService).sync_yaml_to_db()
            logging.info("启动时同步 prompt 模板完成: %s", sync_stats)
        except Exception:
            logging.exception("启动时同步 prompt 模板失败")

    # 启动时同步系统提示词库 YAML→系统知识库
    if os.getenv("MODE", "api") != "celery" and _is_truthy_env("SYSTEM_PROMPT_SYNC_ENABLED", "1"):
        try:
            from internal.service.system_prompt_library_service import SystemPromptLibraryService

            SystemPromptLibraryService().ensure_seed_prompts()
            logging.info("启动时同步系统提示词库完成")
        except Exception:
            logging.exception("启动时同步系统提示词库失败")

    assistant_mcp_bindings = app.config.get("ASSISTANT_MCP_BINDINGS", [])
    if isinstance(assistant_mcp_bindings, list) and assistant_mcp_bindings:
        # 首页助手 MCP 工具在请求执行时按需加载（assistant_agent_service
        # ._build_assistant_runtime_tools）；快照预热需要具体 app_id/config_type，
        # 由 Celery 任务 prewarm_mcp_tool_snapshots 负责。此前启动时调用了
        # 不存在的 AppService.prewarm_assistant_mcp_tool_snapshots()，
        # 每次启动/worker 拉起都会报 AttributeError（断链，2026-11-13 修复）。
        logging.info(
            "首页助手 MCP 绑定已配置 %s 个，运行时按需加载",
            len(assistant_mcp_bindings),
        )

    if os.getenv("MODE", "api") != "celery" and _is_truthy_env("ADMIN_BOOTSTRAP_ENABLED", "1"):
        try:
            from internal.service.admin_rbac_service import AdminRbacService
            from internal.service.admin_user_service import AdminUserService

            rbac_service = AdminRbacService()
            rbac_result = rbac_service.initialize_defaults()
            logging.info("启动时初始化 RBAC 默认角色完成: %s", rbac_result)

            admin_service = AdminUserService()
            admin_result = admin_service.initialize_super_admin_from_env()
            logging.info("启动时初始化超级管理员完成: %s", admin_result)
        except Exception:
            logging.exception("启动时初始化 RBAC/超级管理员失败")

    # 启动时确保存储后端配置存在
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.storage.storage_config_service import StorageConfigService

            injector.get(StorageConfigService).ensure_default_config()
        except Exception:
            logging.exception("启动时初始化存储配置失败")

    # 启动时确保搜索供应商行存在（model_type='web_search'；按次计价，凭证在 KEY 池）
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service import search_provider_service

            # 2026-12-10：搜索端点迁入 API 工具域（api_tool.engine='search'），
            # 同时把 KEY 池归属迁到 `api_tool:<tool_id>`（幂等）。
            search_provider_service.ensure_search_tools()
        except Exception:
            logging.exception("启动时初始化搜索端点失败")

        try:
            from internal.service.api_tool_resource_service import ensure_api_tool_resources

            ensure_api_tool_resources()
        except Exception:
            logging.exception("启动时迁移 API 工具凭证到资源池失败")

        try:
            from internal.service.talking_video_billing_service import (
                ensure_digital_human_resource,
            )

            ensure_digital_human_resource()
        except Exception:
            logging.exception("启动时创建数字人计费资源失败")

    # 启动时确保全局控制配置默认行存在
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            injector.get(GlobalControlConfigService).ensure_default_config()
        except Exception:
            logging.exception("启动时初始化全局控制配置失败")

    # 启动时确保沙箱配置存在（依当前 env 幂等补齐激活后端，保证升级期行为零变化），
    # 并注册沙箱运行时加载器（core 侧经注册表读取，admin 热切换后 TTL 内自动生效）。
    #
    # ⚠️ 这两件事的适用范围不同，切勿整体挪动：
    #   - `ensure_default_config()` 是 DB seed，只在 API 进程跑（Celery 侧靠 env 推断兜底）；
    #   - `register_sandbox_runtime_loader()` 是**进程级注册**，每个会执行沙箱的进程都必须有
    #     （Celery 侧在 `app.http.celery_app._ensure_runtime()` 注册）。
    #     历史断链：注册曾随 seed 一起被限定在非 Celery 分支，Celery worker 从未注册，
    #     导致定时任务/后台 Agent 里沙箱恒「未开通」，admin 保存与切换全部不生效。
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.core.agent.sandbox_runtime_registry import (
                register_sandbox_runtime_loader,
            )
            from internal.service.sandbox.sandbox_config_service import (
                SandboxConfigService,
            )

            sandbox_service = injector.get(SandboxConfigService)
            sandbox_service.ensure_default_config()
            register_sandbox_runtime_loader(sandbox_service.resolve_runtime)
        except Exception:
            logging.exception("启动时初始化沙箱配置失败")

    # 启动期幂等自愈：本地工具集子池（local_device）与成员。
    # 云端按执行位置剔除本机工具依赖该池（2026-11-24 I-010）；若环境跳过迁移
    # 或成员被误删，过滤会静默退化——这里按实体常量补齐，缺什么补什么。
    if os.getenv("MODE", "api") != "celery":
        try:
            from internal.service.tool_sub_pool_service import ToolSubPoolService

            ToolSubPoolService().ensure_local_device_pool()
        except Exception:
            logging.exception("启动时补齐本地工具集子池失败")

    # 初始化记忆系统降级管理器
    try:
        from internal.service.memory.degradation_manager import init_degradation_manager
        from internal.extension.neo4j_extension import get_driver as get_neo4j_driver

        init_degradation_manager(
            neo4j_driver=get_neo4j_driver(),
            db=injector.get(__import__("pkg.sqlalchemy", fromlist=["SQLAlchemy"]).SQLAlchemy),
            redis_client=app.extensions.get("redis"),
            celery_app=None,
            flask_app=None,
        )
        logging.info("记忆系统 DegradationManager 初始化完成")
    except Exception:
        logging.exception("启动时初始化 DegradationManager 失败")


# 模块导入即执行启动初始化（与旧行为一致，容器/ASGI/Celery 共用）
run_startup_sync_initialization()

# Celery 实例（阶段 C 解耦：独立于容器初始化，见 app.http.celery_app）
from app.http.celery_app import celery_app as celery  # noqa: E402

if __name__ == "__main__":
    debug_mode = _should_enable_direct_run_debug()
    logging.warning(
        "app.http.app 已迁移为纯容器（无 Flask），HTTP 服务由 ASGI 入口 "
        "app.http.asgi_app:app（uvicorn）承载。直接运行仅保留调试语义。"
    )
