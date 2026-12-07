"""个人记账工具（语音/文字场景的「记一笔 / 这个月花了多少」）。

设计要点：
- **租户隔离单一权威**：存储键只由运行时注入的 ``account_id`` 决定，模型不能决定隔离键。
- 金额以「分」为整数存储，避免浮点累加误差；对外校验到两位小数。
- 时区与系统调度一致（``runtime_limits.app_timezone``），跨时区下「今天/本月」不串。
- 存储优先 Redis（不设过期，最长保留 MAX_ENTRIES 条），不可用时进程内兜底。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_MAX_ENTRIES = 2000
_DEFAULT_TZ = "Asia/Shanghai"
# 记账是长期数据：保留 5 年（Redis 侧），进程内兜底用于本地/测试
_TTL_SECONDS = 3600 * 24 * 365 * 5

CATEGORIES = ("餐饮", "交通", "购物", "娱乐", "医疗", "教育", "居住", "人情", "工资", "其他")

# 常见说法 → 标准类别（模型通常能直接用标准名，这里兜底口语）
_CATEGORY_ALIASES = {
    "吃饭": "餐饮", "外卖": "餐饮", "早餐": "餐饮", "午餐": "餐饮", "晚餐": "餐饮", "咖啡": "餐饮",
    "打车": "交通", "地铁": "交通", "公交": "交通", "加油": "交通", "高铁": "交通", "机票": "交通",
    "买东西": "购物", "网购": "购物", "衣服": "购物", "数码": "购物",
    "电影": "娱乐", "游戏": "娱乐", "旅游": "娱乐",
    "看病": "医疗", "买药": "医疗", "体检": "医疗",
    "上课": "教育", "书": "教育", "培训": "教育",
    "房租": "居住", "水电": "居住", "物业": "居住",
    "红包": "人情", "礼物": "人情", "份子钱": "人情",
    "收入": "工资", "发工资": "工资", "奖金": "工资", "报销": "工资",
}

_MEMORY_STORE: dict[str, list[dict]] = {}


def _store():
    try:
        from app.http.module import injector
        from redis import Redis

        return injector.get(Redis)
    except Exception:  # noqa: BLE001
        return None


def _ledger_key(account_id: str) -> str:
    normalized = str(account_id or "").strip()
    return f"agent:ledger:{normalized or 'shared'}"


def _read(account_id: str) -> list[dict]:
    key = _ledger_key(account_id)
    client = _store()
    if client is not None:
        try:
            raw = client.get(key)
            if raw:
                return json.loads(raw)
        except Exception:  # noqa: BLE001
            logger.warning("读取记账数据失败，回退内存", exc_info=True)
    return list(_MEMORY_STORE.get(key, []))


def _write(account_id: str, items: list[dict]) -> None:
    key = _ledger_key(account_id)
    if len(items) > _MAX_ENTRIES:
        items = items[-_MAX_ENTRIES:]
    client = _store()
    if client is not None:
        try:
            client.setex(key, _TTL_SECONDS, json.dumps(items, ensure_ascii=False))
            return
        except Exception:  # noqa: BLE001
            logger.warning("写入记账数据失败，回退内存", exc_info=True)
    _MEMORY_STORE[key] = items


def _now() -> datetime:
    try:
        from internal.service.global_control_config_service import GlobalControlConfigService

        cfg = GlobalControlConfigService().get_config("runtime_limits")
        tz_name = str(cfg.get("app_timezone") or _DEFAULT_TZ)
        return datetime.now(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001 - 配置不可用回退默认时区
        return datetime.now(ZoneInfo(_DEFAULT_TZ))


def _normalize_category(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return "其他"
    if text in CATEGORIES:
        return text
    if text in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[text]
    for alias, category in _CATEGORY_ALIASES.items():
        if alias in text:
            return category
    return "其他"


def _parse_amount_to_cents(value: Any) -> int:
    """金额（元）→ 分；非法值抛 ValueError。"""
    if value is None or value == "":
        raise ValueError("金额不能为空")
    try:
        amount = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"金额格式不正确: {value}") from error
    if amount == 0:
        raise ValueError("金额不能为 0")
    if abs(amount) > 10_000_000:
        raise ValueError("金额超出可记范围（单笔上限 1000 万元）")
    return int(round(amount * 100))


def _period_start(period: str, now: datetime) -> datetime | None:
    normalized = str(period or "month").strip().lower()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if normalized in ("today", "day", "今天", "今日"):
        return today
    if normalized in ("week", "本周", "这周"):
        return today - timedelta(days=today.weekday())
    if normalized in ("year", "本年", "今年"):
        return today.replace(month=1, day=1)
    if normalized in ("all", "全部"):
        return None
    return today.replace(day=1)  # 默认本月


def _summarize(items: list[dict], start: datetime | None) -> dict:
    selected = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if start is not None:
            occurred = str(item.get("occurred_on") or "")
            if occurred and occurred < start.strftime("%Y-%m-%d"):
                continue
        selected.append(item)
    total_cents = sum(int(item.get("amount_cents") or 0) for item in selected)
    by_category: dict[str, int] = {}
    for item in selected:
        category = str(item.get("category") or "其他")
        by_category[category] = by_category.get(category, 0) + int(item.get("amount_cents") or 0)
    return {
        "count": len(selected),
        "total_yuan": round(total_cents / 100, 2),
        "by_category": {k: round(v / 100, 2) for k, v in sorted(by_category.items(), key=lambda kv: -kv[1])},
        "by_month": _group_by_month(selected),
        "recent": [
            {
                "id": item.get("id"),
                "amount_yuan": round(int(item.get("amount_cents") or 0) / 100, 2),
                "category": item.get("category"),
                "note": item.get("note", ""),
                "occurred_on": item.get("occurred_on"),
            }
            for item in selected[-5:]
        ],
    }


def _group_by_month(items: list[dict]) -> dict[str, dict[str, float]]:
    """按年月聚合支出（不含工资等收入类），供「每月花了多少/哪类最多」类问题。"""
    buckets: dict[str, dict[str, float]] = {}
    for item in items:
        category = str(item.get("category") or "其他")
        if category == "工资":
            continue
        day = str(item.get("occurred_on") or "")
        month = day[:7] if len(day) >= 7 else "未知"
        cent = int(item.get("amount_cents") or 0)
        bucket = buckets.setdefault(month, {})
        bucket[category] = round(bucket.get(category, 0.0) + cent / 100, 2)
        bucket["_total"] = round(bucket.get("_total", 0.0) + cent / 100, 2)
    return dict(sorted(buckets.items()))


class LedgerInput(BaseModel):
    # 不给默认值：曾经的默认 `add` 意味着「模型漏传 action」就会静默新增一笔。
    # 2026-12-04 AB 实测：用户问「这个月买书一共花了多少」，模型漏传 action，
    # 结果账本被写入一条重复的「午饭」记录，查询变成了新增——数据被污染。
    action: str = Field(
        "",
        description=(
            "必填。按用户意图选择：add=记一笔 / query=按周期汇总 / list=最近记录"
            " / update=修改一笔（改金额/类别/备注/日期） / delete=删除一笔。"
            "用户问「花了多少/查账本/这个月开销」时用 query，绝不能用 add。"
        ),
    )
    amount: float | None = Field(None, description="金额（元，两位小数；收入填正数并在 note 注明「收入」）")
    category: str = Field("", description=f"类别：{'/'.join(CATEGORIES)}；可留空，默认「其他」")
    note: str = Field("", description="备注，如「午饭 牛肉面」「打车去公司」")
    occurred_on: str = Field("", description="发生日期 YYYY-MM-DD；留空用今天")
    period: str = Field("month", description="query 周期：today/week/month/year/all；给了 start_date/end_date 时忽略")
    start_date: str = Field("", description="自定义区间开始 YYYY-MM-DD（含），与 end_date 一起用时优先于 period")
    end_date: str = Field("", description="自定义区间结束 YYYY-MM-DD（含）")
    limit: int = Field(10, description="list 返回条数（默认 10，上限 50）")
    match_amount: float | None = Field(
        None,
        description="按金额搜索（元）：list 时只返回该金额的记录，用于「38 块那笔」这类定位",
    )
    entry_id: str = Field("", description="delete 时必填：要删除的记录 id")


class LedgerTool(BaseTool):
    name: str = "ledger"
    description: str = (
        "个人记账（本工具是账本的唯一读写入口）：记一笔支出/收入、按今天/本周/本月/今年"
        "或任意区间汇总、查看/搜索记录、修改记错的一笔、删除记录。"
        "用户说「记一笔/花了多少/这个月开销/查账本」时必须调用本工具（query/list 动作），"
        "**禁止用文件或文档另存账本、也不要通过读取文件来回答账目问题**；金额单位为元。"
        "用户说「某笔改成 X / 记错了帮我改」时：**必须先 list/query 找到那一笔**"
        "（用 note 备注关键词、match_amount 精确金额、或日期区间定位，**一次调用就能筛出「38 块那笔」**），找到后用 update 改；"
        "如果找不到，如实说「账本里没找到这笔」，并问清是哪一天、大概是哪类消费，"
        "**不要反问用户要小票或质疑动机**。"
        # 2026-12-07 AB 实测：账本里有 3 条完全相同的记录时，模型只反问「要我怎么处理」
        # 就结束本轮，用户已经明确说了「帮我改一下」却被推回去。工具在「多条匹配」时
        # 返回候选是对的（不能瞎改），但**动作仍要给出**：先改最近一条并说明其余。
        "**匹配到多条相同记录时不要只反问**：先 update 其中**最近的一条**（occurred_on 最新），"
        "然后在回复里说明「已改最近那条 X 元的，另外还有 N 条相同记录，要不要一起改/删掉」，"
        "让用户只需回答一个问题即可，而不是让他重新下指令。"
    )
    args_schema: type[BaseModel] = LedgerInput
    # 由运行时挂载点注入（_build_tool_context.account_id）；模型不可见
    account_id: str = ""

    def _run(
        self,
        action: str = "",
        amount: float | None = None,
        category: str = "",
        note: str = "",
        occurred_on: str = "",
        period: str = "month",
        start_date: str = "",
        end_date: str = "",
        limit: int = 10,
        match_amount: float | None = None,
        entry_id: str = "",
        **kwargs: Any,
    ) -> str:
        account = str(self.account_id or kwargs.get("account_id") or "").strip()
        normalized_action = str(action or "").strip().lower()
        # 漏传 action 时**拒绝执行**，绝不默认成 add：记账是写操作，猜错的代价是
        # 用户账本被塞进错误记录（2026-12-04 实测已发生）。宁可让模型重问一次。
        if not normalized_action:
            return json.dumps(
                {
                    "ok": False,
                    "error": (
                        "缺少 action，无法判断用户要做什么。"
                        "请按意图明确传 action：add=记一笔 / query=按周期汇总 / list=最近记录"
                        " / update=修改 / delete=删除。"
                    ),
                },
                ensure_ascii=False,
            )
        items = _read(account)
        now = _now()

        if normalized_action in ("add", "create", "记一笔", "记录"):
            try:
                amount_cents = _parse_amount_to_cents(amount)
            except ValueError as error:
                return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)
            normalized_date = str(occurred_on or "").strip() or now.strftime("%Y-%m-%d")
            try:
                datetime.strptime(normalized_date, "%Y-%m-%d")
            except ValueError:
                return json.dumps(
                    {"ok": False, "error": f"日期格式应为 YYYY-MM-DD，收到 {normalized_date}"},
                    ensure_ascii=False,
                )
            entry = {
                "id": "l-" + uuid.uuid4().hex[:12],
                "amount_cents": amount_cents,
                "category": _normalize_category(category),
                "note": str(note or "").strip()[:200],
                "occurred_on": normalized_date,
                "created_at": now.isoformat(timespec="seconds"),
            }
            items.append(entry)
            _write(account, items)
            summary = _summarize(items, _period_start("month", now))
            return json.dumps(
                {
                    "ok": True,
                    "entry": {
                        "id": entry["id"],
                        "amount_yuan": round(amount_cents / 100, 2),
                        "category": entry["category"],
                        "note": entry["note"],
                        "occurred_on": entry["occurred_on"],
                    },
                    "month_total_yuan": summary["total_yuan"],
                },
                ensure_ascii=False,
            )

        def _select_range() -> tuple[list[dict], str]:
            """按自定义区间或 period 选记录，返回 (记录, 描述)。

            例外：只给了 match_amount（按金额搜索）且没给区间时，**跨全部历史**搜索
            —— 用户说「38 块那笔」时那笔可能在任意月份，不能被默认「本月」截断。
            """
            raw_start = str(start_date or "").strip()
            raw_end = str(end_date or "").strip()
            if match_amount is not None and not raw_start and not raw_end:
                return items, "全部记录（按金额搜索）"
            if raw_start or raw_end:
                lo = raw_start or "0000-01-01"
                hi = raw_end or "9999-12-31"
                picked = [
                    item
                    for item in items
                    if lo <= str(item.get("occurred_on") or "") <= hi
                ]
                return picked, f"{lo}~{hi}"
            return items, str(period or "month")

        if normalized_action in ("query", "summary", "汇总", "统计"):
            picked, label = _select_range()
            # 自定义区间或按金额搜索时不做 period 截断（金额可能在任意月份）
            has_custom = bool(str(start_date or "").strip() or str(end_date or "").strip()) or match_amount is not None
            start = None if has_custom else _period_start(period, now)
            summary = _summarize(picked, start)
            summary["ok"] = True
            summary["period"] = label
            summary["range"] = summary.pop("period")
            if str(category or "").strip():
                want = _normalize_category(category)
                filtered = [i for i in picked if str(i.get("category") or "") == want]
                cat_summary = _summarize(filtered, start)
                summary["category_filter"] = {
                    "category": want,
                    "count": cat_summary["count"],
                    "total_yuan": cat_summary["total_yuan"],
                }
            return json.dumps(summary, ensure_ascii=False)

        if normalized_action in ("list", "recent", "列表"):
            picked, label = _select_range()
            # 自定义区间或按金额搜索时不做 period 截断（金额可能在任意月份）
            has_custom = bool(str(start_date or "").strip() or str(end_date or "").strip()) or match_amount is not None
            start = None if has_custom else _period_start(period, now)
            if str(category or "").strip():
                want = _normalize_category(category)
                picked = [i for i in picked if str(i.get("category") or "") == want]
            if match_amount is not None:
                try:
                    target_cents = _parse_amount_to_cents(match_amount)
                except ValueError as error:
                    return json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False)
                picked = [i for i in picked if int(i.get("amount_cents") or 0) == target_cents]
            summary = _summarize(picked, start)
            summary["recent"] = summary["recent"][-max(1, min(int(limit or 10), 50)):]
            return json.dumps(
                {
                    "ok": True,
                    "count": summary["count"],
                    "total_yuan": summary["total_yuan"],
                    "recent": summary["recent"],
                },
                ensure_ascii=False,
            )

        if normalized_action in ("update", "modify", "edit", "修改", "改一下"):
            target_id = str(entry_id or "").strip()
            if not target_id:
                # 用户口语常常不带 id：按近期+金额/关键词唯一匹配，匹配不到就让他确认
                # 无 entry_id 时只用「备注/日期」做匹配——amount 是**新值**，
                # 不参与匹配（否则"把 38 改成 45"会把 38 当旧值条件，语义含糊）。
                recent = items[-30:]
                note_kw = str(note or "").strip()
                date_kw = str(occurred_on or "").strip()
                matches = [
                    item
                    for item in recent
                    if (note_kw and note_kw in str(item.get("note") or ""))
                    or (date_kw and str(item.get("occurred_on") or "") == date_kw and not note_kw)
                ]
                if len(matches) == 1:
                    target_id = str(matches[0].get("id") or "")
                elif len(matches) > 1:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": "有多条记录匹配，请提供 entry_id 或更精确的描述",
                            "candidates": [
                        {
                            "id": item.get("id"),
                            "amount_yuan": round(int(item.get("amount_cents") or 0) / 100, 2),
                            "category": item.get("category"),
                            "note": item.get("note", ""),
                            "occurred_on": item.get("occurred_on"),
                        }
                        for item in matches[:5]
                    ],
                        },
                        ensure_ascii=False,
                    )
                else:
                    return json.dumps(
                        {"ok": False, "error": "没找到要修改的记录：请先用 list 查出 entry_id，或提供备注关键词"},
                        ensure_ascii=False,
                    )
            updated: dict | None = None
            for item in items:
                if str(item.get("id")) != target_id:
                    continue
                if amount is not None:
                    item["amount_cents"] = _parse_amount_to_cents(amount)
                if str(category or "").strip():
                    item["category"] = _normalize_category(category)
                if str(note or "").strip():
                    item["note"] = str(note).strip()[:200]
                if str(occurred_on or "").strip():
                    normalized_date = str(occurred_on).strip()
                    try:
                        datetime.strptime(normalized_date, "%Y-%m-%d")
                    except ValueError:
                        return json.dumps(
                            {"ok": False, "error": f"日期格式应为 YYYY-MM-DD，收到 {normalized_date}"},
                            ensure_ascii=False,
                        )
                    item["occurred_on"] = normalized_date
                updated = item
                break
            if updated is None:
                return json.dumps({"ok": False, "error": f"未找到记录: {target_id}"}, ensure_ascii=False)
            _write(account, items)
            return json.dumps(
                {
                    "ok": True,
                    "updated": {
                        "id": updated.get("id"),
                        "amount_yuan": round(int(updated.get("amount_cents") or 0) / 100, 2),
                        "category": updated.get("category"),
                        "note": updated.get("note", ""),
                        "occurred_on": updated.get("occurred_on"),
                    },
                },
                ensure_ascii=False,
            )

        if normalized_action in ("delete", "remove", "删除"):
            target_id = str(entry_id or "").strip()
            if not target_id:
                return json.dumps({"ok": False, "error": "删除需要 entry_id"}, ensure_ascii=False)
            remaining = [item for item in items if str(item.get("id")) != target_id]
            if len(remaining) == len(items):
                return json.dumps({"ok": False, "error": f"未找到记录: {target_id}"}, ensure_ascii=False)
            _write(account, remaining)
            return json.dumps({"ok": True, "deleted": target_id}, ensure_ascii=False)

        return json.dumps(
            {"ok": False, "error": f"未知操作: {normalized_action}（支持 add/query/list/update/delete）"},
            ensure_ascii=False,
        )

    async def _arun(self, *args: Any, **kwargs: Any) -> str:
        return self._run(*args, **kwargs)


def ledger(**kwargs: Any) -> BaseTool:
    """工具工厂（BuiltinProviderManager 按同名函数解析；account_id 由运行时注入）。"""
    return LedgerTool(account_id=str(kwargs.get("account_id") or ""))
