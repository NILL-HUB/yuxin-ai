"""McpImportService 单测：URL 预览链路的 headers 形态归一。

工厂侧对 binding.headers 一律走 `decrypt_headers`（运行时 headers 恒为密文），
因此 preview 必须先把调用方传入的 headers 归一为密文（幂等加密），否则管理员
在 URL 导入时输入明文 headers 会在远端请求前直接抛「凭证解密失败」。
"""

from types import SimpleNamespace

from internal.service.mcp_import_service import McpImportService
from internal.service.tool_credential_encryptor import decrypt_headers, encrypt_headers, is_encrypted


class _RecordingFactory:
    def __init__(self, tools=None):
        self.bindings = []
        self.tools = tools if tools is not None else [{"name": "tool-a", "description": "d"}]

    def _list_remote_tools(self, binding):
        self.bindings.append(binding)
        return self.tools


def _build_service(*, factory=None):
    service = McpImportService(
        db=SimpleNamespace(session=SimpleNamespace(), engine=SimpleNamespace()),
        mcp_service=SimpleNamespace(),
    )
    service._tool_factory = factory or _RecordingFactory()
    return service


class TestPreviewHeadersNormalization:
    def test_preview_should_encrypt_plaintext_headers_before_factory_call(self):
        factory = _RecordingFactory()
        service = _build_service(factory=factory)

        result = service.preview_tools_from_url(
            "https://mcp.example.com/mcp",
            headers=[{"key": "Authorization", "value": "Bearer abc"}],
            transport="streamable_http",
        )

        assert result["tools"][0]["name"] == "tool-a"
        sent = factory.bindings[0]["headers"]
        assert is_encrypted(sent[0]["value"])
        assert decrypt_headers(sent) == [{"key": "Authorization", "value": "Bearer abc"}]

    def test_preview_should_keep_encrypted_headers_idempotent(self):
        encrypted = encrypt_headers([{"key": "Authorization", "value": "Bearer abc"}])
        factory = _RecordingFactory()
        service = _build_service(factory=factory)

        service.preview_tools_from_url(
            "https://mcp.example.com/mcp",
            headers=encrypted,
            transport="streamable_http",
        )

        sent = factory.bindings[0]["headers"]
        assert sent[0]["value"] == encrypted[0]["value"]
        assert decrypt_headers(sent) == [{"key": "Authorization", "value": "Bearer abc"}]

    def test_preview_should_pass_empty_headers_through(self):
        factory = _RecordingFactory()
        service = _build_service(factory=factory)

        service.preview_tools_from_url("https://mcp.example.com/mcp", headers=[], transport="http")

        assert factory.bindings[0]["headers"] == []


class TestHasMcpProviderTable:
    def test_should_inspect_sync_engine(self, monkeypatch):
        """元数据检查必须走同步引擎（async engine 不支持 inspect）。"""
        probed = []
        import internal.service.mcp_import_service as import_service_module

        class _Inspector:
            def has_table(self, name):
                probed.append(name)
                return True

        monkeypatch.setattr(import_service_module, "inspect", lambda engine: _Inspector())
        service = _build_service()
        service.db = SimpleNamespace(sync_engine=object())

        assert service._has_mcp_provider_table() is True
        assert probed == ["mcp_provider"]
