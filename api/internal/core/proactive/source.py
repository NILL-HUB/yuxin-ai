"""主动式事件源注册表（单一目录，不做动态插件加载）。

新增事件源的固定动作：
1. 在 ``ProactiveEventService`` 增加一个构建事件并调用 ``ingest`` 的方法；
2. 在 ``_register_sources`` 注册 ``kind -> handler``；
3. 调用方统一走 ``run_source(kind, **kwargs)``，不再直接 import 具体方法。

这样新增源不需要改 ``ingest`` 主链路，也不会出现「方法只被测试引用」的孤儿。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from internal.exception import FailException


@dataclass(frozen=True)
class ProactiveSource:
    kind: str
    description: str
    handler: Callable[..., Any]
    pull: bool = False
    default_priority: str = "normal"


class ProactiveSourceRegistry:
    def __init__(self) -> None:
        self._sources: dict[str, ProactiveSource] = {}

    def register(self, source: ProactiveSource) -> None:
        if not source.kind:
            raise ValueError("source kind 不能为空")
        if source.kind in self._sources:
            raise ValueError(f"重复注册主动事件源: {source.kind}")
        self._sources[source.kind] = source

    def get(self, kind: str) -> ProactiveSource:
        source = self._sources.get(str(kind or ""))
        if source is None:
            raise FailException(f"未知的主动事件源: {kind}")
        return source

    def kinds(self) -> list[str]:
        return sorted(self._sources)

    def describe(self) -> list[dict]:
        return [
            {
                "kind": source.kind,
                "description": source.description,
                "pull": source.pull,
                "default_priority": source.default_priority,
            }
            for source in self._sources.values()
        ]
