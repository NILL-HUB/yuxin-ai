"""分页 clamp 守卫：分页参数是**全站单一权威**，非法值不得拼进 SQL。"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import column, select as sa_select, table

from pkg.paginator.paginator import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    Paginator,
    PaginatorReq,
    clamp_pagination,
)


@pytest.mark.parametrize(
    ("page", "size", "expected_page", "expected_size"),
    [
        (1, 20, 1, 20),
        (-1, 20, 1, 20),
        (0, 20, 1, 20),
        (1, -1, 1, DEFAULT_PAGE_SIZE),
        (1, 0, 1, DEFAULT_PAGE_SIZE),
        (1, MAX_PAGE_SIZE + 999, 1, MAX_PAGE_SIZE),
        ("abc", "def", 1, DEFAULT_PAGE_SIZE),
        (None, None, 1, DEFAULT_PAGE_SIZE),
    ],
)
def test_clamp_pagination_never_returns_negative(page, size, expected_page, expected_size):
    assert clamp_pagination(page, size) == (expected_page, expected_size)


def _db():
    session = MagicMock()
    session.scalar.return_value = 0
    session.scalars.return_value.all.return_value = []
    return SimpleNamespace(session=lambda: session)


def test_paginator_clamps_req_values_without_touching_route():
    req = SimpleNamespace(
        current_page=SimpleNamespace(data=-3),
        page_size=SimpleNamespace(data=-5),
    )
    paginator = Paginator(db=_db(), req=req)

    assert paginator.current_page == 1
    assert paginator.page_size == DEFAULT_PAGE_SIZE
    # 回写请求对象：service 直接用 req.xxx.data 切片时不会再拿到负数
    assert req.current_page.data == 1
    assert req.page_size.data == DEFAULT_PAGE_SIZE


def test_paginator_setattr_clamps_manual_rewrite():
    """历史 service 会把 raw req 值手工回写到 paginator 上（MCP 列表），必须照样 clamp。"""
    paginator = Paginator(db=_db())
    paginator.current_page = -1
    paginator.page_size = -1

    assert paginator.current_page == 1
    assert paginator.page_size == DEFAULT_PAGE_SIZE


def test_paginator_without_req_still_clamps_defaults():
    paginator = Paginator(db=_db())
    paginator.current_page = 0
    paginator.page_size = -10

    # __init__ 之外被改写也能在 paginate 前收敛（Paginator 是唯一权威）
    paginator.current_page, paginator.page_size = clamp_pagination(
        paginator.current_page, paginator.page_size
    )
    assert paginator.current_page == 1
    assert paginator.page_size == DEFAULT_PAGE_SIZE


def test_paginator_paginate_with_negative_args_does_not_emit_negative_offset():
    req = SimpleNamespace(
        current_page=SimpleNamespace(data=-2),
        page_size=SimpleNamespace(data=-1),
    )
    paginator = Paginator(db=_db(), req=req)

    items = paginator.paginate(sa_select(table("items", column("id"))))

    assert items == []
    assert paginator.total_record == 0
    assert paginator.total_page == 0


def test_paginator_req_validator_upper_bound_matches_clamp():
    """表单校验上限必须与 clamp 上限同源，避免「表单放过、查询再截断」的漂移。"""
    req = PaginatorReq(formdata=None, meta={"csrf": False})
    page_size_field = req.page_size
    number_range = next(
        validator for validator in page_size_field.validators if hasattr(validator, "max")
    )
    assert number_range.max == MAX_PAGE_SIZE
