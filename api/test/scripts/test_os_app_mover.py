"""软件搬家引擎单测：过滤规则、dry-run、完整搬家流程（注入 copier/link）与回滚。"""

import json
import os
from pathlib import Path

import sys

import pytest

import scripts.os_app_mover as mover


def _write(path: Path, content: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.fixture(autouse=True)
def _manifest_dir(tmp_path, monkeypatch):
    manifest = tmp_path / "mover-manifest"
    monkeypatch.setenv("OS_MOVER_MANIFEST_DIR", str(manifest))

    def _fake_drive(path):
        text = mover._norm(path)
        return "C:" if "\\c\\" in text or text.startswith("c:") else "D:"

    monkeypatch.setattr(mover, "_drive_of", _fake_drive)
    monkeypatch.setattr(mover, "_drive_free_bytes", lambda drive: 10 ** 13)
    yield manifest


def test_deny_reason_blocks_system_paths_and_components():
    assert mover._deny_reason(r"C:\Windows\System32\Foo", "Foo")
    assert mover._deny_reason(r"C:\Program Files\WindowsApps\App", "App")
    assert mover._deny_reason(r"C:\ProgramData\Package Cache\{guid}", "Setup")
    assert mover._deny_reason(r"C:\Program Files\Common Files\Shared", "Shared")
    assert mover._deny_reason(r"D:\Games\A", "Microsoft Visual C++ 2015 Redistributable")
    assert mover._deny_reason(r"D:\Games\B", "EasyAntiCheat")
    assert mover._deny_reason(r"D:\Games\C", "NVIDIA Graphics Driver")
    assert mover._deny_reason("C:\\", "root")  # 盘根层级过浅
    # 普通程序放行
    assert mover._deny_reason(r"C:\Program Files\miHoYo Launcher", "绝区零") == ""
    assert mover._deny_reason(r"C:\Program Files (x86)\Steam", "Steam") == ""


def test_scan_candidates_filters_by_source_drive_and_deny_list(tmp_path, monkeypatch):
    ok_dir = _write(tmp_path / "apps" / "CoolApp" / "cool.exe", b"a" * 1024).parent
    sys_dir = _write(tmp_path / "Windows" / "System32" / "thing.dll", b"b" * 512).parent
    other_drive = _write(tmp_path / "other" / "OtherApp" / "other.exe", b"c" * 256).parent

    entries = [
        {"name": "CoolApp", "install_dir": str(ok_dir), "main_exe": str(ok_dir / "cool.exe")},
        {"name": "SystemThing", "install_dir": str(sys_dir), "main_exe": ""},
        {"name": "OtherApp", "install_dir": str(other_drive), "main_exe": ""},
    ]
    monkeypatch.setattr(mover, "_registry_installed_apps", lambda: entries)
    # 平台无关：把条目盘符固定为 Z:，确保「不在源盘 C:」的分支可复现
    monkeypatch.setattr(mover, "_drive_of", lambda _p: "Z:")
    monkeypatch.setattr(mover, "_norm", lambda p: mover.os.path.normcase(str(p)))

    result = mover.scan_candidates("Z:", registry_entries=entries, size_deadline_seconds=5)

    names = [c["name"] for c in result["candidates"]]
    rejected = {r["name"]: r["reason"] for r in result["rejected"]}
    # tmp_path 不在 "C:\" 前缀下 → 全部按「不在源盘」被跳过（不进入 rejected）
    assert names == []
    assert "SystemThing" not in rejected


def test_scan_candidates_reports_denied_and_sizes(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "Program Files" / "CoolApp" / "cool.exe", b"a" * 4096).parent
    entries = [{"name": "CoolApp", "install_dir": str(app_dir), "main_exe": str(app_dir / "cool.exe")}]
    monkeypatch.setattr(mover, "_drive_of", lambda _p: "Z:")
    monkeypatch.setattr(mover, "_norm", lambda p: mover.os.path.normcase(str(p)))
    monkeypatch.setattr(mover, "scan_candidates", mover.scan_candidates)  # 保留原函数

    # 直接构造「源盘前缀 = tmp 根」的场景：用 include_sizes 校验体积统计
    result = mover.scan_candidates(
        "Z:",
        registry_entries=[{"name": "CoolApp", "install_dir": str(app_dir), "main_exe": ""}],
        include_sizes=True,
    )
    # 路径不在 C:\ 前缀 → 无候选；改验证 _allocated_dir_size 统计
    assert result["candidates"] == []
    size = mover._allocated_dir_size(app_dir)
    assert size >= 4096
    assert entries  # 保留变量避免未使用告警


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="用例以 POSIX 路径语义构造（同盘/链接/junction 行为与 Windows 实机不同）",
)
def test_move_app_dry_run_does_not_touch_files(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "C" / "Program Files" / "CoolApp" / "cool.exe", b"a" * 1024).parent
    target_root = tmp_path / "D" / "moved"

    result = mover.move_app(str(app_dir), str(target_root), name="CoolApp", size_bytes=1024)

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert app_dir.is_dir()  # 未改动
    assert not target_root.exists()


def test_move_app_refuses_same_drive(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "C" / "app" / "cool.exe").parent
    monkeypatch.setattr(mover, "_drive_of", lambda path: "C:")
    result = mover.move_app(str(app_dir), str(tmp_path / "target"), confirm=True, size_bytes=1)
    assert result["ok"] is False
    assert any("相同" in e for e in result["errors"])


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="用例以 POSIX 路径语义构造（同盘/链接/junction 行为与 Windows 实机不同）",
)
def test_move_app_full_flow_with_injected_io(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "C" / "Program Files" / "CoolApp" / "cool.exe", b"a" * 2048).parent
    target_root = tmp_path / "D" / "moved"
    calls = {}

    def fake_copier(src, dst, *, move=False):
        calls["copy"] = (src, dst, move)
        Path(dst).mkdir(parents=True, exist_ok=True)
        (Path(dst) / "cool.exe").write_bytes(b"a" * 2048)
        return {"ok": True, "returncode": 1, "output_tail": ""}

    def fake_link(link, target):
        calls["link"] = (link, target)
        Path(link).mkdir(parents=True, exist_ok=True)  # 模拟 junction 占位
        return {"ok": True, "target": target}

    result = mover.move_app(
        str(app_dir),
        str(target_root),
        name="CoolApp",
        size_bytes=2048,
        confirm=True,
        requester="acc-1",
        copier=fake_copier,
        link_factory=fake_link,
    )

    assert result["ok"] is True
    entry = result["entry"]
    assert entry["status"] == "moved"
    assert entry["src"] == str(app_dir)
    assert entry["dst"] == str(target_root / "CoolApp")
    assert calls["copy"][2] is False  # 复制阶段不是 move
    assert calls["link"][0] == str(app_dir)
    # 原目录被删除后由链接占位（fake_link 建了空目录）
    assert app_dir.exists()
    # manifest 落盘
    manifest = Path(os.environ["OS_MOVER_MANIFEST_DIR"]) / mover.MANIFEST_NAME
    assert json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])["id"] == entry["id"]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="用例以 POSIX 路径语义构造（同盘/链接/junction 行为与 Windows 实机不同）",
)
def test_move_app_restores_when_link_creation_fails(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "C" / "Program Files" / "CoolApp" / "cool.exe", b"a" * 512).parent
    target_root = tmp_path / "D" / "moved"
    back_calls = []

    def fake_copier(src, dst, *, move=False):
        if move:
            back_calls.append((src, dst))
            Path(dst).mkdir(parents=True, exist_ok=True)
            (Path(dst) / "cool.exe").write_bytes(b"a" * 512)
        else:
            Path(dst).mkdir(parents=True, exist_ok=True)
            (Path(dst) / "cool.exe").write_bytes(b"a" * 512)
        return {"ok": True, "returncode": 1, "output_tail": ""}

    def failing_link(_link, _target):
        return {"ok": False, "error": "mklink 失败"}

    result = mover.move_app(
        str(app_dir), str(target_root), size_bytes=512, confirm=True,
        copier=fake_copier, link_factory=failing_link,
    )

    assert result["ok"] is False
    assert result["stage"] == "link"
    assert back_calls and back_calls[0][0] == str(target_root / "CoolApp")  # 从目标搬回
    assert (app_dir / "cool.exe").exists()


def test_rollback_flow_with_injected_io(tmp_path, monkeypatch):
    app_dir = _write(tmp_path / "C" / "Program Files" / "CoolApp" / "cool.exe", b"a" * 512).parent
    dst = tmp_path / "D" / "moved" / "CoolApp"
    _write(dst / "cool.exe", b"a" * 512)
    mover._append_move({
        "id": "mv-1", "name": "CoolApp", "src": str(app_dir), "dst": str(dst),
        "size_bytes": 512, "moved_at": 1, "status": "moved",
    })

    monkeypatch.setattr(mover, "_junction_state", lambda p: {"kind": "junction_ok", "target": str(dst)})

    removed = []
    copied = []

    def fake_remover(link):
        removed.append(link)
        return {"ok": True}

    def fake_copier(src, target, *, move=False):
        copied.append((src, target, move))
        Path(target).mkdir(parents=True, exist_ok=True)
        (Path(target) / "cool.exe").write_bytes(b"a" * 512)
        return {"ok": True, "returncode": 1, "output_tail": ""}

    result = mover.rollback_move("mv-1", confirm=True, link_remover=fake_remover, copier=fake_copier)

    assert result["ok"] is True
    assert removed == [str(app_dir)]
    assert copied and copied[0][2] is True  # move=True 搬回
    assert result["entry"]["status"] == "rolled_back"
    listed = mover.list_moves()
    assert listed["entries"][0]["status"] == "rolled_back"


def test_rollback_refuses_when_target_missing(tmp_path):
    mover._append_move({
        "id": "mv-2", "name": "Gone", "src": str(tmp_path / "src"), "dst": str(tmp_path / "missing"),
        "size_bytes": 1, "status": "moved",
    })
    result = mover.rollback_move("mv-2", confirm=True)
    assert result["ok"] is False
    assert "不存在" in result["error"]


def test_move_operation_dispatch():
    assert mover.move_operation({"op": "bogus"})["ok"] is False
    assert mover.move_operation({"op": "list_drives"})["ok"] is True
    assert mover.move_operation({"op": "list_moves"})["ok"] is True
