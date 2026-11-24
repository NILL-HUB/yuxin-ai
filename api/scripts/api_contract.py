#!/usr/bin/env python3
"""API 契约生成与校验（唯一入口）。

用法（仓库根目录）：
    python api/scripts/api_contract.py generate
    python api/scripts/api_contract.py check
    python api/scripts/api_contract.py check --strict
    python api/scripts/api_contract.py check --json

产物（禁止手改）：
    docs/api/openapi.yaml
    docs/api/ROUTES.md
    docs/api/routes/<module>.md
    ui/src/shared/models/generated/api-contract.ts
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from internal.lib.api_contract import collect_outputs, run_checks  # noqa: E402
from internal.lib.api_contract.checks import ROUTES_DIR  # noqa: E402


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _write(path: Path, content: str) -> bool:
    existing = _read(path)
    if existing == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return True


def cmd_generate(_args: argparse.Namespace) -> int:
    outputs, routes, schemas = collect_outputs(REPO_ROOT)
    changed = 0
    for relative, content in sorted(outputs.items()):
        if _write(REPO_ROOT / relative, content):
            changed += 1

    # 清理已不存在的模块页（重命名/删除路由文件后）
    pages_dir = REPO_ROOT / ROUTES_DIR
    if pages_dir.is_dir():
        expected = {Path(relative).name for relative in outputs if relative.startswith(ROUTES_DIR + "/")}
        for path in sorted(pages_dir.glob("*.md")):
            if path.name not in expected:
                path.unlink()
                changed += 1
                print(f"removed orphan: {path.relative_to(REPO_ROOT).as_posix()}")

    print(
        f"generated: {len(routes)} routes, {len(schemas.classes)} schemas, "
        f"{len(outputs)} files ({changed} changed)"
    )
    auth_counts = {}
    for route in routes:
        auth_counts[route.auth] = auth_counts.get(route.auth, 0) + 1
    print("auth:", json.dumps(auth_counts, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    result = run_checks(REPO_ROOT, strict=args.strict)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        stats = result["stats"]
        print(
            f"routes={stats['routes']} unique_paths={stats['unique_paths']} "
            f"schemas={stats['schemas']} sse={stats['sse']} "
            f"params_incomplete={stats['params_incomplete']} "
            f"response_unknown={stats['response_unknown']}"
        )
        errors = result["errors"]
        warnings = result["warnings"]
        if errors:
            print(f"\nERRORS ({len(errors)}):")
            for item in errors:
                print(f"  [{item['code']}] {item['message']}")
                if item.get("hint"):
                    print(f"    → {item['hint']}")
        if warnings:
            print(f"\nWARNINGS ({len(warnings)}):")
            for item in warnings:
                print(f"  [{item['code']}] {item['message']}")
        print("\nOK" if result["ok"] else "\nFAILED")
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="API 契约生成与校验")
    subparsers = parser.add_subparsers(dest="command", required=True)

    generate = subparsers.add_parser("generate", help="从源码重新生成契约产物")
    generate.set_defaults(func=cmd_generate)

    check = subparsers.add_parser("check", help="校验契约产物与代码/前端调用一致性")
    check.add_argument("--strict", action="store_true", help="把告警也视为失败")
    check.add_argument("--json", action="store_true", help="输出 JSON")
    check.set_defaults(func=cmd_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
