#!/usr/bin/env python3
"""工具执行策略盘点（只读，报告模式）。

用法（仓库根目录）：
    python api/scripts/audit_tool_execution.py
    python api/scripts/audit_tool_execution.py --json
    python api/scripts/audit_tool_execution.py --strict

盘点对象：``api/internal/core/tools/builtin_tools/providers/**/*.yaml`` 中的工具
（含 ``name:`` 的 YAML，排除 positions/清单）。策略解析复用
``internal.core.agent.tool_runtime.policy_for``（runtime 唯一权威），避免脚本
与执行层各写一套分类。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from internal.core.agent.tool_runtime import policy_for  # noqa: E402

PROVIDERS_ROOT = API_ROOT / "internal" / "core" / "tools" / "builtin_tools" / "providers"


def _read_tool_yaml(path: Path) -> dict:
    try:
        import yaml
    except Exception:
        yaml = None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if yaml is None:
        return {}
    try:
        data = yaml.safe_load(text) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def collect_rows() -> list[dict]:
    rows: list[dict] = []
    for path in sorted(PROVIDERS_ROOT.rglob("*.yaml")):
        data = _read_tool_yaml(path)
        name = str(data.get("name") or "").strip()
        if not name:
            continue
        module = "internal.core.tools.builtin_tools.providers." + path.parent.relative_to(
            PROVIDERS_ROOT
        ).as_posix().replace("/", ".")
        policy = policy_for(name, module)
        rows.append(
            {
                "name": name,
                "provider": path.parent.name,
                "module": module,
                "execution_mode": policy.execution_mode,
                "timeout_kind": policy.timeout_kind,
                "timeout_ms": policy.timeout_ms,
                "file": path.relative_to(REPO_ROOT).as_posix(),
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="工具执行策略盘点")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="存在无显式声明（依赖默认策略）的工具时退出 1；用于逐批收编",
    )
    args = parser.parse_args()

    rows = collect_rows()
    modes = Counter(row["execution_mode"] for row in rows)
    kinds = Counter(row["timeout_kind"] for row in rows)
    providers = Counter(row["provider"] for row in rows)
    default_inline = [
        row
        for row in rows
        if row["execution_mode"] == "inline"
        and row["timeout_kind"] == "timed"
        and row["timeout_ms"] == 120_000
    ]

    if args.json:
        print(
            json.dumps(
                {
                    "total": len(rows),
                    "modes": dict(modes),
                    "timeout_kinds": dict(kinds),
                    "providers": dict(providers),
                    "default_inline": default_inline,
                    "tools": rows,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"tools={len(rows)} modes={dict(modes)} timeout_kinds={dict(kinds)}")
        print(f"default_inline={len(default_inline)}（未命中长任务/元工具/网络模块，按默认 120s inline）")
        print("providers:", dict(sorted(providers.items())))
        for row in default_inline:
            print(f"  DEFAULT  {row['name']:<36} {row['file']}")

    if args.strict and default_inline:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
