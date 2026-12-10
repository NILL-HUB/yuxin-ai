"""按量分档计价（`resource_config.quantity_tiers`）。

## 需求（2026-12-02 用户反馈）

很多按量资源的官方定价是**分档**的：

| 模型 | 分档 |
|---|---|
| Doubao-Seedream-5.5 | P≤2.61M 像素 0.13 元/张；2.61M<P≤4.63M 0.23；4.63M<P≤8.30M 0.52 |
| 部分音频/视频模型 | 按时长/分辨率分段 |

而 `resource_pool_config` 只有单一 `price_per_call`，只能取某一档：
要么低档亏本、要么高档多收，无法按实际用量精确计费。

## 设计

档位表放 `resource_config.quantity_tiers`（JSONB，引擎此前未使用该字段，
**无需迁移**）：

```json
{
  "quantity_tiers": [
    {"max": 2.61, "price": 0.13, "cost": 0.13, "label": "P≤2.61M"},
    {"max": 4.63, "price": 0.23, "cost": 0.23, "label": "P≤4.63M"},
    {"max": 8.30, "price": 0.52, "cost": 0.52, "label": "P≤8.30M"}
  ]
}
```

匹配规则：按 `max` 升序，取第一个 `meter_value <= max`；超出最高档按最高档
（保守，避免大用量少收）。

`quantity`（乘数）与 `meter_value`（档位判据）分离：
- 出 3 张图、每张 5M 像素 → `quantity=3, meter_value=5.0` → 0.23 × 3
- 音频 2 分钟无分档 → `quantity=2, meter_value` 不传（回退 2）
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from internal.core.billing.pricing_engine import PricingEngine


def _model(tiers=None, price=0.52, cost=0.52, unit="image"):
    return SimpleNamespace(
        id="m1",
        pricing_mode="per_call",
        billing_unit=unit,
        model_type="image_generation",
        price_per_call=Decimal(str(price)),
        cost_per_call=Decimal(str(cost)),
        peak_valley_enabled=False,
        peak_windows=[],
        peak_price_per_call=Decimal("0"),
        peak_cost_per_call=Decimal("0"),
        valley_price_per_call=Decimal("0"),
        valley_cost_per_call=Decimal("0"),
        resource_config={"quantity_tiers": tiers} if tiers else {},
    )


_SEEDREAM_TIERS = [
    {"max": 2.61, "price": 0.13, "cost": 0.13, "label": "P≤2.61M"},
    {"max": 4.63, "price": 0.23, "cost": 0.23, "label": "P≤4.63M"},
    {"max": 8.30, "price": 0.52, "cost": 0.52, "label": "P≤8.30M"},
]


class TestResolveQuantityTiers:
    def test_picks_tier_by_meter_value(self):
        m = _model(_SEEDREAM_TIERS)
        for value, expect_price, expect_label in [
            (1.0, Decimal("0.13"), "P≤2.61M"),
            (2.61, Decimal("0.13"), "P≤2.61M"),
            (2.62, Decimal("0.23"), "P≤4.63M"),
            (4.63, Decimal("0.23"), "P≤4.63M"),
            (5.0, Decimal("0.52"), "P≤8.30M"),
            (8.30, Decimal("0.52"), "P≤8.30M"),
        ]:
            hit = PricingEngine._resolve_quantity_tiers(m, value)
            assert hit is not None, f"{value} 应有档位"
            assert hit["price"] == expect_price, f"{value} 价格应为 {expect_price}"
            assert hit["label"] == expect_label

    def test_over_max_uses_highest_tier(self):
        """超过最高档按最高档（保守，避免大用量少收）。"""
        m = _model(_SEEDREAM_TIERS)
        hit = PricingEngine._resolve_quantity_tiers(m, 99.0)
        assert hit["price"] == Decimal("0.52")

    def test_no_tiers_returns_none(self):
        assert PricingEngine._resolve_quantity_tiers(_model(), 5.0) is None

    def test_malformed_tiers_ignored(self):
        m = _model([{"max": "bad", "price": 1}, {"price": 2}, "not-a-dict"])
        assert PricingEngine._resolve_quantity_tiers(m, 1.0) is None

    def test_cost_defaults_to_price(self):
        m = _model([{"max": 1.0, "price": 0.5}])
        hit = PricingEngine._resolve_quantity_tiers(m, 0.5)
        assert hit["cost"] == Decimal("0.5")

    def test_unsorted_tiers_are_sorted(self):
        m = _model([
            {"max": 8.30, "price": 0.52},
            {"max": 2.61, "price": 0.13},
            {"max": 4.63, "price": 0.23},
        ])
        hit = PricingEngine._resolve_quantity_tiers(m, 3.0)
        assert hit["price"] == Decimal("0.23"), "乱序档位也必须按 max 正确匹配"


class TestPlanUsageWithTiers:
    """`plan_usage` 必须消费档位，且 quantity 与 meter_value 分离生效。"""

    @staticmethod
    def _engine(model):
        eng = PricingEngine(session=object(), configs={"credits_per_yuan": 100})
        eng._load_model = lambda model_id: model  # type: ignore[assignment]
        return eng

    def test_multi_image_uses_tier_price(self):
        """出 3 张图、每张 5M 像素 → 0.52 × 3 × 100 = 156 算力。"""
        eng = self._engine(_model(_SEEDREAM_TIERS))
        plan = eng.plan_usage(
            "m1", input_tokens=0, output_tokens=0, quantity=3, meter_value=5.0
        )
        assert plan.sell_credits == 156
        assert plan.cost_credits == 156
        assert plan.quantity == 3
        assert plan.unit == "image"
        assert plan.price_tier and plan.price_tier.startswith("qty:")

    def test_small_image_cheaper(self):
        """1 张 1M 像素 → 0.13 × 1 × 100 = 13 算力（对比旧的统一 0.52 = 52）。"""
        eng = self._engine(_model(_SEEDREAM_TIERS))
        plan = eng.plan_usage(
            "m1", input_tokens=0, output_tokens=0, quantity=1, meter_value=1.0
        )
        assert plan.sell_credits == 13, "小图应按低档计，不再按最高档多收"

    def test_no_meter_value_falls_back_to_flat(self):
        """模型无档位时，仍按 price_per_call × quantity 计算（向后兼容）。"""
        eng = self._engine(_model())
        plan = eng.plan_usage(
            "m1", input_tokens=0, output_tokens=0, quantity=2, unit="image"
        )
        assert plan.sell_credits == 104, "0.52 × 2 × 100"

    def test_audio_minutes_no_tiers(self):
        """音频按时长（无分档）：quantity=3 分钟 → 1.00 × 3 × 100 = 300。"""
        eng = self._engine(_model(price=1.0, cost=1.0, unit="minute"))
        plan = eng.plan_usage(
            "m1", input_tokens=0, output_tokens=0, quantity=3, unit="minute"
        )
        assert plan.sell_credits == 300
        assert plan.unit == "minute"


class TestChargeResourceMeterValue:
    """`charge_resource` 必须能透传 `meter_value`（工具层按实际用量计费）。"""

    def test_signature_accepts_meter_value(self):
        import inspect

        from internal.service.resource_billing_service import charge_resource

        sig = inspect.signature(charge_resource)
        assert "meter_value" in sig.parameters, (
            "工具/服务调用需要按实际用量（像素/时长）落档，必须能传 meter_value"
        )

    def test_plan_usage_receives_meter_value(self):
        """透传链完整：charge_resource → plan_usage(meter_value=...)。"""
        import inspect

        from internal.service import resource_billing_service as mod

        src = inspect.getsource(mod)
        assert "meter_value=meter_value" in src, (
            "必须把 meter_value 透传给 plan_usage，否则档位永远不生效"
        )
