"""回收站到期销毁的可延后错误判定测试。"""
from internal.service.recycle_bin_service import _is_deferred_purge_error


def test_deferred_hints():
    assert _is_deferred_purge_error(RuntimeError("本机回收站 purge 失败: unauthorized"))
    assert _is_deferred_purge_error(RuntimeError("device offline"))
    assert _is_deferred_purge_error(RuntimeError("desktop not connected"))
    assert not _is_deferred_purge_error(RuntimeError("storage quota exceeded"))
    assert not _is_deferred_purge_error(RuntimeError("db error"))
