"""合伙人分身路由：用户端创作/市场/调用 + 管理端审核/能力包。

约定：
- 用户端统一走登录账号；管理端走管理员 token，权限由全局 RBAC 映射到 app:read/app:update。
- 业务错误统一 `{code, message, data}`；分身调用失败返回 400 由前端提示。
"""
from __future__ import annotations

from quart import Response, request

from app.http import support as _support
from app.http.support import _err, _ok, _resolve_account, _to_thread

_registered = False


def _get_service(cls):
    return _support._get_service(cls)


def _get_persona_service():
    from internal.service.persona_service import PersonaService

    return _support._get_service(PersonaService)


def _get_runtime_service():
    from internal.service.persona_runtime_service import PersonaRuntimeService

    return _support._get_service(PersonaRuntimeService)


def _get_capability_service():
    from internal.service.persona_capability_service import PersonaCapabilityService

    return _support._get_service(PersonaCapabilityService)


def _get_skill_service():
    from internal.service.skill_service import SkillService

    return _support._get_service(SkillService)


async def _json_body() -> dict:
    payload = await request.get_json(force=True, silent=True)
    return payload if isinstance(payload, dict) else {}


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    # ------------------------------------------------------------------
    # 用户端
    # ------------------------------------------------------------------
    @quart_app.get("/personas")
    async def persona_list_mine() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        data = await _to_thread(_get_persona_service().list_my, account)
        return _ok({"list": data})

    @quart_app.get("/personas/config")
    async def persona_config() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        service = _get_persona_service()
        cfg = await _to_thread(service.get_config)
        low, high = service._price_range()
        return _ok(
            {
                "enabled": bool(cfg.get("enabled", True)),
                "min_price_credits": low,
                "max_price_credits": high,
                "platform_fee_percent": int(cfg.get("platform_fee_percent", 20) or 0),
                "auto_publish_safe": bool(cfg.get("auto_publish_safe", True)),
            }
        )

    @quart_app.get("/personas/capabilities")
    async def persona_capabilities() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        rows = await _to_thread(_get_capability_service().list_for_user)
        return _ok(
            {
                "list": [
                    {
                        "key": row.key,
                        "name": row.name,
                        "description": row.description,
                        "icon": row.icon,
                        "risk_level": row.risk_level,
                    }
                    for row in rows
                ]
            }
        )

    @quart_app.get("/personas/skills")
    async def persona_skills() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        data = await _to_thread(_get_persona_service().list_my_skills, account)
        return _ok({"list": data})

    @quart_app.get("/personas/skill-packages")
    async def persona_skill_packages() -> Response:
        """创作者可绑定的 Skills（平台技能 + 自己的私有技能）。

        `/skills` 资源管理路径被全局门禁对用户 JWT fail-closed；分身创作入口走
        自己的路径，service 层仍按 owner 可见性过滤，不存在越权面。
        """
        account, err = await _resolve_account()
        if err is not None:
            return err
        from types import SimpleNamespace

        from internal.schema.skill_schema import SkillPackageResp

        req = SimpleNamespace(
            current_page=SimpleNamespace(data=1),
            page_size=SimpleNamespace(data=100),
            search_word=SimpleNamespace(data=None),
            category=SimpleNamespace(data=None),
        )
        skills, _paginator = await _to_thread(
            _get_skill_service().get_skill_packages_with_page,
            req,
            owner_account_id=account.id,
        )
        return _ok({"list": SkillPackageResp(many=True).dump(skills)})

    @quart_app.get("/personas/workflows")
    async def persona_workflows() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        data = await _to_thread(_get_persona_service().list_workflows)
        return _ok({"list": data})

    @quart_app.get("/personas/market")
    async def persona_market() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        try:
            limit = int(request.args.get("limit") or 50)
        except (TypeError, ValueError):
            limit = 50
        data = await _to_thread(
            _get_persona_service().list_market,
            request.args.get("search") or "",
            limit,
        )
        return _ok({"list": data})

    @quart_app.post("/personas/guide")
    async def persona_guide() -> Response:
        """L1 对话式创作：把创作导师问答整理成分身草稿。"""
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        messages = payload.get("messages") or []
        if not isinstance(messages, list):
            return _err("invalid_messages", "messages 必须为数组", 400)
        from internal.service.persona_guide_service import PersonaGuideService

        listing = await _to_thread(
            _support._get_service(PersonaGuideService).generate, account, messages
        )
        detail = await _to_thread(_get_persona_service().get_detail, listing.id, account)
        return _ok(detail)

    @quart_app.post("/personas")
    async def persona_create() -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        if payload.get("source_skill_id"):
            listing = await _to_thread(
                _get_persona_service().create_from_skill,
                account,
                str(payload.get("source_skill_id")),
            )
        else:
            listing = await _to_thread(_get_persona_service().create_draft, account, payload)
        detail = await _to_thread(_get_persona_service().get_detail, listing.id, account)
        return _ok(detail)

    @quart_app.get("/personas/<uuid:persona_id>")
    async def persona_detail(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        detail = await _to_thread(_get_persona_service().get_detail, persona_id, account)
        return _ok(detail)

    @quart_app.patch("/personas/<uuid:persona_id>")
    async def persona_update(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        await _to_thread(_get_persona_service().update_draft, persona_id, account, payload)
        detail = await _to_thread(_get_persona_service().get_detail, persona_id, account)
        return _ok(detail)

    @quart_app.post("/personas/<uuid:persona_id>/preview")
    async def persona_preview(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        result = await _to_thread(
            _get_runtime_service().preview,
            persona_id,
            account,
            str(payload.get("query") or ""),
        )
        return _ok(result)

    @quart_app.post("/personas/<uuid:persona_id>/submit")
    async def persona_submit(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        result = await _to_thread(_get_persona_service().submit, persona_id, account)
        detail = await _to_thread(_get_persona_service().get_detail, persona_id, account)
        return _ok({"submit": result, "persona": detail})

    @quart_app.post("/personas/<uuid:persona_id>/offline")
    async def persona_offline(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        await _to_thread(_get_persona_service().offline, persona_id, account, admin=False)
        detail = await _to_thread(_get_persona_service().get_detail, persona_id, account)
        return _ok(detail)

    @quart_app.post("/personas/<uuid:persona_id>/chat")
    async def persona_chat(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        result = await _to_thread(
            _get_runtime_service().invoke,
            persona_id,
            account,
            str(payload.get("query") or ""),
        )
        return _ok(result)

    @quart_app.post("/personas/<uuid:persona_id>/rating")
    async def persona_rate(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        result = await _to_thread(
            _get_runtime_service().rate,
            str(payload.get("call_id") or ""),
            account,
            int(payload.get("rating") or 0),
        )
        return _ok(result)

    @quart_app.get("/personas/<uuid:persona_id>/versions")
    async def persona_versions(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        data = await _to_thread(_get_persona_service().list_versions, persona_id, account)
        return _ok({"list": data})

    @quart_app.post("/personas/<uuid:persona_id>/rollback")
    async def persona_rollback(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        payload = await _json_body()
        await _to_thread(
            _get_persona_service().rollback,
            persona_id,
            int(payload.get("version") or 0),
            account,
        )
        detail = await _to_thread(_get_persona_service().get_detail, persona_id, account)
        return _ok(detail)

    @quart_app.get("/personas/<uuid:persona_id>/revenue")
    async def persona_revenue(persona_id) -> Response:
        account, err = await _resolve_account()
        if err is not None:
            return err
        data = await _to_thread(_get_persona_service().revenue, persona_id, account)
        return _ok(data)

    # ------------------------------------------------------------------
    # 管理端
    # ------------------------------------------------------------------
    @quart_app.get("/admin/personas")
    async def admin_persona_list() -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        data = await a._to_thread(
            _get_persona_service().list_admin,
            request.args.get("search") or "",
            request.args.get("status") or "all",
        )
        return a._ok({"list": data})

    @quart_app.get("/admin/personas/<uuid:persona_id>")
    async def admin_persona_detail(persona_id) -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        data = await a._to_thread(
            _get_persona_service().get_detail,
            persona_id,
            None,
            admin=True,
        )
        return a._ok(data)

    @quart_app.post("/admin/personas/<uuid:persona_id>/review")
    async def admin_persona_review(persona_id) -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await _json_body()
        admin_id = getattr(operator, "id", None)
        await a._to_thread(
            _get_persona_service().review,
            persona_id,
            decision=str(payload.get("decision") or ""),
            note=str(payload.get("note") or ""),
            admin_id=admin_id,
        )
        data = await a._to_thread(
            _get_persona_service().get_detail,
            persona_id,
            None,
            admin=True,
        )
        return a._ok(data)

    @quart_app.post("/admin/personas/<uuid:persona_id>/offline")
    async def admin_persona_offline(persona_id) -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await _json_body()
        await a._to_thread(
            _get_persona_service().offline,
            persona_id,
            None,
            admin=True,
            note=str(payload.get("note") or ""),
        )
        data = await a._to_thread(
            _get_persona_service().get_detail,
            persona_id,
            None,
            admin=True,
        )
        return a._ok(data)

    @quart_app.get("/admin/personas/config")
    async def admin_persona_config_get() -> Response:
        from app.http import asgi_app as a
        from internal.service.global_control_config_service import GlobalControlConfigService

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        cfg = await a._to_thread(
            GlobalControlConfigService().get_config, "persona"
        )
        return a._ok(cfg)

    @quart_app.patch("/admin/personas/config")
    async def admin_persona_config_update() -> Response:
        from app.http import asgi_app as a
        from internal.service.global_control_config_service import GlobalControlConfigService

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await _json_body()
        cfg = await a._to_thread(
            GlobalControlConfigService().update_config, "persona", payload
        )
        return a._ok(cfg)

    @quart_app.get("/admin/persona-capabilities")
    async def admin_persona_capabilities() -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        rows = await a._to_thread(_get_capability_service().list_all)
        return a._ok({"list": [_get_capability_service().serialize(row) for row in rows]})

    @quart_app.post("/admin/persona-capabilities")
    async def admin_persona_capability_create() -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await _json_body()
        row = await a._to_thread(
            _get_capability_service().upsert, payload
        )
        return a._ok(_get_capability_service().serialize(row))

    @quart_app.patch("/admin/persona-capabilities/<string:key>")
    async def admin_persona_capability_update(key) -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        payload = await _json_body()
        row = await a._to_thread(
            _get_capability_service().upsert, payload, key=key
        )
        return a._ok(_get_capability_service().serialize(row))

    @quart_app.delete("/admin/persona-capabilities/<string:key>")
    async def admin_persona_capability_delete(key) -> Response:
        from app.http import asgi_app as a

        operator, err = await a._resolve_admin_operator()
        if err is not None:
            return err
        await a._to_thread(_get_capability_service().delete, key)
        return a._ok({"deleted": key})
