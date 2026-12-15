"""分身运行时：预览、按次调用、创作者记忆注入、计费与质量。

单一入口：所有分身调用（市场对话、未来的小钰路由）都必须走 `invoke`，
避免出现第二套「直接调 A2A 不计费」的旁路。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time
from typing import Any
from uuid import UUID, uuid4

from injector import inject

from internal.entity.conversation_entity import InvokeFrom
from internal.exception import ForbiddenException, NotFoundException, ValidateErrorException
from internal.model import Account, App, PersonaCall, PersonaListing
from internal.service.app_config_service import AppConfigService
from internal.service.app_runtime_service import AppRuntimeService
from internal.service.base_service import BaseService
from internal.service.language_model_service import LanguageModelService
from internal.service.persona_service import PersonaService
from pkg.sqlalchemy import SQLAlchemy

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


@inject
@dataclass
class PersonaRuntimeService(BaseService):
    db: SQLAlchemy
    persona_service: PersonaService
    app_config_service: AppConfigService
    app_runtime_service: AppRuntimeService
    language_model_service: LanguageModelService

    # ------------------------------------------------------------------
    # 预览（创作者本人，免费，使用草稿配置）
    # ------------------------------------------------------------------
    def preview(self, listing_id: UUID | str, account: Account, query: str) -> dict[str, Any]:
        listing = self.persona_service._get_listing(listing_id)
        self.persona_service._ensure_owner(listing, account)
        text = str(query or "").strip()
        if not text:
            raise ValidateErrorException("请输入要测试的问题")
        creator = self.persona_service._get_creator(listing)
        draft_config = self.app_config_service.get_draft_app_config(
            listing.app, persist_changes=False
        )
        answer, status = self._run_agent(
            app=listing.app,
            app_config=draft_config,
            creator=creator,
            caller=account,
            query=text,
            persona_listing_id=str(listing.id),
        )
        return {
            "answer": answer,
            "status": status,
            "listing_id": str(listing.id),
            "version": 0,
            "credits_charged": 0,
        }

    # ------------------------------------------------------------------
    # 正式调用（任何登录用户，按次计费）
    # ------------------------------------------------------------------
    def invoke(self, listing_id: UUID | str, caller: Account, query: str) -> dict[str, Any]:
        listing = self.persona_service._get_listing(listing_id)
        if listing.status != "published":
            raise NotFoundException("分身不存在或未发布")
        text = str(query or "").strip()
        if not text:
            raise ValidateErrorException("请输入内容")

        creator = self.persona_service._get_creator(listing)
        version = self.persona_service._published_version(listing)
        price = int(listing.price_credits or 0)
        is_creator = str(caller.id) == str(creator.id)
        if is_creator:
            price = 0

        self._ensure_daily_limit(listing, caller)

        call = PersonaCall(
            id=uuid4(),
            listing_id=listing.id,
            version_id=version.id if version else None,
            caller_account_id=caller.id,
            status="failed",
            credits_charged=0,
            creator_credits=0,
            latency_ms=0,
            query_preview=text[:200],
        )
        self.db.session.add(call)
        self.db.session.commit()

        charged = 0
        started = datetime.now()
        try:
            if price > 0:
                charged = self._charge_call(caller, listing, call, price)
            app_config = self.app_config_service.get_app_config(
                listing.app, persist_changes=False
            )
            answer, status = self._run_agent(
                app=listing.app,
                app_config=app_config,
                creator=creator,
                caller=caller,
                query=text,
                persona_listing_id=str(listing.id),
            )
            latency_ms = int((datetime.now() - started).total_seconds() * 1000)
            if status != "success" or not answer:
                raise ValidateErrorException("分身执行失败，请稍后重试")
            creator_credits = self._settle_creator(creator, listing, call, price)
            call.status = "success"
            call.credits_charged = charged
            call.creator_credits = creator_credits
            call.latency_ms = latency_ms
            listing.total_calls = int(listing.total_calls or 0) + 1
            listing.total_revenue_credits = int(listing.total_revenue_credits or 0) + creator_credits
            self._refresh_quality(listing)
            self.db.session.commit()
            return {
                "answer": answer,
                "status": status,
                "listing_id": str(listing.id),
                "version": version.version if version else 0,
                "call_id": str(call.id),
                "credits_charged": charged,
                "creator_credits": creator_credits,
                "price_credits": price,
            }
        except Exception as exc:
            latency_ms = int((datetime.now() - started).total_seconds() * 1000)
            call.status = "failed"
            call.latency_ms = latency_ms
            call.credits_charged = 0
            self.db.session.commit()
            if charged > 0:
                self._refund_call(caller, call, charged)
            listing.total_calls = int(listing.total_calls or 0) + 1
            self._refresh_quality(listing)
            self.db.session.commit()
            if isinstance(exc, (ValidateErrorException, NotFoundException, ForbiddenException)):
                raise
            logger.warning("分身调用失败 listing=%s", listing.id, exc_info=True)
            raise ValidateErrorException("分身执行失败，请稍后重试")

    def rate(self, call_id: UUID | str, caller: Account, rating: int) -> dict[str, Any]:
        try:
            normalized = UUID(str(call_id))
        except (ValueError, TypeError):
            raise NotFoundException("调用记录不存在")
        call = self.db.session.query(PersonaCall).filter(PersonaCall.id == normalized).one_or_none()
        if call is None or str(call.caller_account_id) != str(caller.id):
            raise NotFoundException("调用记录不存在")
        normalized_rating = 1 if int(rating or 0) > 0 else -1 if int(rating or 0) < 0 else 0
        call.rating = normalized_rating
        self.db.session.commit()
        listing = self.persona_service._get_listing(call.listing_id)
        self._refresh_quality(listing)
        self.db.session.commit()
        return {"call_id": str(call.id), "rating": normalized_rating}

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _ensure_daily_limit(self, listing: PersonaListing, caller: Account) -> None:
        cfg = self.persona_service.get_config()
        max_calls = int(cfg.get("max_calls_per_day", 100) or 0)
        if max_calls <= 0:
            return
        day_start = datetime.combine(_now().date(), time.min)
        count = (
            self.db.session.query(PersonaCall)
            .filter(
                PersonaCall.listing_id == listing.id,
                PersonaCall.caller_account_id == caller.id,
                PersonaCall.created_at >= day_start,
            )
            .count()
        )
        if count >= max_calls:
            raise ValidateErrorException(f"今日调用次数已达上限（{max_calls} 次）")

    def _available_credits(self, account_id: UUID) -> int:
        from internal.model import CreditAccount

        row = (
            self.db.session.query(CreditAccount)
            .filter(CreditAccount.account_id == account_id)
            .one_or_none()
        )
        return int(row.available_tokens) if row is not None else 0

    def _charge_call(
        self, caller: Account, listing: PersonaListing, call: PersonaCall, price: int
    ) -> int:
        if self._available_credits(caller.id) < price:
            raise ValidateErrorException("算力不足，请先充值后再调用")
        from internal.service.resource_billing_service import charge_resource

        result = charge_resource(
            caller.id,
            resource_id=str(listing.id),
            quantity=1,
            unit="call",
            source_type="persona",
            feature_key="persona_call",
            resource_kind="persona",
            idempotency_key=f"persona_call:{call.id}",
            description=f"调用分身：{listing.app.name if listing.app else ''}",
            provider="persona",
            fixed_sell_credits=price,
        )
        charged = int(result.get("charged_credits") or 0)
        if result.get("insufficient") or charged < price:
            if charged > 0:
                self._refund_call(caller, call, charged)
            raise ValidateErrorException("算力不足，请先充值后再调用")
        return charged

    def _refund_call(self, caller: Account, call: PersonaCall, charged: int) -> None:
        try:
            from internal.service.credit_service import CreditService

            CreditService(self.db.session).adjust_credits(
                caller.id,
                diff_credits=-charged,
                source="persona_refund",
                source_id=call.id,
                description="分身调用失败退款",
            )
        except Exception:
            logger.warning("分身调用退款失败 call_id=%s", call.id, exc_info=True)

    def _settle_creator(
        self,
        creator: Account,
        listing: PersonaListing,
        call: PersonaCall,
        price: int,
    ) -> int:
        if price <= 0:
            return 0
        cfg = self.persona_service.get_config()
        try:
            fee_percent = float(cfg.get("platform_fee_percent", 20) or 0.0)
        except (TypeError, ValueError):
            fee_percent = 20.0
        fee_percent = min(max(fee_percent, 0.0), 100.0)
        creator_credits = int(price * (100.0 - fee_percent) / 100.0)
        if creator_credits <= 0:
            return 0
        try:
            from internal.service.credit_service import CreditService

            CreditService(self.db.session).adjust_credits(
                creator.id,
                diff_credits=-creator_credits,
                source="persona_revenue",
                source_id=call.id,
                description=f"分身收益：{listing.app.name if listing.app else ''}",
            )
        except Exception:
            logger.warning("分身创作者收益入账失败 call_id=%s", call.id, exc_info=True)
            return 0
        return creator_credits

    def _refresh_quality(self, listing: PersonaListing) -> None:
        total = (
            self.db.session.query(PersonaCall)
            .filter(PersonaCall.listing_id == listing.id)
            .count()
        )
        if total <= 0:
            listing.quality_score = 70.0
            return
        success = (
            self.db.session.query(PersonaCall)
            .filter(PersonaCall.listing_id == listing.id, PersonaCall.status == "success")
            .count()
        )
        rated = (
            self.db.session.query(PersonaCall)
            .filter(PersonaCall.listing_id == listing.id, PersonaCall.rating != 0)
            .count()
        )
        thumbs_up = (
            self.db.session.query(PersonaCall)
            .filter(PersonaCall.listing_id == listing.id, PersonaCall.rating > 0)
            .count()
        )
        success_ratio = success / total
        up_ratio = (thumbs_up / rated) if rated else 0.5
        observed = 60.0 + success_ratio * 25.0 + up_ratio * 15.0
        # 贝叶斯平滑：少量调用时不因 1-2 次结果跳到 90+（先验 70，权重 5 次）
        prior_weight = 5
        quality = (70.0 * prior_weight + observed * total) / (prior_weight + total)
        listing.quality_score = round(quality, 1)
        cold_start_calls = int(
            (self.persona_service.get_config() or {}).get("cold_start_calls", 10) or 0
        )
        if (
            listing.visibility == "cold"
            and int(listing.total_calls or 0) >= cold_start_calls
            and quality >= 60
        ):
            listing.visibility = "normal"

    def _run_agent(
        self,
        *,
        app: App,
        app_config: dict[str, Any],
        creator: Account,
        caller: Account,
        query: str,
        persona_listing_id: str = "",
    ) -> tuple[str, str]:
        from internal.context import current_app, has_app_context

        flask_app = current_app._get_current_object() if has_app_context() else None
        resolution = self.language_model_service.resolve_runtime_language_model(
            app_config.get("model_config", {}),
            image_urls=[],
            entrypoint=LanguageModelService.ENTRYPOINT_PUBLIC_A2A,
            allow_image_input=False,
        )
        llm = resolution.llm
        tools = self.app_runtime_service.build_runtime_tools(
            app.id,
            creator,
            app_config,
            flask_app=flask_app,
            runtime_context={
                "account_id": str(creator.id),
                "caller_account_id": str(caller.id),
                "persona_listing_id": persona_listing_id,
            },
        )
        agent = self.app_runtime_service.create_runtime_agent(
            llm,
            creator,
            app_config,
            tools,
            flask_app=flask_app,
            language_model_service=self.language_model_service,
            invoke_from=InvokeFrom.SERVICE_API,
        )
        memory_text = self._recall_creator_memory(creator, query)
        result = agent.invoke(
            AppRuntimeService.build_agent_state(
                llm=llm,
                query=query,
                history=[],
                long_term_memory=memory_text,
            )
        )
        answer = str(getattr(result, "answer", "") or "").strip()
        status = str(getattr(result, "status", "") or "").strip().lower()
        if not answer:
            answer = self._extract_answer_from_state(result)
        success = bool(answer) and status not in {"error", "failed", "timeout"}
        return answer, "success" if success else (status or "failed")

    @staticmethod
    def _extract_answer_from_state(result: Any) -> str:
        try:
            messages = getattr(result, "messages", None)
            if messages is None and isinstance(result, dict):
                messages = result.get("messages")
            if not messages:
                return ""
            last = messages[-1]
            content = getattr(last, "content", None)
            if content is None and isinstance(last, dict):
                content = last.get("content")
            return str(content or "").strip()
        except Exception:
            return ""

    def _recall_creator_memory(self, creator: Account, query: str) -> str:
        """分身继承创作者的长期记忆；任何异常都 fail-open，不阻断调用。"""
        try:
            from internal.entity.memory_owner_entity import MemoryOwnerKey
            from internal.service.memory.retriever import MemoryRetriever

            owner_key = MemoryOwnerKey.for_user(creator.id).to_key()
            text = MemoryRetriever().retrieve_for_chat(
                query,
                owner_key,
                top_k=5,
                max_chars=6000,
                # 分身/访客入口没有确认卡片通道：命中机密时给「请到主对话确认」
                # 的话术，而不是声称已发卡片（2026-11-28 审计）。
                confirmation_hint=False,
            )
            return str(text or "").strip()
        except Exception:
            logger.warning("分身记忆召回失败，按无记忆继续 account=%s", creator.id, exc_info=True)
            return ""
