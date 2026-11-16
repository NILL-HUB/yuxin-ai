import logging
import threading
import uuid as _uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from internal.context import current_app
from injector import inject
from redis import Redis

from internal.entity.conversation_entity import InvokeFrom
from internal.entity.schedule_task_entity import ScheduleRunStatus
from internal.exception import FailException, NotFoundException
from internal.lib.task_query_display import build_schedule_execution_query
from internal.model import Account, Conversation, Message, ScheduleTask, ScheduleTaskRun
from internal.service.base_service import BaseService
from internal.service.assistant_agent_resolver import resolve_assistant_agent_app_id
from internal.service.work_item_service import (
    KIND_SCHEDULE_RUN,
    STATE_DONE,
    STATE_FAILED,
    STATE_RUNNING,
    WorkItemService,
)
from pkg.sqlalchemy import SQLAlchemy


logger = logging.getLogger(__name__)

_EXECUTION_LOCK_KEY_PREFIX = "schedule_task_lock:"
# 执行锁 TTL：8 小时。定时 Agent 任务可长跑数小时（复杂编排/多任务组合），
# 锁 TTL 必须覆盖最长任务时长，否则任务未结束锁已过期，下个 tick 会重入。
# Redis 锁仅防「同一任务重入」，不限制并发任务数（并发由每用户上限治理）。
# 超过 8h 的真实长任务由锁续租 watchdog（每 60s 重置 TTL）兜底，见 execute_task。
_EXECUTION_LOCK_TTL_SECONDS = 8 * 60 * 60
_LOCK_RENEW_INTERVAL_SECONDS = 60
# 每用户同时运行中的定时任务上限：10。定时 Agent 任务可能长跑数小时，
# 5 个上限对同时触发多个任务的用户偏紧；10 个已远超正常单人使用强度
# （几乎无人同时跑超过 10 个 Agent 任务），同时防止单用户任务泛滥打满 worker。
_MAX_CONCURRENT_RUNS_PER_ACCOUNT = 10
_MAX_CONSECUTIVE_FAILURES = 5
_SUMMARY_MAX_LENGTH = 2000


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _build_admin_agent_principal(agent) -> "AdminAgentPrincipal | None":
    """按 agent 定义重算执行身份（ADMIN-P4 T3，测试接缝）。

    生产走 injector 解析：定时执行在 worker 进程内，无 HTTP token，
    管理员实时权限点按 `owner_admin_user_id` 重算，再交给
    ``AdminAgentService.get_principal`` 做三重交集。
    """
    from internal.service.admin_agent_service import AdminAgentService
    from internal.service.admin_user_service import AdminUserService

    admin_user_service = current_app.injector.get(AdminUserService)
    admin_permissions = admin_user_service.get_permission_codes_for(
        agent.owner_admin_user_id
    )
    return current_app.injector.get(AdminAgentService).get_principal(
        agent_id=agent.id,
        admin_user_id=agent.owner_admin_user_id,
        admin_permissions=admin_permissions,
    )


def _build_admin_agent_execution():
    """构造管理端 Agent 执行链（ADMIN-P4 T3，测试接缝）。

    与 admin 路由的 `_build_execution_service` 同一套依赖，仅换注入来源。
    """
    from internal.service.admin_agent_board_tools import BoardToolExecutor
    from internal.service.admin_agent_execution_service import (
        AdminAgentExecutionService,
    )
    from internal.service.admin_change_draft_service import AdminChangeDraftService
    from internal.service.audit_log_service import AuditLogService

    return AdminAgentExecutionService(
        board_executor=BoardToolExecutor(),
        draft_service=current_app.injector.get(AdminChangeDraftService),
        audit_log_service=AuditLogService(),
    )


def _build_budget_gate():
    """构造预算闸门（ADMIN-P4 T3 复用 T2，测试接缝）。"""
    from internal.core.admin_agent_budget import AdminAgentBudgetGate

    return AdminAgentBudgetGate()


def _build_admin_agent_chat():
    """构造管理端 Agent 对话链（L2，测试接缝）。

    与 `_build_admin_agent_execution` 的区别：这是带记忆/工具循环的多步骤
    对话链，预算预检与 token 记账都在 `AdminAgentChatService.chat` 内部完成。
    """
    from internal.service.admin_agent_chat_service import AdminAgentChatService

    return current_app.injector.get(AdminAgentChatService)


@inject
@dataclass
class ScheduleExecutionService(BaseService):
    """定时任务执行：以用户身份走完整编排链（与用户直接对话同构）"""

    db: SQLAlchemy
    redis_client: Redis

    def execute_task(
        self, schedule_task: ScheduleTask, *, trigger_source: str = "schedule"
    ) -> ScheduleTaskRun | None:
        """同步执行一次定时任务，返回运行记录。若任务已被其他进程执行中则跳过并返回 None。"""
        # 每用户并发上限：防止单用户创建大量定时任务把 worker 打满。
        # 限制语义是「同一账号同时运行中的任务数」，而非 celery worker 的
        # 全局任务累计计数——后者会误伤其他用户的长任务。
        if not self._account_under_concurrency_limit(schedule_task.account_id):
            logger.warning(
                "账号运行中的定时任务已达上限 %d，跳过本次执行 account_id=%s task_id=%s",
                _MAX_CONCURRENT_RUNS_PER_ACCOUNT,
                schedule_task.account_id,
                schedule_task.id,
            )
            return None

        lock_key = f"{_EXECUTION_LOCK_KEY_PREFIX}{schedule_task.id}"
        # 随机 token 标识持有者：释放时用 Lua 脚本比对 token，防止误删
        # 其他进程/实例的锁（如本进程崩溃后锁被他人接管、旧 finally 又来删）。
        lock_token = str(_uuid.uuid4())
        acquired = self.redis_client.set(
            lock_key, lock_token, nx=True, ex=_EXECUTION_LOCK_TTL_SECONDS
        )
        if not acquired:
            logger.warning("定时任务正在执行中，跳过重入 schedule_task_id=%s", schedule_task.id)
            return None

        renew_stop = threading.Event()

        def _renew_lock() -> None:
            """锁续租 watchdog：任务长跑时周期续期，防止真实长任务（>8h）锁过期被重入。"""
            while not renew_stop.wait(_LOCK_RENEW_INTERVAL_SECONDS):
                try:
                    # 仅当锁仍由本 token 持有时续期（PEXPIRE 幂等，不校验归属也可，
                    # 但保持与释放相同的 token 语义）
                    self.redis_client.expire(lock_key, _EXECUTION_LOCK_TTL_SECONDS)
                except Exception:
                    logger.warning("续租定时任务执行锁失败 key=%s", lock_key, exc_info=True)

        renew_thread = threading.Thread(
            target=_renew_lock,
            daemon=True,
            name=f"schedule-lock-renew-{schedule_task.id}",
        )
        renew_thread.start()

        try:
            run = self._create_run(
                schedule_task,
                trigger_source="manual" if trigger_source == "manual" else "schedule",
            )
            try:
                if (
                    schedule_task.task_type == "admin_agent_chat"
                    and schedule_task.admin_agent_id
                ):
                    answer = self._run_admin_agent_chat(schedule_task, schedule_run=run)
                elif (
                    schedule_task.task_type == "admin_agent_execution"
                    and schedule_task.admin_agent_id
                ):
                    answer = self._run_admin_agent(schedule_task, schedule_run=run)
                elif schedule_task.task_type == "app_execution" and schedule_task.app_id:
                    answer = self._run_bound_app(schedule_task)
                else:
                    answer = self._run_assistant_chat(schedule_task)
                self._finish_run(run, schedule_task, success=True, summary=answer[:_SUMMARY_MAX_LENGTH])
            except Exception as exc:
                logger.exception("定时任务执行失败 schedule_task_id=%s", schedule_task.id)
                self._finish_run(run, schedule_task, success=False, summary="", error=str(exc))
            return run
        finally:
            renew_stop.set()
            renew_thread.join(timeout=5)
            try:
                # _release_lock 是 staticmethod，需要显式传 redis 客户端
                # （历史缺陷：只传了 lock_key/lock_token → TypeError 被 except 吞掉，
                # 锁从未真正释放 → 任务跑一次后被锁占到 TTL 过期，期间所有触发
                # 都被"正在执行中"跳过：1 分钟任务卡死 8 小时，日任务当天不再执行）
                self._release_lock(self.redis_client, lock_key, lock_token)
            except Exception:
                logger.warning("释放定时任务执行锁失败 key=%s", lock_key, exc_info=True)

    @staticmethod
    def _release_lock(redis_client: Redis, lock_key: str, lock_token: str) -> None:
        """按 token 释放 Redis 锁（Lua 脚本原子比对，避免误删他人锁）。"""
        script = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""
        try:
            redis_client.eval(script, 1, lock_key, lock_token)
        except Exception:
            # 部分 Redis 部署禁用 eval 时降级为直接删除（锁本身有过期兜底）
            redis_client.delete(lock_key)

    def _account_under_concurrency_limit(self, account_id: UUID) -> bool:
        """该账号「同时运行中」的定时任务数是否低于上限。

        running 判定附加 6 小时窗口：进程崩溃会留下永不结束的 running 记录，
        若只看 status 会让额度被僵尸占满。started_at 超过 6 小时仍 running 的
        视为崩溃残留，不计入额度（实际执行由 Redis 锁防重入兜底）。
        """
        if _MAX_CONCURRENT_RUNS_PER_ACCOUNT <= 0:
            return True
        try:
            from datetime import timedelta

            window_start = _utcnow_naive() - timedelta(hours=6)
            running_count = (
                self.db.session.query(ScheduleTaskRun.id)
                .filter(
                    ScheduleTaskRun.account_id == account_id,
                    ScheduleTaskRun.status == ScheduleRunStatus.RUNNING.value,
                    ScheduleTaskRun.started_at >= window_start,
                )
                .count()
            )
            return running_count < _MAX_CONCURRENT_RUNS_PER_ACCOUNT
        except Exception:
            logger.warning("检查账号并发额度失败，放行 account_id=%s", account_id, exc_info=True)
            return True

    def _run_admin_agent(
        self, schedule_task: ScheduleTask, *, schedule_run=None
    ) -> str:
        """以管理端 Agent 身份按绑定板块动作周期执行，返回执行结果摘要（ADMIN-P4 T3）。

        流程：查 admin_agent → 重算执行身份（归属 admin_user + 权限重算）→
        预算闸门（复用 T2，超限抛异常 → 运行记录标记失败）→
        ``AdminAgentExecutionService.run`` 按 ``automation_policy`` 自动分流
        （supervised 档产出变更草稿，autonomous 档直接执行），审计 actor_type=agent
        由执行服务内部完成。
        """
        import json

        from internal.model import AdminAgent

        agent = (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.id == schedule_task.admin_agent_id)
            .one_or_none()
        )
        if agent is None:
            raise NotFoundException("管理端 Agent 不存在")
        if not bool(getattr(agent, "enabled", True)):
            raise NotFoundException("管理端 Agent 已停用")

        params = schedule_task.input_params or {}
        board = params.get("board")
        action = params.get("action")
        if not board or not action:
            raise FailException("定时任务缺少 board/action 参数")
        payload = params.get("payload") or {}

        # tokens=0 是正确语义：本分支为单动作执行、不调 LLM，无 token 消耗；
        # 带 LLM 的对话链路（AdminAgentChatService.chat）自行记账 token。
        _build_budget_gate().check_and_record(
            str(agent.id), getattr(agent, "budget_config", None) or {}
        )

        principal = _build_admin_agent_principal(agent)
        if principal is None:
            raise NotFoundException("管理端 Agent 不可用")

        execution = _build_admin_agent_execution()
        from internal.service.admin_agent_run_service import AdminAgentRunService

        run_service = AdminAgentRunService(db=self.db)
        agent_run = run_service.start(
            agent_id=agent.id,
            admin_user_id=principal.admin_user_id,
            trigger="schedule",
            schedule_run_id=getattr(schedule_run, "id", None),
            summary={"board": str(board), "action": str(action)},
        )
        try:
            result = execution.run(principal, board=board, action=action, payload=payload)
        except Exception as exc:
            run_service.finish(
                agent_run,
                status="failed",
                error_code=type(exc).__name__,
                error_message=str(exc),
            )
            raise
        run_service.finish(
            agent_run,
            status=(
                "drafted"
                if str(result.get("outcome") or "") == "drafted"
                else "success"
            ),
            summary={
                "board": str(board),
                "action": str(action),
                "outcome": str(result.get("outcome") or ""),
                "draft_id": str(result.get("draft_id") or ""),
            },
        )
        return json.dumps(result, ensure_ascii=False)

    def _run_admin_agent_chat(
        self, schedule_task: ScheduleTask, *, schedule_run=None
    ) -> str:
        """以管理端 Agent 身份跑一次带记忆的多步骤对话（L2）。

        与 ``_run_admin_agent`` 的区别：走 ``AdminAgentChatService.chat``，
        具备记忆召回 / 记忆写入 / 工具循环，能推进多步骤任务；记忆主体键为
        ``MemoryOwnerKey.for_admin(admin_user_id, agent_id=...)``，与管理员
        自身记忆隔离（每 Agent 一份）。

        **预算预检（executions 计数 + 周期额度）不在本方法做**：``chat``
        内部已调用 ``_budget_gate().check_and_record``。本方法若再调一次，
        executions 会翻倍（与已修复的 token 记账断链同类缺陷），故此处只
        负责身份重算与结果提取，记账唯一入口是 ``chat``。

        **失败必须转异常**：``chat`` 的契约是「所有可预期失败（预算超限
        ``AdminAgentBudgetExceeded``、身份/会话错误、工具循环不收敛、模型
        调用失败等）都以 ``event: error`` 帧结束且不上抛」。本方法若不解析
        error 帧，失败会被静默转成 ``answer=""``，``execute_task`` 随即记为
        ``success=True`` 的空结果，管理员无从得知 Agent 从未真正干活。故出现
        error 帧时抛 ``FailException``，由 ``execute_task`` 记为失败。
        """
        import json

        from internal.model import AdminAgent

        agent = (
            self.db.session.query(AdminAgent)
            .filter(AdminAgent.id == schedule_task.admin_agent_id)
            .one_or_none()
        )
        if agent is None:
            raise NotFoundException("管理端 Agent 不存在")
        if not bool(getattr(agent, "enabled", True)):
            raise NotFoundException("管理端 Agent 已停用")

        principal = _build_admin_agent_principal(agent)
        if principal is None:
            raise NotFoundException("管理端 Agent 不可用")

        service = _build_admin_agent_chat()
        answer = ""
        error_text = ""
        # 传 admin_permissions 用 principal.effective_permissions：它是
        # `compute_effective_permissions(admin_permissions, granted_permissions)`
        # 已算好的三重交集，chat 内部对同一输入再算一次交集是**幂等**的
        # （交集运算满足幂等律 A∩B∩B = A∩B），不会二次收窄权限。
        for frame in service.chat(
            agent_id=agent.id,
            admin_user_id=principal.admin_user_id,
            admin_permissions=list(principal.effective_permissions or []),
            query=schedule_task.prompt or "",
            conversation_id=None,
            trigger="schedule",
            schedule_run_id=getattr(schedule_run, "id", None),
        ):
            if "event: answer" in frame:
                data_part = frame.split("data:", 1)[1] if "data:" in frame else ""
                try:
                    answer = str(json.loads(data_part).get("answer") or "")
                except Exception:
                    continue
            elif "event: error" in frame:
                data_part = frame.split("data:", 1)[1] if "data:" in frame else ""
                try:
                    error_text = str(json.loads(data_part).get("error") or "")
                except Exception:
                    error_text = data_part.strip()
        if error_text:
            raise FailException(error_text)
        return answer

    def _run_bound_app(self, schedule_task: ScheduleTask) -> str:
        """以任务归属用户身份按绑定应用执行，返回最终回答文本。"""
        import json

        from internal.schema.app_schema import DebugChatReq
        from internal.service.app_debug_service import AppDebugService

        # 绑定应用执行时以应用归属账号运行（admin 创建的任务归属 platform，
        # 需切换到应用真正所属账号，避免越权）。
        from internal.model import App

        bound_app = self.db.session.query(App).filter(App.id == schedule_task.app_id).one_or_none()
        if bound_app is None:
            raise NotFoundException("绑定的应用不存在")
        account = self.db.session.query(Account).filter(Account.id == bound_app.account_id).one_or_none()
        if account is None:
            raise NotFoundException("应用归属账号不存在")

        req = DebugChatReq()
        req.query.data = build_schedule_execution_query(schedule_task.prompt)
        req.conversation_id.data = ""
        req.image_urls.data = []

        app_debug_service = current_app.injector.get(AppDebugService)
        answer_parts = []
        for event in app_debug_service.debug_chat(schedule_task.app_id, req, account):
            try:
                if isinstance(event, str):
                    if "event: agent_message" not in event:
                        continue
                    data_part = event.split("data:", 1)[1] if "data:" in event else ""
                    payload = json.loads(data_part)
                    content = payload.get("answer") or payload.get("message") or ""
                    if content:
                        answer_parts.append(str(content))
            except Exception:
                continue
        return "".join(answer_parts) or ""

    def _run_assistant_chat(self, schedule_task: ScheduleTask) -> str:
        """以任务归属用户身份走 AssistantAgentService.chat 完整编排链，返回最终回答。

        执行策略：直接同步迭代 chat 生成器直至自然完成，不设硬超时。
        定时任务可能执行复杂编排跑数小时（甚至多任务组合跨天），
        90 秒硬超时会误杀这类任务，且旧实现的「daemon 线程 + 超时放弃」
        会让主线程放弃后 Agent 仍在后台空转，属于缺陷。长任务由
        schedule_tasks 的「扫描/执行解耦」保证不阻塞每分钟扫描，
        由 Redis 锁保证不重入，由每用户并发上限防止单用户任务泛滥。
        """
        from internal.schema.assistant_agent_schema import AssistantAgentChat
        from internal.service.assistant_agent_service import AssistantAgentService

        account = self.db.session.query(Account).filter(Account.id == schedule_task.account_id).one_or_none()
        if account is None:
            raise NotFoundException("任务归属用户不存在")

        # 定时任务使用独立会话执行，避免污染用户真实会话
        conversation = self._create_schedule_conversation(account, schedule_task)
        original_conversation_id = account.assistant_agent_conversation_id
        try:
            assistant_service = current_app.injector.get(AssistantAgentService)

            # 构造请求对象（非流式场景：直接填充 form 字段）
            req = AssistantAgentChat()
            req.query.data = build_schedule_execution_query(schedule_task.prompt)
            req.conversation_id.data = str(conversation.id)
            req.image_urls.data = []
            req.reasoning_effort.data = ""
            # 执行位置由定时任务写入会话 desktop_device_id；显式 None 防止默认空串清掉绑定
            req.device_id.data = None

            for _event in assistant_service.chat(
                req,
                account,
                invoke_from=InvokeFrom.SCHEDULE.value,
            ):
                pass

            # 从独立会话最新 Message 读取最终答案
            message = (
                self.db.session.query(Message)
                .filter(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc())
                .first()
            )
            return (message.answer if message else "") or ""
        finally:
            # chat 内部 sync_active 会把账号助手会话指针切到定时会话，执行后恢复原指针，避免污染
            try:
                if original_conversation_id is not None:
                    self.update(account, assistant_agent_conversation_id=original_conversation_id)
            except Exception:
                logger.warning("恢复账号助手会话指针失败 account_id=%s", account.id, exc_info=True)

    def _create_schedule_conversation(
        self, account: Account, schedule_task: ScheduleTask
    ) -> Conversation:
        """创建定时任务专用会话（归属用户但独立于其真实会话，invoke_from=schedule 与正常对话区分）。

        同时写入**任务归属**与**触发类型快照**（见 `Conversation` 模型注释）：
        前者让会话列表能按任务聚合，后者让"单次任务不进列表"在任务被物理删除后
        仍可判断。历史会话（本次改造前）两列为 NULL，属孤儿，聚合查询会跳过。
        """
        assistant_agent_id = resolve_assistant_agent_app_id(self.db)
        return self.create(
            Conversation,
            app_id=assistant_agent_id,
            name="定时任务",
            invoke_from=InvokeFrom.SCHEDULE.value,
            schedule_task_id=schedule_task.id,
            schedule_trigger_type=str(schedule_task.trigger_type or ""),
            desktop_device_id=getattr(schedule_task, "desktop_device_id", None) or None,
            created_by=account.id,
        )

    def _create_run(
        self, schedule_task: ScheduleTask, *, trigger_source: str = "schedule"
    ) -> ScheduleTaskRun:
        run = self.create(
            ScheduleTaskRun,
            schedule_task_id=schedule_task.id,
            account_id=schedule_task.account_id,
            owner_type=schedule_task.owner_type or "user",
            admin_agent_id=schedule_task.admin_agent_id,
            trigger_source=trigger_source,
            status=ScheduleRunStatus.RUNNING.value,
        )
        try:
            work_item = WorkItemService(db=self.db, redis_client=self.redis_client).create(
                owner_account_id=schedule_task.account_id,
                kind=KIND_SCHEDULE_RUN,
                ref_id=str(run.id),
                title=str(schedule_task.name or "定时任务")[:255],
                state=STATE_RUNNING,
                summary="定时任务执行中",
                priority="normal",
                assignment={
                    "executor_kind": KIND_SCHEDULE_RUN,
                    "schedule_task_id": str(schedule_task.id),
                    "run_id": str(run.id),
                },
                resume={
                    "kind": KIND_SCHEDULE_RUN,
                    "payload": {"schedule_task_id": str(schedule_task.id)},
                },
                actor_type="system",
                reason="定时任务开始执行",
            )
            self.update(run, work_item_id=work_item.id)
        except Exception:
            logger.warning("创建定时任务工作项失败 run=%s", getattr(run, "id", ""), exc_info=True)
        return run

    def _finish_run(
        self,
        run: ScheduleTaskRun,
        task: ScheduleTask,
        *,
        success: bool,
        summary: str,
        error: str = "",
    ) -> None:
        now = _utcnow_naive()
        self.update(
            run,
            status=ScheduleRunStatus.SUCCESS.value if success else ScheduleRunStatus.FAILED.value,
            finished_at=now,
            result_summary=summary or None,
            error_message=error or None,
        )
        self.update(
            task,
            run_count=task.run_count + 1,
            last_run_at=now,
            last_run_status=ScheduleRunStatus.SUCCESS.value if success else ScheduleRunStatus.FAILED.value,
            last_result=summary or error or "",
        )
        self._sync_work_item(run, success=success, summary=summary, error=error)
        self._push_notification(task, run)
        self._publish_feed(task, run, success=success, summary=summary, error=error)
        if not success and ("离线" in (error or "") or "不在线" in (error or "")):
            self._report_device_offline(task)
        if not success:
            self._maybe_disable_after_consecutive_failures(task)
        self._archive_once_task(task)

    def _sync_work_item(self, run, *, success: bool, summary: str, error: str) -> None:
        work_item_id = getattr(run, "work_item_id", None)
        if not work_item_id:
            return
        target = STATE_DONE if success else STATE_FAILED
        reason = "定时任务完成" if success else f"定时任务失败：{(error or '')[:500]}"
        try:
            WorkItemService(db=self.db, redis_client=self.redis_client).transition(
                work_item_id,
                target,
                reason,
                summary=(summary or error or "")[:4000] or None,
                actor_type="system",
            )
        except Exception:
            logger.warning("同步定时任务工作项失败 run=%s", getattr(run, "id", ""), exc_info=True)

    @staticmethod
    def _clean_feed_result(success: bool, summary: str, error: str) -> tuple[bool, str, str]:
        """动态流结果净化：系统失败/交接段落不算任务产出。

        定时任务在云端执行本机操作时会回答「未选择设备/任务已停止」；这类文本
        既不是用户要的结果，也不该以「已完成」出现在小钰动态里（2026-11-03 走查）。
        """
        from internal.core.agent.failure_policy import strip_system_failure_text

        clean_summary = strip_system_failure_text(summary)
        clean_error = strip_system_failure_text(error)
        if success and (summary or error) and not (clean_summary or clean_error):
            success = False
        return success, clean_summary, clean_error or ("任务未完成" if not success else "")

    def _publish_feed(
        self,
        task: ScheduleTask,
        run: ScheduleTaskRun,
        *,
        success: bool,
        summary: str,
        error: str,
    ) -> None:
        """把任务结果写入统一动态流（N1：只落库，不做推送升级）。"""
        try:
            success, summary, error = self._clean_feed_result(success, summary, error)

            from app.http.app import injector
            from internal.service.proactive_decision_service import (
                ProactiveCandidate,
                ProactiveDecisionService,
            )
            from internal.service.proactive_feed_service import (
                DELIVERY_LEVELS,
                ProactiveFeedService,
            )

            kind = "schedule_result" if success else "task_failed"
            priority = "normal" if success else "high"
            # N2：先过决策内核（档位 + 当日预算 + 风险）。
            # 定时任务结果属于「用户交代的结果」，results_only 档也会放行；
            # 预算耗尽时 decision=action=silent，不再写动态。
            decision = injector.get(ProactiveDecisionService).decide(
                task.account_id,
                ProactiveCandidate(
                    kind=kind,
                    is_result=True,
                    requires_action=False,
                    confidence=1.0,
                    risk="safe",
                    priority=priority,
                ),
            )
            if decision.action == "silent":
                # 影子模式：静默决策也落一行（status=shadow，列表默认过滤），
                # 供 «决策分布» 统计评估档位与误报率。
                injector.get(ProactiveFeedService).publish(
                    account_id=task.account_id,
                    kind=kind,
                    title=f"定时任务「{task.name}」{'已完成' if success else '执行失败'}",
                    summary=(summary or error or "")[:2000],
                    reason=decision.reason,
                    source_type="schedule_task_run",
                    source_id=str(run.id),
                    priority="low",
                    status="shadow",
                    payload={
                        "task_id": str(task.id),
                        "run_id": str(run.id),
                        "decision": decision.action,
                    },
                )
                logger.info("_publish_feed: 决策静默（%s）task=%s", decision.reason, task.id)
                return

            title = f"定时任务「{task.name}」{'已完成' if success else '执行失败'}"
            injector.get(ProactiveFeedService).publish(
                account_id=task.account_id,
                kind=kind,
                title=title,
                summary=(summary or error or "")[:2000],
                reason=(
                    f"你在定时任务里安排了「{task.name}」，"
                    f"本次运行{'成功' if success else '失败'}"
                ),
                source_type="schedule_task_run",
                source_id=str(run.id),
                priority=priority,
                payload={
                    "task_id": str(task.id),
                    "task_name": task.name,
                    "run_id": str(run.id),
                    "decision": decision.action,
                    "delivery_level": DELIVERY_LEVELS.get(decision.action, 1),
                },
            )
        except Exception:
            logger.warning("_publish_feed: 动态写入失败（不影响任务结果）", exc_info=True)

    def _archive_once_task(self, task: ScheduleTask) -> None:
        """单次任务执行完成后自动进入回收站（不再保留在主列表）。

        单次任务语义为「只执行一次」：无论执行成功或失败，本次执行结束后即归档，
        快照包含任务本身与全部运行记录，留存期跟随系统默认（30 天），
        期间用户/admin 可在回收站中恢复查看。
        """
        if (task.trigger_type or "") != "once":
            return
        try:
            from internal.service.recycle_bin_service import RecycleBinService

            deleted_by_type = "admin" if (task.owner_type or "").lower() == "admin" else "user"
            archived = RecycleBinService().delete_resource(
                resource_type="schedule_task",
                resource_id=task.id,
                resource_key=str(task.id),
                resource_name=task.name,
                deleted_by=str(task.account_id) if task.account_id else None,
                deleted_by_type=deleted_by_type,
            )
            if not archived:
                logger.warning("单次任务归档跳过（任务不存在）task_id=%s", task.id)
            else:
                logger.info("单次任务已执行完成并归档到回收站 task_id=%s", task.id)
        except Exception:
            # 归档失败不影响主流程：任务保留在主列表，用户可手动删除
            logger.exception("单次任务归档失败 task_id=%s", task.id)

    def _maybe_disable_after_consecutive_failures(self, task: ScheduleTask) -> None:
        """连续失败 5 次自动停用；连续 3 次时主动提醒一次（N3 首个内部事件）。"""
        recent_runs = (
            self.db.session.query(ScheduleTaskRun)
            .filter(ScheduleTaskRun.schedule_task_id == task.id)
            .order_by(ScheduleTaskRun.started_at.desc())
            .limit(_MAX_CONSECUTIVE_FAILURES)
            .all()
        )
        consecutive = 0
        for run in recent_runs:
            if run.status == ScheduleRunStatus.FAILED.value:
                consecutive += 1
            else:
                break
        if consecutive == 3:
            self._publish_failure_streak(task, consecutive)
        if consecutive >= _MAX_CONSECUTIVE_FAILURES:
            self.update(task, enabled=False, status="paused")
            # 预执行：停用后准备「重新启用」方案，用户确认后由小钰执行
            try:
                from app.http.app import injector
                from internal.service.proactive_action_service import (
                    ProactiveActionService,
                )

                injector.get(ProactiveActionService).prepare_schedule_retry(
                    task.account_id, task.id
                )
            except Exception:
                logger.warning("准备重新启用方案失败（不影响停用）", exc_info=True)

    def _report_device_offline(self, task: ScheduleTask) -> None:
        """任务因设备离线失败时提醒一次（日级幂等，不扫描所有离线设备）。"""
        try:
            from app.http.app import injector
            from internal.service.proactive_event_service import ProactiveEventService

            injector.get(ProactiveEventService).run_source(
                "device_offline",
                account_id=task.account_id,
                device_name="你的设备",
            )
        except Exception:
            logger.warning("_report_device_offline: 写入失败（不影响任务结果）", exc_info=True)

    def _publish_failure_streak(self, task: ScheduleTask, consecutive: int) -> None:
        """连续失败聚合提醒：只在第 3 次触发一次，避免每次失败都刷屏。"""
        try:
            from app.http.app import injector
            from internal.service.proactive_decision_service import (
                ProactiveCandidate,
                ProactiveDecisionService,
            )
            from internal.service.proactive_feed_service import ProactiveFeedService

            decision = injector.get(ProactiveDecisionService).decide(
                task.account_id,
                ProactiveCandidate(
                    kind="task_failed",
                    is_result=True,
                    requires_action=True,
                    confidence=1.0,
                    risk="medium",
                    priority="high",
                ),
            )
            injector.get(ProactiveFeedService).publish(
                account_id=task.account_id,
                kind="task_failed",
                title=f"定时任务「{task.name}」已连续失败 {consecutive} 次",
                summary=(
                    f"最近 {consecutive} 次运行都失败了，"
                    "建议检查任务配置或它依赖的服务。"
                ),
                reason=(
                    f"你安排的「{task.name}」连续 {consecutive} 次未成功，"
                    "可能影响你依赖它的结果"
                ),
                source_type="schedule_task_streak",
                source_id=f"failure-streak:{task.id}:{consecutive}",
                priority="high",
                status="unread" if decision.action != "silent" else "shadow",
                payload={
                    "task_id": str(task.id),
                    "task_name": task.name,
                    "consecutive": consecutive,
                    "decision": decision.action,
                    "delivery_level": 2,
                },
            )
        except Exception:
            logger.warning("_publish_failure_streak: 写入失败（不影响停用逻辑）", exc_info=True)

    def _push_notification(self, task: ScheduleTask, run: ScheduleTaskRun) -> None:
        try:
            from internal.lib.websocket_manager import ws_manager

            payload = {
                "type": "schedule_task",
                "title": f"定时任务「{task.name}」{'执行成功' if run.status == ScheduleRunStatus.SUCCESS.value else '执行失败'}",
                "summary": run.result_summary or run.error_message or "",
                "task_id": str(task.id),
                "run_id": str(run.id),
                "status": run.status,
            }
            ws_manager.emit_notification_to_user(str(task.account_id), payload, event="schedule_task_result")
        except Exception as exc:
            logger.warning("定时任务结果推送失败: %s", exc)

        # 系统推送（个推为主/友盟为辅）：离线手机也能收到任务结果。
        # 未启用/未注册令牌时静默跳过；任何异常都不影响调度主流程。
        try:
            from app.http.module import injector
            from internal.service.push_service import PushGatewayService

            injector.get(PushGatewayService).notify_account(
                task.account_id,
                title=f"定时任务「{task.name}」{'执行成功' if run.status == ScheduleRunStatus.SUCCESS.value else '执行失败'}",
                body=str(run.result_summary or run.error_message or "")[:200],
                # 手机点通知先落到「待你处理」；运行详情入口在会话/任务树内
                click_url="/m/approvals",
                data={"type": "schedule_task", "task_id": str(task.id), "run_id": str(run.id), "status": run.status},
            )
        except Exception as exc:
            logger.warning("定时任务系统推送失败: %s", exc)
