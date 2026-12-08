"""视频编辑工具：参数解析、派发、错误可读化。

工具不向 Agent 抛异常，一律返回 {"ok": bool, ...} JSON。
"""
import importlib
import json

import pytest

_PKG = "internal.core.tools.builtin_tools.providers.video_edit_tools"

# 注意：必须按**子模块**导入，不能用
#   `from ...video_edit_tools import video_trim`
# 因为包的 __init__.py 会重导出同名工厂函数（Provider 动态导入依赖该约定），
# 包属性会把子模块遮蔽成函数，导致 `video_trim._load_task` 与 `__file__` 都不可用。
video_trim = importlib.import_module(f"{_PKG}.video_trim")
video_concat = importlib.import_module(f"{_PKG}.video_concat")
video_subtitle = importlib.import_module(f"{_PKG}.video_subtitle")
video_reassemble = importlib.import_module(f"{_PKG}.video_reassemble")


@pytest.fixture(autouse=True)
def _stub_ref_resolver(monkeypatch):
    """工具单测聚焦「参数解析/派发/错误可读化」，引用解析打桩为恒等映射。

    真实解析（UUID 与名称、同名优先成品库、找不到给可读错误）由
    `test_knowledge_base_service.py::TestResolveKbAndDocumentRefs` 覆盖；
    此处若不打桩，工具会在无 app context 的单测里因账号不可用而提前返回，
    把「工具自身校验」的断言全部掩盖掉。

    **替身必须忠实于生产契约**：`resolve_refs` 在素材为空时返回可读错误
    （生产实现如此），`resolve_kb_ref` 仅解析知识库。历史教训：替身曾写成
    `lambda a, kb, doc: ((kb, doc), None)`——无视素材为空也"成功"，于是
    `video_concat` 第一步传空素材必然失败的真实缺陷被单测掩盖（2026-10-12）。
    """
    import json as _json

    import internal.core.tools.builtin_tools.providers.video_edit_tools._refs as refs

    def _fake_resolve_refs(account_id, kb, doc):
        if not str(doc or "").strip():
            return None, _json.dumps(
                {"ok": False, "error": "缺少素材信息：请提供素材 id 或名称"},
                ensure_ascii=False,
            )
        return (kb, doc), None

    def _fake_resolve_kb_ref(account_id, kb):
        if not str(kb or "").strip():
            return None, _json.dumps(
                {"ok": False, "error": "缺少知识库信息：请提供知识库 id 或名称"},
                ensure_ascii=False,
            )
        return kb, None

    monkeypatch.setattr(refs, "resolve_refs", _fake_resolve_refs)
    monkeypatch.setattr(refs, "resolve_kb_ref", _fake_resolve_kb_ref)
    for module_name in ("video_trim", "video_concat", "video_subtitle", "video_reassemble"):
        module = importlib.import_module(f"{_PKG}.{module_name}")
        if hasattr(module, "resolve_refs"):
            monkeypatch.setattr(module, "resolve_refs", refs.resolve_refs)
        if hasattr(module, "resolve_kb_ref"):
            monkeypatch.setattr(module, "resolve_kb_ref", refs.resolve_kb_ref)


def _capture_delay(monkeypatch, module):
    captured = {}

    class _Task:
        @staticmethod
        def delay(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return __import__("types").SimpleNamespace(id="task-1")

    monkeypatch.setattr(module, "_load_task", lambda: _Task)
    return captured


def test_trim_tool_requires_account():
    tool = video_trim.video_trim()
    payload = json.loads(tool._run(knowledge_base_id="kb", document_id="d", start_sec=0, end_sec=1))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_trim_tool_requires_kb_and_document():
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(tool._run(document_id="d", start_sec=0, end_sec=1))
    assert payload["ok"] is False
    assert "知识库" in payload["error"] or "素材" in payload["error"]


def test_trim_tool_rejects_negative_start():
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", start_sec=-1, end_sec=1)
    )
    assert payload["ok"] is False
    assert "开始时间" in payload["error"]


def test_trim_tool_rejects_end_not_after_start():
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", start_sec=2, end_sec=2)
    )
    assert payload["ok"] is False


def test_trim_tool_dispatches_celery_task(monkeypatch):
    captured = _capture_delay(monkeypatch, video_trim)
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb-1", document_id="doc-1",
                  start_sec=1.0, end_sec=3.0, name="裁剪")
    )
    assert payload["ok"] is True
    assert payload["task_id"] == "task-1"
    assert captured["args"][0] == "kb-1"
    assert captured["args"][1] == "doc-1"
    assert captured["args"][4] == "裁剪"


def test_trim_tool_reports_dispatch_failure_readably(monkeypatch):
    class _Boom:
        @staticmethod
        def delay(*a, **k):
            raise RuntimeError("broker down")

    monkeypatch.setattr(video_trim, "_load_task", lambda: _Boom)
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", start_sec=0, end_sec=1)
    )
    assert payload["ok"] is False
    assert "提交" in payload["error"]


def test_trim_tool_rejects_negative_segment_index():
    """按段落选段时，序号必须为正整数（1-based）。"""
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", segment_index=-1)
    )
    assert payload["ok"] is False
    assert "段落序号" in payload["error"]


def test_trim_tool_rejects_zero_segment_index(monkeypatch):
    """segment_index=0 视作「未传」，按秒数路径走且不误报段落错误。"""
    captured = _capture_delay(monkeypatch, video_trim)
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", segment_index=0,
                  start_sec=1.0, end_sec=2.0)
    )
    assert payload["ok"] is True
    assert captured["kwargs"]["segment_index"] == 0, "segment_index=0 应原样透传（task 内视为未选段）"


def test_trim_tool_dispatches_with_segment_index(monkeypatch):
    """segment_index 透传到 Celery 任务（kwarg），且不再强制要求手填秒数。"""
    captured = _capture_delay(monkeypatch, video_trim)
    tool = video_trim.video_trim(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb-1", document_id="doc-1", segment_index=2, name="按段裁剪")
    )
    assert payload["ok"] is True
    assert captured["args"][2] == 0, "传 segment_index 时 start_sec 可为 0（不用于定位）"
    assert captured["kwargs"]["segment_index"] == 2, "segment_index 应透传到任务"


def test_concat_tool_requires_two_documents():
    tool = video_concat.video_concat(account_id="acc")
    payload = json.loads(tool._run(knowledge_base_id="kb", document_ids=["d1"]))
    assert payload["ok"] is False
    assert "两段" in payload["error"]


def test_concat_tool_dispatches_in_order(monkeypatch):
    captured = _capture_delay(monkeypatch, video_concat)
    tool = video_concat.video_concat(account_id="acc")
    json.loads(tool._run(knowledge_base_id="kb", document_ids=["d3", "d1"], name="合片"))
    assert captured["args"][1] == ["d3", "d1"]


def test_concat_tool_resolves_knowledge_base_without_document(monkeypatch):
    """知识库解析不得要求同时给出素材——本工具要拼的是列表。

    回归锁（2026-10-12 实测缺陷）：工具曾用 `resolve_refs(acc, kb, "")` 解析
    知识库，而该入口在素材为空时返回「缺少素材信息」⇒ 拼接第一步必然失败，
    工具恒不可用。既有单测因替身无视空素材而全绿。
    """
    captured = _capture_delay(monkeypatch, video_concat)
    tool = video_concat.video_concat(account_id="acc")

    payload = json.loads(
        tool._run(knowledge_base_id="成品库", document_ids=["d1", "d2"], name="合片")
    )

    assert payload["ok"] is True
    assert captured["args"][0] == "成品库"  # 知识库引用透传给任务
    assert captured["args"][1] == ["d1", "d2"]


def test_concat_tool_reports_unresolvable_knowledge_base():
    """知识库解析失败时给可读错误，不派发任务。"""
    tool = video_concat.video_concat(account_id="acc")

    payload = json.loads(tool._run(knowledge_base_id="", document_ids=["d1", "d2"]))

    assert payload["ok"] is False
    assert "知识库" in payload["error"]


def test_subtitle_tool_dispatches_none_cues_for_auto_generation(monkeypatch):
    """不传 cues 是合法路径：service 会自动生成时间轴。"""
    captured = _capture_delay(monkeypatch, video_subtitle)
    tool = video_subtitle.video_subtitle(account_id="acc")
    payload = json.loads(tool._run(knowledge_base_id="kb", document_id="d", name="自动字幕"))
    assert payload["ok"] is True
    assert captured["args"][2] is None, "缺省 cues 必须以 None 下发，交由 service 自动生成"
    assert "自动" in payload["message"]


def test_subtitle_tool_treats_empty_cues_as_auto(monkeypatch):
    """Agent 传空列表等同于不传（不能把它当作用户输入错误拦下）。"""
    captured = _capture_delay(monkeypatch, video_subtitle)
    tool = video_subtitle.video_subtitle(account_id="acc")
    payload = json.loads(tool._run(knowledge_base_id="kb", document_id="d", cues=[]))
    assert payload["ok"] is True
    assert captured["args"][2] is None


def test_subtitle_tool_rejects_malformed_cue():
    tool = video_subtitle.video_subtitle(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d",
                  cues=[{"start": "abc", "end": 2, "text": "x"}])
    )
    assert payload["ok"] is False
    assert "时间" in payload["error"]


def test_subtitle_tool_rejects_all_blank_cues():
    """显式提供的 cues 若全是空文本，仍应报错（而非静默退化成自动生成）。"""
    tool = video_subtitle.video_subtitle(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", cues=[{"start": 0, "end": 1, "text": "  "}])
    )
    assert payload["ok"] is False
    assert "字幕" in payload["error"]


def test_subtitle_tool_dispatches_cues(monkeypatch):
    captured = _capture_delay(monkeypatch, video_subtitle)
    tool = video_subtitle.video_subtitle(account_id="acc")
    cues = [{"start": 0.0, "end": 1.0, "text": "hi"}]
    json.loads(
        tool._run(knowledge_base_id="kb", document_id="d", cues=cues, name="字幕")
    )
    assert captured["args"][2] == cues


# ── 会话上下文透传（对话内成片预览的必要条件） ─────────────────────────────
#
# 为什么必须锁定：任务完成后要按 message_id 把成品回填到原消息。
# 若工厂函数漏传（只传 account_id），一切都"看起来正常"——
# 任务照跑、成品照入库，只是**永远回填不到那条消息**，用户看不到成片。
# 这类静默失效逃得过既有断言，故逐工具显式锁定。


def test_edit_tool_factories_pass_chat_context(monkeypatch):
    for module, tool_name in (
        (video_trim, "video_trim"),
        (video_concat, "video_concat"),
        (video_subtitle, "video_subtitle"),
        (video_reassemble, "video_reassemble"),
    ):
        tool = getattr(module, tool_name)(
            account_id="acc", message_id="msg-1", conversation_id="conv-1",
        )
        assert tool.message_id == "msg-1", f"{tool_name} 工厂未透传 message_id"
        assert tool.conversation_id == "conv-1", f"{tool_name} 工厂未透传 conversation_id"


def test_trim_tool_forwards_chat_context_to_celery(monkeypatch):
    captured = _capture_delay(monkeypatch, video_trim)
    tool = video_trim.video_trim(
        account_id="acc", message_id="msg-1", conversation_id="conv-1",
    )

    json.loads(tool._run(knowledge_base_id="kb", document_id="d", start_sec=0, end_sec=1))

    assert captured["kwargs"]["message_id"] == "msg-1"
    assert captured["kwargs"]["conversation_id"] == "conv-1"


def test_tool_yamls_declare_expected_shape():
    from pathlib import Path

    import yaml

    base = Path(video_trim.__file__).parent
    for stem in ("video_trim", "video_concat", "video_subtitle", "video_reassemble"):
        data = yaml.safe_load((base / f"{stem}.yaml").read_text(encoding="utf-8"))
        assert data["name"] == stem
        assert data["label"]
        assert isinstance(data["params"], list) and data["params"]
        assert isinstance(data["task_keywords"], list) and data["task_keywords"]


def test_positions_yaml_lists_all_tools():
    """positions.yaml 是 provider 内工具的**顺序权威**：全部工具都要在册。"""
    from pathlib import Path

    import yaml

    base = Path(video_trim.__file__).parent
    names = yaml.safe_load((base / "positions.yaml").read_text(encoding="utf-8"))
    assert set(names) == {
        "video_trim",
        "video_concat",
        "video_subtitle",
        "video_reassemble",
        "video_finish",
        "video_asset_clean",
        "video_style_learn",
        # 出片草稿链（2026-10-15）：创建/查看/路径编辑/渲染
        "video_create_draft",
        # 草稿列表（2026-12-09）：补齐「有写入无读取」断链——此前只能靠
        # video_get_draft(draft_id) 要求已知 ID，新会话里找不回上一轮的草稿
        "video_list_drafts",
        "video_get_draft",
        "video_edit_draft",
        "video_render_draft",
    }


# ── Task 6：provider 登记与运行时挂载（接线回归） ──────────────────────────
#
# 本轮实测发现两处计划缺陷，本组用例已按真实约定修正：
#   1) Provider 的导入路径是 entities.provider_entity（不是 providers.provider_entity）；
#   2) `BuiltinProviderManager.get_provider()` 直接返回已初始化的 Provider 实例
#      （不再是 ProviderEntity），故不能再包一层 Provider(...)。


def test_provider_registered_in_providers_yaml():
    from pathlib import Path

    import yaml

    providers_yaml = Path(video_trim.__file__).parents[1] / "providers.yaml"
    data = yaml.safe_load(providers_yaml.read_text(encoding="utf-8"))
    names = [p["name"] for p in data]
    assert "video_edit_tools" in names, "video_edit_tools 未登记进 providers.yaml"
    entry = next(p for p in data if p["name"] == "video_edit_tools")
    # 字段完整性：ProviderEntity 要求这些键存在
    for key in ("label", "description", "icon", "background", "category", "created_at"):
        assert key in entry, f"providers.yaml 缺字段：{key}"


def test_tools_are_mounted_at_runtime_with_account_id():
    """挂载点回归：缺挂载则对话内不可达（历史断链）。"""
    from pathlib import Path

    src = Path(video_trim.__file__).parents[6] / "internal" / "service" / "assistant_agent_service.py"
    text = src.read_text(encoding="utf-8")
    # 用带引号的精确字面量匹配：裸子串匹配会被 `video_edit_tools_DISABLED` 这类
    # 变体误判为通过（反向验证实测踩到过），故必须锚定引号。
    assert '"video_edit_tools"' in text, "assistant_agent_service 未挂载 video_edit_tools"
    for tool_name in ("video_trim", "video_concat", "video_subtitle", "video_reassemble"):
        assert f'"{tool_name}"' in text, f"未挂载 {tool_name}"
    # 依赖账号的工具必须注入 account_id，否则会返回「缺少账号」
    assert "account_id=str(account_id)" in text


def test_package_init_reexports_factories():
    """包 __init__ 必须重导出工厂函数。

    Provider 用 `getattr(importlib.import_module(pkg), tool_name)` 取工具，
    若包顶层取不到同名可调用对象，工具会整体加载失败（实测 AttributeError）。
    """
    import importlib

    pkg = importlib.import_module(_PKG)
    for name in ("video_trim", "video_concat", "video_subtitle", "video_reassemble"):
        symbol = getattr(pkg, name)
        assert callable(symbol), f"{_PKG}.{name} 必须是可调用的工厂函数"


def test_provider_loader_discovers_all_tools():
    """Provider 按 positions.yaml 动态导入，工具必须能被真实发现且可调用。"""
    import logging

    from internal.core.tools.builtin_tools.providers.builtin_provider_manager import (
        BuiltinProviderManager,
    )

    logging.disable(logging.CRITICAL)
    try:
        provider = BuiltinProviderManager().get_provider("video_edit_tools")
    finally:
        logging.disable(logging.NOTSET)

    assert provider is not None, "provider 未被管理器发现"
    expected = {
        "video_trim",
        "video_concat",
        "video_subtitle",
        "video_reassemble",
        "video_finish",
        "video_asset_clean",
        "video_style_learn",
        "video_create_draft",
        "video_list_drafts",
        "video_get_draft",
        "video_edit_draft",
        "video_render_draft",
    }
    assert set(provider.tool_func_map) == expected
    for name in expected:
        assert callable(provider.tool_func_map[name]), f"{name} 工厂函数不可调用"


# ── 成片编排工具（video_reassemble） ──────────────────────────────────────


def test_reassemble_tool_requires_account():
    tool = video_reassemble.video_reassemble()
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d",
                  clips='[{"document_id": "d", "segment_index": 1}]')
    )
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_reassemble_tool_requires_kb_and_document():
    tool = video_reassemble.video_reassemble(account_id="acc")
    payload = json.loads(tool._run(clips='[{"document_id": "d", "segment_index": 1}]'))
    assert payload["ok"] is False
    assert "知识库" in payload["error"] or "素材" in payload["error"]


def test_reassemble_tool_rejects_non_json_clips():
    tool = video_reassemble.video_reassemble(account_id="acc")
    payload = json.loads(tool._run(knowledge_base_id="kb", document_id="d", clips="not-json"))
    assert payload["ok"] is False
    assert "JSON" in payload["error"]


def test_reassemble_tool_rejects_empty_clips():
    tool = video_reassemble.video_reassemble(account_id="acc")
    payload = json.loads(tool._run(knowledge_base_id="kb", document_id="d", clips="[]"))
    assert payload["ok"] is False
    assert "至少" in payload["error"]


def test_reassemble_tool_rejects_clip_without_document_id():
    tool = video_reassemble.video_reassemble(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d",
                  clips='[{"segment_index": 1}]')
    )
    assert payload["ok"] is False
    assert "document_id" in payload["error"]


def test_reassemble_tool_dispatches_parsed_clips(monkeypatch):
    captured = _capture_delay(monkeypatch, video_reassemble)
    tool = video_reassemble.video_reassemble(account_id="acc")
    payload = json.loads(
        tool._run(knowledge_base_id="kb-1", document_id="doc-1",
                  clips='[{"document_id": "doc-2", "segment_index": 2}]',
                  name="重排")
    )
    assert payload["ok"] is True
    assert payload["task_id"] == "task-1"
    assert captured["args"][2] == [{"document_id": "doc-2", "segment_index": 2}], "clips 应解析为列表透传"
    assert captured["args"][3] == "重排"


def test_reassemble_tool_resolves_clip_document_names(monkeypatch):
    """片段内的 document_id 也必须归一：模型写名称，任务按 UUID 查询。

    回归锁（2026-10-12 实测缺陷）：工具只归一了主素材，片段内引用原样下发，
    SQL 层触发 `invalid input syntax for type uuid: "E2E拼接验证"` 并中止事务，
    任务以不可读方式失败（`DataError`）。

    替身把解析结果标记为 ``resolved:<name>``，用于证明片段内引用**确实过了
    解析**（而非原样透传）。
    """
    captured = _capture_delay(monkeypatch, video_reassemble)
    monkeypatch.setattr(
        video_reassemble,
        "resolve_refs",
        lambda account_id, kb, doc: ((f"kb:{kb}", f"resolved:{doc}"), None),
    )
    tool = video_reassemble.video_reassemble(account_id="acc")

    payload = json.loads(
        tool._run(
            knowledge_base_id="成品库", document_id="E2E拼接验证",
            clips='[{"document_id": "E2E拼接验证", "segment_index": 2},'
                  ' {"document_id": "今天也要加油-8s竖屏", "segment_index": 1}]',
            name="重排",
        )
    )

    assert payload["ok"] is True
    assert captured["args"][1] == "resolved:E2E拼接验证", "主素材应归一"
    assert [clip["document_id"] for clip in captured["args"][2]] == [
        "resolved:E2E拼接验证",
        "resolved:今天也要加油-8s竖屏",
    ], "片段内引用必须逐个归一，不得原样透传"


def test_reassemble_tool_reports_clip_reference_failure(monkeypatch):
    """片段引用解析失败时给可读错误，不派发任务。"""
    import json as _json

    captured = _capture_delay(monkeypatch, video_reassemble)
    monkeypatch.setattr(
        video_reassemble,
        "resolve_refs",
        lambda account_id, kb, doc: (
            (None, _json.dumps({"ok": False, "error": "找不到素材「x」"}, ensure_ascii=False))
            if str(doc) == "x"
            else ((kb, doc), None)
        ),
    )
    tool = video_reassemble.video_reassemble(account_id="acc")

    payload = json.loads(
        tool._run(knowledge_base_id="kb", document_id="d",
                  clips='[{"document_id": "x", "segment_index": 1}]')
    )

    assert payload["ok"] is False
    assert "找不到素材" in payload["error"]
    assert captured == {}, "解析失败不得派发任务"


def test_reassemble_tool_forwards_chat_context_to_celery(monkeypatch):
    captured = _capture_delay(monkeypatch, video_reassemble)
    tool = video_reassemble.video_reassemble(
        account_id="acc", message_id="msg-1", conversation_id="conv-1",
    )
    json.loads(
        tool._run(knowledge_base_id="kb", document_id="d",
                  clips='[{"document_id": "d", "segment_index": 1}]')
    )
    assert captured["kwargs"]["message_id"] == "msg-1"
    assert captured["kwargs"]["conversation_id"] == "conv-1"

# ── 素材加工 / 风格学习：接线与账号注入（2026-10-13） ──────────────────────
#
# 与 video_finish 同一约定：`build_builtin_tool` 只把 account_id 传进**工厂**，
# 工厂必须显式转发到工具实例，否则工具挂载成功却恒报「缺少账号信息」。


def test_asset_clean_factory_forwards_account_id():
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_asset_clean import (
        video_asset_clean,
    )

    tool = video_asset_clean(account_id="acc-1", message_id="m1", conversation_id="c1")
    assert tool.account_id == "acc-1"
    assert tool.message_id == "m1"
    assert tool.conversation_id == "c1"


def test_style_learn_factory_forwards_account_id():
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        video_style_learn,
    )

    tool = video_style_learn(account_id="acc-2")
    assert tool.account_id == "acc-2"


def test_asset_clean_requires_account():
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_asset_clean import (
        video_asset_clean,
    )

    payload = json.loads(video_asset_clean()._run(knowledge_base_id="kb", document_id="d"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_style_learn_requires_account():
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        video_style_learn,
    )

    payload = json.loads(video_style_learn()._run(link="https://example.com/v"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_style_learn_resolves_direct_mp4_without_fetching_page():
    """直链（.mp4）不需要抓页面：直接返回该链接（避免无谓网络请求）。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        resolve_video_urls,
    )

    assert resolve_video_urls("https://cdn.example.com/a.mp4?x=1") == [
        "https://cdn.example.com/a.mp4?x=1"
    ]
    assert resolve_video_urls("not-a-url") == []


# ── 分享页 URL 转义还原（2026-10-14 实测：小红书链接一条都解析不出） ─────────────
#
# 背景：小红书笔记页把 SSR 状态嵌进 HTML，URL 里的斜杠是 `\u002F`、与号是 `\u0026`：
#   "masterUrl":"http:\u002F\u002Fsns-video-qc.xhscdn.com\u002F...mp4?sign=..."
# 旧实现的正则要求捕获值以字面 `http://` 开头 → 永远匹配不到（只在匹配后才做替换，
# 顺序反了）→ resolve_video_urls 返回空、工具报「解析不出直链」。


_BS = chr(92)

_ESCAPED_PAGE = (
    '<script>window.__INITIAL_STATE__={"video":{"media":{"stream":{"h264":[{"masterUrl":'
    '"http:' + _BS + 'u002F' + _BS + 'u002Fsns-video-qc.xhscdn.com' + _BS + 'u002Fstream' + _BS + 'u002F1' + _BS + 'u002Fa.mp4'
    '?sign=abc' + _BS + 'u0026t=1","backupUrls":["http:' + _BS + 'u002F' + _BS + 'u002Fsns-bak-v6.xhscdn.com' + _BS + 'u002Fb.mp4"]'
    '}]}}}}</script>'
)


def test_style_learn_resolves_escaped_master_url(monkeypatch):
    """SSR 里被 unicode 转义的 masterUrl 必须能解析出来（小红书路径）。"""
    import importlib

    # 注意：包 __init__ 里的 `video_style_learn` 是**工厂函数**，要拿模块必须 import_module
    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn"
    )

    monkeypatch.setattr(mod, "_fetch_text", lambda url, timeout=20: _ESCAPED_PAGE)

    urls = mod.resolve_video_urls("https://xhslink.cn/o/TestShortLink", limit=5)

    assert "http://sns-video-qc.xhscdn.com/stream/1/a.mp4?sign=abc&t=1" in urls
    assert "http://sns-bak-v6.xhscdn.com/b.mp4" in urls


def test_style_learn_ignores_non_http_candidates(monkeypatch):
    """归一后不是 http(s) 的候选必须丢弃（防止把相对路径/JS 片段当直链）。"""
    import importlib

    # 注意：包 __init__ 里的 `video_style_learn` 是**工厂函数**，要拿模块必须 import_module
    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn"
    )

    page = (
        '<script>{"masterUrl":"' + _BS + 'u002Frelative' + _BS + 'u002Fpath.mp4",'
        '"playAddr":"blob:https://x/y"}</script>'
    )
    monkeypatch.setattr(mod, "_fetch_text", lambda url, timeout=20: page)

    assert mod.resolve_video_urls("https://example.com/share", limit=5) == []


def test_normalize_candidate_url_variants():
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        _normalize_candidate_url,
    )

    assert _normalize_candidate_url("//cdn.x/a.mp4") == "https://cdn.x/a.mp4"
    # 真实的转义形态是「两个 /」（协议的双斜杠都被转义）；单斜杠不是合法 URL
    assert _normalize_candidate_url("http:" + _BS + "u002F" + _BS + "u002Fa.mp4") == "http://a.mp4"
    assert _normalize_candidate_url("http:" + _BS + "u002Fa.mp4") == ""
    assert _normalize_candidate_url("https://a/b.mp4?a=1&amp;b=2") == "https://a/b.mp4?a=1&b=2"
    assert _normalize_candidate_url("javascript:alert(1)") == ""
    assert _normalize_candidate_url("") == ""


# ---------------------------------------------------------------------------
# video_list_drafts（2026-12-09 新增：补齐「有写入无读取」的断链）
#
# 实测缺陷：video_create_draft 会把草稿落库，但此前没有任何工具能列出草稿，
# 只有 video_get_draft(draft_id) 要求已知 ID。用户在新会话说「把刚才那个草稿
# 改一下」时模型拿不到 draft_id → 编造「已改成第 3 版」却无工具记录（P0）。
# ---------------------------------------------------------------------------


def test_video_list_drafts_requires_account():
    from internal.core.tools.builtin_tools.providers.video_edit_tools import (
        video_list_drafts,
    )

    tool = video_list_drafts(account_id="")
    payload = json.loads(tool._run())

    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_video_list_drafts_compacts_row_and_formats_epoch():
    """条目只保留必要字段，epoch 时间必须转成可读形式。

    模型看到 updated_at="1796772103" 无法判断「刚才那个草稿」是哪条，
    也无法判断哪份更新；plan 体积大且对列表用途无用，必须剔除。
    """
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_draft_tools import (
        _compact_draft_row,
    )

    row = {
        "draft_id": "d-1",
        "title": "早春西湖 15s",
        "status": "draft",
        "version": "3",
        "updated_at": "1796772103",
        "summary": "4 段 · 约 15 秒",
        "plan": {"clips": [{"in_sec": 0, "out_sec": 5}] * 20},
        "rendered_url": "https://x/y.mp4",
    }
    item = _compact_draft_row(row)

    assert item["draft_id"] == "d-1"
    assert item["version"] == "3"
    assert item["updated_at"] != "1796772103"
    assert "-" in item["updated_at"] and ":" in item["updated_at"]
    assert "plan" not in item


def test_format_draft_ts_is_safe_on_bad_input():
    """时间字段异常时原样返回，不能让整个列表报错。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_draft_tools import (
        _format_draft_ts,
    )

    assert _format_draft_ts("") == ""
    assert _format_draft_ts(None) == ""
    assert _format_draft_ts("2026-12-09 07:00") == "2026-12-09 07:00"
    assert _format_draft_ts("not-a-number") == "not-a-number"
