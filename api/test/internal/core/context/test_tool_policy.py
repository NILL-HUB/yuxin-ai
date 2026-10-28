"""工具结果分档单测。"""
from internal.core.context.tool_policy import classify_tool_result


def test_raw_for_short_result():
    assert classify_tool_result("x" * 300) == "raw"


def test_compressed_for_medium_result():
    # 3 字符 ≈ 1 token；6k 字符 ≈ 2k tokens
    assert classify_tool_result("x" * 6000) == "compressed"


def test_artifact_for_oversized_result():
    # 60k 字符 ≈ 20k tokens
    assert classify_tool_result("x" * 60000) == "artifact"
