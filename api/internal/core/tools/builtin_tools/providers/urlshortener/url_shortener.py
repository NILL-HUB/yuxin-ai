"""短链接工具：统一返回信封（ok / message），错误可归因。

2026-12-04 产物链路审计发现的同族问题：与旧版 qrcode 完全同型——
成功时没有 `ok` 字段、失败时返回**纯文本**。纯文本结果会让：
① 模型无法稳定判断成败（只能靠读中文猜）；
② 错误缺少结构化字段，前端/日志无法归因。

注意：短链不是文件产物，**不应该**塞进 `artifacts`（那会让「产物」语义被稀释），
这里只统一信封，并把短链放进 `short_url` 供模型引用。
"""

import json
from typing import Any, Type

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from internal.lib import http_compat as requests
from internal.lib.helper import add_attribute


class URLShortenerArgsSchema(BaseModel):
    url: str = Field(description="需要缩短的长URL")


class URLShortenerTool(BaseTool):
    """短链接生成工具"""

    name: str = "url_shortener"
    description: str = "将长URL转换为短链接，方便分享"

    args_schema: Type[BaseModel] = URLShortenerArgsSchema

    def _run(self, *args: Any, **kwargs: Any) -> str:
        """生成短链接"""
        url = str(kwargs.get("url") or "").strip()
        if not url:
            return json.dumps(
                {"ok": False, "error": "请提供需要缩短的URL"}, ensure_ascii=False
            )
        if not url.startswith(("http://", "https://")):
            return json.dumps(
                {"ok": False, "error": "只支持 http/https 开头的链接"}, ensure_ascii=False
            )

        try:
            response = requests.post(
                "https://cleanuri.com/api/v1/shorten", data={"url": url}, timeout=10
            )
            response.raise_for_status()
            result_data = response.json()
        except Exception as exc:  # noqa: BLE001
            return json.dumps(
                {"ok": False, "error": f"短链接生成失败：{exc}"}, ensure_ascii=False
            )

        short_url = str((result_data or {}).get("result_url") or "").strip()
        if not short_url:
            return json.dumps(
                {
                    "ok": False,
                    "error": (
                        "短链接生成失败："
                        f"{(result_data or {}).get('error') or '服务未返回结果'}"
                    ),
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "ok": True,
                "original_url": url,
                "short_url": short_url,
                "message": f"短链接已生成：{short_url}",
            },
            ensure_ascii=False,
        )


@add_attribute("args_schema", URLShortenerArgsSchema)
def url_shortener(**kwargs) -> BaseTool:
    """获取短链接生成工具"""
    return URLShortenerTool()
