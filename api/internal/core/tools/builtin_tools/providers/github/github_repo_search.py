from internal.lib import http_compat as requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute
from internal.service.tool_credential_resolver import get_tool_credential


class GitHubRepoSearchArgsSchema(BaseModel):
    """GitHub仓库搜索参数描述

    **2026-12-02 补齐**：`per_page` 原本只从 `kwargs` 读取、未进 schema，
    Agent 无法指定条数。同时改 `StructuredTool` 以支持多参数。
    """

    query: str = Field(description="需要搜索的仓库关键词")
    per_page: int = Field(default=5, description="返回结果条数（1-30），默认 5")


def _search_repositories(query: str, *, per_page: int = 5, **kwargs) -> str:
    """搜索GitHub仓库"""
    token = get_tool_credential("GITHUB_ACCESS_TOKEN")
    headers = {}
    if token:
        headers["Authorization"] = f"token {token}"

    url = "https://api.github.com/search/repositories"
    params = {
        "q": query,
        "sort": "stars",
        "order": "desc",
        "per_page": max(1, min(int(per_page or 5), 30)),
    }

    try:
        response = requests.get(url, headers=headers, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()

        items = data.get("items", [])
        if not items:
            return "未找到相关仓库"

        results = []
        for repo in items:
            results.append(
                f"仓库：{repo.get('full_name', 'N/A')}\n"
                f"描述：{repo.get('description', 'N/A')}\n"
                f"Stars：{repo.get('stargazers_count', 0)}\n"
                f"语言：{repo.get('language', 'N/A')}\n"
                f"链接：{repo.get('html_url', 'N/A')}\n"
            )

        return "\n---\n".join(results)
    except Exception as e:
        return f"搜索仓库时出错：{str(e)}"


@add_attribute("args_schema", GitHubRepoSearchArgsSchema)
def github_repo_search(**kwargs) -> StructuredTool:
    """GitHub仓库搜索工具"""
    return StructuredTool.from_function(
        func=_search_repositories,
        name="github_repo_search",
        description="搜索GitHub仓库，返回最受欢迎的相关仓库。输入应该是搜索关键词。",
        args_schema=GitHubRepoSearchArgsSchema,
    )
