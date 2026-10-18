"""用户核心场景验收：一条消息让小钰「学风格 → 出片 → 自检」全自主走完。

用法（容器内）：docker exec -e PYTHONPATH=/app/api -w /app/api llmops-api \
    python scripts/e2e_auto_produce.py [--query "..."]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

API = "http://127.0.0.1:5001"
ACCOUNT = "NILL"
PASSWORD = "Test123456"

QUERY = (
    "先学习「抄经佛歌素材库」里最近一条视频的剪辑风格，然后按这个风格给我做一条 "
    "15 秒的竖屏佛歌短视频（主题：静心抄经，要开场大标题和 BGM），**新建草稿、不要复用之前的**，"
    "做好后直接出片，并自己确认成片的时长与分辨率是否达标。"
)


def login() -> str:
    body = json.dumps({"identifier": ACCOUNT, "password": PASSWORD}).encode()
    req = urllib.request.Request(
        f"{API}/auth/password-login", data=body, headers={"Content-Type": "application/json"}
    )
    return json.loads(urllib.request.urlopen(req, timeout=30).read())["data"]["access_token"]


def chat(token: str, query: str) -> dict:
    """消费 SSE，记录每次工具调用的入参/结果（截断）与工作台声明。

    事件形状（与前端消费一致，注意 workbench 嵌在 progress 里）：
      agent_action      {tool, tool_input?, observation?}
      agent_progress    {progress: {stage, status, tool_label, workbench?}}
    """
    body = json.dumps({"query": query, "conversation_id": "", "image_urls": []}).encode()
    req = urllib.request.Request(
        f"{API}/assistant-agent/chat",
        data=body,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    steps: list[dict] = []
    workbenches: list[dict] = []
    answer = ""
    with urllib.request.urlopen(req, timeout=900) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[5:].strip())
            except Exception:
                continue

            progress = (event.get("tool_input") or {}).get("progress")
            if isinstance(progress, dict):
                wb = progress.get("workbench")
                if isinstance(wb, dict):
                    workbenches.append(wb)
                if progress.get("stage") == "tool" and progress.get("status") == "success":
                    steps.append(
                        {
                            "tool": progress.get("tool") or "(进度)",
                            "label": progress.get("tool_label") or "",
                            "ms": progress.get("duration_ms"),
                        }
                    )
            tool = event.get("tool")
            if tool:
                steps.append({"tool": str(tool), "detail": _short(event)})
            if event.get("answer"):
                answer += str(event["answer"])
    return {"steps": steps, "answer": answer, "workbenches": workbenches}


def _short(event: dict, limit: int = 220) -> str:
    """压缩展示入参/结果：优先给 observation（工具返回），其次 tool_input。"""
    for key in ("observation", "tool_input"):
        value = event.get(key)
        if value in (None, "", {}, []):
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        text = text.replace("\n", " ")
        return text[:limit] + ("…" if len(text) > limit else "")
    return ""


def _get(token: str, path: str) -> dict:
    req = urllib.request.Request(
        f"{API}{path}", headers={"Authorization": f"Bearer {token}"}
    )
    return json.loads(urllib.request.urlopen(req, timeout=60).read())


def newest_product(token: str, since: str) -> dict | None:
    """成品库内 `since` 之后新建的文档（出片是否真的落库，比工具名更硬）。

    注意：**可能存在多个同名「成品库」**（不同账号/历史创建），必须遍历全部而非
    取第一个匹配——2026-10-19 实测就因只取首个而误报「无成品」。
    """
    bases = (_get(token, "/space/knowledge-bases?current_page=1&page_size=50").get("data") or {}).get("list") or []
    targets = [b for b in bases if "成品" in str(b.get("name") or "")]
    fresh: list[dict] = []
    for base in targets:
        docs = (
            _get(token, f"/space/knowledge-bases/{base['id']}/documents?current_page=1&page_size=5").get("data") or {}
        ).get("list") or []
        fresh += [d for d in docs if str(d.get("created_at") or "") >= since]
    fresh.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
    return fresh[0] if fresh else None


def main() -> int:
    query = QUERY
    if "--query" in sys.argv:
        query = sys.argv[sys.argv.index("--query") + 1]
    token = login()
    print(f"[1/3] 已登录；发送场景消息（{len(query)} 字）…")
    started = time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(started))
    result = chat(token, query)
    elapsed = time.time() - started
    print(f"[2/3] 对话完成 {elapsed:.0f}s（自 {stamp} UTC 起）")

    print("\n工具序列（含次数）:")
    counts: dict[str, int] = {}
    for step in result["steps"]:
        counts[step["tool"]] = counts.get(step["tool"], 0) + 1
    for name, count in counts.items():
        print(f"  - {name} × {count}")

    print("\n调用明细（末 12 条）:")
    for step in result["steps"][-12:]:
        line = f"  · {step['tool']}"
        if step.get("ms") is not None:
            line += f" ({step['ms']}ms)"
        if step.get("detail"):
            line += f" → {step['detail']}"
        print(line)

    print("\nworkbench 声明:", result["workbenches"] or "(无)")
    print("回答片段:", result["answer"][:320].replace("\n", " "))

    product = newest_product(token, stamp)
    print("\n成品库新增:", product and f"{product.get('name')}（{product.get('created_at')}）" or "（无）")

    tools = [s["tool"] for s in result["steps"]]
    # 出片有两条合法路径：video_finish 直接成片 / 出片草稿（video_create_draft + render_video_draft）
    checks = {
        "学风格": any("style" in t for t in tools),
        "成片动作": any(("finish" in t or "draft" in t or "render" in t) for t in tools),
        "有成品落库": product is not None,
    }
    print("\n判定:", " / ".join(f"{k}={'✅' if v else '❌'}" for k, v in checks.items()))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
