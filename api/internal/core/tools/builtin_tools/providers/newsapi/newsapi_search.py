from internal.lib import http_compat as requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute
from internal.service.tool_credential_resolver import get_tool_credential


class NewsAPISearchArgsSchema(BaseModel):
    """News API搜索参数描述

    **2026-12-02 补齐**：`page_size` / `language` 原本只从 `kwargs` 读取、
    未进 schema，Agent 无法指定条数与语种（中文用户永远拿到英文新闻）。
    """

    query: str = Field(description="需要搜索的新闻关键词")
    page_size: int = Field(default=5, description="返回结果条数（1-20），默认 5")
    language: str = Field(
        default="zh",
        description="新闻语种：zh（中文）/ en（英文）/ ja / ko 等；默认中文",
    )


def _search_news(query: str, *, page_size: int = 5, language: str = "zh", **kwargs) -> str:
    """搜索新闻"""
    api_key = get_tool_credential("NEWSAPI_API_KEY")
    if not api_key:
        return "错误：未配置NEWSAPI_API_KEY环境变量"

    url = "https://newsapi.org/v2/everything"
    params = {
        "q": query,
        "apiKey": api_key,
        "pageSize": max(1, min(int(page_size or 5), 20)),
        "language": str(language or "zh").strip().lower(),
        "sortBy": "publishedAt",
    }

    try:
        response = requests.get(url, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()

        if data.get("status") != "ok":
            return f"搜索失败：{data.get('message', '未知错误')}"

        articles = data.get("articles", [])
        if not articles:
            return "未找到相关新闻"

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
        return f"搜索新闻时出错：{str(e)}"


@add_attribute("args_schema", NewsAPISearchArgsSchema)
def newsapi_search(**kwargs) -> StructuredTool:
    """News API搜索工具"""
    return StructuredTool.from_function(
        func=_search_news,
        name="newsapi_search",
        description="搜索全球新闻，返回最新的新闻文章。输入应该是新闻关键词。",
        args_schema=NewsAPISearchArgsSchema,
    )
