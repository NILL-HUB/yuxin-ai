"""公共静态资源路由守卫（防复发）。

**为什么需要**：图标 / 头像 / 缩略图这类静态资源由 `<img>` 直接请求，
**无法携带 Authorization 头**——一旦被放进 `/admin`（或任何需要鉴权的
命名空间），浏览器拿到的必然是 401，页面表现为「图标全部裂图」。

历史案例（2026-10-10）：内置工具与技能图标曾在 `/admin/store/*/icon`
另开 admin 副本（与免鉴权的 `/builtin-tools/*/icon`、`/skills/*/icon`
重复实现），admin 页面 14 个图标全部 401；用户端副本注释里早已写明
「强制登录会 401 裂图」，但 admin 副本没同步修——典型「改一半」。

本守卫在**源码层**扫描路由定义，约束两条：

1. `/admin/**` 下不得出现公共静态资源路由（icon/logo/avatar/thumbnail/
   favicon 结尾）——公共资源只允许有**一个免鉴权入口**；
2. 公共静态资源路由的处理函数体内不得解析账号 / 管理员身份
   （免鉴权约束，防止后续「顺手加个鉴权」把图标改裂）。

与 `internal/migration/graph_guard.py` 同类：**单一权威的静态检查**，
新增公共静态资源时只改这里，不再散落多处。
"""
from __future__ import annotations

import re
from pathlib import Path

HTTP_DIR = Path(__file__).resolve().parents[3] / "app" / "http"

# 公共静态资源：路径以这些词结尾的 GET 路由
PUBLIC_ASSET_SUFFIX = re.compile(r"/(icon|logo|avatar|thumbnail|favicon)$")
# 路由定义（含可选的多行形式不在此支持，项目内均为单行）
ROUTE_DEF = re.compile(r'@quart_app\.get\(\s*"([^"]+)"')
# 鉴权解析调用（出现在图标 handler 体内即视为违规）
AUTH_CALL = re.compile(r"_resolve_account\(|_resolve_admin_operator\(|_resolve_admin_ai_account\(")
# 下一个路由定义（用于精确切出 handler 体，避免窗口跨路由误报）
NEXT_ROUTE_DEF = re.compile(r"\n    @quart_app\.")


def _iter_route_defs():
    """遍历 app/http 下所有路由定义，产出 (文件名, 路径, 定义行号, 全文, 定义起点)。"""
    for source in sorted(HTTP_DIR.glob("*.py")):
        text = source.read_text(encoding="utf-8")
        for match in ROUTE_DEF.finditer(text):
            line_no = text[: match.start()].count("\n") + 1
            yield source, match.group(1), line_no, text, match.start()


def _handler_body(text: str, start_pos: int) -> str:
    """切出 handler 体：从路由定义到下一个路由定义之间的源码（不跨路由）。"""
    rest = text[start_pos:]
    next_def = NEXT_ROUTE_DEF.search(rest)
    return rest[: next_def.start()] if next_def else rest


def test_no_public_asset_route_under_admin():
    """公共静态资源不得挂在 /admin 下（<img> 无 Authorization 头必然 401）。"""
    offenders = [
        (source.name, path, line_no)
        for source, path, line_no, _, _ in _iter_route_defs()
        if path.startswith("/admin/") and PUBLIC_ASSET_SUFFIX.search(path)
    ]
    assert offenders == [], (
        "公共静态资源不得放在 /admin 下（浏览器 <img> 无法携带 Authorization 头，"
        "必然 401 裂图）。请收敛到免鉴权的用户端入口（如 /builtin-tools/<p>/icon、"
        "/skills/<id>/icon），不要另开 admin 副本：\n"
        + "\n".join(f"  {name}:{line} {path}" for name, path, line in offenders)
    )


def test_public_asset_routes_do_not_resolve_identity():
    """公共静态资源路由不得解析账号/管理员身份（免鉴权约束）。"""
    offenders = []
    for source, path, line_no, text, start_pos in _iter_route_defs():
        if not PUBLIC_ASSET_SUFFIX.search(path):
            continue
        if AUTH_CALL.search(_handler_body(text, start_pos)):
            offenders.append((source.name, path, line_no))
    assert offenders == [], (
        "公共静态资源路由（icon/logo/avatar/thumbnail/favicon）不得解析身份："
        "浏览器 <img> 请求不携带 Authorization 头，加了鉴权就是 401 裂图。"
        "如确需鉴权资源，请改用非静态资源的路径命名（不以上述词结尾）：\n"
        + "\n".join(f"  {name}:{line} {path}" for name, path, line in offenders)
    )


def test_guard_detects_known_bad_patterns():
    """守卫自测：确保两条规则确实能拦住历史违规形态（防止正则失效后静默放行）。"""
    # 规则 1：/admin 下的图标路由
    assert PUBLIC_ASSET_SUFFIX.search("/admin/store/builtin-tools/x/icon") is not None
    assert "/admin/store/builtin-tools/x/icon".startswith("/admin/")
    # 规则 2：图标 handler 体内出现鉴权调用
    assert AUTH_CALL.search('    account, err = await _resolve_account()\n') is not None
    # 免鉴权路径不应被误报为「需要收敛」（仅检查后缀匹配语义）
    assert PUBLIC_ASSET_SUFFIX.search("/builtin-tools/x/icon") is not None
    assert not "/builtin-tools/x/icon".startswith("/admin/")
