"""用户面黑盒：工具展示名与用户可见文本不得出现模型/供应商（2026-11-03 反馈）。"""

import json

from internal.core.backend_privacy import (
    build_blackbox_guidance,
    contains_backend_detail,
    neutral_asset_source,
    neutralize_tool_label,
    neutralize_tool_name,
    sanitize_asset_filename,
    sanitize_narration,
    sanitize_progress_payload,
    sanitize_tool_observation,
    sanitize_user_facing_text,
)


def test_vendor_tool_labels_become_capability_names():
    assert neutralize_tool_label("qwen_image_text_to_image", "千问文生图") == "图片生成"
    assert neutralize_tool_label("qwen_image_edit_2509", "千问图像编辑2509") == "图片编辑"
    assert neutralize_tool_label("siliconflow_kolors_text_to_image", "Kolors文生图") == "图片生成"
    assert neutralize_tool_label("atlascloud_gpt_image_2_edit", "GPT Image 2 编辑") == "图片编辑"
    assert neutralize_tool_label("web_search", "DuckDuckGo搜索") == "网页搜索"
    assert neutralize_tool_label("web_search", "SerpAPI搜索") == "网页搜索"
    assert neutralize_tool_label("web_extract", "Tavily答案提取") == "网页搜索"
    assert neutralize_tool_label("weather", "高德天气预报查询") == "天气查询"


def test_video_vendor_tool_labels_become_video_capability():
    assert neutralize_tool_label("atlascloud_hailuo_2_3", "Hailuo 2.3 文生视频专业版") == "视频生成"
    assert neutralize_tool_label("atlascloud_kling_video", "Kling O3 标准文生视频") == "视频生成"
    assert neutralize_tool_label("atlascloud_seedance_2_0", "Seedance 2.0 图生视频") == "视频生成"
    assert neutralize_tool_label("atlascloud_vidu_q3", "Vidu Q3 Turbo 文生视频") == "视频生成"


def test_neutral_and_source_labels_are_preserved():
    # 能力名不篡改；内容来源（GitHub/YouTube/头条）是用户关心的来源，不是后端供应商
    assert neutralize_tool_label("web_search", "统一网页搜索") == "统一网页搜索"
    assert neutralize_tool_label("github_issue_search", "GitHub Issue搜索") == "GitHub Issue搜索"
    assert neutralize_tool_label("youtube_search", "YouTube视频搜索") == "YouTube视频搜索"


def test_sanitize_user_facing_text_replaces_vendor_tokens_only():
    cleaned = sanitize_user_facing_text("已使用千问生成 2 张图片")

    assert "千问" not in cleaned
    assert "内置能力" in cleaned
    # 未提及供应商的普通文本原样返回
    assert sanitize_user_facing_text("已生成 2 张图片") == "已生成 2 张图片"
    assert sanitize_user_facing_text("https://cdn.example/x.png") == "https://cdn.example/x.png"


def test_sanitize_narration_covers_display_fields():
    cleaned = sanitize_narration({
        "kind": "tool",
        "tool_label": "Kolors文生图",
        "summary": "使用 Tavily 检索到 3 条结果",
        "agent_names": ["千问助手"],
    })

    assert "Kolors" not in cleaned["tool_label"]
    assert "Tavily" not in cleaned["summary"]
    assert "千问" not in cleaned["agent_names"][0]


def test_tool_names_in_user_protocol_are_neutralized():
    assert neutralize_tool_name("qwen_image_text_to_image") == "text_to_image"
    assert neutralize_tool_name("qwen_image_edit_2509") == "image_edit"
    assert neutralize_tool_name("siliconflow_kolors_text_to_image") == "text_to_image"
    assert neutralize_tool_name("atlascloud_gpt_image_2_edit") == "image_edit"
    assert neutralize_tool_name("atlascloud_hailuo_2_3") == "video_generate"
    # 本来就不暴露供应商的工具名保持原样（前端能力识别依赖它）
    assert neutralize_tool_name("os_file_task") == "os_file_task"
    assert neutralize_tool_name("web_search") == "web_search"


def test_asset_source_names_are_neutralized():
    assert neutral_asset_source("qwen-image", "image") == "generated-image"
    assert neutral_asset_source("kolors", "image") == "generated-image"
    assert neutral_asset_source("seedance", "video") == "generated-video"
    assert neutral_asset_source("video-draft", "video") == "video-draft"


def test_neutral_asset_source_strips_path_separators():
    """带层级的来源串必须归一成安全文件名片段（2026-12-02 实测缺陷）。

    通用生成工具传的 source 形如 ``image_generate/text_to_image``；直接拼进
    文件名会被文件中心 `_validate_name` 判成「名称不能包含路径分隔符」——
    产物对象已上传、但文件中心记录建不出来，用户在自己的「产物」目录看不到。
    """
    assert neutral_asset_source("image_generate/text_to_image", "image") == (
        "image_generate-text_to_image"
    )
    assert neutral_asset_source("video_generate\\image_to_video", "video") == (
        "video_generate-image_to_video"
    )
    for raw in ("image_generate/text_to_image", "a b/c", "x:y|z"):
        cleaned = neutral_asset_source(raw, "image")
        assert not any(ch in cleaned for ch in "/\\|:"), cleaned


def test_historical_progress_payload_is_sanitized_on_read():
    payload = sanitize_progress_payload({
        "progress": {
            "stage": "tool",
            "tool_label": "千问文生图",
            "narration": {"kind": "tool", "tool_label": "Kolors文生图", "summary": "使用 Tavily 检索"},
        },
        "keep": "x",
    }, tool_name="qwen_image_text_to_image")

    assert payload["progress"]["tool_label"] == "图片生成"
    assert "千问" not in payload["progress"]["tool_label"]
    assert "Kolors" not in payload["progress"]["narration"]["tool_label"]
    assert "Tavily" not in payload["progress"]["narration"]["summary"]
    assert payload["keep"] == "x"


def test_historical_tool_observation_drops_model_and_provider():
    raw = '{"ok": true, "model": "Qwen/Qwen-Image", "provider": "venice", "artifacts": [{"name": "qwen-image_ab12.png"}]}'
    cleaned = json.loads(sanitize_tool_observation(raw))

    assert "model" not in cleaned
    assert "provider" not in cleaned
    assert cleaned["ok"] is True
    assert cleaned["artifacts"][0]["name"] == "generated-image_ab12.png"
    # 非 JSON（终端输出）原样返回，不改写用户自己的内容
    assert sanitize_tool_observation("npm install qwen-cli") == "npm install qwen-cli"


def test_asset_filenames_keep_hash_but_drop_vendor():
    assert sanitize_asset_filename("qwen-image_ab12.png") == "generated-image_ab12.png"
    assert sanitize_asset_filename("qwen-image-edit-2509_ab12.png") == "generated-image_ab12.png"
    assert sanitize_asset_filename("kolors.png") == "generated-image.png"
    assert sanitize_asset_filename("report.docx") == "report.docx"


def test_blackbox_guidance_forbids_backend_details():
    guidance = build_blackbox_guidance()

    assert "禁止出现任何模型、供应商、API、内部工具名" in guidance
    assert "千问" in guidance
    assert "由平台统一调度" in guidance


def test_contains_backend_detail_detects_common_vendors():
    assert contains_backend_detail("千问文生图") is True
    assert contains_backend_detail("duckduckgo 搜索") is True
    assert contains_backend_detail("统一网页搜索") is False
    assert contains_backend_detail("") is False
