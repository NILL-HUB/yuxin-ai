"""WechatService 回归测试：Quart 单栈下 wechat() 不再依赖 Flask request 上下文。

背景：迁移 Quart 后，_to_thread 线程内只有 Flask app context（无 request context）。
原实现直接访问 Flask request（request.data/method/args）必然抛 RuntimeError。
修复后改为路由层显式传入 method/body/query，本文件验证该链路。
"""
import uuid
from types import SimpleNamespace

import pytest

from internal.entity.app_entity import AppStatus
from internal.entity.platform_entity import WechatConfigStatus
from internal.exception import FailException
from internal.service.wechat_service import WechatService


class TestWechatServiceNoRequestContext:
    """回归：wechat() 在无 Flask request context 环境下可正常执行业务链路。"""

    def _make_service(self, app):
        service = WechatService(
            db=SimpleNamespace(),
            retrieval_service=SimpleNamespace(),
            app_config_service=SimpleNamespace(),
            conversation_service=SimpleNamespace(),
            language_model_service=SimpleNamespace(),
        )
        service.get = lambda model, app_id: app
        return service

    def test_wechat_get_app_not_published(self):
        """应用不存在/未发布：GET 抛 FailException（而非 request context RuntimeError）。"""
        service = self._make_service(None)
        with pytest.raises(FailException, match="未发布"):
            service.wechat(uuid.uuid4(), method="GET", body=b"", query={})

    def test_wechat_get_signature_verification_flow(self):
        """已发布+已配置：签名校验链路可执行，证明未卡在 Flask request 访问。"""
        service = self._make_service(
            SimpleNamespace(
                id=uuid.uuid4(),
                status=AppStatus.PUBLISHED,
                wechat_config=SimpleNamespace(
                    status=WechatConfigStatus.CONFIGURED, wechat_token="test-token"
                ),
            )
        )
        with pytest.raises(FailException):
            # 无效签名 → check_signature 抛 InvalidSignatureException → FailException
            service.wechat(
                uuid.uuid4(),
                method="GET",
                body=b"",
                query={"signature": "bad", "timestamp": "1", "nonce": "2", "echostr": "x"},
            )

    @staticmethod
    def _configured_app():
        return SimpleNamespace(
            id=uuid.uuid4(),
            status=AppStatus.PUBLISHED,
            wechat_config=SimpleNamespace(
                status=WechatConfigStatus.CONFIGURED, wechat_token="test-token"
            ),
        )

    @staticmethod
    def _signature(token: str, timestamp: str, nonce: str) -> str:
        import hashlib

        return hashlib.sha1("".join(sorted([token, timestamp, nonce])).encode()).hexdigest()

    def test_wechat_post_rejects_missing_or_invalid_signature(self):
        """POST 消息推送必须验签：缺失/错误签名不得进入消息处理（防伪造注入）。"""
        service = self._make_service(self._configured_app())
        body = (
            b"<xml><ToUserName><![CDATA[gh_1]]></ToUserName>"
            b"<FromUserName><![CDATA[openid_1]]></FromUserName>"
            b"<CreateTime>123</CreateTime><MsgType><![CDATA[text]]></MsgType>"
            b"<Content><![CDATA[hello]]></Content><MsgId>1</MsgId></xml>"
        )

        for query in ({}, {"signature": "bad", "timestamp": "1", "nonce": "2"}):
            with pytest.raises(FailException, match="签名校验失败"):
                service.wechat(uuid.uuid4(), method="POST", body=body, query=query)

    def test_wechat_post_valid_signature_enters_business_flow(self):
        """合法签名可继续业务分支：非文本/语音类型返回明确的业务提示。"""
        service = self._make_service(self._configured_app())
        body = (
            b"<xml><ToUserName><![CDATA[gh_1]]></ToUserName>"
            b"<FromUserName><![CDATA[openid_1]]></FromUserName>"
            b"<CreateTime>123</CreateTime><MsgType><![CDATA[image]]></MsgType>"
            b"<PicUrl><![CDATA[https://example.com/a.jpg]]></PicUrl>"
            b"<MsgId>1</MsgId></xml>"
        )
        query = {
            "timestamp": "1",
            "nonce": "2",
        }
        query["signature"] = self._signature("test-token", "1", "2")

        reply = service.wechat(uuid.uuid4(), method="POST", body=body, query=query)

        assert "只支持文本和语音消息" in reply

    def test_wechat_post_unconfigured_app_returns_business_error(self):
        """未配置公众号的应用：POST 返回业务提示而不是 500。"""
        service = self._make_service(
            SimpleNamespace(
                id=uuid.uuid4(),
                status=AppStatus.PUBLISHED,
                wechat_config=SimpleNamespace(status=WechatConfigStatus.UNCONFIGURED),
            )
        )
        body = (
            b"<xml><ToUserName><![CDATA[gh_1]]></ToUserName>"
            b"<FromUserName><![CDATA[openid_1]]></FromUserName>"
            b"<CreateTime>123</CreateTime><MsgType><![CDATA[text]]></MsgType>"
            b"<Content><![CDATA[hello]]></Content><MsgId>1</MsgId></xml>"
        )

        reply = service.wechat(uuid.uuid4(), method="POST", body=body, query={})

        assert "未发布到微信公众号" in reply

    def test_wechat_post_malformed_body_returns_business_error(self):
        """已配置应用：合法签名但消息体非法 → 明确业务异常，不得 500。"""
        service = self._make_service(self._configured_app())
        query = {"timestamp": "1", "nonce": "2"}
        query["signature"] = self._signature("test-token", "1", "2")

        with pytest.raises(FailException, match="消息格式非法"):
            service.wechat(uuid.uuid4(), method="POST", body=b"not-xml", query=query)

    def test_wechat_post_unconfigured_malformed_body_returns_business_error(self):
        """未配置应用 + 非法消息体：退化为文案业务异常，不得 500。"""
        service = self._make_service(
            SimpleNamespace(
                id=uuid.uuid4(),
                status=AppStatus.PUBLISHED,
                wechat_config=SimpleNamespace(status=WechatConfigStatus.UNCONFIGURED),
            )
        )

        with pytest.raises(FailException, match="未发布到微信公众号"):
            service.wechat(uuid.uuid4(), method="POST", body=b"not-xml", query={})

    def test_transcribe_wechat_voice_uses_builtin_recognition(self):
        service = self._make_service(None)
        service.im_voice_service = SimpleNamespace(
            transcribe_wechat_voice=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("should not call im voice service")
            )
        )
        msg = SimpleNamespace(
            recognition="微信自带识别结果",
            media_id="media-1",
            format="amr",
        )

        assert service._transcribe_wechat_voice(None, msg) == "微信自带识别结果"

    def test_transcribe_wechat_voice_delegates_to_im_voice_service(self):
        calls = []
        service = self._make_service(None)
        service.im_voice_service = SimpleNamespace(
            transcribe_wechat_voice=lambda *args, **kwargs: calls.append((args, kwargs))
            or "转写文本"
        )
        msg = SimpleNamespace(
            recognition="",
            media_id="media-1",
            format="amr",
        )
        wechat_config = SimpleNamespace(wechat_app_id="app-1")

        result = service._transcribe_wechat_voice(wechat_config, msg)

        assert result == "转写文本"
        assert calls[0][0][0] is wechat_config
        assert calls[0][0][1] == "media-1"
        assert calls[0][1]["audio_format"] == "amr"
