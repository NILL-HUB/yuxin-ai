"""路径模板归一与前端调用静态提取。

- 后端 ``/admin/apps/<uuid:app_id>`` 在 IR 中已归一为 ``/admin/apps/{app_id}``；
- 前端 ``/admin/apps/${appId}`` 归一为同一模板；
- 这里提供匹配器与一个轻量 TS 调用扫描器，用于「前端调用是否指向真实路由」守卫。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_HTTP_HELPERS = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "del": "DELETE",
    "delete": "DELETE",
    "sseGet": "GET",
    "ssePost": "POST",
    "upload": "POST",
    "request": "",
}
_REQUEST_IMPORT_RE = re.compile(
    r"import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]@/shared/utils/request['\"]",
    re.S,
)
_REQUEST_NS_IMPORT_RE = re.compile(
    r"import\s+\*\s+as\s+([A-Za-z_$][\w$]*)\s+from\s*['\"]@/shared/utils/request['\"]"
)
_SKIP_DIRS = {"__tests__", "node_modules", "dist", "dist-desktop"}


@dataclass
class UiCall:
    file: str
    line: int
    helper: str
    method: str
    path: str
    raw: str
    dynamic: bool = False
    reason: str = ""


def normalize_path(path: str) -> str:
    path = path.strip()
    if "?" in path:
        path = path.split("?", 1)[0]
    if "#" in path:
        path = path.split("#", 1)[0]
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path


def route_path_to_regex(template: str) -> re.Pattern[str]:
    """``/x/{id}/y`` → ``^/x/[^/]+/y$``。"""
    parts = re.split(r"(\{[^}]+\})", template)
    pattern = ""
    for part in parts:
        if part.startswith("{") and part.endswith("}"):
            pattern += r"[^/]+"
        else:
            pattern += re.escape(part)
    return re.compile("^" + pattern + "$")


def path_matches(template: str, concrete: str) -> bool:
    return bool(route_path_to_regex(template).match(normalize_path(concrete)))


def _read_request_imports(text: str) -> tuple[set[str], set[str]]:
    """返回 (具名导入的 helper, 命名空间导入名)。"""
    helpers: set[str] = set()
    for match in _REQUEST_IMPORT_RE.finditer(text):
        for raw_name in match.group(1).split(","):
            name = raw_name.strip().split(" as ")[-1].strip()
            name = name.removeprefix("type ").strip()
            if name in _HTTP_HELPERS:
                helpers.add(name)
    namespaces = {match.group(1) for match in _REQUEST_NS_IMPORT_RE.finditer(text)}
    return helpers, namespaces


def _skip_ws(text: str, pos: int) -> int:
    while pos < len(text) and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _call_paren(text: str, pos: int) -> int | None:
    """从函数名之后找到真正的调用左括号，跳过 TS 泛型 ``<T>``。"""
    pos = _skip_ws(text, pos)
    if pos < len(text) and text[pos] == "<":
        depth = 0
        while pos < len(text):
            char = text[pos]
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
                if depth == 0:
                    pos += 1
                    break
            elif char in ";\n" and depth == 0:
                return None
            pos += 1
        pos = _skip_ws(text, pos)
    if pos < len(text) and text[pos] == "(":
        return pos
    return None


def _read_quoted(text: str, pos: int) -> tuple[str | None, int, bool]:
    """读取单/双引号字符串；返回 (value, end, dynamic)。"""
    quote = text[pos]
    pos += 1
    chunks: list[str] = []
    while pos < len(text):
        char = text[pos]
        if char == "\\" and pos + 1 < len(text):
            chunks.append(text[pos + 1])
            pos += 2
            continue
        if char == quote:
            return "".join(chunks), pos + 1, False
        if char == "\n":
            return None, pos, True
        chunks.append(char)
        pos += 1
    return None, pos, True


def _read_template(text: str, pos: int) -> tuple[str | None, int, bool]:
    """读取模板字符串，``${...}`` 归一为 ``{param}``。"""
    pos += 1
    chunks: list[str] = []
    while pos < len(text):
        char = text[pos]
        if char == "\\" and pos + 1 < len(text):
            chunks.append(text[pos + 1])
            pos += 2
            continue
        if char == "`":
            return "".join(chunks), pos + 1, False
        if char == "$" and pos + 1 < len(text) and text[pos + 1] == "{":
            depth = 1
            pos += 2
            while pos < len(text) and depth:
                if text[pos] == "{":
                    depth += 1
                elif text[pos] == "}":
                    depth -= 1
                pos += 1
            chunks.append("{param}")
            continue
        chunks.append(char)
        pos += 1
    return None, pos, True


def _read_operand(text: str, pos: int) -> tuple[str | None, int, bool]:
    pos = _skip_ws(text, pos)
    if pos >= len(text):
        return None, pos, True
    char = text[pos]
    if char in "'\"":
        return _read_quoted(text, pos)
    if char == "`":
        return _read_template(text, pos)
    # 非字面量：吞掉到顶层分隔符（, ) ] } + ;）为止，作为动态段
    depth = 0
    start = pos
    while pos < len(text):
        char = text[pos]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char == "," and depth == 0:
            break
        elif char == "+" and depth == 0:
            break
        elif char == ";" and depth == 0:
            break
        pos += 1
    if pos == start:
        return None, pos, True
    return "{param}", pos, True


def _parse_url_arg(text: str, pos: int) -> tuple[str | None, int, bool, str]:
    """解析请求第一个实参 → (path, end, dynamic, reason)。"""
    value, end, dynamic = _read_operand(text, pos)
    if value is None:
        return None, end, True, "无法解析第一个参数"
    chunks = [value]
    pos = _skip_ws(text, end)
    while pos < len(text) and text[pos] == "+":
        pos = _skip_ws(text, pos + 1)
        operand, pos, operand_dynamic = _read_operand(text, pos)
        if operand is None:
            break
        if dynamic or operand_dynamic:
            # 拼接中任一段是变量：保留可解析的字面前缀，变量段记 {param}
            if operand.startswith("/"):
                chunks.append(operand)
            elif chunks and chunks[-1].endswith("/"):
                chunks.append(operand.lstrip("/") if not operand.startswith("{") else operand)
            else:
                chunks.append("/" + operand.lstrip("/"))
            dynamic = True
        else:
            chunks.append(operand)
        pos = _skip_ws(text, pos)
    raw = "".join(chunks)
    # 路径参数必须占满一个 segment。``/inbox${suffix}`` 这类紧邻字面量的模板变量
    # 是查询串/后缀（如 ?limit=10），按后缀截断，保留可确定的基础路径。
    if re.search(r"[^/]\{param\}", raw):
        raw = re.sub(r"(?<=[^/])\{param\}", "", raw)
        dynamic = False
        return raw, pos, dynamic, "模板变量紧邻路径，按查询串/后缀截断"
    return raw, pos, dynamic, ("拼接含变量，已按 {param} 归一" if dynamic else "")


def _local_http_wrappers(text: str, helpers: set[str]) -> dict[str, str]:
    """识别文件内「把 url 透传给 request 工具」的本地封装，推断其 HTTP 方法。

    典型写法::

        const patch = <T>(url: string, body?: unknown) =>
          request<T>(url, { method: 'PATCH', body })
    """
    wrappers: dict[str, str] = {}
    pattern = re.compile(
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:<[^=>]*?>\s*)?"
        r"\(([^)]*)\)\s*=>\s*([A-Za-z_$][\w$]*)\s*(?:<[^;()]*?>)?\s*\(",
        re.S,
    )
    for match in pattern.finditer(text):
        name, params, callee = match.group(1), match.group(2), match.group(3)
        if callee not in helpers and callee not in _HTTP_HELPERS:
            continue
        first_param = params.split(",")[0].split(":")[0].strip()
        if not re.match(r"^[A-Za-z_$][\w$]*$", first_param):
            continue
        call_paren = text.rfind("(", match.start(), match.end())
        close = _matching_paren(text, call_paren)
        body = text[match.end():close]
        if not re.search(rf"\b{re.escape(first_param)}\b", body):
            continue
        method = _HTTP_HELPERS.get(callee, "")
        if not method:
            method_match = re.search(r"method\s*:\s*['\"](\w+)['\"]", body)
            method = method_match.group(1).upper() if method_match else "GET"
        wrappers[name] = method
    return wrappers


def _matching_paren(text: str, open_pos: int, limit: int = 4000) -> int:
    depth = 0
    pos = open_pos
    end = min(len(text), open_pos + limit)
    while pos < end:
        char = text[pos]
        if char in "'\"`":
            _, pos, _ = (
                _read_quoted(text, pos) if char != "`" else _read_template(text, pos)
            )
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return pos
        pos += 1
    return end


def _infer_method(text: str, helper: str, call_start: int, arg_start: int) -> str:
    method = _HTTP_HELPERS.get(helper, "")
    if method:
        return method
    close = _matching_paren(text, call_start)
    slice_text = text[arg_start:close]
    match = re.search(r"method\s*:\s*['\"](\w+)['\"]", slice_text)
    if match:
        return match.group(1).upper()
    return "GET"


def extract_ui_calls(ui_root: Path) -> tuple[list[UiCall], list[UiCall]]:
    """扫描 ui 源码中的 HTTP 调用。

    返回 (可静态解析调用, 动态调用)。动态调用只报告、不阻断。
    """
    resolvable: list[UiCall] = []
    dynamic_calls: list[UiCall] = []
    if not ui_root.is_dir():
        return resolvable, dynamic_calls

    for path in sorted(ui_root.rglob("*")):
        if not path.is_file() or path.suffix not in {".ts", ".vue"}:
            continue
        if any(part in _SKIP_DIRS for part in path.parts):
            continue
        if path.name.endswith((".spec.ts", ".d.ts")):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        helpers, namespaces = _read_request_imports(text)
        if not helpers and not namespaces:
            continue
        wrappers = _local_http_wrappers(text, helpers)
        occurrences: list[tuple[int, int, str, str | None]] = []
        if helpers:
            named_pattern = re.compile(
                r"(?<![\w$.])("
                + "|".join(re.escape(name) for name in sorted(helpers, key=len, reverse=True))
                + r")\b"
            )
            for match in named_pattern.finditer(text):
                paren = _call_paren(text, match.end())
                if paren is not None:
                    occurrences.append((match.start(), paren, match.group(1), None))
        if namespaces:
            ns_pattern = re.compile(
                r"(?<![\w$])("
                + "|".join(re.escape(name) for name in sorted(namespaces, key=len, reverse=True))
                + r")\.("
                + "|".join(re.escape(name) for name in sorted(_HTTP_HELPERS, key=len, reverse=True))
                + r")\b"
            )
            for match in ns_pattern.finditer(text):
                paren = _call_paren(text, match.end())
                if paren is not None:
                    occurrences.append((match.start(), paren, match.group(2), None))
        for wrapper_name, wrapper_method in wrappers.items():
            wrapper_pattern = re.compile(r"(?<![\w$.])(" + re.escape(wrapper_name) + r")\b")
            for match in wrapper_pattern.finditer(text):
                paren = _call_paren(text, match.end())
                if paren is not None:
                    occurrences.append((match.start(), paren, wrapper_name, wrapper_method))
        occurrences.sort(key=lambda item: item[0])
        deduped: list[tuple[int, int, str, str | None]] = []
        seen_positions: set[int] = set()
        for item in occurrences:
            if item[1] in seen_positions:
                continue
            seen_positions.add(item[1])
            deduped.append(item)
        rel = path.relative_to(ui_root.parent).as_posix()
        for match_start, call_start, helper, method_override in deduped:
            line = text.count("\n", 0, match_start) + 1
            arg_start = _skip_ws(text, call_start + 1)
            url, _, is_dynamic, reason = _parse_url_arg(text, arg_start)
            if url is None:
                dynamic_calls.append(
                    UiCall(
                        file=rel,
                        line=line,
                        helper=helper,
                        method=method_override or _HTTP_HELPERS.get(helper, ""),
                        path="",
                        raw="",
                        dynamic=True,
                        reason=reason or "无法解析 URL",
                    )
                )
                continue
            path_value = normalize_path(url)
            if not path_value.startswith("/"):
                if is_dynamic and path_value == "{param}":
                    # 纯变量 URL（如 const url = ...; get(url)），无法静态确认
                    dynamic_calls.append(
                        UiCall(
                            file=rel,
                            line=line,
                            helper=helper,
                            method=method_override or _HTTP_HELPERS.get(helper, ""),
                            path="",
                            raw="",
                            dynamic=True,
                            reason="URL 为变量，无法静态解析",
                        )
                    )
                # 其余非 HTTP 路径（相对模块、第三方 URL）不参与契约校验
                continue
            call = UiCall(
                file=rel,
                line=line,
                helper=helper,
                method=method_override or _infer_method(text, helper, call_start, arg_start),
                path=path_value,
                raw=url,
                dynamic=is_dynamic,
                reason=reason,
            )
            if is_dynamic and "{param}" in path_value and path_value.count("{param}") > 0:
                # 路径主体可解析，仅参数段动态——仍可参与匹配
                resolvable.append(call)
            elif is_dynamic:
                dynamic_calls.append(call)
            else:
                resolvable.append(call)
    return resolvable, dynamic_calls


def find_unmatched_calls(
    routes: list,
    calls: list[UiCall],
) -> list[tuple[UiCall, str]]:
    """返回 (调用, 原因) 列表；reason ∈ missing | method_mismatch。"""
    compiled = [
        (route_path_to_regex(route.path), route.method, route.path)
        for route in routes
        if route.path and not getattr(route, "unresolved", False)
    ]
    unmatched: list[tuple[UiCall, str]] = []
    for call in calls:
        path_hits = [entry for entry in compiled if entry[0].match(call.path)]
        if not path_hits:
            unmatched.append((call, "missing"))
            continue
        if call.method and not any(entry[1] == call.method for entry in path_hits):
            unmatched.append((call, "method_mismatch"))
    return unmatched
