"""`video_generate` 通用工具（2026-12-02 方案 C 阶段 2）。

## 这个文件锁住的三件事

1. **必须异步**：视频要 1~30 分钟，工具运行时内联上限 120s。若工具自己同步
   等结果，每次调用都会超时且产物丢失。断言点：工具只派发、立即返回 task_id，
   **不在工具内发任何 HTTP 请求**。
2. **上下文来自工厂 kwargs**：`account_id` / `message_id` / `conversation_id` 由
   `build_builtin_tool` 在**实例化时**注入，`_run` 的 `**inner` 只有调用参数。
   早前从 `inner` 取 account_id 恒为空 → 每次生成都报「缺少账号」。这个坑
   2026-12-02 在 image_generate 与 video_generate 上同时存在，必须锁住。
3. **场景校验前置**：缺参考图、时长越界要在**派发前**拦掉，别把无效任务
   提交给供应商（会白占配额、甚至计费）。

所有外部依赖（Celery、模型池）都被替身接管，**不出片、不产生费用**。
"""
from types import SimpleNamespace

import pytest

from internal.core.tools.builtin_tools.providers.generation import video_generate as vg_module
from internal.exception import FailException

# 注意：包 `generation/__init__.py` 导出了同名**函数** video_generate，
# `from ... import video_generate as vg` 拿到的是函数而非模块（会报
# `'function' object has no attribute 'scene_router'`）。必须用 importlib 取模块。
import importlib

vg = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.generation.video_generate"
)
assert vg is not vg_module  # 确保拿到的是模块


class _FakeCelery:
    def __init__(self):
        self.sent: list[dict] = []

    def send_task(self, name, **kwargs):
        self.sent.append({"name": name, **kwargs})
        return SimpleNamespace(id="celery-task-1")


@pytest.fixture
def fake_celery(monkeypatch):
    fake = _FakeCelery()
    import app.http.celery_app as celery_module

    monkeypatch.setattr(celery_module, "celery_app", fake)
    return fake


@pytest.fixture
def candidates(monkeypatch):
    """让场景路由返回一个方舟候选（不读真实模型池）。"""

    def _install(items):
        monkeypatch.setattr(vg.scene_router, "resolve_candidates", lambda *a, **kw: items)

    return _install


def _make_tool(**factory_kwargs):
    return vg.video_generate(**factory_kwargs)


class TestAsyncDispatch:
    def test_returns_immediately_with_task_id(self, fake_celery, candidates):
        candidates([
            {"provider": "VolcanoArk", "model": "doubao-seedance-2-5-260628",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-1", message_id="m-1", conversation_id="c-1")

        out = tool.invoke({"prompt": "小猫打哈欠", "duration": 5})

        import json

        payload = json.loads(out)
        assert payload["ok"] is True
        assert payload["dispatched"] is True
        assert payload["task_id"] == "celery-task-1"
        assert payload["channel"] == "ark"

    def test_dispatches_submit_task_with_context(self, fake_celery, candidates):
        """账号与消息上下文必须落到 kwargs 里，否则出片后无法入库/回填对话。"""
        candidates([
            {"provider": "VolcanoArk", "model": "m",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-9", message_id="msg-9", conversation_id="conv-9")
        tool.invoke({"prompt": "海", "duration": 4})

        sent = fake_celery.sent[0]
        assert sent["name"] == "internal.task.bailian_video_tasks.submit_video_job_task"
        kwargs = sent["kwargs"]
        assert kwargs["account_id"] == "acc-9"
        assert kwargs["message_id"] == "msg-9"
        assert kwargs["conversation_id"] == "conv-9"
        assert kwargs["channel"] == "ark"
        assert kwargs["duration"] == 4

    def test_does_not_make_http_calls(self, fake_celery, candidates, monkeypatch):
        """工具内部不得发 HTTP（同步等待必然被 120s 内联超时打断）。"""
        import internal.lib.http_compat as http

        monkeypatch.setattr(http, "post", lambda *a, **k: pytest.fail("工具不得同步发请求"))
        monkeypatch.setattr(http, "get", lambda *a, **k: pytest.fail("工具不得同步发请求"))
        candidates([
            {"provider": "VolcanoArk", "model": "m",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-1")
        out = tool.invoke({"prompt": "云"})
        assert '"ok": true' in out.lower()

    def test_dispatch_failure_reports_error(self, fake_celery, candidates, monkeypatch):
        candidates([
            {"provider": "VolcanoArk", "model": "m",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        monkeypatch.setattr(fake_celery, "send_task", lambda *a, **kw: SimpleNamespace(id=""))
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "云"})
        assert "派发失败" in str(exc.value)


class TestSceneSelection:
    def test_picks_first_supported_channel(self, fake_celery, candidates):
        """候选里有未接通道的供应商（AtlasCloud）时应跳过，而不是整体失败。"""
        candidates([
            {"provider": "atlascloud", "model": "bytedance/seedance-2.0/text-to-video",
             "base_url": "https://api.atlascloud.ai/v1", "api_key": "k"},
            {"provider": "SiliconFlow", "model": "Wan-AI/Wan2.2-I2V-A14B",
             "base_url": "https://api.siliconflow.cn/v1", "api_key": "k2"},
        ])
        tool = _make_tool(account_id="acc-1")
        out = tool.invoke({"prompt": "海", "scene": "image_to_video",
                           "image_urls": ["https://a/1.png"]})
        import json

        assert json.loads(out)["channel"] == "siliconflow"

    def test_no_supported_channel_gives_actionable_error(self, fake_celery, candidates):
        candidates([
            {"provider": "atlascloud", "model": "x",
             "base_url": "https://api.atlascloud.ai/v1", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "海"})
        message = str(exc.value)
        assert "模型池" in message
        assert "Seedance" in message

    def test_rejects_unknown_scene(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(ValueError):
            tool.invoke({"prompt": "海", "scene": "make_movie"})


class TestArgumentValidation:
    def test_empty_prompt_rejected(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "   "})
        assert "prompt" in str(exc.value)

    def test_image_to_video_requires_image(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "海", "scene": "image_to_video"})
        assert "参考图" in str(exc.value)

    def test_video_reference_needs_at_least_two(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({
                "prompt": "海", "scene": "video_reference",
                "image_urls": ["https://a/1.png"],
            })
        assert "至少 2 张" in str(exc.value)

    def test_duration_out_of_range(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool(account_id="acc-1")
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "海", "duration": 60})
        assert "0-30" in str(exc.value)

    def test_missing_account_rejected(self, fake_celery, candidates):
        candidates([])
        tool = _make_tool()  # 无 account_id
        with pytest.raises(FailException) as exc:
            tool.invoke({"prompt": "海"})
        assert "账号" in str(exc.value)

    def test_invalid_extra_params_ignored(self, fake_celery, candidates):
        """extra_params 是增强项，非法 JSON 不能让它整个生成失败。"""
        candidates([
            {"provider": "VolcanoArk", "model": "m",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-1")
        out = tool.invoke({"prompt": "海", "extra_params": "{not json"})
        import json

        assert json.loads(out)["ok"] is True
        assert fake_celery.sent[0]["kwargs"]["extra"] == {}

    def test_extra_params_json_parsed(self, fake_celery, candidates):
        candidates([
            {"provider": "VolcanoArk", "model": "m",
             "base_url": "https://ark.cn-beijing.volces.com/api/v3", "api_key": "k"},
        ])
        tool = _make_tool(account_id="acc-1")
        tool.invoke({"prompt": "海", "extra_params": '{"generate_audio": true, "seed": 7}'})
        assert fake_celery.sent[0]["kwargs"]["extra"] == {"generate_audio": True, "seed": 7}
