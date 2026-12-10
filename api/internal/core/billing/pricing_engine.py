"""定价引擎：系统内唯一计价入口。

两种计价模式（同一入口，按模型 `pricing_mode` 选择）：
1. **按 token**（chat / embedding / rerank 等）：售价/成本列口径为 人民币元/1k token，
   扣费算力 = Σ tokens × 售价(元/1k) ÷ 1000 × credits_per_yuan（向上取整）；
2. **按次**（image_generation / video_generation / tts / asr / ocr / web_search 等）：
   `pricing_mode='per_call'` 时生效，
   扣费算力 = price_per_call(元/次) × quantity × credits_per_yuan，忽略 token 价格列；
   billing_basis='per_call'。开启谷峰时按峰/谷 `*_price_per_call` 取价，缺省回退常规价。

模型未配置售价时回退全局汇率（credits_per_1k_tokens）作为兜底。
"""
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from internal.extension.database_extension import db
from internal.model.billing import BillingConfig
from internal.model.resource_pool_entity import ResourcePoolConfig

logger = logging.getLogger(__name__)


@dataclass
class BillingPlan:
    sell_credits: int
    cost_credits: int
    margin_credits: int
    billing_basis: str
    input_tokens: int = 0
    output_tokens: int = 0
    # 以下 *_per_1k 均为 人民币元/1k 口径（售价与成本同单位）
    sell_input_per_1k: float = 0.0
    sell_output_per_1k: float = 0.0
    cost_input_per_1k: float = 0.0
    cost_output_per_1k: float = 0.0
    cached_input_tokens: int = 0
    price_tier: str | None = None   # "peak" / "valley" / None
    sell_cached_input_per_1k: float = 0.0
    cost_cached_input_per_1k: float = 0.0
    # 按次计价计量（billing_basis='per_call' 时非零）：quantity>0 且 unit 为 call/image/video/...
    quantity: int = 0
    unit: str = ""


# 按次形态模型的计量单位（用量事件 unit 列口径标注；未列出的按次模型回落 'call'）
_PER_CALL_UNITS = {
    "image_generation": "image",
    "video_generation": "video",
    "tts": "tts",
    "asr": "asr",
    "ocr": "ocr",
    "web_search": "call",
}


def _per_call_unit(model_type: str | None) -> str:
    return _PER_CALL_UNITS.get(str(model_type or ""), "call")


def _in_days(spec: str, weekday: str) -> bool:
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                if int(a) <= int(weekday) <= int(b):
                    return True
            except ValueError:
                continue
        elif part == weekday:
            return True
    return False


class PricingEngine:
    DEFAULT_CREDITS_PER_1K = 1
    DEFAULT_CREDITS_PER_YUAN = 100

    def __init__(self, session=None, configs: dict[str, float] | None = None):
        # 生产环境无 session 传入时惰性绑定真实会话（同 CreditService 约定），
        # 否则模型明细查询取不到，会退化为全局汇率兜底，导致"按模型单价扣费"失效。
        self.session = session
        self._configs = configs or {}

    def _resolve_session(self):
        if self.session is None:
            self.session = db.session
        return self.session

    @staticmethod
    def _resolve_quantity_tiers(model, meter_value: float) -> dict | None:
        """按「计量值」匹配用量档位（图片按像素、音频按时长等）。

        ## 为什么需要（2026-12-02）

        很多按量资源的官方定价是**分档**的，例如：
        - Doubao-Seedream-5.5：P≤2.61M 像素 0.13 元/张；2.61M<P≤4.63M 0.23；
          4.63M<P≤8.30M 0.52
        - 音频按时长、视频按分辨率/时长等也有类似分段

        而 `resource_pool_config` 只有单一 `price_per_call`。此前只能取某一档
        （要么低档亏本、要么高档多收），无法按实际用量精确计费。

        ## 存放位置

        档位表放在 `resource_config.quantity_tiers`（JSONB，引擎此前未使用该字段）：

        ```json
        {
          "quantity_tiers": [
            {"max": 2.61, "price": 0.13, "cost": 0.13, "label": "P≤2.61M"},
            {"max": 4.63, "price": 0.23, "cost": 0.23, "label": "P≤4.63M"},
            {"max": 8.30, "price": 0.52, "cost": 0.52, "label": "P≤8.30M"}
          ],
          "quantity_basis": "megapixel"   // 说明 meter_value 的口径（仅注释用途）
        }
        ```

        语义：档位按 `max` 升序匹配，取第一个 `meter_value <= max` 的档；
        都不命中时用最后一档（超上限按最高档，保守不亏）。`price`/`cost` 为
        **每计量单位**的元价，与 `price_per_call` 同口径。

        Args:
            model: 模型资源行（读 `resource_config`）
            meter_value: 实际计量值（像素百万数 / 秒 / 张等，由调用方换算）

        Returns:
            ``{"price": Decimal, "cost": Decimal, "label": str}``，无档位时返回 None
        """
        try:
            cfg = getattr(model, "resource_config", None) or {}
            if not isinstance(cfg, dict):
                return None
            tiers = cfg.get("quantity_tiers")
            if not isinstance(tiers, list) or not tiers:
                return None
            parsed: list[tuple[float, Decimal, Decimal, str]] = []
            for item in tiers:
                if not isinstance(item, dict):
                    continue
                try:
                    upper = float(item.get("max"))
                except (TypeError, ValueError):
                    continue
                price = Decimal(str(item.get("price", 0) or 0))
                cost = Decimal(str(item.get("cost", price) or price))
                label = str(item.get("label") or f"≤{upper:g}")
                parsed.append((upper, price, cost, label))
            if not parsed:
                return None
            parsed.sort(key=lambda x: x[0])
            value = float(meter_value or 0)
            for upper, price, cost, label in parsed:
                if value <= upper:
                    return {"price": price, "cost": cost, "label": label}
            # 超过最高档：按最高档计（保守，避免大用量少收）
            upper, price, cost, label = parsed[-1]
            return {"price": price, "cost": cost, "label": label}
        except Exception:
            return None

    @staticmethod
    def _resolve_price_tier(moment, windows, tz_name: str, enabled: bool) -> str | None:
        """moment(UTC) 按 tz_name 折算后判断是否落在任一高峰窗口；未启用或空窗口返回 None。"""
        if not enabled or not windows:
            return None
        try:
            if moment is None:
                moment = datetime.now(UTC)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            local = moment.astimezone(ZoneInfo(tz_name or "Asia/Shanghai"))
            hhmm = f"{local.hour:02d}:{local.minute:02d}"
            weekday = str(local.weekday())  # 0=周一
        except Exception:
            return None
        for win in windows:
            if not isinstance(win, dict):
                continue
            days = str(win.get("days", "") or "")
            start = str(win.get("start", "") or "")
            end = str(win.get("end", "") or "")
            if not (days and start and end):
                continue
            if not _in_days(days, weekday):
                continue
            if start <= end:
                if start <= hhmm <= end:
                    return "peak"
            else:  # 跨午夜窗口（原子化为两段更稳妥，此处兜底支持）
                if hhmm >= start or hhmm <= end:
                    return "peak"
        return "valley"

    @staticmethod
    def plan_fixed_credits(
        *,
        sell_credits: int,
        quantity: int = 1,
        unit: str = "call",
        cost_credits: int = 0,
    ) -> BillingPlan:
        """固定算力计价（分身按次等无法挂在模型池上的资源）。

        仅作为「计价计划」构造器，扣费仍统一走 `charge_resource`；
        调用方必须在资源层保证价格区间与成本底线，不在业务代码里直接扣账。
        """
        sell = max(int(sell_credits or 0), 0)
        cost = max(int(cost_credits or 0), 0)
        return BillingPlan(
            sell_credits=sell,
            cost_credits=cost,
            margin_credits=max(sell - cost, 0),
            billing_basis="per_call",
            quantity=max(int(quantity or 1), 1),
            unit=str(unit or "call"),
        )

    def plan_usage(self, model_id: str, *, input_tokens: int, output_tokens: int,
                   cached_input_tokens: int = 0, moment=None, quantity: int = 1,
                   unit: str = "", meter_value: float | None = None) -> BillingPlan:
        """计算一次调用的账单计划。

        Args:
            quantity: 计量数量（图片张数 / 音频分钟数 / 秒数等，按 ``unit`` 口径）
            unit: 计量单位；空时回退资源行 ``billing_unit``，再回退 ``model_type`` 推导
            meter_value: **档位匹配用的计量值**（2026-12-02 新增）。
                与 ``quantity`` 的区别：``quantity`` 决定「乘数」（数量），
                ``meter_value`` 决定「落在哪一档」（如单张图的百万像素数）。
                未传时回退 ``quantity``（纯按时长/张数分档的场景直接复用）。
                仅 ``resource_config.quantity_tiers`` 存在时生效。
        """
        input_tokens = max(int(input_tokens or 0), 0)
        output_tokens = max(int(output_tokens or 0), 0)
        cached_input_tokens = max(int(cached_input_tokens or 0), 0)
        model = self._load_model(model_id)
        credits_per_1k = self._config("credits_per_1k_tokens", self.DEFAULT_CREDITS_PER_1K)
        credits_per_yuan = self._config("credits_per_yuan", self.DEFAULT_CREDITS_PER_YUAN)

        # 峰谷档位对 token / 单次两种形态都生效：先统一解析当前档位。
        enabled_pv = bool(getattr(model, "peak_valley_enabled", False))
        windows = getattr(model, "peak_windows", None) or []
        if enabled_pv and windows:
            tz_name = self._config_text("peak_valley_timezone", "Asia/Shanghai")
        else:
            tz_name = "Asia/Shanghai"
        tier = self._resolve_price_tier(moment, windows, tz_name, enabled_pv)

        # 按次计价分支：仅由显式 pricing_mode=per_call 决定。
        # 单次同样支持峰/谷档，未配置档位价时回退常规价。
        # 全程用 Decimal 计算再取整：浮点会引入误差导致 ceil 多进位
        # （如 0.1×3×100 浮点得 30.000000000000004 → ceil 成 31）。
        pricing_mode = str(getattr(model, "pricing_mode", "") or "").strip().lower()
        is_per_call = pricing_mode == "per_call"
        if model is not None and is_per_call:
            def _call_col(kind: str) -> Decimal:
                flat = Decimal(str(getattr(model, f"{kind}_per_call", 0) or 0))
                if enabled_pv and tier == "peak":
                    return (
                        Decimal(str(getattr(model, f"peak_{kind}_per_call", 0) or 0))
                        or flat
                    )
                if enabled_pv and tier == "valley":
                    return (
                        Decimal(str(getattr(model, f"valley_{kind}_per_call", 0) or 0))
                        or flat
                    )
                return flat

            price_dec = _call_col("price")
            cost_dec = _call_col("cost")
            # 用量档位（2026-12-02）：存在 quantity_tiers 时按其覆盖单档价格。
            # 例：Seedream-5.5 按单张像素分三档（0.13 / 0.23 / 0.52 元/张），
            # 此前只能填一个价——低档亏本或高档多收，无法精确计费。
            tier_hit = None
            if meter_value is not None or quantity:
                tier_hit = self._resolve_quantity_tiers(
                    model, meter_value if meter_value is not None else float(quantity or 1)
                )
            if tier_hit is not None:
                price_dec = tier_hit["price"]
                cost_dec = tier_hit["cost"]
            if price_dec > 0 or cost_dec > 0:
                qty = max(int(quantity or 1), 1)
                cpy = Decimal(str(credits_per_yuan))
                sell_call = int(
                    (price_dec * qty * cpy).to_integral_value(rounding=ROUND_CEILING)
                )
                cost_call = int(
                    (cost_dec * qty * cpy).to_integral_value(rounding=ROUND_CEILING)
                )
                # 计量单位优先级：调用方显式传入 > 资源行 billing_unit > model_type 推导。
                # 数字人按秒计费时资源行 billing_unit='second'，价格列口径为「元/秒」。
                effective_unit = (
                    str(unit or "").strip()
                    or str(getattr(model, "billing_unit", "") or "").strip()
                    or _per_call_unit(getattr(model, "model_type", None))
                )
                plan = BillingPlan(
                    sell_credits=max(sell_call, 0),
                    cost_credits=max(cost_call, 0),
                    margin_credits=sell_call - cost_call,
                    billing_basis="per_call",
                    quantity=qty,
                    unit=effective_unit,
                    # price_tier 记「档位标签」：峰谷档优先，其次用量档位（如 P≤2.61M）
                    price_tier=tier or (f"qty:{tier_hit['label']}" if tier_hit else None),
                )
                logger.info(
                    "pricing_engine per_call model_id=%s quantity=%d unit=%s tier=%s "
                    "sell_credits=%d cost_credits=%d",
                    model_id or "", qty, plan.unit, tier,
                    plan.sell_credits, plan.cost_credits,
                )
                return plan

        enabled_cache = bool(getattr(model, "cache_pricing_enabled", False))
        if not enabled_cache:
            cached_input_tokens = 0
        input_tokens = max(input_tokens - cached_input_tokens, 0)  # 剩余为未命中

        fallback = BillingPlan(
            sell_credits=0, cost_credits=0, margin_credits=0, billing_basis="global_rate",
            input_tokens=input_tokens, output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens, price_tier=tier,
        )

        if model is None:
            fallback.sell_credits = self._ceil_credits(input_tokens + output_tokens, credits_per_1k)
            logger.warning(
                "pricing_engine fallback_to_global_rate model_id=%s reason=%s billing_basis=%s "
                "price_tier=%s input_tokens=%d output_tokens=%d cached_input_tokens=%d",
                model_id or "", "model_not_found", fallback.billing_basis,
                tier, input_tokens, output_tokens, cached_input_tokens,
            )
            return fallback

        def _col_for_tier(name_peak, name_valley, name_flat):
            flat = self._decimal_float(getattr(model, name_flat, 0) or 0)
            if enabled_pv and tier == "peak":
                return self._decimal_float(getattr(model, name_peak, 0) or 0) or flat
            if enabled_pv and tier == "valley":
                return self._decimal_float(getattr(model, name_valley, 0) or 0) or flat
            return flat

        # 售价列口径 = 人民币元/1k（与成本列一致）；扣费算力 = 元 × credits_per_yuan
        sell_in = _col_for_tier("peak_input_price_per_1k_tokens", "valley_input_price_per_1k_tokens", "input_price_per_1k_tokens")
        sell_out = _col_for_tier("peak_output_price_per_1k_tokens", "valley_output_price_per_1k_tokens", "output_price_per_1k_tokens")
        sell_cached = _col_for_tier("peak_input_cached_price_per_1k_tokens", "valley_input_cached_price_per_1k_tokens", "input_cached_price_per_1k_tokens")
        base_price = self._decimal_float(getattr(model, "price_per_1k_tokens", 0) or 0)
        if not sell_in:
            sell_in = base_price
        if not sell_out:
            sell_out = base_price
        if enabled_cache and sell_cached <= 0:
            sell_cached = sell_in

        if sell_in <= 0 and sell_out <= 0:
            # 无任何售价配置 → 全局汇率兜底
            fallback.sell_credits = self._ceil_credits(input_tokens + cached_input_tokens + output_tokens, credits_per_1k)
            logger.warning(
                "pricing_engine fallback_to_global_rate model_id=%s reason=%s billing_basis=%s "
                "price_tier=%s input_tokens=%d output_tokens=%d cached_input_tokens=%d",
                model_id or "", "no_model_price", fallback.billing_basis,
                tier, input_tokens, output_tokens, cached_input_tokens,
            )
            return fallback

        # 售价金额(元) = Σ tokens × 元/1k ÷ 1000；扣费算力 = ceil(金额 × credits_per_yuan)
        # ceil 放在汇率折算之后一次性执行（与成本侧 cost=ceil(cost_rmb×cpy) 对称），
        # 避免逐维向上取整导致毛利系统性虚增。
        sell_rmb = (input_tokens * sell_in + cached_input_tokens * sell_cached + output_tokens * sell_out) / 1000
        sell = math.ceil(sell_rmb * credits_per_yuan)

        cost_in = _col_for_tier("peak_input_cost_per_1k_tokens", "valley_input_cost_per_1k_tokens", "input_cost_per_1k_tokens")
        cost_out = _col_for_tier("peak_output_cost_per_1k_tokens", "valley_output_cost_per_1k_tokens", "output_cost_per_1k_tokens")
        cost_cached = _col_for_tier("peak_input_cached_cost_per_1k_tokens", "valley_input_cached_cost_per_1k_tokens", "input_cached_cost_per_1k_tokens")
        if enabled_cache and cost_cached <= 0:
            cost_cached = cost_in
        cost_rmb = (input_tokens * cost_in + cached_input_tokens * cost_cached + output_tokens * cost_out) / 1000
        cost = math.ceil(cost_rmb * credits_per_yuan)

        return BillingPlan(
            sell_credits=max(sell, 0),
            cost_credits=max(cost, 0),
            margin_credits=sell - cost,
            billing_basis="model_price" if not (enabled_pv or enabled_cache) else "model_price_tier",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            price_tier=tier,
            sell_input_per_1k=sell_in,
            sell_output_per_1k=sell_out,
            sell_cached_input_per_1k=sell_cached,
            cost_input_per_1k=cost_in,
            cost_output_per_1k=cost_out,
            cost_cached_input_per_1k=cost_cached,
        )

    @staticmethod
    def _ceil_credits(total_tokens: int, credits_per_1k: float) -> int:
        if total_tokens <= 0:
            return 0
        return math.ceil(total_tokens * credits_per_1k / 1000)

    def _config(self, code: str, default: float) -> float:
        if code in self._configs:
            return float(self._configs[code] or default)
        try:
            session = self._resolve_session()
        except Exception:
            logger.warning("pricing_engine config_session_unavailable code=%s", code, exc_info=True)
            return default
        row = self._query_within_savepoint(
            session,
            lambda: session.query(BillingConfig).filter(BillingConfig.code == code).one_or_none(),
            kind="billing_config",
            key=code,
        )
        if row is not None and row.value_numeric:
            return float(row.value_numeric)
        return default

    def _config_text(self, code: str, default: str) -> str:
        if code in self._configs:
            value = self._configs[code]
            return str(value) if value else default
        try:
            session = self._resolve_session()
        except Exception:
            logger.warning("pricing_engine config_session_unavailable code=%s", code, exc_info=True)
            return default
        row = self._query_within_savepoint(
            session,
            lambda: session.query(BillingConfig).filter(BillingConfig.code == code).one_or_none(),
            kind="billing_config",
            key=code,
        )
        if row is not None:
            try:
                text = row.value_text
            except Exception:
                logger.warning("pricing_engine config_row_read_failed code=%s field=value_text", code, exc_info=True)
                text = None
            if text:
                return str(text)
            try:
                numeric = row.value_numeric
            except Exception:
                logger.warning("pricing_engine config_row_read_failed code=%s field=value_numeric", code, exc_info=True)
                numeric = None
            if numeric:
                return str(numeric)
        return default

    def _load_model(self, model_id: str):
        if not model_id:
            return None
        try:
            session = self._resolve_session()
        except Exception:
            logger.warning("pricing_engine model_session_unavailable model_id=%s", model_id, exc_info=True)
            return None
        # ResourcePoolConfig.id 为 UUID 主键；非 UUID 的 model_id（如模型名 deepseek-v4-flash）
        # 直接按 model_name 匹配，避免 Postgres 对 UUID 列做类型转换报错中止当前事务。
        # 注意：按 id 匹配时必须绑定 UUID 对象（SQLite 的 UUID 绑定器要求 .hex 方法），
        # 不能预转成字符串，否则在测试/小存储后端会绑定失败。
        try:
            pool_id = uuid.UUID(str(model_id))
        except (TypeError, ValueError, AttributeError):
            return self._query_model(session, ResourcePoolConfig.model_name == str(model_id), model_id=model_id)
        return self._query_model(session, ResourcePoolConfig.id == pool_id, model_id=model_id)

    @staticmethod
    def _query_within_savepoint(session, query_fn, *, kind: str, key: str):
        """在 SAVEPOINT 内执行一次计价查询。

        任何语句错误只回滚 savepoint，绝不毒化外层事务——否则后续扣费/对账
        会因 InFailedSqlTransaction 全部静默失败。每次失败都记 WARN（含 kind/
        key/异常摘要），让兜底可观测。savepoint 建立本身失败（如外层事务已
        failed 时 begin_nested 抛 PendingRollbackError）同样兜底返回 None，
        不让 plan_usage 直接抛异常崩掉。测试用假 session 无 begin_nested 时
        退回直接查询（异常同样被记录并吞为 None）。
        """
        try:
            nested_cm = session.begin_nested()
        except AttributeError:
            try:
                return query_fn()
            except Exception as exc:
                logger.warning(
                    "pricing_engine query_failed kind=%s key=%s error_type=%s",
                    kind, key, type(exc).__name__,
                    exc_info=True,
                )
                return None
        except Exception as exc:
            logger.warning(
                "pricing_engine savepoint_begin_failed kind=%s key=%s error_type=%s",
                kind, key, type(exc).__name__,
                exc_info=True,
            )
            try:
                return query_fn()
            except Exception as inner_exc:
                logger.warning(
                    "pricing_engine query_failed kind=%s key=%s error_type=%s",
                    kind, key, type(inner_exc).__name__,
                    exc_info=True,
                )
                return None
        try:
            with nested_cm:
                return query_fn()
        except Exception as exc:
            logger.warning(
                "pricing_engine query_failed kind=%s key=%s error_type=%s",
                kind, key, type(exc).__name__,
                exc_info=True,
            )
            return None

    @staticmethod
    def _query_model(session, condition, *, model_id: str | None = None):
        """在 SAVEPOINT 内执行模型查询；失败记 WARN 并返回 None（调用方走全局汇率兜底）。"""
        return PricingEngine._query_within_savepoint(
            session,
            lambda: session.query(ResourcePoolConfig).filter(condition).one_or_none(),
            kind="model",
            key=model_id or str(condition),
        )

    @staticmethod
    def _decimal_float(value: Any) -> float:
        try:
            return float(Decimal(str(value)))
        except (TypeError, ValueError, ArithmeticError):
            return 0.0