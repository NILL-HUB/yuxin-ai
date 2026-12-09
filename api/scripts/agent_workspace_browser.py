"""工作区容器内的常驻浏览器桥（P2，2026-12-10）。

## 为什么需要它

Manus 的工具集里 shell 与 browser 是**同一个环境**里的两组工具，于是
「shell 下载文件 → 浏览器上传文件」可以串起来。我们的 P0 云端浏览器是
独立 worker：**没有共享文件系统**，下载的文件传不进浏览器。

P2 把浏览器搬进会员的工作区容器：

```
主项目 browser_action
  → AgentWorkspaceService.exec("curl http://127.0.0.1:9222/act ...")
    → 本桥（容器内常驻，Playwright persistent context）
      → /work/.browser-profile（登录态在持久卷，重启不丢）
```

不新开端口映射：daemon 的 `exec` 本身就是通道，容器内只监听 127.0.0.1。

## 登录态

用 `launch_persistent_context(user_data_dir="/work/.browser-profile")`——
cookie、localStorage 全在持久卷里，容器 stop/start 后仍是登录态。
这就是 P0（密文存 DB）在工作区场景下的替代：profile 不出容器。
P0 通道保留给「没有工作区」的用户，降级不报错。

## 文件互通

- `upload_file`：`set_input_files(selector, /work/...)` —— 文件由 shell 下载到 /work
- `download_file`：下载保存到 /work —— 之后可被 shell 处理或上传别处

## 安全

- 只监听 127.0.0.1（容器外不可达；主项目经 daemon exec 调）
- 不读宿主文件：只能看到容器内的 /work 与镜像
- 启动参数禁用扩展与默认浏览器检查，headless

## 线程模型（重要）

Playwright 的**同步 API 绑定创建它的线程**：跨线程调用会直接抛
`There is no current event loop in thread ...` 或 `Playwright connection closed`
（2026-12-10 实测）。所以本服务用**单线程 HTTPServer**（不是 ThreadingHTTPServer），
所有请求串行处理，Playwright 始终在 serve_forever 的线程里。同一会员的浏览器
操作本来就该串行（只有一个 page），排队是正确语义而不是性能缺陷。

## 部署

镜像 `agent-workspace.Dockerfile` 把它复制到 `/opt/agent-tools/` 并在 CMD 里拉起。
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

logger = logging.getLogger("agent_workspace_browser")

DEFAULT_PORT = 9222
DEFAULT_PROFILE = "/work/.browser-profile"
# 空闲多久关闭 chromium（profile 保留）。浏览器常驻会吃 200~400MB 内存，
# 工作区内存 1GB，空闲必须释放。
IDLE_CLOSE_SECONDS = 30 * 60
MAX_TEXT_CHARS = 12000
MAX_ELEMENTS = 60
DEFAULT_TIMEOUT_MS = 10_000

_ALLOWED_ACTIONS = frozenset(
    {
        "navigate",
        "snapshot",
        "click",
        "type",
        "scroll",
        "back",
        "press",
        "get_images",
        "console",
        "screenshot",
        "wait",
        "upload_file",
        "download_file",
        "close",
        "status",
    }
)


class BrowserSession:
    """单个 persistent context 的懒加载封装（进程内唯一）。"""

    def __init__(self, profile_dir: str) -> None:
        self.profile_dir = profile_dir
        self._playwright = None
        self._context = None
        self._page = None
        self._last_used = 0.0
        self._lock = threading.Lock()
        self._console: list[str] = []
        os.makedirs(profile_dir, exist_ok=True)

    # ------------------------------------------------------------------
    def _clear_stale_locks(self) -> None:
        """清理 chromium 的 Singleton 锁文件。

        容器被 `docker stop` 时 chromium 是 SIGKILL，profile 目录里会残留
        SingletonLock/SingletonCookie/SingletonSocket；下一次 launch 会认为
        「profile 已被占用」而启动失败。容器内只有一个 chromium 进程，这几个
        文件可以安全删除（2026-12-10 实测：不清会导致休眠唤醒后浏览器起不来）。
        """
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            try:
                os.remove(os.path.join(self.profile_dir, name))
            except FileNotFoundError:
                continue
            except OSError:
                logger.warning("清理 profile 锁失败 name=%s", name, exc_info=True)

    def _ensure(self):
        if self._context is not None:
            return
        from playwright.sync_api import sync_playwright

        self._clear_stale_locks()
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=self.profile_dir,
            headless=True,
            viewport={"width": 1280, "height": 800},
            args=[
                "--no-sandbox",  # 容器内已 cap-drop ALL，chromium 需此参数启动
                "--disable-dev-shm-usage",
                "--disable-extensions",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
        pages = self._context.pages
        self._page = pages[0] if pages else self._context.new_page()
        self._page.set_default_timeout(DEFAULT_TIMEOUT_MS)
        self._page.on("console", lambda msg: self._console.append(f"{msg.type}: {msg.text}"))
        self._console = self._console[-200:]
        logger.info("浏览器已启动 profile=%s", self.profile_dir)

    def close(self) -> None:
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._playwright and self._playwright.stop(),
        ):
            try:
                closer()
            except Exception:
                logger.warning("关闭浏览器失败", exc_info=True)
        self._context = None
        self._page = None
        self._playwright = None

    def maybe_close_idle(self) -> None:
        if self._context is None:
            return
        if time.time() - self._last_used > IDLE_CLOSE_SECONDS:
            logger.info("浏览器空闲超时，关闭 context（profile 保留）")
            self.close()

    # ------------------------------------------------------------------
    def act(self, payload: dict) -> dict:
        action = str(payload.get("action") or "snapshot").strip().lower()
        if action not in _ALLOWED_ACTIONS:
            return {"ok": False, "error": f"不支持的动作：{action}"}
        with self._lock:
            # 空闲检查放在请求处理线程里做：Playwright 不能被别的线程碰
            self.maybe_close_idle()
            self._last_used = time.time()
            if action == "status":
                return {
                    "ok": True,
                    "running": self._context is not None,
                    "url": self._page.url if self._page else "",
                    "profile_dir": self.profile_dir,
                }
            if action == "close":
                self.close()
                return {"ok": True, "closed": True}
            try:
                self._ensure()
                return self._dispatch(action, payload)
            except Exception as exc:  # noqa: BLE001 - 返回可读错误，不抛栈
                logger.warning("浏览器动作失败 action=%s", action, exc_info=True)
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------
    def _dispatch(self, action: str, payload: dict) -> dict:
        page = self._page
        timeout = int(payload.get("timeout_ms") or DEFAULT_TIMEOUT_MS)

        if action == "navigate":
            url = str(payload.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return {"ok": False, "error": "只允许 http/https URL"}
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            return {"ok": True, "url": page.url, "title": page.title()}

        if action == "snapshot":
            return {"ok": True, **self._snapshot(page)}

        if action == "click":
            selector = str(payload.get("selector") or "").strip()
            if not selector:
                return {"ok": False, "error": "click 缺少 selector"}
            page.click(selector, timeout=timeout)
            return {"ok": True, "url": page.url, **self._snapshot(page, with_elements=False)}

        if action == "type":
            selector = str(payload.get("selector") or "").strip()
            text = str(payload.get("text") or "")
            if not selector:
                return {"ok": False, "error": "type 缺少 selector"}
            page.fill(selector, text, timeout=timeout)
            return {"ok": True}

        if action == "scroll":
            selector = str(payload.get("selector") or "").strip()
            if selector:
                page.locator(selector).scroll_into_view_if_needed(timeout=timeout)
            else:
                page.mouse.wheel(0, int(payload.get("delta_y") or 600))
            return {"ok": True}

        if action == "back":
            page.go_back(wait_until="domcontentloaded", timeout=timeout)
            return {"ok": True, "url": page.url, "title": page.title()}

        if action == "press":
            key = str(payload.get("text") or payload.get("key") or "").strip()
            if not key:
                return {"ok": False, "error": "press 缺少按键名"}
            page.keyboard.press(key)
            return {"ok": True}

        if action == "get_images":
            images = page.eval_on_selector_all(
                "img",
                "els => els.slice(0, 40).map(e => ({src: e.currentSrc || e.src, alt: e.alt || ''}))",
            )
            return {"ok": True, "images": images}

        if action == "console":
            return {"ok": True, "logs": self._console[-50:]}

        if action == "screenshot":
            raw = page.screenshot(full_page=False)
            return {"ok": True, "screenshot_b64": base64.b64encode(raw).decode("ascii")}

        if action == "wait":
            seconds = float(payload.get("seconds") or 1.0)
            page.wait_for_timeout(max(0.0, min(seconds, 30.0)) * 1000)
            return {"ok": True}

        if action == "upload_file":
            selector = str(payload.get("selector") or "").strip()
            path = str(payload.get("path") or "").strip()
            if not selector or not path:
                return {"ok": False, "error": "upload_file 需要 selector 与 path"}
            if not path.startswith("/work/"):
                return {"ok": False, "error": "只能上传 /work 下的文件"}
            if not os.path.exists(path):
                return {"ok": False, "error": f"文件不存在：{path}"}
            page.set_input_files(selector, path, timeout=timeout)
            # 读取 input.files 作为**可靠证据**：headless 下 set_input_files
            # 通过 CDP 注入，不总是派发 change 事件，页面上的预览文案可能不更新
            # （2026-12-10 实测 chosen 仍为 none，但 files 已正确设置）。
            try:
                files = page.eval_on_selector(
                    selector,
                    "el => el.files ? Array.from(el.files).map(f => ({name: f.name, size: f.size})) : []",
                )
            except Exception:
                files = []
            return {"ok": True, "path": path, "files": files}

        if action == "download_file":
            selector = str(payload.get("selector") or "").strip()
            target = str(payload.get("path") or "").strip()
            if not selector or not target:
                return {"ok": False, "error": "download_file 需要 selector 与 path"}
            if not target.startswith("/work/"):
                return {"ok": False, "error": "只能保存到 /work 下"}
            with page.expect_download(timeout=timeout) as info:
                page.click(selector, timeout=timeout)
            download = info.value
            os.makedirs(os.path.dirname(target) or "/work", exist_ok=True)
            download.save_as(target)
            return {"ok": True, "path": target, "suggested_filename": download.suggested_filename}

        return {"ok": False, "error": f"未实现：{action}"}

    def _snapshot(self, page, *, with_elements: bool = True) -> dict:
        text = page.evaluate(
            "() => (document.body && (document.body.innerText || '')) || ''"
        )
        text = str(text or "")
        truncated = len(text) > MAX_TEXT_CHARS
        result: dict[str, Any] = {
            "url": page.url,
            "title": page.title(),
            "text": text[:MAX_TEXT_CHARS],
            "truncated": truncated,
        }
        if with_elements:
            elements = page.evaluate(
                """
                () => {
                  const out = [];
                  const sel = 'input,textarea,select,button,a[href],[role=button]';
                  for (const el of document.querySelectorAll(sel)) {
                    if (out.length >= %d) break;
                    const rect = el.getBoundingClientRect();
                    if (rect.width === 0 && rect.height === 0) continue;
                    const label = (el.innerText || el.value || el.getAttribute('aria-label')
                      || el.getAttribute('placeholder') || el.getAttribute('name') || '').trim();
                    out.push({
                      tag: el.tagName.toLowerCase(),
                      type: (el.getAttribute('type') || '').toLowerCase(),
                      label: label.slice(0, 80),
                      selector_hint: el.id ? `#${el.id}` : '',
                    });
                  }
                  return out;
                }
                """ % MAX_ELEMENTS
            )
            result["elements"] = elements
        return result


class _Handler(BaseHTTPRequestHandler):
    session: BrowserSession

    def log_message(self, fmt, *args):  # noqa: N802
        logger.info("%s - %s", self.address_string(), fmt % args)

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/") not in {"", "/status"}:
            return self._json({"ok": False, "error": "not found"}, 404)
        return self._json(self.session.act({"action": "status"}))

    def do_POST(self):  # noqa: N802
        if self.path.rstrip("/") != "/act":
            return self._json({"ok": False, "error": "not found"}, 404)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            return self._json({"ok": False, "error": "invalid json"}, 400)
        if not isinstance(payload, dict):
            return self._json({"ok": False, "error": "payload must be object"}, 400)
        return self._json(self.session.act(payload))

    def _json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="workspace browser bridge")
    parser.add_argument("--port", type=int, default=int(os.environ.get("WS_BROWSER_PORT") or DEFAULT_PORT))
    parser.add_argument(
        "--profile", default=os.environ.get("WS_BROWSER_PROFILE") or DEFAULT_PROFILE
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    session = BrowserSession(args.profile)
    _Handler.session = session
    # 单线程：Playwright sync API 绑定线程，多线程会崩（见文件头「线程模型」）
    server = HTTPServer(("127.0.0.1", args.port), _Handler)
    logger.info("浏览器桥监听 127.0.0.1:%s profile=%s", args.port, args.profile)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.close()


if __name__ == "__main__":
    main()
