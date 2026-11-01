"""出片草稿服务单测（路径编辑原语 / 版本化 / 校验权威）。

用户语义（2026-10-15）：一键成片后预览的应是**草稿**而非成片——可手动调整或让小钰
精调微调；每一步有迹可循（版本历史）；精准调节参数（路径编辑原语）。
"""

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from internal.exception import NotFoundException, ValidateErrorException
from internal.service.video_draft_service import (
    VideoDraftService,
    apply_edit_to_plan,
    summarize_plan,
)


# ──────────────────────────────────────────────────────────────────────────── #
#  纯函数：路径编辑原语
# ──────────────────────────────────────────────────────────────────────────── #


def _plan() -> dict:
    return {
        "clips": [
            {
                "document_id": "d1", "in_sec": 0.0, "out_sec": 8.2, "speed": 1.0,
                "grade": "warm_soft", "stabilize": False, "denoise": True,
                "knowledge_base_id": "kb1",
            },
            {
                "document_id": "d2", "in_sec": 1.0, "out_sec": 6.0, "speed": 1.0,
                "grade": "warm_soft", "stabilize": False, "denoise": True,
                "knowledge_base_id": "kb1",
            },
        ],
        "transitions": {"type": "fade", "duration_sec": 0.4},
        "audio": {
            "loudness_lufs": -14.0,
            "bgm": {
                "document_id": "m1", "gain_db": -18.0, "duck": True, "loop": True,
                "in_sec": 0.0, "fade_out_sec": 2.0, "knowledge_base_id": "kb1",
            },
        },
        "subtitles": {
            "cues": [
                {"start": 0.5, "end": 2.0, "text": "开场", "role": "title"},
                {"start": 3.0, "end": 5.0, "text": "正文", "role": "default"},
            ]
        },
        "overlays": [],
        "output": {"width": 1080, "height": 1920, "fps": 30, "name": "成片"},
    }


def test_set_scalar_path_updates_value_and_summary():
    plan = _plan()
    summary = apply_edit_to_plan(plan, {"path": "clips[1].out_sec", "value": 5.0})
    assert plan["clips"][1]["out_sec"] == 5.0
    assert "clips[1].out_sec" in summary and "5" in summary


def test_set_nested_and_whole_array_paths():
    plan = _plan()
    apply_edit_to_plan(plan, {"path": "audio.bgm.gain_db", "value": -22})
    assert plan["audio"]["bgm"]["gain_db"] == -22

    new_clips = [{"document_id": "d9", "in_sec": 0, "out_sec": 3, "speed": 1.0,
                  "grade": "none", "stabilize": False, "denoise": True,
                  "knowledge_base_id": "kb1"}]
    apply_edit_to_plan(plan, {"path": "clips", "value": new_clips})
    assert len(plan["clips"]) == 1 and plan["clips"][0]["document_id"] == "d9"


def test_set_subtitle_cue_element_and_text():
    plan = _plan()
    apply_edit_to_plan(plan, {"path": "subtitles.cues[1].text", "value": "新文案"})
    assert plan["subtitles"]["cues"][1]["text"] == "新文案"

    apply_edit_to_plan(
        plan,
        {"path": "subtitles.cues[0]", "value": {"start": 0, "end": 1, "text": "改", "role": "default"}},
    )
    assert plan["subtitles"]["cues"][0]["text"] == "改"


def test_append_remove_move_array_ops():
    plan = _plan()
    summary = apply_edit_to_plan(
        plan,
        {"path": "clips", "op": "append", "value": {
            "document_id": "d3", "in_sec": 0, "out_sec": 2, "speed": 1.0,
            "grade": "none", "stabilize": False, "denoise": True, "knowledge_base_id": "kb1",
        }},
    )
    assert len(plan["clips"]) == 3 and "新增一项" in summary

    apply_edit_to_plan(plan, {"path": "subtitles.cues[0]", "op": "remove"})
    assert len(plan["subtitles"]["cues"]) == 1
    assert plan["subtitles"]["cues"][0]["text"] == "正文"

    move_summary = apply_edit_to_plan(plan, {"path": "clips", "op": "move", "from": 0, "to": 2})
    assert plan["clips"][2]["document_id"] == "d1"
    assert "第 1 项移到第 3 位" in move_summary


def test_invalid_paths_and_ops_rejected_with_readable_errors():
    plan = _plan()
    with pytest.raises(ValidateErrorException, match="非法的编辑路径"):
        apply_edit_to_plan(plan, {"path": "clips[x].in_sec", "value": 1})
    with pytest.raises(ValidateErrorException, match="编辑路径不存在"):
        apply_edit_to_plan(plan, {"path": "clips[9].in_sec", "value": 1})
    with pytest.raises(ValidateErrorException, match="不支持的编辑操作"):
        apply_edit_to_plan(plan, {"path": "clips", "op": "explode"})
    with pytest.raises(ValidateErrorException, match="remove 仅支持删除数组元素"):
        apply_edit_to_plan(plan, {"path": "clips[0].speed", "op": "remove"})
    with pytest.raises(ValidateErrorException, match="索引超出范围"):
        apply_edit_to_plan(plan, {"path": "clips", "op": "move", "from": 0, "to": 9})
    with pytest.raises(ValidateErrorException, match="append 的目标必须是数组"):
        apply_edit_to_plan(plan, {"path": "clips[0].document_id", "op": "append", "value": "x"})


def test_summarize_plan_reads_all_sections():
    summary = summarize_plan(_plan())
    assert "2 段" in summary and "约 13.2 秒" in summary  # 8.2 + 5.0
    assert "字幕 2 条" in summary and "开场大标题" in summary
    assert "BGM -18.0dB" in summary or "BGM -18dB" in summary
    assert "调色 warm_soft" in summary


# ──────────────────────────────────────────────────────────────────────────── #
#  服务层（stub DB，沿用平台草稿测试的模式）
# ──────────────────────────────────────────────────────────────────────────── #


class _QueryStub:
    def __init__(self, *, one_or_none_result=None, all_result=None):
        self._one_or_none_result = one_or_none_result
        self._all_result = all_result or []

    def filter(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def one_or_none(self):
        return self._one_or_none_result

    def all(self):
        return self._all_result


class _SessionStub:
    def __init__(self, queries=None):
        self._queries = list(queries or [])
        self.added = []

    def query(self, *_a, **_k):
        return self._queries.pop(0) if self._queries else _QueryStub()

    def add(self, value):
        self.added.append(value)


class _DBStub:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def auto_commit(self):
        yield self.session


def _service(session):
    return VideoDraftService(db=_DBStub(session))


def _draft_row(**overrides):
    base = dict(
        id=uuid4(),
        owner_account_id=uuid4(),
        title="抄经短片",
        plan=_plan(),
        version=1,
        status="draft",
        rendered_document_id=None,
        rendered_local_path="",
        last_error="",
        source_conversation_id=None,
        source_message_id=None,
        created_at=None,
        updated_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_create_draft_injects_default_knowledge_base_and_validates():
    session = _SessionStub()

    class _DynamicQuery(_QueryStub):
        def one_or_none(self_inner):
            return next(item for item in session.added if hasattr(item, "title"))

    # 写后重查：create 之后服务会再查一次（返回刚创建的行，模拟真实 DB 回读）
    session._queries.append(_DynamicQuery())
    service = _service(session)
    plan = _plan()
    plan["clips"][0]["knowledge_base_id"] = ""  # 缺省知识库 → 由服务注入
    plan["audio"]["bgm"]["knowledge_base_id"] = ""

    payload = service.create_draft(
        account_id=uuid4(), title="", plan=plan, knowledge_base_id="kb-default"
    )

    assert payload["version"] == 1 and payload["status"] == "draft"
    assert "2 段" in payload["summary"]
    # 注入发生在服务内部的深拷贝上（不改调用方对象），落库行可见注入结果
    draft_row = next(
        item for item in session.added if getattr(item, "plan", None) and hasattr(item, "title")
    )
    assert draft_row.plan["clips"][0]["knowledge_base_id"] == "kb-default"
    assert draft_row.plan["audio"]["bgm"]["knowledge_base_id"] == "kb-default"
    # 已写入草稿行 + v1 revision
    assert any(getattr(item, "version", None) == 1 for item in session.added)

    with pytest.raises(ValidateErrorException, match="编辑计划不合法"):
        _service(_SessionStub()).create_draft(account_id=uuid4(), plan={"clips": []}, knowledge_base_id="kb")
    with pytest.raises(ValidateErrorException, match="plan 不能为空"):
        _service(_SessionStub()).create_draft(account_id=uuid4(), plan={}, knowledge_base_id="kb")


def test_apply_edits_bumps_version_and_records_revision():
    row = _draft_row()
    # 两次查询：开头取草稿 + 写后重查（同一行对象，version 已更新）
    session = _SessionStub([
        _QueryStub(one_or_none_result=row),
        _QueryStub(one_or_none_result=row),
    ])
    result = _service(session).apply_edits(
        account_id=row.owner_account_id,
        draft_id=row.id,
        edits=[{"path": "clips[1].out_sec", "value": 5.0}],
        edited_by="user",
    )

    assert row.version == 2
    assert row.plan["clips"][1]["out_sec"] == 5.0
    assert result["draft"]["version"] == 2
    assert "clips[1].out_sec" in result["change_summary"]
    revision = next(item for item in session.added if hasattr(item, "edited_by"))
    assert revision.version == 2 and revision.edited_by == "user"


def test_apply_edits_rejects_while_rendering_and_on_bad_edit():
    rendering = _draft_row(status="rendering")
    with pytest.raises(ValidateErrorException, match="正在渲染中"):
        _service(_SessionStub([_QueryStub(one_or_none_result=rendering)])).apply_edits(
            account_id=rendering.owner_account_id, draft_id=rendering.id,
            edits=[{"path": "clips[0].in_sec", "value": 1}],
        )

    row = _draft_row()
    with pytest.raises(ValidateErrorException, match="edits\\[0\\]"):
        _service(_SessionStub([_QueryStub(one_or_none_result=row)])).apply_edits(
            account_id=row.owner_account_id, draft_id=row.id,
            edits=[{"path": "clips[9].in_sec", "value": 1}],
        )


def test_apply_edits_normalizes_final_plan():
    """编辑结果必须过 normalize_plan（唯一校验权威）：非法终态被拒。"""
    row = _draft_row()
    with pytest.raises(ValidateErrorException, match="编辑后的计划不合法"):
        _service(_SessionStub([_QueryStub(one_or_none_result=row)])).apply_edits(
            account_id=row.owner_account_id,
            draft_id=row.id,
            edits=[{"path": "clips", "value": []}],  # 空 clips → normalize_plan 拒绝
        )


def test_rollback_requires_existing_version_and_appends_new_version():
    row = _draft_row(version=3)
    revision_row = SimpleNamespace(version=1, plan=_plan(), change_summary="创建草稿")
    # 三次查询：取草稿 + 目标版本 + 写后重查
    session = _SessionStub([
        _QueryStub(one_or_none_result=row),
        _QueryStub(one_or_none_result=revision_row),
        _QueryStub(one_or_none_result=row),
    ])
    payload = _service(session).rollback(
        account_id=row.owner_account_id, draft_id=row.id, version=1
    )
    assert payload["version"] == 4  # 回滚也是新版本（历史保留）
    assert any(
        getattr(item, "change_summary", "") == "回滚到 v1" for item in session.added
    )

    with pytest.raises(NotFoundException, match="没有 v9 版本"):
        _service(_SessionStub([
            _QueryStub(one_or_none_result=_draft_row()),
            _QueryStub(one_or_none_result=None),
        ])).rollback(account_id=uuid4(), draft_id=uuid4(), version=9)


def test_missing_or_foreign_draft_is_not_found():
    with pytest.raises(NotFoundException):
        _service(_SessionStub([_QueryStub(one_or_none_result=None)])).get_owned_row(
            account_id=uuid4(), draft_id=uuid4()
        )


# ──────────────────────────────────────────────────────────────────────────── #
#  渲染：提交 / 执行分离（异步语义——2026-10-16）
# ──────────────────────────────────────────────────────────────────────────── #


def test_start_render_marks_rendering_and_dispatches_task(monkeypatch):
    """提交语义：置 rendering + 派发 Celery（派发点）+ 立即返回，不等待渲染。"""
    import internal.task.video_edit_tasks as tasks

    row = _draft_row()
    session = _SessionStub([
        _QueryStub(one_or_none_result=row),  # 取草稿
        _QueryStub(one_or_none_result=row),  # 写后重查
    ])
    dispatched = []

    class _TaskStub:
        @staticmethod
        def delay(draft_id, account_id, device_id=""):
            dispatched.append((draft_id, account_id, device_id))

    monkeypatch.setattr(tasks, "render_video_draft_task", _TaskStub)
    result = _service(session).start_render(
        account=SimpleNamespace(id=row.owner_account_id), draft_id=row.id
    )

    assert row.status == "rendering"
    assert result["queued"] is True
    assert result["draft"]["status"] == "rendering"
    assert dispatched == [(str(row.id), str(row.owner_account_id), "")]


def test_start_render_rejects_while_rendering_in_progress():
    row = _draft_row(status="rendering")
    session = _SessionStub([_QueryStub(one_or_none_result=row)])
    with pytest.raises(ValidateErrorException, match="正在渲染中"):
        _service(session).start_render(
            account=SimpleNamespace(id=row.owner_account_id), draft_id=row.id
        )


def test_execute_render_updates_status_from_engine_result(monkeypatch):
    """执行语义：ok → rendered + document_id；失败 → failed + last_error。"""
    import internal.service.video_edit_service as edit_mod

    class _EditServiceStub:
        def __init__(self, result):
            self._result = result

        def render_finish_plan(self, **_kwargs):
            return self._result

    account = SimpleNamespace(id=uuid4())

    # 成功路径
    row = _draft_row(status="rendering")
    session = _SessionStub([
        _QueryStub(one_or_none_result=row),
        _QueryStub(one_or_none_result=row),
    ])
    monkeypatch.setattr(
        edit_mod, "VideoEditService",
        lambda: _EditServiceStub(
            {"ok": True, "document_id": "doc-1", "message": "成片已完成"}
        ),
    )
    result = _service(session).execute_render(account=account, draft_id=row.id)
    assert row.status == "rendered" and row.rendered_document_id == "doc-1"
    assert result["render"]["ok"] is True

    # 失败路径（设备离线）：状态置 failed，原因写入 last_error（工作台可见）
    row2 = _draft_row(status="rendering")
    session2 = _SessionStub([
        _QueryStub(one_or_none_result=row2),
        _QueryStub(one_or_none_result=row2),
    ])
    monkeypatch.setattr(
        edit_mod, "VideoEditService",
        lambda: _EditServiceStub({"ok": False, "error": "未找到可用的桌面设备"}),
    )
    result2 = _service(session2).execute_render(account=account, draft_id=row2.id)
    assert row2.status == "failed"
    assert "桌面设备" in row2.last_error
    assert result2["render"]["ok"] is False


# ── 成片播放直链（2026-10-19 实测缺陷守卫） ──────────────────────────────
#
# 背景：载荷只给 rendered_document_id（云端库时连本地路径都没有），Agent 想核验成片
# 时无从下手——实测它转去用终端**全盘 find *.mp4**、按字节大小反查文件，13 分钟耗尽
# 在搜盘上。修法：草稿载荷补 rendered_url（复用知识库同一注入器）。

def test_build_payload_leaves_rendered_url_empty_without_output():
    row = _draft_row()
    payload = _service(_SessionStub()).build_payload(row)
    assert payload["rendered_url"] == "", "未渲染的草稿不应给出直链"


def test_build_payload_resolves_rendered_url(monkeypatch):
    import app.http.module as module

    document = SimpleNamespace(id=uuid4(), playback_url="")

    class _KBStub:
        def _enrich_document_previews(self, documents):  # noqa: D401 - 测试替身
            for item in documents:
                item.playback_url = "https://cdn.example.com/out.mp4"

    class _InjectorStub:
        def get(self, _cls):
            return _KBStub()

    monkeypatch.setattr(module, "injector", _InjectorStub())
    session = _SessionStub([_QueryStub(one_or_none_result=document)])
    row = _draft_row(status="rendered", rendered_document_id=document.id)
    payload = _service(session).build_payload(row)
    assert payload["rendered_url"] == "https://cdn.example.com/out.mp4"


def test_build_payload_swallows_resolution_errors(monkeypatch):
    import app.http.module as module

    class _InjectorStub:
        def get(self, _cls):
            raise RuntimeError("DI 不可用")

    monkeypatch.setattr(module, "injector", _InjectorStub())
    session = _SessionStub([_QueryStub(one_or_none_result=None)])
    row = _draft_row(status="rendered", rendered_document_id=uuid4())
    payload = _service(session).build_payload(row)
    assert payload["rendered_url"] == "", "直链是附加信息，解析失败不该影响载荷"
    assert payload["draft_id"] == str(row.id)


class _FilterRecordingQuery(_QueryStub):
    """记录 filter 条件的查询替身：验证会话隔离过滤确实下推到 SQL。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.filters = []

    def filter(self, *criteria, **_kwargs):
        self.filters.extend(criteria)
        return self


def test_list_payloads_filters_by_source_conversation():
    conversation_id = uuid4()
    query = _FilterRecordingQuery(all_result=[_draft_row(source_conversation_id=conversation_id)])
    service = _service(_SessionStub([query]))

    payloads = service.list_payloads(
        account_id=uuid4(), conversation_id=str(conversation_id)
    )

    assert len(payloads) == 1
    # 过滤条件必须包含 source_conversation_id（草稿按会话隔离，不返回其他会话的草稿）
    assert any("source_conversation_id" in str(criteria) for criteria in query.filters)


def test_list_payloads_rejects_invalid_conversation_id():
    service = _service(_SessionStub([]))

    with pytest.raises(ValidateErrorException, match="conversation_id"):
        service.list_payloads(account_id=uuid4(), conversation_id="not-a-uuid")
