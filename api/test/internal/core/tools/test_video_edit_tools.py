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

    monkeypatch.setattr(
        mod, "_fetch_text", lambda url, timeout=20, cookie_header="": _ESCAPED_PAGE
    )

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
    monkeypatch.setattr(mod, "_fetch_text", lambda url, timeout=20, cookie_header="": page)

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


# ---------------------------------------------------------------------------
# plan.script 分镜脚本（2026-12-09 字段补全）
#
# 用户要求：「先根据主题做好视频脚本，再按脚本选素材，最后缺少的部分再考虑生成」。
# 但草稿 plan 此前只有 clips（必须带真实 document_id），没有承载「计划要什么画面」
# 的位置——用户只给主题时模型只能先生成素材凑 clips（实测 250s 烧 4 次视频生成）。
# ---------------------------------------------------------------------------


def _script_plan(**script_overrides):
    script = {
        "only": True,
        "hook": "早春西湖",
        "shots": [
            {
                "index": 1,
                "duration_sec": 3,
                "visual": "苏堤垂柳晨雾",
                "subtitle": "早春西湖",
                "material": {"status": "ready", "document_id": "doc-a"},
            },
            {
                "index": 2,
                "duration_sec": 3,
                "visual": "桃花特写",
                "material": {"status": "needs_generate", "generate_prompt": "桃花竖屏"},
            },
        ],
        "cta": "来杭州走走",
    }
    script.update(script_overrides)
    return {
        "script": script,
        "output": {"width": 1080, "height": 1920, "fps": 24, "name": "西湖"},
    }


def test_script_only_draft_allows_empty_clips():
    """草稿允许脚本态：只有 script.only=true 时 clips 可为空。"""
    from internal.core.video.ffmpeg_finish import normalize_plan

    out = normalize_plan(_script_plan(), allow_script_only=True)

    assert out["clips"] == []
    assert out["script"]["planned_duration_sec"] == 6.0
    assert out["script"]["missing_count"] == 1  # needs_generate 计入缺口
    assert out["script"]["shots"][1]["material"]["status"] == "needs_generate"


def test_render_path_still_requires_clips():
    """出片路径（allow_script_only=False）必须拒绝脚本态——没有素材渲染必然失败。"""
    from internal.core.video.ffmpeg_finish import normalize_plan

    with pytest.raises(ValueError, match="至少需要一段 clips"):
        normalize_plan(_script_plan())


def test_empty_clips_without_script_only_rejected():
    from internal.core.video.ffmpeg_finish import normalize_plan

    with pytest.raises(ValueError, match="script.only"):
        normalize_plan({"clips": [], "output": {}}, allow_script_only=True)


def test_script_validation_rejects_bad_status():
    from internal.core.video.ffmpeg_finish import normalize_script

    with pytest.raises(ValueError, match="material.status 非法"):
        normalize_script(
            {"shots": [{"duration_sec": 3, "visual": "x", "material": {"status": "whatever"}}]}
        )


def test_script_validation_requires_document_id_when_ready():
    from internal.core.video.ffmpeg_finish import normalize_script

    with pytest.raises(ValueError, match="没有 material.document_id"):
        normalize_script(
            {"shots": [{"duration_sec": 3, "visual": "x", "material": {"status": "ready"}}]}
        )


def test_script_validation_requires_visual():
    from internal.core.video.ffmpeg_finish import normalize_script

    with pytest.raises(ValueError, match="visual 不能为空"):
        normalize_script({"shots": [{"duration_sec": 3, "visual": ""}]})


def test_script_status_inferred_when_omitted():
    """没标 status 时按有无 document_id 推断，避免模型漏填导致缺口判断失效。"""
    from internal.core.video.ffmpeg_finish import normalize_script

    out = normalize_script(
        {
            "shots": [
                {"duration_sec": 3, "visual": "有素材", "material": {"document_id": "d1"}},
                {"duration_sec": 3, "visual": "没素材"},
            ]
        }
    )
    assert out["shots"][0]["material"]["status"] == "ready"
    assert out["shots"][1]["material"]["status"] == "missing"
    assert out["missing_count"] == 1


def test_script_survives_plan_normalization():
    """守卫：normalize_plan 不得在返回时丢掉 script（白名单重建丢字段高发点）。"""
    from internal.core.video.ffmpeg_finish import normalize_plan

    out = normalize_plan(_script_plan(), allow_script_only=True)
    assert "script" in out, "script 被 normalize_plan 的白名单重建丢弃"
    assert out["script"]["hook"] == "早春西湖"


# ---------------------------------------------------------------------------
# 渲染前脚本缺口校验 + script→clips 物化（2026-12-09）
#
# 脚本态草稿是规划层，不能直接渲染；素材补齐后要能一键落成可渲染 clips。
# ---------------------------------------------------------------------------


def _draft_service():
    from internal.service.video_draft_service import VideoDraftService

    return VideoDraftService.__new__(VideoDraftService)


def _gap_plan(*, statuses=("ready", "needs_generate"), clips=None):
    shots = []
    for i, status in enumerate(statuses, start=1):
        material = {"status": status}
        if status in {"ready", "needs_edit"}:
            material["document_id"] = f"doc-{i}"
        shots.append(
            {"index": i, "duration_sec": 3, "visual": f"画面{i}", "material": material}
        )
    plan = {"script": {"only": not clips, "shots": shots}, "output": {}}
    if clips is not None:
        plan["clips"] = clips
    return plan


def test_gap_error_reports_missing_shots():
    err = _draft_service()._script_gap_error(_gap_plan())
    assert "脚本态" in err
    assert "第 2 镜" in err


def test_gap_error_reports_not_materialized_when_all_ready():
    """全 ready 但 clips 为空：不是缺素材，是还没物化——也要拦。"""
    err = _draft_service()._script_gap_error(_gap_plan(statuses=("ready", "ready")))
    assert "materialize" in err


def test_gap_error_silent_when_no_script_or_no_gap():
    svc = _draft_service()
    # 历史草稿没有 script 字段 → 不校验
    assert svc._script_gap_error({"clips": [{"document_id": "d"}]}) == ""
    # 有脚本、有 clips、无缺镜 → 放行
    assert (
        svc._script_gap_error(
            _gap_plan(statuses=("ready", "ready"), clips=[{"document_id": "d"}])
        )
        == ""
    )


def test_materialize_builds_clips_from_ready_shots():
    from internal.service.video_draft_service import apply_edit_to_plan

    plan = _gap_plan(statuses=("ready", "needs_edit", "needs_generate"))
    summary = apply_edit_to_plan(plan, {"op": "materialize"})

    assert len(plan["clips"]) == 2, "只物化 ready/needs_edit 且有 document_id 的镜次"
    assert plan["clips"][0]["document_id"] == "doc-1"
    assert plan["clips"][0]["in_sec"] == 0.0
    assert plan["clips"][0]["out_sec"] == 3.0
    assert plan["script"]["only"] is False, "物化后不再标记纯脚本态"
    assert "跳过" in summary and "第 3 镜" in summary


def test_materialize_requires_usable_shots():
    from internal.exception import ValidateErrorException
    from internal.service.video_draft_service import apply_edit_to_plan

    with pytest.raises(ValidateErrorException, match="没有可用素材"):
        apply_edit_to_plan(_gap_plan(statuses=("missing",)), {"op": "materialize"})


def test_materialize_does_not_need_path():
    """materialize 是整表操作，不要求 path（此前会被 _parse_edit_path 拒掉）。"""
    from internal.service.video_draft_service import apply_edit_to_plan

    plan = _gap_plan(statuses=("ready",))
    apply_edit_to_plan(plan, {"op": "materialize"})  # 不抛即可
    assert plan["clips"]


# ── 主页链接学习（2026-12-10：@钰安 真实主页实测） ─────────────────────────────
#
# 用户口径：「先让小钰去某账号上学习视频内容和剪辑节奏，沉淀成风格 skill」——
# 输入是**账号主页链接**（xhslink 短链），不是单篇笔记。此前 resolve_video_urls
# 只按单页抓直链，主页 HTML 里没有视频直链 → 返回空 → 工具报「解析不出直链」。
#
# 实测形态（2026-12-10，m.xiaohongshu.com / www 主页 SSR）：
#   __INITIAL_STATE__.user.notes 是 **list of list**（按 tab 分组，[0] 为已发布），
#   每项 { id, noteCard: { type: 'video', displayTitle, cover }, xsecToken }；
#   未登录访问短链会 302 到 /login?redirectPath=<urlencoded profile URL>&xsec_token=...

_MINI_PROFILE_HTML = (
    '<script>window.__INITIAL_STATE__={"user":{"notes":[['
    '{"id":"6add96e5000000002c031d72","xsecToken":"TOK1",'
    '"noteCard":{"type":"video","displayTitle":"标题一"}},'
    '{"id":"6ad9ef2b00000000330200c7","xsecToken":"TOK2",'
    '"noteCard":{"type":"video","displayTitle":"标题二"}}'
    '],[{"id":"6acdf671000000001802a5aa","noteCard":{"type":"normal"}}]]}}}</script>'
)


def test_extract_profile_target_from_login_redirect_path():
    """短链未登录时 302 到登录页，目标主页在 redirectPath（urlencoded）里。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        extract_profile_target,
    )

    html = (
        '<a href="https://www.xiaohongshu.com/login?redirectPath='
        'http%3A%2F%2Fwww.xiaohongshu.com%2Fuser%2Fprofile%2F6534922e000000000d005e2f'
        '%3Fxsec_token%3DABC%253D%26xsec_source%3Dapp_share">登录</a>'
    )
    user_id, token = extract_profile_target(html)
    assert user_id == "6534922e000000000d005e2f"
    assert token.startswith("ABC")


def test_parse_profile_notes_reads_list_of_lists():
    """主页 notes 是 list of list：必须按 tab 分组展开，且只取 video 类型。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        parse_profile_notes,
    )

    notes = parse_profile_notes(_MINI_PROFILE_HTML, limit=5)
    assert [n["id"] for n in notes] == [
        "6add96e5000000002c031d72",
        "6ad9ef2b00000000330200c7",
    ], "非 video 类型（normal）不该进来"
    assert notes[0]["xsec_token"] == "TOK1"


def test_parse_profile_notes_survives_undefined_tokens():
    """SSR 里存在 JS 的 undefined（非法 JSON），解析必须容错而不是整体失败。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        parse_profile_notes,
    )

    html = _MINI_PROFILE_HTML.replace('"displayTitle":"标题一"', '"displayTitle":undefined')
    notes = parse_profile_notes(html, limit=5)
    assert len(notes) == 2


def test_resolve_video_urls_walks_profile_notes(monkeypatch):
    """主页链接：主页 → 笔记列表 → 逐篇抓直链（每篇取首条可用直链）。"""
    import importlib

    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn"
    )

    def fake_fetch(url, *, timeout=20, cookie_header=""):
        if "user/profile" in url:
            return _MINI_PROFILE_HTML
        if "6add96e5000000002c031d72" in url:
            return (
                '<script>window.__INITIAL_STATE__={"video":{"media":{"stream":{"h264":['
                '{"masterUrl":"http:\u002F\u002Fsns-video-qc.xhscdn.com\u002Fv1.mp4?sign=a"}]}}}}'
                "</script>"
            )
        if "6ad9ef2b00000000330200c7" in url:
            return (
                '<script>window.__INITIAL_STATE__={"video":{"media":{"stream":{"h264":['
                '{"masterUrl":"http:\u002F\u002Fsns-video-qc.xhscdn.com\u002Fv2.mp4?sign=b"}]}}}}'
                "</script>"
            )
        return ""

    monkeypatch.setattr(mod, "_fetch_text", fake_fetch)
    urls = mod.resolve_video_urls(
        "https://www.xiaohongshu.com/user/profile/6534922e000000000d005e2f", limit=5
    )
    assert len(urls) == 2
    assert urls[0].endswith("v1.mp4?sign=a")
    assert urls[1].endswith("v2.mp4?sign=b")


def test_resolve_video_urls_short_link_resolves_profile(monkeypatch):
    """短链：先解析 redirectPath 拿到主页，再走主页枚举。"""
    import importlib

    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn"
    )

    login_page = (
        'https://www.xiaohongshu.com/login?redirectPath='
        'http%3A%2F%2Fwww.xiaohongshu.com%2Fuser%2Fprofile%2F6534922e000000000d005e2f'
        '%3Fxsec_token%3DTOK%253D'
    )

    def fake_fetch(url, *, timeout=20, cookie_header=""):
        if "xhslink.com" in url:
            return f'<a href="{login_page}">go</a>'
        if "user/profile" in url:
            return _MINI_PROFILE_HTML
        return (
            '<script>window.__INITIAL_STATE__={"video":{"media":{"stream":{"h264":['
            '{"masterUrl":"http:\u002F\u002Fsns-video-qc.xhscdn.com\u002Fv1.mp4"}]}}}}'
            "</script>"
        )

    monkeypatch.setattr(mod, "_fetch_text", fake_fetch)
    urls = mod.resolve_video_urls("https://xhslink.com/o/rYJIKxPWeG", limit=1)
    assert len(urls) == 1
    assert urls[0].endswith("v1.mp4")


def test_build_cookie_header_filters_to_xhs_domains():
    """cookie 头只带小红书域；空名/非 xhs 域必须剔除（防把无关站点凭证带出去）。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        _build_cookie_header_from_state,
    )

    state = {
        "cookies": [
            {"name": "web_session", "value": "v1", "domain": ".xiaohongshu.com"},
            {"name": "a1", "value": "v2", "domain": "www.xiaohongshu.com"},
            {"name": "access-token-creator.xiaohongshu.com", "value": "v3", "domain": "creator.xiaohongshu.com"},
            {"name": "sessionid", "value": "leak", "domain": ".douyin.com"},
            {"name": "", "value": "x", "domain": ".xiaohongshu.com"},
            {"bad": "shape"},
        ]
    }
    header = _build_cookie_header_from_state(state)
    assert "web_session=v1" in header
    assert "a1=v2" in header
    assert "access-token-creator.xiaohongshu.com=v3" in header
    assert "douyin" not in header and "leak" not in header
    assert _build_cookie_header_from_state(None) == ""


def test_parse_profile_nickname_reads_basic_info():
    """昵称是风格技能的归属依据（此前回退成 URL，导致每次学都新建一行 skill）。"""
    from internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn import (
        parse_profile_nickname,
    )

    html = (
        '<script>window.__INITIAL_STATE__={"user":{"userPageData":'
        '{"basicInfo":{"nickname":"钰安","redId":"YL13141"}},'
        '"notes":[[{"id":"x","noteCard":{"type":"video"}}]]}}</script>'
    )
    assert parse_profile_nickname(html) == "钰安"
    assert parse_profile_nickname("<html>登录页</html>") == ""


def test_resolve_profile_owner_name_uses_short_link(monkeypatch):
    """短链 → 落地页 redirectPath → 主页 SSR → 昵称。"""
    import importlib

    mod = importlib.import_module(
        "internal.core.tools.builtin_tools.providers.video_edit_tools.video_style_learn"
    )
    login_page = (
        '<a href="https://www.xiaohongshu.com/login?redirectPath='
        'http%3A%2F%2Fwww.xiaohongshu.com%2Fuser%2Fprofile%2F6534922e000000000d005e2f%3Fxsec_token%3DT">x</a>'
    )
    profile_html = (
        '<script>window.__INITIAL_STATE__={"user":{"userPageData":'
        '{"basicInfo":{"nickname":"钰安"}},"notes":[[]]}}</script>'
    )

    def fake_fetch(url, *, timeout=20, cookie_header=""):
        if "xhslink.com" in url:
            return login_page
        return profile_html

    monkeypatch.setattr(mod, "_fetch_text", fake_fetch)
    assert mod.resolve_profile_owner_name("https://xhslink.com/o/abc") == "钰安"
