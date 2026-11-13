"""用户侧路由迁移批次 9（Quart 异步端点）。

迁移来源：internal/router/router.py 中以下 handler 的注册段：
    public_app_handler / public_workflow_handler /
    audio_handler / platform_handler / wechat_handler / routing_log_handler /
    ai_handler / redeem_code_handler / memory_handler

实现来源：internal/handler/ 下对应的 *_handler.py。

通过 ``register_routes(quart_app)`` 一次性注册全部端点；使用模块级
``_registered`` 标志保证幂等，重复调用直接返回。
"""

import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

from quart import request

_MEMORY_SYSTEM_VERSION = "1.0.0"
_SERVICE_START_TIME = time.time()

# 记忆子系统的一级子路径（已被专用路由占用）。`GET /memory/<memory_id>`
# catch-all 必须在这里显式 404，不能把 "search" / "confirmations" 当成节点 id
# 返回空对象伪装成功（P2 缺陷）。
_MEMORY_RESERVED_SUBPATHS = frozenset({
    "search", "confirmations", "digest", "graph", "consolidate", "skills",
    "retrieve", "write", "health", "edit", "soft-delete", "hard-delete", "decay",
    "timeline",
})

_registered = False


def _int_arg(name, default):
    raw = request.args.get(name)
    try:
        return int(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


def _to_int(value, default):
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _flask_ext(name):
    from app.http.app import app as flask_app

    return flask_app.extensions.get(name)


async def _privacy_unlock_error(a, account, *, scope: str = "memory"):
    """记忆/机密内容的隐私锁闸门。

    未设置隐私密码时直接放行（存量用户不被突然锁死）；设置后必须带有效的
    `X-Privacy-Token`（由 `/account/privacy/verify` 签发，10 分钟）。
    """
    from internal.service.account_setting_service import AccountSettingService

    service = a._get_service(AccountSettingService)
    try:
        enabled = await a._to_thread(service.is_privacy_enabled, account)
    except Exception:
        # 设置表未迁移/临时不可用时按未启用处理，避免整个记忆页 500；
        # 记忆数据本身仍受账号归属校验（MemoryOwnerKey）保护。
        enabled = False
    if not enabled:
        return None
    token = str(request.headers.get("X-Privacy-Token") or "")
    allowed = await a._to_thread(
        service.check_unlock_token,
        account,
        token,
        scope=scope,
    )
    if allowed:
        return None
    return a._json_resp(
        code="privacy_locked",
        message="请先验证隐私密码",
        data={"privacy_locked": True, "scope": scope},
        status=403,
    )


def _neo4j_to_json_safe(value):
    """将 Neo4j 返回值递归转为 JSON 可序列化的 Python 原生类型。"""
    if hasattr(value, "items") and callable(value.items):
        return {k: _neo4j_to_json_safe(v) for k, v in value.items()}
    if hasattr(value, "isoformat") and callable(value.isoformat):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [_neo4j_to_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {k: _neo4j_to_json_safe(v) for k, v in value.items()}
    return value


async def _memory_confirmation_decision(confirmation_id: str, *, approve: bool):
    """机密记忆读取确认的批准/拒绝（两个端点共用；避免两处各写一套判定）。

    主体键由 JWT 强制（``MemoryOwnerKey.for_user``）：确认记录只对发起者可见，
    越权或过期一律 404（不泄露"存在但不属于你"）。
    """
    from app.http import asgi_app as a

    account, err = await a._resolve_account()
    if err is not None:
        return err
    privacy_err = await _privacy_unlock_error(a, account, scope="secret_reveal")
    if privacy_err is not None:
        return privacy_err

    from internal.entity.memory_owner_entity import MemoryOwnerKey
    from internal.exception import NotFoundException
    from internal.service.memory.read_confirmation_service import (
        MemoryReadConfirmationService,
    )

    owner_key = MemoryOwnerKey.for_user(account.id).to_key()

    def _run():
        service = a._get_service(MemoryReadConfirmationService)
        if approve:
            service.confirm(confirmation_id, owner_key=owner_key)
        else:
            service.cancel(confirmation_id, owner_key=owner_key)
        return service.get(confirmation_id, owner_key=owner_key)

    try:
        return a._ok(await a._to_thread(_run))
    except NotFoundException as exc:
        return a._json_resp(code="not_found", message=str(exc), status=404)


def _group_diary_timeline(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """把 DiaryTimeline 的条目分成「按天」与「阶段」两组（时间线接口唯一实现）。

    分层规则（2026-11-10）：
    - ``daily`` → 当天的 ``summary``（同日多条取第一条，DiaryTimeline 已按
      raw→daily 排序，重复摘要来自 consolidation 重跑）；
    - ``weekly`` / ``monthly`` → ``periods``（跨天，不属于某一天）；
    - ``milestone`` → 当天的 ``items``（里程碑是「那天发生的事」，不是跨期摘要）；
    - ``raw`` → 当天的 ``items``（前端默认折叠，摘要已覆盖要点）。

    分组日期用 ``period_start``（摘要按其覆盖区间归位），缺省回退 ``day``。
    为什么不能直接用 ``created_at``：daily/weekly 是**次日/次周**生成的，
    用它分组会把摘要挂到「生成那天」，日期标签整体错位。
    """
    days_bucket: dict[str, dict] = {}
    periods: list[dict] = []
    for entry in entries or []:
        item = {
            "memory_id": entry.get("node_id") or "",
            "content": str(entry.get("content") or "")[:500],
            "created_at": (
                str(entry.get("created_at") or "")
                or (f"{entry.get('day')}T00:00:00" if entry.get("day") else None)
            ),
            "digest_kind": str(entry.get("digest_kind") or "raw"),
            "period_start": entry.get("period_start") or None,
            "period_end": entry.get("period_end") or None,
        }
        kind = item["digest_kind"]
        if kind in ("weekly", "monthly"):
            periods.append(item)
            continue
        day = str(item["period_start"] or entry.get("day") or "")
        if not day:
            continue
        bucket = days_bucket.setdefault(
            day, {"date": day, "summary": None, "items": []}
        )
        if kind == "daily":
            # 同日多条 daily（consolidation 重跑）保留**最新**一条
            existing = bucket["summary"]
            if existing is None or str(item["created_at"] or "") >= str(
                existing["created_at"] or ""
            ):
                bucket["summary"] = item
        else:
            bucket["items"].append(item)

    out_days = []
    for day in sorted(days_bucket, reverse=True):
        bucket = days_bucket[day]
        bucket["total"] = len(bucket["items"]) + (1 if bucket["summary"] else 0)
        out_days.append(bucket)
    return out_days, periods


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    # =====================================================
    # redeem_code_handler
    # =====================================================
    @quart_app.post("/redeem-codes/redeem")
    async def redeem_code_redeem():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.schema.redeem_code_schema import RedeemCodeResp
        from internal.service.redeem_code_service import RedeemCodeService

        payload = await request.get_json(force=True, silent=True) or {}
        code = str(payload.get("code") or "").strip()
        if not code or len(code) < 6:
            return a._json_resp(
                code="validate_error",
                message="code不能为空",
                data={"code": ["code不能为空"]},
                status=400,
            )
        result = await a._to_thread(
            a._get_service(RedeemCodeService).redeem, account.id, code
        )
        return a._ok(RedeemCodeResp().dump(result))

    @quart_app.get("/membership/summary")
    async def redeem_code_summary():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.schema.redeem_code_schema import MembershipSummaryResp
        from internal.service.redeem_code_service import RedeemCodeService

        result = await a._to_thread(
            a._get_service(RedeemCodeService).get_membership_summary, account.id
        )
        return a._ok(MembershipSummaryResp().dump(result))

    @quart_app.get("/membership/credit-transactions")
    async def membership_credit_transactions():
        from app.http import asgi_app as a
        from internal.schema.redeem_code_schema import CreditTransactionListResp
        from internal.service.redeem_code_service import RedeemCodeService

        account, err = await a._resolve_account()
        if err is not None:
            return err

        result = await a._to_thread(
            a._get_service(RedeemCodeService).list_credit_transactions,
            account.id,
            page=_int_arg("page", 1),
            page_size=_int_arg("page_size", 20),
        )
        return a._ok(CreditTransactionListResp().dump(result))

    @quart_app.get("/membership/redeem-records")
    async def redeem_code_records():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.schema.redeem_code_schema import RedeemRecordListResp
        from internal.service.redeem_code_service import RedeemCodeService

        result = await a._to_thread(
            a._get_service(RedeemCodeService).list_redeem_records, account.id
        )
        return a._ok(RedeemRecordListResp().dump(result))

    # =====================================================
    # memory_handler
    # =====================================================
    async def _resolve_memory_write_owner(agent_id_raw):
        """解析记忆写入主体：用户端与 admin 端共用同一套记忆服务，仅主体键不同。

        - 用户 JWT：``MemoryOwnerKey.for_user(account.id)``
        - admin JWT：``MemoryOwnerKey.for_admin(admin.id, agent_id=...)``，
          可选 ``agent_id`` 用于「每 Agent 一份记忆」的两级隔离；给出时必须存在
          且属于当前管理员。

        身份一律从 JWT 解析，**绝不信任客户端传入的 account_id / owner_key**。
        Returns: ``(owner_key, event_user_id, error_response)``
        """
        from app.http import asgi_app as a
        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.jwt_service import JwtService

        auth_header = request.headers.get("Authorization") or ""
        token = (
            auth_header[7:].strip()
            if auth_header.lower().startswith("bearer ")
            else ""
        )
        realm = ""
        if token:
            try:
                realm = str(JwtService.parse_token(token).get("realm") or "")
            except Exception:
                return None, None, a._json_resp(
                    code="unauthorized", message="登录凭证无效", status=401
                )

        if realm == "admin":
            admin, err = await a._resolve_admin_permission("agent_pool:manage")
            if err is not None:
                return None, None, err
            try:
                admin_user_id = UUID(str(admin.get("id")))
            except (TypeError, ValueError):
                return None, None, a._json_resp(
                    code="unauthorized", message="管理员凭证无效", status=401
                )

            agent_uuid = None
            if agent_id_raw:
                try:
                    agent_uuid = UUID(str(agent_id_raw))
                except (TypeError, ValueError):
                    return None, None, a._json_resp(
                        code="validate_error",
                        message="agent_id 必须为合法 UUID",
                        status=400,
                    )
                from internal.service.admin_agent_service import AdminAgentService

                agent = await a._to_thread(
                    lambda: a._get_service(AdminAgentService).get_agent(
                        agent_id=agent_uuid, admin_user_id=admin_user_id
                    )
                )
                if agent is None:
                    return None, None, a._json_resp(
                        code="not_found", message="Agent 不存在", status=404
                    )

            owner = MemoryOwnerKey.for_admin(admin_user_id, agent_id=agent_uuid)
            return owner, owner.to_key(), None

        account, err = await a._resolve_account()
        if err is not None:
            return None, None, err
        owner = MemoryOwnerKey.for_user(account.id)
        return owner, owner.to_key(), None

    @quart_app.post("/memory/write")
    async def memory_write():
        from app.http import asgi_app as a

        from internal.schema.memory_schema import MemoryWriteResp
        from internal.service.memory.memory_write_service import MemoryWriteService

        payload = await request.get_json(force=True, silent=True) or {}
        content = str(payload.get("content") or "")
        if not content.strip():
            return a._json_resp(
                code="validate_error",
                message="content不能为空",
                data={"content": ["content不能为空"]},
                status=400,
            )

        owner_key, event_user_id, err = await _resolve_memory_write_owner(
            payload.get("agent_id")
        )
        if err is not None:
            return err

        memory_type = str(payload.get("memory_type") or "user_message")

        from internal.model.memory_models import EventSource, MemoryEvent

        event = MemoryEvent(
            event_id=uuid4(),
            timestamp=datetime.now(UTC),
            source=EventSource.USER_MESSAGE,
            content=content,
            context_messages=[],
            metadata={
                "memory_type": memory_type,
                "source": "api",
                "owner_type": owner_key.owner_type.value,
            },
            user_id=event_user_id,
        )
        # 用户主动调用「记住」：显式检测（正则+LLM 确认）识别后进长期记忆
        result = await a._to_thread(
            a._get_service(MemoryWriteService).write_from_event,
            event,
            owner_key=owner_key,
        )
        if result is None:
            return a._ok({
                "status": "skipped",
                "memory_id": None,
                "created_at": datetime.now(UTC).isoformat(),
                "score": 0.0,
            })
        # 真实写入成功 → 失效 Digest 缓存（内容变更驱动重建，避免无效重复生成）
        if result.get("status") not in ("rejected", "skipped"):
            from internal.service.memory.digest_manager import DigestManager

            digest_manager = a._get_service(DigestManager)
            await a._to_thread(digest_manager.invalidate, owner_key.to_key())
        return a._ok(MemoryWriteResp().dump(result))

    @quart_app.get("/memory/health")
    async def memory_health():
        from app.http import asgi_app as a

        from internal.service.memory.degradation_manager import get_degradation_manager

        dm = get_degradation_manager()
        if dm is not None:
            status_snapshot = dm.get_status()
            neo4j_ok = status_snapshot.get("neo4j", False)
            pgvector_ok = status_snapshot.get("pgvector", False)
            redis_ok = status_snapshot.get("redis", False)
        else:
            neo4j_ok = False
            pgvector_ok = False
            redis_ok = False

        neo4j_status = "healthy" if neo4j_ok else "unreachable"
        pgvector_status = "healthy" if pgvector_ok else "unreachable"
        redis_status = "healthy" if redis_ok else "unreachable"

        deps = [neo4j_status, pgvector_status, redis_status]
        unreachable_count = sum(1 for s in deps if s == "unreachable")
        if unreachable_count == 0:
            overall = "healthy"
        elif unreachable_count >= 2:
            overall = "unhealthy"
        else:
            overall = "degraded"

        try:
            from internal.service.memory.recall_stats import (
                snapshot as recall_snapshot,
                wait_snapshot,
            )

            recall_stats = recall_snapshot()
            recall_wait = wait_snapshot()
        except Exception:
            recall_stats = {}
            recall_wait = {}

        return a._ok({
            "status": overall,
            "version": _MEMORY_SYSTEM_VERSION,
            "neo4j": neo4j_status,
            "pgvector": pgvector_status,
            "redis": redis_status,
            "uptime_seconds": round(time.time() - _SERVICE_START_TIME, 2),
            # 当前进程视角的召回 SLO 快照：p50/p95、超预算率、空注入率、意图分布。
            "recall": recall_stats,
            # 召回**实际等待**：hidden_ratio 高 = 召回被上游掩盖、用户感知不到延迟。
            "recall_wait": recall_wait,
        })

    @quart_app.get("/memory/user-model/predict")
    async def memory_user_model_predict():
        """用户模型预测（只读）：基于记忆给出「此刻最可能需要什么」的粗粒度候选。

        契约：返回 ``{"predictions": [{action_type, label, confidence, evidence}]}``，
        ``evidence`` 是真实存在的记忆 id（可解释）。置信度低于 0.6 的候选不会出现。

        **注意**：本接口目前**未接入主动式决策链**——预测准确率尚未离线验证，
        先以只读能力交付（见 ``user_model_predictor`` 模块注释）。
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.user_model_predictor import UserModelPredictor

            owner_key = MemoryOwnerKey.for_user(str(account.id)).to_key()
            predictor = a._get_service(UserModelPredictor)
            preds = await a._to_thread(predictor.predict, owner_key, limit=3)
            return a._ok(
                {
                    "predictions": [
                        {
                            "action_type": x.action_type,
                            "label": x.label,
                            "confidence": x.confidence,
                            "evidence": list(x.evidence),
                        }
                        for x in preds
                    ]
                }
            )
        except Exception as exc:
            from internal.service.memory.user_model_predictor import logger

            logger.warning("user-model predict 失败", exc_info=True)
            return a._ok({"predictions": [], "error": str(exc)[:120]})

    @quart_app.post("/memory/retrieve")
    async def memory_retrieve():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        import time as _time

        from werkzeug.datastructures import MultiDict

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.model.memory_models import RetrievalOptions
        from internal.schema.memory_schema import MemoryRetrieveReq, MemoryRetrieveResp
        from internal.service.memory.digest_manager import DigestManager
        from internal.service.memory.funnel_compressor import FunnelCompressor
        from internal.service.memory.recall_policy import MemoryRecallPolicy
        from internal.service.memory.retriever import MemoryRetriever

        started_at = _time.perf_counter()
        payload = await request.get_json(force=True, silent=True) or {}
        # 参数校验走 schema（top_k 1..100 / time_range_days>=1 / budget_tokens 100..8000 /
        # query<=4000）：超界一律 400，不再静默放行 top_k=101、time_range_days=-5。
        raw_payload = {
            key: payload.get(key)
            for key in ("query", "top_k", "time_range_days", "budget_tokens")
            if key in payload
        }
        form = MemoryRetrieveReq(formdata=MultiDict(raw_payload))
        if not form.validate():
            return a._json_resp(
                code="validate_error",
                message="参数校验失败",
                data=form.errors,
                status=400,
            )
        query = str(form.query.data or "").strip()
        if not query:
            return a._json_resp(
                code="validate_error",
                message="query不能为空",
                data={"query": ["query不能为空"]},
                status=400,
            )
        top_k = int(form.top_k.data or 20)
        time_range_days = form.time_range_days.data
        budget_tokens = int(form.budget_tokens.data or 2000)
        # 可选：显式限定视图子集（PREDEFINED_VIEWS 的键）。缺省为空 = 由唯一权威
        # MemoryRecallPolicy 的 plan.views 决定；显式传入仅用于「召回测试」探针。
        raw_view_names = payload.get("view_names")
        view_names = (
            [str(v).strip() for v in raw_view_names if str(v).strip()]
            if isinstance(raw_view_names, list)
            else []
        )

        owner_key = MemoryOwnerKey.for_user(account.id).to_key()
        # 单一权威：REST 与对话入口共用同一份 plan（意图 / 视图 / 主题词 /
        # include_goals / 门槛 / Digest 兜底），REST 不再只看 route.intent。
        plan = await a._to_thread(MemoryRecallPolicy.build, query, owner_key)
        options = RetrievalOptions(
            top_k=top_k,
            time_range_days=time_range_days,
            budget_tokens=budget_tokens,
            view_names=view_names,
            prefer_deep=plan.prefer_deep,
        )

        retriever = MemoryRetriever(digest_manager=a._get_service(DigestManager))
        results = await a._to_thread(
            retriever.retrieve, query, owner_key, options, plan
        )

        summary = None
        retrieval_path = "system2"
        if results and budget_tokens > 0:
            if len(results) == 1 and results[0].source == "digest_cache":
                retrieval_path = "system1"
                summary = results[0].content
            else:
                try:
                    compressor = FunnelCompressor()
                    summary = await a._to_thread(
                        compressor.compress, results, budget_tokens
                    )
                except Exception:
                    summary = None

        resp_data = MemoryRetrieveResp().dump({
            "results": [
                r.model_dump() if hasattr(r, "model_dump") else r.dict()
                for r in results
            ],
            "summary": summary,
            "intent": plan.intent,
            "retrieval_path": retrieval_path,
            "latency_ms": round((_time.perf_counter() - started_at) * 1000.0, 2),
        })
        return a._ok(resp_data)

    @quart_app.get("/memory/confirmations/<string:confirmation_id>")
    async def memory_confirmation_detail(confirmation_id):
        """读取机密记忆确认详情（确认卡片用；主体键由 JWT 强制，越权一律 404）。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.exception import NotFoundException
        from internal.service.memory.read_confirmation_service import (
            MemoryReadConfirmationService,
        )

        owner_key = MemoryOwnerKey.for_user(account.id).to_key()

        def _run():
            return a._get_service(MemoryReadConfirmationService).get(
                confirmation_id, owner_key=owner_key
            )

        try:
            return a._ok(await a._to_thread(_run))
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), status=404)

    @quart_app.post("/memory/confirmations/<string:confirmation_id>/confirm")
    async def memory_confirmation_confirm(confirmation_id):
        """允许读取：授权在 TTL 内生效，之后同一批机密记忆可直接注入对话。"""
        return await _memory_confirmation_decision(confirmation_id, approve=True)

    @quart_app.post("/memory/confirmations/<string:confirmation_id>/cancel")
    async def memory_confirmation_cancel(confirmation_id):
        """拒绝读取：不写入任何授权，记录置 cancelled。"""
        return await _memory_confirmation_decision(confirmation_id, approve=False)

    @quart_app.get("/memory/digest/<string:user_id>")
    async def memory_digest(user_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import MemoryDigestResp
        from internal.service.memory.digest_manager import DigestManager

        user_id = str(account.id)
        refresh = request.args.get("refresh", "false").lower() in ("true", "1", "yes")
        digest_manager = a._get_service(DigestManager)

        if refresh:
            digest_text = await a._to_thread(digest_manager.update_digest, user_id)
            cached = False
        else:
            digest_text = await a._to_thread(digest_manager.get_digest, user_id)
            cached = bool(digest_text)

        resp_data = MemoryDigestResp().dump({
            "user_id": user_id,
            "digest": digest_text or "",
            "cached": cached,
        })
        return a._ok(resp_data)

    @quart_app.post("/memory/consolidate/<string:user_id>")
    async def memory_consolidate(user_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import ConsolidationResp

        user_id = str(account.id)
        async_mode = request.args.get("async_mode", "false").lower() in ("true", "1", "yes")

        if async_mode:
            try:
                from internal.task.consolidation_tasks import run_daily_consolidation

                task = await a._to_thread(run_daily_consolidation.delay, [user_id])
                resp_data = ConsolidationResp().dump({
                    "user_id": user_id,
                    "success": True,
                    "total_items": 0,
                    "phase_results": {"task_id": task.id},
                    "errors": [],
                    "task_id": task.id,
                })
                return a._ok(resp_data)
            except Exception as exc:
                resp_data = ConsolidationResp().dump({
                    "user_id": user_id,
                    "success": False,
                    "total_items": 0,
                    "phase_results": {},
                    "errors": [f"提交异步任务失败: {exc}"],
                    "task_id": None,
                })
                return a._ok(resp_data)

        from internal.service.memory.consolidation_engine import ConsolidationEngine

        try:
            engine = ConsolidationEngine()
            report = await a._to_thread(engine.run_consolidation, user_id)
            resp_data = ConsolidationResp().dump({
                "user_id": user_id,
                "success": report.is_success,
                "total_items": report.total_items_processed,
                "phase_results": report.phases,
                "errors": report.errors,
                "task_id": None,
            })
            if report.is_success and report.total_items_processed > 0:
                # 巩固落库变更 → 失效 Digest 缓存
                from internal.service.memory.digest_manager import DigestManager

                digest_manager = a._get_service(DigestManager)
                await a._to_thread(digest_manager.invalidate, user_id)
        except Exception as exc:
            resp_data = ConsolidationResp().dump({
                "user_id": user_id,
                "success": False,
                "total_items": 0,
                "phase_results": {},
                "errors": [f"巩固执行失败: {exc}"],
                "task_id": None,
            })
        return a._ok(resp_data)

    @quart_app.get("/memory/graph/<string:user_id>")
    async def memory_get_memory_graph(user_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import GraphResp
        from internal.service.memory.degradation_manager import get_degradation_manager

        user_id = str(account.id)

        dm = get_degradation_manager()
        if dm is not None and not dm.memory_engine_enabled:
            return a._ok({"error": "memory_engine_unavailable", "code": 503})

        driver = _flask_ext("neo4j")
        if driver is None:
            return a._ok(GraphResp().dump({
                "user_id": user_id,
                "clusters": [],
                "total_nodes": 0,
            }))

        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner = MemoryOwnerKey.for_user(account.id)

        from internal.service.memory.memory_graph_service import MemoryGraphService

        try:
            result = await a._to_thread(
                a._get_service(MemoryGraphService).clusters, owner.to_key()
            )
            resp_data = GraphResp().dump({"user_id": user_id, **result})
            return a._ok(resp_data)
        except Exception:
            return a._ok(GraphResp().dump({
                "user_id": user_id,
                "clusters": [],
                "total_nodes": 0,
            }))

    @quart_app.get("/memory/graph/<string:user_id>/cluster/<string:cluster_type>")
    async def memory_get_cluster_subgraph(user_id, cluster_type):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import ClusterSubgraphResp

        user_id = str(account.id)
        driver = _flask_ext("neo4j")
        if driver is None:
            return a._ok(ClusterSubgraphResp().dump({
                "nodes": [], "edges": [], "truncated": False,
            }))

        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner = MemoryOwnerKey.for_user(account.id)

        from internal.service.memory.memory_graph_service import MemoryGraphService

        try:
            result = await a._to_thread(
                a._get_service(MemoryGraphService).subgraph,
                owner.to_key(),
                cluster_type,
            )
            return a._ok(ClusterSubgraphResp().dump(result))
        except Exception:
            return a._ok(ClusterSubgraphResp().dump({
                "nodes": [], "edges": [], "truncated": False,
            }))

    @quart_app.get("/memory/timeline")
    async def memory_timeline():
        """记忆时间线：按天聚合日记（用户侧「最近我做了什么」的回看入口）。

        为什么要单独一个接口（2026-11-10）：图谱只能按 memory_type 聚类看，
        **没有时间维度**——而陪伴类产品的核心体验之一就是「回看我们聊过什么」。
        数据源复用现有 `user_memory` 的 `diary` 行（日记层本就是按时间记录的流水），
        不新建表、不新增写路径。

        分层（2026-11-10 修正，两个真实缺陷）：
        - 此前不筛 ``digest_kind``：raw 流水与 daily/weekly/monthly 摘要**混排**，
          同一天出现「原始流水 + 当天摘要」重复内容；
        - 此前按 ``created_at`` 分组：daily/weekly 摘要实际是**之后**生成的，会被归到
          「生成那天」而不是「它总结的那几天」，日期标签错位。

        现在：``days[].summary`` = 当天的 daily 摘要（没有则 null，前端只显示流水）；
        ``days[].items`` = 当天 raw 流水；``periods`` = weekly/monthly 摘要（跨天，
        单独一节「阶段回顾」）。分组日期用 ``period_start``，缺省回退 ``created_at``。

        Query:
            days: 回看天数（1–90，默认 14）
            limit: 最多返回条数（默认 200，上限 500）
        """
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        days = max(1, min(_int_arg("days", 14), 90))
        limit = max(1, min(_int_arg("limit", 200), 500))

        def _query():
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.diary_timeline import DiaryTimeline

            entries = DiaryTimeline(_flask_ext("neo4j")).query(
                MemoryOwnerKey.for_user(account.id).to_key(),
                days=days,
                limit=limit,
            )
            return _group_diary_timeline(entries)

        try:
            timeline_days, timeline_periods = await a._to_thread(_query)
        except Exception:
            return a._ok({"days": [], "periods": [], "total": 0})
        total = sum(d["total"] for d in timeline_days) + len(timeline_periods)
        return a._ok(
            {"days": timeline_days, "periods": timeline_periods, "total": total}
        )

    @quart_app.get("/memory/<string:memory_id>")
    async def memory_get_memory_detail(memory_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import MemoryDetailResp

        if memory_id in _MEMORY_RESERVED_SUBPATHS:
            return a._json_resp(code="not_found", message="记忆不存在", status=404)

        driver = _flask_ext("neo4j")
        if driver is None:
            return a._json_resp(
                code="service_unavailable", message="记忆存储暂不可用", status=503
            )

        user_id = str(account.id)
        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner = MemoryOwnerKey.for_user(account.id)

        def _run_query(driver, memory_id, user_id):
            cypher = f"""
            MATCH (n {{node_id: $memory_id}})
            WHERE {owner.neo4j_filter_condition("n")} OR n.user_id IS NULL
            OPTIONAL MATCH (n)-[r]-(m)
            RETURN n, collect({{node: m, weight: r.weight, relation: type(r)}}) AS related
            """
            with driver.session() as session:
                return session.run(
                    cypher,
                    memory_id=memory_id,
                    **owner.neo4j_props(),
                ).single()

        try:
            record = await a._to_thread(_run_query, driver, memory_id, user_id)
            if record is None:
                return a._json_resp(code="not_found", message="记忆不存在", status=404)

            node = _neo4j_to_json_safe(record.get("n", {}))
            from internal.service.account_setting_service import AccountSettingService
            from internal.service.memory.confidential_content_service import (
                ConfidentialContentService,
            )

            setting_service = a._get_service(AccountSettingService)
            privacy_enabled = await a._to_thread(
                setting_service.is_privacy_enabled, account
            )
            allow_reveal = True
            if privacy_enabled:
                reveal_token = str(request.headers.get("X-Privacy-Token") or "")
                allow_reveal = await a._to_thread(
                    setting_service.check_unlock_token,
                    account,
                    reveal_token,
                    scope="secret_reveal",
                )

            raw_content = str(node.get("content") or "")
            has_confidential = ConfidentialContentService.is_encrypted_content(raw_content)
            if has_confidential:
                if allow_reveal:
                    node["content"] = ConfidentialContentService.decode(raw_content)
                    node["summary"] = ConfidentialContentService.decode(
                        str(node.get("summary") or "")
                    )
                else:
                    node["content"] = node.get("content_preview") or "【机密内容，验证隐私密码后查看】"
                    node["summary"] = node.get("content_preview") or "【机密内容】"
            # 关联节点同理：绝不把密文当正文下发。
            related = [
                ConfidentialContentService.sanitize_record({
                    "node_id": str(r.get("node", {}).get("id", "")),
                    "weight": _neo4j_to_json_safe(r.get("weight", 0.0)),
                    "relation": r.get("relation", ""),
                    "name": str(r.get("node", {}).get("name", "") or ""),
                    "summary": str(r.get("node", {}).get("summary", "") or ""),
                    "content": str(r.get("node", {}).get("content", "") or ""),
                    "content_preview": str(r.get("node", {}).get("content_preview", "") or ""),
                    "memory_type": str(r.get("node", {}).get("memory_type", "") or ""),
                })
                for r in (record.get("related") or [])
                if r.get("node") is not None
            ]
            resp_data = MemoryDetailResp().dump({
                "memory_id": node.get("id", ""),
                "content": node.get("content", ""),
                "has_confidential": has_confidential,
                # 实体节点没有 content（设计上 content 仅情景可能有），
                # 它的可读信息在 name/summary/type —— 不返回就等于前端只能显示空。
                "name": node.get("name", ""),
                "summary": node.get("summary", ""),
                "entity_type": node.get("type", ""),
                "memory_type": node.get("memory_type"),
                "confidence": node.get("confidence"),
                "source_conversation_id": node.get("source_conversation_id"),
                "created_at": node.get("created_at", ""),
                # 节点的时间属性是 `last_accessed`（全库 1228 个节点有值）；
                # 读 `last_accessed_at` 会恒为空，导致前端"更新于"只能回退到创建时间。
                "last_accessed_at": node.get("last_accessed") or node.get("last_accessed_at", ""),
                # weight 缺失语义为"未衰减"，兜底 1.0，避免前端把权重显示成 0.00
                "weight": 1.0 if node.get("weight") is None else node.get("weight"),
                "tier": node.get("tier", ""),
                "related": related,
            })
            return a._ok(resp_data)
        except Exception:
            return a._json_resp(
                code="internal_error", message="读取记忆详情失败", status=500
            )

    @quart_app.post("/memory/<string:memory_id>/edit")
    async def memory_edit_memory(memory_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.service.memory.memory_governor import MemoryGovernor

        payload = await request.get_json(force=True, silent=True) or {}
        new_content = str(payload.get("new_content") or "")
        if not new_content.strip():
            return a._json_resp(
                code="validate_error",
                message="new_content不能为空",
                data={"new_content": ["new_content不能为空"]},
                status=400,
            )
        governor = a._get_service(MemoryGovernor)
        new_id = await a._to_thread(
            governor.edit_memory, memory_id, str(account.id), new_content
        )
        if new_id is None:
            return a._ok({"success": False, "error": "编辑失败（权限或依赖问题）"})
        # 内容变更 → 失效 Digest 缓存
        from internal.service.memory.digest_manager import DigestManager

        digest_manager = a._get_service(DigestManager)
        await a._to_thread(digest_manager.invalidate, str(account.id))
        return a._ok({"success": True, "new_memory_id": new_id})

    @quart_app.post("/memory/<string:memory_id>/soft-delete")
    async def memory_soft_delete_memory(memory_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.service.memory.memory_governor import (
            MemoryGovernor,
            MemoryRecycleBinError,
        )

        payload = await request.get_json(force=True, silent=True) or {}
        governor = a._get_service(MemoryGovernor)
        try:
            deleted = await a._to_thread(
                governor.soft_delete_memory,
                memory_id,
                str(account.id),
                retention_days=payload.get("retention_days"),
                agent_id=payload.get("agent_id"),
            )
        except MemoryRecycleBinError as exc:
            # 软删必须与回收站入站同生共死：失败明确报错，不假装 deleted=true
            return a._json_resp(
                code="recycle_bin_error", message=str(exc), status=500
            )
        if deleted:
            # 内容变更 → 失效 Digest 缓存
            from internal.service.memory.digest_manager import DigestManager

            digest_manager = a._get_service(DigestManager)
            await a._to_thread(digest_manager.invalidate, str(account.id))
        return a._ok({"deleted": deleted})

    @quart_app.post("/memory/<string:memory_id>/hard-delete")
    async def memory_hard_delete_memory(memory_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.service.memory.memory_governor import MemoryGovernor

        governor = a._get_service(MemoryGovernor)
        deleted = await a._to_thread(
            governor.hard_delete_memory, memory_id, str(account.id)
        )
        if deleted:
            # 内容变更 → 失效 Digest 缓存
            from internal.service.memory.digest_manager import DigestManager

            digest_manager = a._get_service(DigestManager)
            await a._to_thread(digest_manager.invalidate, str(account.id))
        return a._ok({"deleted": deleted})

    @quart_app.post("/memory/<string:memory_id>/decay")
    async def memory_decay_memory(memory_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.entity.memory_owner_entity import MemoryOwnerKey
        from internal.service.memory.hebbian_decay import HebbianDecay

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            decay_factor = float(payload.get("decay_factor") or "0.5")
            decay_factor = max(0.0, min(1.0, decay_factor))
        except (ValueError, TypeError):
            decay_factor = 0.5

        # 归属校验在服务层 + Cypher 内完成（不能只在路由判）：他人节点返回 404，
        # 且权重保持不变（不做「先写后判」）。
        owner_key = MemoryOwnerKey.for_user(account.id).to_key()
        decay = HebbianDecay()
        new_weight = await a._to_thread(
            decay.manual_decay, memory_id, decay_factor, owner_key
        )
        if new_weight is None:
            return a._json_resp(code="not_found", message="记忆不存在", status=404)
        # 权重变更影响近期事件排序 → 失效 Digest 缓存
        from internal.service.memory.digest_manager import DigestManager

        digest_manager = a._get_service(DigestManager)
        await a._to_thread(digest_manager.invalidate, str(account.id))
        return a._ok({"memory_id": memory_id, "new_weight": new_weight})

    @quart_app.get("/memory/skills/<string:user_id>")
    async def memory_list_skills(user_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        privacy_err = await _privacy_unlock_error(a, account)
        if privacy_err is not None:
            return privacy_err

        from internal.schema.memory_schema import SkillListResp

        user_id = str(account.id)

        redis_client = _flask_ext("redis")
        if redis_client is not None:
            try:
                cached = await a._to_thread(redis_client.get, f"skill:pool:{user_id}")
                if cached:
                    cached_text = cached.decode("utf-8") if isinstance(cached, bytes) else cached
                    if cached_text:
                        skills = [
                            {"name": line.strip("- ").strip(), "cached": True}
                            for line in cached_text.split("\n")
                            if line.strip()
                        ]
                        return a._ok(SkillListResp().dump({
                            "user_id": user_id,
                            "skills": skills,
                            "total": len(skills),
                        }))
            except Exception:
                pass

        driver = _flask_ext("neo4j")
        if driver is None:
            return a._ok(SkillListResp().dump({
                "user_id": user_id, "skills": [], "total": 0,
            }))

        from internal.entity.memory_owner_entity import MemoryOwnerKey

        owner = MemoryOwnerKey.for_user(account.id)

        def _run_query(driver, user_id):
            cypher = f"""
            MATCH (s:Skill)
            WHERE {owner.neo4j_filter_condition("s")} AND s.status <> 'deprecated'
            RETURN s
            ORDER BY
                CASE s.status
                    WHEN 'active' THEN 0
                    WHEN 'emerging' THEN 1
                    WHEN 'candidate' THEN 2
                    WHEN 'stale' THEN 3
                END,
                s.maturity DESC
            """
            with driver.session() as session:
                result = session.run(cypher, **owner.neo4j_props())
                return list(result)

        try:
            records = await a._to_thread(_run_query, driver, user_id)
            skills = []
            for record in records:
                node = _neo4j_to_json_safe(record.get("s", {}))
                skills.append({
                    "skill_id": node.get("id", ""),
                    "name": node.get("name", ""),
                    "description": node.get("description", ""),
                    "status": node.get("status", ""),
                    "maturity": node.get("maturity", 0.0),
                    "use_count": node.get("use_count", 0),
                })

            if redis_client is not None:
                try:
                    cache_text = "\n".join(f"- {s['name']}" for s in skills)
                    await a._to_thread(
                        redis_client.setex, f"skill:pool:{user_id}", 300, cache_text
                    )
                except Exception:
                    pass

            resp_data = SkillListResp().dump({
                "user_id": user_id,
                "skills": skills,
                "total": len(skills),
            })
            return a._ok(resp_data)
        except Exception:
            return a._ok(SkillListResp().dump({
                "user_id": user_id, "skills": [], "total": 0,
            }))

    # =====================================================
    # ai_handler
    # =====================================================
    @quart_app.post("/ai/optimize-prompt")
    async def ai_optimize_prompt():
        from app.http import asgi_app as a

        # 管理端专用 AI 辅助：走管理员身份、成本由系统承担，不回落到用户账号
        account, err = await a._resolve_admin_ai_account()
        if err is not None:
            return err

        from internal.service import AIService

        payload = await request.get_json(force=True, silent=True) or {}
        prompt = str(payload.get("prompt") or "")
        if not prompt.strip():
            return a._json_resp(
                code="validate_error",
                message="预设prompt不能为空",
                data={"prompt": ["预设prompt不能为空"]},
                status=400,
            )
        response = await a._to_thread(
            a._get_service(AIService).optimize_prompt, prompt, account.id
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    @quart_app.post("/ai/suggested-questions")
    async def ai_generate_suggested_questions():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service import AIService

        payload = await request.get_json(force=True, silent=True) or {}
        try:
            message_id = UUID(str(payload.get("message_id") or ""))
        except (ValueError, TypeError):
            return a._json_resp(
                code="validate_error",
                message="消息id格式必须为uuid",
                data={"message_id": ["消息id格式必须为uuid"]},
                status=400,
            )
        suggested_questions = await a._to_thread(
            a._get_service(AIService).generate_suggested_questions_from_message_id,
            message_id,
            account,
        )
        return a._ok(suggested_questions)

    @quart_app.post("/ai/chat")
    async def ai_code_assistant_chat():
        from app.http import asgi_app as a

        # 管理端专用 AI 辅助：走管理员身份、成本由系统承担，不回落到用户账号
        account, err = await a._resolve_admin_ai_account()
        if err is not None:
            return err

        from internal.service import AIService

        payload = await request.get_json(force=True, silent=True) or {}
        question = str(payload.get("question") or "")
        if not question.strip():
            return a._json_resp(
                code="validate_error",
                message="问题不能为空",
                data={"question": ["问题不能为空"]},
                status=400,
            )
        response = await a._to_thread(
            a._get_service(AIService).code_assistant_chat, question, account.id
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    @quart_app.post("/ai/openapi-schema-chat")
    async def ai_openapi_schema_assistant_chat():
        from app.http import asgi_app as a

        # 管理端专用 AI 辅助：走管理员身份、成本由系统承担，不回落到用户账号
        account, err = await a._resolve_admin_ai_account()
        if err is not None:
            return err

        from internal.service import AIService

        payload = await request.get_json(force=True, silent=True) or {}
        question = str(payload.get("question") or "")
        if not question.strip():
            return a._json_resp(
                code="validate_error",
                message="需求描述不能为空",
                data={"question": ["需求描述不能为空"]},
                status=400,
            )
        response = await a._to_thread(
            a._get_service(AIService).openapi_schema_assistant_chat, question, account.id
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    @quart_app.post("/ai/mcp-schema-chat")
    async def ai_mcp_schema_assistant_chat():
        from app.http import asgi_app as a

        # 管理端专用 AI 辅助：走管理员身份、成本由系统承担，不回落到用户账号
        account, err = await a._resolve_admin_ai_account()
        if err is not None:
            return err

        from internal.service import AIService

        payload = await request.get_json(force=True, silent=True) or {}
        question = str(payload.get("question") or "")
        if not question.strip():
            return a._json_resp(
                code="validate_error",
                message="需求描述不能为空",
                data={"question": ["需求描述不能为空"]},
                status=400,
            )
        response = await a._to_thread(
            a._get_service(AIService).mcp_schema_assistant_chat, question, account.id
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    # =====================================================
    # audio_handler
    # =====================================================
    @quart_app.post("/audio/audio-to-text")
    async def audio_audio_to_text():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service import AudioService

        files = await request.files
        file = files.get("file")
        if file is None or not file.filename:
            return a._json_resp(
                code="validate_error",
                message="转换音频文件不能为空",
                data={"file": ["转换音频文件不能为空"]},
                status=400,
            )
        form = await request.form
        language = str(form.get("language") or "").strip()
        provider = str(form.get("provider") or "").strip()
        model = str(form.get("model") or "").strip()
        text = await a._to_thread(
            a._get_service(AudioService).audio_to_text,
            file,
            language,
            provider,
            model,
        )
        return a._ok({"text": text})

    @quart_app.post("/audio/message-to-audio")
    async def audio_message_to_audio():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service import AudioService

        payload = await request.get_json(force=True, silent=True) or {}
        message_id = str(payload.get("message_id") or "")
        if not message_id:
            return a._json_resp(
                code="validate_error",
                message="消息id不能为空",
                data={"message_id": ["消息id不能为空"]},
                status=400,
            )
        response = await a._to_thread(
            a._get_service(AudioService).message_to_audio, message_id, account
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    @quart_app.post("/audio/text-to-audio")
    async def audio_text_to_audio():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service import AudioService

        payload = await request.get_json(force=True, silent=True) or {}
        text = str(payload.get("text") or "")
        if not text.strip():
            return a._json_resp(
                code="validate_error",
                message="文本内容不能为空",
                data={"text": ["文本内容不能为空"]},
                status=400,
            )
        message_id = str(payload.get("message_id") or "")
        sentence_stream = bool(payload.get("sentence_stream", False))
        if sentence_stream:
            response = await a._to_thread(
                a._get_service(AudioService).text_to_audio_sentences,
                message_id,
                text,
                account,
            )
            if a._is_sync_iterator(response):
                return a._sse_response(response)
        response = await a._to_thread(
            a._get_service(AudioService).text_to_audio,
            message_id,
            text,
            account,
        )
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    # =====================================================
    # platform_handler
    # =====================================================
    @quart_app.get("/platform/<uuid:app_id>/wechat-config")
    async def platform_get_wechat_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.schema.platform_schema import GetWechatConfigResp
        from internal.service import PlatformService

        wechat_config = await a._to_thread(
            a._get_service(PlatformService).get_wechat_config, app_id, account
        )
        return a._ok(GetWechatConfigResp().dump(wechat_config))

    @quart_app.post("/platform/<uuid:app_id>/wechat-config")
    async def platform_update_wechat_config(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service import PlatformService

        payload = await request.get_json(force=True, silent=True) or {}
        req = a.SimpleNamespace(
            wechat_app_id=a._field(str(payload.get("wechat_app_id") or ""), ""),
            wechat_app_secret=a._field(str(payload.get("wechat_app_secret") or ""), ""),
            wechat_token=a._field(str(payload.get("wechat_token") or ""), ""),
        )
        await a._to_thread(
            a._get_service(PlatformService).update_wechat_config, app_id, req, account
        )
        return a._ok_msg("更新Agent应用微信公众号配置成功")

    # =====================================================
    # wechat_handler
    # =====================================================
    @quart_app.get("/wechat/<uuid:app_id>")
    @quart_app.post("/wechat/<uuid:app_id>")
    async def wechat_endpoint(app_id):
        from app.http import asgi_app as a

        from internal.service import WechatService

        # Quart 单栈：HTTP 数据从 Quart request 提取后显式传入，
        # 服务层不再访问 Flask request 上下文（否则 to_thread 线程内必抛异常）
        method = request.method
        body = await request.get_data()
        query = {key: value for key, value in request.args.items()}
        result = await a._to_thread(
            a._get_service(WechatService).wechat, app_id, method, body, query
        )
        # 微信回调协议要求纯文本响应（GET 回显 echostr / POST 返回 XML），
        # 不能走 _ok() 的 JSON 包装。
        return result

    # =====================================================
    # public_app_handler
    # =====================================================
    async def _resolve_public_app_visitor():
        """公开商店接口：有登录态时附带账号（用于 is_forked 状态），无登录态保持匿名。"""
        from app.http import asgi_app as a

        auth_header = request.headers.get("Authorization") or ""
        token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        if not token:
            return None
        try:
            account, err = await a._resolve_account()
            if err is None:
                return account
        except Exception:
            return None
        return None

    @quart_app.get("/public/apps")
    async def public_app_get_public_apps_with_page():
        from app.http import asgi_app as a

        from internal.service.public_app_service import PublicAppService

        account = await _resolve_public_app_visitor()
        req = a.SimpleNamespace(
            current_page=a._field(_int_arg("current_page", 1), 1),
            page_size=a._field(_int_arg("page_size", 20), 20),
            tags=a._field(request.args.get("tags") or "", ""),
            search_word=a._field(request.args.get("search_word") or "", ""),
        )
        apps, paginator = await a._to_thread(
            a._get_service(PublicAppService).get_public_apps_with_page, req, account
        )
        return a._ok({"list": apps, "paginator": a.asdict(paginator)})

    @quart_app.get("/public/apps/tags")
    async def public_app_get_app_tags():
        from app.http import asgi_app as a

        from internal.schema.public_app_schema import GetAppTagsResp

        return a._ok(GetAppTagsResp().dump({}))

    @quart_app.get("/public/apps/<string:app_id>")
    async def public_app_get_public_app_detail(app_id):
        from app.http import asgi_app as a

        from internal.service.public_app_service import PublicAppService

        account = await _resolve_public_app_visitor()
        app_detail = await a._to_thread(
            a._get_service(PublicAppService).get_public_app_detail, app_id, account
        )
        return a._ok(app_detail)

    @quart_app.post("/public/apps/<string:app_id>/a2a/messages")
    async def public_app_send_public_app_a2a_message(app_id):
        from app.http import asgi_app as a

        from internal.service.public_agent_a2a_service import PublicAgentA2AService

        try:
            a2a_service = a._get_service(PublicAgentA2AService)
        except Exception:
            a2a_service = None
        if not a2a_service:
            return a._json_resp(
                {"error": "A2A service unavailable"}, code="fail", status=503
            )
        payload = await request.get_json(force=True, silent=True) or {}
        response = await a._to_thread(a2a_service.stream_message, app_id, payload)
        if a._is_sync_iterator(response):
            return a._sse_response(response)
        return a._ok(response.data)

    @quart_app.get("/public/apps/<string:app_id>/a2a/conversations/<string:conversation_id>/messages")
    async def public_app_get_public_app_a2a_conversation_messages(app_id, conversation_id):
        from app.http import asgi_app as a

        from internal.service.public_agent_a2a_service import PublicAgentA2AService

        try:
            a2a_service = a._get_service(PublicAgentA2AService)
        except Exception:
            a2a_service = None
        if not a2a_service:
            return a._json_resp(
                {"error": "A2A service unavailable"}, code="fail", status=503
            )
        messages = await a._to_thread(
            a2a_service.list_public_app_conversation_messages,
            app_id,
            conversation_id,
        )
        return a._ok(messages)

    @quart_app.post("/public/apps/<string:app_id>/a2a/tasks/<string:task_id>/cancel")
    async def public_app_cancel_public_app_a2a_task(app_id, task_id):
        from app.http import asgi_app as a

        from internal.service.public_agent_a2a_service import PublicAgentA2AService

        try:
            a2a_service = a._get_service(PublicAgentA2AService)
        except Exception:
            a2a_service = None
        if not a2a_service:
            return a._json_resp(
                {"error": "A2A service unavailable"}, code="fail", status=503
            )
        cancelled = await a._to_thread(a2a_service.cancel_task, task_id)
        return a._ok({"cancelled": cancelled})

    @quart_app.post("/apps/<uuid:app_id>/share-to-square")
    async def public_app_share_app_to_square(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service.public_app_service import PublicAppService

        payload = await request.get_json(force=True, silent=True) or {}
        tags = payload.get("tags")
        tags = tags if tags else None
        await a._to_thread(
            a._get_service(PublicAppService).share_app_to_square,
            app_id,
            tags,
            account,
        )
        return a._ok_msg("应用已共享到广场")

    @quart_app.post("/apps/<uuid:app_id>/unshare-from-square")
    async def public_app_unshare_app_from_square(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service.public_app_service import PublicAppService

        await a._to_thread(
            a._get_service(PublicAppService).unshare_app_from_square,
            app_id,
            account,
        )
        return a._ok_msg("应用已从广场取消共享")

    @quart_app.post("/public/apps/<string:app_id>/fork")
    async def public_app_fork_public_app(app_id):
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.schema.public_app_schema import ForkAppResp
        from internal.service.public_app_service import PublicAppService

        app = await a._to_thread(
            a._get_service(PublicAppService).fork_public_app, app_id, account
        )
        return a._ok(ForkAppResp().dump({"id": str(app.id), "name": app.name}))

    # =====================================================
    # routing_log_handler
    # =====================================================
    @quart_app.get("/routing-logs/summary")
    async def routing_log_summary():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err

        from internal.service.user_routing_summary_service import UserRoutingSummaryService

        result = await a._to_thread(
            a._get_service(UserRoutingSummaryService).get_user_summary, account.id
        )
        return a._ok(result)
