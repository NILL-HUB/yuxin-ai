"""C 盘清理引擎单测：分类解析、保护名单、时间阈值、扫描与删除统计。"""

import os
import time

from scripts.os_cleanup import (
    CATEGORIES,
    clean_categories,
    list_categories,
    scan_categories,
)


def _write(path, content=b"x", *, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


OLD = time.time() - 72 * 3600
NEW = time.time() - 60


def test_list_categories_marks_report_only():
    payload = list_categories()
    assert payload["ok"] is True
    ids = {c["id"] for c in payload["categories"]}
    assert {"user_temp", "browser_cache", "app_cache", "recycle_bin"} <= ids
    report_only = {c["id"] for c in payload["categories"] if c["report_only"]}
    assert {"report_pagefile", "report_component_store", "report_windows_old"} <= report_only


def test_scan_skips_protected_extensions_and_recent_files(tmp_path):
    root = tmp_path / "temp"
    _write(root / "old.tmp", b"a" * 100, mtime=OLD)
    _write(root / "fresh.tmp", b"b" * 100, mtime=NEW)
    _write(root / "report.docx", b"c" * 100, mtime=OLD)

    payload = scan_categories(
        ["user_temp"],
        roots_override={"user_temp": [root]},
    )

    category = payload["categories"][0]
    assert category["files"] == 1  # 只有 old.tmp 符合（fresh 太新、docx 受保护）
    # 体积按「磁盘实际占用」统计（块对齐），只断言下界
    assert category["bytes"] >= 100
    assert category["samples"][0]["path"].endswith("old.tmp")


def test_scan_respects_min_age_override(tmp_path):
    root = tmp_path / "temp"
    _write(root / "fresh.tmp", b"b" * 10, mtime=NEW)

    payload = scan_categories(
        ["user_temp"],
        min_age_hours=0,
        roots_override={"user_temp": [root]},
    )
    # min_age_hours=0 时使用分类默认值（24h），仍不会命中 1 分钟前的文件
    assert payload["categories"][0]["files"] == 0

    payload_zero = scan_categories(
        ["user_temp"],
        roots_override={"user_temp": [root]},
        now=time.time() + 24 * 3600,  # 模拟 24 小时后
    )
    assert payload_zero["categories"][0]["files"] == 1


def test_scan_ignores_unknown_category(tmp_path):
    payload = scan_categories(["nope"], roots_override={"nope": [tmp_path]})
    assert payload["unknown_categories"] == ["nope"]
    assert payload["categories"] == []


def test_clean_deletes_only_matching_files_and_prunes_empty_dirs(tmp_path):
    root = tmp_path / "temp"
    _write(root / "sub" / "old.tmp", b"a" * 10, mtime=OLD)
    _write(root / "sub" / "fresh.tmp", b"b" * 10, mtime=NEW)
    _write(root / "emptied" / "old2.tmp", b"d" * 20, mtime=OLD)
    _write(root / "keep.docx", b"c" * 10, mtime=OLD)

    payload = clean_categories(["user_temp"], roots_override={"user_temp": [root]})

    assert payload["ok"] is True
    assert payload["deleted_files"] == 2
    # 体积按「磁盘实际占用」统计（块对齐），只断言下界
    assert payload["deleted_bytes"] >= 30
    assert not (root / "sub" / "old.tmp").exists()
    assert (root / "sub" / "fresh.tmp").exists()
    assert (root / "keep.docx").exists()
    # 清理后变空的 emptied 目录被删除；仍有文件的 sub 目录保留；分类根目录保留
    assert not (root / "emptied").exists()
    assert (root / "sub").exists()
    assert root.exists()


def test_clean_refuses_report_only_categories(tmp_path):
    root = tmp_path / "winsxs"
    _write(root / "big.bin", b"a" * 10, mtime=OLD)

    payload = clean_categories(
        ["report_component_store"],
        roots_override={"report_component_store": [root]},
    )

    assert payload["deleted_files"] == 0
    assert payload["skipped_report_only"] == ["report_component_store"]
    assert (root / "big.bin").exists()


def test_clean_without_categories_uses_default_enabled_only(tmp_path):
    user_root = tmp_path / "temp"
    recycle_root = tmp_path / "bin"
    _write(user_root / "old.tmp", b"a" * 10, mtime=OLD)
    _write(recycle_root / "deleted.bin", b"b" * 10, mtime=OLD)

    payload = clean_categories(
        None,
        roots_override={"user_temp": [user_root], "recycle_bin": [recycle_root]},
    )

    ids = {c["id"] for c in payload["categories"]}
    assert "user_temp" in ids
    # recycle_bin 默认关闭：未显式指定时不应被清理
    assert "recycle_bin" not in ids
    assert (recycle_root / "deleted.bin").exists()


def test_category_defaults_are_declared():
    index = {c.id: c for c in CATEGORIES}
    assert index["user_temp"].min_age_hours == 24
    assert index["system_logs"].min_age_hours == 168
    assert index["recycle_bin"].default_enabled is False
    assert index["windows_update_cache"].default_enabled is False
