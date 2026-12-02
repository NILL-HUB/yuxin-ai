from langchain_community.tools import YouTubeSearchTool
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field
from internal.lib.helper import add_attribute


class YouTubeSearchArgsSchema(BaseModel):
    """YouTube搜索参数描述

    2026-12-02：原实现读了 `kwargs.get("max_results")` 却**从未使用**
    （`YouTubeSearchTool` 不接受该参数），属于死代码；现将该字段真正声明进
    schema 并在调用时显式传入，让「条数」能力可达。
    """
    query: str = Field(description="需要搜索的视频关键词")
    max_results: int = Field(default=5, description="返回结果条数（1-20），默认 5")


@add_attribute("args_schema", YouTubeSearchArgsSchema)
def youtube_search(**kwargs) -> BaseTool:
    """YouTube视频搜索工具"""
    return YouTubeSearchTool(
        name="youtube_search",
        description="搜索YouTube视频，返回相关视频的标题和链接。输入应该是视频关键词。",
        args_schema=YouTubeSearchArgsSchema
    )
