"""统一网页搜索工具（模型池候选 + KEY 池凭证 + 用户按次计费）。

分层：
- **配置层**（模型池）：`model_pool_config`（`model_type='web_search'`）承载供应商
  开关/优先级（质量映射）/按次价格；`model_key_config`（KEY 池）承载 API key、
  免费额度（`tenant_quota`）、失败计数——见 `internal/service/search_provider_service.py`；
- **执行层**（本模块）：`SEARCH_PROVIDER_ADAPTERS` 的 HTTP 适配器（请求构造与
  字段归一化为 {title,url,snippet}）；
- **计费**：返回**非空结果**后按次扣用户算力（`PricingEngine` 按次分支 →
  `CreditService.consume_units`），受 `public_ai_feature_config` 的 `billable`
  （feature_key='web_search'）控制；零结果/失败不计费。

降级链：模型池 active 行按 priority 降序逐个尝试，失败自动降级；
全部不可用时返回结构化错误（含每家的尝试结果与原因）。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ─── 结果规范化（统一为 {title, url, snippet}）────────────────────────────────

def _normalize_tavily(items: list[dict]) -> list[dict]:
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("content") or item.get("snippet") or ""),
        }
        for item in items or []
        if isinstance(item, dict)
    ]


def _normalize_serpapi(items: list[dict]) -> list[dict]:
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("link") or ""),
            "snippet": str(item.get("snippet") or item.get("content") or ""),
        }
        for item in items or []
        if isinstance(item, dict)
    ]


def _normalize_brave(items: list[dict]) -> list[dict]:
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("description") or ""),
        }
        for item in items or []
        if isinstance(item, dict)
    ]


def _normalize_exa(items: list[dict]) -> list[dict]:
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("text") or item.get("snippet") or ""),
        }
        for item in items or []
        if isinstance(item, dict)
    ]


def _normalize_bocha(pages: list[dict]) -> list[dict]:
    """博查 webPages.value：title 字段名为 name；summary 为长摘要（优先于 snippet）。"""
    return [
        {
            "title": str(item.get("name") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("summary") or item.get("snippet") or ""),
        }
        for item in pages or []
        if isinstance(item, dict)
    ]


# ─── 各 provider 适配器（返回 None 表示本 provider 不可用/失败，供降级）───────────
# 统一签名：search(query, max_results, api_key) -> list[dict] | None
# api_key 由调用方从 KEY 池解析后传入（本模块不直接读凭证）。

def _bocha_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        from internal.lib import http_compat as requests

        resp = requests.post(
            "https://api.bochaai.com/v1/web-search",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"query": query, "count": min(max(int(max_results or 5), 1), 50), "summary": True},
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        if int(data.get("code") or 0) != 200:
            logger.warning("博查搜索返回错误 code=%s msg=%s", data.get("code"), data.get("msg"))
            return None
        pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
        return _normalize_bocha(pages)
    except Exception as exc:
        logger.warning("博查搜索失败，尝试下一个 provider: %s", exc)
        return None


def _tavily_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        from internal.lib import http_compat as requests

        resp = requests.post(
            "https://api.tavily.com/search",
            json={"api_key": api_key, "query": query, "max_results": max_results},
            timeout=20,
        )
        resp.raise_for_status()
        return _normalize_tavily(resp.json().get("results") or [])
    except Exception as exc:
        logger.warning("Tavily 搜索失败，尝试下一个 provider: %s", exc)
        return None


def _exa_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        from internal.lib import http_compat as requests

        resp = requests.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            json={"query": query, "numResults": max_results},
            timeout=20,
        )
        resp.raise_for_status()
        return _normalize_exa(resp.json().get("results") or [])
    except Exception as exc:
        logger.warning("Exa 搜索失败，尝试下一个 provider: %s", exc)
        return None


def _serpapi_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        from internal.lib import http_compat as requests

        resp = requests.get(
            "https://serpapi.com/search",
            params={"engine": "google", "q": query, "api_key": api_key, "num": max_results},
            timeout=20,
        )
        resp.raise_for_status()
        organic = resp.json().get("organic_results") or []
        return _normalize_serpapi(organic[:max_results])
    except Exception as exc:
        logger.warning("SerpAPI 搜索失败，尝试下一个 provider: %s", exc)
        return None


def _brave_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    if not api_key:
        return None
    try:
        from internal.lib import http_compat as requests

        resp = requests.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            params={"q": query, "count": max_results},
            timeout=20,
        )
        resp.raise_for_status()
        return _normalize_brave(resp.json().get("web", {}).get("results") or [])
    except Exception as exc:
        logger.warning("Brave 搜索失败，尝试下一个 provider: %s", exc)
        return None


def _duckduckgo_search(query: str, max_results: int, api_key: str) -> list[dict] | None:
    """免凭证兜底通道（api_key 忽略）；国内服务器直连通常不可达。"""
    try:
        from ddgs import DDGS

        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        return [
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("href") or item.get("url") or ""),
                "snippet": str(item.get("body") or item.get("snippet") or ""),
            }
            for item in results or []
            if isinstance(item, dict)
        ]
    except Exception as exc:
        logger.warning("DuckDuckGo 搜索失败: %s", exc)
        return None


# ─── 适配器注册表（代码层，单一权威）──────────────────────────────────────────
# 说明：本表只登记**已实装**的 provider；供应商的开关/优先级/价格由模型池行
# （model_type='web_search'）控制，凭证由 KEY 池（model_key_config）控制。
# 新增供应商 = 在本表补适配器 + 在模型池建行；预留但未实装的家不在此登记
# （避免死代码），其待实装状态见计划文档。

@dataclass(frozen=True)
class SearchProviderAdapter:
    name: str                                      # 与 model_pool_config.provider 对齐
    label: str
    requires_key: bool                             # True=无 KEY 时跳过（免凭证通道为 False）
    default_quality_tier: float                    # 建行 seed 的默认质量（priority = ×10）
    search: Callable[[str, int, str], list[dict] | None]


SEARCH_PROVIDER_ADAPTERS: dict[str, SearchProviderAdapter] = {
    adapter.name: adapter
    for adapter in (
        SearchProviderAdapter("bocha", "博查", True, 5.0, _bocha_search),
        SearchProviderAdapter("tavily", "Tavily", True, 3.5, _tavily_search),
        SearchProviderAdapter("serpapi", "SerpAPI", True, 3.5, _serpapi_search),
        SearchProviderAdapter("exa", "Exa", True, 3.0, _exa_search),
        SearchProviderAdapter("brave", "Brave", True, 3.0, _brave_search),
        SearchProviderAdapter("ddgs", "DuckDuckGo", False, 2.0, _duckduckgo_search),
    )
}


# ─── 工具 ─────────────────────────────────────────────────────────────────────

class WebSearchInput(BaseModel):
    query: str = Field(..., description="搜索查询语句")
    max_results: int = Field(default=5, ge=1, le=10, description="返回结果数量，默认 5")


class WebSearchTool(BaseTool):
    name: str = "web_search"
    description: str = (
        "统一网页搜索工具：按供应商优先级（模型池配置）自动选择可用提供商，"
        "返回标题、链接、摘要列表。用于时事、资料、事实核实等搜索需求。"
    )
    args_schema: type[BaseModel] = WebSearchInput
    # 计费上下文（工具构建时注入；account_id 为空则不扣费——系统内调用/无主场景）
    account_id: str = ""
    task_id: str = ""

    def _run(self, query: str, max_results: int = 5, **kwargs: Any) -> str:
        normalized = str(query or "").strip()
        if not normalized:
            return json.dumps({"ok": False, "error": "搜索词不能为空"}, ensure_ascii=False)
        limit = max(1, min(int(max_results or 5), 10))

        from internal.service import search_provider_service

        attempted: list[dict[str, str]] = []
        for item in search_provider_service.list_candidates():
            row = item["row"]
            adapter = item["adapter"]
            key_id, api_key = search_provider_service.resolve_key(row.provider)
            if adapter.requires_key and not api_key:
                attempted.append({"provider": row.provider, "reason": "no_key"})
                continue
            results = adapter.search(normalized, limit, api_key)
            if results is None:
                search_provider_service.record_key_failure(key_id)
                attempted.append({"provider": row.provider, "reason": "failed"})
                continue

            # 供应商调用已发生（消耗免费额度）：无论零结果还是命中都记 KEY 用量
            search_provider_service.record_key_success(key_id)
            if not results:
                return json.dumps(
                    {
                        "ok": True,
                        "query": normalized,
                        "results": [],
                        "count": 0,
                        "zero_result": True,
                        "hint": "未找到匹配结果，请尝试更换关键词、缩小范围或补充上下文后重试。",
                        # 结构化强约束：零结果≠有数据，禁止用训练记忆补齐实时事实
                        # （2026-11-20 实测：检索全失败时模型仍给出精确天气/限行/演出）。
                        "instruction": (
                            "本轮检索没有返回任何数据。回答中不得出现具体天气/价格/日期/"
                            "罚则/演出等实时事实；应说明『没搜到公开信息』并建议官方渠道。"
                        ),
                    },
                    ensure_ascii=False,
                )

            billing = search_provider_service.charge_search(
                self.account_id or None,
                model_id=str(row.id),
                task_id=self.task_id,
                provider=row.provider,
                query=normalized,
            )
            return json.dumps(
                {
                    "ok": True,
                    "query": normalized,
                    "results": results,
                    "count": len(results),
                    "billing": {
                        "charged": bool(billing.get("amount")),
                        "skipped_reason": billing.get("reason") if billing.get("skipped") else None,
                        "insufficient": bool(billing.get("insufficient")),
                    },
                },
                ensure_ascii=False,
            )
        # 供应商名 / KEY 状态属于后端实现：只记日志，不进入模型可读结果（用户面黑盒）
        logger.warning("web_search 全部检索供应商不可用: %s", attempted)
        return json.dumps(
            {
                "ok": False,
                "error": "搜索服务暂时不可用",
                "attempted_count": len(attempted),
                "hint": "请稍后重试；如果多次失败，可以直接告诉我你想查的主题，我换一种方式整理。",
                # 结构化强约束（与主提示词「实时信息事实底线」呼应）：检索失败时
                # 模型必须明说无法获取实时信息，禁止用记忆补具体数字/日期/罚则/场馆。
                "instruction": (
                    "本次检索全部失败，没有获得任何实时数据。回答必须先在正文说明"
                    "『这次没能查到实时信息』，然后只能给不依赖具体数字的一般性建议"
                    "或告知用户自查途径；禁止用记忆补齐气温/降雨/价格/汇率/限行罚则/"
                    "演出日期等具体事实。"
                ),
            },
            ensure_ascii=False,
        )

    async def _arun(self, query: str, max_results: int = 5, **kwargs: Any) -> str:
        return self._run(query=query, max_results=max_results, **kwargs)


def web_search(**kwargs: Any) -> BaseTool:
    """工厂：接受 account_id / task_id（计费上下文），其余 kwargs 忽略（工具池装配约定）。"""
    return WebSearchTool(
        account_id=str(kwargs.get("account_id") or ""),
        task_id=str(kwargs.get("task_id") or ""),
    )
