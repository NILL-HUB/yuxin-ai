#!/usr/bin/env python3
"""死接线审计：发现「看起来能用、实际没有消费方」的候选。

只读脚本，默认退出码 0（报告模式）；`--strict` 时若有未登记候选则退出 1。
判定是**候选**而非最终结论：字符串反射、getattr、YAML/JSON 动态键、路由懒加载
等仍需人工确认；确认保留的项写入 allowlist 并注明原因。

用法（仓库根目录）：
    python api/scripts/audit_dead_wiring.py
    python api/scripts/audit_dead_wiring.py --strict
    python api/scripts/audit_dead_wiring.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    import yaml
except Exception:  # pragma: no cover - 允许在未装 PyYAML 的环境只跑部分检查
    yaml = None


ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "api"
UI = ROOT / "ui" / "src"
ALLOWLIST_PATH = Path(__file__).with_name("dead_wiring_allowlist.yaml")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _load_allowlist() -> dict:
    if yaml is None or not ALLOWLIST_PATH.exists():
        return {}
    try:
        data = yaml.safe_load(ALLOWLIST_PATH.read_text(encoding="utf-8")) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _backend_texts() -> dict[Path, str]:
    texts: dict[Path, str] = {}
    for path in API.rglob("*.py"):
        parts = path.parts
        if "test" in parts or "migration" in parts or "__pycache__" in parts:
            continue
        texts[path] = _read(path)
    return texts


def scan_backend_classes() -> list[dict]:
    """service 层零外部引用的类（同文件/测试/DI 导出不算引用）。"""
    texts = _backend_texts()
    findings = []
    for path, text in texts.items():
        if f"{os.sep}service{os.sep}" not in str(path) and "/service/" not in str(path):
            continue
        for match in re.finditer(r"^class\s+([A-Za-z_]\w*)\s*\(", text, re.M):
            name = match.group(1)
            refs = []
            for other, other_text in texts.items():
                if other == path:
                    continue
                if re.search(rf"\b{re.escape(name)}\b", other_text):
                    rel = other.relative_to(ROOT).as_posix()
                    if rel.endswith("service/__init__.py") or rel.endswith("app/http/module.py"):
                        continue
                    refs.append(rel)
            if not refs:
                findings.append(
                    {
                        "kind": "backend_class",
                        "name": name,
                        "path": path.relative_to(ROOT).as_posix(),
                    }
                )
    return findings


def _ui_files() -> list[Path]:
    files = []
    for path in UI.rglob("*"):
        if not path.is_file() or path.suffix not in {".ts", ".vue"}:
            continue
        if "__tests__" in path.parts or path.name.endswith(".spec.ts"):
            continue
        if path.name in {"main.ts", "env.d.ts"}:
            continue
        files.append(path)
    return files


def scan_frontend_files() -> list[dict]:
    files = _ui_files()
    texts = {path: _read(path) for path in files}
    findings = []
    for path, text in texts.items():
        base = path.stem
        if base in {"index", "types"}:
            continue
        kebab = re.sub(r"(?<!^)(?=[A-Z])", "-", base).lower()
        hits = []
        for other, other_text in texts.items():
            if other == path:
                continue
            low = other_text.lower()
            if base.lower() in low or kebab in low:
                hits.append(other.relative_to(ROOT).as_posix())
        if not hits:
            findings.append(
                {
                    "kind": "frontend_file",
                    "name": base,
                    "path": path.relative_to(ROOT).as_posix(),
                }
            )
    return findings


def scan_service_exports() -> list[dict]:
    service_dir = UI / "services"
    texts = {path: _read(path) for path in UI.rglob("*.ts") if "__tests__" not in path.parts}
    findings = []
    for path in service_dir.glob("*.ts"):
        if path.name.endswith(".spec.ts"):
            continue
        text = texts.get(path, "")
        for match in re.finditer(r"export\s+(?:const|function)\s+([A-Za-z_]\w*)", text):
            name = match.group(1)
            used = False
            for other, other_text in texts.items():
                if other == path or "__tests__" in other.parts:
                    continue
                if re.search(rf"\b{re.escape(name)}\b", other_text):
                    used = True
                    break
            if not used:
                findings.append(
                    {
                        "kind": "service_export",
                        "name": name,
                        "path": path.relative_to(ROOT).as_posix(),
                    }
                )
    return findings


def scan_admin_routes() -> list[dict]:
    routes = []
    for path in (API / "app" / "http").glob("*.py"):
        text = _read(path)
        for match in re.finditer(
            r'@quart_app\.(get|post|put|patch|delete)\("(/admin[^"]*)"\)', text
        ):
            routes.append((match.group(1).upper(), match.group(2), path))
    ui_text = "\n".join(_read(path) for path in _ui_files())

    def used(route: str) -> bool:
        parts = re.split(r"<[^>]+>", route)
        pattern = ""
        for index, part in enumerate(parts):
            pattern += re.escape(part)
            if index < len(parts) - 1:
                pattern += r"(?:\$\{[^}]+\}|[^/\"'`\s]+)"
        return bool(re.search(pattern, ui_text))

    findings = []
    for method, route, path in routes:
        if not used(route):
            findings.append(
                {
                    "kind": "admin_route",
                    "name": f"{method} {route}",
                    "path": path.relative_to(ROOT).as_posix(),
                }
            )
    return findings


def _allowed(kind: str, name: str, allowlist: dict) -> bool:
    section = {
        "backend_class": "backend_classes",
        "frontend_file": "frontend_files",
        "service_export": "service_exports",
        "admin_route": "admin_routes",
    }[kind]
    items = allowlist.get(section) or []
    for item in items:
        if isinstance(item, str) and item == name:
            return True
        if isinstance(item, dict) and item.get("name") == name:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="死接线审计（报告模式）")
    parser.add_argument("--strict", action="store_true", help="存在未登记候选时退出 1")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument(
        "--include-routes",
        action="store_true",
        help="同时扫描 admin 路由（动态前缀/运维 API 噪声较大，建议人工复核）",
    )
    parser.add_argument(
        "--include-exports",
        action="store_true",
        help="同时扫描前端 service 导出（测试替身/动态调用噪声较大）",
    )
    args = parser.parse_args()

    allowlist = _load_allowlist()
    all_findings = []
    all_findings.extend(scan_backend_classes())
    all_findings.extend(scan_frontend_files())
    if args.include_exports:
        all_findings.extend(scan_service_exports())
    if args.include_routes:
        all_findings.extend(scan_admin_routes())

    unallowed = [
        item
        for item in all_findings
        if not _allowed(item["kind"], item["name"], allowlist)
    ]

    if args.json:
        print(json.dumps({"findings": all_findings, "unallowed": unallowed}, ensure_ascii=False, indent=2))
    else:
        for item in all_findings:
            mark = "ALLOW" if _allowed(item["kind"], item["name"], allowlist) else "TODO "
            print(f"[{mark}] {item['kind']:<14} {item['name']}  ({item['path']})")
        print(
            f"\n合计 {len(all_findings)} 项候选，未登记 {len(unallowed)} 项。"
            f" allowlist: {ALLOWLIST_PATH.relative_to(ROOT).as_posix()}"
        )

    return 1 if args.strict and unallowed else 0


if __name__ == "__main__":
    sys.exit(main())
