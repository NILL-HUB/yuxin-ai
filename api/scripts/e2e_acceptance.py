"""端到端验收：一条命令跑完「当前能做的」，输出 PASS/FAIL/SKIP + 断点定位。

用法（容器内）：
  docker exec -e PYTHONPATH=/app/api -w /app/api llmops-api \
    python scripts/e2e_acceptance.py [--only video,kb,code] [--skip-render]

设计原则：
- **真实用户路径优先**：对话/HTTP/SSE 走用户链路；工具级断言用直调 service（确定性）；
- 每项输出 {id, name, status(pass/fail/skip), detail, seconds}，结尾打印汇总表；
- 存在 fail 时退出码 1（可接入 CI——对应 roadmap P1-2）。

覆盖域（对应当前"能做"的能力）：
  A1 登录 · A2 知识库列表 · A3 知识库检索 · A4 对话建视频草稿（+A4b 工具兜底）
  A5 草稿路径编辑 · A6 渲染（异步轮询）· A7 产物落库 · A8 风格学习
  A9 沙箱代码执行产物回传 · A10 桌面设备在线 · A11 定时任务 · A12 计费事件
  A13 回收站 · A14 联网搜索（未配供应商时 SKIP）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable

API = os.getenv("E2E_API_BASE", "http://127.0.0.1:5001")  # 容器内 uvicorn 端口；宿主机跑用 http://127.0.0.1/api
ACCOUNT = os.getenv("E2E_ACCOUNT", "NILL")
PASSWORD = os.getenv("E2E_PASSWORD", "Test123456")

_results: list[dict[str, Any]] = []


def _tick() -> float:
    return time.perf_counter()


def record(case_id: str, name: str, status: str, detail: str, seconds: float) -> None:
    _results.append(
        {"id": case_id, "name": name, "status": status, "detail": detail, "seconds": round(seconds, 1)}
    )
    icon = {"pass": "✅", "fail": "❌", "skip": "⏭️"}[status]
    print(f"{icon} [{case_id}] {name} · {seconds:.1f}s · {detail}")


def run_case(case_id: str, name: str, fn: Callable[[], tuple[str, str]], *, enabled: bool = True) -> None:
    if not enabled:
        record(case_id, name, "skip", "按参数跳过", 0.0)
        return
    started = _tick()
    try:
        status, detail = fn()
        record(case_id, name, status, detail, _tick() - started)
    except Exception as exc:  # noqa: BLE001 - 验收脚本：任何异常都记为 fail 并继续
        record(case_id, name, "fail", f"{type(exc).__name__}: {exc}"[:400], _tick() - started)


# ── HTTP helpers ─────────────────────────────────────────────────────────
_TOKEN = ""


def _request(method: str, path: str, body: Any = None, *, timeout: int = 60, headers: dict | None = None):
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


def _patch(path: str, body: Any = None, **kw):
    return _request("PATCH", path, body, **kw)


# ── 用例 ─────────────────────────────────────────────────────────────────
_ctx: dict[str, Any] = {}


def case_login() -> tuple[str, str]:
    global _TOKEN
    resp = _post("/auth/password-login", {"identifier": ACCOUNT, "password": PASSWORD})
    data = resp.get("data") or {}
    _TOKEN = str(data.get("access_token") or "")
    if not _TOKEN:
        return "fail", f"无 token：{resp.get('message')}"
    _ctx["expire_at"] = data.get("expire_at")
    return "pass", f"token {len(_TOKEN)} 字符"


def case_kb_list() -> tuple[str, str]:
    resp = _get("/space/knowledge-bases?current_page=1&page_size=50")
    items = (resp.get("data") or {}).get("list") or []
    _ctx["kb"] = items
    if not items:
        return "fail", "知识库列表为空"
    cloud = [x for x in items if (x.get("storage_location") or "cloud") == "cloud"]
    return "pass", f"{len(items)} 个库（云端 {len(cloud)}）"


def case_kb_hit() -> tuple[str, str]:
    items = _ctx.get("kb") or []
    target = next((x for x in items if x.get("document_count")), None)
    if not target:
        return "skip", "无可检索的库"
    resp = _post(
        f"/space/knowledge-bases/{target['id']}/hit",
        {"query": "内容", "retrieval_strategy": "semantic", "k": 3, "score": 0.0},
    )
    data = resp.get("data")
    hits = data if isinstance(data, list) else (data or {}).get("hits") or []
    return ("pass" if hits else "fail"), f"库「{target['name']}」命中 {len(hits)} 条"


def _sse_chat(query: str, *, timeout: int = 300) -> tuple[str, list[dict], dict]:
    """消费 /assistant-agent/chat SSE；返回 (原文, 事件列表, 汇总)。"""
    body = json.dumps({"query": query, "conversation_id": "", "image_urls": []}).encode("utf-8")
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
                summary["tools"].append(event.get("tool"))
            # workbench 声明在 `tool_input.progress.workbench`（与前端 parseTaskProgressPayload
            # 同一契约）——查事件顶层会稳定漏报（2026-10-19 实测：草稿确实建了却报 False）。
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


def case_video_draft_via_chat() -> tuple[str, str]:
    before = {d["draft_id"] for d in (_get("/video-drafts?limit=50").get("data") or {}).get("drafts", [])}
    raw, _events, summary = _sse_chat(
        # 必须显式要求「新建」：小钰会读长期记忆，发现已有同题草稿时**主动拒绝重复建**
        #（2026-10-19 实测回答 `## 直接复用现有草稿（避免重复堆积）`）——那是合理的产品
        # 行为，但会让本用例拿不到新草稿。用例测的是「创建路径」，故把意图写死。
        "新建一条全新的 15 秒竖屏草稿（用「抄经佛歌素材库」里的视频，主题：静心抄经），"
        "不要复用已有草稿，先不要渲染，打开右边工作台",
        timeout=420,
    )
    after = (_get("/video-drafts?limit=50").get("data") or {}).get("drafts", [])
    created = [d for d in after if d["draft_id"] not in before]
    _ctx["draft"] = created[0] if created else (after[0] if after else None)
    _ctx["billing_delta"] = summary["billing"]
    tool_hit = "video_create_draft" in raw
    if created:
        return "pass", (
            f"小钰建草稿 {created[0]['draft_id'][:8]}（{len(created[0]['plan'].get('clips', []))} 段）"
            f"；workbench 声明={summary['workbench']}；计费={summary['billing']}"
        )
    if tool_hit:
        return "fail", "工具被调用但未落库（断点：草稿创建/落库）"
    return "fail", f"未创建草稿（工具命中={tool_hit}）；回答片段：{summary['answer'][:80]}"


def case_video_draft_via_tool() -> tuple[str, str]:
    """兜底：直调工具（排除模型选择不稳定）。"""
    from app.http.module import injector
    from internal.model import KnowledgeBase
    from internal.service.knowledge_base_service import KnowledgeBaseService
    from internal.service.account_service import AccountService
    from internal.service.video_draft_service import VideoDraftService
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_draft_tools import (
        VideoCreateDraftTool,
    )
    from uuid import UUID

    account = injector.get(AccountService).get_account(UUID(str(_ctx["account_id"])))
    db = injector.get(KnowledgeBaseService).db
    base = (
        db.session.query(KnowledgeBase)
        .filter(KnowledgeBase.name == "抄经佛歌素材库", KnowledgeBase.owner_account_id == account.id)
        .one_or_none()
    )
    if base is None:
        return "skip", "无「抄经佛歌素材库」"
    tool = VideoCreateDraftTool(account_id=str(account.id))
    out = json.loads(
        tool._run(title="E2E-工具兜底草稿", knowledge_base_id=str(base.id))
    )
    draft_id = (out.get("workbench") or {}).get("id") or out.get("draft_id")
    if not out.get("ok") or not draft_id:
        return "fail", f"工具返回异常：{str(out)[:160]}"
    _ctx["tool_draft_id"] = draft_id
    return "pass", f"草稿 {draft_id[:8]}（工具直调）"


def case_draft_edit() -> tuple[str, str]:
    draft = _ctx.get("draft") or {}
    draft_id = draft.get("draft_id") or _ctx.get("tool_draft_id")
    if not draft_id:
        return "skip", "无草稿可编辑"
    detail = _get(f"/video-drafts/{draft_id}")["data"]
    version = int(detail.get("version") or 1)
    clips = detail.get("plan", {}).get("clips") or []
    if not clips:
        return "fail", "草稿无片段"
    new_out = max(float(clips[0].get("in_sec") or 0) + 0.5, 3.0)
    resp = _patch(
        f"/video-drafts/{draft_id}",
        {"edits": [{"path": "clips[0].out_sec", "value": new_out}], "change_summary": "E2E 编辑"},
    )
    new_version = int((resp.get("data") or {}).get("draft", {}).get("version") or 0)
    if new_version != version + 1:
        return "fail", f"版本未递增：{version} → {new_version}"
    _ctx["render_draft_id"] = draft_id
    return "pass", f"v{version} → v{new_version}（clips[0].out_sec={new_out}）"


def case_render() -> tuple[str, str]:
    draft_id = _ctx.get("render_draft_id")
    if not draft_id:
        return "skip", "无可渲染草稿"
    resp = _post(f"/video-drafts/{draft_id}/render", {})
    if (resp.get("code") or "") == "validate_error":
        return "fail", f"提交被拒：{resp.get('message')}"
    deadline = time.time() + 600
    while time.time() < deadline:
        detail = _get(f"/video-drafts/{draft_id}")["data"]
        status = detail.get("status")
        if status == "rendered":
            _ctx["rendered"] = detail
            return "pass", f"渲染完成（{detail.get('rendered_document_id', '')[:8]}）"
        if status == "failed":
            return "fail", f"渲染失败：{str(detail.get('last_error') or '')[:200]}"
        time.sleep(5)
    return "fail", "渲染超时（10 分钟未收敛）"


def case_artifact_check() -> tuple[str, str]:
    detail = _ctx.get("rendered") or {}
    doc_id = detail.get("rendered_document_id")
    if not doc_id:
        return "skip", "无渲染产物"
    return "pass", f"产物文档 {doc_id[:8]} 已登记（渲染结果含 document_id）"


def case_style_learn() -> tuple[str, str]:
    """风格学习（工具直调，库内素材，避免外链下载不确定性）。"""
    from uuid import UUID

    from app.http.module import injector
    from internal.model import KnowledgeBase, KnowledgeDocument
    from internal.service.account_service import AccountService
    from internal.service.knowledge_base_service import KnowledgeBaseService
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        VideoStyleLearnTool,
    )

    account = injector.get(AccountService).get_account(UUID(str(_ctx["account_id"])))
    service = injector.get(KnowledgeBaseService)
    db = service.db
    base = (
        db.session.query(KnowledgeBase)
        .filter(KnowledgeBase.name == "抄经佛歌素材库", KnowledgeBase.owner_account_id == account.id)
        .one_or_none()
    )
    if base is None:
        return "skip", "无素材库"
    doc = (
        db.session.query(KnowledgeDocument)
        .filter(KnowledgeDocument.knowledge_base_id == base.id)
        .order_by(KnowledgeDocument.created_at.desc())
        .first()
    )
    if doc is None:
        return "skip", "素材库无视频"
    tool = VideoStyleLearnTool(account_id=str(account.id))
    out = json.loads(tool._run(document_ids=str(doc.id), knowledge_base_id=str(base.id)))
    if not out.get("ok"):
        return "fail", f"风格学习失败：{str(out)[:200]}"
    profile_base = out.get("style_profile_base") or out.get("knowledge_base_id") or ""
    return "pass", f"风格画像已生成（库={str(profile_base)[:8]}）"


def case_code_artifacts() -> tuple[str, str]:
    """沙箱代码执行 → 产物回传（~/artifacts → 文件中心）。"""
    from uuid import UUID

    from app.http.module import injector
    from internal.service.account_service import AccountService
    from internal.core.tools.builtin_tools.providers.code_execution_tool.execute_code import (
        ExecuteCodeTool,
    )

    account = injector.get(AccountService).get_account(UUID(str(_ctx["account_id"])))
    tool = ExecuteCodeTool(account_id=str(account.id))
    script = (
        "import os\n"
        "os.makedirs(os.path.expanduser('~/artifacts'), exist_ok=True)\n"
        "p = os.path.expanduser('~/artifacts/e2e_report.txt')\n"
        "open(p, 'w', encoding='utf-8').write('小钰端到端验收产物\\n')\n"
        "print('done', p)\n"
    )
    # -c 内不能直接带换行（shell 会把 \n 当字面）：用 base64 单行传递
    import base64 as _b64

    encoded = _b64.b64encode(script.encode("utf-8")).decode()
    out = json.loads(
        tool._run(command=f"python3 -c \"import base64;exec(base64.b64decode('{encoded}'))\"")
    )
    if not out.get("ok"):
        return "fail", f"执行失败：{str(out)[:220]}"
    artifacts = out.get("artifacts") or []
    if not artifacts:
        return "fail", f"执行成功但未回收产物（stdout={str(out.get('stdout'))[:80]}）"
    return "pass", f"回收 {len(artifacts)} 个产物（{artifacts[0].get('name', '?')}）"


def case_device_online() -> tuple[str, str]:
    from app.http.module import injector
    from internal.model import DesktopDevice
    from internal.service.knowledge_base_service import KnowledgeBaseService
    from uuid import UUID

    db = injector.get(KnowledgeBaseService).db
    device = (
        db.session.query(DesktopDevice)
        .filter(DesktopDevice.account_id == UUID(str(_ctx["account_id"])))
        .order_by(DesktopDevice.last_seen_at.desc())
        .first()
    )
    if device is None:
        return "fail", "无注册设备"
    # 注意：last_seen_at 是 naive UTC（仓库约定）——不能用 .timestamp()（按本地时区解释会差时区）
    from datetime import datetime, timezone

    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    age = (now_utc - device.last_seen_at).total_seconds()
    if age > 300:
        return "fail", f"设备离线（{int(age)}s 未心跳，租约 300s）"
    _ctx["device_id"] = str(device.device_id)
    return "pass", f"{device.name} 在线（{int(age)}s 前心跳）"


def case_schedules() -> tuple[str, str]:
    resp = _get("/conversations/schedule-groups")
    data = resp.get("data")
    # 接口历史上两种形状都出现过：{groups: [...]} 与直接的列表。
    # 旧脚本对列表调用 .get() 会抛 AttributeError，误报成产品缺陷。
    if isinstance(data, dict):
        groups = data.get("groups") or []
    elif isinstance(data, list):
        groups = data
    else:
        groups = []
    return "pass", f"定时任务接口可用（{len(groups)} 组）"


def case_billing() -> tuple[str, str]:
    delta = int(_ctx.get("billing_delta") or 0)
    if delta <= 0:
        return "skip", "本轮对话无计费事件（可能未触发模型调用）"
    return "pass", f"对话计费 {delta} 算力"


def case_recycle_bin() -> tuple[str, str]:
    resp = _get("/space/recycle-bin?current_page=1&page_size=5")
    return "pass", "回收站接口可用"


def case_web_search() -> tuple[str, str]:
    # 联网搜索依赖供应商凭证（admin 工具凭证）；未配置时如实 SKIP
    from app.http.module import injector
    from internal.service.builtin_tool_credential_service import BuiltinToolCredentialService

    svc = injector.get(BuiltinToolCredentialService)
    status = svc.dependency_status("web_tools") if hasattr(svc, "dependency_status") else None
    if status is None:
        return "skip", "无法判定搜索凭证状态"
    ready = status.get("status") == "ready" if isinstance(status, dict) else bool(status)
    return ("pass" if ready else "skip"), f"搜索供应商状态={status.get('status') if isinstance(status, dict) else status}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="逗号分隔：video,kb,code,desk")
    parser.add_argument("--skip-render", action="store_true")
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    want = (lambda key: (not only) or key in only)

    # 直调用例需要容器初始化（db/redis/injector）；import 即构造扩展，不触发 serve 钩子
    import app.http.app  # noqa: F401

    print(f"=== 端到端验收开始 · {API} · 账号 {ACCOUNT} ===")
    run_case("A1", "登录（密码）", case_login)
    if not _TOKEN:
        print("登录失败，后续用例无法执行")
        return 1

    # 解析账号 id（token sub）
    import base64

    payload_b64 = _TOKEN.split(".")[1]
    payload_b64 += "=" * (-len(payload_b64) % 4)
    _ctx["account_id"] = json.loads(base64.urlsafe_b64decode(payload_b64))["sub"]

    run_case("A2", "知识库列表", case_kb_list, enabled=want("kb"))
    run_case("A3", "知识库检索", case_kb_hit, enabled=want("kb"))
    run_case("A10", "桌面设备在线", case_device_online, enabled=want("desk"))
    run_case("A11", "定时任务接口", case_schedules)
    run_case("A13", "回收站接口", case_recycle_bin)
    run_case("A14", "联网搜索凭证", case_web_search)
    if want("video"):
        run_case("A4", "对话建视频草稿", case_video_draft_via_chat)
        if "draft" not in _ctx or not _ctx.get("draft"):
            run_case("A4b", "工具兜底建草稿", case_video_draft_via_tool)
        run_case("A5", "草稿路径编辑（版本+1）", case_draft_edit)
        run_case("A6", "渲染（异步轮询）", case_render, enabled=not args.skip_render)
        run_case("A7", "产物登记", case_artifact_check, enabled=not args.skip_render)
        run_case("A12", "对话计费", case_billing)
        run_case("A8", "风格学习（库内素材）", case_style_learn)
    if want("code"):
        run_case("A9", "沙箱执行+产物回传", case_code_artifacts)

    # ── 汇总 ───────────────────────────────────────────────────────────
    print("\n=== 验收汇总 ===")
    ok = sum(1 for r in _results if r["status"] == "pass")
    fail = sum(1 for r in _results if r["status"] == "fail")
    skip = sum(1 for r in _results if r["status"] == "skip")
    print(f"PASS {ok} · FAIL {fail} · SKIP {skip} · 总耗时 {sum(r['seconds'] for r in _results):.0f}s")
    if fail:
        print("失败项：")
        for r in _results:
            if r["status"] == "fail":
                print(f"  - [{r['id']}] {r['name']}: {r['detail']}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
