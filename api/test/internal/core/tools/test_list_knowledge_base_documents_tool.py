"""list_knowledge_base_documents 内置工具测试。

背景（2026-10-13 实测）：小钰没有"列素材"入口时只能猜素材名，video_concat 连续
「找不到素材」直至迭代耗尽——本工具是剪辑链路的前置入口，必须稳定给出
真实素材名/id 与时间线段落（含起止秒）。
"""

import importlib
import json
from types import SimpleNamespace
from uuid import uuid4

from internal.core.tools.builtin_tools.providers.knowledge_base_tools.list_knowledge_base_documents import (
    ListKnowledgeBaseDocumentsTool,
    list_knowledge_base_documents,
)


module = importlib.import_module(
    "internal.core.tools.builtin_tools.providers.knowledge_base_tools.list_knowledge_base_documents"
)


def test_factory_returns_tool_with_expected_name():
    tool = list_knowledge_base_documents()
    assert isinstance(tool, ListKnowledgeBaseDocumentsTool)
    assert tool.name == "list_knowledge_base_documents"


def test_requires_account():
    tool = ListKnowledgeBaseDocumentsTool()
    payload = json.loads(tool._run(knowledge_base_id="抄经佛歌素材库"))
    assert payload["ok"] is False
    assert "账号" in payload["error"]


def test_resolve_failure_returns_readable_error(monkeypatch):
    monkeypatch.setattr(module, "_load_account", lambda account_id: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(
        "internal.core.tools.builtin_tools.providers.video_edit_tools._refs.resolve_kb_ref",
        lambda account_id, ref: (None, json.dumps({"ok": False, "error": "找不到知识库"})),
    )
    tool = ListKnowledgeBaseDocumentsTool(account_id=str(uuid4()))
    payload = json.loads(tool._run(knowledge_base_id="不存在"))
    assert payload["ok"] is False
    assert payload["error"] == "找不到知识库"


def test_segment_brief_reads_metadata_underscore():
    """段落属性是 metadata_（列名 metadata 与 SQLAlchemy Base.metadata 冲突）。

    回归守卫：曾误用 segment.metadata（取到 MetaData 对象）→ 起止秒恒为 None，
    模型无法按时间选段。
    """
    segment = SimpleNamespace(
        position=2,
        content="画面主体是一位身着中式上衣的女教师，手持麦克风领唱",
        metadata_={"start_sec": 1.5, "end_sec": 6.4},
    )
    brief = module._segment_brief(segment)
    assert brief["segment_index"] == 2
    assert brief["start_sec"] == 1.5
    assert brief["end_sec"] == 6.4


def test_segment_brief_falls_back_to_transcript_range():
    segment = SimpleNamespace(
        position=1,
        content="还不遗忘的屋檐",
        metadata_={"transcript_segments": [{"start": 0.0, "end": 6.399}]},
    )
    brief = module._segment_brief(segment)
    assert brief["start_sec"] == 0.0
    assert brief["end_sec"] == 6.399


def test_factory_forwards_account_id():
    """工厂必须把 account_id 透传给工具实例。

    回归守卫：工厂丢弃 account_id 时，工具挂载成功却恒报「缺少账号信息」
    （build_builtin_tool 只负责把账号传进工厂）。
    """
    tool = list_knowledge_base_documents(account_id="acc-123")
    assert isinstance(tool, ListKnowledgeBaseDocumentsTool)
    assert tool.account_id == "acc-123"
