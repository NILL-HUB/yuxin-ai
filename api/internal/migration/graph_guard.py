"""迁移图守卫（单一权威）。

以 **git 跟踪的迁移文件**为准重建 ``revision`` / ``down_revision`` 图，检测四类问题：

1. **重复 revision id**——历史事故（2026-10-09）：新迁移手工选了一个**已被占用**的 id
   （``f5a6b7c8d9e0`` 同时被 08-17 的 siliconflow_tts 与 10-09 的审批迁移占用），
   使"引用该 id"的既有迁移被解析成指向新迁移，两条链被串成一个 **62 节点环**，
   结果 **0 个 head**、``alembic upgrade head`` 直接崩溃、新迁移长期无法落库。
2. **悬空 down_revision**——指向未被 git 跟踪/不存在的迁移（全新 clone 上会崩）。
3. **环**——无法拓扑排序的节点（上图事故的形态）。
4. **head 数量**——必须恰好 1 个，否则 ``alembic upgrade head`` 报多 head。

被两处复用（避免重复实现，禁止再写第二套图分析）：

- ``test/internal/migration/test_migration_graph_integrity.py``（本地/CI 守卫）
- ``scripts/verify_migration_upgrade.py``（真库升级前置检查）
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = API_ROOT.parent
VERSIONS_RELATIVE = "api/internal/migration/versions"

_REVISION = re.compile(r"^revision(?:\s*:\s*[^=]+)?\s*=\s*[\"']([^\"']+)[\"']", re.M)
_DOWN_REVISION = re.compile(r"^down_revision(?:\s*:\s*[^=]+)?\s*=\s*(.+)$", re.M)


@dataclass
class MigrationGraph:
    """解析结果。

    - ``revisions``：revision id → 文件名（重复 id 时保留最后一次出现的文件）
    - ``parents``：revision id → 该迁移声明的父 revision 列表（支持 merge 的多父）
    - ``down_revisions``：全部父引用（扁平，便于悬空检测）
    """

    revisions: dict[str, str] = field(default_factory=dict)
    parents: dict[str, list[str]] = field(default_factory=dict)
    down_revisions: list[str] = field(default_factory=list)
    duplicates: dict[str, list[str]] = field(default_factory=dict)
    dangling: list[str] = field(default_factory=list)
    cycles: list[list[str]] = field(default_factory=list)
    heads: list[str] = field(default_factory=list)
    # 目录里存在、但未被 git 跟踪的迁移文件：图里看不到它，全新 clone 会缺链。
    # 这是 2026-10-22 事故的根因（两个迁移只在工作树存在，守卫因此"通过"）。
    untracked: list[str] = field(default_factory=list)

    @property
    def file_count(self) -> int:
        return len(self.revisions) + sum(len(names) - 1 for names in self.duplicates.values())

    @property
    def healthy(self) -> bool:
        return (
            not self.duplicates
            and not self.dangling
            and not self.cycles
            and not self.untracked
            and len(self.heads) == 1
        )


def parse_migrations(sources: dict[str, str]) -> MigrationGraph:
    """由 ``{文件名: 文件内容}`` 构建迁移图（纯函数，便于单测）。"""
    graph = MigrationGraph()
    names_by_revision: dict[str, list[str]] = {}
    for name, content in sources.items():
        revision_match = _REVISION.search(content)
        if revision_match is None:
            continue
        revision = revision_match.group(1)
        names_by_revision.setdefault(revision, []).append(name)
        graph.revisions[revision] = name
        down_match = _DOWN_REVISION.search(content)
        parents = (
            re.findall(r"[\"']([^\"']+)[\"']", down_match.group(1)) if down_match else []
        )
        graph.parents[revision] = parents
        graph.down_revisions.extend(parents)

    graph.duplicates = {
        rev: names for rev, names in names_by_revision.items() if len(names) > 1
    }
    graph.dangling = sorted({ref for ref in graph.down_revisions if ref not in graph.revisions})
    graph.cycles = find_cycles(graph.parents)
    referenced = set(graph.down_revisions)
    graph.heads = sorted(rev for rev in graph.revisions if rev not in referenced)
    return graph


def find_cycles(parents: dict[str, list[str]]) -> list[list[str]]:
    """三色 DFS 找出全部环（每个环为节点列表；``[a]`` 表示自环）。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {node: WHITE for node in parents}
    cycles: list[list[str]] = []

    def visit(node: str, stack: list[str]) -> None:
        color[node] = GRAY
        stack.append(node)
        for parent in parents.get(node, []):
            if parent not in parents:
                continue
            if color[parent] == GRAY:
                cycles.append(stack[stack.index(parent):])
            elif color[parent] == WHITE:
                visit(parent, stack)
        stack.pop()
        color[node] = BLACK

    for node in list(parents):
        if color[node] == WHITE:
            visit(node, [])
    return cycles


def tracked_version_files() -> list[str] | None:
    """git 跟踪的迁移文件（仓库根相对路径）。

    **非 git 环境回退到文件系统扫描**（2026-11-12 修复）：此前直接返回 None，
    导致容器内（`/app/api` 只有挂载、没有 `.git`）运行
    `scripts/verify_migration_upgrade.py` 永远抛「无法读取 git 跟踪的迁移文件」,
    迁移守卫形同虚设，对应的 2 条测试也常年红。

    回退后仍能检出**重复 revision id / 悬空 down_revision / 环 / head 数量**——
    这四类事故都只看文件内容，与 git 无关；只有「未跟踪文件」检查会失效
    （容器内本就无法得知，`untracked_version_files()` 在非 git 环境返回 None）。
    """
    try:
        result = subprocess.run(
            ["git", "ls-files", VERSIONS_RELATIVE],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return [
                line.strip()
                for line in result.stdout.splitlines()
                if line.strip().endswith(".py")
            ]
    except (OSError, subprocess.SubprocessError):
        pass

    versions_dir = REPO_ROOT / VERSIONS_RELATIVE
    if not versions_dir.is_dir():
        return None
    return [
        str(path.relative_to(REPO_ROOT)).replace("\\", "/")
        for path in sorted(versions_dir.glob("*.py"))
        if path.name != "__init__.py"
    ]


def untracked_version_files() -> list[str] | None:
    """迁移目录中未被 git 跟踪的 .py（非 git 环境返回 None）。"""
    try:
        result = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", VERSIONS_RELATIVE],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return [line.strip() for line in result.stdout.splitlines() if line.strip().endswith(".py")]


def load_tracked_graph() -> MigrationGraph | None:
    """读取 git 跟踪的迁移文件并构建图；非 git 环境返回 None。"""
    tracked = tracked_version_files()
    if tracked is None:
        return None
    untracked = untracked_version_files() or []
    sources: dict[str, str] = {}
    for name in tracked:
        path = REPO_ROOT / name
        if path.exists():
            sources[Path(name).name] = path.read_text(encoding="utf-8")
    graph = parse_migrations(sources)
    graph.untracked = sorted(untracked)
    return graph


def format_report(graph: MigrationGraph) -> str:
    """人类可读且可操作的诊断报告（可直接贴进 issue / 提交说明）。"""
    lines = [
        f"迁移文件 {graph.file_count} 个，唯一 revision {len(graph.revisions)} 个，head {graph.heads}"
    ]
    if graph.healthy:
        lines.insert(0, "✓ 迁移图健康：无重复 id、无悬空、无环、恰好 1 个 head")
        return "\n".join(lines)
    if graph.duplicates:
        lines.append("")
        lines.append("✗ 重复 revision id（同一 id 被多个文件占用 → 会串出环/假 head）：")
        for rev, names in sorted(graph.duplicates.items()):
            lines.append(f"  - revision = {rev}")
            for name in names:
                lines.append(f"      {name}")
        lines.append("  修法：给较新的那个迁移换一个未被占用的 revision id（文件名同步重命名）。")
    if graph.cycles:
        lines.append("")
        lines.append(f"✗ 迁移图存在 {len(graph.cycles)} 个环（alembic 无法确定 head）：")
        for cycle in graph.cycles[:3]:
            lines.append(f"  - 环长 {len(cycle)}：{' -> '.join(cycle + [cycle[0]])}")
        lines.append("  修法：沿环核对 down_revision，找出接错的那条边（常见成因：id 撞车或手工 id 串错）。")
    if graph.untracked:
        lines.append(f"✗ 未纳入 git 的迁移文件（全新 clone 会缺链）：")
        for name in graph.untracked:
            lines.append(f"  - {name}")

    if graph.dangling:
        lines.append("")
        lines.append("✗ 悬空 down_revision（指向不存在的迁移，全新 clone 会崩）：")
        for ref in graph.dangling:
            lines.append(f"  - {ref}")
    if len(graph.heads) != 1:
        lines.append("")
        lines.append(f"✗ head 数量应为 1，实际 {len(graph.heads)}：{graph.heads}")
        if not graph.cycles and not graph.duplicates:
            lines.append("  修法：新增迁移接在最新 head 之后，或补一个 merge 迁移汇合多 head。")
    return "\n".join(lines)


def assert_graph_healthy(graph: MigrationGraph) -> None:
    """图不健康时抛 AssertionError（带完整报告），供测试直接调用。"""
    assert graph.healthy, format_report(graph)
