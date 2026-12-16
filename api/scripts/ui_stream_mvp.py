"""UI 文本流 / 文本画 MVP 测量脚本（一次性研究用，不接入运行时）。

目标：在真实 Windows 桌面上实测「结构化文本流」与「文本画布局图」的延迟、体积、
token 成本、增量 patch 与模型 grounding 准确率，为后续电脑控制改造提供依据。

子命令：
  # 1) 宿主机：采集真实窗口 UIA 树，生成文本流/文本画/任务/patch 数据
  python api/scripts/ui_stream_mvp.py capture --out api/tmp/ui_stream_mvp/captures.json

  # 2) 容器内：用模型池 tier1 做 grounding 精度测试（数据在挂载目录中）
  docker exec -w /app/api llmops-api python scripts/ui_stream_mvp.py grounding \
    --input tmp/ui_stream_mvp/captures.json \
    --output tmp/ui_stream_mvp/grounding.json --tier 1

  # 3) 宿主机：汇总数据写报告
  python api/scripts/ui_stream_mvp.py report \
    --captures api/tmp/ui_stream_mvp/captures.json \
    --grounding api/tmp/ui_stream_mvp/grounding.json \
    --out docs/research/2026-12-16-ui-text-stream-mvp.md

设计约束：
- 文本流/文本画/任务采样/diff 的纯逻辑放在模块顶层，可单测（见
  api/test/scripts/test_ui_stream_mvp.py）。
- 宿主机依赖 uiautomation / pywin32 / tiktoken / wcwidth；容器侧 grounding 只依赖
  internal.service.language_model_service 与 langchain_core（均在容器内已具备）。
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 角色与常量
# ---------------------------------------------------------------------------

# 可交互（含输入）角色：文本流里即使没有 name 也要保留
INTERACTIVE_ROLES = frozenset({
    "Button", "SplitButton", "MenuItem", "Hyperlink", "CheckBox", "RadioButton",
    "TabItem", "ListItem", "TreeItem", "ComboBox", "Edit", "Document",
    "Spinner", "Slider", "Menu", "Tab",
})
# 可点击类角色：grounding 任务只能从这些里采样（输入类另算）
CLICK_TARGET_ROLES = frozenset({
    "Button", "SplitButton", "MenuItem", "Hyperlink", "CheckBox", "RadioButton",
    "TabItem", "ListItem", "TreeItem", "ComboBox",
})
VALUE_ROLES = frozenset({"Edit", "Document", "ComboBox"})

ROLE_ZH = {
    "Button": "按钮", "SplitButton": "按钮", "MenuItem": "菜单项", "Hyperlink": "链接",
    "CheckBox": "复选框", "RadioButton": "单选按钮", "TabItem": "标签页",
    "ListItem": "列表项", "TreeItem": "树节点", "ComboBox": "下拉框",
}

# 文本画栅格：默认 100 列；行数按窗口宽高比（字符宽高约 1:2）推算
CANVAS_DEFAULT_COLS = 100
CANVAS_MAX_ROWS = 48
CANVAS_MAX_ELEMENTS = 140
WIDE_CONT = "\x00"  # 宽字符占用的第二格哨兵（拼接时跳过）

_OUT_DIR = "api/tmp/ui_stream_mvp"
_ENCODINGS: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# 纯逻辑：token / 文本工具
# ---------------------------------------------------------------------------

def _get_encoding(name: str):
    if name in _ENCODINGS:
        return _ENCODINGS[name]
    try:
        import tiktoken

        enc = tiktoken.get_encoding(name)
    except Exception:  # noqa: BLE001 - 无 tiktoken 时降级为近似值
        enc = None
    _ENCODINGS[name] = enc
    return enc


def count_tokens(text: str) -> dict[str, int]:
    """返回两种 OpenAI 系 tokenizer 的 token 数（作为量级代理；非目标模型真实分词）。"""
    out: dict[str, int] = {}
    for name in ("o200k_base", "cl100k_base"):
        enc = _get_encoding(name)
        if enc is None:
            out[name] = max(1, round(len(text) / 4)) if text else 0
        else:
            try:
                out[name] = len(enc.encode(text, disallowed_special=()))
            except Exception:
                out[name] = max(1, round(len(text) / 4)) if text else 0
    return out


def _clean_text(value: Any, limit: int = 120) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").replace('"', "'")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def normalize_role(control_type_name: str) -> str:
    role = str(control_type_name or "")
    if role.endswith("Control"):
        role = role[: -len("Control")]
    return role or "Unknown"


def is_interactive_role(role: str) -> bool:
    return role in INTERACTIVE_ROLES


# ---------------------------------------------------------------------------
# 纯逻辑：文本流序列化
# ---------------------------------------------------------------------------

def _stream_line(elem: dict[str, Any]) -> str:
    role = elem.get("role") or "Unknown"
    name = _clean_text(elem.get("name"), 100)
    x, y, w, h = elem.get("bbox_xywh") or (0, 0, 0, 0)
    parts = [f"[{elem['id']}] {role}"]
    parts.append(f'"{name}"' if name else '""')
    parts.append(f"@{int(x)},{int(y)},{int(w)}x{int(h)}")
    flags: list[str] = []
    if elem.get("interactive"):
        flags.append("interactive")
    if not elem.get("enabled", True):
        flags.append("disabled")
    if elem.get("offscreen"):
        flags.append("offscreen")
    value = _clean_text(elem.get("value"), 70)
    if role in VALUE_ROLES and value:
        flags.append(f'val="{value}"')
    if flags:
        parts.append(" ".join(flags))
    return " ".join(parts)


def serialize_stream(nodes: list[dict[str, Any]], window_title: str, window_rect: list[int],
                     *, version: int = 1) -> dict[str, Any]:
    """把归一化节点列表压成紧凑文本流。

    保留：有 name / 有 value / 可交互 / 有角色的节点；无意义空 Pane 丢弃。
    返回 text、逐行 id 映射、统计（chars/utf8/tokens）。
    """
    included: list[dict[str, Any]] = []
    wl, wt, wr, wb = (list(window_rect) + [0, 0, 0, 0])[:4] if window_rect else (0, 0, 0, 0)
    for node in nodes:
        # 只保留当前可见元素：离屏标签页/隐藏节点既浪费 token，也可能把用户其它窗口
        # 的标题/内容带进上下文（真实数据里 Notepad 隐藏标签页有 200+ 个）。
        if node.get("offscreen"):
            continue
        bbox = node.get("bbox") or [0, 0, 0, 0]
        try:
            l, t, r, b = [int(v) for v in bbox]
        except Exception:
            continue
        if r - l <= 0 or b - t <= 0:
            continue
        if window_rect and (r <= wl or l >= wr or b <= wt or t >= wb):
            continue
        role = node.get("role") or ""
        name = str(node.get("name") or "").strip()
        value = str(node.get("value") or "").strip()
        if not name and not value and not is_interactive_role(role):
            continue
        included.append(node)
    lines: list[dict[str, Any]] = []
    rendered: list[str] = []
    for idx, node in enumerate(included):
        elem = {
            "id": idx,
            "role": node.get("role") or "Unknown",
            "name": node.get("name") or "",
            "bbox_xywh": _bbox_xywh(node.get("bbox") or [0, 0, 0, 0]),
            "interactive": bool(node.get("interactive")),
            "enabled": bool(node.get("enabled", True)),
            "offscreen": bool(node.get("offscreen")),
            "value": node.get("value"),
        }
        line = _stream_line(elem)
        rendered.append(line)
        lines.append({
            "id": idx,
            "path": node.get("path") or str(node.get("index", idx)),
            "role": elem["role"],
            "name": elem["name"],
            "bbox_xywh": elem["bbox_xywh"],
            "line": line,
        })
    header = f'WINDOW "{_clean_text(window_title, 80)}" rect={window_rect} version={version}'
    text = header + "\n" + "\n".join(rendered)
    toks = count_tokens(text)
    return {
        "version": version,
        "text": text,
        "lines": lines,
        "stats": {
            "included_elements": len(lines),
            "chars": len(text),
            "utf8_bytes": len(text.encode("utf-8")),
            "tokens_o200k": toks["o200k_base"],
            "tokens_cl100k": toks["cl100k_base"],
        },
    }


def _bbox_xywh(bbox: list[int]) -> list[int]:
    try:
        l, t, r, b = [int(v) for v in bbox]
    except Exception:
        return [0, 0, 0, 0]
    return [l, t, max(0, r - l), max(0, b - t)]


# ---------------------------------------------------------------------------
# 纯逻辑：文本画渲染（ASCII 网格）
# ---------------------------------------------------------------------------

def _cell_width(ch: str) -> int:
    try:
        from wcwidth import wcswidth

        w = wcswidth(ch)
        return 2 if w == 2 else (0 if w == 0 else 1)
    except Exception:
        return 2 if ord(ch) > 0x2E7F else 1


def _text_cells(text: str) -> int:
    return sum(_cell_width(ch) for ch in text)


def _glyph_only(text: str) -> bool:
    """纯图标字体字符（Private Use Area）不画进文本画——没有语义只占格子。"""
    chars = [ch for ch in str(text or "") if not ch.isspace()]
    return bool(chars) and all(ord(ch) >= 0xE000 for ch in chars)


def _truncate_cells(text: str, max_cells: int) -> tuple[str, bool]:
    if max_cells <= 0:
        return "", bool(text)
    out: list[str] = []
    used = 0
    for ch in text:
        w = _cell_width(ch)
        if w <= 0:
            continue
        if used + w > max_cells:
            return "".join(out), True
        out.append(ch)
        used += w
    return "".join(out), False


def _span_free(grid: list[list[str]], row: int, col: int, width: int) -> bool:
    if row < 0 or row >= len(grid):
        return False
    cols = len(grid[0])
    if col < 0 or col + width > cols:
        return False
    for c in range(col, col + width):
        if grid[row][c] != " ":
            return False
    return True


def _write_cells(grid: list[list[str]], row: int, col: int, text: str, max_cells: int) -> tuple[int, bool]:
    """写入文本（不检查占用，调用方先检查 free span）。返回实际占列数与是否截断。"""
    cols = len(grid[0])
    used = 0
    truncated = False
    c = col
    for ch in text:
        w = _cell_width(ch)
        if w <= 0:
            continue
        if c + w > cols or used + w > max_cells:
            truncated = True
            break
        grid[row][c] = ch
        if w == 2:
            grid[row][c + 1] = WIDE_CONT
        c += w
        used += w
    return used, truncated


def render_canvas(window_title: str, window_rect: list[int], elements: list[dict[str, Any]],
                  *, cols: int = CANVAS_DEFAULT_COLS, max_rows: int = CANVAS_MAX_ROWS,
                  max_elements: int = CANVAS_MAX_ELEMENTS) -> dict[str, Any]:
    """把窗口（及交互元素）投影成 ASCII 文本画。

    elements: [{'id','role','name','bbox_xywh','interactive','enabled','offscreen'}]
    - 每个画出的元素在格子里标 `#编号` + 名称（放不下则截断/仅留编号）；
    - 记录 visible_ids（编号可见的元素）、碰撞/截断统计与渲染耗时。
    """
    t0 = time.perf_counter()
    l, t, r, b = [int(v) for v in window_rect]
    win_w = max(1, r - l)
    win_h = max(1, b - t)
    rows = int(round((cols * win_h) / win_w / 2.0))
    rows = max(20, min(max_rows, rows))
    grid = [[" "] * cols for _ in range(rows)]
    # 边框
    grid[0] = ["-"] * cols
    grid[0][0] = "+"
    grid[0][cols - 1] = "+"
    grid[rows - 1] = ["-"] * cols
    grid[rows - 1][0] = "+"
    grid[rows - 1][cols - 1] = "+"
    for rr in range(1, rows - 1):
        grid[rr][0] = "|"
        grid[rr][cols - 1] = "|"
    title, title_clipped = _truncate_cells(f" {_clean_text(window_title, 70)} ", cols - 4)
    _write_cells(grid, 0, 2, title, cols - 4)

    candidates = [
        e for e in elements
        if e.get("interactive") and e.get("enabled", True)
        and not e.get("offscreen") and str(e.get("name") or "").strip()
    ]
    # 先小后大：小按钮更容易被挤出格子
    candidates.sort(key=lambda e: (e.get("bbox_xywh") or [0, 0, 0, 0])[2] * (e.get("bbox_xywh") or [0, 0, 0, 0])[3])
    visible_ids: set[int] = set()
    clipped_ids: list[int] = []
    omitted_ids: list[int] = []
    collisions = 0

    def _map_pos(x: int, y: int) -> tuple[int, int]:
        cx = 1 + int(round(((x - l) / win_w) * (cols - 2)))
        cy = 1 + int(round(((y - t) / win_h) * (rows - 2)))
        return max(1, min(cols - 2, cx)), max(1, min(rows - 2, cy))

    for elem in candidates[:max_elements]:
        eid = int(elem["id"])
        x, y, w, h = elem.get("bbox_xywh") or [0, 0, 0, 0]
        cx, cy = _map_pos(x, y)
        w_cells = max(4, int(round((w / win_w) * (cols - 2))))
        w_cells = min(w_cells, cols - 2 - cx if cx < cols - 2 else 4)
        name = _clean_text(elem.get("name"), 36)
        full_label = f"#{eid} {name}".rstrip()
        max_avail = max(1, min(max(w_cells, len(f"#{eid}")), cols - 2 - cx + 1))
        label, was_clipped = _truncate_cells(full_label, max_avail)
        placed = False
        # 在 bbox 行内向右找空位；不行就退化为只放编号
        for offset in range(0, 4):
            try_col = cx + offset
            if try_col + _text_cells(label) > cols - 1:
                continue
            if _span_free(grid, cy, try_col, _text_cells(label)):
                _write_cells(grid, cy, try_col, label, cols - 1 - try_col)
                placed = True
                break
        if not placed and label != f"#{eid}":
            marker = f"#{eid}"
            for offset in range(0, 6):
                try_col = cx + offset
                if try_col + _text_cells(marker) > cols - 1:
                    continue
                if _span_free(grid, cy, try_col, _text_cells(marker)):
                    _write_cells(grid, cy, try_col, marker, cols - 1 - try_col)
                    placed = True
                    was_clipped = True
                    break
        if placed:
            visible_ids.add(eid)
            if was_clipped:
                clipped_ids.append(eid)
        else:
            collisions += 1
            omitted_ids.append(eid)
    # 超过 max_elements 的也记为 omitted
    for elem in candidates[max_elements:]:
        omitted_ids.append(int(elem["id"]))

    # 可见文字（Text 名称 / Edit·Document 的值）：只填空闲格子，不挤占交互元素的编号
    text_drawn = 0
    text_skipped = 0
    for elem in elements:
        if elem.get("interactive") and elem.get("enabled", True) and str(elem.get("name") or "").strip():
            continue  # 已按交互元素画过（或候选外）
        role = elem.get("role") or ""
        raw = ""
        if role == "Text":
            raw = str(elem.get("name") or "").strip()
        elif role in VALUE_ROLES:
            raw = str(elem.get("value") or "").strip()
        if not raw or _glyph_only(raw):
            continue
        x, y, w, h = elem.get("bbox_xywh") or [0, 0, 0, 0]
        cx, cy = _map_pos(x, y)
        max_cells = max(2, min(cols - 2 - cx, max(2, int(round((w / win_w) * (cols - 2))))))
        text, _ = _truncate_cells(_clean_text(raw, 60), max_cells)
        if not text:
            text_skipped += 1
            continue
        placed_txt = False
        for row_offset in range(0, 3):
            rr = cy + row_offset
            if rr < 1 or rr > rows - 2:
                continue
            width = _text_cells(text)
            if cx + width > cols - 1:
                continue
            if _span_free(grid, rr, cx, width):
                _write_cells(grid, rr, cx, text, cols - 1 - cx)
                placed_txt = True
                break
        if placed_txt:
            text_drawn += 1
        else:
            text_skipped += 1
    text = "\n".join("".join(ch for ch in row if ch != WIDE_CONT) for row in grid)
    toks = count_tokens(text)
    render_ms = (time.perf_counter() - t0) * 1000
    return {
        "text": text,
        "cols": cols,
        "rows": rows,
        "visible_ids": sorted(visible_ids),
        "clipped_ids": sorted(clipped_ids),
        "omitted_ids": sorted(omitted_ids),
        "stats": {
            "candidate_elements": len(candidates),
            "drawn_elements": len(visible_ids),
            "clipped_elements": len(clipped_ids),
            "omitted_elements": len(omitted_ids),
            "text_drawn": text_drawn,
            "text_skipped": text_skipped,
            "collisions": collisions,
            "title_clipped": title_clipped,
            "chars": len(text),
            "utf8_bytes": len(text.encode("utf-8")),
            "tokens_o200k": toks["o200k_base"],
            "tokens_cl100k": toks["cl100k_base"],
            "render_ms": round(render_ms, 2),
        },
    }


# ---------------------------------------------------------------------------
# 纯逻辑：任务采样
# ---------------------------------------------------------------------------

def _evenly_sample(items: list[Any], count: int) -> list[Any]:
    if count <= 0 or not items:
        return []
    if len(items) <= count:
        return list(items)
    if count == 1:
        return [items[len(items) // 2]]
    idxs = sorted({round(i * (len(items) - 1) / (count - 1)) for i in range(count)})
    return [items[i] for i in idxs]


def build_tasks(nodes: list[dict[str, Any]], stream_lines: list[dict[str, Any]],
                window_key: str, window_rect: list[int], *, max_tasks: int = 6) -> list[dict[str, Any]]:
    """从真实窗口采样可点击任务（名称唯一、可见、enabled、非空）。"""
    path_to_line = {line["path"]: line for line in stream_lines}
    name_count: dict[str, int] = {}
    clickable: list[dict[str, Any]] = []
    wl, wt, wr, wb = window_rect
    for node in nodes:
        role = node.get("role") or ""
        if role not in CLICK_TARGET_ROLES:
            continue
        name = str(node.get("name") or "").strip()
        if not name or len(name) > 60 or "\n" in name or "\r" in name:
            continue
        if not node.get("enabled", True) or node.get("offscreen"):
            continue
        bbox = node.get("bbox") or [0, 0, 0, 0]
        if bbox[2] - bbox[0] < 6 or bbox[3] - bbox[1] < 6:
            continue
        # 必须与窗口有交集（屏幕内）
        if bbox[2] <= wl or bbox[0] >= wr or bbox[3] <= wt or bbox[1] >= wb:
            continue
        clickable.append(node)
        name_count[name] = name_count.get(name, 0) + 1
    clickable = [n for n in clickable if name_count.get(str(n.get("name") or "").strip(), 0) == 1]
    clickable.sort(key=lambda n: ((n.get("bbox") or [0, 0, 0, 0])[1], (n.get("bbox") or [0, 0, 0, 0])[0]))
    sampled = _evenly_sample(clickable, max_tasks)
    tasks: list[dict[str, Any]] = []
    for idx, node in enumerate(sampled):
        line = path_to_line.get(node.get("path") or "")
        if not line:
            continue
        role = node.get("role") or "Button"
        name = str(node.get("name") or "").strip()
        instruction = f"点击{ROLE_ZH.get(role, '')}「{name}」"
        tasks.append({
            "task_id": f"{window_key}-{idx}",
            "window_key": window_key,
            "instruction": instruction,
            "target_id": line["id"],
            "target_role": role,
            "target_name": name,
            "target_bbox_xywh": line["bbox_xywh"],
            "target_path": node.get("path"),
        })
    return tasks


# ---------------------------------------------------------------------------
# 纯逻辑：增量 patch（文本流按 path 比对；文本画按行 diff）
# ---------------------------------------------------------------------------

def _strip_stream_id(line: str) -> str:
    return re.sub(r"^\[\d+\]\s*", "", line)


def compute_stream_patch(before_nodes: list[dict[str, Any]], after_nodes: list[dict[str, Any]],
                         window_title: str, window_rect: list[int],
                         *, before_version: int = 1, after_version: int = 2) -> dict[str, Any]:
    t0 = time.perf_counter()
    before = serialize_stream(before_nodes, window_title, window_rect, version=before_version)
    after = serialize_stream(after_nodes, window_title, window_rect, version=after_version)
    before_by_path = {line["path"]: line for line in before["lines"]}
    after_by_path = {line["path"]: line for line in after["lines"]}
    added: list[str] = []
    removed: list[str] = []
    changed: list[str] = []
    for path, line in after_by_path.items():
        old = before_by_path.get(path)
        if old is None:
            added.append(f"+ {line['line']}")
        elif _strip_stream_id(old["line"]) != _strip_stream_id(line["line"]):
            changed.append(f"~ {line['line']}")
    for path, line in before_by_path.items():
        if path not in after_by_path:
            removed.append(f"- {line['line']}")
    patch_lines = [f"PATCH stream base=v{before_version} version=v{after_version}"]
    patch_lines += added + changed + removed
    patch_text = "\n".join(patch_lines)
    toks = count_tokens(patch_text)
    return {
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "unchanged": len(before_by_path) - len(removed) - sum(
            1 for p, l in before_by_path.items()
            if p in after_by_path and _strip_stream_id(l["line"]) == _strip_stream_id(after_by_path[p]["line"])
        ),
        "full_before_chars": before["stats"]["chars"],
        "full_before_tokens_o200k": before["stats"]["tokens_o200k"],
        "patch_text": patch_text,
        "patch_chars": len(patch_text),
        "patch_tokens_o200k": toks["o200k_base"],
        "patch_tokens_cl100k": toks["cl100k_base"],
        "diff_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


def compute_canvas_patch(before_text: str, after_text: str) -> dict[str, Any]:
    t0 = time.perf_counter()
    matcher = difflib.SequenceMatcher(None, before_text.splitlines(), after_text.splitlines())
    changed_rows: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for j in range(j1, j2):
            changed_rows.append(f"~{j + 1}: {after_text.splitlines()[j]}")
    patch_text = f"PATCH canvas rows={len(changed_rows)}\n" + "\n".join(changed_rows)
    toks = count_tokens(patch_text)
    return {
        "changed_rows": len(changed_rows),
        "full_before_chars": len(before_text),
        "full_before_tokens_o200k": count_tokens(before_text)["o200k_base"],
        "patch_text": patch_text,
        "patch_chars": len(patch_text),
        "patch_tokens_o200k": toks["o200k_base"],
        "diff_ms": round((time.perf_counter() - t0) * 1000, 2),
    }


# ---------------------------------------------------------------------------
# 宿主机：UIA 采集
# ---------------------------------------------------------------------------

def _host_uia_imports():
    import uiautomation as auto  # type: ignore
    import win32gui  # type: ignore
    import win32process  # type: ignore

    return auto, win32gui, win32process


def _get_value(control: Any, role: str) -> str:
    if role not in VALUE_ROLES:
        return ""
    try:
        pattern = control.GetValuePattern()
        value = getattr(pattern, "Value", "") if pattern else ""
        return str(value or "")[:200]
    except Exception:
        return ""


def capture_uia_tree(hwnd: int, *, max_nodes: int = 3000, max_depth: int = 30,
                     runs: int = 3) -> dict[str, Any]:
    """抓取一次窗口 UIA 树的真实耗时（重复 runs 次，返回最后一次节点 + 每次计时）。"""
    auto, win32gui, win32process = _host_uia_imports()
    title = win32gui.GetWindowText(hwnd)
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    win_rect = list(win32gui.GetWindowRect(hwnd))
    timings: list[dict[str, Any]] = []
    last_nodes: list[dict[str, Any]] = []
    truncated = False
    for _ in range(max(1, runs)):
        t0 = time.perf_counter()
        ctrl = auto.ControlFromHandle(hwnd)
        t1 = time.perf_counter()
        nodes: list[dict[str, Any]] = []
        stack: list[tuple[Any, str, int, int | None]] = [(ctrl, "", 0, None)]
        truncated = False
        while stack:
            control, path, depth, parent_id = stack.pop()
            if len(nodes) >= max_nodes:
                truncated = True
                break
            index = len(nodes)
            role = "Unknown"
            name = ""
            bbox = [0, 0, 0, 0]
            enabled = False
            offscreen = False
            value = ""
            try:
                role_raw = control.ControlTypeName
                role = normalize_role(role_raw)
            except Exception:
                role_raw = ""
            try:
                name = str(control.Name or "")
            except Exception:
                name = ""
            try:
                rect = control.BoundingRectangle
                bbox = [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)]
            except Exception:
                bbox = [0, 0, 0, 0]
            try:
                enabled = bool(control.IsEnabled)
            except Exception:
                enabled = False
            try:
                offscreen = bool(control.IsOffscreen)
            except Exception:
                offscreen = False
            if role in VALUE_ROLES:
                value = _get_value(control, role)
            automation_id = ""
            try:
                automation_id = str(control.AutomationId or "")
            except Exception:
                automation_id = ""
            nodes.append({
                "index": index,
                "path": path or "root",
                "parent_index": parent_id,
                "depth": depth,
                "role": role,
                "role_raw": role_raw,
                "name": name,
                "value": value,
                "automation_id": automation_id,
                "bbox": bbox,
                "enabled": enabled,
                "offscreen": offscreen,
                "interactive": is_interactive_role(role),
            })
            if depth < max_depth:
                try:
                    children = control.GetChildren()
                except Exception:
                    children = []
                for ci in range(len(children) - 1, -1, -1):
                    child_path = str(ci) if not path else f"{path}.{ci}"
                    stack.append((children[ci], child_path, depth + 1, index))
        t2 = time.perf_counter()
        timings.append({
            "control_from_handle_ms": round((t1 - t0) * 1000, 2),
            "walk_ms": round((t2 - t1) * 1000, 2),
            "total_ms": round((t2 - t0) * 1000, 2),
            "nodes": len(nodes),
        })
        last_nodes = nodes
    totals = sorted(t["total_ms"] for t in timings)
    median = totals[len(totals) // 2]
    return {
        "title": title,
        "pid": pid,
        "hwnd": hwnd,
        "window_rect": win_rect,
        "nodes": last_nodes,
        "truncated": truncated,
        "timings": timings,
        "capture_median_ms": median,
    }


# ---------------------------------------------------------------------------
# 宿主机：窗口发现 / 启动应用
# ---------------------------------------------------------------------------

def _enum_windows():
    import win32gui  # type: ignore
    import win32process  # type: ignore

    out: list[dict[str, Any]] = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            cls = win32gui.GetClassName(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            out.append({"hwnd": hwnd, "pid": pid, "title": title, "class": cls})

    win32gui.EnumWindows(cb, None)
    return out


def _find_window(*, cls: str | None = None, title_contains: str | None = None,
                 title_exact: str | None = None, timeout: float = 0.0) -> dict[str, Any] | None:
    deadline = time.time() + max(0.0, timeout)
    while True:
        for w in _enum_windows():
            if cls and w["class"] != cls:
                continue
            if title_contains and title_contains.lower() not in w["title"].lower():
                continue
            if title_exact and w["title"] != title_exact:
                continue
            return w
        if time.time() >= deadline:
            return None
        time.sleep(0.3)


def _write_test_html() -> str:
    html = """<!doctype html>
<html><head><meta charset="utf-8"><title>UI MVP Test Page</title></head>
<body>
<h1>UI MVP 测试页面</h1>
<p>这是一个用于文本流与文本画测试的本地页面。</p>
<form>
<label>姓名 <input name="fullname" placeholder="请输入姓名"></label>
<label>邮箱 <input name="email" placeholder="请输入邮箱"></label>
<label>备注 <textarea name="note"></textarea></label>
<button type="button">提交保存</button>
<button type="button">重置表单</button>
<button type="button" disabled>不可用按钮</button>
</form>
<ul>
<li><a href="#help">帮助文档</a></li>
<li><a href="#about">关于我们</a></li>
<li><a href="#contact">联系客服</a></li>
</ul>
<table border="1"><tr><th>项目</th><th>数量</th><th>状态</th></tr>
<tr><td>苹果</td><td>3</td><td>已入库</td></tr>
<tr><td>香蕉</td><td>5</td><td>待验收</td></tr></table>
</body></html>"""
    path = os.path.join(tempfile.gettempdir(), "ui_mvp_test.html")
    Path(path).write_text(html, encoding="utf-8")
    return path


def _launch_apps() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """准备 5 个测试窗口：Notepad / Calculator / Explorer / Edge local page / ZCode。

    返回 (targets, owned) —— owned 记录需要清理的窗口/进程信息。
    """
    import psutil  # type: ignore

    targets: list[dict[str, Any]] = []
    owned: dict[str, Any] = {}

    # 1) Notepad：若已有就复用；否则新开（不主动关闭用户窗口）
    np = _find_window(cls="Notepad", timeout=1.0)
    if np is None:
        tmp = os.path.join(tempfile.gettempdir(), "ui_mvp_note.txt")
        Path(tmp).write_text("UI MVP notepad sample\n", encoding="utf-8")
        subprocess.Popen(["notepad.exe", tmp])
        np = _find_window(cls="Notepad", timeout=8.0)
    if np:
        targets.append({"key": "notepad", "window": np, "max_nodes": 2500, "max_depth": 25})

    # 2) Calculator
    calc = _find_window(cls="ApplicationFrameWindow", title_contains="Calculator", timeout=0.5)
    if calc is None:
        subprocess.Popen(["calc.exe"])
        calc = _find_window(cls="ApplicationFrameWindow", title_contains="Calculator", timeout=8.0)
    if calc:
        targets.append({"key": "calculator", "window": calc, "max_nodes": 1000, "max_depth": 20})
        owned["calculator_hwnd"] = calc["hwnd"]

    # 3) Explorer
    exp = _find_window(cls="CabinetWClass", timeout=1.0)
    if exp is None:
        subprocess.Popen(["explorer.exe", r"C:\Windows"])
        exp = _find_window(cls="CabinetWClass", timeout=8.0)
    if exp:
        targets.append({"key": "explorer", "window": exp, "max_nodes": 2500, "max_depth": 25})
        owned["explorer_hwnd"] = exp["hwnd"]

    # 4) Edge 本地测试页（独立 user-data-dir，不碰用户现有 Edge 窗口）
    edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
    if os.path.exists(edge_exe):
        html_path = _write_test_html()
        profile = os.path.join(tempfile.gettempdir(), "edge_ui_mvp_profile")
        shutil.rmtree(profile, ignore_errors=True)
        url = "file:///" + html_path.replace("\\", "/")
        proc = subprocess.Popen([
            edge_exe, "--guest", "--new-window", "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--disable-features=msEdgeFirstRunExperience,msEdgeSyncFlow,msImplicitSignin",
            f"--user-data-dir={profile}", url,
        ])
        edge_win = _find_window(cls="Chrome_WidgetWin_1", title_contains="UI MVP Test Page", timeout=15.0)
        if edge_win:
            targets.append({"key": "edge", "window": edge_win, "max_nodes": 3000, "max_depth": 30})
            owned["edge_pid"] = proc.pid
            owned["edge_profile"] = profile
            owned["edge_hwnd"] = edge_win["hwnd"]

    # 5) ZCode（Electron，现存窗口；仅只读采集结构，不关闭；不参与 grounding，避免把
    #    对话界面内容发给外部模型）
    zc = _find_window(cls="Chrome_WidgetWin_1", title_exact="ZCode", timeout=0.5)
    if zc:
        targets.append({"key": "zcode", "window": zc, "max_nodes": 1500, "max_depth": 22, "skip_tasks": True})

    return targets, owned


def _close_owned_windows(owned: dict[str, Any]) -> None:
    """关闭本次启动的窗口/进程（不关闭用户原有的 Notepad/ZCode）。"""
    import win32con  # type: ignore
    import win32gui  # type: ignore
    import psutil  # type: ignore

    for key in ("calculator_hwnd", "explorer_hwnd", "edge_hwnd"):
        hwnd = owned.get(key)
        if hwnd:
            try:
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
    profile = str(owned.get("edge_profile") or "")
    if profile:
        time.sleep(0.8)
        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmdline = " ".join(proc.info.get("cmdline") or [])
                if profile.lower() in cmdline.lower():
                    proc.kill()
            except Exception:
                pass


def cmd_capture(args: argparse.Namespace) -> int:
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    targets, owned = _launch_apps()
    captures: dict[str, Any] = {
        "meta": {
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "screen": _screen_size(),
            "platform": "windows",
            "notes": "UIA tree via uiautomation; text stream / ASCII canvas are deterministic serializers",
            "grounding_skip_windows": ["notepad", "zcode"],
        },
        "windows": {},
        "patch_test": None,
    }
    print(f"[capture] targets: {[t['key'] for t in targets]}")
    try:
        for target in targets:
            key = target["key"]
            win = target["window"]
            print(f"[capture] {key}: {win['title']!r} hwnd={win['hwnd']} pid={win['pid']}")
            cap = capture_uia_tree(
                win["hwnd"], max_nodes=target["max_nodes"], max_depth=target["max_depth"],
                runs=args.runs,
            )
            stream = serialize_stream(cap["nodes"], cap["title"], cap["window_rect"])
            # 为画布准备带 id 的元素（与 stream lines 的 id 对应）
            canvas_elements: list[dict[str, Any]] = []
            node_by_path = {n["path"]: n for n in cap["nodes"]}
            for line in stream["lines"]:
                node = node_by_path.get(line["path"]) or {}
                canvas_elements.append({
                    "id": line["id"],
                    "role": line["role"],
                    "name": line["name"],
                    "value": node.get("value") or "",
                    "bbox_xywh": line["bbox_xywh"],
                    "interactive": bool(node.get("interactive")),
                    "enabled": bool(node.get("enabled", True)),
                    "offscreen": bool(node.get("offscreen")),
                })
            canvas = render_canvas(cap["title"], cap["window_rect"], canvas_elements)
            tasks = [] if target.get("skip_tasks") else build_tasks(
                cap["nodes"], stream["lines"], key, cap["window_rect"], max_tasks=8
            )
            visible = set(canvas["visible_ids"])
            for task in tasks:
                task["canvas_visible"] = task["target_id"] in visible
            window_result = {
                "key": key,
                "title": cap["title"],
                "hwnd": cap["hwnd"],
                "pid": cap["pid"],
                "window_rect": cap["window_rect"],
                "node_count": len(cap["nodes"]),
                "truncated": cap["truncated"],
                "capture_timings": cap["timings"],
                "capture_median_ms": cap["capture_median_ms"],
                "nodes": cap["nodes"],
                "stream": {
                    "text": stream["text"],
                    "stats": stream["stats"],
                    "line_count": len(stream["lines"]),
                },
                "canvas": {
                    "text": canvas["text"],
                    "cols": canvas["cols"],
                    "rows": canvas["rows"],
                    "visible_ids": canvas["visible_ids"],
                    "clipped_ids": canvas["clipped_ids"],
                    "omitted_ids": canvas["omitted_ids"],
                    "stats": canvas["stats"],
                },
                "tasks": tasks,
            }
            captures["windows"][key] = window_result
            print(
                f"[capture]   nodes={len(cap['nodes'])} truncated={cap['truncated']} "
                f"median_ms={cap['capture_median_ms']} stream_tokens={stream['stats']['tokens_o200k']} "
                f"canvas_tokens={canvas['stats']['tokens_o200k']} tasks={len(tasks)}"
            )

        # Patch 测试：Calculator 后台 Invoke 数字 7，对比点击前后文本流/文本画增量
        calc = captures["windows"].get("calculator")
        if calc:
            print("[capture] patch test: Calculator invoke 'Seven'")
            before_nodes = calc["nodes"]
            before_stream = serialize_stream(before_nodes, calc["title"], calc["window_rect"], version=1)
            before_canvas = render_canvas(calc["title"], calc["window_rect"], _canvas_elements_from_nodes(before_nodes, before_stream["lines"]))
            invoked = _invoke_calculator_button(calc["hwnd"], "Seven")
            time.sleep(0.6)
            after_cap = capture_uia_tree(calc["hwnd"], max_nodes=1000, max_depth=20, runs=1)
            after_stream = serialize_stream(after_cap["nodes"], after_cap["title"], after_cap["window_rect"], version=2)
            after_canvas = render_canvas(after_cap["title"], after_cap["window_rect"], _canvas_elements_from_nodes(after_cap["nodes"], after_stream["lines"]))
            stream_patch = compute_stream_patch(
                before_nodes, after_cap["nodes"], calc["title"], calc["window_rect"],
                before_version=1, after_version=2,
            )
            canvas_patch = compute_canvas_patch(before_canvas["text"], after_canvas["text"])
            captures["patch_test"] = {
                "window": "calculator",
                "action": "UIA InvokePattern(button='Seven')",
                "invoked": invoked,
                "before_nodes": len(before_nodes),
                "after_nodes": len(after_cap["nodes"]),
                "capture_after_ms": after_cap["capture_median_ms"],
                "stream": stream_patch,
                "canvas": canvas_patch,
            }
            print(
                f"[capture]   stream patch +{stream_patch['added']} ~{stream_patch['changed']} "
                f"-{stream_patch['removed']} patch_tokens={stream_patch['patch_tokens_o200k']} "
                f"canvas_patch_rows={canvas_patch['changed_rows']} tokens={canvas_patch['patch_tokens_o200k']}"
            )
            # 恢复显示：点击 Clear
            _invoke_calculator_button(calc["hwnd"], "Clear")
    finally:
        if not args.keep_windows:
            _close_owned_windows(owned)
    captures["meta"]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out_path.write_text(json.dumps(captures, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[capture] wrote {out_path}")
    return 0


def _canvas_elements_from_nodes(nodes: list[dict[str, Any]], lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    node_by_path = {n["path"]: n for n in nodes}
    out: list[dict[str, Any]] = []
    for line in lines:
        node = node_by_path.get(line["path"]) or {}
        out.append({
            "id": line["id"],
            "role": line["role"],
            "name": line["name"],
            "value": node.get("value") or "",
            "bbox_xywh": line["bbox_xywh"],
            "interactive": bool(node.get("interactive")),
            "enabled": bool(node.get("enabled", True)),
            "offscreen": bool(node.get("offscreen")),
        })
    return out


def _screen_size() -> list[int]:
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        size = [root.winfo_screenwidth(), root.winfo_screenheight()]
        root.destroy()
        return size
    except Exception:
        return [0, 0]


def _invoke_calculator_button(hwnd: int, name: str) -> bool:
    auto, _, _ = _host_uia_imports()
    try:
        root = auto.ControlFromHandle(hwnd)
        found: list[Any] = []

        def walk(ctrl, depth=0):
            if depth > 12 or found:
                return
            try:
                if ctrl.ControlTypeName == "ButtonControl" and str(ctrl.Name or "") == name:
                    found.append(ctrl)
                    return
                for ch in ctrl.GetChildren():
                    walk(ch, depth + 1)
            except Exception:
                pass

        walk(root)
        if not found:
            return False
        found[0].GetInvokePattern().Invoke()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[capture] invoke {name} failed: {exc}")
        return False


# ---------------------------------------------------------------------------
# 容器内：模型 grounding 评测
# ---------------------------------------------------------------------------

def _extract_content(result: Any) -> str:
    content = getattr(result, "content", result)
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content or "")


def _parse_grounding_id(text: str) -> int | None:
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.S)
    # 先尝试 JSON
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            val = obj.get("id", obj.get("element_id", obj.get("element")))
            if isinstance(val, (int, float)):
                return int(val)
            if isinstance(val, str) and re.search(r"\d+", val):
                return int(re.search(r"\d+", val).group(0))
    except Exception:
        pass
    m = re.search(r'"?id"?\s*[:=]\s*"?(\d{1,5})"?', raw)
    if m:
        return int(m.group(1))
    m = re.search(r"#(\d{1,5})|\b(\d{1,5})\b", raw)
    if m:
        return int(m.group(1) or m.group(2))
    return None


def _usage_from_result(result: Any) -> tuple[int | None, int | None]:
    usage = getattr(result, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        usage = {}
    if not usage:
        meta = getattr(result, "response_metadata", None) or {}
        usage = meta.get("token_usage") or meta.get("usage") or {}
    input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens")
    output_tokens = usage.get("output_tokens") or usage.get("completion_tokens")
    return (int(input_tokens) if input_tokens is not None else None,
            int(output_tokens) if output_tokens is not None else None)


def _safe_model_ref(llm: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for attr in ("_effective_model_ref", "_requested_model_ref"):
        ref = getattr(llm, attr, None)
        if isinstance(ref, dict):
            for key in ("provider", "model_name", "model", "name", "tier", "model_id", "id"):
                if key in ref and ref.get(key) is not None:
                    out[key] = ref[key]
            if out:
                break
    out["llm_class"] = type(llm).__name__
    return out


def cmd_grounding(args: argparse.Namespace) -> int:
    # 容器内以 `python scripts/ui_stream_mvp.py` 运行时 sys.path[0] 是 scripts/，
    # 需要把 api 根目录加进来，才能 import internal.*
    api_root = str(Path(__file__).resolve().parents[1])
    if api_root not in sys.path:
        sys.path.insert(0, api_root)
    from langchain_core.messages import HumanMessage, SystemMessage

    from internal.service.language_model_service import LanguageModelService

    input_path = Path(args.input)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    captures = json.loads(input_path.read_text(encoding="utf-8"))

    # 容器内路径映射：脚本在 /app/api 下运行
    llm = LanguageModelService.get_chat_model_by_tier(args.tier)
    model_ref = _safe_model_ref(llm)
    print(f"[grounding] tier={args.tier} model_ref={model_ref}")

    system_prompt = (
        "你是界面操作定位助手。下面会给出一个窗口的界面表示（文本流或文本画）。"
        "请根据用户指令找到应当操作的元素，只输出最终元素编号。"
        '严格输出 JSON：{"id": 编号}。不要输出任何解释。'
    )

    # 先做一次预热（不计入统计）
    warm0 = time.perf_counter()
    try:
        llm.invoke([HumanMessage(content="只回复 JSON：{\"id\": 0}")])
    except Exception as exc:  # noqa: BLE001
        print(f"[grounding] warmup failed: {exc}")
    warmup_ms = round((time.perf_counter() - warm0) * 1000, 1)
    print(f"[grounding] warmup_ms={warmup_ms}")

    conditions = [c.strip() for c in str(args.conditions).split(",") if c.strip()]
    results: list[dict[str, Any]] = []
    skip_windows = set(captures.get("meta", {}).get("grounding_skip_windows") or [])
    for wkey, win in captures.get("windows", {}).items():
        tasks = win.get("tasks") or []
        if not tasks:
            print(f"[grounding] {wkey}: no tasks (skipped)")
            continue
        if wkey in skip_windows:
            print(f"[grounding] {wkey}: skip grounding (privacy/exclude list)")
            continue
        stream_text = win["stream"]["text"]
        canvas_text = win["canvas"]["text"]
        reps = {
            "stream": f"[文本流]\n{stream_text}",
            "canvas": f"[文本画]（每个可交互元素以 #编号 标记，编号即元素 id）\n{canvas_text}",
            "stream_canvas": f"[文本流]\n{stream_text}\n\n[文本画]（编号即元素 id）\n{canvas_text}",
        }
        for task in tasks:
            for cond in conditions:
                if cond not in reps:
                    continue
                user_prompt = (
                    f"窗口：{win['title']}\n\n{reps[cond]}\n\n"
                    f"指令：{task['instruction']}\n\n请输出 JSON：{{\"id\": 编号}}"
                )
                t0 = time.perf_counter()
                error = ""
                raw = ""
                result = None
                try:
                    result = llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
                    raw = _extract_content(result)
                except Exception as exc:  # noqa: BLE001
                    error = f"{type(exc).__name__}: {str(exc)[:300]}"
                latency_ms = round((time.perf_counter() - t0) * 1000, 1)
                in_tok, out_tok = _usage_from_result(result) if result is not None else (None, None)
                parsed = _parse_grounding_id(raw) if raw else None
                exact = parsed is not None and parsed == task["target_id"]
                canvas_visible = bool(task.get("canvas_visible", False))
                if cond == "canvas" and not canvas_visible:
                    # 目标不在文本画里，模型不可能答对；仍记录以便统计“可见目标准确率”
                    pass
                results.append({
                    "window_key": wkey,
                    "task_id": task["task_id"],
                    "instruction": task["instruction"],
                    "target_id": task["target_id"],
                    "target_name": task["target_name"],
                    "target_role": task["target_role"],
                    "condition": cond,
                    "canvas_target_visible": canvas_visible,
                    "parsed_id": parsed,
                    "correct": exact,
                    "name_correct": parsed is not None and parsed == task["target_id"],
                    "error": error,
                    "raw_reply": str(raw)[:300],
                    "latency_ms": latency_ms,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                })
                print(
                    f"[grounding] {wkey} {task['task_id']} {cond}: "
                    f"{'OK' if exact else 'MISS'} parsed={parsed} target={task['target_id']} "
                    f"latency={latency_ms}ms in={in_tok} out={out_tok}"
                )

    # 汇总
    summary: dict[str, Any] = {"model_ref": model_ref, "warmup_ms": warmup_ms, "by_condition": {}, "by_window": {}}
    for cond in conditions:
        rows = [r for r in results if r["condition"] == cond]
        if not rows:
            continue
        lat = sorted(r["latency_ms"] for r in rows)
        in_toks = [r["input_tokens"] for r in rows if r["input_tokens"] is not None]
        out_toks = [r["output_tokens"] for r in rows if r["output_tokens"] is not None]
        summary["by_condition"][cond] = {
            "tasks": len(rows),
            "correct": sum(1 for r in rows if r["correct"]),
            "accuracy": round(sum(1 for r in rows if r["correct"]) / len(rows), 4),
            "errors": sum(1 for r in rows if r["error"]),
            "parse_failures": sum(1 for r in rows if r["parsed_id"] is None),
            "latency_ms_mean": round(sum(lat) / len(lat), 1),
            "latency_ms_p50": lat[len(lat) // 2],
            "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))],
            "input_tokens_mean": round(sum(in_toks) / len(in_toks), 1) if in_toks else None,
            "output_tokens_mean": round(sum(out_toks) / len(out_toks), 1) if out_toks else None,
        }
    for wkey in captures.get("windows", {}):
        for cond in conditions:
            rows = [r for r in results if r["window_key"] == wkey and r["condition"] == cond]
            if not rows:
                continue
            summary["by_window"].setdefault(wkey, {})[cond] = {
                "tasks": len(rows),
                "correct": sum(1 for r in rows if r["correct"]),
                "accuracy": round(sum(1 for r in rows if r["correct"]) / len(rows), 4),
                "visible_targets": sum(1 for r in rows if r["canvas_target_visible"]),
            }
    output = {"summary": summary, "results": results}
    output_path.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[grounding] wrote {output_path}")
    print(json.dumps(summary["by_condition"], ensure_ascii=False, indent=1))
    return 0


# ---------------------------------------------------------------------------
# 宿主机：报告
# ---------------------------------------------------------------------------

def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def cmd_report(args: argparse.Namespace) -> int:
    captures = json.loads(Path(args.captures).read_text(encoding="utf-8"))
    grounding = json.loads(Path(args.grounding).read_text(encoding="utf-8")) if args.grounding else None
    lines: list[str] = []
    lines.append("# UI 文本流 / 文本画 MVP 实测报告")
    lines.append("")
    lines.append(f"- 捕获时间：{captures.get('meta', {}).get('started_at')} ~ {captures.get('meta', {}).get('finished_at')}")
    lines.append(f"- 屏幕：{captures.get('meta', {}).get('screen')}")
    lines.append("- 数据来源：真实 Windows 桌面 UIA 树（uiautomation）；文本流/文本画为确定性序列化器；"
                 "grounding 模型为平台模型池 tier1。")
    lines.append("")
    lines.append("## 1. 采集与表示体积（每窗口）")
    lines.append("")
    lines.append("| 窗口 | 节点数(截断) | 采集耗时常/中位 ms | 文本流元素 | 流 chars | 流 tokens(o200k) | 画布 tokens | 画布 chars | 画布耗时 ms | 任务数 | 画布目标可见 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for wkey, win in captures.get("windows", {}).items():
        t = win["capture_timings"]
        med = win["capture_median_ms"]
        s = win["stream"]["stats"]
        c = win["canvas"]["stats"]
        tasks = win.get("tasks") or []
        vis = sum(1 for x in tasks if x.get("canvas_visible"))
        lines.append(
            f"| {wkey} | {win['node_count']}{' (截断)' if win.get('truncated') else ''} | "
            f"{med} (runs={len(t)}) | {s['included_elements']} | {s['chars']} | {s['tokens_o200k']} | "
            f"{c['tokens_o200k']} | {c['chars']} | {c['render_ms']} | {len(tasks)} | {vis}/{len(tasks)} |"
        )
    lines.append("")
    lines.append("## 2. 文本画覆盖统计")
    lines.append("")
    lines.append("| 窗口 | 画布尺寸 | 候选可交互 | 已画出 | 截断标签 | 遗漏/碰撞 | 标题截断 |")
    lines.append("|---|---|---|---|---|---|---|")
    for wkey, win in captures.get("windows", {}).items():
        c = win["canvas"]
        st = c["stats"]
        lines.append(
            f"| {wkey} | {c['cols']}x{c['rows']} | {st.get('candidate_elements', '-')} | "
            f"{st.get('drawn_elements', '-')} | {st.get('clipped_elements', '-')} | "
            f"{st.get('omitted_elements', '-')} | {st.get('title_clipped', '-')} |"
        )
    lines.append("")
    lines.append("## 3. 增量 patch（Calculator：后台 Invoke 数字 7）")
    lines.append("")
    pt = captures.get("patch_test")
    if pt:
        sp = pt["stream"]
        cp = pt["canvas"]
        lines.append("| 指标 | 全量（点击前） | 增量 patch | 比例 |")
        lines.append("|---|---|---|---|")
        lines.append(f"| 文本流 chars | {sp['full_before_chars']} | {sp['patch_chars']} | {sp['patch_chars'] / max(1, sp['full_before_chars']):.1%} |")
        lines.append(f"| 文本流 tokens(o200k) | {sp['full_before_tokens_o200k']} | {sp['patch_tokens_o200k']} | {sp['patch_tokens_o200k'] / max(1, sp['full_before_tokens_o200k']):.1%} |")
        lines.append(f"| 文本画 chars | {cp['full_before_chars']} | {cp['patch_chars']} | {cp['patch_chars'] / max(1, cp['full_before_chars']):.1%} |")
        lines.append(f"| 文本画 tokens(o200k) | {cp['full_before_tokens_o200k']} | {cp['patch_tokens_o200k']} | {cp['patch_tokens_o200k'] / max(1, cp['full_before_tokens_o200k']):.1%} |")
        lines.append("")
        lines.append(f"- 流 patch 变化：+{sp['added']} ~{sp['changed']} -{sp['removed']}（unchanged {sp['unchanged']}）；diff {sp['diff_ms']} ms")
        lines.append(f"- 画布 patch 变化行：{cp['changed_rows']}；diff {cp['diff_ms']} ms")
        lines.append(f"- 动作：{pt['action']}；invoked={pt['invoked']}；点击前节点 {pt['before_nodes']} → 后 {pt['after_nodes']}；"
                     f"点击后重新采集 {pt['capture_after_ms']} ms")
        lines.append("")
        lines.append("文本流 patch 内容预览：")
        lines.append("```")
        lines.append(sp["patch_text"][:2000])
        lines.append("```")
        lines.append("文本画 patch 内容预览：")
        lines.append("```")
        lines.append(cp["patch_text"][:2000])
        lines.append("```")
    lines.append("")
    lines.append("## 4. 模型 grounding 精度（文本流 / 文本画 / 两者）")
    lines.append("")
    if grounding:
        summ = grounding.get("summary", {})
        lines.append(f"- 模型：{summ.get('model_ref')}；预热 {summ.get('warmup_ms')} ms")
        lines.append("")
        lines.append("| 表示 | 任务数 | 正确 | 准确率 | 解析失败 | 调用错误 | 延迟 mean ms | p50 ms | p95 ms | 输入 tokens mean | 输出 tokens mean |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for cond, row in summ.get("by_condition", {}).items():
            lines.append(
                f"| {cond} | {row['tasks']} | {row['correct']} | {row['accuracy']:.0%} | "
                f"{row['parse_failures']} | {row['errors']} | {row['latency_ms_mean']} | "
                f"{row['latency_ms_p50']} | {row['latency_ms_p95']} | {row['input_tokens_mean']} | {row['output_tokens_mean']} |"
            )
        lines.append("")
        lines.append("分窗口准确率：")
        lines.append("")
        lines.append("| 窗口 | 条件 | 任务数 | 正确 | 准确率 | 画布目标可见 |")
        lines.append("|---|---|---|---|---|---|")
        for wkey, by_cond in summ.get("by_window", {}).items():
            for cond, row in by_cond.items():
                lines.append(
                    f"| {wkey} | {cond} | {row['tasks']} | {row['correct']} | {row['accuracy']:.0%} | "
                    f"{row['visible_targets']}/{row['tasks']} |"
                )
        lines.append("")
        # 逐任务差异明细
        lines.append("### 逐任务明细（只列答错的任务）")
        lines.append("")
        lines.append("| 任务 | 条件 | 指令 | 目标 id | 回答 id | 延迟 ms |")
        lines.append("|---|---|---|---|---|---|")
        for r in grounding.get("results", []):
            if r.get("correct"):
                continue
            lines.append(
                f"| {r['task_id']} | {r['condition']} | {r['instruction']} | {r['target_id']} | "
                f"{r.get('parsed_id')} | {r['latency_ms']} |"
            )
    else:
        lines.append("（未提供 grounding 结果）")
    lines.append("")
    lines.append("## 5. 原始数据")
    lines.append("")
    lines.append(f"- 采集原始 JSON：`{args.captures}`")
    lines.append(f"- grounding 原始 JSON：`{args.grounding}`")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[report] wrote {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="UI 文本流/文本画 MVP 测量")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_en = sub.add_parser("capture", help="采集真实窗口并生成文本流/文本画/patch 数据")
    p_en.add_argument("--out", default=os.path.join(_OUT_DIR, "captures.json"))
    p_en.add_argument("--runs", type=int, default=3, help="每个窗口采集重复次数（取中位数）")
    p_en.add_argument("--keep-windows", action="store_true", help="结束后不关闭本次启动的窗口")
    p_en.set_defaults(func=cmd_capture)

    p_gr = sub.add_parser("grounding", help="容器内调用模型池做 grounding 评测")
    p_gr.add_argument("--input", default="tmp/ui_stream_mvp/captures.json")
    p_gr.add_argument("--output", default="tmp/ui_stream_mvp/grounding.json")
    p_gr.add_argument("--tier", default="1")
    p_gr.add_argument("--conditions", default="stream,canvas,stream_canvas")
    p_gr.set_defaults(func=cmd_grounding)

    p_rp = sub.add_parser("report", help="汇总捕获与 grounding 结果写 Markdown 报告")
    p_rp.add_argument("--captures", default=os.path.join(_OUT_DIR, "captures.json"))
    p_rp.add_argument("--grounding", default=os.path.join(_OUT_DIR, "grounding.json"))
    p_rp.add_argument("--out", default="docs/research/2026-12-16-ui-text-stream-mvp.md")
    p_rp.set_defaults(func=cmd_report)

    args = parser.parse_args()
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
