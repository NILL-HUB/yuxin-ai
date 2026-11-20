"""豆包 S2S 会话配置：SC2.0 走 character_manifest、O2.0 走 bot_name/system_role。"""

from internal.service.doubao_realtime_client import DoubaoRealtimeClient


def _client(model_version: str) -> DoubaoRealtimeClient:
    return DoubaoRealtimeClient(
        "key",
        model_version=model_version,
        bot_name="小钰",
        system_role="你是小钰，温柔聪慧的年轻女生。",
        speaking_style="语气亲和，偶尔俏皮。",
    )


def test_sc_v2_uses_character_manifest():
    config = _client("2.2.0.0")._session_config()
    dialog = config["dialog"]
    assert "character_manifest" in dialog
    assert "小钰" in dialog["character_manifest"]
    assert "温柔聪慧" in dialog["character_manifest"]
    assert "俏皮" in dialog["character_manifest"]
    # SC 版本下这三位不生效，不应再依赖它们表达人设
    assert "system_role" not in dialog
    assert "speaking_style" not in dialog


def test_o_v2_uses_legacy_persona_fields():
    config = _client("1.2.1.1")._session_config()
    dialog = config["dialog"]
    assert dialog["bot_name"] == "小钰"
    assert dialog["system_role"].startswith("你是小钰")
    assert dialog["speaking_style"].startswith("语气亲和")
    assert "character_manifest" not in dialog


def test_dialog_id_and_audio_config_passthrough():
    client = _client("2.2.0.0")
    client.dialog_id = "dialog-1"
    config = client._session_config()
    assert config["dialog"]["dialog_id"] == "dialog-1"
    assert config["tts"]["audio_config"]["sample_rate"] == 24000
    assert config["asr"]["audio_info"]["sample_rate"] == 16000
