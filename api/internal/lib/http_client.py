"""统一 HTTP 抓取客户端（工具层唯一网络出口）。

解决 ``urllib`` 的两个固有缺口：

1. ``timeout`` 只约束单次 socket 读写；服务器「每 N 秒吐 1 字节」的慢速响应可以
   无限期拖着（2026-11-25 ``web_extract`` 卡 12h 的直接原因）；
2. DNS 解析 ``socket.getaddrinfo`` 没有 timeout，容器 DNS 异常会永久阻塞。

本模块提供「DNS 限时 + 整次调用总 deadline + 分块读取 + 响应大小上限」。工具应优先
用 ``fetch_bytes/fetch_text/fetch_json``，不要直接 ``urlopen``。SSRF 白名单仍由调用方
按业务决定（本地 render/worker 需要访问 localhost，不能在这里一刀切拒绝）。
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any

DNS_TIMEOUT_SECONDS = 3.0
DEFAULT_TOTAL_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024


class HttpFetchError(RuntimeError):
    """统一抓取失败；``timeout=True`` 表示总 deadline/DNS 超时。"""

    def __init__(self, message: str, *, timeout: bool = False, status: int | None = None):
        self.timeout = timeout
        self.status = status
        super().__init__(message)


def resolve_host_ips(host: str, timeout: float = DNS_TIMEOUT_SECONDS) -> tuple[set[str] | None, str]:
    """限时 DNS 解析。返回 (ips, error)；超时 ips=None。"""
    result: dict[str, Any] = {}
    done = threading.Event()

    def _worker() -> None:
        try:
            result["ips"] = {item[4][0] for item in socket.getaddrinfo(host, None)}
        except OSError as exc:
            result["error"] = str(exc)
        finally:
            done.set()

    threading.Thread(target=_worker, name="http-dns", daemon=True).start()
    if not done.wait(max(0.05, float(timeout))):
        return None, "域名解析超时"
    if "error" in result:
        return None, "域名无法解析"
    return result.get("ips") or set(), ""


def fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_total: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    deadline: float | None = None,
    method: str = "GET",
    data: bytes | None = None,
    allow_http_errors: bool = False,
) -> tuple[bytes, dict[str, str], int]:
    """抓取 URL，返回 (body, headers, status)。

    ``deadline`` 是绝对 monotonic 时间；与 ``timeout_total`` 取较小者。
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").strip()
    if host:
        ips, error = resolve_host_ips(host)
        if ips is None:
            raise HttpFetchError(error or "域名解析失败", timeout=True)

    now = time.monotonic()
    effective_deadline = now + max(0.1, float(timeout_total))
    if deadline is not None:
        effective_deadline = min(effective_deadline, float(deadline))
    if effective_deadline <= now:
        raise HttpFetchError("HTTP 抓取超时", timeout=True)

    request = urllib.request.Request(
        url,
        method=str(method or "GET").upper(),
        data=data,
        headers=headers or {},
    )
    remaining = effective_deadline - time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=max(1.0, remaining)) as response:
            status = int(getattr(response, "status", 200) or 200)
            response_headers = {
                str(key): str(value) for key, value in (response.headers.items() if response.headers else [])
            }
            body = bytearray()
            while True:
                remaining = effective_deadline - time.monotonic()
                if remaining <= 0:
                    raise HttpFetchError("HTTP 抓取超时", timeout=True)
                chunk = response.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise HttpFetchError(f"响应超过大小上限（{max_bytes} bytes）")
            return bytes(body), response_headers, status
    except urllib.error.HTTPError as exc:
        if allow_http_errors:
            body = exc.read()
            headers = {
                str(key): str(value)
                for key, value in (exc.headers.items() if exc.headers else [])
            }
            return body, headers, int(exc.code)
        raise HttpFetchError(
            f"HTTP {exc.code}: {exc.reason}", status=int(exc.code)
        ) from exc
    except HttpFetchError:
        raise
    except (TimeoutError, socket.timeout) as exc:
        raise HttpFetchError("HTTP 抓取超时", timeout=True) from exc
    except Exception as exc:  # noqa: BLE001 - 统一成工具可读错误
        raise HttpFetchError(str(exc)) from exc


def fetch_text(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_total: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    deadline: float | None = None,
    encoding: str = "utf-8",
    method: str = "GET",
    data: bytes | None = None,
) -> tuple[str, dict[str, str], int]:
    body, response_headers, status = fetch_bytes(
        url,
        headers=headers,
        timeout_total=timeout_total,
        max_bytes=max_bytes,
        deadline=deadline,
        method=method,
        data=data,
    )
    return body.decode(encoding, errors="replace"), response_headers, status


def fetch_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout_total: float = DEFAULT_TOTAL_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    deadline: float | None = None,
    method: str = "GET",
    data: bytes | None = None,
) -> tuple[Any, dict[str, str], int]:
    text, response_headers, status = fetch_text(
        url,
        headers=headers,
        timeout_total=timeout_total,
        max_bytes=max_bytes,
        deadline=deadline,
        method=method,
        data=data,
    )
    try:
        return json.loads(text), response_headers, status
    except json.JSONDecodeError as exc:
        raise HttpFetchError(f"响应不是合法 JSON: {exc}") from exc
