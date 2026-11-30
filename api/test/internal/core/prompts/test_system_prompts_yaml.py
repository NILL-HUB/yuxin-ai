"""system_prompts.yaml 内容契约：首页助手提示词必须含 observe-act 电脑控制协议。"""
from pathlib import Path

import internal.core
import pytest
import yaml


def _prompt_content(key: str) -> str:
    path = Path(internal.core.__file__).parent / "prompts" / "system_prompts.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for item in data.get("prompts") or []:
        if item.get("key") == key:
            return str(item.get("content") or "")
    raise AssertionError(f"{key} 未在 system_prompts.yaml 登记")


@pytest.mark.parametrize(
    "relative",
    ["prompts/system_prompts.yaml"],
)
def test_prompt_yaml_parses_and_has_entries(relative: str):
    """YAML 必须可被 safe_load 解析且条目非空。

    ## 为什么单列这条（2026-11-30 生产回归）

    修改提示词时把一段续行的 8 空格缩进丢了，续行变成顶格 →
    ``yaml.safe_load`` 抛 ScannerError → ``SystemPromptLibraryService``
    捕获异常后「跳过 seed」并**回退默认值**。

    后果不是某一条规则失效，而是**整份系统提示词全部失效**（实时信息底线、
    破坏性操作确认、文件交付硬约束等一起消失），而日志只有一行 WARNING。

    原来的内容断言测试在这个场景下也会失败，但报的是「xxx 未在 yaml 登记」，
    看起来像「漏了一条 prompt」，掩盖了真正原因（文件语法损坏）。
    这里先单独把「文件本身能不能解析」锁死，报错信息直指行号。
    """
    path = Path(internal.core.__file__).parent / relative
    raw = path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:  # noqa: BLE001 - 需要原始行号信息
        pytest.fail(
            f"{relative} 不是合法 YAML，整份系统提示词会回退默认值。\n"
            f"常见原因：多行续行的缩进丢失（改提示词时最容易犯）。\n原始错误：{exc}"
        )
    assert isinstance(data, dict), f"{relative} 顶层应为字典"
    prompts = data.get("prompts")
    assert isinstance(prompts, list) and prompts, f"{relative} 的 prompts 列表为空"
    for item in prompts:
        assert str(item.get("key") or "").strip(), "存在缺少 key 的 prompt 条目"
        assert str(item.get("content") or "").strip(), (
            f"prompt {item.get('key')} 的 content 为空"
        )


def _preset_content() -> str:
    return _prompt_content("assistant_agent_markdown_preset")


def test_assistant_preset_contains_observe_act_protocol():
    content = _preset_content()
    for token in (
        "capture",
        "element_index",
        "元素树",
        "escalation",
        "vision_analyze",
        "return_base64",
    ):
        assert token in content, f"observe-act 规则缺少 token: {token}"


def test_assistant_preset_keeps_existing_tool_rules():
    content = _preset_content()
    assert "os_file_task" in content
    assert "os_recycle_bin" in content


def test_freshness_policy_requires_search_before_answering():
    """实时信息规范必须明确“先检索、失败不编造”，防止旧闻冒充新闻。"""
    content = _prompt_content("freshness_policy")
    for token in ("web_search", "必须先调用", "检索失败", "不要编造"):
        assert token in content, f"实时信息规范缺少 token: {token}"
