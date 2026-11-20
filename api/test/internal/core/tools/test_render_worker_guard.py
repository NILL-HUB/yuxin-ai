"""渲染派发前的消费者检测：避免任务进无人消费的 render 队列永久 pending。

背景（2026-11-20）：`llmops-render-worker`（profile cloud-render）默认不启动，
`llmops-celery` 也不订阅 render 队列。显式开启云端回退但无消费者时，旧实现
只返回「已提交云端渲染」，用户永远等不到结果。
"""
import importlib

render_video = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.video_render_tools.render_video"
)


class _FakeInspect:
    def __init__(self, payload):
        self._payload = payload

    def active_queues(self):
        return self._payload


class _FakeControl:
    def __init__(self, payload=None, raise_exc=None):
        self._payload = payload
        self._raise_exc = raise_exc

    def inspect(self, timeout=None):  # noqa: ARG002
        if self._raise_exc:
            raise self._raise_exc
        return _FakeInspect(self._payload)


def _patch_control(monkeypatch, control):
    import app.http.celery_app as celery_module

    monkeypatch.setattr(celery_module, "celery_app", type("X", (), {"control": control}))
    render_video._RENDER_WORKER_CACHE.update({"checked_at": 0.0, "online": None})


def test_online_when_render_queue_has_consumer(monkeypatch):
    _patch_control(monkeypatch, _FakeControl({
        "celery@node1": [{"name": "celery"}, {"name": "render"}],
    }))
    assert render_video._render_worker_online() is True


def test_offline_when_no_worker_subscribes_render(monkeypatch):
    _patch_control(monkeypatch, _FakeControl({
        "celery@node1": [{"name": "celery"}, {"name": "mail"}, {"name": "consolidation"}],
    }))
    assert render_video._render_worker_online() is False


def test_unknown_when_inspect_raises(monkeypatch):
    _patch_control(monkeypatch, _FakeControl(raise_exc=RuntimeError("broker down")))
    assert render_video._render_worker_online() is None


def test_unknown_when_no_workers(monkeypatch):
    _patch_control(monkeypatch, _FakeControl({}))
    assert render_video._render_worker_online() is None


def test_result_is_cached(monkeypatch):
    calls = {"n": 0}

    class _Counting(_FakeControl):
        def inspect(self, timeout=None):  # noqa: ARG002
            calls["n"] += 1
            return _FakeInspect({"celery@n": [{"name": "render"}]})

    _patch_control(monkeypatch, _Counting())
    assert render_video._render_worker_online() is True
    assert render_video._render_worker_online() is True
    assert calls["n"] == 1, "30s 内应命中缓存，避免每次渲染都打 broker"


def test_cloud_fallback_default_matches_config():
    """兜底默认值必须与 config.py 的 RENDER_CLOUD_FALLBACK_ENABLED(默认 false) 一致。"""
    import inspect

    source = inspect.getsource(render_video._cloud_fallback_enabled)
    assert 'RENDER_CLOUD_FALLBACK_ENABLED", False' in source
