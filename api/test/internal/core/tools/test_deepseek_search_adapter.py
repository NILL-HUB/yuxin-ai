"""DeepSeek 官方搜索接入（2026-12-05）。

## 调研结论（官方文档）

| 项 | 值 |
|---|---|
| 端点 | `POST https://api.deepseek.com/v1/tools/search`（**独立端点**，不需配合 chat completions） |
| 鉴权 | `Authorization: Bearer <DEEPSEEK_API_KEY>` |
| 请求 | `{query, count(1-50), ori_question, localization, need_content}` |
| 响应 | `results[]`: `rerank_score / title / url / snippet / summary / content / site_name / date / authority` |
| 计费 | **$0.75/千次成功请求**；空结果/失败/超时不计费 |
| 限流 | 100 QPS |
| 算子 | `site:` / `-site:` / 精确短语 / `lang:` / `after:` / `before:` |

## 成本真相（需要纠正的一个说法）

用户以为 DeepSeek（¥5/千次）比博查（「千次 36 元」）便宜。实测我们 DB 里
博查的 `cost_per_call` 是 **0.0036 元/次 = ¥3.6/千次**（seed 写死），
DeepSeek 按汇率 7.2 约 **¥5.4/千次**——**DeepSeek 反而更贵**。

但接入仍然值得，理由不是价格而是**质量**：
- `rerank_score`（0-3，≥1.5 为高质量）可用于结果过滤
- `authority`（-1~4，≥3 为高权威）可用于来源可信度排序
- `summary`（600-800 字，专为模型阅读）比博查的 snippet 信息量更大
- 支持 `site:` / `after:` / `before:` 等高级算子

所以本文件的测试同时锁定**价格事实**（避免文档再写错）。
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest


class TestDeepSeekAdapterRegistered:
    """适配器必须注册进 `SEARCH_PROVIDER_ADAPTERS`（否则模型池配了也调不到）。"""

    def test_adapter_in_registry(self):
        from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
            SEARCH_PROVIDER_ADAPTERS,
        )

        assert "deepseek" in SEARCH_PROVIDER_ADAPTERS, (
            f"deepseek 适配器未注册（现有={sorted(SEARCH_PROVIDER_ADAPTERS)}）"
        )

    def test_adapter_requires_key(self):
        from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
            SEARCH_PROVIDER_ADAPTERS,
        )

        assert SEARCH_PROVIDER_ADAPTERS["deepseek"].requires_key is True

    def test_adapter_quality_tier_reflects_source_quality(self):
        """质量分应高于 tavily/serpapi（官方搜索有 rerank + authority）。"""
        from internal.core.tools.builtin_tools.providers.web_tools.web_search import (
            SEARCH_PROVIDER_ADAPTERS,
        )

        ds = SEARCH_PROVIDER_ADAPTERS["deepseek"].default_quality_tier
        assert ds >= 4.0, f"deepseek 质量分 {ds} 偏低（应 ≥4.0，介于博查5.0与tavily3.5之间）"


class TestDeepSeekRequestShape:
    """请求必须符合官方 schema（`POST /v1/tools/search`）。"""

    def _run_with(self, payload: dict, monkeypatch=None):
        """跑适配器并返回 (result, captured_request)。"""
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        captured: dict = {}

        class _Resp:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return payload

        def _fake_post(url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return _Resp()

        import internal.lib.http_compat as http_compat

        with patch.object(http_compat, "post", _fake_post):
            result = mod._deepseek_search("测试查询", 5, "sk-test")
        return result, captured

    def test_endpoint_and_auth_header(self):
        result, captured = self._run_with({"results": []})
        assert captured["url"] == "https://api.deepseek.com/v1/tools/search"
        headers = captured.get("headers") or {}
        auth = headers.get("Authorization") or headers.get("authorization")
        assert auth == "Bearer sk-test", f"鉴权头错误：{headers}"

    def test_request_body_uses_count_not_max_results(self):
        """官方参数是 `count`（`max_results` 是别的家的叫法）。"""
        result, captured = self._run_with({"results": []})
        body = captured.get("json") or {}
        assert body.get("query") == "测试查询"
        assert body.get("count") == 5
        assert "max_results" not in body, "DeepSeek 用 count，不是 max_results"

    def test_count_clamped_to_api_limit(self):
        """官方上限 50、下限 1。"""
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        captured = {}

        class _Resp:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return {"results": []}

        import internal.lib.http_compat as http_compat

        with patch.object(http_compat, "post", lambda url, **kw: (captured.update(kw), _Resp())[1]):
            mod._deepseek_search("q", 200, "k")
        assert (captured.get("json") or {}).get("count") == 50

    def test_empty_key_returns_none(self):
        """无 KEY 返回 None（交由降级链尝试下一家），不发请求。"""
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        assert mod._deepseek_search("q", 5, "") is None


class TestDeepSeekResponseNormalization:
    """响应要归一化成统一 `{title, url, snippet}`（与博查/tavily 同口径）。"""

    def _run(self, payload):
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        class _Resp:
            status_code = 200

            @staticmethod
            def raise_for_status():
                return None

            @staticmethod
            def json():
                return payload

        import internal.lib.http_compat as http_compat

        with patch.object(http_compat, "post", lambda url, **kw: _Resp()):
            return mod._deepseek_search("q", 5, "k")

    def test_prefers_summary_over_snippet(self):
        """`summary`（600-800 字，专为模型阅读）优先于 `snippet`（100-200 字）。"""
        out = self._run({
            "results": [{
                "title": "标题",
                "url": "https://example.com/a",
                "snippet": "短摘要",
                "summary": "长摘要，信息量更大",
            }]
        })
        assert out[0]["title"] == "标题"
        assert out[0]["url"] == "https://example.com/a"
        assert out[0]["snippet"] == "长摘要，信息量更大", (
            "应优先用 summary（官方为模型阅读设计的长摘要）"
        )

    def test_falls_back_to_snippet_when_summary_missing(self):
        out = self._run({
            "results": [{"title": "t", "url": "u", "snippet": "只有短摘要"}]
        })
        assert out[0]["snippet"] == "只有短摘要"

    def test_empty_results_returns_empty_list(self):
        """空结果是**成功**（HTTP 200 + 空数组）：不返回 None，否则会被当失败重试。"""
        out = self._run({"results": []})
        assert out == [], "空结果必须返回 []，返回 None 会被降级链当成供应商故障"

    def test_malformed_items_skipped(self):
        out = self._run({"results": ["not-a-dict", {"title": "ok", "url": "u"}, None]})
        assert len(out) == 1


class TestSearchProviderSeedCost:
    """DeepSeek 的成本必须**如实**写进 seed（0.75 USD/千次 ≈ 0.0054 元/次）。

    ## 为什么这条测试重要

    用户提出「DeepSeek 5 元/千次比博查 36 元便宜」，但我们 DB 里博查成本是
    **0.0036 元/次 = ¥3.6/千次**——DeepSeek 实际**更贵**。
    如果 seed 里把 DeepSeek 成本写低，毛利核算会出错（按次计费的成本基础错了，
    "毛利"就是假的）。
    """

    def test_deepseek_seed_exists(self):
        from internal.service.search_provider_service import SEARCH_PROVIDER_SEEDS

        providers = {row[0] for row in SEARCH_PROVIDER_SEEDS}
        assert "deepseek" in providers, (
            f"seed 里缺 deepseek（现有={sorted(providers)}）——"
            "模型池不会自动建行，管理员在 admin 看不到该供应商"
        )

    def test_cost_reflects_actual_usd_price(self):
        """0.75 USD/千次，按 7.2 汇率 ≈ 0.0054 元/次。"""
        from internal.service.search_provider_service import SEARCH_PROVIDER_SEEDS

        row = next(r for r in SEARCH_PROVIDER_SEEDS if r[0] == "deepseek")
        cost = Decimal(row[3])
        # 允许 7.0–7.4 汇率区间
        assert Decimal("0.0052") <= cost <= Decimal("0.0056"), (
            f"deepseek 成本写成了 {cost} 元/次（应 ≈0.0054，即 $0.75/千次 × 7.2）"
        )

    def test_cost_is_higher_than_bocha(self):
        """事实核验：DeepSeek 比博查**贵**（避免文档再写反）。"""
        from internal.service.search_provider_service import SEARCH_PROVIDER_SEEDS

        by_provider = {r[0]: Decimal(r[3]) for r in SEARCH_PROVIDER_SEEDS}
        assert by_provider["deepseek"] > by_provider["bocha"], (
            "DeepSeek(0.0054) 实际比博查(0.0036) 贵——"
            "若这条失败说明有人把成本改错了"
        )


class TestDeepSeekFallbackChain:
    """降级链：DeepSeek 失败应能落到下一家（不能因一家挂掉整体不可用）。"""

    def test_adapter_returns_none_on_http_error(self):
        """HTTP 非 2xx → 返回 None（交给降级链），不抛异常。"""
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        import internal.lib.http_compat as http_compat

        with patch.object(http_compat, "post", side_effect=RuntimeError("boom")):
            assert mod._deepseek_search("q", 5, "k") is None

    def test_402_insufficient_balance_treated_as_failure(self):
        """HTTP 402 = 余额不足 → None（降级到下一家，而不是让整次搜索失败）。"""
        import importlib
        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )

        class _Resp:
            status_code = 402

            @staticmethod
            def raise_for_status():
                raise RuntimeError("402")

            @staticmethod
            def json():
                return {}

        import internal.lib.http_compat as http_compat

        with patch.object(http_compat, "post", lambda url, **kw: _Resp()):
            assert mod._deepseek_search("q", 5, "k") is None


class TestKeyPoolResourceKindIsolation:
    """搜索取 KEY 必须限定 `resource_kind='web_search'`（2026-12-05 实测缺口）。

    ## 问题

    `resolve_key(provider)` 只按 provider 过滤，不区分 `resource_kind`。
    实测：`deepseek` provider 下有一条 `resource_kind='chat'` 的模型 KEY，
    它会被当成搜索 KEY 取出来用。

    **短期看没问题**（DeepSeek 同一 API Key 确实既能 chat 也能搜索，已实测），
    但这是个**隐患**：
    - 若某个 provider 的 chat KEY 与搜索 KEY 是两把不同的 key（如博查只有搜索
      KEY，但若将来接入某家 chat+search 分开计费的服务），会取错；
    - KEY 的失败计数/额度会混在一起统计（chat 的失败会累加到搜索的熔断上）。

    ## 修复口径

    `resolve_key(provider, resource_kind=...)` 支持限定类型；搜索链路传
    `"web_search"`。**向后兼容**：不传时行为不变（历史调用方不受影响）。
    """

    def test_resolve_key_accepts_resource_kind(self):
        import inspect

        from internal.service import search_provider_service as mod

        params = inspect.signature(mod.resolve_key).parameters
        assert "resource_kind" in params, (
            "resolve_key 必须支持 resource_kind 限定——"
            "否则 chat KEY 会被当搜索 KEY 用"
        )

    def test_search_chain_passes_web_search_kind(self):
        """搜索工具调用时必须传 resource_kind='web_search'。"""
        import importlib
        import inspect

        mod = importlib.import_module(
            "internal.core.tools.builtin_tools.providers.web_tools.web_search"
        )
        source = inspect.getsource(mod.WebSearchTool._run)
        assert 'resource_kind="web_search"' in source or "resource_kind='web_search'" in source, (
            "WebSearchTool 未限定 resource_kind='web_search'，会取到 chat KEY"
        )
