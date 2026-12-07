"""对话任务运行态与事件日志（单一权威）。

背景
----
交互式对话此前直接由 HTTP SSE 生成器执行：客户端断开 → ``GeneratorExit`` →
服务端主动取消 Agent，导致手机切后台/锁屏就丢任务。这不是产品应有的语义。

本服务把「运行态」和「事件」从 HTTP 连接里抽出来：

- 提交时建 run（queued）；
- Celery worker 消费 ``AssistantAgentService.chat`` 生成器，把每一帧写入
  Redis 事件日志，终态写回 run 状态；
- HTTP SSE 只是订阅者：断开只取消订阅，不影响 worker；
- 客户端可用 ``after`` 游标重连并回放事件；显式 stop 才取消。

Redis 结构（均带 TTL，避免无界增长）
------------------------------------
- ``assistant:chat:run:<run_id>:status``  JSON 运行态
- ``assistant:chat:run:<run_id>:events``  list，元素为原始 SSE 帧
- ``assistant:chat:run:<run_id>:lock``    执行锁（防 Celery 重复消费）
- ``assistant:chat:runs:active``          zset，run_id → 创建时间（僵尸清理）

``events`` 使用 list 而非 Stream 是为了与现有 Redis 客户端/测试替身保持最小依赖；
不裁剪活动 run 的事件，终态后靠 TTL 回收。``after`` 是「已消费的帧数」，与
``LRANGE`` 索引一致；重连时从该下标继续。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generator, Optional
from uuid import UUID, uuid4

from injector import inject
from redis import Redis

logger = logging.getLogger(__name__)

RUN_KEY_PREFIX = "assistant:chat:run:"
STATUS_SUFFIX = ":status"
EVENTS_SUFFIX = ":events"
LOCK_SUFFIX = ":lock"
ACTIVE_RUNS_KEY = "assistant:chat:runs:active"

DEFAULT_TTL_SECONDS = 24 * 60 * 60
DEFAULT_LOCK_SECONDS = 6 * 60 * 60
DEFAULT_MAX_IDLE_SECONDS = 6 * 60 * 60
DEFAULT_STALE_SECONDS = 30 * 60
# queued 状态的收口阈值（比 running 短得多）：Celery 正常投递是秒级，queued 超过
# 5 分钟基本意味着「消息丢失 / Redis 写入被拒（MISCONF）/ worker 未消费」。
# 实测 2026-11-21：Redis BGSAVE 失败导致所有写命令被禁，任务 status 停在 queued，
# 用 30 分钟阈值让用户干等 45 分钟仍无任何提示。
QUEUED_STALE_SECONDS = 5 * 60
POLL_INTERVAL_SECONDS = 0.2

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _decode(value) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return str(value)


def _abort_active_tools(status: dict) -> None:
    """用户停止/强制收口：立即唤醒该消息名下运行中的工具（不再等下一轮检查）。"""
    try:
        from internal.core.agent.tool_runtime import abort_tools_for_message

        count = abort_tools_for_message(str(status.get("message_id") or ""))
        if count:
            logger.info(
                "已向 %s 个运行中工具发送停止事件 message=%s run=%s",
                count,
                status.get("message_id"),
                status.get("run_id"),
            )
    except Exception:  # noqa: BLE001 - 停止信号失败不阻断 run 状态收口
        logger.debug("推送工具停止事件失败 run=%s", status.get("run_id"), exc_info=True)


@inject
@dataclass
class ChatRunService:
    """对话 run 的创建、事件追加、订阅与清理。"""

    redis_client: Redis

    # ------------------------------------------------------------------
    # key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _base(run_id: str) -> str:
        return f"{RUN_KEY_PREFIX}{run_id}"

    @classmethod
    def _status_key(cls, run_id: str) -> str:
        return f"{cls._base(run_id)}{STATUS_SUFFIX}"

    @classmethod
    def _events_key(cls, run_id: str) -> str:
        return f"{cls._base(run_id)}{EVENTS_SUFFIX}"

    @classmethod
    def _lock_key(cls, run_id: str) -> str:
        return f"{cls._base(run_id)}{LOCK_SUFFIX}"

    @classmethod
    def _frame_count_key(cls, run_id: str) -> str:
        return f"{cls._base(run_id)}:frame_count"

    def _save(self, status: dict) -> dict:
        status["updated_at"] = _now_iso()
        self.redis_client.setex(
            self._status_key(status["run_id"]),
            DEFAULT_TTL_SECONDS,
            json.dumps(status, ensure_ascii=False),
        )
        return status

    @staticmethod
    def _observe_privacy_invitation(status: dict, run_id: str) -> None:
        """回答若在邀请用户提供机密信息，记一条可 grep 的结构化警告。

        **只观测，不改写**：回答是用户可见内容，静默替换会篡改表达，也可能把
        正常的劝告改坏。判定逻辑见 ``internal.security.privacy_invitation_detector``
        （含反向表述剔除）。任何异常都不得影响 finish 主流程。
        """
        try:
            from internal.security.privacy_invitation_detector import (
                PRIVACY_INVITATION_LOG_TAG,
                detect_privacy_invitation,
            )

            answer = str(status.get("answer_preview") or "")
            if detect_privacy_invitation(answer):
                logger.warning(
                    "%s run_id=%s account_id=%s conversation_id=%s excerpt=%r",
                    PRIVACY_INVITATION_LOG_TAG,
                    run_id,
                    str(status.get("account_id") or ""),
                    str(status.get("conversation_id") or ""),
                    answer[-200:].replace("\n", " "),
                )
        except Exception:
            logger.debug("隐私话术检测失败 run_id=%s", run_id, exc_info=True)

    def _publish_running_tasks_signal(self, status: Optional[dict], reason: str) -> None:
        """任务状态变化时通知前端立即刷新（轮询改为低频兜底的唤醒源）。

        失败静默：Redis/Socket 抖动不得影响状态机主流程。前端收到后只做一次
        ``running-tasks`` 拉取，未订阅时无副作用。
        """
        if not status:
            return
        try:
            from internal.service.realtime_signal_service import (
                SIGNAL_RUNNING_TASKS,
                publish_realtime_signal,
            )

            publish_realtime_signal(
                status.get("account_id"),
                SIGNAL_RUNNING_TASKS,
                {
                    "reason": reason,
                    "run_id": status.get("run_id", ""),
                    "conversation_id": status.get("conversation_id", ""),
                    "status": status.get("status", ""),
                },
            )
        except Exception:  # noqa: BLE001
            logger.debug(
                "推送任务信号失败 run=%s reason=%s",
                (status or {}).get("run_id"),
                reason,
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # create / read
    # ------------------------------------------------------------------

    def create(
        self,
        account_id: UUID | str,
        *,
        entry_kind: str = "assistant_agent",
    ) -> dict:
        run_id = str(uuid4())
        now = _now_iso()
        status = {
            "run_id": run_id,
            "account_id": str(account_id),
            "entry_kind": str(entry_kind or "assistant_agent"),
            "status": "queued",
            "conversation_id": "",
            "message_id": "",
            "error": "",
            "answer_preview": "",
            "created_at": now,
            "updated_at": now,
            "started_at": "",
            "finished_at": "",
            "cancel_requested": False,
        }
        self._save(status)
        try:
            self.redis_client.zadd(ACTIVE_RUNS_KEY, {run_id: time.time()})
        except Exception:
            logger.warning("记录活动 run 失败（不影响执行）: %s", run_id, exc_info=True)
        # 任务一出现就通知前端（任务胶囊/任务坞/移动端立刻可见，不必等轮询周期）
        self._publish_running_tasks_signal(status, "created")
        return status

    def get(self, run_id: str) -> Optional[dict]:
        try:
            raw = self.redis_client.get(self._status_key(run_id))
        except Exception:
            logger.warning("读取 run 状态失败: %s", run_id, exc_info=True)
            return None
        if not raw:
            return None
        try:
            status = json.loads(_decode(raw))
        except Exception:
            logger.warning("解析 run 状态失败: %s", run_id, exc_info=True)
            return None
        if not isinstance(status, dict):
            return None
        # 帧计数单独 key（INCR 原子），读取时合并，避免每帧读改写 status。
        try:
            status["frame_count"] = int(
                _decode(self.redis_client.get(self._frame_count_key(run_id)) or 0)
            )
        except Exception:
            status["frame_count"] = 0
        return status

    def get_active_for_conversation(self, conversation_id: str) -> Optional[dict]:
        """返回该会话当前非终态 run（外部 run 接管/队列执行中状态的数据源）。"""
        conversation_id = str(conversation_id or "").strip()
        if not conversation_id:
            return None
        try:
            run_ids = self.redis_client.zrange(ACTIVE_RUNS_KEY, 0, -1) or []
        except Exception:
            logger.warning("读取活动 run 集合失败（按无活跃处理）", exc_info=True)
            return None
        for raw in run_ids:
            run_id = _decode(raw)
            status = self.get(run_id)
            if status is None:
                continue
            if str(status.get("status") or "") in TERMINAL_STATUSES:
                continue
            if str(status.get("conversation_id") or "") != conversation_id:
                continue
            return status
        return None

    def get_active_for_message(self, message_id: str) -> Optional[dict]:
        """按 message_id 找该消息当前非终态 run（旧 message 级停止接口用）。

        为什么需要：旧停止接口（``/assistant-agent/chat/<task_id>/stop``）只设
        message 级停止标记，run 任务按 ``is_cancel_requested(run_id)`` 收口——
        两者不通时用户点停止、run 仍在跑（实测：组件「停止生成」后 9s 仍 running、
        cancel_requested=False）。
        """
        target = str(message_id or "").strip()
        if not target:
            return None
        try:
            run_ids = self.redis_client.zrange(ACTIVE_RUNS_KEY, 0, -1) or []
        except Exception:
            logger.warning("读取活动 run 集合失败（按无活跃处理）", exc_info=True)
            return None
        for raw in run_ids:
            run_id = _decode(raw)
            status = self.get(run_id)
            if status is None:
                continue
            if str(status.get("status") or "") in TERMINAL_STATUSES:
                continue
            if str(status.get("message_id") or "") == target:
                return status
        return None

    def set_dispatch_info(self, run_id: str, **fields) -> Optional[dict]:
        """记录派发来源（队列项 id / 触发来源），供审计与重复派发排查。

        ## 这些字段怎么被"读"（2026-12-05 审计澄清）

        `dispatch_source` / `queue_item_id` **没有业务逻辑显式读取**——它们的
        消费途径是**随整个 status 一起返回**：

        | 读取方 | 用途 |
        |---|---|
        | `GET /admin/chat-runs/<run_id>`（`admin_routes_1`） | 管理端排障：看这次 run 是谁触发的 |
        | `GET /assistant-agent/chat/runs/<run_id>` | 前端/移动端轮询（不展示该字段，但接口返回完整 status） |
        | `GET /assistant-agent/conversations/<id>/queue` | 队列视图读 `queue_item_id` 关联活跃项 |

        取值含义（`dispatch_source`）：
        `api`（主入口 SSO）/ `my_app`（我的应用）/ `web_app`（公开应用）/
        `admin_debug`（管理端调试）/ `queue`（会话队列自动派发）。

        ⚠️ 审计提示：静态扫描「零读取」会把这类**诊断字段**误判为死字段。
        判断死代码时先确认「是否随响应体整体返回」，而不是只看有没有
        `status["dispatch_source"]` 这类显式下标访问。
        """
        status = self.get(run_id)
        if status is None:
            return None
        for key, value in fields.items():
            if value is not None:
                status[str(key)] = value
        return self._save(status)

    def get_for_account(self, run_id: str, account_id) -> Optional[dict]:
        status = self.get(run_id)
        if status is None:
            return None
        if str(status.get("account_id") or "") != str(account_id):
            return None
        return status

    def set_request(
        self,
        run_id: str,
        *,
        query: str = "",
        conversation_id: str = "",
        image_urls: list[str] | None = None,
        audio_urls: list[str] | None = None,
        video_urls: list[str] | None = None,
        file_urls: list[str] | None = None,
        device_id: str | None = None,
    ) -> Optional[dict]:
        """记录本轮请求：失败后「从断点继续」需要原始目标、会话定位**与附件**。

        ## 为什么附件也要存（2026-12-05 审计）

        resume 路由此前重建 payload 时写死 `image_urls: []`、`device_id: None`，
        且完全没有 audio/video/file_urls —— 因为**没有地方能读回来**：
        本方法只存了 query + conversation_id。

        后果：带图/带文档的任务失败后点「继续执行」，**原附件全部丢失**，
        Agent 在「没有素材」的状态下重跑，往往直接失败或答非所问。

        存的是**引用**（对象存储 key / `local://` 路径），不是字节；
        体积可控（≤5 条 × 短字符串），且续跑时按原样重新解析即可
        （`prepare_attachment_context` 幂等）。
        """
        status = self.get(run_id)
        if status is None:
            return None
        if query:
            status["query"] = str(query)[:4000]
        if conversation_id:
            status["conversation_id"] = str(conversation_id)
        # 附件与设备绑定：只在调用方显式传了（非 None）时写入，
        # 避免二次调用把已有值清空。
        attachments = {
            "image_urls": image_urls,
            "audio_urls": audio_urls,
            "video_urls": video_urls,
            "file_urls": file_urls,
        }
        for key, value in attachments.items():
            if value is not None:
                status[key] = [str(item) for item in value if str(item or "").strip()]
        if device_id is not None:
            status["device_id"] = str(device_id)
        return self._save(status)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def claim(self, run_id: str) -> bool:
        """抢占执行锁；已终态或已被其他 worker 抢占时返回 False。"""
        status = self.get(run_id)
        if status is None or str(status.get("status") or "") in TERMINAL_STATUSES:
            return False
        try:
            claimed = self.redis_client.set(
                self._lock_key(run_id), "1", nx=True, ex=DEFAULT_LOCK_SECONDS
            )
        except Exception:
            logger.warning("抢占 run 执行锁失败: %s", run_id, exc_info=True)
            return False
        return bool(claimed)

    def mark_running(
        self,
        run_id: str,
        *,
        conversation_id: str = "",
        message_id: str = "",
    ) -> Optional[dict]:
        status = self.get(run_id)
        if status is None:
            return None
        status["status"] = "running"
        if conversation_id:
            status["conversation_id"] = str(conversation_id)
        if message_id:
            status["message_id"] = str(message_id)
        if not status.get("started_at"):
            status["started_at"] = _now_iso()
        saved = self._save(status)
        self._publish_running_tasks_signal(saved, "started")
        return saved

    def touch(self, run_id: str) -> None:
        """刷新运行态 updated_at（长任务心跳，供僵尸清理判断）。"""
        status = self.get(run_id)
        if status is None:
            return
        if str(status.get("status") or "") in TERMINAL_STATUSES:
            return
        self._save(status)

    def update_progress(
        self,
        run_id: str,
        *,
        conversation_id: str = "",
        message_id: str = "",
        answer_preview: str = "",
        stalled: bool | None = None,
    ) -> Optional[dict]:
        status = self.get(run_id)
        if status is None:
            return None
        previous_conversation_id = str(status.get("conversation_id") or "")
        if conversation_id:
            status["conversation_id"] = str(conversation_id)
        if message_id:
            status["message_id"] = str(message_id)
        if answer_preview:
            status["answer_preview"] = answer_preview[-2000:]
        if stalled is not None:
            # 只做「无进展提醒」，不改变 run 状态、不终止执行（对齐 ZCode stall）。
            status["stalled"] = bool(stalled)
        saved = self._save(status)
        # 会话 id 首次回填是关键节点：前端此前拿到的任务卡没有 conversation_id，
        # 点不进会话；推送一次让它立刻可跳转（实测用户等待 10s 才可见）。
        if conversation_id and str(conversation_id) != previous_conversation_id:
            self._publish_running_tasks_signal(saved, "conversation_linked")
        return saved

    def finish(
        self,
        run_id: str,
        status_code: str,
        *,
        error: str = "",
        conversation_id: str = "",
        message_id: str = "",
        failure_kind: str = "",
        retryable: bool | None = None,
        resume_token: dict | None = None,
    ) -> Optional[dict]:
        status = self.get(run_id)
        if status is None:
            return None
        # 强制收口（用户强制停止 / 运行超时看门狗）后，worker 迟到的 finish
        # 不得把终态改回 completed/failed 或覆盖错误文案。
        if status.get("force_closed") and str(status.get("status") or "") in TERMINAL_STATUSES:
            return status
        status["status"] = status_code
        status["error"] = str(error or "")[:1000]
        if failure_kind:
            status["failure_kind"] = str(failure_kind)
        if retryable is not None:
            status["retryable"] = bool(retryable)
        if resume_token:
            status["resume_token"] = dict(resume_token)
        status["finished_at"] = _now_iso()
        if conversation_id:
            status["conversation_id"] = str(conversation_id)
        if message_id:
            status["message_id"] = str(message_id)
        # 隐私话术可观测（**只记日志，不改写回答**）：证件号/银行卡/密码类信息的
        # 「邀请用户发给我」句式，提示词已写到极细但 2026-12-08 实测 3/3 仍复现。
        # 记一条可 grep 的结构化警告，让「提示词改动到底有没有效果」能被度量；
        # 数据安全不依赖它——写入侧 text_redaction 会无条件抹掉这些号码。
        self._observe_privacy_invitation(status, run_id)
        saved = self._save(status)
        try:
            self.redis_client.zrem(ACTIVE_RUNS_KEY, run_id)
        except Exception:
            logger.warning("移除活动 run 失败: %s", run_id, exc_info=True)
        # 释放账号级并发名额：finish 是**所有终态的单一收口点**
        # （正常完成/失败/取消/超时/看门狗强制收口都走这里），
        # 因此名额释放挂在这里，不需要在每个调用方各写一遍。
        try:
            from internal.service.chat_concurrency_service import release_slot

            release_slot(str(status.get("account_id") or ""), run_id)
        except Exception:
            logger.debug("释放并发名额失败（TTL 兜底回收）: %s", run_id, exc_info=True)
        try:
            self.redis_client.expire(self._events_key(run_id), DEFAULT_TTL_SECONDS)
        except Exception:
            pass
        self._publish_running_tasks_signal(saved, "finished")
        return saved

    def force_finish(
        self,
        run_id: str,
        status_code: str = "cancelled",
        *,
        error: str = "",
        failure_kind: str = "",
        retryable: bool | None = None,
    ) -> Optional[dict]:
        """强制把 run 收口到终态（用户强制停止 / 运行超时看门狗）。

        只负责让状态机与 UI 不再卡在 running；执行线程由 CancelToken/停止标记
        尽力收口。worker 后续 finish 会被 ``force_closed`` 守卫忽略。
        """
        status = self.get(run_id)
        if status is None:
            return None
        status["force_closed"] = True
        status["cancel_requested"] = True
        status["status"] = status_code
        status["error"] = str(error or "")[:1000]
        if failure_kind:
            status["failure_kind"] = str(failure_kind)
        if retryable is not None:
            status["retryable"] = bool(retryable)
        status["finished_at"] = _now_iso()
        saved = self._save(status)
        try:
            self.redis_client.zrem(ACTIVE_RUNS_KEY, run_id)
        except Exception:
            logger.warning("移除活动 run 失败: %s", run_id, exc_info=True)
        try:
            self.redis_client.expire(self._events_key(run_id), DEFAULT_TTL_SECONDS)
        except Exception:
            pass
        self._publish_running_tasks_signal(saved, "force_finished")
        _abort_active_tools(saved)
        # 执行线程可能已卡死、不会再走 finish 分支：这里直接把 message 终态与
        # 残留 running 进度落库，避免前端工具卡永远停在「运行中」。
        try:
            from internal.service.message_finalize_service import (
                finalize_interrupted_message,
                message_status_for_failure,
            )

            finalize_interrupted_message(
                message_id=status.get("message_id"),
                status_code=message_status_for_failure(status_code, failure_kind),
                error=error,
            )
        except Exception:  # noqa: BLE001 - 收尾失败不影响 run 终态
            logger.warning(
                "强制收口后同步 message 终态失败 run=%s", run_id, exc_info=True
            )
        # 用户停止/强制收口时级联子代理：父 run 已取消，子代理不应继续烧 token。
        # （父 run 正常完成不级联——子代理允许独立跑完，任务坞账号级可见。）
        if str(status_code or "") == "cancelled":
            try:
                from internal.service.subagent_control_service import (
                    SubagentControlService,
                )

                subagents = SubagentControlService(redis_client=self.redis_client)
                for snap in subagents.list_by_parent(run_id):
                    if snap.status in ("accepted", "queued", "running", "idle"):
                        subagents.cancel(snap.id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "级联取消子代理失败 run=%s", run_id, exc_info=True
                )
        return saved

    def request_cancel(self, run_id: str) -> Optional[dict]:
        status = self.get(run_id)
        if status is None:
            return None
        status["cancel_requested"] = True
        saved = self._save(status)
        self._publish_running_tasks_signal(saved, "cancel_requested")
        _abort_active_tools(saved)
        return saved

    def is_cancel_requested(self, run_id: str) -> bool:
        status = self.get(run_id) or {}
        return bool(status.get("cancel_requested"))

    # ------------------------------------------------------------------
    # events
    # ------------------------------------------------------------------

    def append_frame(self, run_id: str, frame: str) -> None:
        text = str(frame or "")
        if not text:
            return
        try:
            self.redis_client.rpush(self._events_key(run_id), text)
            self.redis_client.expire(self._events_key(run_id), DEFAULT_TTL_SECONDS)
            # 帧计数独立 key：外部 run 接管时用 after=frame_count 做增量订阅，
            # 避免重放已落库内容导致答案/计费重复。
            count_key = self._frame_count_key(run_id)
            self.redis_client.incr(count_key)
            self.redis_client.expire(count_key, DEFAULT_TTL_SECONDS)
        except Exception:
            logger.warning("追加 run 事件失败: %s", run_id, exc_info=True)

    def frames(self, run_id: str, after: int = 0) -> list[str]:
        try:
            raw = self.redis_client.lrange(self._events_key(run_id), max(int(after or 0), 0), -1)
        except Exception:
            logger.warning("读取 run 事件失败: %s", run_id, exc_info=True)
            return []
        return [_decode(item) for item in (raw or [])]

    @staticmethod
    def started_frame(status: dict) -> str:
        """run 引导帧：用 ping 事件承载 run_id。

        为什么不新增 `run_started` 事件：旧版桌面客户端会把未知事件当 thought
        渲染；`ping` 是所有客户端都静默忽略的事件，新客户端从 data.run_id 取值。
        """
        payload = {
            "run_id": status.get("run_id", ""),
            "status": status.get("status", "queued"),
            # 合成引导帧：不占事件游标（`after` 只统计原始帧），前端重连计数需跳过它
            "synthetic": True,
        }
        # 只带**非空**标识：run 刚创建时 conversation_id/message_id 尚未解析，输出
        # 空串会误导「以首个带 id 的帧为准」的客户端——实测 QA 客户端因此把会话 id
        # 锁成空、每轮新建会话（多轮上下文全丢）。真值由后续 agent_start 帧下发。
        for key in ("conversation_id", "message_id"):
            value = str(status.get(key) or "").strip()
            if value:
                payload[key] = value
        return f"event: ping\ndata:{json.dumps(payload, ensure_ascii=False)}\n\n"

    @staticmethod
    def error_frame(message: str) -> str:
        payload = {"observation": str(message or "任务执行失败")}
        return (
            "event: error\n"
            f"data:{json.dumps(payload, ensure_ascii=False)}\n\n"
        )

    def iter_frames(
        self,
        run_id: str,
        *,
        after: int = 0,
        max_idle_seconds: int = DEFAULT_MAX_IDLE_SECONDS,
    ) -> Generator[str, None, None]:
        """订阅 run 事件；客户端断开只会关闭本生成器，不影响 worker。

        ``after`` 是已消费的**原始帧数**（不含 run 引导 ping 帧）。重连时传入
        上次消费到的下标即可回放；事件列表在终态后仍保留 TTL，供短时间重连。
        """
        status = self.get(run_id)
        if status is None:
            yield self.error_frame("任务不存在或已过期")
            return

        yield self.started_frame(status)

        cursor = max(int(after or 0), 0)
        idle_since = time.monotonic()
        while True:
            new_frames = self.frames(run_id, cursor)
            if new_frames:
                idle_since = time.monotonic()
                for frame in new_frames:
                    cursor += 1
                    yield frame
                status = self.get(run_id) or status
                if str(status.get("status") or "") in TERMINAL_STATUSES:
                    # 再读一次，确保终态写入前的最后一帧不会漏
                    continue

            status = self.get(run_id) or status
            if str(status.get("status") or "") in TERMINAL_STATUSES:
                # 终态已到且没有新帧：收口
                if not self.frames(run_id, cursor):
                    return
                continue

            if time.monotonic() - idle_since > max_idle_seconds:
                yield self.error_frame("任务长时间无事件，已停止等待")
                return

            time.sleep(POLL_INTERVAL_SECONDS)

    # ------------------------------------------------------------------
    # cleanup
    # ------------------------------------------------------------------

    def list_active_message_ids(self) -> set[str]:
        """当前仍有执行的主消息集合（活跃 run 且未终态）。

        子任务孤儿巡检的唯一判据：只看「所有者还在不在」，不按运行时长判断。
        """
        try:
            raw_ids = self.redis_client.zrange(ACTIVE_RUNS_KEY, 0, -1) or []
        except Exception:
            logger.warning("读取活动 run 列表失败", exc_info=True)
            return set()
        active: set[str] = set()
        for raw in raw_ids:
            status = self.get(_decode(raw))
            if not status:
                continue
            if str(status.get("status") or "") in TERMINAL_STATUSES:
                continue
            message_id = str(status.get("message_id") or "").strip()
            if message_id:
                active.add(message_id)
        return active

    def cleanup_stale_runs(self, *, max_age_seconds: int = DEFAULT_STALE_SECONDS) -> int:
        """把超过阈值没有心跳的 queued/running 僵尸 run 标记 failed。

        触发场景：worker 崩溃、进程被 kill、Celery 消息丢失。判断依据是
        ``updated_at``（worker 每个事件/心跳都会 touch），不是创建时间——长任务
        只要还在产出事件就不会被误杀。
        """
        # 预筛窗口取两者较小值：queued 的收口阈值更短，若仍用 30 分钟窗口，
        # 5 分钟就卡死的 queued run 根本进不了候选集（扫描形同虚设）。
        cutoff = time.time() - max(
            60, min(int(max_age_seconds), QUEUED_STALE_SECONDS)
        )
        try:
            candidates = self.redis_client.zrangebyscore(ACTIVE_RUNS_KEY, 0, cutoff)
        except Exception:
            logger.warning("扫描僵尸 run 失败", exc_info=True)
            return 0
        cleaned = 0
        for raw_id in candidates or []:
            run_id = _decode(raw_id)
            status = self.get(run_id)
            if status is None:
                try:
                    self.redis_client.zrem(ACTIVE_RUNS_KEY, run_id)
                except Exception:
                    pass
                continue
            if str(status.get("status") or "") in TERMINAL_STATUSES:
                try:
                    self.redis_client.zrem(ACTIVE_RUNS_KEY, run_id)
                except Exception:
                    pass
                continue
            updated_raw = str(status.get("updated_at") or status.get("created_at") or "")
            try:
                updated_at = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
                if updated_at.tzinfo is None:
                    updated_at = updated_at.replace(tzinfo=UTC)
                age = (datetime.now(UTC) - updated_at).total_seconds()
            except Exception:
                age = max_age_seconds + 1
            # queued 用更短阈值（消息丢失/写入被拒的前兆），running 沿用长阈值
            # （长任务只要还在产出事件就不会被误杀）。
            effective_limit = (
                min(max_age_seconds, QUEUED_STALE_SECONDS)
                if str(status.get("status") or "") == "queued"
                else max_age_seconds
            )
            if age <= effective_limit:
                logger.debug(
                    "跳过僵尸候选 run=%s status=%s age=%.0fs limit=%ss",
                    run_id, str(status.get("status") or ""), age, effective_limit,
                )
                continue
            # 文案要区分「没开始」与「执行中断」：queued 卡死通常是消息丢失或
            # Redis 写入被拒（MISCONF），用户看到的应该是「没能开始，请重发」，
            # 而不是含糊的"执行中断"。
            was_queued = str(status.get("status") or "") == "queued"
            self.finish(
                run_id,
                "failed",
                error=(
                    "任务在队列中未能开始执行（服务繁忙或消息丢失），请重新发送这条消息"
                    if was_queued
                    else "任务执行中断（worker 异常或超时）"
                ),
                conversation_id=str(status.get("conversation_id") or ""),
                message_id=str(status.get("message_id") or ""),
            )
            # 同步把「失败」写到 message：run 状态只在 Redis，用户看的是 message
            # （不写就永远"正在思考中"，2026-11-21 实测挂了 8 小时）。
            try:
                from internal.service.message_finalize_service import (
                    finalize_interrupted_message,
                )

                finalize_interrupted_message(
                    message_id=str(status.get("message_id") or ""),
                    status_code="failed",
                    error=(
                        "任务在队列中未能开始执行（服务繁忙或消息丢失），请重新发送"
                        if was_queued
                        else "任务执行中断（服务异常或超时），请重新发送"
                    ),
                )
            except Exception:
                logger.warning("僵尸 run 收口写 message 失败 run_id=%s", run_id, exc_info=True)
            # 生命周期契约：僵尸 run 收口时，同步收尾它名下未终态的子任务——
            # 否则子代理会一直挂在任务坞里（2026-11-15 实测：470+ 分钟）。
            self._finish_message_subtasks(
                str(status.get("conversation_id") or ""),
                str(status.get("message_id") or ""),
            )
            cleaned += 1
        return cleaned

    @staticmethod
    def _finish_message_subtasks(conversation_id: str, message_id: str) -> None:
        """把某一轮主消息名下未终态的子任务收敛为 failed（失败只记日志）。"""
        if not conversation_id or not message_id:
            return
        try:
            from internal.extension.database_extension import db as _db
            from internal.service.task_session_service import TaskSessionService

            TaskSessionService(db=_db).finish_message(
                UUID(conversation_id),
                UUID(message_id),
                status="lost",
                reason="任务执行中断（worker 异常或超时），子任务已中断，可回查已有结果",
            )
        except Exception:
            logger.debug(
                "僵尸 run 收尾子任务失败 message=%s", message_id, exc_info=True
            )
