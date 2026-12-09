"""视频导演规范的注入条件与内容守卫。

## 为什么需要（2026-12-09 实测断链）

`_build_director_section` 只在「本轮工具池选中/近失含 `_VIDEO_TOOL_NAMES` 成员」时
注入导演规范。但 `_VIDEO_TOOL_NAMES` 长期只登记了 8 个老工具，**出片草稿链
（video_create_draft / get / edit / list / render draft，2026-10-15 新增）与
素材生成（video_generate / image_generate / bailian_video_generate）全部漏登记**。

后果：用户说「做一个 15 秒竖屏草稿，主题西湖」时，模型拿到的是草稿/生成工具，
`_VIDEO_TOOL_NAMES` 一个都不命中 → **导演规范根本不注入** → 模型没有
「先盘资产、先写脚本、按脚本选材、缺口才生成」的纪律，直接调
`video_generate`×4 + `image_generate`×4（250 秒，烧算力且素材未必用得上）。

本文件守住两件事：
1. 视频链路的核心工具必须都在 `_VIDEO_TOOL_NAMES` 里（漏一个 = 那条路径没有纪律）；
2. 导演规范的正文必须包含「先盘资产 → 写脚本 → 按脚本选材 → 缺口才生成」的顺序。
"""

from pathlib import Path

import yaml

from internal.service.assistant_agent_service import _VIDEO_TOOL_NAMES


class TestVideoToolNamesCoverage:
    @staticmethod
    def _draft_chain_tools() -> set[str]:
        """从 video_edit_tools 目录 yaml 读出全部工具名（含草稿链）。"""
        base = (
            Path(__file__).resolve().parents[3]
            / "internal"
            / "core"
            / "tools"
            / "builtin_tools"
            / "providers"
            / "video_edit_tools"
        )
        names: set[str] = set()
        for path in base.glob("*.yaml"):
            if path.name == "positions.yaml":
                continue
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except Exception:  # noqa: BLE001
                continue
            name = str(data.get("name") or "").strip()
            if name:
                names.add(name)
        return names

    def test_all_video_edit_tools_registered(self):
        """video_edit_tools 下每个工具都必须进 `_VIDEO_TOOL_NAMES`。

        漏登记 = 走该工具的轮次没有导演规范（模型不知道「先盘资产、先写脚本」）。
        """
        actual = self._draft_chain_tools()
        missing = sorted(actual - set(_VIDEO_TOOL_NAMES))
        assert not missing, (
            f"video_edit_tools 中未登记进 _VIDEO_TOOL_NAMES：{missing}。"
            "新增视频工具必须同步，否则相关轮次不会注入导演规范。"
        )

    def test_material_generation_tools_registered(self):
        """素材生成工具也必须在列——它们是「缺口才生成」纪律需要约束的对象。"""
        for name in ("video_generate", "image_generate", "bailian_video_generate"):
            assert name in _VIDEO_TOOL_NAMES, (
                f"{name} 未登记：用它生成的轮次拿不到「先生成素材是错的」这条纪律"
            )

    def test_draft_chain_explicitly_listed(self):
        """出片草稿链的点名断言（报错时比集合差更易读）。"""
        for name in (
            "video_create_draft",
            "video_get_draft",
            "video_edit_draft",
            "video_list_drafts",
            "video_render_draft",
        ):
            assert name in _VIDEO_TOOL_NAMES


class TestDirectorPromptOrder:
    """导演规范的**顺序**是产品要求（用户明确指出过），用测试钉住。"""

    @staticmethod
    def _content() -> str:
        path = (
            Path(__file__).resolve().parents[3]
            / "internal"
            / "core"
            / "prompts"
            / "system_prompts.yaml"
        )
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for item in data.get("prompts") or []:
            if item.get("key") == "short_video_director":
                return str(item.get("content") or "")
        return ""

    def test_prompt_exists(self):
        assert self._content().strip()

    def test_asset_inventory_comes_first(self):
        """第 0 步必须是「盘点已有资产」，且排在写脚本之前。"""
        content = self._content()
        assert "盘点已有资产" in content
        assert content.index("盘点已有资产") < content.index("先写脚本"), (
            "「先看用户手里有什么」必须在「写脚本」之前——跳过它就会凭空生成一堆用不上的素材"
        )

    def test_script_before_material_selection(self):
        content = self._content()
        assert content.index("先写脚本") < content.index("按脚本从已有资产里选材")

    def test_generation_is_last_resort(self):
        """生成必须明确是「确实缺」时的最后手段，且禁止先批量生成再拼。"""
        content = self._content()
        assert "最后手段" in content or "确实缺" in content
        assert "先批量生成一堆素材再回头拼" in content, (
            "必须显式禁止「先批量生成再拼」这个反模式（实测 250 秒烧了 4 次视频生成）"
        )

    def test_inventory_covers_kb_and_file_center(self):
        """盘点不只查知识库，也要看文件中心与平台作品。"""
        content = self._content()
        assert "list_knowledge_base_documents" in content
        assert "file_center" in content
