"""审计载荷上限：防止"审计存大结果 → audit.list 读回 → 再审计"自反膨胀。

实测事故（2026-11-20）：Agent 巡检调 audit.list，工具结果（20 条 × 2.7MB）被整段
写入 after_data，单条审计 25MB；下一次 audit.list 又把它读回来再写一次，指数膨胀，
最终 prompt 125 万 tokens → 模型 400 / 进程 OOM。
"""

from internal.service.audit_log_service import (
    _AUDIT_PAYLOAD_MAX_CHARS,
    _clamp_audit_payload,
)


def test_small_payload_passes_through():
    data = {"name": "每日巡检", "cron": "0 0 9 * * *"}
    assert _clamp_audit_payload(data) == data


def test_large_payload_becomes_summary():
    big = {"items": ["x" * 1000] * 100}  # ~100KB
    out = _clamp_audit_payload(big)
    assert out["_truncated"] is True
    assert out["_original_chars"] > _AUDIT_PAYLOAD_MAX_CHARS
    assert len(out["_preview"]) == _AUDIT_PAYLOAD_MAX_CHARS
    # 摘要本身必须远小于上限（否则等于没截断）
    assert len(str(out)) < _AUDIT_PAYLOAD_MAX_CHARS + 500


def test_none_and_empty_are_safe():
    assert _clamp_audit_payload(None) == {}
    assert _clamp_audit_payload({}) == {}


def test_unserializable_payload_degrades():
    class _Weird:
        pass

    out = _clamp_audit_payload({"obj": _Weird()})
    # default=str 能序列化 object repr，因此不进入不可序列化分支；关键是不抛错
    assert isinstance(out, dict)
