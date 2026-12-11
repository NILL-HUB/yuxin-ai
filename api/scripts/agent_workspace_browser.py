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

try:  # 容器内 /opt/agent-tools 与脚本同目录
    from browser_policy import normalize_origins, policy_block_reason
except ImportError:  # 包内导入（测试/本机）
    from scripts.browser_policy import normalize_origins, policy_block_reason

logger = logging.getLogger("agent_workspace_browser")

DEFAULT_PORT = 9222
DEFAULT_PROFILE = "/work/.browser-profile"
# 空闲多久关闭 chromium（profile 保留）。浏览器常驻会吃 200~400MB 内存，
# 工作区内存 1GB，空闲必须释放。
IDLE_CLOSE_SECONDS = 30 * 60
# 同一账号最多同时保留几个会话页面。工作区是一个 persistent context，
# 多会话共享登录态但各自一个 page，避免两个会话互相踩页面状态。
MAX_PAGES = 4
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
        "cancel",
        "status",
        # 工作台手动接管（2026-12-11）：验证码/登录页由用户直接操作，
        # 与 P0 worker 同名同语义。
        "click_xy",
        "type_text",
        "press_key",
        # 多标签（工作区暂以「一个会话一个页面」呈现为单标签）
        "tabs",
        "close_tab",
    }
)


class BrowserSession:
    """单个 persistent context + 多会话页面的懒加载封装（进程内唯一）。

    ## 为什么按 session 分 page 而不是分 context

    `launch_persistent_context` 一个 profile 只能对应一个 context；工作区的
    登录态在 profile 里，多 context 会争抢同一 profile 目录。因此共享一个
    context、按浏览器会话（conversation_id）各开一个 page：登录态共享，
    页面状态互不影响（2026-12-11 修：此前所有会话共用同一 page）。
    """

    def __init__(self, profile_dir: str) -> None:
        self.profile_dir = profile_dir
        self._playwright = None
        self._context = None
        # session_key -> page
        self._pages: dict[str, Any] = {}
        # session_key -> 最后一次真实动作（不把截图轮询算进去）
        self._page_last_action: dict[str, float] = {}
        # session_key -> (read_only, allowed_origins)
        self._policies: dict[str, tuple[bool, tuple[str, ...]]] = {}
        # session_key -> console 日志
        self._console: dict[str, list[str]] = {}
        self._last_action = 0.0
        self._last_used = 0.0
        self._lock = threading.Lock()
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
        logger.info("浏览器已启动 profile=%s", self.profile_dir)

    def _page_for(self, key: str) -> Any:
        """取/建会话页面；超过 MAX_PAGES 时关最久未动作的页面。"""
        page = self._pages.get(key)
        if page is not None and not page.is_closed():
            return page
        if page is not None:
            self._pages.pop(key, None)
        if len(self._pages) >= MAX_PAGES:
            oldest_key = min(
                self._pages,
                key=lambda item: self._page_last_action.get(item, 0.0),
            )
            logger.info("会话页面超上限，关闭最久未动作的页面 session=%s", oldest_key)
            self._close_page(oldest_key)
        # persistent context 启动时自带一个 about:blank 页面：优先复用，
        # 避免每个会话都多一个空白标签。
        if not self._pages and self._context.pages:
            page = self._context.pages[0]
        else:
            page = self._context.new_page()
        page.set_default_timeout(DEFAULT_TIMEOUT_MS)
        page.on(
            "console",
            lambda msg, session_key=key: self._append_console(session_key, msg),
        )
        self._pages[key] = page
        self._page_last_action[key] = time.time()
        # 新建页面本身算一次活动：否则首个请求只调 status/合法 no_session 时，
        # _last_action=0 会让 maybe_close_idle 误判「空闲很久」并关掉 context。
        self._last_action = self._page_last_action[key]
        logger.info("会话页面创建 session=%s 当前页数=%s", key, len(self._pages))
        return page

    def _close_page(self, key: str) -> None:
        page = self._pages.pop(key, None)
        self._page_last_action.pop(key, None)
        self._policies.pop(key, None)
        self._console.pop(key, None)
        if page is not None:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                logger.warning("关闭会话页面失败 session=%s", key, exc_info=True)

    def _append_console(self, key: str, msg: Any) -> None:
        logs = self._console.setdefault(key, [])
        logs.append(f"{msg.type}: {msg.text}")
        del logs[:-200]

    def close(self) -> None:
        for key in list(self._pages):
            self._close_page(key)
        for closer in (
            lambda: self._context and self._context.close(),
            lambda: self._playwright and self._playwright.stop(),
        ):
            try:
                closer()
            except Exception:
                logger.warning("关闭浏览器失败", exc_info=True)
        self._context = None
        self._pages = {}
        self._page_last_action = {}
        self._policies = {}
        self._console = {}
        self._playwright = None

    def maybe_close_idle(self) -> None:
        if self._context is None:
            return
        now = time.time()
        for key in list(self._pages):
            # 截图轮询只刷新 _last_used，不刷新 _page_last_action，
            # 否则工作台一直开着就永远不回收（2026-12-11 缺陷）。
            if now - self._page_last_action.get(key, now) > IDLE_CLOSE_SECONDS:
                logger.info("会话页面空闲超时，关闭页面（profile 保留）session=%s", key)
                self._close_page(key)
        if (
            not self._pages
            and self._last_action
            and now - self._last_action > IDLE_CLOSE_SECONDS
        ):
            logger.info("浏览器空闲超时，关闭 context（profile 保留）")
            self.close()

    # ------------------------------------------------------------------
    def act(self, payload: dict) -> dict:
        action = str(payload.get("action") or "snapshot").strip().lower()
        if action not in _ALLOWED_ACTIONS:
            return {"ok": False, "error": f"不支持的动作：{action}"}
        key = str(
            payload.get("session_id") or payload.get("session_key") or "default"
        ).strip()[:200] or "default"
        with self._lock:
            # 空闲检查放在请求处理线程里做：Playwright 不能被别的线程碰
            now = time.time()
            self._last_used = now
            self.maybe_close_idle()
            # 会话级策略：本次显式传值则更新，否则沿用已有设置。
            read_only, allowed_origins = self._policies.get(key, (False, ()))
            if payload.get("read_only") is not None:
                read_only = bool(payload.get("read_only"))
            if payload.get("allowed_origins") is not None:
                allowed_origins = normalize_origins(payload.get("allowed_origins"))
            self._policies[key] = (read_only, allowed_origins)
            if action == "status":
                pages = []
                for page_key, page in self._pages.items():
                    try:
                        pages.append(
                            {
                                "session_id": page_key,
                                "url": page.url or "",
                                "title": page.title(),
                            }
                        )
                    except Exception:
                        pages.append({"session_id": page_key, "url": "", "title": ""})
                return {
                    "ok": True,
                    "running": self._context is not None,
                    "session_id": key,
                    "pages": pages,
                    "profile_dir": self.profile_dir,
                }
            if action == "close":
                # 不带 session_id 的 close 是容器 stop 前的 flush：必须关整个
                # context，Chromium 才会把 cookie/localStorage 写回 profile。
                if payload.get("session_id") or payload.get("session_key"):
                    self._close_page(key)
                else:
                    self.close()
                return {"ok": True, "closed": True, "session_id": key}
            if action == "cancel":
                if payload.get("session_id") or payload.get("session_key"):
                    self._close_page(key)
                else:
                    self.close()
                return {"ok": True, "cancelled": True, "session_id": key}
            if action == "tabs":
                page = self._pages.get(key)
                tabs: list[dict] = []
                if page is not None:
                    try:
                        tabs.append(
                            {
                                "id": "default",
                                "url": page.url or "",
                                "title": page.title(),
                            }
                        )
                    except Exception:
                        tabs.append({"id": "default", "url": "", "title": ""})
                return {
                    "ok": True,
                    "action": "tabs",
                    "session_id": key,
                    "tab": "default",
                    "tabs": tabs,
                }
            if action == "close_tab":
                if key not in self._pages:
                    return {
                        "ok": False,
                        "action": "close_tab",
                        "session_id": key,
                        "error": "标签不存在或会话已结束",
                        "error_code": "no_session",
                    }
                self._close_page(key)
                return {
                    "ok": True,
                    "action": "close_tab",
                    "session_id": key,
                    "tab": "default",
                    "tabs": [],
                }
            # 截图/手动接管只能作用于已有会话，不能凭空新建页面。
            if action in {
                "screenshot",
                "click_xy",
                "type_text",
                "press_key",
            } and key not in self._pages:
                return {
                    "ok": False,
                    "action": action,
                    "session_id": key,
                    "error": "浏览器会话不存在或已结束",
                    "error_code": "no_session",
                }
            try:
                self._ensure()
                page = self._page_for(key)
                current_url = ""
                try:
                    current_url = page.url or ""
                except Exception:
                    current_url = ""
                block = policy_block_reason(
                    read_only=read_only,
                    allowed_origins=allowed_origins,
                    action=action,
                    current_url=current_url,
                    target_url=(
                        str(payload.get("url") or "")
                        if action == "navigate"
                        else ""
                    ),
                )
                if block:
                    return {
                        "ok": False,
                        "action": action,
                        "session_id": key,
                        "error": block,
                        "error_code": "policy_blocked",
                        "retryable": False,
                        "policy": {
                            "read_only": read_only,
                            "allowed_origins": list(allowed_origins),
                        },
                    }
                # 截图只是「看」：不续会话页面的空闲计时，也不续 context。
                if action != "screenshot":
                    self._page_last_action[key] = now
                    self._last_action = now
                return self._dispatch(action, payload, page, key)
            except Exception as exc:  # noqa: BLE001 - 返回可读错误，不抛栈
                logger.warning("浏览器动作失败 action=%s", action, exc_info=True)
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------
    def _policy_payload(self, key: str) -> dict:
        read_only, allowed_origins = self._policies.get(key, (False, ()))
        return {
            "read_only": read_only,
            "allowed_origins": list(allowed_origins),
        }

    def _dispatch(self, action: str, payload: dict, page: Any, key: str) -> dict:
        timeout = int(payload.get("timeout_ms") or DEFAULT_TIMEOUT_MS)

        if action == "navigate":
            url = str(payload.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return {"ok": False, "error": "只允许 http/https URL"}
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            return {"ok": True, "url": page.url, "title": page.title()}

        if action == "snapshot":
            return {"ok": True, "policy": self._policy_payload(key), **self._snapshot(page)}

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
            key_name = str(payload.get("text") or payload.get("key") or "").strip()
            if not key_name:
                return {"ok": False, "error": "press 缺少按键名"}
            page.keyboard.press(key_name)
            return {"ok": True}

        if action == "click_xy":
            try:
                x = float(payload.get("x"))
                y = float(payload.get("y"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "click_xy 需要合法的 x/y 坐标"}
            page.mouse.click(x, y)
            return {
                "ok": True,
                "session_id": key,
                "url": page.url,
                "title": page.title(),
            }

        if action == "type_text":
            text = str(payload.get("text") or "")
            if not text:
                return {"ok": False, "error": "type_text 需要 text"}
            page.keyboard.type(text, delay=10)
            return {"ok": True, "session_id": key}

        if action == "press_key":
            key_name = str(payload.get("key") or payload.get("text") or "").strip()
            if not key_name:
                return {"ok": False, "error": "press_key 需要按键名"}
            page.keyboard.press(key_name)
            return {"ok": True, "session_id": key}

        if action == "get_images":
            images = page.eval_on_selector_all(
                "img",
                "els => els.slice(0, 40).map(e => ({src: e.currentSrc || e.src, alt: e.alt || ''}))",
            )
            return {"ok": True, "images": images}

        if action == "console":
            return {"ok": True, "logs": self._console.get(key, [])[-50:]}

        if action == "screenshot":
            raw = page.screenshot(full_page=False)
            return {
                "ok": True,
                "screenshot_b64": base64.b64encode(raw).decode("ascii"),
                "tab": "default",
                "tabs": [
                    {
                        "id": "default",
                        "url": page.url or "",
                        "title": page.title(),
                    }
                ],
                "policy": self._policy_payload(key),
            }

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
