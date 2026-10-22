"""迁移图完整性守卫。

背景：曾出现 `p1a2b3c4d5e6` 的 `down_revision` 指向未被 git 跟踪的
`o9d0e1f2a3b4`，在开发机（该文件恰好存在）不报错，但全新 clone / CI 上
`alembic upgrade head` 会因 "Revision ... is not present" 直接崩溃。

因此本测试以 **git 跟踪的文件** 为准重建迁移图（而非磁盘上的全部文件），断言：
无重复 revision id、无悬空 down_revision、无环、且只有一个 head。

图分析与报告由 `internal.migration.graph_guard`（单一权威）提供——本文件只做断言，
不再自带正则/建图实现（避免两套图分析漂移）。
"""
from __future__ import annotations

import pytest

from internal.migration.graph_guard import (
    MigrationGraph,
    assert_graph_healthy,
    format_report,
    load_tracked_graph,
    parse_migrations,
)


def _load_graph() -> MigrationGraph:
    graph = load_tracked_graph()
    if graph is None:
        pytest.skip("当前环境不可用 git，跳过基于跟踪文件的迁移图校验")
    return graph


def test_tracked_migration_graph_is_healthy():
    """git 跟踪的迁移图必须：无重复 id、无悬空引用、无环、恰好一个 head。

    历史事故（2026-10-09）：新迁移复用了已被占用的 revision id `f5a6b7c8d9e0`，
    两条链被串成 62 节点环 → 0 个 head → `alembic upgrade head` 崩溃、
    新迁移长期无法落库（DB 的 alembic_version 停在旧 head）。
    """
    graph = _load_graph()
    assert_graph_healthy(graph)


def test_tracked_migration_graph_has_no_duplicate_revision_ids():
    """重复 revision id 必须单独报出（它是「假 head / 成环」最隐蔽的成因）。"""
    graph = _load_graph()
    assert graph.duplicates == {}, format_report(graph)


def test_tracked_migration_graph_has_single_head():
    """git 跟踪的迁移图必须只有一个 head，否则 `alembic upgrade head` 会报多 head。"""
    graph = _load_graph()
    assert len(graph.heads) == 1, format_report(graph)


# ── 守卫自身的检测能力（合成图，不依赖真实仓库状态）─────────────────────────

def _source(revision: str, down: str | None) -> str:
    return f'revision = "{revision}"\ndown_revision = {down!r}\n'


def test_guard_detects_duplicate_revision_id():
    graph = parse_migrations({
        "a1_old.py": _source("dup123", "root"),
        "b1_new.py": _source("dup123", "head9"),
        "root.py": _source("root", None),
        "head9.py": _source("head9", "root"),
    })

    assert graph.duplicates == {"dup123": ["a1_old.py", "b1_new.py"]}
    assert not graph.healthy
    assert "重复 revision id" in format_report(graph)


def test_guard_detects_cycle():
    graph = parse_migrations({
        "a.py": _source("a", "b"),
        "b.py": _source("b", "a"),
    })

    assert graph.cycles, format_report(graph)
    assert graph.heads == []
    assert "环" in format_report(graph)


def test_guard_detects_dangling_down_revision():
    graph = parse_migrations({
        "a.py": _source("a", "missing_rev"),
    })

    assert graph.dangling == ["missing_rev"]
    assert "悬空 down_revision" in format_report(graph)


def test_guard_accepts_multi_parent_merge_and_single_head():
    graph = parse_migrations({
        "root.py": _source("root", None),
        "left.py": _source("left", "root"),
        "right.py": _source("right", "root"),
        "merge.py": 'revision = "merge"\ndown_revision = ("left", "right")\n',
    })

    assert graph.healthy
    assert graph.heads == ["merge"]
    assert format_report(graph).startswith("✓ 迁移图健康")


def test_untracked_migration_files_fail_health(monkeypatch):
    """目录里有未跟踪迁移时，守卫必须失败（2026-10-22 事故根因）。"""
    import internal.migration.graph_guard as guard

    # 同时替换 tracked 来源：容器镜像里通常没有 git（tracked_version_files 返回 None），
    # 只 mock untracked 会让 load_tracked_graph 提前返回 None，测试随环境飘。
    monkeypatch.setattr(guard, "tracked_version_files", lambda: [])
    monkeypatch.setattr(
        guard,
        "untracked_version_files",
        lambda: ["api/internal/migration/versions/orphan_add_x.py"],
    )

    graph = guard.load_tracked_graph()

    assert graph is not None
    assert graph.untracked == ["api/internal/migration/versions/orphan_add_x.py"]
    assert not graph.healthy
    assert "未纳入 git" in guard.format_report(graph)
