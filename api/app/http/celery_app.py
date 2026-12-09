"""独立 Celery 应用（不再依赖 Flask app_context，运行时容器惰性初始化）。

入口（entrypoint.sh）：``celery -A app.http.celery_app:celery_app``

设计要点：
- broker/backend/队列/路由/定时 全部来自 ``config.Config.CELERY``（env 驱动）。
- ``AppContextTask`` 不再包裹 Flask app_context，但首次执行时惰性初始化运行时容器，
  使 ``current_app.config / extensions / injector`` 在 Celery 任务中可用；
  任务内通过 ``db.sync_session`` / ``db.sync_session_factory`` 访问数据库
  （同步引擎 psycopg2，无 Web 框架依赖）。
- ``set_default()`` 使 ``shared_task`` 装饰器绑定到本实例。
"""
import logging

from celery import Celery, Task

logger = logging.getLogger(__name__)


def _register_sandbox_runtime_loader(injector) -> None:
    """注册沙箱运行时加载器（**进程级**；与 API 侧同源，幂等）。

    core 层（`sandbox_runtime_registry`）只读进程内注册表，而注册发生在各执行
    进程的入口：API 进程在 `app.http.app` 的启动初始化里注册。Celery worker
    此前漏注册，导致 `skill_exec` / `code_interpreter` 在定时任务/后台 Agent
    里恒为「未开通」——admin 保存与切换看似成功却始终不生效。
    """
    try:
        from internal.core.agent.sandbox_runtime_registry import (
            register_sandbox_runtime_loader,
        )
        from internal.service.sandbox.sandbox_config_service import SandboxConfigService

        register_sandbox_runtime_loader(injector.get(SandboxConfigService).resolve_runtime)
    except Exception:
        # 注册失败不阻断任务：沙箱将按「未开通」显式报错，日志留痕便于定位
        logger.exception("注册沙箱运行时加载器失败（Celery 侧）")


def _ensure_runtime() -> None:
    """惰性初始化共享运行时容器，避免 Celery 任务访问 current_app 时断流。"""
    from internal.context import current_app, init_runtime

    if current_app.injector is not None:
        return

    from app.http.module import injector
    from config import Config
    from internal.server import Http

    container = Http("app.http.celery_app", conf=Config())
    container.injector = injector
    init_runtime(container)
    # 容器就绪后立即注册沙箱加载器：任务体执行前必须已生效
    _register_sandbox_runtime_loader(injector)


class AppContextTask(Task):
    """任务基类：执行前确保运行时容器可用（保留类名兼容注册引用）。

    生命周期管理：
    - ``__call__``：任务开始前确保运行时容器（current_app/injector）可用。
    - ``after_return``：任务结束后（无论成功/失败/异常）统一 ``db.session.remove()``，
      释放当前 worker 线程的 scoped session 及其 DB 连接。

    为什么必须有 after_return：
      业务代码大量使用线程级 ``scoped_session``（db.session），只读查询后若不
      commit/remove，连接会以「idle in transaction」状态长期占住连接池；worker
      线程常驻复用，一条连接可被一个任务滞留到 pool_recycle(1h)。这是 celery
      容器连接数持续上涨、最终占满连接池并阻塞 DDL 的根因。
    """

    def __call__(self, *args, **kwargs):
        _ensure_runtime()
        return self.run(*args, **kwargs)

    def after_return(self, status, retval, task_id, args, kwargs, einfo):
        """任务收尾：无论成功失败都归还数据库连接（best-effort，绝不抛异常）。"""
        try:
            from internal.extension.database_extension import db

            remove = getattr(db.session, "remove", None)
            if callable(remove):
                remove()
        except Exception:
            logger.warning("AppContextTask.after_return: db.session.remove() 失败", exc_info=True)


def _build_config() -> dict:
    from config import Config

    return Config().CELERY


TASK_MODULES = [
    "internal.task.app_task",
    "internal.task.email_task",
    "internal.task.schedule_tasks",
    "internal.task.admin_agent_tasks",
    "internal.task.consolidation_tasks",
    "internal.task.knowledge_indexing_tasks",
    "internal.task.knowledge_l2_tasks",
    "internal.task.recycle_bin_tasks",
    "internal.task.tool_confirmation_tasks",
    "internal.task.auto_renewal_tasks",
    "internal.task.external_data_source_tasks",
    "internal.task.chunked_upload_tasks",
    "internal.task.render_tasks",
    "internal.task.video_edit_tasks",
    "internal.task.media_fetch_tasks",
    "internal.task.bailian_video_tasks",
    "internal.task.talking_video_tasks",
    "internal.task.routing_log_tasks",
    "internal.task.data_retention_tasks",
    "internal.task.assistant_agent_tasks",
    "internal.task.chat_run_tasks",
    "internal.task.memory_write_tasks",
    "internal.task.effect_tasks",
    "internal.task.work_item_tasks",
    "internal.task.proactive_assessment_tasks",
    "internal.task.proactive_user_model_tasks",
    "internal.task.proactive_email_tasks",
    "internal.task.tool_usage_tasks",
    "internal.task.tool_lifecycle_tasks",
    "internal.task.tool_catalog_tasks",
    "internal.task.subagent_tasks",
    "internal.task.agent_workspace_tasks",
]


celery_app = Celery("llmops", task_cls=AppContextTask, include=TASK_MODULES)
celery_app.conf.update(_build_config())

# 显式导入任务模块，保证 worker/beat 启动即完成任务注册
# （仅靠 include 参数在部分 celery 版本下惰性加载不可靠）
import internal.task.app_task as _task_app  # noqa: F401,E402
import internal.task.email_task as _task_email  # noqa: F401,E402
import internal.task.schedule_tasks as _task_schedule  # noqa: F401,E402
import internal.task.admin_agent_tasks as _task_admin_agent  # noqa: F401,E402
import internal.task.consolidation_tasks as _task_consolidation  # noqa: F401,E402
import internal.task.knowledge_indexing_tasks as _task_knowledge  # noqa: F401,E402
import internal.task.knowledge_l2_tasks as _task_knowledge_l2  # noqa: F401,E402
import internal.task.recycle_bin_tasks as _task_recycle  # noqa: F401,E402
import internal.task.auto_renewal_tasks as _task_auto_renewal  # noqa: F401,E402
import internal.task.external_data_source_tasks as _task_external_ds  # noqa: F401,E402
import internal.task.chunked_upload_tasks as _task_chunked_upload  # noqa: F401,E402
import internal.task.tool_confirmation_tasks as _task_tool_confirmation  # noqa: F401,E402
import internal.task.render_tasks as _task_render  # noqa: F401,E402
import internal.task.video_edit_tasks as _task_video_edit  # noqa: F401,E402
import internal.task.media_fetch_tasks as _task_media_fetch  # noqa: F401,E402
import internal.task.bailian_video_tasks as _task_bailian_video  # noqa: F401,E402
import internal.task.routing_log_tasks as _task_routing_log  # noqa: F401,E402
import internal.task.data_retention_tasks as _task_data_retention  # noqa: F401,E402
import internal.task.assistant_agent_tasks as _task_assistant_agent  # noqa: F401,E402
import internal.task.chat_run_tasks as _task_chat_run  # noqa: F401,E402
import internal.task.effect_tasks as _task_effect  # noqa: F401,E402
import internal.task.work_item_tasks as _task_work_item  # noqa: F401,E402
import internal.task.proactive_assessment_tasks as _task_proactive_assessment  # noqa: F401,E402
import internal.task.proactive_email_tasks as _task_proactive_email  # noqa: F401,E402
import internal.task.tool_usage_tasks as _task_tool_usage  # noqa: F401,E402
import internal.task.tool_lifecycle_tasks as _task_tool_lifecycle  # noqa: F401,E402
import internal.task.tool_catalog_tasks as _task_tool_catalog  # noqa: F401,E402
import internal.task.agent_workspace_tasks as _task_agent_workspace  # noqa: F401,E402

# 补充记忆系统定时任务（每日巩固/权重扫描/技能治理/统计合并），与 Config 内置 4 项合并
from celery.schedules import crontab  # noqa: E402

beat_schedule = dict(getattr(celery_app.conf, "beat_schedule", {}) or {})
beat_schedule.update(
    {
        "skill-curation": {
            "task": "internal.task.consolidation_tasks.run_skill_curation",
            "schedule": crontab(hour=4, minute=0, day_of_week=0),  # 每周日凌晨 4:00
            "args": [],
        },
        "skill-stats-flush": {
            "task": "internal.task.consolidation_tasks.run_skill_stats_flush",
            "schedule": crontab(minute=0),  # 每小时整点执行（基因3）
            "args": [],
        },
        "auto-renewal-scan": {
            "task": "internal.task.auto_renewal_tasks.run_auto_renewal_scan",
            "schedule": crontab(minute=30),  # 每小时 30 分兜底扫描
            "args": [],
        },
        # 工具级调用统计：每日聚合昨天的调用量/成功率/延迟，供排序权重与淘汰判定使用
        "tool-usage-rollup": {
            "task": "internal.task.tool_usage_tasks.rollup_tool_usage",
            "schedule": crontab(hour=1, minute=10),
            "args": [],
        },
        # 工具生命周期淘汰：目录 stale / 实例连续探测失败 / 使用零调用（自带观察期保护）
        "tool-lifecycle-sweep": {
            "task": "internal.task.tool_lifecycle_tasks.sweep_tool_lifecycle",
            "schedule": crontab(hour=4, minute=30),
            "args": [],
        },
        # 外部工具目录：每小时增量同步官方 MCP Registry 元数据（只建索引，不安装）
        "tool-catalog-sync": {
            "task": "internal.task.tool_catalog_tasks.sync_tool_catalog",
            "schedule": crontab(minute=20),
            "args": [],
        },
        # 能力缺口聚合成获取提案 + 观察期转正/回滚
        "tool-acquisition-sweep": {
            "task": "internal.task.tool_catalog_tasks.sweep_tool_acquisitions",
            "schedule": crontab(hour=2, minute=40),
            "args": [],
        },
        "ai-video-job-poll": {
            # 百炼视频生成的**轮询回调**：每次只做秒级状态查询，成功后下载入库并回填消息。
            # 为什么用 beat 而不是在任务里等：旧实现同步轮询会把一个 worker 绑住 25~55 分钟
            # （第三方长等待 = 线程被占死）；异步化后长等待彻底消失。
            "task": "internal.task.bailian_video_tasks.poll_ai_video_jobs",
            "schedule": crontab(minute="*"),  # 每分钟一次
            "args": [],
        },
        # 主动邮件回复轮询：用户直接回复通知邮件，2 分钟内进入小钰继续执行。
        "proactive-email-poll": {
            "task": "internal.task.proactive_email_tasks.poll_proactive_email_replies",
            "schedule": crontab(minute="*/2"),
            "args": [],
        },
        "schedule-stale-run-cleanup": {
            "task": "internal.task.schedule_tasks.cleanup_stale_runs",
            "schedule": crontab(minute="*/15"),  # 每 15 分钟清理僵尸 running 记录
            "args": [],
        },
        # 管理端 Agent run 的僵尸清理（此前无任何回收机制，实测记录永久停在运行中）。
        "admin-agent-stale-run-cleanup": {
            "task": "internal.task.admin_agent_tasks.cleanup_stale_runs",
            "schedule": crontab(minute="*/15"),
            "args": [],
        },
        # 对话 run 的僵尸清理：worker 崩溃/消息丢失时，活动 zset 中的 queued/running
        # 超过 30 分钟会被标记 failed，避免前端永远转圈。
        "chat-run-stale-cleanup": {
            "task": "internal.task.assistant_agent_tasks.cleanup_stale_chat_runs",
            "schedule": crontab(minute="*/10"),
            "args": [],
        },
        # 子代理无进展自愈：120s stalled、30min interrupted（spawn_subagent 是 daemon
        # thread，没有其他访问路径会收口卡死/进程重启后的快照）
        "subagent-stale-cleanup": {
            "task": "internal.task.subagent_tasks.reconcile_subagents",
            "schedule": crontab(minute="*"),
            "args": [],
        },
        "external-data-source-auto-sync": {
            "task": "internal.task.external_data_source_tasks.run_external_data_source_auto_sync",
            "schedule": crontab(hour="*/6", minute=15),  # 每 6 小时 15 分同步一次
            "args": [],
        },
        "chunked-upload-stale-cleanup": {
            "task": "internal.task.chunked_upload_tasks.cleanup_stale_chunk_sessions",
            "schedule": crontab(minute=45),  # 每小时 45 分清理残留分片
            "args": [],
        },
        "tool-confirmation-stale-scan": {
            "task": "internal.task.tool_confirmation_tasks.scan_stale_confirmations",
            "schedule": crontab(minute=20),  # 每小时 20 分取消到期未决的待审批（绝不自动继续）
            "args": [],
        },
        "knowledge-l2-stale-reap": {
            # L2 消息丢失/worker 崩溃兜底：把超时 running 收敛为可重试的 error 终态。
            "task": "internal.task.knowledge_l2_tasks.reap_stale_l2_runs",
            "schedule": crontab(minute="*/10"),
            "args": [],
        },
        "routing-log-retention": {
            "task": "internal.task.routing_log_tasks.cleanup_expired_routing_logs",
            "schedule": crontab(hour=4, minute=30),  # 每日 04:30 清理过期路由日志
            "args": [],
        },
        "agent-thought-retention": {
            "task": "internal.task.data_retention_tasks.cleanup_expired_agent_thoughts",
            "schedule": crontab(hour=4, minute=40),  # 每日 04:40 瘦身/删除过期思考快照
            "args": [],
        },
        "effect-dispatch": {
            "task": "internal.task.effect_tasks.dispatch_effects",
            "schedule": 10.0,  # 每 10 秒执行到期 effect（幂等/保序/退避）
            "args": [],
        },
        "work-item-reconcile": {
            "task": "internal.task.work_item_tasks.reconcile_work_items",
            "schedule": crontab(minute="*/10"),  # 每 10 分钟修正底层记录与工作项状态漂移
            "args": [],
        },
        "work-item-cleanup": {
            "task": "internal.task.work_item_tasks.cleanup_work_items",
            "schedule": crontab(hour=4, minute=50),  # 每日 04:50 清理 30 天前终态工作项
            "args": [],
        },
        # 会员常驻工作区（P1，2026-12-10）：
        # 探活每 2 分钟（提前发现坏机器，别把用户派过去）；空闲休眠每 5 分钟；
        # 沉睡回收每日 04:10。三者都依 admin 的 agent_workspace.enabled 早退。
        "agent-host-refresh": {
            "task": "internal.task.agent_workspace_tasks.refresh_agent_hosts",
            "schedule": crontab(minute="*/2"),
            "args": [],
        },
        "agent-workspace-idle-stop": {
            "task": "internal.task.agent_workspace_tasks.stop_idle_agent_workspaces",
            "schedule": crontab(minute="*/5"),
            "args": [],
        },
        "agent-workspace-dormant-destroy": {
            "task": "internal.task.agent_workspace_tasks.destroy_dormant_agent_workspaces",
            "schedule": crontab(hour=4, minute=10),
            "args": [],
        },
        "user-model-shadow-suggestions": {
            # 每日 09:10：用户模型预测写**影子**动态（delivery_level=0，不投递）。
            # 目的是积累样本 + 审计证据链，准确率验证后再决定是否接入投递。
            "task": "internal.task.proactive_user_model_tasks.generate_user_model_suggestions",
            "schedule": crontab(hour=9, minute=10),
            "args": [],
        },
    }
)
celery_app.conf.beat_schedule = beat_schedule

# 定时任务路由（记忆系统巩固任务走 consolidation 队列）
task_routes = dict(getattr(celery_app.conf, "task_routes", {}) or {})
task_routes.update(
    {
        "internal.task.recycle_bin_tasks.*": {"queue": "consolidation"},
        "internal.task.external_data_source_tasks.*": {"queue": "consolidation"},
        "internal.task.render_tasks.*": {"queue": "render"},
        # 记忆写入独立队列：单条约 50s（三次 LLM），必须与其它任务隔离，
        # 否则会堵死单并发的 llmops-celery（见 memory_write_tasks 模块注释）。
        "internal.task.memory_write_tasks.*": {"queue": "memory"},
    }
)
celery_app.conf.task_routes = task_routes

celery_app.set_default()
