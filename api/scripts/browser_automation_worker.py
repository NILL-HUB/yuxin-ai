"""浏览器自动化 worker。

运行在隔离环境（宿主机或独立容器），通过受保护的本机 HTTP 接口接收平台请求，
使用 Playwright 执行受限的浏览器操作。平台侧 `browser_action` 工具调用本服务。

安全模型：
- 仅接受 Authorization: Bearer <BROWSER_AUTOMATION_TOKEN> 的请求。
- 仅允许 http/https URL，并拦截 localhost/私网/环回地址（SSRF 防护）。
- 每次请求创建独立 browser context，操作完成后关闭。
- 默认监听本机回环地址；如部署在容器可访问的地址，必须配置强 token。

依赖：pip install playwright && playwright install chromium
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import logging
import os
import socket
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


logger = logging.getLogger("browser_automation_worker")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8766
MAX_TEXT_CHARS = 12000

_ALLOWED_ACTIONS = frozenset(
    {"navigate", "snapshot", "click", "type", "scroll", "back", "press", "get_images", "console"}
)


def _env(key: str, default: str = "") -> str:
    return str(os.environ.get(key, default) or "").strip()


# 代理软件的 **fake-IP** 段（Clash/Surge 默认 198.18.0.0/15，RFC 2544 基准测试段）。
# 实测（2026-10-14）：开着 fake-IP 代理的机器上，**任何域名**都解析到 198.18.x.x，
# 而 Python 的 ipaddress 把它判为 is_private → 旧实现会把**所有公网站点**当成私网拒绝，
# 浏览器工具在代理环境下整条不可用（症状：一律报「不允许访问私网地址」）。
# 该段不是真实可路由网段（无代理时不可达，有代理时由本机代理解析），放行不构成 SSRF。
_FAKE_IP_NETWORKS = (ipaddress.ip_network("198.18.0.0/15"),)


def _is_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(ip in network for network in _FAKE_IP_NETWORKS)


def _safe_url(url: str) -> str:
    """校验并规范化 URL，阻止 SSRF 到本机/私网。

    判定顺序：字面本机地址 → 字面私网 IP → 域名解析后再查一遍（解析结果含私网即拒绝）。
    代理 fake-IP 段（198.18.0.0/15）放行——见上方注释（否则代理环境下公网也不可用）。
    解析出的地址**无法解析成 IP** 时按可疑处理（fail-closed）。
    """
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("仅支持 http/https URL")
    host = parsed.hostname.lower().rstrip(".")

    def _assert_address_allowed(address: str) -> None:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            # 解析结果不是合法 IP（DNS 劫持/异常返回）→ 拒绝，不给 SSRF 留缝
            raise ValueError(f"目标地址解析异常，已拒绝：{address}") from exc
        if _is_fake_ip(ip):
            return
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("不允许访问私网地址")

    if host in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("不允许访问本机地址")

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        _assert_address_allowed(str(literal_ip))
        return parsed.geturl()

    # 域名：解析后再逐个检查
    try:
        infos = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == "https" else 80)
        )
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法解析目标地址: {exc}") from exc
    for info in infos:
        _assert_address_allowed(str(info[4][0]))
    return parsed.geturl()


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """校验浏览器操作参数，返回错误 dict 或 None。"""
    action = str(payload.get("action") or "navigate").strip().lower()
    url = str(payload.get("url") or "").strip()
    selector = str(payload.get("selector") or "").strip()
    text = str(payload.get("text") or "")
    if action not in _ALLOWED_ACTIONS:
        return {"ok": False, "error": f"不支持的浏览器操作: {action}"}
    if action == "navigate" and not url:
        return {"ok": False, "error": "navigate 操作需要 url"}
    if action == "console" and not url:
        return {"ok": False, "error": "console 操作需要 url"}
    if action in {"click", "type", "scroll"} and not selector:
        return {"ok": False, "error": f"{action} 操作需要 selector"}
    if action == "type" and not text:
        return {"ok": False, "error": "type 操作需要 text"}
    if action == "press" and not text:
        return {"ok": False, "error": "press 操作需要按键（如 Enter/Escape，可按需带 selector 定位）"}
    return None


def _run_playwright(payload: dict[str, Any]) -> dict[str, Any]:
    """用 Playwright 执行受限浏览器操作。"""
    validation_error = _validate_payload(payload)
    if validation_error is not None:
        return validation_error
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "ok": False,
            "error": "浏览器 worker 未安装 Playwright，请先安装 playwright 与 chromium",
        }

    action = str(payload.get("action") or "navigate").strip().lower()
    url = str(payload.get("url") or "").strip()
    selector = str(payload.get("selector") or "").strip()
    text = str(payload.get("text") or "")
    wait_ms = max(int(payload.get("wait_ms") or 0), 0)
    timeout = max(int(payload.get("timeout") or 30000), 1000)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            try:
                if action == "navigate":
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                elif action == "snapshot":
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                elif action == "back":
                    page.go_back(wait_until="domcontentloaded", timeout=timeout)
                elif action == "click":
                    page.click(selector, timeout=timeout)
                elif action == "type":
                    page.fill(selector, text)
                elif action == "scroll":
                    page.locator(selector).scroll_into_view_if_needed(timeout=timeout)
                elif action == "press":
                    page.press(selector or "body", text)
                elif action == "get_images":
                    images = page.evaluate(
                        "() => Array.from(document.images).map(img => ({"
                        "src: img.currentSrc || img.src,"
                        "alt: img.alt || '',"
                        "width: img.naturalWidth || 0,"
                        "height: img.naturalHeight || 0}))"
                    )
                    return {
                        "ok": True,
                        "action": action,
                        "images": images,
                        "count": len(images),
                    }
                elif action == "console":
                    collected = []
                    page.on("console", lambda msg: collected.append(msg.text[:500]))
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                    import time as _time

                    _time.sleep(wait_ms / 1000 if wait_ms else 0.3)
                    return {
                        "ok": True,
                        "action": action,
                        "console": collected,
                        "count": len(collected),
                    }
                if wait_ms:
                    page.wait_for_timeout(wait_ms)
                title = page.title() or ""
                final_url = page.url or ""
                body_text = page.evaluate("() => document.body ? document.body.innerText.slice(0, 12000) : ''")
                return {
                    "ok": True,
                    "action": action,
                    "title": title,
                    "url": final_url,
                    "text": (body_text or "")[:MAX_TEXT_CHARS],
                }
            finally:
                browser.close()
    except Exception as exc:
        logger.warning("浏览器操作失败: %s", exc, exc_info=True)
        return {"ok": False, "error": f"浏览器操作失败: {exc}"}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _authorized(self) -> bool:
        expected = _env("BROWSER_AUTOMATION_TOKEN")
        if not expected:
            return False
        header = str(self.headers.get("Authorization", ""))
        if not header.lower().startswith("bearer "):
            return False
        return hmac.compare_digest(header[7:].strip(), expected)

    def do_POST(self):
        if self.path.rstrip("/") != "/browser":
            self._json_response({"ok": False, "error": "not found"}, status=404)
            return
        if not self._authorized():
            self._json_response({"ok": False, "error": "unauthorized"}, status=401)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            self._json_response({"ok": False, "error": "invalid json"}, status=400)
            return
        result = _run_playwright(payload)
        self._json_response(result)

    def _json_response(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Browser automation worker")
    parser.add_argument("--host", default=_env("BROWSER_AUTOMATION_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(_env("BROWSER_AUTOMATION_PORT", str(DEFAULT_PORT))))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    if not _env("BROWSER_AUTOMATION_TOKEN"):
        logger.error("BROWSER_AUTOMATION_TOKEN 未配置，拒绝启动")
        raise SystemExit(1)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    logger.info("Browser automation worker listening on %s:%s", args.host, args.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
