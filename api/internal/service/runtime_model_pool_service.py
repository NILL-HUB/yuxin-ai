import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from injector import inject

from internal.core.language_model.language_model_manager import LanguageModelManager
from internal.model.resource_pool_entity import ModelKeyConfig, ResourcePoolConfig, ModelTierPolicy
from internal.model.model_provider_entity import ModelProviderConfig
from internal.service.admin_model_pool_service import decrypt_key_value, CONTEXT_LESS_MODEL_TYPES, normalize_provider_base_url
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


# ── 档位词表（单一权威）─────────────────────────────────────────────
# 模型池数字档位：0=免费/极低成本、1=经济、2=标准、3=高性能、4=视觉、5=长上下文。
# 历史字符串档位（cheap/standard/strong/vision/long_context）只作为**迁移期别名**，
# 任何调用方都必须经 canonical_tier_code() 归一化，禁止各自维护第二套映射表。
TIER_CODES: tuple[str, ...] = ("0", "1", "2", "3", "4", "5")
DEFAULT_TIER = "2"
LEGACY_TIER_ALIASES: dict[str, str] = {
    "cheap": "1",
    "standard": "2",
    "strong": "3",
    "premium": "3",
    "vision": "4",
    "long_context": "5",
}


def canonical_tier_code(value: Any) -> str:
    """把任意档位写法（数字/历史字符串/前后空白）归一化为数字档位字符串。"""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    return LEGACY_TIER_ALIASES.get(text, text)


def is_tier_code(value: Any) -> bool:
    """是否模型池合法数字档位（0-5，接受历史别名输入）。"""
    return canonical_tier_code(value) in TIER_CODES


def _numeric_tier(value: Any) -> int | None:
    """数据库里的 tier 值 → 数字档位；**只认字面数字**。

    与 ``is_tier_code`` 的区别：后者接受 ``standard`` 等历史别名（用于**输入**归一化），
    这里判断的是**库中实际存储**的档位值——``standard`` 属于历史 named 档位，
    不能当成 2，否则会去查一个不存在的 tier=2 而漏掉真实数据。
    """
    text = str(value or "").strip()
    return int(text) if text in TIER_CODES else None


@dataclass(frozen=True)
class TierResolution:
    """一次档位解析的结果（含**显式降级证据**）。

    - ``requested_tier``：调用方请求的档位（已归一化）
    - ``effective_tier``：实际可用的档位；空串表示模型池中没有任何可用模型
    - ``degraded``：是否发生了档位切换（requested != effective）
    - ``reason``：降级/失败原因（写日志与告警字段用，不面向终端用户）
    """

    requested_tier: str
    effective_tier: str
    degraded: bool
    reason: str = ""


def _normalize_tag(value: Any) -> str:
    """能力标签 → **规范词**（单一权威：`canonical_capability`，中英互通）。"""
    from internal.core.language_model.language_model_manager import canonical_capability

    return canonical_capability(str(value or ""))


def _normalize_tags(values: Any) -> set[str]:
    """一组能力标签归一化（丢弃空串）。"""
    if isinstance(values, str):
        values = [part for part in values.replace("，", ",").split(",")]
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {tag for tag in (_normalize_tag(item) for item in values) if tag}


def _tag_matches(required: str, tag: str) -> bool:
    """需求标签与模型标签是否匹配（**双方都已过 canonical_capability**）。

    相等即中；否则允许**双向子串**（长度 ≥3 才认，防「推理」误配「推理模型」以外的噪声）——
    规范词表已覆盖绝大多数中英写法，子串只作自由文本的兜底。
    """
    if not required or not tag:
        return False
    if required == tag:
        return True
    if len(required) < 3 or len(tag) < 3:
        return False
    return required in tag or tag in required


@inject
@dataclass
class RuntimeModelPoolService:
    """桥接 admin 模型池配置与运行时 LLM 调用"""

    db: SQLAlchemy
    language_model_manager: Optional[LanguageModelManager] = None

    def _session(self):
        return self.db.session

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    def _key_pool_config(self) -> dict[str, Any]:
        """读取 Key 池熔断配置（表优先、缺省兜底），失败时返回内置默认值。"""
        defaults = {"failure_threshold": 3, "cooldown_seconds": 300}
        try:
            from internal.service.global_control_config_service import (
                GlobalControlConfigService,
            )

            cfg = GlobalControlConfigService(session=self._session()).get_config("model_key_pool")
            if isinstance(cfg, dict) and cfg:
                return {
                    "failure_threshold": int(cfg.get("failure_threshold") or defaults["failure_threshold"]),
                    "cooldown_seconds": int(cfg.get("cooldown_seconds") or defaults["cooldown_seconds"]),
                }
        except Exception:
            logger.warning("读取 model_key_pool 配置失败，使用内置默认值", exc_info=True)
        return defaults

    def get_active_models(self, tier: str | None = None, model_type: str | None = None) -> list[ResourcePoolConfig]:
        query = self._session().query(ResourcePoolConfig).filter(ResourcePoolConfig.status == "active")
        if tier:
            query = query.filter(ResourcePoolConfig.tier == tier)
        if model_type:
            query = query.filter(ResourcePoolConfig.model_type == model_type)
        return query.order_by(
            ResourcePoolConfig.priority.desc(),
            ResourcePoolConfig.created_at.asc(),
        ).all()

    @staticmethod
    def _cost_reference(model: ResourcePoolConfig) -> float:
        """同档成本参考：按 3:1 输入输出均衡权重，成本值取自成本基准（元/1k）。
        返回越小越省；两个成本都未配置时返回很大值（排最后，仍可用但非优先）。"""
        in_cost = float(getattr(model, "input_cost_per_1k_tokens", 0) or 0)
        out_cost = float(getattr(model, "output_cost_per_1k_tokens", 0) or 0)
        if in_cost <= 0 and out_cost <= 0:
            return float("inf")
        return in_cost * 3 + out_cost

    def _get_tier_policy(self, tier: str) -> ModelTierPolicy | None:
        """查询档位策略配置（包含 default_model 和 allowed_models 白名单）。"""
        return self._session().query(ModelTierPolicy).filter(ModelTierPolicy.tier_code == tier).one_or_none()

    def available_tiers(self, model_type: str | None = "chat") -> list[str]:
        """返回模型池中**实际存在 active 模型**的档位（数字档位在前，按数值升序）。

        这是「某个档位到底能不能跑」的唯一判据：档位策略（model_tier_policy）只是
        选模规则，不能证明该档位有可用模型；缺模型时按档位选模只会静默落到别处。
        """
        tiers = {
            str(model.tier or "").strip()
            for model in self.get_active_models(None, model_type)
            if str(model.tier or "").strip()
        }
        numeric = sorted(
            {n for n in (_numeric_tier(tier) for tier in tiers) if n is not None}
        )
        named = sorted(tier for tier in tiers if _numeric_tier(tier) is None)
        return [str(tier) for tier in numeric] + named

    def resolve_dispatch_tier(
        self,
        tier: str | None,
        model_type: str | None = "chat",
    ) -> TierResolution:
        """把请求档位解析为**实际有可用模型**的档位，并显式记录降级。

        规则（单一权威，所有按档位取模的入口都必须走这里）：
        1. 请求档位有 active 模型 → 原样返回；
        2. 缺失 → 取**距离最近**的可用数字档位；距离相同时优先更便宜的（更低档）；
        3. 模型池完全没有该类型模型 → ``effective_tier=""``，由调用方显式降级/报错。

        绝不在缺档时静默返回「成功」：降级必然带 ``degraded=True`` 与原因，
        供日志/路由决策记录「请求档位 ≠ 实际执行档位」的证据。
        """
        requested = canonical_tier_code(tier) or DEFAULT_TIER
        tiers = self.available_tiers(model_type)
        if requested in tiers:
            return TierResolution(requested, requested, False, "")

        if not tiers:
            reason = f"模型池无任何 active {model_type or '*'} 模型"
            logger.warning(
                "档位解析失败：requested_tier=%s，%s（不会静默伪装成功）",
                requested,
                reason,
            )
            return TierResolution(requested, "", True, reason)

        numeric = sorted({n for n in (_numeric_tier(code) for code in tiers) if n is not None})
        if is_tier_code(requested) and numeric:
            requested_int = int(requested)
            effective = str(
                min(numeric, key=lambda n: (abs(n - requested_int), 0 if n < requested_int else 1))
            )
        else:
            effective = tiers[0]

        available_text = ",".join(tiers)
        reason = (
            f"请求档位 tier={requested} 无 active {model_type or '*'} 模型；"
            f"已显式降级到 tier={effective}（可用档位：{available_text}）"
        )
        logger.warning("模型档位显式降级：%s", reason)
        return TierResolution(requested, effective, True, reason)

    def select_model_with_fallback(
        self,
        tier: str = "2",
        model_type: str | None = None,
    ) -> tuple[ResourcePoolConfig | None, list[ResourcePoolConfig]]:
        """按档位选模；请求档位缺模型时走**显式降级**（与 resolve_dispatch_tier 同源）。

        不在此处静默返回 None：否则上游（如 ModelGateway 的档位回填）会把
        「请求档位」当成实际执行档位，造成 routing 日志与真实模型不一致。
        """
        resolution = self.resolve_dispatch_tier(tier, model_type)
        if not resolution.effective_tier:
            return None, []
        effective_tier = resolution.effective_tier
        models = self.get_active_models(effective_tier, model_type)
        if not models:
            return None, []
        # 同 priority 组内按成本参考值升序（省模型优先）；priority 仍为第一键
        models.sort(key=lambda m: (0 - int(m.priority or 0), self._cost_reference(m), m.created_at or self._now()))

        # 读取档位策略配置
        policy = self._get_tier_policy(effective_tier)
        chosen: ResourcePoolConfig | None = None
        if policy is not None:
            # 应用 allowed_models 白名单过滤（如果配置了非空白名单）
            allowed = policy.allowed_models or []
            if allowed:
                # allowed_models 存储的是模型 ID 列表
                allowed_set = {str(item) for item in allowed}
                filtered = [m for m in models if str(m.id) in allowed_set]
                if filtered:
                    models = filtered

            # 优先使用 default_model（如果在白名单内且 active）
            default_model_id = (policy.default_model or "").strip()
            if default_model_id:
                chosen = next((m for m in models if str(m.id) == default_model_id), None)

        if chosen is None:
            # 无策略 / 无 default_model / default_model 不在候选中：取排序后第一个
            chosen = models[0]

        # 每条路径都记录「为什么选它」与成本排序是否生效（运营核对同档位价差用）
        self._log_selection(effective_tier, chosen, models)
        return chosen, [m for m in models if str(m.id) != str(chosen.id)]

    def _log_selection(self, tier: str, chosen: ResourcePoolConfig, candidates: list[ResourcePoolConfig]) -> None:
        """记录「为什么选它」与「成本排序是否真的生效」，便于运营核对同档位价格差。

        排序链（2026-10-19 明确，也是回给运营的口径）：
        档位 → allowed_models 白名单 → default_model → **priority 降序 → 成本参考升序 → 创建时间**。
        成本参考 = input_cost×3 + output_cost（元/1k，成本口径，不是售价）。
        **成本只在同 priority 内参与比较**；若候选的成本列全为 0，成本排序等同失效——
        此时打 warning，提示去后台补齐成本价。
        """
        costs = [self._cost_reference(m) for m in candidates]
        priced = [c for c in costs if c != float("inf")]
        logger.info(
            "模型池选择 tier=%s → %s/%s（priority=%s，成本参考=%.6g，候选=%d）",
            tier,
            chosen.provider,
            chosen.model_name,
            chosen.priority,
            self._cost_reference(chosen),
            len(candidates),
        )
        if not priced:
            logger.warning(
                "模型池 tier=%s 的所有候选（%d 个）都未配置成本价（input/output_cost_per_1k_tokens），"
                "同档位内的成本排序**未生效**，实际按 priority/创建时间选择；"
                "如需按价格选模型，请在 /admin/models 补齐成本列",
                tier,
                len(candidates),
            )

    def select_model_by_capabilities(
        self,
        required: list[str] | tuple[str, ...] | None,
        *,
        model_type: str = "chat",
        tier: str | None = None,
    ) -> tuple[ResourcePoolConfig | None, list[ResourcePoolConfig], str]:
        """按**能力标签**从模型池挑模型（admin 配置驱动，代码不写死"谁擅长什么"）。

        与 `select_model_with_fallback` 的分工：后者回答「这个档位用哪个模型」（成本/优先级驱动），
        本方法回答「这个任务需要什么能力、池里谁具备」（能力驱动）——用于指挥官给子任务
        派模型（例：写代码的任务 → 挑标了「编程/Coding」的模型）。

        匹配规则（标签全部来自 `/admin/models` 的能力标签，代码不做任何模型白名单）：
        1. 归一化后比较（小写、去空格/下划线/连字符），并**双向子串**匹配——
           需求写「编程」能命中标签「编程能力超强」，写「coding」能命中「Vibe Coding」；
        2. 命中数优先；同命中数按 priority 降序 → 成本参考升序（与档位选择同口径）；
        3. **一位都没命中就返回 (None, [], 原因)**：不许把「没有这个能力」静默降级成
           「随便给一个模型」——由调用方决定是回退档位还是如实上报（可观测性优先）。

        Returns:
            (选中的模型, 其余候选, 选择说明)。说明串用于日志与排障，不面向用户。
        """
        wanted = _normalize_tags(required or [])
        if not wanted:
            return None, [], "required_capabilities 为空，未做能力匹配"
        models = self.get_active_models(tier, model_type)
        if not models:
            return None, [], f"模型池无可用模型（tier={tier or '*'} type={model_type}）"

        scored: list[tuple[int, ResourcePoolConfig]] = []
        for model in models:
            tags = _normalize_tags(getattr(model, "capabilities", None) or [])
            hits = sum(1 for req in wanted if any(_tag_matches(req, tag) for tag in tags))
            if hits:
                scored.append((hits, model))
        if not scored:
            return None, [], (
                f"模型池中无模型具备所需能力 {sorted(wanted)}"
                f"（候选 {len(models)} 个；可在 /admin/models 给模型补齐能力标签）"
            )
        scored.sort(
            key=lambda item: (
                -item[0],
                -int(item[1].priority or 0),
                self._cost_reference(item[1]),
                item[1].created_at or self._now(),
            )
        )
        best = scored[0][1]
        rest = [model for _, model in scored[1:]] + [
            model for model in models if model not in [m for _, m in scored]
        ]
        matched = [
            tag for tag in (getattr(best, "capabilities", None) or [])
            if any(_tag_matches(req, _normalize_tag(tag)) for req in wanted)
        ]
        return best, rest, (
            f"按能力 {sorted(wanted)} 命中 {scored[0][0]} 项（标签 {matched}），"
            f"从 {len(models)} 个候选中选中 {best.provider}/{best.model_name}"
            f"（priority={best.priority}，成本参考={self._cost_reference(best):.6g}）"
        )

    def get_model(self, model_id: Any) -> ResourcePoolConfig | None:
        """按 id 取模型池记录（不存在返回 None）。"""
        text = str(model_id or "").strip()
        if not text:
            return None
        try:
            return self._session().query(ResourcePoolConfig).filter(ResourcePoolConfig.id == text).one_or_none()
        except Exception:
            logger.warning("按 id 读取模型失败 id=%s", text, exc_info=True)
            return None

    def get_keys_for_model(self, model_id: Any) -> list[ModelKeyConfig]:
        session = self._session()
        model = session.query(ResourcePoolConfig).filter(ResourcePoolConfig.id == model_id).one_or_none()
        if model is None:
            return []
        self._recover_cooled_down_keys(session, provider=model.provider)
        now = self._now()
        model_id_text = str(model.id)
        query = session.query(ModelKeyConfig).filter(
            ModelKeyConfig.status == "active",
            (ModelKeyConfig.effective_at.is_(None)) | (ModelKeyConfig.effective_at <= now),
            (ModelKeyConfig.expires_at.is_(None)) | (ModelKeyConfig.expires_at > now),
            (ModelKeyConfig.used_credits < ModelKeyConfig.tenant_quota) | (ModelKeyConfig.tenant_quota <= 0),
        )
        query = query.filter(
            ((ModelKeyConfig.model_id.is_(None)) & (ModelKeyConfig.provider == model.provider))
            | (ModelKeyConfig.model_id == model_id_text)
        )
        return query.order_by(
            ModelKeyConfig.used_credits.asc(),
            ModelKeyConfig.created_at.asc(),
        ).all()

    def select_key(self, model_id: Any) -> ModelKeyConfig | None:
        keys = self.get_keys_for_model(model_id)
        return keys[0] if keys else None

    def record_key_success(self, key_id: Any, credits_used: float = 0.0) -> None:
        session = self._session()
        key = session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key_id).one_or_none()
        if key is None:
            return
        key.used_credits = Decimal(str(key.used_credits or 0)) + Decimal(str(credits_used or 0))
        key.last_used_at = self._now()
        tenant_quota = Decimal(str(key.tenant_quota or 0))
        if tenant_quota > 0 and Decimal(str(key.used_credits)) >= tenant_quota:
            key.status = "disabled"
        key.updated_at = self._now()
        session.commit()

    def record_key_failure(self, key_id: Any, *, immediate: bool = False) -> bool:
        """记录 Key 失败；``immediate=True`` 用于鉴权/Key 失效类错误。

        鉴权失败（401/403、invalid_api_key、model_not_found）不会因为「再试一次」
        而恢复；若仍按 failure_threshold 累计，坏 Key 会继续被 ``select_key`` 选中
        （它 used_credits 最低），表现为「Key 池看似存在却永远只用一个坏 Key」。
        因此这类错误立即熔断，冷却期后再由 ``_recover_cooled_down_keys`` 复活。
        """
        session = self._session()
        key = session.query(ModelKeyConfig).filter(ModelKeyConfig.id == key_id).one_or_none()
        if key is None:
            return False
        key.failure_count = int(key.failure_count or 0) + 1
        circuit_opened = False
        threshold = self._key_pool_config()["failure_threshold"]
        if immediate or key.failure_count >= threshold:
            key.status = "circuit_open"
            key.circuit_opened_at = self._now()
            circuit_opened = True
        key.updated_at = self._now()
        session.commit()
        return circuit_opened

    def _recover_cooled_down_keys(self, session: Any, *, provider: str) -> None:
        """把冷却期已到的 circuit_open Key 复位为 active（失败计数清零）。

        - 只扫描**本 provider** 的熔断 Key：与 get_keys_for_model 的选键范围一致，
          避免「查 A 模型却复活 B 供应商的 Key」。
        - `circuit_opened_at is None` 视为**不可恢复**：只有带时间戳、且冷却已过的
          Key 才复活。这样既不会在部署时把历史 `circuit_open` 行（无时间戳）静默
          全量复活，也不会让 admin 手动拉闸（set_key_status 不写时间戳）被自动撤销。
        """
        candidates = (
            session.query(ModelKeyConfig)
            .filter(
                ModelKeyConfig.status == "circuit_open",
                ModelKeyConfig.provider == provider,
            )
            .all()
        )
        if not candidates:
            return
        cooldown = self._key_pool_config()["cooldown_seconds"]
        if cooldown < 0:
            return
        deadline = self._now() - timedelta(seconds=cooldown)
        recovered: list[ModelKeyConfig] = []
        for key in candidates:
            opened_at = key.circuit_opened_at
            if opened_at is None or opened_at > deadline:
                continue
            key.status = "active"
            key.failure_count = 0
            key.circuit_opened_at = None
            key.updated_at = self._now()
            recovered.append(key)
        if not recovered:
            return
        session.commit()
        logger.info(
            "Key 池冷却恢复 %d 个 Key provider=%s", len(recovered), provider
        )

    def build_llm_config(self, model: ResourcePoolConfig, key: ModelKeyConfig) -> dict[str, Any]:
        api_key = decrypt_key_value(key.key_value_encrypted)
        parameters: dict[str, Any] = {}
        # 注入输出长度上限：按模型池配置的 max_output_tokens 限制单次生成长度，
        # 避免"只写总上限导致上下文爆掉"——输出侧独立受控
        if model.model_type not in CONTEXT_LESS_MODEL_TYPES and (model.max_output_tokens or 0) > 0:
            parameters["max_tokens"] = int(model.max_output_tokens)
        config: dict[str, Any] = {
            "provider": model.provider,
            "model": model.model_name,
            "parameters": parameters,
            "api_key": api_key,
            "key_id": str(key.id),
            "model_id": str(model.id),
        }
        # 获取 Provider 的 base_url：优先用 LanguageModelManager 缓存，降级直接查库
        base_url = ""
        try:
            if self.language_model_manager is not None:
                provider_entity = self.language_model_manager.get_or_load_provider(model.provider)
                base_url = provider_entity.default_base_url or ""
        except Exception:
            pass
        if not base_url:
            try:
                provider_config = self._session().query(ModelProviderConfig).filter_by(name=model.provider).first()
                if provider_config and provider_config.default_base_url:
                    base_url = normalize_provider_base_url(
                        provider_config.default_base_url,
                        is_full_url=bool(getattr(provider_config, "is_full_url", False)),
                    )
            except Exception:
                pass
        if base_url:
            config["base_url"] = base_url
        return config
