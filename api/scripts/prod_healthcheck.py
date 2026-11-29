#!/usr/bin/env python3
"""生产巡检（身份 3 主代理的运维工具）。

一次性采集「当前系统是否健康」的关键事实，输出可读报告：
1. 容器状态与健康检查；
2. Celery 队列积压（Redis list 长度）与活跃 worker；
3. 近期失败/超时的 run 与工具调用；
4. 资源水位（内存/磁盘）；
5. 最近 30 分钟的 ERROR 日志摘要。

设计原则：
- **只读**，任何操作都不改数据（恢复动作由人/主代理单独决定并执行）；
- 输出结构化（`--json` 可选），便于与上一轮对比定位「什么时候开始不对劲」；
- 每条指标都给出「阈值判读」，不让人对着裸数字猜。

用法：
    ssh <server> 'docker exec llmops-api python /app/api/scripts/prod_healthcheck.py'
    ssh <server> 'docker exec llmops-api python /app/api/scripts/prod_healthcheck.py --json'
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Celery 队列名（与 celery_app 的 task_routes 对应；默认队列 default）
QUEUES = ("default", "memory", "beat")


def _redis():
    from internal.extension.redis_extension import redis_client

    return redis_client


def _session():
    from internal.extension.database_extension import db

    return db.session


def _updated_epoch(value, fallback: float) -> float:
    """把 run status 里的 updated_at 归一为 epoch 秒。

    历史实现直接 float() 强转，但实际存的是 ISO 字符串
    （`2026-11-29T23:00:37.122241+00:00`），导致巡检脚本自身报
    ValueError —— 一个连运维工具都崩的格式，必须在读侧兜住。
    """
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return float(fallback or 0)
    try:
        return float(text)
    except ValueError:
        pass
    try:
        from datetime import datetime

        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            # naive 值按 UTC 解释（与写入侧一致）
            from datetime import UTC

            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    except Exception:
        return float(fallback or 0)


def collect_queues() -> dict:
    """各队列积压长度 + 判读。"""
    client = _redis()
    result = {}
    if client is None:
        return {"error": "redis_unavailable"}
    for name in QUEUES:
        try:
            length = int(client.llen(name) or 0)
            result[name] = {
                "length": length,
                # 判读：>20 说明消费端可能卡住；>100 基本可判定 worker 掉线
                "level": "ok" if length <= 20 else ("warn" if length <= 100 else "critical"),
            }
        except Exception as exc:
            result[name] = {"error": str(exc)[:80]}
    return result


def collect_runs(stale_minutes: int = 30) -> dict:
    """活跃 run 与「长时间无更新」的疑似卡住 run。

    chat run 的权威存储是 **Redis**（不是表）：
    - `assistant:chat:runs:active`  zset，member=run_id，score=创建时间戳；
    - `assistant:chat:run:<id>:status`  JSON 运行态（含 status / updated_at）。
    """
    import json as _json
    import time as _time

    client = _redis()
    if client is None:
        return {"error": "redis_unavailable"}

    try:
        active = client.zrange("assistant:chat:runs:active", 0, -1, withscores=True) or []
    except Exception as exc:
        return {"error": str(exc)[:80]}

    now = _time.time()
    by_status: dict[str, int] = {}
    stale: list[dict] = []
    for raw_id, created_score in active:
        run_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
        status = "unknown"
        idle_minutes = 0.0
        try:
            payload = client.get(f"assistant:chat:run:{run_id}:status")
            if payload:
                data = _json.loads(payload)
                status = str(data.get("status") or "unknown")
                updated = _updated_epoch(data.get("updated_at"), created_score or now)
                idle_minutes = round((now - updated) / 60, 1)
            else:
                idle_minutes = round((now - float(created_score or now)) / 60, 1)
        except Exception:
            pass
        by_status[status] = by_status.get(status, 0) + 1
        if status in {"queued", "running"} and idle_minutes > stale_minutes:
            stale.append(
                {"id": run_id, "status": status, "idle_minutes": idle_minutes}
            )

    stale.sort(key=lambda item: item["idle_minutes"], reverse=True)
    # 附加「当前活跃明细」：排查时要知道是哪个 run、更新到第几帧、预览多长，
    # 否则只看到 active_total=1 无法判断是正常长任务还是卡住。
    details = []
    for raw_id, created_score in active:
        run_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
        try:
            payload = client.get(f"assistant:chat:run:{run_id}:status")
            data = _json.loads(payload) if payload else {}
        except Exception:
            data = {}
        details.append(
            {
                "run_id": run_id,
                "status": str(data.get("status") or "unknown"),
                "frames": int(data.get("frame_count") or 0),
                "preview_len": len(str(data.get("answer_preview") or "")),
                "idle_minutes": round(
                    (now - _updated_epoch(data.get("updated_at"), created_score or now)) / 60, 1
                ),
                "account_id": str(data.get("account_id") or "")[:8],
            }
        )
    return {
        "by_status_active": by_status,
        "stale_runs": stale[:10],
        "active_total": len(active),
        "active_details": details,
    }


def collect_errors(minutes: int = 30, limit: int = 15) -> list[str]:
    """最近 N 分钟的应用 ERROR 日志摘要（读容器内 app.log）。

    不用 `audit_log` 表：它的字段结构随版本变，且审计日志只记管理操作，
    真正的运行时异常在应用日志里。这里按关键词粗筛并去重。
    """
    import collections
    import os as _os
    import re
    from datetime import UTC, datetime, timedelta

    candidates = [
        "/app/api/storage/log/app.log",
        _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "storage/log/app.log"),
    ]
    path = next((p for p in candidates if _os.path.exists(p)), "")
    if not path:
        return []

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=int(minutes))
    pattern = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")
    counter: collections.Counter = collections.Counter()

    try:
        # 只读尾部，避免整文件加载（日志可能很大）
        with open(path, "rb") as fh:
            fh.seek(0, _os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 3_000_000))
            chunk = fh.read().decode("utf-8", "ignore")
    except Exception:
        return []

    for line in chunk.splitlines():
        if " ERROR " not in line and " CRITICAL " not in line:
            continue
        match = pattern.match(line)
        if match:
            try:
                stamp = datetime.fromisoformat(match.group(0).replace("T", " "))
            except ValueError:
                stamp = None
            if stamp and stamp < cutoff:
                continue
        counter[line.strip()[:200]] += 1

    return [f"x{n} {msg}" for msg, n in counter.most_common(int(limit))]


def collect_resources() -> dict:
    """内存/磁盘水位（容器内读宿主 /proc 与 df）。"""
    info: dict = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            mem = {}
            for line in fh:
                key, _, rest = line.partition(":")
                mem[key] = int(rest.strip().split()[0])
        total = mem.get("MemTotal", 0)
        available = mem.get("MemAvailable", 0)
        info["memory"] = {
            "total_mb": total // 1024,
            "available_mb": available // 1024,
            "used_percent": round((1 - available / total) * 100, 1) if total else 0,
            "level": (
                "ok"
                if available / total > 0.2
                else ("warn" if available / total > 0.08 else "critical")
            ),
        }
    except Exception as exc:
        info["memory"] = {"error": str(exc)[:60]}
    try:
        out = subprocess.run(["df", "-h", "/"], capture_output=True, text=True, timeout=10)
        line = out.stdout.strip().splitlines()[-1].split()
        info["disk"] = {"used": line[2], "size": line[1], "percent": line[4]}
    except Exception as exc:
        info["disk"] = {"error": str(exc)[:60]}
    return info


def collect_containers() -> list[dict]:
    """容器状态（含 health）——只看本项目容器。"""
    try:
        out = subprocess.run(
            ["docker", "ps", "-a", "--filter", "name=llmops-", "--format", "{{.Names}}|{{.Status}}"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        rows = []
        for line in out.stdout.strip().splitlines():
            if "|" not in line:
                continue
            name, status = line.split("|", 1)
            rows.append(
                {
                    "name": name,
                    "status": status,
                    "healthy": ("healthy" in status) or ("Up" in status and "unhealthy" not in status),
                    "restarting": "Restarting" in status,
                }
            )
        return rows
    except Exception as exc:
        # 容器内通常没有 docker CLI；此时由调用方在宿主机侧单独查
        return [{"error": str(exc)[:60]}]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--minutes", type=int, default=30)
    args = parser.parse_args()

    from app.http.app import app

    with app.app_context():
        report = {
            "queues": collect_queues(),
            "runs": collect_runs(),
            "resources": collect_resources(),
            "containers": collect_containers(),
            "errors_recent": collect_errors(minutes=args.minutes),
        }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    # 人读格式：每条带判读
    print("=" * 60)
    print("生产巡检报告")
    print("=" * 60)

    print("\n[队列]")
    for name, data in report["queues"].items():
        if "error" in data:
            print(f"  {name}: ERROR {data['error']}")
        else:
            print(f"  {name}: {data['length']} 条 ({data['level']})")

    print("\n[活跃 run]")
    runs = report["runs"]
    if "error" in runs:
        print(f"  ERROR {runs['error']}")
    else:
        print(f"  共 {runs['active_total']} 个活跃")
        for status, count in runs["by_status_active"].items():
            print(f"  {status}: {count}")
    stale = runs.get("stale_runs") or []
    if stale:
        print(f"  ⚠ 疑似卡住 {len(stale)} 个：")
        for item in stale:
            print(f"    {item['id'][:8]} {item['status']} 空闲 {item['idle_minutes']} 分钟")
    else:
        print("  ✓ 无长时间无更新的 run")

    print("\n[资源]")
    mem = report["resources"].get("memory", {})
    if "error" not in mem:
        print(
            f"  内存 {mem['used_percent']}% 已用（剩 {mem['available_mb']}MB / {mem['total_mb']}MB）"
            f" {mem['level']}"
        )
    disk = report["resources"].get("disk", {})
    if "error" not in disk:
        print(f"  磁盘 {disk['used']}/{disk['size']} ({disk['percent']})")

    print("\n[容器]")
    containers = report["containers"]
    if containers and "error" in containers[0]:
        print(f"  （容器内无法查询：{containers[0]['error']}）")
    else:
        for item in containers:
            mark = "✓" if item["healthy"] else ("⟳" if item["restarting"] else "✗")
            print(f"  {mark} {item['name']}: {item['status']}")

    print("\n[近期错误]")
    errors = report["errors_recent"]
    if errors:
        for line in errors[:10]:
            print(f"  {line}")
    else:
        print("  ✓ 无（或审计表不可用）")

    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
