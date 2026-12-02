from internal.lib import http_compat as requests
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute
from internal.service.tool_credential_resolver import get_tool_credential


class GitHubIssueSearchArgsSchema(BaseModel):
    """GitHub Issue搜索参数描述

    **2026-12-02 补齐**：`per_page` 原本只从 `kwargs` 读取、未进 schema，
    Agent 根本传不进来（能力被静默截断）。同时由单输入 `Tool` 改
    `StructuredTool`——两个及以上参数时 `Tool` 会直接抛 Too many arguments。
    """

    query: str = Field(description="需要搜索的Issue关键词")
    per_page: int = Field(default=5, description="返回结果条数（1-30），默认 5")


def _search_issues(query: str, *, per_page: int = 5, **kwargs) -> str:
    """搜索GitHub Issues"""
    token = get_tool_credential("GITHUB_ACCESS_TOKEN")
    headers = {}
    if token:
        headers["Authorization"] = f"token {token}"

    url = "https://api.github.com/search/issues"
    params = {
        "q": query,
        "sort": "updated",
        "order": "desc",
        "per_page": max(1, min(int(per_page or 5), 30)),
    }

    try:
        response = requests.get(url, headers=headers, params=params, timeout=10)
        response.raise_for_status()
        data = response.json()

        items = data.get("items", [])
        if not items:
            return "未找到相关Issue"

        results = []
        for issue in items:
            results.append(
                f"标题：{issue.get('title', 'N/A')}\n"
                f"仓库：{issue.get('repository_url', 'N/A').split('/')[-2:]}\n"
                f"状态：{issue.get('state', 'N/A')}\n"
                f"创建时间：{issue.get('created_at', 'N/A')}\n"
                f"链接：{issue.get('html_url', 'N/A')}\n"
            )

        return "\n---\n".join(results)
    except Exception as e:
        return f"搜索Issue时出错：{str(e)}"


@add_attribute("args_schema", GitHubIssueSearchArgsSchema)
def github_issue_search(**kwargs) -> StructuredTool:
    """GitHub Issue搜索工具"""
    return StructuredTool.from_function(
        func=_search_issues,
        name="github_issue_search",
        description="搜索GitHub上的Issues和Pull Requests。输入应该是搜索关键词。",
        args_schema=GitHubIssueSearchArgsSchema,
    )
