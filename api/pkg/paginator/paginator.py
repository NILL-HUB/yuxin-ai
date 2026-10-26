import math
from dataclasses import dataclass
from typing import Any
from wtforms import Form
from wtforms import IntegerField
from wtforms.validators import Optional, NumberRange
from pkg.sqlalchemy import SQLAlchemy

# 分页口径（**单一权威**）：page ≥ 1，page_size ∈ [1, MAX_PAGE_SIZE]。
# 负数/0/非数字一律 clamp，不把非法值直接拼进 SQL 的 LIMIT/OFFSET
# （PostgreSQL 对负 OFFSET 报错，历史表现为 500）。
MIN_PAGE = 1
MIN_PAGE_SIZE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _coerce_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def clamp_pagination(
    current_page: Any = None,
    page_size: Any = None,
    *,
    default_page_size: int = DEFAULT_PAGE_SIZE,
    max_page_size: int = MAX_PAGE_SIZE,
) -> tuple[int, int]:
    """把任意分页入参收敛为合法 ``(current_page, page_size)``。

    规则：
    - ``current_page`` 缺失/非法/小于 1 → 1；
    - ``page_size`` 缺失/非法/小于 1（含 0 与负数）→ ``default_page_size``；
    - ``page_size`` 超过业务上限 → 截断到 ``max_page_size``。

    手写 ``offset/limit`` 的 service 与 ``Paginator`` 必须都调用本函数，
    禁止在路由或 service 里再写第二套 clamp。
    """
    page = max(_coerce_int(current_page, MIN_PAGE), MIN_PAGE)
    size = _coerce_int(page_size, default_page_size)
    if size < MIN_PAGE_SIZE:
        size = default_page_size
    upper_bound = max(int(max_page_size), MIN_PAGE_SIZE)
    size = min(size, upper_bound)
    return page, size


class PaginatorReq(Form):
    """分页请求基础类，涵盖当前页数、每页条数，如果接口请求需要携带分页信息，可直接继承该类"""
    current_page = IntegerField("current_page", default=MIN_PAGE, validators=[
        Optional(),
        NumberRange(min=MIN_PAGE, max=9999, message="当前页数的范围在1-9999")
    ])
    page_size = IntegerField("page_size", default=DEFAULT_PAGE_SIZE, validators=[
        Optional(),
        NumberRange(min=MIN_PAGE_SIZE, max=MAX_PAGE_SIZE, message=f"每页数据的条数范围在1-{MAX_PAGE_SIZE}")
    ])


@dataclass
class Paginator:
    """分页器（分页参数的唯一归一化入口）"""

    total_page: int = 0  # 总页数
    total_record: int = 0  # 总条数
    current_page: int = MIN_PAGE  # 当前页数
    page_size: int = DEFAULT_PAGE_SIZE  # 每页条数

    def __setattr__(self, name: str, value: Any) -> None:
        # 防御性 clamp：历史 service 存在「先 Paginator 再手工回写 raw req 值」的写法
        # （如 MCP 管理列表），若只拦 __init__，回写时又会变回负值。
        if name == "current_page":
            value = max(_coerce_int(value, MIN_PAGE), MIN_PAGE)
        elif name == "page_size":
            value = clamp_pagination(MIN_PAGE, value)[1]
        object.__setattr__(self, name, value)

    def __init__(self, db: SQLAlchemy, req: PaginatorReq = None):
        if req is not None:
            current_page, page_size = clamp_pagination(
                req.current_page.data,
                req.page_size.data,
            )
            # 回写请求对象：个别 service 直接拿 req.xxx.data 做切片（MCP 列表），
            # 不回写会让「paginator 已收敛、切片仍用负数」两套口径并存。
            for field_name, normalized in (
                ("current_page", current_page),
                ("page_size", page_size),
            ):
                field = getattr(req, field_name, None)
                if field is not None and hasattr(field, "data"):
                    field.data = normalized
            self.current_page, self.page_size = current_page, page_size
        else:
            self.current_page, self.page_size = clamp_pagination(
                self.current_page,
                self.page_size,
            )
        self.db = db

    def paginate(self, select) -> list[Any]:
        """对传入的查询进行分页"""
        # 1.优先使用 Query.paginate，兼容旧 Flask-SQLAlchemy 查询对象
        paginate_func = getattr(select, "paginate", None)
        if callable(paginate_func):
            p = paginate_func(page=self.current_page, per_page=self.page_size, error_out=False)
            self.total_record = p.total
            self.total_page = math.ceil(p.total / self.page_size)
            return p.items

        # 2.兼容 SQLAlchemy Query / Select：原生 count + limit/offset 分页
        from sqlalchemy import func, select as sa_select

        session = self.db.session()
        base_select = getattr(select, "statement", select)
        count_stmt = sa_select(func.count()).select_from(
            base_select.order_by(None).subquery()
        )
        total = session.scalar(count_stmt) or 0
        self.total_record = total
        self.total_page = math.ceil(total / self.page_size) if self.page_size else 0

        offset = (self.current_page - 1) * self.page_size
        page_stmt = base_select.limit(self.page_size).offset(offset)
        if hasattr(select, "all"):
            return list(select.limit(self.page_size).offset(offset).all())
        return list(session.scalars(page_stmt).all())


@dataclass
class PageModel:
    list: list[Any]
    paginator: Paginator
