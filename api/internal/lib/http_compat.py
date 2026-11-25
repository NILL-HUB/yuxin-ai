"""``requests`` 兼容层（工具层统一网络出口）。

内置工具历史上大量使用 ``requests.get/post/Session``。直接替换成 ``fetch_bytes`` 需要
逐文件改错误处理；本模块提供**最小 requests 兼容面**（get/post/request/Session/
Response/HTTPError/Timeout/RequestException），内部走 ``http_client.fetch_bytes``，
从而让所有工具一次获得：

- DNS 限时；
- 整次请求总 deadline（而非单次 socket timeout）；
- 响应大小上限；
- 统一的超时异常类型。

只实现工具实际用到的能力，不做通用 requests 替代。新工具应直接用 ``http_client``。
"""
from __future__ import annotations

import json as _json
from typing import Any
from urllib.parse import urlencode

from internal.lib.http_client import HttpFetchError, fetch_bytes

DEFAULT_MAX_BYTES = 50 * 1024 * 1024


class RequestException(RuntimeError):
    def __init__(self, message: str = "", *, response: "Response | None" = None):
        self.response = response
        super().__init__(message)


class Timeout(RequestException):
    pass


class HTTPError(RequestException):
    pass


class _ExceptionsNamespace:
    Timeout = Timeout
    HTTPError = HTTPError
    RequestException = RequestException


exceptions = _ExceptionsNamespace()


class _CaseInsensitiveDict(dict):
    def __init__(self, data: dict[str, str] | None = None):
        super().__init__()
        for key, value in (data or {}).items():
            self[str(key)] = str(value)

    def _key(self, key: Any) -> Any:
        if not isinstance(key, str):
            return key
        for existing in self.keys():
            if str(existing).lower() == key.lower():
                return existing
        return key

    def get(self, key: Any, default: Any = None) -> Any:
        return super().get(self._key(key), default)

    def __getitem__(self, key: Any) -> Any:
        return super().__getitem__(self._key(key))

    def __contains__(self, key: object) -> bool:
        return super().__contains__(self._key(key))


class Response:
    def __init__(
        self,
        *,
        content: bytes,
        status_code: int,
        headers: dict[str, str] | None,
        url: str,
    ):
        self.content = content
        self.status_code = int(status_code)
        self.headers = _CaseInsensitiveDict(headers)
        self.url = url
        self.encoding = "utf-8"

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self) -> Any:
        return _json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise HTTPError(f"HTTP {self.status_code}", response=self)


def _timeout_total(timeout: Any, default: float = 30.0) -> float:
    if timeout is None:
        return default
    if isinstance(timeout, (tuple, list)):
        values = [float(v) for v in timeout if isinstance(v, (int, float))]
        return max(values) if values else default
    try:
        return max(0.1, float(timeout))
    except (TypeError, ValueError):
        return default


def request(
    method: str,
    url: str,
    *,
    params: Any = None,
    data: Any = None,
    json: Any = None,
    headers: dict[str, str] | None = None,
    timeout: Any = 30,
    max_bytes: int = DEFAULT_MAX_BYTES,
    **_kwargs: Any,
) -> Response:
    query = urlencode(params, doseq=True) if params else ""
    if query:
        url = f"{url}{'&' if '?' in url else '?'}{query}"

    body: bytes | None = None
    final_headers = dict(headers or {})
    if json is not None:
        body = _json.dumps(json, ensure_ascii=False, default=str).encode("utf-8")
        final_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    elif isinstance(data, dict):
        body = urlencode(data, doseq=True).encode("utf-8")
        final_headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")
    elif isinstance(data, str):
        body = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        body = bytes(data)

    try:
        content, response_headers, status = fetch_bytes(
            url,
            headers=final_headers,
            timeout_total=_timeout_total(timeout),
            max_bytes=max_bytes,
            method=str(method or "GET").upper(),
            data=body,
            allow_http_errors=True,
        )
    except HttpFetchError as exc:
        if exc.timeout:
            raise Timeout(str(exc)) from exc
        raise RequestException(str(exc)) from exc
    return Response(
        content=content,
        status_code=status,
        headers=response_headers,
        url=url,
    )


def get(url: str, **kwargs: Any) -> Response:
    return request("GET", url, **kwargs)


def post(url: str, **kwargs: Any) -> Response:
    return request("POST", url, **kwargs)


def put(url: str, **kwargs: Any) -> Response:
    return request("PUT", url, **kwargs)


def patch(url: str, **kwargs: Any) -> Response:
    return request("PATCH", url, **kwargs)


def delete(url: str, **kwargs: Any) -> Response:
    return request("DELETE", url, **kwargs)


class Session:
    def __init__(self, **_kwargs: Any):
        self.headers: dict[str, str] = {}

    def request(self, method: str, url: str, **kwargs: Any) -> Response:
        merged = dict(self.headers)
        merged.update(kwargs.pop("headers", None) or {})
        return request(method, url, headers=merged, **kwargs)

    def get(self, url: str, **kwargs: Any) -> Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Response:
        return self.request("POST", url, **kwargs)

    def close(self) -> None:
        return None

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()


def session() -> Session:
    return Session()
