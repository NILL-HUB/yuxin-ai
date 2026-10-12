from datetime import UTC, datetime, timezone, timedelta
from typing import Any
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


class CurrentTimeInput(BaseModel):
    """获取当前时间工具的输入模型"""
    timezone_offset: int | None = Field(
        default=None,
        description="目标时区相对 UTC 的偏移小时数（-12 ~ 14）；不传则使用系统业务时区（管理员在全局控制配置中设定）",
    )


class CurrentTimeTool(BaseTool):
    """获取当前时间的工具，默认使用系统业务时区，支持时区转换"""
    name: str = "current_time"
    description: str = (
        "获取当前系统时间。默认返回系统业务时区（与定时任务调度时区一致）的时间，"
        "可通过 timezone_offset 参数指定其他时区。"
        "返回格式为 'YYYY-MM-DD HH:MM:SS TZ'，同时附带 UTC 时间用于校验。"
    )
    args_schema: type[BaseModel] = CurrentTimeInput

    def _run(self, timezone_offset: int | None = None, **kwargs: Any) -> str:
        """获取当前时间：默认业务时区（单一权威见 business_time），支持显式时区偏移"""
        from internal.core.agent.business_time import business_utc_offset_hours

        # 默认时区取业务时区（admin runtime_limits → env → 内置默认），与定时任务调度同源；
        # 显式传参时按传入偏移（限制范围，避免非法输入）
        offset = (
            business_utc_offset_hours()
            if timezone_offset is None
            else max(-12, min(14, int(timezone_offset)))
        )
        utc_now = datetime.now(UTC)
        target_tz = timezone(timedelta(hours=offset))
        local_now = utc_now.astimezone(target_tz)

        # 生成时区标签（如 UTC+8、UTC-4）
        tz_label = f"UTC{'+' if offset >= 0 else ''}{offset}"

        # 返回本地时间和 UTC 时间，供 LLM 准确呈现
        return (
            f"本地时间({tz_label}): {local_now.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"UTC时间: {utc_now.strftime('%Y-%m-%d %H:%M:%S')} UTC"
        )

    async def _arun(self, timezone_offset: int | None = None, **kwargs: Any) -> str:
        """异步获取当前时间"""
        return self._run(timezone_offset=timezone_offset, **kwargs)


def current_time(**kwargs: Any) -> BaseTool:
    """工厂函数：返回获取当前时间的 LangChain 工具"""
    return CurrentTimeTool()
