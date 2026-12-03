"""外部素材任务：下载完成后必须把素材回填到对话消息。

2026-12-04 产物链路审计发现的断链：`fetch_media` 工具在派发时已经把
`message_id` / `conversation_id` 传了下来，但任务函数签名**没有接收**，
于是素材下载完成后只在知识库里，对话里什么都看不到。
"""

from types import SimpleNamespace


def _fake_injector(services):
    class _Injector:
        def get(self, cls):
            key = getattr(cls, "__name__", str(cls))
            if key in services:
                return services[key]
            raise RuntimeError(f"unexpected service {key}")

    return _Injector()


def test_media_fetch_task_accepts_and_forwards_message_context(monkeypatch):
    import internal.task.media_fetch_tasks as mod

    calls = {}

    class _FakeAccountService:
        def get_account(self, account_id):
            return SimpleNamespace(id=account_id)

    class _FakeKBService:
        def get_accessible_base(self, kb_id, account):
            return SimpleNamespace(id=kb_id, base_type="video")

    class _FakeMediaService:
        def import_document(self, **kwargs):
            calls["import"] = kwargs
            return SimpleNamespace(id="doc-1", name="素材.mp4", upload_file_id="uf-1")

    class _FakeArtifactNotifier:
        pass

    notifier_calls = {}

    def _fake_notify(**kwargs):
        notifier_calls.update(kwargs)
        return True

    import internal.service.artifact_notification_service as ans

    monkeypatch.setattr(ans, "notify_artifact_ready", _fake_notify)

    class _FakeKBServiceWithArtifact(_FakeKBService):
        def build_output_artifact(self, document):
            return {"name": "素材.mp4", "url": "https://cdn.local/x.mp4"}

    monkeypatch.setattr(
        mod,
        "_normalize_max_bytes",
        lambda value: None,
    )
    import app.http.module as module_mod

    monkeypatch.setattr(
        module_mod,
        "injector",
        _fake_injector(
            {
                "AccountService": _FakeAccountService(),
                "KnowledgeBaseService": _FakeKBServiceWithArtifact(),
                "MediaFetchService": _FakeMediaService(),
            }
        ),
        raising=False,
    )

    result = mod.media_fetch_task.run(
        url="https://example.com/v.mp4",
        knowledge_base_id="kb-1",
        account_id="11111111-1111-1111-1111-111111111111",
        message_id="msg-9",
        conversation_id="conv-9",
    )

    assert notifier_calls["message_id"] == "msg-9"
    assert notifier_calls["conversation_id"] == "conv-9"
    assert notifier_calls["artifact"]["url"] == "https://cdn.local/x.mp4"
    assert result is not None


def test_media_fetch_task_skips_notify_without_message(monkeypatch):
    """没有消息上下文时不应回填（例如非对话路径触发）。"""
    import internal.task.media_fetch_tasks as mod

    notifier_calls = {}

    import internal.service.artifact_notification_service as ans

    def _fake_notify(**kwargs):
        notifier_calls.update(kwargs)
        return True

    monkeypatch.setattr(ans, "notify_artifact_ready", _fake_notify)

    class _FakeAccountService:
        def get_account(self, account_id):
            return SimpleNamespace(id=account_id)

    class _FakeKBService:
        def get_accessible_base(self, kb_id, account):
            return SimpleNamespace(id=kb_id, base_type="video")

        def build_output_artifact(self, document):
            return {"name": "x", "url": "u"}

    class _FakeMediaService:
        def import_document(self, **kwargs):
            return SimpleNamespace(id="doc-1", name="素材.mp4", upload_file_id="uf-1")

    import app.http.module as module_mod

    monkeypatch.setattr(
        module_mod,
        "injector",
        _fake_injector(
            {
                "AccountService": _FakeAccountService(),
                "KnowledgeBaseService": _FakeKBService(),
                "MediaFetchService": _FakeMediaService(),
            }
        ),
        raising=False,
    )

    mod.media_fetch_task.run(
        url="https://example.com/v.mp4",
        knowledge_base_id="kb-1",
        account_id="11111111-1111-1111-1111-111111111111",
    )

    assert not notifier_calls
