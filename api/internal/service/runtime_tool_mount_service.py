from dataclasses import dataclass

from internal.entity.runtime_tool_entity import RuntimeToolDescriptor


@dataclass
class RuntimeToolMountService:
    def mount_tools(
        self,
        *,
        selected_tools: list[RuntimeToolDescriptor],
        prebound_tools: list[RuntimeToolDescriptor],
        account_id: str,
        agent_id: str,
        request_id: str,
        max_tool_count: int,
    ) -> dict:
        merged_tools = []
        seen_runtime_names = set()
        for tool in [*selected_tools, *prebound_tools]:
            if tool.runtime_name in seen_runtime_names:
                continue
            seen_runtime_names.add(tool.runtime_name)
            merged_tools.append(tool)

        mounted_tools = merged_tools[:max_tool_count]
        hidden_tools = [
            {
                "tool_id": tool.tool_id,
                "runtime_name": tool.runtime_name,
                "reason": "max_tool_count_exceeded",
            }
            for tool in merged_tools[max_tool_count:]
        ]
        # 输出按 runtime_name 稳定排序：工具集合不变时，`tools` 参数的序列化结果
        # 逐字节一致，provider 的前缀缓存才能复用工具块（顺序随 query 变化会整段失效）。
        # 截断仍按「selected → prebound」的原有优先级，不改变可见工具集合。
        mounted_tools = sorted(mounted_tools, key=lambda tool: tool.runtime_name)
        hidden_tools = sorted(hidden_tools, key=lambda tool: tool["runtime_name"])
        return {
            "mounted_tools": mounted_tools,
            "hidden_tools": hidden_tools,
            "audit_context": {
                "account_id": account_id,
                "agent_id": agent_id,
                "request_id": request_id,
                "mounted_tool_count": len(mounted_tools),
                "mounted_runtime_names": [tool.runtime_name for tool in mounted_tools],
            },
        }

    @staticmethod
    def get_mounted_tool(
        mounted_tools: list[RuntimeToolDescriptor], runtime_name: str
    ) -> RuntimeToolDescriptor | None:
        for tool in mounted_tools:
            if tool.runtime_name == runtime_name:
                return tool
        return None
