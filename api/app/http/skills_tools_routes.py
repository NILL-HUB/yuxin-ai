"""技能与工具路由模块（从 asgi_app.py 拆分）：/builtin-tools、/skills/*、/api-tools/* 的**只读**端点。

写端点（skills enable/disable/sync/rollback、api-tools 创建/导入/更新/删除/图标）已于
2026-10-11 移除——这些是平台（admin）职责，C 端用户只浏览与使用（详见
docs/prd/modules/01-agent-tool-pool.md §10.6）。
"""
from dataclasses import asdict
from types import SimpleNamespace

from quart import Response, request

from app.http import support as _support
from app.http.support import (
    _field,
    _int_arg,
    _ok,
    _resolve_account,
    _to_thread,
)

_registered = False

# 内置工具提供商未配置图标时的兜底图标（中性线条，避免 <img> 拿到空响应显示裂图）。
# 44 个提供商里有 27 个没有自带图标，空 body 的 200 响应在浏览器里等同裂图。
_DEFAULT_PROVIDER_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
    '<rect width="40" height="40" rx="8" fill="#EEF2FF"/>'
    '<path d="M12 26h16M12 20h10M12 14h16" stroke="#6366F1" stroke-width="2.4" '
    'stroke-linecap="round"/>'
    "</svg>"
).encode("utf-8")


def _get_service(cls):
    return _support._get_service(cls)


def register_routes(quart_app):
    global _registered
    if _registered:
        return
    _registered = True

    @quart_app.get("/builtin-tools")
    async def async_get_builtin_tools() -> Response:
        """async 获取全部内置工具信息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        return _ok(await _to_thread(_get_service(BuiltinToolService).get_builtin_tools))

    @quart_app.get("/builtin-tools/<string:provider_name>/tools/<string:tool_name>")
    async def async_get_provider_tool(provider_name, tool_name) -> Response:
        """async 获取指定提供商+工具的信息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        return _ok(
            await _to_thread(
                _get_service(BuiltinToolService).get_provider_tool,
                provider_name,
                tool_name,
            )
        )

    @quart_app.get("/builtin-tools/<string:provider_name>/icon")
    async def async_get_provider_icon(provider_name) -> Response:
        """async 获取提供商图标（返回图片或跳转 URL）。

        icon 为公开静态资源（与 /language-models/<provider>/icon、admin store icon
        一致），免鉴权：<img> 标签请求无法携带 Authorization 头，强制登录会 401 裂图。
        """
        from internal.exception import NotFoundException
        from internal.service import BuiltinToolService

        try:
            icon, mimetype, icon_url = await _to_thread(
                _get_service(BuiltinToolService).get_provider_icon, provider_name
            )
        except NotFoundException:
            # 未配置图标的提供商：统一返回兜底 SVG，而不是让 <img> 拿到 JSON 错误体裂图
            return Response(_DEFAULT_PROVIDER_ICON, mimetype="image/svg+xml")
        if icon_url:
            return Response("", status=302, headers={"Location": icon_url})
        if not icon:
            return Response(_DEFAULT_PROVIDER_ICON, mimetype="image/svg+xml")
        return Response(icon, mimetype=mimetype or "image/png")

    @quart_app.get("/builtin-tools/categories")
    async def async_get_categories() -> Response:
        """async 获取全部内置提供商分类。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.service import BuiltinToolService

        return _ok(await _to_thread(_get_service(BuiltinToolService).get_categories))

    @quart_app.get("/skills/categories")
    async def async_get_skill_categories() -> Response:
        """async 获取技能分类统计。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.skill_schema import GetSkillsCategoriesResp
        from internal.service.skill_service import SkillService

        return _ok(
            GetSkillsCategoriesResp().dump(
                await _to_thread(
                    _get_service(SkillService).get_skill_categories,
                    owner_account_id=getattr(account, "id", None),
                )
            )
        )

    @quart_app.get("/skills")
    async def async_get_skills_with_page() -> Response:
        """async 获取技能包分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
            category=_field(request.args.get("category"), None),
        )
        skills, paginator = await _to_thread(
            _get_service(SkillService).get_skill_packages_with_page,
            req,
            owner_account_id=getattr(account, "id", None),
        )
        resp = SkillPackageResp(many=True)
        return _ok({"list": resp.dump(skills), "paginator": asdict(paginator)})

    @quart_app.get("/skills/<uuid:skill_id>")
    async def async_get_skill_package(skill_id) -> Response:
        """async 获取技能包详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillPackageResp
        from internal.service.skill_service import SkillService

        skill_package = await _to_thread(
            _get_service(SkillService).get_skill_package,
            skill_id,
            owner_account_id=getattr(account, "id", None),
        )
        return _ok(SkillPackageResp().dump(skill_package))

    @quart_app.get("/skills/<uuid:skill_id>/icon")
    async def async_get_skill_package_icon(skill_id) -> Response:
        """async 获取技能包图标。

        与 builtin-tools / language-models icon 一致，免鉴权（<img> 请求无法带
        Authorization 头，强制登录会 401 裂图）；仅返回公开图标内容，无敏感数据。
        """
        from internal.service.skill_service import SkillService

        icon, mimetype, icon_url = await _to_thread(
            _get_service(SkillService).get_skill_package_icon, skill_id
        )
        if icon_url:
            return Response("", status=302, headers={"Location": icon_url})
        return Response(icon or b"", mimetype=mimetype or "application/octet-stream")

    @quart_app.get("/skills/<uuid:skill_id>/versions")
    async def async_get_skill_package_versions(skill_id) -> Response:
        """async 获取技能包版本历史。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.skill_schema import SkillVersionResp
        from internal.service.skill_service import SkillService

        versions = await _to_thread(
            _get_service(SkillService).get_skill_package_versions, skill_id
        )
        return _ok({"list": SkillVersionResp(many=True).dump(versions)})

    @quart_app.get("/api-tools")
    async def async_get_api_tool_providers_with_page() -> Response:
        """async 获取 API 工具提供者分页列表。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.api_tool_schema import GetApiToolProvidersWithPageResp
        from internal.service import ApiToolService

        req = SimpleNamespace(
            current_page=_field(_int_arg("current_page", 1), 1),
            page_size=_field(_int_arg("page_size", 20), 20),
            search_word=_field(request.args.get("search_word"), None),
        )
        providers, paginator = await _to_thread(
            _get_service(ApiToolService).get_api_tool_providers_wiith_page,
            req,
            account,
        )
        resp = GetApiToolProvidersWithPageResp(many=True)
        return _ok({"list": resp.dump(providers), "paginator": asdict(paginator)})

    @quart_app.get("/api-tools/<uuid:provider_id>")
    async def async_get_api_tool_provider(provider_id) -> Response:
        """async 获取 API 工具提供者原始信息。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.api_tool_schema import GetApiToolProviderResp
        from internal.service import ApiToolService

        provider = await _to_thread(
            _get_service(ApiToolService).get_api_tool_provider, provider_id, account
        )
        return _ok(GetApiToolProviderResp().dump(provider))

    @quart_app.get("/api-tools/<uuid:provider_id>/tools/<string:tool_name>")
    async def async_get_api_tool(provider_id, tool_name) -> Response:
        """async 获取指定提供者+工具名详情。"""
        account, err = await _resolve_account()
        if err is not None:
            return err

        from internal.schema.api_tool_schema import GetApiToolResp
        from internal.service import ApiToolService

        api_tool = await _to_thread(
            _get_service(ApiToolService).get_api_tool, provider_id, tool_name, account
        )
        return _ok(GetApiToolResp().dump(api_tool))

