"""工具结果图片 URL 提取（视觉闭环唯一入口）测试。"""

import json

from internal.lib.tool_result_images import extract_tool_result_image_urls


def test_extract_from_artifacts_json_strips_trailing_chars():
    sample = json.dumps(
        {
            "ok": True,
            "artifacts": [
                {
                    "name": "generated-image_x.png",
                    "url": "https://cdn.example.com/generated-images/a.png?q-sign=1&sig=abc",
                }
            ],
        },
        ensure_ascii=False,
    )
    urls = extract_tool_result_image_urls(sample, limit=2)
    assert urls == ["https://cdn.example.com/generated-images/a.png?q-sign=1&sig=abc"]


def test_extract_markdown_and_structured_keys():
    markdown = "结果如下：\n![图](https://cdn.example.com/a.webp?x=1)\n"
    assert extract_tool_result_image_urls(markdown, limit=2) == ["https://cdn.example.com/a.webp?x=1"]

    structured = {"image_urls": ["https://cdn.example.com/b.png"]}
    assert extract_tool_result_image_urls(json.dumps(structured), limit=2) == [
        "https://cdn.example.com/b.png"
    ]


def test_extract_respects_limit_and_dedupes():
    payload = {
        "image_urls": [
            "https://cdn.example.com/1.png",
            "https://cdn.example.com/1.png",
            "https://cdn.example.com/2.png",
        ]
    }
    assert extract_tool_result_image_urls(json.dumps(payload), limit=1) == [
        "https://cdn.example.com/1.png"
    ]


def test_extract_ignores_non_http_and_zero_limit():
    assert extract_tool_result_image_urls('{"image_url": "data:image/png;base64,AA"}', limit=2) == []
    assert extract_tool_result_image_urls("https://cdn.example.com/a.png", limit=0) == []
