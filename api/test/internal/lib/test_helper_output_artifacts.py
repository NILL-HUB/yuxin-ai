"""产物提取的工具语义边界：读取类工具的历史文件不得当成本轮产物。

回归背景（2026-11-12 实测）：用户让 Agent 写周报邮件，Agent 调用 `file_center`
（op=recent/list）与 `os_terminal`（ls/dir）查历史记录；工具返回的历史文件列表里
含 10 张旧图片 URL，最终消息的 `answer_parts` 出现「生成图片 1..10」。
根因是 `extract_output_artifacts` 的第三兜底（裸图片 URL 扫描）对**所有工具**生效。
"""
import json
from types import SimpleNamespace

import pytest

from internal.lib.helper import _is_generation_tool, extract_output_artifacts


def _thought(*, tool, observation="", tool_input=None, thought=""):
    return SimpleNamespace(
        id="thought-1",
        event="agent_action",
        thought=thought,
        observation=observation,
        tool=tool,
        tool_input=tool_input or {},
    )


# ── 读取类工具：历史 URL 不得进入产物 ────────────────────────────────────────


def test_file_center_recent_items_do_not_become_artifacts():
    """file_center op=recent 的 items[].url 是历史产物，不是本轮生成。"""
    items = [
        {
            "entry_id": f"entry-{index}",
            "upload_file_id": f"file-{index}",
            "name": f"旧图-{index}.png",
            "url": f"https://cos.example.com/2026/11/02/generated-images/old-{index}.png",
            "source": "artifact",
        }
        for index in range(1, 11)
    ]
    observation = json.dumps({"ok": True, "items": items}, ensure_ascii=False)

    artifacts = extract_output_artifacts([_thought(tool="file_center", observation=observation)])

    assert artifacts == []


def test_os_terminal_stdout_image_urls_do_not_become_artifacts():
    """os_terminal 的 ls/dir 输出里出现的图片路径只是被列出的历史文件。"""
    observation = (
        '{"ok": true, "exit_code": 0, "stdout": "2026-11-02/\\n'
        'generated-images/a.png\\ngenerated-images/b.jpg\\n'
        'artifacts/c.webp\\n"}'
    )

    artifacts = extract_output_artifacts([_thought(tool="os_terminal", observation=observation)])

    assert artifacts == []


@pytest.mark.parametrize(
    "tool",
    [
        "file_center",
        "os_terminal",
        "read_document",
        "list_knowledge_base_documents",
        "list_recycle_bin_items",
        "video_analyze",
        "video_get_draft",
        "video_asset_clean",
        "vision_analyze",
        "skill__image-vision__recognize_image",
        "execute_code",
    ],
)
def test_reading_tools_are_not_generation_tools(tool):
    assert _is_generation_tool(tool) is False


# ── 生成类工具：纯文本 URL 仍要被提取（既有行为不变） ──────────────────────


def test_generation_tool_plain_text_image_url_is_extracted():
    observation = "✓ 成功生成图像\n图片 1:\n  URL: https://cdn.example.com/generated-1.png\n"

    artifacts = extract_output_artifacts(
        [_thought(tool="qwen_image_text_to_image", observation=observation)]
    )

    assert [artifact["url"] for artifact in artifacts] == [
        "https://cdn.example.com/generated-1.png"
    ]
    assert artifacts[0]["name"] == "生成图片"
    assert artifacts[0]["extension"] == "png"


def test_render_draft_generation_tool_still_extracts_inline_images():
    """`draft` 是整理动作词，但 `render` 是生成动作词，生成语义优先。"""
    observation = "渲染完成：https://cdn.example.com/cover-preview.png"

    artifacts = extract_output_artifacts(
        [_thought(tool="video_render_draft", observation=observation)]
    )

    assert [artifact["url"] for artifact in artifacts] == [
        "https://cdn.example.com/cover-preview.png"
    ]


@pytest.mark.parametrize(
    "tool",
    [
        "qwen_image_text_to_image",
        "qwen_image_edit",
        "atlascloud_gpt_image_2_text_to_image",
        "atlascloud_seedance_2_0_text_to_video",
        "atlascloud_hailuo_2_3_t2v_pro",
        "bailian_video_generate",
        "siliconflow_kolors_text_to_image",
        "stability_text_to_image",
        "video_render_draft",
        "render_video",
        "create_talking_video",
        "document_poster",
        "qrcode_generate",
    ],
)
def test_generation_tools_are_recognized(tool):
    assert _is_generation_tool(tool) is True


# ── 显式产物：对所有工具生效（读取类工具也可显式声明） ──────────────────────


def test_explicit_tool_input_artifact_works_for_reading_tool():
    thought = _thought(
        tool="file_center",
        tool_input={"artifact": {"name": "导出结果", "url": "https://cdn.example.com/out.pdf"}},
    )

    artifacts = extract_output_artifacts([thought])

    assert artifacts[0]["url"] == "https://cdn.example.com/out.pdf"
    assert artifacts[0]["name"] == "导出结果"


def test_explicit_observation_artifacts_work_for_reading_tool():
    observation = (
        '{"ok": true, "artifacts": ['
        '{"name": "截图.png", "url": "https://cdn.example.com/shot.png"}'
        "]}"
    )

    artifacts = extract_output_artifacts([_thought(tool="os_terminal", observation=observation)])

    assert [artifact["url"] for artifact in artifacts] == [
        "https://cdn.example.com/shot.png"
    ]
