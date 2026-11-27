"""B6 DigestManager 单元测试。"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.service.memory.digest_manager import DigestManager


class TestDigestManager:
    def test_get_digest_should_return_empty_when_redis_miss_and_neo4j_unavailable(self):
        """Redis 缓存 miss 且 Neo4j 不可用时应返回空字符串。"""
        # 构造 Redis miss 的假客户端
        class _FakeRedis:
            def get(self, _key):
                return None

            def setex(self, _key, _ttl, _val):
                pass

        manager = DigestManager(redis_client=_FakeRedis())
        result = manager.get_digest(str(uuid4()))

        assert isinstance(result, str)

    def test_get_digest_should_return_cached_value(self):
        """Redis 命中时应直接返回缓存值（JSON 格式 {"text": "..."}）。"""
        import json

        cached_text = "用户偏好：Python，关注测试。"

        class _FakeRedis:
            def __init__(self, cached):
                self._cached = cached

            def get(self, _key):
                if self._cached is None:
                    return None
                # DigestManager 缓存格式为 JSON: {"text": "...", "updated_at": "..."}
                payload = json.dumps({"text": self._cached, "updated_at": "2026-07-09T12:00:00"})
                return payload.encode("utf-8")

            def setex(self, _key, _ttl, _val):
                pass

        manager = DigestManager(redis_client=_FakeRedis(cached_text))
        result = manager.get_digest(str(uuid4()))

        assert result == cached_text

    def test_update_digest_should_degrade_gracefully_without_neo4j(self):
        """无 Neo4j 驱动时 update_digest 不应抛异常。"""
        class _FakeRedis:
            def get(self, _key):
                return None

            def setex(self, _key, _ttl, _val):
                pass

        manager = DigestManager(redis_client=_FakeRedis())
        result = manager.update_digest(str(uuid4()))

        assert isinstance(result, str)

    def test_invalidate_should_delete_digest_cache_key(self):
        """invalidate 应删除对应用户的 Digest 缓存键。"""
        import json

        user_id = str(uuid4())
        deleted_keys = []

        class _FakeRedis:
            def get(self, _key):
                payload = json.dumps({"text": "cached", "updated_at": "2026-07-09T12:00:00"})
                return payload.encode("utf-8")

            def setex(self, _key, _ttl, _val):
                pass

            def delete(self, key):
                deleted_keys.append(key)
                return 1

        manager = DigestManager(redis_client=_FakeRedis())

        # 先命中缓存，再失效
        assert manager.get_digest(user_id) == "cached"
        manager.invalidate(user_id)

        assert deleted_keys == [manager._cache_key(user_id)]

    def test_invalidate_should_not_raise_when_redis_delete_fails(self):
        """Redis delete 异常时 invalidate 应静默降级，不抛错。"""
        class _FakeRedis:
            def delete(self, _key):
                raise ConnectionError("redis down")

        manager = DigestManager(redis_client=_FakeRedis())
        manager.invalidate(str(uuid4()))  # 不应抛异常


# =========================================================
# 输出格式契约（Markdown）与缓存版本
# =========================================================


def _load_system_prompts() -> dict[str, str]:
    import yaml

    from internal.service.system_prompt_library_service import _SYSTEM_PROMPTS_YAML_PATH

    with open(_SYSTEM_PROMPTS_YAML_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {item["key"]: item["content"] for item in data.get("prompts") or []}


class _NoopRedis:
    def get(self, _key):
        return None

    def set(self, *_args, **_kwargs):
        pass

    def delete(self, *_keys):
        return 1


def _patch_prompt_library(monkeypatch, prompts):
    from internal.service.system_prompt_library_service import SystemPromptLibraryService

    monkeypatch.setattr(
        SystemPromptLibraryService,
        "get_prompt_or_default",
        lambda self, key: prompts[key],
    )


def _render(monkeypatch, llm_content=None):
    """用真实 YAML 模板 + 可控 LLM 结果调用 `_render_digest`。"""
    import internal.service.memory.digest_manager as dm

    prompts = _load_system_prompts()
    _patch_prompt_library(monkeypatch, prompts)

    if llm_content is None:
        class _NoModel:
            @staticmethod
            def get_feature_model(_key):
                raise RuntimeError("no model configured")

        monkeypatch.setattr(dm, "LanguageModelService", _NoModel)
    else:
        from internal.service.memory.llm_activity_probe import LLMActivityProbe

        monkeypatch.setattr(
            dm,
            "LanguageModelService",
            SimpleNamespace(get_feature_model=lambda _key: object()),
        )
        monkeypatch.setattr(
            LLMActivityProbe,
            "invoke_with_probe",
            lambda _llm, _prompt, **_kwargs: SimpleNamespace(content=llm_content),
        )

    manager = DigestManager(redis_client=_NoopRedis())
    return manager._render_digest(
        profile="- **偏好**：简洁新闻、关注 AI",
        skills="- 周报生成（使用 3 次）",
        events="（近期活动按时间记录在日记中）",
        tasks="- 完成季度报告",
        themes="## AI 技术跟踪",
    )


class TestDigestMarkdownFormat:
    def test_template_output_is_markdown_headings(self, monkeypatch):
        """模板拼接路径：输出 `#`/`##` 标题，不含 `【】`/`==`。"""
        text = _render(monkeypatch)

        assert "# 用户记忆摘要" in text
        assert "## 用户画像" in text
        assert "## 已习得技能" in text
        assert "## 长期主题" in text
        assert "## 近期事件" in text
        assert "## 待办任务" in text
        assert "【" not in text and "】" not in text
        assert "==" not in text

    def test_template_keeps_placeholders_and_sections(self, monkeypatch):
        """模板仍保留全部占位符语义（画像/技能/主题/事件/任务内容都落到正文）。"""
        text = _render(monkeypatch)

        assert "简洁新闻、关注 AI" in text
        assert "周报生成" in text
        assert "完成季度报告" in text
        assert "AI 技术跟踪" in text

    def test_refine_prompt_demands_markdown(self):
        """LLM 精炼 prompt 明确要求 Markdown 标题/列表，并禁止旧分节符号。"""
        prompt = _load_system_prompts()["memory_digest_refine_prompt"]

        assert "Markdown" in prompt
        assert "# 用户记忆摘要" in prompt
        assert "## 用户画像" in prompt
        assert "【】" in prompt and "==" in prompt
        assert "列表" in prompt

    def test_valid_markdown_llm_output_is_used(self, monkeypatch):
        """LLM 返回合规 Markdown 时直接采用。"""
        content = (
            "# 用户记忆摘要\n\n## 用户画像\n\n- **偏好**：简洁新闻\n\n"
            "## 已习得技能\n\n- 暂无\n\n## 长期主题\n\n- AI 技术跟踪\n"
        )
        text = _render(monkeypatch, llm_content=content)

        assert text == content

    def test_non_markdown_llm_output_falls_back_to_template(self, monkeypatch):
        """LLM 返回旧格式（【】/==）时丢弃，回退模板，保证对外格式统一。"""
        legacy = (
            "【用户记忆摘要（精炼）】\n更新时间：2026-10-28 10:00\n\n"
            "== 用户画像 ==\n- 偏好：简洁新闻\n\n== 已习得技能 ==\n- 暂无\n"
        )
        text = _render(monkeypatch, llm_content=legacy)

        assert "# 用户记忆摘要" in text
        assert "【" not in text and "==" not in text

    def test_is_markdown_digest_contract(self):
        from internal.service.memory.digest_manager import is_markdown_digest

        assert is_markdown_digest("# 用户记忆摘要\n\n## 用户画像\n- 偏好")
        assert not is_markdown_digest("【用户记忆摘要】\n== 用户画像 ==")
        assert not is_markdown_digest("## 用户画像\n【偏好】简洁")
        assert not is_markdown_digest("没有标题的纯文本")
        assert not is_markdown_digest("```markdown\n# 用户记忆摘要\n```")

    def test_explicit_profile_renderer_uses_markdown_list(self):
        class _Record(dict):
            pass

        records = [
            _Record(category="preference", polarity="positive", summary="简洁新闻", content=""),
            _Record(category="goal", polarity="positive", summary="完成季度报告", content=""),
        ]
        text = DigestManager._render_explicit_profile(records)

        assert text.startswith("- **偏好**：")
        assert "- **目标**：" in text
        assert "【" not in text


class TestDigestCacheVersion:
    def test_cache_key_includes_format_version(self):
        manager = DigestManager(redis_client=_NoopRedis())
        owner = str(uuid4())

        assert manager._cache_key(owner) == f"memory:digest:v2:{owner}"

    def test_legacy_cache_key_is_not_hit(self):
        """旧格式缓存键（无 v2）不再命中，避免旧格式文本继续返回。"""
        owner = str(uuid4())
        legacy_payload = '{"text": "【旧摘要】\\n== 用户画像 =="}'
        requested = []

        class _Redis:
            def get(self, key):
                requested.append(key)
                return legacy_payload if key == f"memory:digest:{owner}" else None

            def set(self, *_args, **_kwargs):
                pass

        manager = DigestManager(redis_client=_Redis())
        result = manager.get_digest(owner)

        assert f"memory:digest:{owner}" not in requested
        assert "memory:digest:v2:" in requested[0]
        # miss 后走重建（无 Neo4j → 空字符串），绝不返回旧缓存文本
        assert "【旧摘要】" not in result

    def test_cache_payload_records_format_version(self, monkeypatch):
        """写缓存时带 format_version，便于运维识别缓存格式。"""
        import json as json_module

        import internal.service.memory.digest_manager as dm

        stored = {}

        class _Redis:
            def get(self, _key):
                return None

            def set(self, key, value, **_kwargs):
                stored[key] = value

        prompts = _load_system_prompts()
        _patch_prompt_library(monkeypatch, prompts)
        monkeypatch.setattr(
            dm, "LanguageModelService", SimpleNamespace(
                get_feature_model=lambda _key: (_ for _ in ()).throw(RuntimeError("no model"))
            )
        )
        monkeypatch.setattr(dm.DigestManager, "_fetch_profile", lambda self, _o: "- 画像")
        monkeypatch.setattr(dm.DigestManager, "_fetch_skills", lambda self, _o: "- 技能")
        monkeypatch.setattr(dm.DigestManager, "_fetch_tasks", lambda self, _o: "- 任务")
        monkeypatch.setattr(dm.DigestManager, "_fetch_themes", lambda self, _o: "- 主题")

        owner = str(uuid4())
        DigestManager(redis_client=_Redis()).update_digest(owner)

        payload = json_module.loads(stored[f"memory:digest:v2:{owner}"])
        assert payload["format_version"] == dm.DIGEST_FORMAT_VERSION == "v2"
        assert "# 用户记忆摘要" in payload["text"]


def test_get_skill_detail_counts_real_use(monkeypatch):
    """Agent 主动加载技能详情才算真实使用（Digest 曝光不算）。"""
    from internal.service.memory import skill_emergence

    calls = []

    class _Session:
        def run(self, _cypher, params=None, **kwargs):
            self.params = params or kwargs
            return self

        def single(self):
            return {
                "skill_id": "skill-1",
                "name": "周报",
                "description": "整理周报",
                "template": "步骤",
                "parameters": "[]",
                "use_count": 0,
                "maturity": 0.5,
            }

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class _Driver:
        def session(self):
            return _Session()

    monkeypatch.setattr(DigestManager, "_get_driver", lambda self: _Driver())
    monkeypatch.setattr(
        skill_emergence.SkillEmergence,
        "bump_use",
        lambda self, owner_key, skill_id: calls.append((owner_key, skill_id)) or True,
    )
    manager = DigestManager(redis_client=object())

    result = manager.get_skill_detail(str(uuid4()), "周报", tier=1)

    assert "技能: 周报" in result
    assert calls and calls[0][1] == "skill-1"
