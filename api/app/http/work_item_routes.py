"""工作项路由（用户侧）。

GET  /work-items                       需要人处理/全部工作项
GET  /work-items/needs-person/count    待人处理数量（侧栏/审批页角标）
GET  /work-items/<id>                  详情（状态、Mandate、最近报告、事件）
POST /work-items/<id>/resume           恢复 chat_run / schedule_run
POST /work-items/<id>/cancel           取消（仅 chat_run 支持真正中断）
"""
from __future__ import annotations

import logging
from datetime import datetime

from quart import Response, request

_registered = False

logger = logging.getLogger(__name__)


def _iso(value):
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


def _serialize(item, *, mandate=None, events=None) -> dict:
    from internal.service.work_item_service import RESUMABLE_STATES

    resume = dict(getattr(item, "resume", None) or {})
    resume_kind = str(resume.get("kind") or "")
    return {
        "id": str(item.id),
        "kind": str(item.kind or ""),
        "ref_id": str(item.ref_id or ""),
        "title": str(item.title or ""),
        "summary": str(item.summary or ""),
        "state": str(item.state or ""),
        "state_reason": str(item.state_reason or ""),
        "priority": str(item.priority or "normal"),
        "conversation_id": str(item.conversation_id) if item.conversation_id else "",
        "message_id": str(item.message_id) if item.message_id else "",
        "assignment": dict(item.assignment or {}),
        "last_report": dict(item.last_report or {}) if item.last_report else {},
        "resumable": str(item.state or "") in RESUMABLE_STATES and resume_kind in ("chat_run", "schedule_run"),
        "resume_kind": resume_kind,
        "mandate": (
            {
                "id": str(mandate.id),
                "strength": str(mandate.strength or ""),
                "scope": str(mandate.scope or ""),
                "policy_version": str(mandate.policy_version or ""),
                "matched_rules": list(mandate.matched_rules or []),
                "consequence": str(mandate.consequence or ""),
                "tool_name": str(mandate.tool_name or ""),
                "expires_at": _iso(mandate.expires_at),
                "revoked_at": _iso(mandate.revoked_at),
            }
            if mandate is not None
            else None
        ),
        "events": [
            {
                "event_type": str(event.event_type or ""),
                "from_state": str(event.from_state or ""),
                "to_state": str(event.to_state or ""),
                "reason": str(event.reason or ""),
                "actor_type": str(event.actor_type or ""),
                "created_at": _iso(event.created_at),
            }
            for event in (events or [])
        ],
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
        "ended_at": _iso(item.ended_at),
    }


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    async def _resolve():
        from app.http import asgi_app as a
        from internal.service.work_item_service import WorkItemService

        account, err = await a._resolve_account()
        if err is not None:
            return None, None, err
        return account, a._get_service(WorkItemService), None

    @quart_app.get("/work-items")
    async def async_work_item_list() -> Response:
        from app.http import asgi_app as a
        from internal.service.work_item_service import NEEDS_PERSON_STATES, WORK_ITEM_STATES

        account, service, err = await _resolve()
        if err is not None:
            return err
        state = str(request.args.get("state") or "needs_person").strip()
        page = max(1, int(request.args.get("page") or 1))
        page_size = min(max(int(request.args.get("page_size") or 20), 1), 100)
        if state == "all":
            items, total = await a._to_thread(
                service.list_for_account, account.id, page=page, page_size=page_size
            )
        elif state == "needs_person":
            items, total = await a._to_thread(
                service.list_needs_person, account.id, page=page, page_size=page_size
            )
        elif state in WORK_ITEM_STATES:
            items, total = await a._to_thread(
                service.list_for_account,
                account.id,
                states=(state,),
                page=page,
                page_size=page_size,
            )
        else:
            return a._json_resp(
                code="fail",
                message="state 仅支持 all / needs_person / 工作项状态",
                data={"states": list(WORK_ITEM_STATES), "needs_person": list(NEEDS_PERSON_STATES)},
                status=400,
            )
        return a._ok(
            {
                "items": [_serialize(item) for item in items],
                "total": total,
                "page": page,
                "page_size": page_size,
            }
        )

    @quart_app.get("/work-items/needs-person/count")
    async def async_work_item_needs_person_count() -> Response:
        from app.http import asgi_app as a

        account, service, err = await _resolve()
        if err is not None:
            return err
        _items, total = await a._to_thread(
            service.list_needs_person, account.id, page=1, page_size=1
        )
        return a._ok({"count": total})

    @quart_app.get("/work-items/<uuid:work_item_id>")
    async def async_work_item_detail(work_item_id) -> Response:
        from app.http import asgi_app as a
        from internal.exception import NotFoundException

        account, service, err = await _resolve()
        if err is not None:
            return err
        try:
            item = await a._to_thread(service.get_for_account, work_item_id, account.id)
            mandate = await a._to_thread(service.get_mandate, work_item_id)
            events = await a._to_thread(service.events, work_item_id, 30)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        return a._ok(_serialize(item, mandate=mandate, events=events))

    @quart_app.post("/work-items/<uuid:work_item_id>/resume")
    async def async_work_item_resume(work_item_id) -> Response:
        from app.http import asgi_app as a
        from internal.exception import FailException, NotFoundException

        account, service, err = await _resolve()
        if err is not None:
            return err
        try:
            result = await a._to_thread(service.resume, work_item_id, account.id)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except FailException as exc:
            return a._json_resp(code="fail", message=str(exc), data={}, status=409)
        return a._ok(result)

    @quart_app.post("/work-items/<uuid:work_item_id>/cancel")
    async def async_work_item_cancel(work_item_id) -> Response:
        from app.http import asgi_app as a
        from internal.exception import FailException, NotFoundException

        account, service, err = await _resolve()
        if err is not None:
            return err
        body = await request.get_json(force=True, silent=True) or {}
        try:
            result = await a._to_thread(
                service.cancel,
                work_item_id,
                account.id,
                str(body.get("reason") or "用户取消"),
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except FailException as exc:
            return a._json_resp(code="fail", message=str(exc), data={}, status=409)
        return a._ok(result)
