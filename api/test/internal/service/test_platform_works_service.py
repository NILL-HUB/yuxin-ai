"""平台「我的作品」抓取服务单测（解析 + 通道语义）。

分工：浏览在用户电脑（带登录态分区），解析在服务端（客户端是编译产物，页面结构一变
就要发包）。本文件覆盖解析归一与三种失败语义（通道不可用 / 需登录 / 不支持）。
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service import platform_works_service as mod
from internal.service.platform_works_service import fetch_platform_works, parse_works_payload


def test_parse_normalizes_ids_and_pairs_titles():
    result = parse_works_payload(
        {
            "note_links": [
                "https://www.xiaohongshu.com/explore/" + "a" * 24 + "?xsec_token=XY",
                "https://www.xiaohongshu.com/explore/" + "a" * 24,
                "https://www.xiaohongshu.com/explore/" + "b" * 24,
            ],
            "titles": ["开悟篇", "抄经篇"],
            "source_url": "https://creator.xiaohongshu.com/new/note-manager",
        }
    )

    assert result["note_count"] == 2  # 按 note_id 去重（同一条笔记的两种链接形态只算一次）
    assert result["works"][0]["note_id"] == "a" * 24
    # URL 保留原查询串：小红书的 xsec_token 是能打开该笔记的前提，不能为了「干净」把它剥掉
    assert result["works"][0]["url"].startswith("https://www.xiaohongshu.com/explore/" + "a" * 24)
    assert result["works"][0]["title"] == "开悟篇"
    assert result["source_url"].endswith("note-manager")


def test_parse_leaves_titles_empty_when_fewer_than_links():
    result = parse_works_payload({"note_links": ["https://www.xiaohongshu.com/explore/" + "c" * 24], "titles": []})
    assert result["note_count"] == 1
    assert "title" not in result["works"][0]


def test_missing_device_reports_unavailable(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda account_id, purpose="": None)
    payload = fetch_platform_works(account_id=uuid4(), platform="xhs")
    assert payload["ok"] is False
    assert payload["unavailable"] is True
    assert "桌面" in payload["error"]


def test_login_required_is_explicit_not_silent_fallback(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda account_id, purpose="": ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(mod, "_post_bridge", lambda **_: {"ok": False, "error": "login_required"})

    payload = fetch_platform_works(account_id=uuid4(), platform="xhs")

    assert payload["ok"] is False
    assert payload["login_required"] is True
    assert "扫码" in payload["error"]


def test_success_returns_links_and_hint(monkeypatch):
    monkeypatch.setattr(mod, "resolve_desktop_bridge", lambda account_id, purpose="": ("http://127.0.0.1:9876", "t"))
    monkeypatch.setattr(
        mod,
        "_post_bridge",
        lambda **_: {
            "ok": True,
            "source_url": "https://creator.xiaohongshu.com/new/note-manager",
            "note_links": ["https://www.xiaohongshu.com/explore/" + "d" * 24],
            "titles": ["标题"],
        },
    )

    payload = fetch_platform_works(account_id=uuid4(), platform="xhs")

    assert payload["ok"] is True
    assert payload["platform_name"] == "小红书"
    assert payload["links"] == ["https://www.xiaohongshu.com/explore/" + "d" * 24]
    assert "video_style_learn" in payload["hint"]


def test_unknown_platform_rejected():
    with pytest.raises(Exception):
        fetch_platform_works(account_id=uuid4(), platform="weibo")
