"""素材封面路由（工作台可视化用）：`GET /documents/<document_id>/poster`。

用途：出片草稿时间轴等需要素材缩略图（用户 2026-10-16：「时间轴只有小钰看得懂」
——纯色数据条升级为画面轨道）。视频抽首帧（ffmpeg 直读签名 URL）、图片直返原图，
磁盘缓存二次秒回；归属校验在服务层（knowledge_base + document 双重校验）。

- GET /documents/<document_id>/poster?at=<秒>
  → image/jpeg | image/png …（音频等不可视类型返回 400 可读错误）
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

    @quart_app.get("/documents/<document_id>/poster")
    async def async_document_poster(document_id) -> Response:
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service import DocumentPosterService

        service = a._get_service(DocumentPosterService)
        at = request.args.get("at", "")
        try:
            content, mime = await a._to_thread(
                service.get_or_render_poster,
                account=account,
                document_id=document_id,
                at_sec=at,
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        response = Response(content, mimetype=mime)
        # 封面内容不可变（同一素材同一时间点）：允许浏览器长缓存，减负
        response.headers["Cache-Control"] = "private, max-age=86400"
        return response

    @quart_app.get("/documents/<document_id>/play-url")
    async def async_document_play_url(document_id) -> Response:
        """素材可播放直链（签名 URL）——时间轴预览播放器用。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service import DocumentPosterService

        service = a._get_service(DocumentPosterService)
        try:
            payload = await a._to_thread(
                service.get_playback_url, account=account, document_id=document_id
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        return a._ok(payload)

    @quart_app.get("/documents/<document_id>/poster-strip")
    async def async_document_poster_strip(document_id) -> Response:
        """片段多帧胶片条（时间轴块底图）：?start=<秒>&duration=<秒>。"""
        from app.http import asgi_app as a

        account, err = await a._resolve_account()
        if err is not None:
            return err
        from internal.exception import NotFoundException, ValidateErrorException
        from internal.service import DocumentPosterService

        service = a._get_service(DocumentPosterService)
        try:
            content, mime = await a._to_thread(
                service.get_or_render_strip,
                account=account,
                document_id=document_id,
                start_sec=request.args.get("start", ""),
                duration_sec=request.args.get("duration", ""),
            )
        except NotFoundException as exc:
            return a._json_resp(code="not_found", message=str(exc), data={}, status=404)
        except ValidateErrorException as exc:
            return a._json_resp(code="validate_error", message=str(exc), data={}, status=400)
        response = Response(content, mimetype=mime)
        response.headers["Cache-Control"] = "private, max-age=86400"
        return response
