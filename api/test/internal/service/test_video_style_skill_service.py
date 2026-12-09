"""内容风格 → 可复用 Skill 的沉淀（2026-12-09 核心改造）。

## 背景

用户指出：「学习风格的本质是先让小钰去某账号上学习视频的内容风格和剪辑节奏，
然后沉淀成一份用户的内容风格 skills，然后在给出主题内容开始创作的时候根据这个
skills 做内容……而原来把这份 skills 的内容提成了系统提示词，每次都让模型重头
去跑一遍，这才是核心缺陷。」

本组用例守住：
1. `source_key` 稳定可推导（同账号重复学习必须命中同一行 → upsert 更新，不新建）；
2. 正文是**可直接照做的应用指南**：硬参数已换算（不是原始指标）、要包含结构模板、
   参考素材 document_id、边界；
3. 指纹含中英双语触发词（换说法也能召回）与边界（排除误命中）。
"""

import pytest

from internal.service.video_style_skill_service import (
    STYLE_SKILL_CATEGORY,
    STYLE_SKILL_PREFIX,
    build_style_skill_fingerprint,
    build_style_skill_readme,
    derive_style_source_key,
)

_PROFILE = {
    "source": "https://xhslink.com/o/rYJIKxPWeG",
    "sample_count": 3,
    "rhythm": {
        "avg_shot_sec": 2.8,
        "cut_density": "快剪",
        "shot_count_range": [8, 12],
        "avg_video_sec": 22.5,
    },
    "format": {"aspect": "9:16", "fps": 30},
    "audio": {"loudness_lufs": -14.2},
    "samples": [
        {"document_id": "doc-1", "name": "作品1", "duration": 21.0, "avg_shot_sec": 2.7},
        {"document_id": "doc-2", "name": "作品2", "duration": 23.0, "avg_shot_sec": 2.9},
    ],
    "reference_documents": [
        {"document_id": "doc-1", "name": "作品1"},
        {"document_id": "doc-2", "name": "作品2"},
    ],
}


class TestSourceKey:
    def test_ascii_name_is_slugified(self):
        key = derive_style_source_key(owner_name="Yuxin XHS")
        assert key == f"{STYLE_SKILL_PREFIX}yuxin_xhs"

    def test_same_account_is_stable(self):
        """同账号重复学习必须得到同一 key（否则会建出 N 个重复技能）。"""
        a = derive_style_source_key(owner_name="钰见我的小红书", source_link="https://x/1")
        b = derive_style_source_key(owner_name="钰见我的小红书", source_link="https://x/2")
        assert a == b

    def test_chinese_name_falls_back_to_stable_hash(self):
        key = derive_style_source_key(owner_name="钰安")
        assert key.startswith(STYLE_SKILL_PREFIX)
        # 稳定（同输入同输出）
        assert key == derive_style_source_key(owner_name="钰安")

    def test_link_only_derives_something(self):
        key = derive_style_source_key(source_link="https://xhslink.com/o/rYJIKxPWeG")
        assert key.startswith(STYLE_SKILL_PREFIX) and len(key) > len(STYLE_SKILL_PREFIX)


class TestReadme:
    def test_hard_params_are_converted_not_raw_metrics(self):
        """硬参数必须换算成人能直接套用的形式，而不是原始指标字段。"""
        readme = build_style_skill_readme(_PROFILE, owner_name="钰安")

        # 每镜时长写成「2.8 秒（可用区间 2.2–3.4）」而不是 avg_shot_sec: 2.8
        assert "2.8 秒" in readme
        assert "2.2" in readme and "3.4" in readme
        assert "avg_shot_sec" not in readme, "不要把原始字段名丢给模型"
        # 画幅/转场/调色/BGM 都要有可直接用的值
        assert "9:16" in readme
        assert "0.35" in readme  # 转场秒数
        assert "fresh" in readme  # 调色预设名（工具枚举内的合法值）
        assert "-18dB" in readme

    def test_structure_template_present(self):
        readme = build_style_skill_readme(_PROFILE, owner_name="钰安")
        assert "结构模板" in readme
        assert "前 3 秒" in readme
        assert "role: \"title\"" in readme  # 开场大标题的正确做法
        assert "CTA" in readme

    def test_reference_documents_listed_by_id(self):
        readme = build_style_skill_readme(_PROFILE, owner_name="钰安")
        assert "doc-1" in readme and "doc-2" in readme
        assert "document_id" in readme

    def test_boundaries_present(self):
        readme = build_style_skill_readme(_PROFILE, owner_name="钰安")
        assert "边界" in readme
        assert "口播" in readme

    def test_tells_model_not_to_rerun_learning(self):
        """最关键的一条纪律：加载后不要重跑风格学习。"""
        readme = build_style_skill_readme(_PROFILE, owner_name="钰安")
        assert "不需要重新学习" in readme or "不要" in readme
        assert "video_style_learn" in readme

    def test_missing_metrics_degrade_gracefully(self):
        """画像缺字段时不能崩，也不能编造数字。"""
        readme = build_style_skill_readme({"sample_count": 0}, owner_name="某账号")
        assert "9:16" in readme  # 默认画幅
        assert "未测出" in readme or "通用值" in readme
        assert "暂无参考素材" in readme


class TestFingerprint:
    def test_bilingual_capabilities(self):
        fp = build_style_skill_fingerprint(owner_name="钰安")
        caps = " ".join(fp["capabilities"])
        assert "按钰安风格" in caps      # 中文
        assert "style" in caps.lower()   # 英文
        assert fp["positioning"]

    def test_boundaries_exclude_unrelated(self):
        fp = build_style_skill_fingerprint(owner_name="钰安")
        assert "口播视频" in fp["boundaries"]
        assert "带货直播切片" in fp["boundaries"]

    def test_required_capabilities_point_to_tools(self):
        fp = build_style_skill_fingerprint(owner_name="钰安")
        assert "video_create_draft" in fp["required_capabilities"]


class TestUpsertWiring:
    def test_style_learn_calls_upsert_hook(self):
        """守卫：video_style_learn 必须在成功路径上调用沉淀服务。

        这是「一次性沉淀」与「每次重跑」的分界点——去掉这个调用，风格就退回
        「每次读画像文档自己换算」的旧链路。
        """
        from pathlib import Path

        path = (
            Path(__file__).resolve().parents[3]
            / "internal"
            / "core"
            / "tools"
            / "builtin_tools"
            / "providers"
            / "video_edit_tools"
            / "video_style_learn.py"
        )
        source = path.read_text(encoding="utf-8")
        assert "upsert_style_skill" in source
        assert "style_skill" in source

    def test_director_prompt_points_to_style_skill_not_profile_query(self):
        """导演规范必须指向「加载 style 技能」，而不是「每次查画像库」。"""
        from pathlib import Path

        import yaml

        path = (
            Path(__file__).resolve().parents[3]
            / "internal"
            / "core"
            / "prompts"
            / "system_prompts.yaml"
        )
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        content = ""
        for item in data.get("prompts") or []:
            if item.get("key") == "short_video_director":
                content = str(item.get("content") or "")
                break
        assert "skill_prompt__style__" in content, (
            "风格对齐必须指引模型加载已沉淀的风格技能"
        )
        assert STYLE_SKILL_CATEGORY in content or "风格技能" in content
