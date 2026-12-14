"""工具计费包装层 + 资源类型白名单守卫（2026-12-03 全量核查修复）。

## 背景：这不是「图片一个工具」的问题

用户反馈「豆包 5.5 出两张图只扣 6 算力，疑似只算了 LLM」。顺着查下去发现
计费链路有**两处系统性断链**，影响面是所有工具而不是图片：

1. `tool_billing_wrapper._resource_id_for()` 按 `model_type in
   (builtin/mcp/skill)` 查资源行，但这三个值**不在** admin 的
   `MODEL_TYPES` 白名单里 → 管理端无法创建 → 线上库一行都没有 →
   **所有内置工具/MCP/CLI/Skill 调用一个都没扣过费**，且静默无日志。
2. `public_ai_feature_config` 里**缺少** `builtin_tool`/`mcp_tool`/
   `skill_run`/`image_generation`/`video_generation`/`tts`/`asr`/`ocr` 行，
   而 `feature_billable()` 缺行即返回 False → 即使配了价也一律「系统承担」。

本文件把这两条钉死：资源类型必须与包装层查询一致、每个计费 feature 必须存在。
"""
import importlib

import pytest

wrapper = importlib.import_module("internal.service.tool_billing_wrapper")
billing_center = importlib.import_module(
    "internal.service.admin_billing_center_service"
)
feature_service = importlib.import_module(
    "internal.service.public_ai_feature_service"
)


class TestResourceTypeCoverage:
    """工具计费资源类型必须三处一致（包装层查询 / 定价入口 / feature 开关）。"""

    def test_wrapper_kinds_are_creatable_by_admin(self):
        """包装层查的每种 kind，都必须能在资源定价页被创建。

        历史缺陷：包装层查 builtin/mcp/skill，而 admin 只允许模型类型
        （MODEL_TYPES 白名单不含这四类）→ 永远查不到行 → 静默漏计费。
        """
        queried = {"builtin", "mcp", "skill"}
        creatable = billing_center.TOOL_PRICING_RESOURCE_TYPES | {"api_tool"}
        assert queried <= creatable, (
            f"包装层查询的类型未全部可创建：{sorted(queried - creatable)}"
        )

    def test_every_tool_pricing_kind_has_a_billable_feature(self):
        """每种工具计费 kind 都要有对应开关行，否则 feature_billable() 恒 False。

        这些行不是 AI 功能：必须在 `TOOL_BILLING_SWITCHES`（启动补齐的计费清单），
        且**不在** `_BUILTIN_FEATURES`（公共 AI 模型绑定目录）。
        """
        from internal.service.tool_billing_switches import TOOL_BILLING_SWITCHES

        ai_keys = {item["feature_key"] for item in feature_service._BUILTIN_FEATURES}
        billing_by_key = {item["feature_key"]: item for item in TOOL_BILLING_SWITCHES}
        required = {
            "builtin": "builtin_tool",
            "mcp": "mcp_tool",
            "skill": "skill_run",
        }
        missing = {
            kind: key for kind, key in required.items() if key not in billing_by_key
        }
        assert not missing, f"缺少工具计费开关：{missing}"
        leaked = set(billing_by_key) & ai_keys
        assert not leaked, f"工具计费开关不得出现在公共 AI 目录：{sorted(leaked)}"
        for key in billing_by_key:
            assert billing_by_key[key]["model_type"] == "billing", key
            assert billing_by_key[key]["billable"] is True, key

    @pytest.mark.parametrize(
        "feature_key",
        ["image_generation", "video_generation", "tts", "asr", "ocr"],
    )
    def test_generation_features_are_registered(self, feature_key):
        """生成/媒体类计费 feature 必须在内置清单里（缺行 = 永远系统承担）。"""
        keys = {item["feature_key"] for item in feature_service._BUILTIN_FEATURES}
        assert feature_key in keys

    def test_generation_features_are_billable(self):
        """生成类必须 billable=True：用户主动发起且产出资产，没有「系统承担」的理由。"""
        by_key = {item["feature_key"]: item for item in feature_service._BUILTIN_FEATURES}
        for key in ("image_generation", "video_generation", "tts", "asr", "ocr"):
            assert by_key[key]["billable"] is True, f"{key} 应为 billable"


class TestSelfBilledProviders:
    """自计费工具（内部按真实用量扣）不得被包装层再按「一次」扣一遍。"""

    def test_image_and_video_are_self_billed(self):
        assert "generation" in wrapper.SELF_BILLED_PROVIDERS

    def test_audio_tools_are_self_billed(self):
        assert "audio_tools" in wrapper.SELF_BILLED_PROVIDERS

    def test_search_and_digital_human_keep_specialized_billing(self):
        assert "web_tools" in wrapper.SELF_BILLED_PROVIDERS
        assert "talking_video_tools" in wrapper.SELF_BILLED_PROVIDERS

    def test_wrap_builtin_skips_self_billed_provider(self):
        """自计费 provider 必须原样返回工具（不替换 _run）。"""

        class _Tool:
            name = "image_generate"

            def _run(self, **_kwargs):
                return "ok"

        tool = _Tool()
        original = tool._run.__func__
        result = wrapper.wrap_builtin_tool(
            tool, account_id="acc-1", provider_name="generation"
        )
        assert result is tool
        # 绑定方法每次访问都是新对象，比较底层函数
        assert result._run.__func__ is original

    def test_wrap_builtin_does_not_wrap_when_resource_missing(self, monkeypatch):
        """普通工具未配价时保持原函数（不误扣），但必须留下可查的跳过原因。"""
        monkeypatch.setattr(
            wrapper, "resolve_tool_resource", lambda *a, **kw: ("", "resource_row_missing")
        )

        class _Tool:
            name = "host_os"

            def _run(self, **_kwargs):
                return "ok"

        tool = _Tool()
        original = tool._run.__func__
        result = wrapper.wrap_builtin_tool(
            tool, account_id="acc-1", provider_name="host_os"
        )
        assert result._run.__func__ is original

    def test_resolve_tool_resource_returns_reason(self, monkeypatch):
        """跳过原因必须能说清是「没建行 / 不是按次 / 零价」，便于排障。"""

        class _Row:
            pricing_mode = "per_call"
            price_per_call = 0
            id = "res-1"

        class _Query:
            def filter(self, *_a, **_kw):
                return self

            def one_or_none(self):
                return _Row()

        class _Session:
            def query(self, *_a, **_kw):
                return _Query()

        class _DB:
            session = _Session()

        import internal.extension.database_extension as db_ext

        monkeypatch.setattr(db_ext, "db", _DB())
        resource_id, reason = wrapper.resolve_tool_resource("builtin:x", "builtin")
        assert resource_id == ""
        assert reason == "zero_price"


class TestNoDoubleBilling:
    """图片/视频/语音在工具内部计费后，包装层必须跳过（否则重复扣）。"""

    def test_all_self_billed_providers_skip_wrapping(self):
        """逐个 provider 验证：避免将来新增生成类工具时漏登记。"""
        skipped = []
        for provider in sorted(wrapper.SELF_BILLED_PROVIDERS):

            class _Tool:
                name = f"tool_{provider}"

                def _run(self, **_kwargs):
                    return "ok"

            tool = _Tool()
            original = tool._run.__func__
            wrapper.wrap_builtin_tool(tool, account_id="acc-1", provider_name=provider)
            if tool._run.__func__ is original:
                skipped.append(provider)
        assert skipped == sorted(wrapper.SELF_BILLED_PROVIDERS), (
            f"这些自计费 provider 仍被包装层重复计费：{set(wrapper.SELF_BILLED_PROVIDERS) - set(skipped)}"
        )
