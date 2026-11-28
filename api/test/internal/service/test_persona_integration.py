from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from internal.model import Account, App, CreditAccount, PersonaListing
from pkg.sqlalchemy import SQLAlchemy
from internal.service.persona_runtime_service import PersonaRuntimeService
from internal.service.persona_service import PersonaService


@pytest.fixture()
def app_ctx(app):
    with app.app_context():
        yield app


def _create_account(db, *, prefix: str) -> Account:
    account = Account(
        id=uuid4(),
        name=prefix,
        username=f"{prefix}-{uuid4().hex[:8]}",
        email=f"{prefix}-{uuid4().hex[:8]}@example.invalid",
        status="active",
    )
    db.session.add(account)
    db.session.flush()
    db.session.add(CreditAccount(account_id=account.id, permanent_credit=1000, quota_credit=0))
    db.session.commit()
    return account


def _cleanup(db, account_ids, app_ids, listing_ids):
    # 定向清理，不做整库重置
    for listing_id in listing_ids:
        db.session.execute(text("DELETE FROM persona_review WHERE listing_id = :id"), {"id": listing_id})
        db.session.execute(text("DELETE FROM persona_call WHERE listing_id = :id"), {"id": listing_id})
        db.session.execute(text("DELETE FROM persona_version WHERE listing_id = :id"), {"id": listing_id})
        db.session.execute(text("DELETE FROM persona_listing WHERE id = :id"), {"id": listing_id})
    for app_id in app_ids:
        db.session.execute(text("DELETE FROM app_config_version WHERE app_id = :id"), {"id": app_id})
        db.session.execute(text("DELETE FROM app_config WHERE app_id = :id"), {"id": app_id})
        db.session.execute(text("DELETE FROM app WHERE id = :id"), {"id": app_id})
    for account_id in account_ids:
        db.session.execute(text("DELETE FROM routing_log WHERE account_id = :id"), {"id": account_id})
        db.session.execute(
            text("DELETE FROM credit_transaction WHERE account_id = :id"), {"id": account_id}
        )
        db.session.execute(
            text("DELETE FROM credit_account WHERE account_id = :id"), {"id": account_id}
        )
        db.session.execute(text("DELETE FROM account WHERE id = :id"), {"id": account_id})
    db.session.commit()


class TestPersonaFlow:
    def test_create_submit_publish_and_bill(self, app_ctx):
        from app.http.module import injector

        db = injector.get(SQLAlchemy)
        creator = _create_account(db, prefix="persona-creator")
        caller = _create_account(db, prefix="persona-caller")
        listing_ids = []
        app_ids = []

        try:
            service = injector.get(PersonaService)
            listing = service.create_draft(
                creator,
                {
                    "name": "报价审核助手",
                    "description": "帮销售核对报价",
                    "methodology": {
                        "goal": "减少报价错误",
                        "scenarios": ["客户询价"],
                        "not_scenarios": ["法律意见"],
                        "steps": ["确认型号", "核对折扣"],
                        "rules": ["折扣超过 15% 提醒人工"],
                        "inputs": "产品型号",
                        "outputs": "核对结论",
                        "examples": [],
                    },
                    "capability_keys": [],
                    "knowledge_base_ids": [],
                    "price_credits": 5,
                },
            )
            listing_ids.append(listing.id)
            app_ids.append(listing.app_id)
            assert listing.status == "draft"
            assert listing.price_credits == 5

            result = service.submit(listing.id, creator)
            assert result["auto_published"] is True
            listing = db.session.query(PersonaListing).get(listing.id)
            assert listing.status == "published"
            assert listing.current_version == 1
            assert listing.visibility == "cold"
            app = db.session.query(App).get(listing.app_id)
            assert app.status == "published"
            assert app.is_public is True

            detail = service.get_detail(listing.id, creator)
            assert detail["status"] == "published"
            assert detail["methodology"]["steps"] == ["确认型号", "核对折扣"]

            runtime = injector.get(PersonaRuntimeService)
            runtime._run_agent = lambda **_kwargs: ("核对完成：可执行", "success")  # type: ignore[method-assign]
            call = runtime.invoke(listing.id, caller, "A100 10 台，折扣 10%")
            assert call["status"] == "success"
            assert call["credits_charged"] == 5
            assert call["creator_credits"] == 4

            listing = db.session.query(PersonaListing).get(listing.id)
            assert listing.total_calls == 1
            assert listing.total_revenue_credits == 4
            caller_credit = (
                db.session.query(CreditAccount).filter(CreditAccount.account_id == caller.id).one()
            )
            assert caller_credit.permanent_credit == 995
            creator_credit = (
                db.session.query(CreditAccount).filter(CreditAccount.account_id == creator.id).one()
            )
            assert creator_credit.permanent_credit == 1004
        finally:
            _cleanup(db, [creator.id, caller.id], app_ids, listing_ids)


class TestPersonaCapabilityPublish:
    def test_publish_keeps_resolved_capability_tools(self, app_ctx):
        from app.http.module import injector

        db = injector.get(SQLAlchemy)
        creator = _create_account(db, prefix="persona-cap")
        listing_ids = []
        app_ids = []
        try:
            service = injector.get(PersonaService)
            listing = service.create_draft(
                creator,
                {
                    "name": "资料检索分身",
                    "description": "查资料并汇总",
                    "methodology": {
                        "goal": "快速查资料",
                        "scenarios": ["需要最新信息"],
                        "not_scenarios": ["内部机密"],
                        "steps": ["搜索", "汇总来源"],
                        "rules": ["必须给出来源"],
                        "inputs": "问题",
                        "outputs": "结论 + 来源",
                        "examples": [],
                    },
                    "capability_keys": ["web_search"],
                    "knowledge_base_ids": [],
                    "price_credits": 2,
                },
            )
            listing_ids.append(listing.id)
            app_ids.append(listing.app_id)
            result = service.submit(listing.id, creator)
            assert result["auto_published"] is True
            app = db.session.query(App).get(listing.app_id)
            assert app.app_config is not None
            tool_ids = [
                str(item.get("tool_id") or "")
                for item in (app.app_config.tools or [])
                if isinstance(item, dict)
            ]
            assert "web_search" in tool_ids
        finally:
            _cleanup(db, [creator.id], app_ids, listing_ids)


class TestPersonaVersionFlow:
    def test_edit_published_persona_creates_new_version(self, app_ctx):
        from app.http.module import injector
        from internal.model import PersonaVersion

        db = injector.get(SQLAlchemy)
        creator = _create_account(db, prefix="persona-version")
        listing_ids = []
        app_ids = []
        try:
            service = injector.get(PersonaService)
            base_payload = {
                "name": "版本测试分身",
                "description": "验证版本迭代",
                "methodology": {
                    "goal": "验证版本",
                    "scenarios": ["测试"],
                    "not_scenarios": ["生产"],
                    "steps": ["第一步"],
                    "rules": ["不编造"],
                    "inputs": "",
                    "outputs": "",
                    "examples": [],
                },
                "capability_keys": [],
                "knowledge_base_ids": [],
                "price_credits": 2,
            }
            listing = service.create_draft(creator, base_payload)
            listing_ids.append(listing.id)
            app_ids.append(listing.app_id)
            assert service.submit(listing.id, creator)["auto_published"] is True

            service.update_draft(
                listing.id,
                creator,
                {
                    "name": "版本测试分身 v2",
                    "methodology": {
                        "goal": "验证版本",
                        "scenarios": ["测试"],
                        "not_scenarios": ["生产"],
                        "steps": ["第一步", "第二步"],
                        "rules": ["不编造"],
                        "inputs": "",
                        "outputs": "",
                        "examples": [],
                    },
                },
            )
            detail = service.get_detail(listing.id, creator)
            assert detail["name"] == "版本测试分身 v2"
            assert detail["has_draft"] is True
            # 未发布前不能改变市场可见名称（防止绕过审核）。
            app = db.session.query(App).get(listing.app_id)
            assert app.name == "版本测试分身"

            result = service.submit(listing.id, creator)
            assert result["auto_published"] is True
            listing = db.session.query(PersonaListing).get(listing.id)
            assert listing.current_version == 2
            versions = (
                db.session.query(PersonaVersion)
                .filter(PersonaVersion.listing_id == listing.id)
                .order_by(PersonaVersion.version.asc())
                .all()
            )
            assert [item.version for item in versions] == [1, 2]
            assert versions[0].status == "superseded"
            assert versions[1].status == "published"
            assert "更新名称/简介" in versions[1].changelog
            assert "更新方法论" in versions[1].changelog
            app = db.session.query(App).get(listing.app_id)
            assert app.name == "版本测试分身 v2"
            assert "第二步" in (app.app_config.preset_prompt or "")
        finally:
            _cleanup(db, [creator.id], app_ids, listing_ids)


class TestPersonaRollback:
    def test_rollback_restores_previous_published_runtime(self, app_ctx):
        from app.http.module import injector
        from internal.model import PersonaVersion

        db = injector.get(SQLAlchemy)
        creator = _create_account(db, prefix="persona-rollback")
        listing_ids = []
        app_ids = []
        try:
            service = injector.get(PersonaService)
            payload = {
                "name": "回滚测试分身",
                "description": "验证回滚",
                "methodology": {
                    "goal": "回滚验证",
                    "scenarios": ["测试"],
                    "not_scenarios": ["生产"],
                    "steps": ["v1 步骤"],
                    "rules": [],
                    "inputs": "",
                    "outputs": "",
                    "examples": [],
                },
                "capability_keys": [],
                "knowledge_base_ids": [],
                "price_credits": 1,
            }
            listing = service.create_draft(creator, payload)
            listing_ids.append(listing.id)
            app_ids.append(listing.app_id)
            assert service.submit(listing.id, creator)["auto_published"] is True

            service.update_draft(
                listing.id,
                creator,
                {
                    "name": "回滚测试分身 v2",
                    "methodology": {
                        "goal": "回滚验证",
                        "scenarios": ["测试"],
                        "not_scenarios": ["生产"],
                        "steps": ["v2 步骤"],
                        "rules": [],
                        "inputs": "",
                        "outputs": "",
                        "examples": [],
                    },
                },
            )
            assert service.submit(listing.id, creator)["auto_published"] is True
            app = db.session.query(App).get(listing.app_id)
            assert app.name == "回滚测试分身 v2"

            service.rollback(listing.id, 1, creator)
            listing = db.session.query(PersonaListing).get(listing.id)
            assert listing.current_version == 1
            app = db.session.query(App).get(listing.app_id)
            assert app.name == "回滚测试分身"
            assert "v1 步骤" in (app.app_config.preset_prompt or "")
            assert "v2 步骤" not in (app.app_config.preset_prompt or "")
            detail = service.get_detail(listing.id, creator)
            assert detail["name"] == "回滚测试分身"
            assert detail["methodology"]["steps"] == ["v1 步骤"]
            versions = (
                db.session.query(PersonaVersion)
                .filter(PersonaVersion.listing_id == listing.id)
                .order_by(PersonaVersion.version.asc())
                .all()
            )
            assert versions[0].status == "published"
            assert versions[1].status == "superseded"
        finally:
            _cleanup(db, [creator.id], app_ids, listing_ids)
