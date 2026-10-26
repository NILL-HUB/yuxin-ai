from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from app.http.commerce_routes import (
    _money_str,
    _paginator,
    _serialize_balance_transaction,
    parse_uuid_param,
)
from internal.model.distribution import BalanceTransaction
from internal.service.agent_undo_service import InvalidParamException


def test_parse_uuid_param_should_return_uuid_for_valid_value():
    value = "9f13790a-b27d-46fc-b230-a6c037f38b5a"
    assert parse_uuid_param(value) == UUID(value)


@pytest.mark.parametrize("raw", ["not-a-uuid", "", "123", None, "../../etc/passwd"])
def test_parse_uuid_param_should_raise_invalid_param_for_bad_value(raw):
    with pytest.raises(InvalidParamException) as exc:
        parse_uuid_param(raw, "plan_id")
    assert "plan_id" in exc.value.message


def test_money_str_should_always_return_two_decimal_string():
    assert _money_str(Decimal("100")) == "100.00"
    assert _money_str(0) == "0.00"
    assert _money_str(None) == "0.00"


def test_paginator_shape_matches_frontend_contract():
    assert _paginator(21, 2, 10) == {
        "total_record": 21,
        "total_page": 3,
        "current_page": 2,
        "page_size": 10,
    }
    assert _paginator(0, 1, 10)["total_page"] == 0


def test_serialize_balance_transaction_should_expose_all_fields():
    row = BalanceTransaction(
        id=uuid4(),
        account_id=uuid4(),
        amount=Decimal("-20.00"),
        balance_after=Decimal("80.00"),
        amount_type="purchase",
        rate=None,
        source="order",
        source_id=uuid4(),
        description="余额购买套餐 20.00 元",
        created_at=datetime(2026, 10, 27, 10, 0, 0),
    )

    payload = _serialize_balance_transaction(row)

    assert set(payload) == {
        "id", "account_id", "amount", "balance_after", "amount_type",
        "rate", "source", "source_id", "description", "created_at",
    }
    assert payload["amount"] == -20.0
    assert payload["balance_after"] == 80.0
    assert payload["amount_type"] == "purchase"
    assert payload["rate"] is None
    assert payload["source"] == "order"
    assert payload["description"].startswith("余额购买套餐")
    assert isinstance(payload["created_at"], int)
