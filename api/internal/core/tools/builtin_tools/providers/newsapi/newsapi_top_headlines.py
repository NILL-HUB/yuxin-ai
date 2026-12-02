from internal.lib import http_compat as requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute
from internal.service.tool_credential_resolver import get_tool_credential


class NewsAPITopHeadlinesArgsSchema(BaseModel):
    """News API头条新闻参数描述

    **2026-12-02 补齐**：`page_size` 原本只从 `kwargs` 读取、未进 schema，
    Agent 无法指定条数（固定 10 条）。
    """

    country: str = Field(
        default="cn",
        description="国家代码，例如：cn(中国)、us(美国)、gb(英国)",
    )
    page_size: int = Field(default=10, description="返回结果条数（1-20），默认 10")


def _get_top_headlines(country: str = "cn", *, page_size: int = 10, **kwargs) -> str:
    """获取头条新闻"""
    api_key = get_tool_credential("NEWSAPI_API_KEY")
    if not api_key:
        return "错误：未配置NEWSAPI_API_KEY环境变量"

    url = "https://newsapi.org/v2/top-headlines"
    params = {
        "country": str(country or "cn").strip().lower(),
        "apiKey": api_key,
        "pageSize": max(1, min(int(page_size or 10), 20)),
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()

        if data.get("status") != "ok":
            return f"获取失败：{data.get('message', '未知错误')}"

        articles = data.get("articles", [])
        if not articles:
            return "未找到头条新闻"

        results = []
        for article in articles:
            results.append(
                f"标题：{article.get('title', 'N/A')}\n"
                f"来源：{article.get('source', {}).get('name', 'N/A')}\n"
                f"时间：{article.get('publishedAt', 'N/A')}\n"
                f"描述：{article.get('description', 'N/A')}\n"
                f"链接：{article.get('url', 'N/A')}\n"
            )

        return "\n---\n".join(results)
    except Exception as e:
        return f"获取头条新闻时出错：{str(e)}"


@add_attribute("args_schema", NewsAPITopHeadlinesArgsSchema)
def newsapi_top_headlines(**kwargs) -> StructuredTool:
    """News API头条新闻工具"""
    return StructuredTool.from_function(
        func=_get_top_headlines,
        name="newsapi_top_headlines",
        description="获取指定国家的头条新闻。输入应该是国家代码（如cn、us、gb）。",
        args_schema=NewsAPITopHeadlinesArgsSchema,
    )
