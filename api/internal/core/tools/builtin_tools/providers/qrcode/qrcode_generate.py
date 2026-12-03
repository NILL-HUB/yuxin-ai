import json
import urllib.parse
from typing import Any, Type

from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field

from internal.lib.helper import add_attribute

# 通过模块引用调用（`image_result.persist_and_build_result`）而不是 from-import：
# 单测需要替换成替身来验证「渲染地址被送去持久化」这一步，from-import 会让替身失效。
from .. import image_result

# 二维码渲染服务：只负责把文本渲染成 PNG，不承担持久化。
# 仓库没有二维码编码依赖（qrcode / segno 均未安装），为一个工具引入新依赖不划算；
# 关键差别是**图片会先下载并落库成平台产物**，用户拿到的是平台文件而不是第三方链接。
_QR_RENDER_ENDPOINT = "https://api.qrserver.com/v1/create-qr-code/"


class QRCodeArgsSchema(BaseModel):
    text: str = Field(description="需要生成二维码的文本内容，可以是URL、文本等")
    size: int = Field(default=200, description="二维码尺寸（像素），默认200")


class QRCodeTool(BaseTool):
    """二维码生成工具"""

    name: str = "qrcode_generate"
    description: str = "把文本/网址生成二维码图片，图片存进文件中心并直接在对话里展示"

    args_schema: Type[BaseModel] = QRCodeArgsSchema
    # 由运行时挂载点注入（build_builtin_tool 按签名注入）；模型不可见。
    # 没有它，产物只能存成裸对象、拿不到 UploadFile 的 id，也就无法进文件中心/知识库。
    account_id: str = ""

    def _run(self, *args: Any, **kwargs: Any) -> str:
        """生成二维码，按统一图片回传约定返回产物。

        2026-12-04 AB 实测缺陷：原实现只把第三方渲染 API 的地址拼进 JSON 返回，
        既没落库、也没有 `ok=true` + `artifacts` 结构，前端因此**看不到任何图片**；
        用户只看到「二维码已经生成好了，扫一下就能打开」，界面上却没有二维码。
        这里改为先下载图片、持久化到平台存储，再走 `persist_and_build_result` 上报。
        """
        text = str(kwargs.get("text") or "").strip()
        if not text:
            return json.dumps(
                {"ok": False, "error": "请提供需要生成二维码的文本内容"}, ensure_ascii=False
            )

        try:
            size = int(kwargs.get("size") or 200)
        except (TypeError, ValueError):
            size = 200
        size = max(64, min(size, 1024))

        qr_url = (
            f"{_QR_RENDER_ENDPOINT}?size={size}x{size}"
            f"&data={urllib.parse.quote(text)}"
        )

        try:
            # 统一持久化入口：下载 → 落平台存储 → 带 id 的 artifact。
            # 落库失败时该入口自行回退为原始地址，仍保证用户能拿到图。
            return image_result.persist_and_build_result(
                [qr_url],
                source="qrcode_generate",
                message="二维码已生成，可直接查看或下载。",
                account_id=str(self.account_id or "").strip() or None,
            )
        except Exception as exc:  # noqa: BLE001
            return json.dumps(
                {"ok": False, "error": f"二维码生成失败：{exc}"}, ensure_ascii=False
            )


@add_attribute("args_schema", QRCodeArgsSchema)
def qrcode_generate(**kwargs) -> BaseTool:
    """获取二维码生成工具。

    `account_id` 必须透传给实例：build_builtin_tool 只在工厂签名能接收时才注入，
    丢掉它会让产物只存裸对象、拿不到 file_id（无法进文件中心/知识库）。
    """
    account_id = str(kwargs.get("account_id") or "").strip()
    return QRCodeTool(account_id=account_id)
