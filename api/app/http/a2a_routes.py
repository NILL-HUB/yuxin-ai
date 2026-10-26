"""A2A v1.0 HTTP 端点。

- `GET /.well-known/agent-card.json`：Agent Card 发现
- `POST /a2a`：JSON-RPC 2.0（message/send、tasks/get）

`/a2a` 是协议端点：响应体必须是**裸 JSON-RPC 对象**（jsonrpc/id/result|error），
不得套业务信封（{code,message,data}），否则标准 A2A 客户端无法解析。
业务路由的错误结构不受影响。

支持 Bearer token 可选鉴权（`A2A_API_TOKEN` 配置后启用）。
"""

import json
from typing import Any, AsyncGenerator

from quart import Response, request

from app.http import support as _support
from app.http.support import _json_resp


def _get_service(cls):
    return _support._get_service(cls)


def _jsonrpc_response(payload: dict, status: int = 200) -> Response:
    """裸 JSON-RPC 响应（/a2a 唯一出口，禁止再用 _ok 包裹）。"""
    return Response(
        json.dumps(payload, ensure_ascii=False, default=str),
        mimetype="application/json",
        status=status,
    )


def _jsonrpc_error(code: int, message: str, req_id=None, status: int = 200) -> Response:
    return _jsonrpc_response(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        status=status,
    )


def _token_enabled() -> bool:
    import os

    return bool(str(os.getenv("A2A_API_TOKEN") or "").strip())


def _authorized() -> bool:
    import hmac
    import os

    expected = str(os.getenv("A2A_API_TOKEN") or "").strip()
    if not expected:
        return True
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(header[7:].strip(), expected)


def register_routes(quart_app):
    from internal.service.a2a_gateway_service import A2AGatewayService

    @quart_app.get("/.well-known/agent-card.json")
    async def a2a_agent_card():
        if _token_enabled() and not _authorized():
            return _json_resp(code="unauthorized", message="unauthorized", status=401)
        from app.http import asgi_app as a

        service = a._get_service(A2AGatewayService)
        base_url = str(request.host_url or "").rstrip("/")
        card = service.get_agent_card(base_url=base_url)
        return Response(
            json.dumps(card, ensure_ascii=False, indent=2),
            mimetype="application/json",
        )

    @quart_app.post("/a2a")
    async def a2a_jsonrpc():
        if _token_enabled() and not _authorized():
            return _jsonrpc_error(-32000, "unauthorized", None, status=401)
        from app.http import asgi_app as a

        # 自行解析原始 body：/a2a 已从全局 JSON 对象守卫豁免，这里必须区分
        # 「JSON 语法错误（-32700）」与「合法 JSON 但不是对象（-32600）」。
        raw = await request.get_data()
        if not raw or not raw.strip():
            return _jsonrpc_error(-32700, "Parse error: empty body", None, status=400)
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return _jsonrpc_error(-32700, "Parse error", None, status=400)
        if not isinstance(body, dict):
            return _jsonrpc_error(-32600, "Invalid Request: payload must be an object", None)
        req_id = body.get("id")
        if body.get("jsonrpc") != "2.0":
            return _jsonrpc_error(-32600, "Invalid Request: jsonrpc must be '2.0'", req_id)
        method = body.get("method")
        if not isinstance(method, str) or not method:
            return _jsonrpc_error(-32600, "Invalid Request: method is required", req_id)
        params = body.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return _jsonrpc_error(-32602, "Invalid params", req_id)

        service = a._get_service(A2AGatewayService)
        handlers = {
            "message/send": service.handle_message_send,
            "tasks/get": service.handle_tasks_get,
            "tasks/cancel": service.handle_tasks_cancel,
        }
        if method == "message/stream":
            return await _a2a_message_stream(service, req_id, params)
        handler = handlers.get(method)
        if handler is None:
            return _jsonrpc_error(-32601, f"method not found: {method}", req_id)
        # 网关服务已返回完整 JSON-RPC 对象，直接透传（不再套业务信封）。
        result = await a._to_thread(handler, req_id, params)
        return _jsonrpc_response(result)


async def _a2a_message_stream(service, req_id, params):
    """A2A v1.0 message/stream：SSE 返回 statusUpdate + 最终 message。"""

    async def _stream() -> AsyncGenerator[str, Any]:
        # 先发 WORKING 状态，再委派并返回最终 Task。
        working = {
            "task": {
                "id": "pending",
                "status": {"state": "TASK_STATE_WORKING"},
            }
        }
        yield f"event: statusUpdate\ndata: {json.dumps(working, ensure_ascii=False)}\n\n"

        response = await _support._to_thread(
            service.handle_message_stream, req_id, params
        )
        if response.get("error"):
            payload = {
                "task": {
                    "id": "failed",
                    "status": {
                        "state": "TASK_STATE_FAILED",
                        "message": {"role": "ROLE_AGENT", "parts": [{"text": str(response["error"])}]},
                    },
                }
            }
            yield f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            return
        result = response.get("result") or {}
        task = result.get("task") or {}
        payload = {"task": task}
        yield f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return _support._sse_stream_response(_stream())
