"""结构性守卫：主入口 payload 白名单必须覆盖 schema 声明的全部字段。

## 为什么需要（2026-12-05 审计的核心教训）

本次审计在**主入口链路**发现 3 个「白名单丢字段」缺陷，全部是同一模式：

| 字段 | schema | 前端 | 白名单 | 下游消费 | 结果 |
|---|---|---|---|---|---|
| `file_urls` | ✅ | ✅ | ❌ | ✅ | 文档附件全部失效 |
| `checkpoint_thread_id` | — | — | ❌ | ✅ | 续跑退化成新会话 |
| `attachment_notes` | — | ❌ | — | ✅ | 前端零消费 |

**共同特征**：新字段加进了 schema、前端也在发、下游也实现了消费，
唯独**中间层白名单没跟着改**——而这类缺陷：

- 逃得过 lint / 类型检查（Python dict 无字段约束）
- 逃得过单测（单测习惯直接构造 req，绕过了 HTTP 层）
- 逃得过手工测试（上传成功、消息里有附件，看起来一切正常）

## 守卫口径

`schema 声明的字段集` 必须 ⊆ `task_payload 白名单字段集`。

漏一个就失败，并把缺失字段名打印出来——这样「加字段忘了改白名单」
会立刻 CI 红灯，而不是等用户发现功能静默失效。

## 为什么比对 schema 而不是前端

schema 是**后端契约的单一事实源**（`assistant_agent_schema.AssistantAgentChat`）。
前端可能因为历史原因漏发某个字段，但那不影响后端白名单必须完整——
白名单的作用是「schema 允许什么就透传什么」，用它自己的契约做基准最严谨。
"""

from __future__ import annotations

import ast
import inspect
import re

import pytest


def _schema_field_names() -> set[str]:
    """从 `AssistantAgentChat` 提取全部字段名。

    ⚠️ 不能用 `vars(cls)`：类属性是 `unset` 描述符（WTForms 的 Form 元类
    把字段实例挂在实例的 `_fields` 上），`getattr(value, "name")` 会返回空。
    正确入口是实例化后的 `form._fields`（实测含全部 9 个字段）。
    """
    from internal.schema.assistant_agent_schema import AssistantAgentChat

    form = AssistantAgentChat()
    return set(getattr(form, "_fields", {}).keys())


def _task_payload_whitelist() -> set[str]:
    """从 `_create_chat_run` 提取 `task_payload` 字典的字面量键集。"""
    from app.http import schedule_assistant_routes as mod

    source = inspect.getsource(mod)
    fn_start = source.find("async def _create_chat_run")
    assert fn_start > 0, "未找到 _create_chat_run"
    fn_end = source.find("\nasync def ", fn_start + 10)
    body = source[fn_start: fn_end if fn_end > 0 else len(source)]

    # 用 ast 解析该函数，找 task_payload = {...} 的 key 集合
    tree = ast.parse(body.replace("async def _create_chat_run", "def _create_chat_run", 1))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "task_payload" in targets and isinstance(node.value, ast.Dict):
                keys = {
                    k.value for k in node.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                }
                return keys
    raise AssertionError("_create_chat_run 里未找到 task_payload 字典字面量")


class TestPayloadWhitelistCoversSchema:
    """主入口白名单必须覆盖 schema 的全部字段。"""

    def test_no_schema_field_dropped_by_whitelist(self):
        schema_fields = _schema_field_names()
        whitelist = _task_payload_whitelist()

        assert schema_fields, "未从 schema 提取到任何字段（守卫本身失效，先修 _schema_field_names）"

        missing = sorted(schema_fields - whitelist)
        assert not missing, (
            f"这些 schema 字段没进 task_payload 白名单：{missing}\n"
            "症状：前端发了、下游也实现了消费，但中间层静默丢弃 → 功能看似正常实则失效。\n"
            "修复：在 _create_chat_run 的 task_payload 里补上对应字段的透传。\n"
            "历史案例：file_urls（文档附件全部失效）"
        )

    def test_whitelist_has_no_unknown_keys(self):
        """反向：白名单里也不该有 schema 没声明的字段（可能是拼写错误）。"""
        schema_fields = _schema_field_names()
        whitelist = _task_payload_whitelist()
        # 这些是**内部派发字段**，不属于用户请求体，允许只存在于白名单
        allowed_internal = {"checkpoint_thread_id", "resume", "new_conversation"}

        unknown = sorted(whitelist - schema_fields - allowed_internal)
        assert not unknown, (
            f"白名单里有 schema 未声明的字段：{unknown}——"
            "可能是拼写错误（如 image_url 少个 s），会静默变成 None。"
            "若确实是内部派发字段，加进 allowed_internal 并注释原因。"
        )


class TestSchemaFieldsHaveDownstreamConsumer:
    """schema 声明的字段必须真的被下游读取（防止「声明了但没人用」）。

    这是上一条的补充：白名单覆盖了，但如果下游从来不读，字段也是死的。
    当前口径：在 `assistant_agent_service` 里搜 `req.<field>` 或
    `getattr(req, "<field>"`，至少命中一次。
    """

    #: 允许「声明了但服务层不直接读」的字段（由路由/任务层消费）
    CONSUMED_OUTSIDE_SERVICE = {
        "new_conversation",   # chat() 内部读，但用 getattr(req, "new_conversation")
        "reasoning_effort",   # chat() 内部读，同样 getattr
    }

    def test_each_field_referenced_downstream(self):
        """每个 schema 字段必须真的被读取（防止「声明了但没人用」）。

        ⚠️ 读取点可能在两个地方（2026-12-05 重构后）：
        1. `assistant_agent_service`（主链路的直接消费）
        2. `internal/core/agent/attachment_context.py`（附件字段的统一入口，
           主链路/应用调试/公开应用三个入口共用）

        只查 service 会把已搬迁到共享模块的字段误判为死字段。
        """
        from internal.core.agent import attachment_context as ctx_mod
        from internal.service import assistant_agent_service as svc_mod

        sources = (inspect.getsource(svc_mod), inspect.getsource(ctx_mod))
        schema_fields = _schema_field_names()

        missing = []
        for field in sorted(schema_fields):
            if field in self.CONSUMED_OUTSIDE_SERVICE:
                continue
            found = False
            for src in sources:
                # 三种形态都认：req.field / .field.data / _field_data(req, "field"
                if re.search(rf'req\.{re.escape(field)}\b', src):
                    found = True
                    break
                if re.search(rf'getattr\(req,\s*"{re.escape(field)}"', src):
                    found = True
                    break
                if re.search(rf'_field_data\(req,\s*"{re.escape(field)}"', src):
                    found = True
                    break
            if not found:
                missing.append(field)

        assert not missing, (
            f"这些 schema 字段在 assistant_agent_service 与 attachment_context 里"
            f"都从未被读取：{missing}\n"
            "它们现在是死字段（前端发了也没用）。要么补上消费逻辑，"
            "要么从 schema 删掉，不要留着误导。"
        )
