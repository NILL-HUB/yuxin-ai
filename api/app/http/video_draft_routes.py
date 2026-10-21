"""出片草稿路由（右侧工作台用；与小钰工具同走 VideoDraftService，单一权威）。

- GET    /video-drafts                        草稿列表（?status=&limit=）
- GET    /video-drafts/<draft_id>             草稿详情（含版本历史）
- PATCH  /video-drafts/<draft_id>             路径编辑（{edits, change_summary?}）
- POST   /video-drafts/<draft_id>/render      渲染成片
- POST   /video-drafts/<draft_id>/rollback    回滚到历史版本（{version}）

权限：仅草稿所有者（`owner_account_id`，与 platform_draft 同口径）；他人的草稿一律 404。
"""

import logging

from quart import Response, request

_registered = False

logger = logging.getLogger(__name__)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    async def _resolve_and_service():
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return None, None, err
        from internal.service import VideoDraftService

        return account, a._get_service(VideoDraftService), None

    @quart_app.get("/video-drafts")
    async def async_list_video_drafts() -> Response:
        from app.http import asgi_app as a

        account, service, err = await _resolve_and_service()
        if err is not None:
            return err
        from internal.exception import ValidateErrorException

        status = str(request.args.get("status") or "").strip()
        conversation_id = str(request.args.get("conversation_id") or "").strip()
        try:
            limit = int(request.args.get("limit") or 50)
        except (TypeError, ValueError):
            limit = 50
        try:
            drafts = await a._to_thread(
                service.list_payloads,
                account_id=account.id,
                status=status,
                limit=limit,
                conversation_id=conversation_id or None,
            )
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        return a._ok({"drafts": drafts})

    @quart_app.get("/video-drafts/<draft_id>")
    async def async_get_video_draft(draft_id) -> Response:
        from app.http import asgi_app as a

        account, service, err = await _resolve_and_service()
        if err is not None:
            return err
        from internal.exception import NotFoundException

        def _load():
            row = service.get_owned_row(account_id=account.id, draft_id=draft_id)
            return service.build_payload(row, include_revisions=True)

        try:
            payload = await a._to_thread(_load)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        return a._ok(payload)

    @quart_app.patch("/video-drafts/<draft_id>")
    async def async_patch_video_draft(draft_id) -> Response:
        from app.http import asgi_app as a

        account, service, err = await _resolve_and_service()
        if err is not None:
            return err
        body = await request.get_json(force=True, silent=True) or {}
        edits = body.get("edits")
        if not isinstance(edits, list) or not edits:
            return a._json_resp(
                code="validate_error", message="edits 不能为空", data={}, status=400
            )
        from internal.exception import NotFoundException, ValidateErrorException

        try:
            result = await a._to_thread(
                service.apply_edits,
                account_id=account.id,
                draft_id=draft_id,
                edits=edits,
                edited_by="user",
                change_summary=str(body.get("change_summary") or ""),
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        return a._ok(result)

    @quart_app.post("/video-drafts/<draft_id>/render")
    async def async_render_video_draft(draft_id) -> Response:
        """提交草稿渲染（**异步**：置 rendering + 派发 Celery，立即返回）。

        渲染在用户桌面端执行（分钟级）；前端据返回的 ``draft.status`` 轮询
        ``GET /video-drafts/<id>``，rendering → rendered/failed。
        """
        from app.http import asgi_app as a

        account, service, err = await _resolve_and_service()
        if err is not None:
            return err
        from internal.exception import NotFoundException, ValidateErrorException

        try:
            result = await a._to_thread(service.start_render, account=account, draft_id=draft_id)
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        return a._ok(result)

    @quart_app.post("/video-drafts/<draft_id>/rollback")
    async def async_rollback_video_draft(draft_id) -> Response:
        from app.http import asgi_app as a

        account, service, err = await _resolve_and_service()
        if err is not None:
            return err
        body = await request.get_json(force=True, silent=True) or {}
        from internal.exception import NotFoundException, ValidateErrorException

        try:
            payload = await a._to_thread(
                service.rollback,
                account_id=account.id,
                draft_id=draft_id,
                version=body.get("version"),
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        return a._ok(payload)
