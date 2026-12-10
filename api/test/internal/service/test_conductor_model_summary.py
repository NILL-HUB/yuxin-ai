"""指挥官模型摘要必须覆盖所有能力类型（2026-12-02 实测缺陷）。

## 缺陷

`_build_model_summary` 原实现「按 tier 升序取全局前 top_k=12」：

| 现象 | 实测 |
|---|---|
| 生成模型被聊天模型挤占 | 26 个活跃模型只看到 12 个，chat/embedding 占大半 |
| **高 tier 生成模型永久不可见** | Seedream-5.5(tier=2)、Wan2.2(tier=3) 从不出现在摘要里 |

后果：指挥官无法用 `model_id_hint` 指定生成模型（它不知道有这些模型），
生成任务只能靠工具内部写死的模型——「模型选择在 agent 上面」直接失效。

## 修法

按 `model_type` 分组、**每组各取前 top_k**（而非全局截断），并只暴露有
决策价值的类型（chat/multimodal/image_generation/video_generation/tts/ocr/asr/digital_human）。
"""
import inspect

import pytest


class TestModelSummaryCoverage:
    def test_uses_per_type_quota_not_global_truncation(self):
        """必须按 model_type 分组配额，不是全局截断。"""
        from internal.service import conductor_service as mod

        src = inspect.getsource(mod._build_model_summary)
        assert "per_type" in src, "必须有按类型分组的配额逻辑"
        assert "used >= top_k" in src, "每种类型独立计数"

    def test_filters_to_decision_relevant_types(self):
        """只暴露对模型选择有决策价值的类型。"""
        from internal.service import conductor_service as mod

        src = inspect.getsource(mod._build_model_summary)
        assert "visible_types" in src
        for t in ("image_generation", "video_generation", "tts"):
            assert t in src, f"生成类 {t} 必须可见（否则指挥官无法指定）"

    def test_excludes_internal_resource_types(self):
        """embedding/rerank/api_tool/web_search 不露给指挥官（无决策价值）。"""
        from internal.service import conductor_service as mod

        src = inspect.getsource(mod._build_model_summary)
        visible_block = src[src.index("visible_types = ("): src.index(")", src.index("visible_types = ("))]
        for t in ("embedding", "rerank", "api_tool", "web_search"):
            assert t not in visible_block, f"{t} 不应出现在 visible_types"

    def test_orders_by_type_then_tier(self):
        """排序必须按 model_type → tier → created_at（保证每种能力先露低成本档）。"""
        from internal.service import conductor_service as mod

        src = inspect.getsource(mod._build_model_summary)
        assert "ResourcePoolConfig.model_type.asc()" in src
        assert "ResourcePoolConfig.tier.asc()" in src


class TestSummaryRuntime:
    """运行时验证：生成类模型确实出现在摘要里（需要 DB）。"""

    def test_generation_models_visible(self):
        from internal.service.conductor_service import _build_model_summary

        summary = _build_model_summary()
        if not summary:
            pytest.skip("模型池为空（测试环境无数据）")
        types = {m["model_type"] for m in summary}
        # 只要池里有生成类模型，摘要就必须包含该类型
        from internal.extension.database_extension import db
        from internal.model.resource_pool_entity import ResourcePoolConfig

        for mtype in ("image_generation", "tts"):
            exists = (
                db.session.query(ResourcePoolConfig)
                .filter_by(status="active", model_type=mtype)
                .first()
            )
            if exists:
                assert mtype in types, (
                    f"池里有 {mtype} 模型，但指挥官摘要里看不到——"
                    "会导致无法用 model_id_hint 指定"
                )
