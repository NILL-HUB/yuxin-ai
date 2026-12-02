"""视频生成方言层（`generation/dialects.py` 视频部分）——2026-12-02 方案 C 阶段 2。

## 为什么这些断言值得写

视频接口的差异是**结构级**的，不是字段改名。写错不会被 lint / 类型检查发现，
只会表现为「提交成功后一直查不到结果」或「模型返回成功但解析不出地址」：

| 供应商 | 提交结构 | 状态枚举 | 结果字段 |
|---|---|---|---|
| 火山方舟 | `content[]`（text / image_url + role） | queued/running/succeeded/failed/expired | `content.video_url` |
| SiliconFlow | 扁平 `prompt` + `image` + `image_size` | InQueue/Generating/Succeed/Failed | `data.results[].url` |

方舟的 `role` 语义还有互斥规则：1 张=首帧、2 张=首尾帧、≥3 张=全模态参考。
传错 role 会被服务端拒绝或出片不符合预期，这类错误在 mock 测试里必须锁住。
"""
import pytest

from internal.core.tools.builtin_tools.providers.generation import dialects


class TestVideoSubmitPath:
    @pytest.mark.parametrize(
        ("provider", "expected"),
        [
            ("ark", "/contents/generations/tasks"),
            ("siliconflow", "/video/submit"),
        ],
    )
    def test_known_paths(self, provider, expected):
        assert dialects.video_submit_path(provider) == expected

    def test_unknown_provider_raises(self):
        """未知供应商必须抛错，不能静默回落成 openai 风格（视频端点不接受）。"""
        with pytest.raises(ValueError) as exc:
            dialects.video_submit_path("atlascloud")
        assert "atlascloud" in str(exc.value)
        assert "ark" in str(exc.value)


class TestBuildArkVideoRequest:
    def test_text_only_uses_content_list(self):
        body = dialects.build_video_submit_request(
            provider="ark",
            model="doubao-seedance-2-5-260628",
            prompt="小猫对着镜头打哈欠",
            duration=5,
            resolution="720p",
            ratio="16:9",
        )
        assert body["model"] == "doubao-seedance-2-5-260628"
        assert body["content"] == [{"type": "text", "text": "小猫对着镜头打哈欠"}]
        assert body["duration"] == 5
        assert body["resolution"] == "720p"
        assert body["ratio"] == "16:9"

    def test_single_image_is_first_frame(self):
        """1 张图 = 首帧（role 可省略，实现不写 role 让服务端按默认处理）。"""
        body = dialects.build_video_submit_request(
            provider="ark", model="m", prompt="p", image_urls=["https://a/1.png"]
        )
        images = [c for c in body["content"] if c["type"] == "image_url"]
        assert len(images) == 1
        assert images[0]["image_url"] == {"url": "https://a/1.png"}
        assert "role" not in images[0]

    def test_two_images_become_first_and_last_frame(self):
        """2 张图 = 首尾帧，role 必填（服务端强制）。"""
        body = dialects.build_video_submit_request(
            provider="ark", model="m", prompt="p",
            image_urls=["https://a/1.png", "https://a/2.png"],
        )
        images = [c for c in body["content"] if c["type"] == "image_url"]
        assert [i["role"] for i in images] == ["first_frame", "last_frame"]

    def test_three_or_more_images_are_references(self):
        """≥3 张 = 全模态参考，role 必须全部是 reference_image（与首尾帧互斥）。"""
        body = dialects.build_video_submit_request(
            provider="ark", model="m", prompt="p",
            image_urls=["https://a/1.png", "https://a/2.png", "https://a/3.png"],
        )
        images = [c for c in body["content"] if c["type"] == "image_url"]
        assert {i["role"] for i in images} == {"reference_image"}
        assert len(images) == 3

    def test_ark_whitelist_drops_siliconflow_params(self):
        """方舟只接受白名单专有参数：siliconflow 的 cfg/steps 必须被丢弃。"""
        body = dialects.build_video_submit_request(
            provider="ark", model="m", prompt="p",
            generate_audio=True, watermark=False, seed=42,
            cfg=7.5, num_inference_steps=20, negative_prompt="模糊",
        )
        assert body["generate_audio"] is True
        assert body["watermark"] is False
        assert body["seed"] == 42
        assert "cfg" not in body
        assert "num_inference_steps" not in body
        assert "negative_prompt" not in body

    def test_zero_duration_and_empty_optionals_omitted(self):
        """0/空串表示「用模型默认」，不能把 duration=0 发给服务端（会被判非法）。"""
        body = dialects.build_video_submit_request(
            provider="ark", model="m", prompt="p", duration=0, resolution="", ratio=""
        )
        assert "duration" not in body
        assert "resolution" not in body
        assert "ratio" not in body


class TestBuildSiliconflowVideoRequest:
    def test_flat_fields(self):
        body = dialects.build_video_submit_request(
            provider="siliconflow",
            model="Wan-AI/Wan2.2-I2V-A14B",
            prompt="海浪拍岸",
            image_urls=["https://a/1.png"],
            duration=5,
            resolution="1280x720",
        )
        assert body["prompt"] == "海浪拍岸"
        assert body["image"] == "https://a/1.png"
        assert body["image_size"] == "1280x720"
        # SiliconFlow 不用 content[] 结构
        assert "content" not in body

    def test_multiple_images_stay_list(self):
        body = dialects.build_video_submit_request(
            provider="siliconflow", model="m", prompt="p",
            image_urls=["https://a/1.png", "https://a/2.png"],
        )
        assert body["image"] == ["https://a/1.png", "https://a/2.png"]


class TestVideoTaskStatus:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # 方舟
            ("queued", "pending"),
            ("running", "running"),
            ("succeeded", "succeeded"),
            ("failed", "failed"),
            ("expired", "expired"),
            # SiliconFlow（注意 Succeed 少个 ed、InQueue 无空格）
            ("Succeed", "succeeded"),
            ("InQueue", "pending"),
            ("Generating", "running"),
            ("Failed", "failed"),
            # 未知保持 unknown，不能猜成成功（否则会去下载不存在的产物）
            ("weird-status", "unknown"),
        ],
    )
    def test_normalize(self, raw, expected):
        assert dialects.normalize_task_status({"status": raw}) == expected

    def test_nested_data_status_wins(self):
        payload = {"status": "queued", "data": {"status": "Succeed"}}
        assert dialects.normalize_task_status(payload) == "succeeded"


class TestVideoTaskResult:
    def test_ark_content_video_url(self):
        payload = {"status": "succeeded", "content": {"video_url": "https://v/1.mp4"}}
        assert dialects.parse_video_task_result("ark", payload) == ["https://v/1.mp4"]

    def test_siliconflow_results_list(self):
        payload = {"data": {"status": "Succeed", "results": [{"url": "https://v/2.mp4"}]}}
        assert dialects.parse_video_task_result("siliconflow", payload) == ["https://v/2.mp4"]

    def test_dedupes_and_ignores_blank(self):
        payload = {"data": {"results": [{"url": "https://v/1.mp4"}, {"url": "https://v/1.mp4"}, {"url": ""}]}}
        assert dialects.parse_video_task_result("siliconflow", payload) == ["https://v/1.mp4"]

    def test_returns_empty_when_absent(self):
        assert dialects.parse_video_task_result("ark", {"status": "running"}) == []


class TestTaskErrorMessage:
    def test_extracts_nested_error_message(self):
        payload = {"error": {"code": "ModelNotOpen", "message": "账号未开通该模型"}}
        assert "未开通" in dialects.task_error_message(payload)

    def test_falls_back_to_plain_message(self):
        assert dialects.task_error_message({"message": "任务失败"}) == "任务失败"

    def test_empty_when_none(self):
        assert dialects.task_error_message({}) == ""


class TestExtractTaskId:
    def test_ark_top_level_id(self):
        assert dialects.extract_task_id("ark", {"id": "cgt-2026-1"}) == "cgt-2026-1"

    def test_siliconflow_nested_request_id(self):
        payload = {"data": {"requestId": "req-abc"}}
        assert dialects.extract_task_id("siliconflow", payload) == "req-abc"

    def test_missing_returns_empty(self):
        assert dialects.extract_task_id("ark", {"status": "queued"}) == ""


class TestVideoCapabilities:
    def test_ark_supports_audio_and_1080p(self):
        caps = dialects.video_capabilities("ark")
        assert caps["supports_audio"] is True
        assert "1080p" in caps["resolutions"]
        assert caps["max_duration"] == 30

    def test_siliconflow_not_audio(self):
        caps = dialects.video_capabilities("siliconflow")
        assert caps["supports_audio"] is False
