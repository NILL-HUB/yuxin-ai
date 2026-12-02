"""admin 可配「按量分档」（`quantity_tiers`）。

## 为什么（2026-12-02 用户反馈）

模型官方定价是分档的（Seedream-5.5 按像素三档），但系统只有单一
`price_per_call`。分档表放 `resource_config.quantity_tiers`，必须让管理员
能在模型编辑页配置——否则只能直接改 DB，不合格。
"""
import pytest

from internal.service.admin_model_pool_service import AdminModelPoolService


class TestQuantityTiersValidation:
    """校验宁拒勿错：任一条非法则整批拒绝（避免半套档位算错钱）。"""

    def test_valid_tiers_normalized_and_sorted(self):
        raw = [
            {"max": 8.30, "price": 0.52, "label": "P≤8.30M"},
            {"max": 2.61, "price": 0.13, "label": "P≤2.61M"},
            {"max": 4.63, "price": 0.23, "cost": 0.21, "label": "P≤4.63M"},
        ]
        out = AdminModelPoolService._quantity_tiers(raw)
        tiers = out["quantity_tiers"]
        assert [t["max"] for t in tiers] == [2.61, 4.63, 8.30], "必须按 max 升序"
        assert tiers[1]["cost"] == 0.21, "显式 cost 应保留"
        assert tiers[0]["cost"] == 0.13, "未给 cost 时回退 price"

    def test_empty_returns_empty_dict(self):
        assert AdminModelPoolService._quantity_tiers(None) == {}
        assert AdminModelPoolService._quantity_tiers([]) == {}

    @pytest.mark.parametrize(
        "bad",
        [
            [{"max": "abc", "price": 1}],           # max 非数字
            [{"max": 0, "price": 1}],               # max 必须 > 0
            [{"max": -1, "price": 1}],              # 负档位
            [{"price": 1}],                         # 缺 max
            [{"max": 1, "price": -0.1}],            # 负价格
            ["not-a-dict"],                         # 非 dict
            [{"max": 1, "price": 1}, {"max": "x"}],  # 混入非法项 → 整批拒
        ],
    )
    def test_invalid_returns_empty(self, bad):
        assert AdminModelPoolService._quantity_tiers(bad) == {}, (
            "非法档位必须整批拒绝，不能半套生效"
        )

    def test_label_defaults_when_missing(self):
        out = AdminModelPoolService._quantity_tiers([{"max": 2.5, "price": 0.1}])
        assert out["quantity_tiers"][0]["label"] == "≤2.5"


class TestWiring:
    """请求字段必须真的落到 resource_config，并从列表返回。"""

    def test_schema_has_field(self):
        from internal.schema.admin_model_pool_schema import (
            CreateAdminModelReq,
            UpdateAdminModelReq,
        )

        assert "quantity_tiers" in CreateAdminModelReq()._fields, "创建表单必须可配档位"
        assert "quantity_tiers" in UpdateAdminModelReq()._fields, "编辑表单同样必须可配"

    def test_create_passes_resource_config(self):
        import inspect

        from internal.service import admin_model_pool_service as mod

        src = inspect.getsource(mod)
        assert "resource_config=self._quantity_tiers(" in src

    def test_update_merges_not_overwrites(self):
        """更新时必须与既有 resource_config 合并（不冲掉 api_tool 的 schema/header）。"""
        import inspect

        from internal.service import admin_model_pool_service as mod

        src = inspect.getsource(mod)
        assert "merged = dict(model.resource_config or {})" in src
        assert 'merged.pop("quantity_tiers", None)' in src, (
            "清空档位时要真的删除键，而不是留空列表"
        )

    def test_list_exposes_quantity_tiers(self):
        import inspect

        from internal.service import admin_model_pool_service as mod

        src = inspect.getsource(mod)
        assert '"quantity_tiers": list(' in src
