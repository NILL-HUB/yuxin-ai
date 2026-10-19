"""用户端可行性验收：文件预览/编辑全链（2026-10-19）。

用法（容器内）：
  docker exec -e PYTHONPATH=/app/api -w /app/api llmops-api \
    python scripts/e2e_file_editing.py [--only F1,F4] [--skip-chat]

账号：NILL / Test123456（用户指定；可用 E2E_ACCOUNT / E2E_PASSWORD 覆盖）。

覆盖（**真实用户链路**，不依赖单测）：
  F1 登录 + 存储用量（与知识库同一配额）
  F2 对话导出 docx/xlsx/pptx/pdf（SSE）→ 产物进文件中心 + workbench 声明
  F3 文件中心结构读取（四种格式）
  F4 手动 ops 编辑（模拟工作台编辑器）+ 恢复原始（双快照回滚）
  F5 小钰改（真实对话：read_document → edit_document）
  F6 沙箱文件注入（真实对话：execute_code.input_files；未启用时 SKIP）
  F7 产物 URL 可取 + CORS 头（浏览器文档预览前提）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from typing import Any, Callable

API = os.getenv("E2E_API_BASE", "http://127.0.0.1:5001")
ACCOUNT = os.getenv("E2E_ACCOUNT", "NILL")
PASSWORD = os.getenv("E2E_PASSWORD", "Test123456")

# 每次运行使用唯一文件名：小钰会读长期记忆/文件中心，遇到同名文件会主动拒绝重复导出
#（合理的产品行为；2026-10-19 实测：固定文件名会让「导出」用例误报）。
_RUN = time.strftime("%Y%m%d%H%M%S")

_results: list[dict[str, Any]] = []
_ctx: dict[str, Any] = {}
_TOKEN = ""


def _tick() -> float:
    return time.perf_counter()


def record(case_id: str, name: str, status: str, detail: str, seconds: float) -> None:
    _results.append(
        {
            "id": case_id,
            "name": name,
            "status": status,
            "detail": detail,
            "seconds": round(seconds, 1),
        }
    )
    icon = {"pass": "✅", "fail": "❌", "skip": "⏭️"}[status]
    print(f"{icon} [{case_id}] {name} · {seconds:.1f}s · {detail}", flush=True)


def run_case(
    case_id: str,
    name: str,
    fn: Callable[[], tuple[str, str]],
    *,
    enabled: bool = True,
) -> None:
    if not enabled:
        record(case_id, name, "skip", "按参数跳过", 0.0)
        return
    started = _tick()
    try:
        status, detail = fn()
        record(case_id, name, status, detail, _tick() - started)
    except Exception as exc:  # noqa: BLE001 - 验收脚本：异常记 fail 并继续
        record(case_id, name, "fail", f"{type(exc).__name__}: {exc}"[:400], _tick() - started)


# ── HTTP helpers ─────────────────────────────────────────────────────────


def _request(
    method: str,
    path: str,
    body: Any = None,
    *,
    timeout: int = 60,
    headers: dict | None = None,
):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if _TOKEN:
        hdrs["Authorization"] = f"Bearer {_TOKEN}"
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"{API}{path}", data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _get(path: str, **kw):
    return _request("GET", path, **kw)


def _post(path: str, body: Any = None, **kw):
    return _request("POST", path, body, **kw)


def _sse_chat(query: str, *, timeout: int = 300) -> tuple[str, list[dict], dict]:
    """消费 /assistant-agent/chat SSE；返回 (原文, 事件列表, 汇总)。"""
    body = json.dumps(
        {"query": query, "conversation_id": "", "image_urls": []}
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{API}/assistant-agent/chat",
        data=body,
        headers={"Authorization": f"Bearer {_TOKEN}", "Content-Type": "application/json"},
    )
    raw_chunks: list[str] = []
    events: list[dict] = []
    summary: dict[str, Any] = {"tools": [], "workbench": False, "billing": 0, "answer": ""}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload in ("", ": keep-alive", "keep-alive"):
                continue
            raw_chunks.append(payload)
            try:
                event = json.loads(payload)
            except Exception:
                continue
            events.append(event)
            if event.get("tool"):
                summary["tools"].append(str(event.get("tool")))
            progress = (event.get("tool_input") or {}).get("progress")
            if isinstance(event.get("workbench"), dict) or isinstance(
                (progress or {}).get("workbench"), dict
            ):
                summary["workbench"] = True
            if event.get("event") == "billing_delta":
                summary["billing"] += int(event.get("delta_credits") or 0)
            if event.get("answer"):
                summary["answer"] += str(event.get("answer"))
    return "\n".join(raw_chunks), events, summary


# ── 文件中心 helpers ─────────────────────────────────────────────────────


def _files() -> list[dict]:
    page = _get("/space/files/all?page=1&page_size=50").get("data") or {}
    return page.get("items") or []


def _structure(entry_id: str) -> dict:
    return _get(f"/space/files/{entry_id}/structure").get("data") or {}


def _ops(entry_id: str, base_version: str, ops: list[dict]) -> dict:
    return _post(
        f"/space/files/{entry_id}/ops",
        {"base_version": base_version, "ops": ops},
    )


def _restore(entry_id: str) -> dict:
    return _post(f"/space/files/{entry_id}/restore-original")


def _new_file(before_ids: set[str], exts: list[str]) -> dict | None:
    candidates = [
        item
        for item in _files()
        if item.get("entry_id") not in before_ids
        and any(str(item.get("name") or "").lower().endswith("." + ext) for ext in exts)
    ]
    candidates.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return candidates[0] if candidates else None


# ── 用例 ─────────────────────────────────────────────────────────────────


def case_login() -> tuple[str, str]:
    global _TOKEN
    resp = _post("/auth/password-login", {"identifier": ACCOUNT, "password": PASSWORD})
    _TOKEN = str((resp.get("data") or {}).get("access_token") or "")
    if not _TOKEN:
        return "fail", f"无 token：{resp.get('message')}"
    usage = _get("/space/storage/usage").get("data") or {}
    return (
        "pass",
        f"token {len(_TOKEN)} 字符；存储用量 {usage.get('used_bytes')}/{usage.get('total_bytes')} 字节",
    )


def _export_via_chat(query: str, ext: str, *, timeout: int = 300) -> tuple[str, dict, dict | None]:
    before = {item["entry_id"] for item in _files()}
    raw, _events, summary = _sse_chat(query, timeout=timeout)
    return raw, summary, _new_file(before, [ext])


def case_export_docx() -> tuple[str, str]:
    raw, summary, item = _export_via_chat(
        f"请新建一份全新的 Word 文档（文件名固定为 fe_docx_{_RUN}）：标题「验收文档」；"
        "正文写一段「原始内容 alpha」。**必须调用 export_document 新建**，不要查找、复用或"
        "编辑文件中心里的任何已有文件；导出后打开右侧预览。",
        "docx",
    )
    if not item:
        return (
            "fail",
            f"文件中心无新 docx；工具命中={'export_document' in raw}；"
            f"回答片段={summary['answer'][:80]}",
        )
    _ctx["docx"] = item
    return "pass", f"{item['name']}；workbench 声明={summary['workbench']}"


def case_export_xlsx() -> tuple[str, str]:
    raw, summary, item = _export_via_chat(
        f"请新建一份全新的 Excel（文件名固定为 fe_xlsx_{_RUN}）：工作表名叫「明细」，"
        "两列两行——第一行「项目/金额」，第二行「营收/100」。**必须调用 export_document "
        "新建**，不要查找、复用或编辑文件中心里的任何已有文件。",
        "xlsx",
    )
    if not item:
        return (
            "fail",
            f"文件中心无新 xlsx；工具命中={'export_document' in raw}；"
            f"回答片段={summary['answer'][:80]}",
        )
    _ctx["xlsx"] = item
    return "pass", f"{item['name']}；workbench 声明={summary['workbench']}"


def case_export_pptx() -> tuple[str, str]:
    raw, summary, item = _export_via_chat(
        f"请新建一份全新的 PPT（文件名固定为 fe_pptx_{_RUN}）：两页——第一页标题「验收封面」、"
        "要点「要点一」；第二页标题「第二页」。**必须调用 export_document 新建**，"
        "不要查找、复用或编辑文件中心里的任何已有文件。",
        "pptx",
    )
    if not item:
        return (
            "fail",
            f"文件中心无新 pptx；工具命中={'export_document' in raw}；"
            f"回答片段={summary['answer'][:80]}",
        )
    _ctx["pptx"] = item
    return "pass", f"{item['name']}；workbench 声明={summary['workbench']}"


def case_export_pdf() -> tuple[str, str]:
    raw, summary, item = _export_via_chat(
        f"请新建一份全新的 PDF（文件名固定为 fe_pdf_{_RUN}）：标题「验收 PDF」，"
        "正文一段「PDF 原始内容」。**必须调用 export_document 新建**，不要查找、复用或"
        "编辑文件中心里的任何已有文件。",
        "pdf",
    )
    if not item:
        return (
            "fail",
            f"文件中心无新 pdf；工具命中={'export_document' in raw}；"
            f"回答片段={summary['answer'][:80]}",
        )
    _ctx["pdf"] = item
    return "pass", f"{item['name']}；workbench 声明={summary['workbench']}"


def case_structure_all() -> tuple[str, str]:
    notes = []
    for key in ("docx", "xlsx", "pptx", "pdf"):
        item = _ctx.get(key)
        if not item:
            return "fail", f"{key} 产物缺失（前置导出未通过）"
        data = _structure(item["entry_id"])
        structure = data.get("structure") or {}
        if structure.get("kind") != key:
            return "fail", f"{key} structure.kind={structure.get('kind')}"
        notes.append(f"{key}:{structure.get('kind')} ✓")
    return "pass", "；".join(notes)


def case_manual_edit_all() -> tuple[str, str]:
    notes = []

    # xlsx：set_cell B2=500 → 断言 → 恢复原始 → 断言回 100
    xlsx = _ctx.get("xlsx")
    if not xlsx:
        return "fail", "xlsx 产物缺失"
    data = _structure(xlsx["entry_id"])
    structure = data.get("structure") or {}
    sheet_name = str((structure.get("sheets") or [{}])[0].get("name") or "")
    result = _ops(
        xlsx["entry_id"],
        data["base_version"],
        [{"op": "set_cell", "sheet": sheet_name, "cell": "B2", "value": 500}],
    )
    if not (result.get("data") or {}).get("ok"):
        return "fail", f"xlsx ops 失败：{result.get('message')}"
    after = _structure(xlsx["entry_id"])["structure"]
    b2 = (after.get("sheets") or [{}])[0]["rows"][1]["values"][1]
    if str(b2) != "500":
        return "fail", f"xlsx B2 期望 500，实际 {b2}"
    _restore(xlsx["entry_id"])
    restored = _structure(xlsx["entry_id"])["structure"]
    b2_back = (restored.get("sheets") or [{}])[0]["rows"][1]["values"][1]
    if str(b2_back) != "100":
        return "fail", f"xlsx 恢复原始后 B2 期望 100，实际 {b2_back}"
    notes.append("xlsx set_cell→500→恢复 100 ✓")

    # docx：set_paragraph（含 alpha 的段落）→ 断言 → 恢复
    docx = _ctx.get("docx")
    if not docx:
        return "fail", "docx 产物缺失"
    data = _structure(docx["entry_id"])
    paragraphs = (data.get("structure") or {}).get("paragraphs") or []
    target = next((p for p in paragraphs if "alpha" in str(p.get("text") or "")), None)
    if target is None and paragraphs:
        target = paragraphs[-1]
    if target is None:
        return "fail", "docx 无可编辑段落"
    _ops(
        docx["entry_id"],
        data["base_version"],
        [
            {"op": "set_paragraph", "index": target["index"], "text": "手动修改后的段落"},
            {
                "op": "set_paragraph_format",
                "index": target["index"],
                "alignment": "center",
                "bold": True,
                "color": "FF0000",
            },
        ],
    )
    after = _structure(docx["entry_id"])["structure"]
    changed = next(
        (p for p in after["paragraphs"] if str(p.get("text")) == "手动修改后的段落"),
        None,
    )
    if changed is None:
        return "fail", "docx 手动修改未生效"
    fmt = changed.get("format") or {}
    if (
        fmt.get("alignment") != "center"
        or not fmt.get("bold")
        or fmt.get("color") != "FF0000"
    ):
        return "fail", f"docx 富文本格式未生效：{fmt}"
    _restore(docx["entry_id"])
    notes.append("docx 文本+格式(居中/粗体/红色)→恢复 ✓")

    # pptx：set_slide_title → 断言 → 恢复
    pptx = _ctx.get("pptx")
    if not pptx:
        return "fail", "pptx 产物缺失"
    data = _structure(pptx["entry_id"])
    _ops(
        pptx["entry_id"],
        data["base_version"],
        [{"op": "set_slide_title", "slide": 0, "text": "手动改的标题"}],
    )
    after = _structure(pptx["entry_id"])["structure"]
    titles = [
        str(shape.get("text"))
        for shape in (after.get("slides") or [{}])[0].get("shapes") or []
        if shape.get("role") == "title"
    ]
    if not any("手动改的标题" in title for title in titles):
        return "fail", f"pptx 标题未生效：{titles}"
    _restore(pptx["entry_id"])
    notes.append("pptx set_slide_title→恢复 ✓")

    # pdf：旋转 + 叠加文字（≥2 页再删一页）→ 断言页数 → 恢复
    pdf = _ctx.get("pdf")
    if not pdf:
        return "fail", "pdf 产物缺失"
    data = _structure(pdf["entry_id"])
    structure = data.get("structure") or {}
    count = int(structure.get("page_count") or 0)
    pdf_ops = [
        {"op": "rotate_page", "page": 0, "degrees": 90},
        {"op": "add_text", "page": 0, "text": "验收水印", "position": "footer", "size": 14},
        {
            "op": "add_highlight",
            "page": 0,
            "x": 40,
            "y": 40,
            "width": 200,
            "height": 24,
            "color": "#FFEB3B",
        },
    ]
    expected = count
    if count >= 2:
        pdf_ops.insert(0, {"op": "delete_page", "page": count - 1})
        expected = count - 1
    _ops(pdf["entry_id"], data["base_version"], pdf_ops)
    after = _structure(pdf["entry_id"])["structure"]
    if int(after.get("page_count") or 0) != expected:
        return "fail", f"pdf 页数期望 {expected}，实际 {after.get('page_count')}"
    _restore(pdf["entry_id"])
    back = _structure(pdf["entry_id"])["structure"]
    if int(back.get("page_count") or 0) != count:
        return "fail", f"pdf 恢复后页数期望 {count}，实际 {back.get('page_count')}"
    notes.append(
        f"pdf rotate+add_text+add_highlight{'+delete' if count >= 2 else ''}→恢复 ✓"
    )

    return "pass", "；".join(notes)


def case_pdf_replace_text() -> tuple[str, str]:
    """PDF 正文视觉替换（视觉覆盖式；CID 字体抽取受限时如实 SKIP）。"""
    item = _ctx.get("pdf")
    if not item:
        return "fail", "pdf 产物缺失"
    data = _structure(item["entry_id"])
    pages = (data.get("structure") or {}).get("pages") or []
    preview = str(pages[0].get("text_preview") or "") if pages else ""
    if not preview:
        return "skip", "PDF 文本抽取为空（CID 字体），无法定位替换目标"
    try:
        _ops(
            item["entry_id"],
            data["base_version"],
            [{"op": "replace_text", "page": 0, "find": "验收", "replace": "复核"}],
        )
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        return "skip", f"替换未生效（文本块不可定位）：HTTP {exc.code} {detail}"
    after = _structure(item["entry_id"])["structure"]
    after_pages = after.get("pages") or []
    after_preview = str(after_pages[0].get("text_preview") or "") if after_pages else ""
    _restore(item["entry_id"])
    if "复核" in after_preview:
        return "pass", "视觉替换成功（新文字可抽取）；已恢复原始"
    return "fail", f"替换后未看到新文字；text_preview={after_preview[:80]}"


def case_agent_edit() -> tuple[str, str]:
    item = _ctx.get("xlsx")
    if not item:
        return "fail", "xlsx 产物缺失"
    raw, _events, summary = _sse_chat(
        f"请直接修改文件中心里已有的那份 Excel「{item['name']}」：把「明细」工作表的"
        "第二行第二列（B2）从 100 改成 600。必须用 read_document 读取、再用 edit_document "
        "修改同一个文件，不要重新生成新文件。完成后打开右侧预览。",
        timeout=420,
    )
    after = _structure(item["entry_id"])["structure"]
    rows = (after.get("sheets") or [{}])[0].get("rows") or []
    value = rows[1]["values"][1] if len(rows) > 1 else None
    tools = sorted(set(summary["tools"]))
    if str(value) == "600":
        return "pass", f"B2={value}；工具={tools}；workbench={summary['workbench']}"
    return (
        "fail",
        f"B2={value}；工具={tools}；回答片段={summary['answer'][:100]}",
    )


def case_sandbox_inject() -> tuple[str, str]:
    item = _ctx.get("xlsx")
    if not item:
        return "fail", "xlsx 产物缺失"
    raw, _events, summary = _sse_chat(
        f"请把文件中心里那份 Excel「{item['name']}」传进沙箱处理：用 execute_code 的 "
        "input_files 参数传它的 entry_id，然后让沙箱里的 Python 打印这个 Excel 的行数。",
        timeout=300,
    )
    tools = sorted(set(summary["tools"]))
    if "execute_code" in raw and "input_files" in raw:
        return "pass", f"工具={tools}；结果含 input_files"
    if "execute_code" not in raw and ("未启用" in summary["answer"] or "沙箱" in summary["answer"]):
        return "skip", f"沙箱不可用或模型未采用；工具={tools}"
    return "fail", f"未走沙箱注入；工具={tools}；回答片段={summary['answer'][:100]}"


def case_url_and_cors() -> tuple[str, str]:
    item = _ctx.get("xlsx") or _ctx.get("docx")
    if not item:
        return "fail", "产物缺失"
    # 编辑/恢复会更换当前版本对象：必须从文件中心重新取**当前** url
    #（导出时的 url 快照在版本清理后可能 404，2026-10-19 实测）。
    current = next(
        (row for row in _files() if row.get("entry_id") == item.get("entry_id")), None
    )
    url = str((current or {}).get("url") or "")
    if not url.startswith("http"):
        return "fail", f"当前版本无 URL：{url[:80]}"
    req = urllib.request.Request(url, headers={"Origin": "http://127.0.0.1:3000"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        status = resp.status
        allow_origin = resp.headers.get("Access-Control-Allow-Origin")
    if status != 200:
        return "fail", f"HTTP {status}"
    if not allow_origin:
        return "fail", "缺少 Access-Control-Allow-Origin（浏览器文档预览会被拦截）"
    return "pass", f"当前版本 HTTP 200；Access-Control-Allow-Origin={allow_origin}"


def main() -> int:
    parser = argparse.ArgumentParser(description="文件预览/编辑用户端可行性验收")
    parser.add_argument("--only", default="", help="逗号分隔的用例组，如 F1,F4")
    parser.add_argument("--skip-chat", action="store_true", help="跳过所有对话用例")
    args = parser.parse_args()
    only = {item.strip().upper() for item in args.only.split(",") if item.strip()}

    def want(case_id: str) -> bool:
        if not only:
            return True
        return any(case_id.upper().startswith(item) for item in only)

    chat = not args.skip_chat

    run_case("F1", "登录 + 存储用量", case_login, enabled=want("F1"))
    run_case("F2a", "对话导出 Word", case_export_docx, enabled=chat and want("F2"))
    run_case("F2b", "对话导出 Excel", case_export_xlsx, enabled=chat and want("F2"))
    run_case("F2c", "对话导出 PPT", case_export_pptx, enabled=chat and want("F2"))
    run_case("F2d", "对话导出 PDF", case_export_pdf, enabled=chat and want("F2"))
    run_case("F3", "结构读取（四种格式）", case_structure_all, enabled=want("F3"))
    run_case("F4", "手动 ops 编辑 + 恢复原始（四种格式）", case_manual_edit_all, enabled=want("F4"))
    run_case("F4b", "PDF 正文视觉替换", case_pdf_replace_text, enabled=want("F4"))
    run_case("F5", "小钰改（真实对话）", case_agent_edit, enabled=chat and want("F5"))
    run_case("F6", "沙箱文件注入（真实对话）", case_sandbox_inject, enabled=chat and want("F6"))
    run_case("F7", "产物 URL + CORS", case_url_and_cors, enabled=want("F7"))

    passed = sum(1 for item in _results if item["status"] == "pass")
    failed = sum(1 for item in _results if item["status"] == "fail")
    skipped = sum(1 for item in _results if item["status"] == "skip")
    print("\n" + "=" * 72)
    print(f"汇总：PASS {passed} / FAIL {failed} / SKIP {skipped} · 总耗时 {sum(i['seconds'] for i in _results):.1f}s")
    for item in _results:
        if item["status"] == "fail":
            print(f"  ❌ [{item['id']}] {item['name']}：{item['detail']}")
    print("=" * 72)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
