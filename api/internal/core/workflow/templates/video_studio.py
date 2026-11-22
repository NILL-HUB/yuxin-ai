"""视频创作工作流模板（C1：素材检索 → 批量分析 → LLM 规划 → 精修出片）。

设计目的
--------
把「视频精剪」从每轮 ReAct 现场编排（2026-11-22 实测单任务 105 万 tokens /
246 条推理记录）沉淀成**一条确定性工作流**：模型只需调用一次 ``wf_video_studio``，
后续检索、批量分析、计划生成、出片由工作流节点顺序执行。

节点链
------
start（kb_name / topic / duration / aspect / requirements）
  → tool  list_knowledge_base_documents（列出素材 + 时间线段落）
  → code  提取视频类 document_id 与精简素材清单
  → tool  video_batch_analyze（并行分析，≤12 段）
  → llm   生成 video_finish 的编辑计划（严格 JSON）
  → code  校验/清洗计划 JSON（失败给出可读错误）
  → tool  video_finish（成片精修）
  → end   透传成品结果

约束（与引擎对齐）
------------------
- 工作流变量层只声明标量类型；``plan``/``document_ids`` 以 JSON 字符串跨节点传递，
  由 ToolNode 的 ``coerce_json_inputs`` 按工具 args_schema 还原为 dict/list；
- code 节点经沙箱执行（能力域 ``workflow_code``），失败信息保留可读原因；
- LLM 节点需要外部传入 ``model_config``（模型池绑定），模板本身不硬编码模型。
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from internal.core.workflow.entities.workflow_entity import WorkflowConfig


_PICK_CODE = '''
import json


def main(params):
    raw = params.get("docs") or "{}"
    try:
        data = json.loads(raw)
    except Exception:
        return {"document_ids": "[]", "materials": "[]"}
    documents = data.get("documents") or []
    ids = []
    brief = []
    for doc in documents:
        if str(doc.get("media_type") or "") != "video":
            continue
        doc_id = str(doc.get("document_id") or "")
        if not doc_id:
            continue
        ids.append(doc_id)
        brief.append({"document_id": doc_id, "name": str(doc.get("name") or "")})
        if len(ids) >= 12:
            break
    return {
        "document_ids": json.dumps(ids, ensure_ascii=False),
        "materials": json.dumps(brief, ensure_ascii=False),
    }
'''


_CHECK_PLAN_CODE = '''
import json


def main(params):
    raw = str(params.get("plan_text") or "").strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start:end + 1]
    try:
        plan = json.loads(raw)
    except Exception as exc:
        raise ValueError("剪辑计划不是合法 JSON：%s" % exc)
    if not isinstance(plan, dict):
        raise ValueError("剪辑计划必须是 JSON 对象")
    clips = plan.get("clips")
    if not isinstance(clips, list) or not clips:
        raise ValueError("剪辑计划缺少 clips（素材片段列表）")
    for index, clip in enumerate(clips):
        if not isinstance(clip, dict) or not clip.get("document_id"):
            raise ValueError("第 %d 段缺少 document_id" % (index + 1))
        try:
            in_sec = float(clip.get("in_sec", 0) or 0)
            out_sec = float(clip.get("out_sec", 0) or 0)
        except (TypeError, ValueError):
            raise ValueError("第 %d 段的 in_sec/out_sec 不是数字" % (index + 1))
        if out_sec <= in_sec:
            raise ValueError("第 %d 段出点必须大于入点" % (index + 1))
    return {"plan": json.dumps(plan, ensure_ascii=False)}
'''


def _var(
    name: str,
    value: dict[str, Any],
    *,
    var_type: str = "string",
    required: bool = True,
    description: str = "",
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "required": required,
        "type": var_type,
        "value": value,
    }


def _ref(node_id: UUID, var_name: str) -> dict[str, Any]:
    return {"type": "ref", "content": {"ref_node_id": str(node_id), "ref_var_name": var_name}}


def _literal(content: Any) -> dict[str, Any]:
    return {"type": "literal", "content": content}


def _generated() -> dict[str, Any]:
    return {"type": "generated", "content": ""}


def _node(node_id: UUID, node_type: str, title: str, position: dict[str, int], **extra: Any) -> dict[str, Any]:
    payload = {
        "id": str(node_id),
        "node_type": node_type,
        "title": title,
        "description": "",
        "position": position,
    }
    payload.update(extra)
    return payload


def _edge(source: UUID, source_type: str, target: UUID, target_type: str) -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "source": str(source),
        "source_type": source_type,
        "target": str(target),
        "target_type": target_type,
    }


def build_video_studio_workflow(
    *,
    account_id: UUID | str,
    model_config: dict[str, Any],
    name: str = "video_studio",
    description: str = (
        "视频创作：按主题/素材库检索素材，批量分析画面与字幕，生成剪辑计划并精修出片。"
        "当用户要求把知识库里的视频剪成短视频（加字幕/配乐/竖屏）时调用。"
    ),
) -> WorkflowConfig:
    """构造「视频创作」工作流配置（供落库为 workflow App / wf_ 工具）。"""
    start_id, list_id, pick_id, batch_id, llm_id, check_id, finish_id, end_id = (
        uuid4() for _ in range(8)
    )

    nodes = [
        _node(
            start_id,
            "start",
            "开始",
            {"x": 0, "y": 0},
            inputs=[
                _var(
                    "kb_name",
                    _generated(),
                    required=True,
                    description="素材所在知识库名称（如「抄经佛歌素材库」）",
                ),
                _var(
                    "topic",
                    _generated(),
                    required=False,
                    description="成片主题/风格（可选）",
                ),
                _var(
                    "duration",
                    _generated(),
                    required=False,
                    description="目标时长秒数（可选，默认 30）",
                ),
                _var(
                    "aspect",
                    _generated(),
                    required=False,
                    description="画幅（可选，默认 9:16 竖屏）",
                ),
                _var(
                    "requirements",
                    _generated(),
                    required=False,
                    description="额外要求（可选，如字幕/BGM/节奏）",
                ),
            ],
        ),
        _node(
            list_id,
            "tool",
            "列出知识库素材",
            {"x": 60, "y": 0},
            tool_type="builtin_tool",
            provider_id="knowledge_base_tools",
            tool_id="list_knowledge_base_documents",
            inputs=[
                _var("knowledge_base_id", _ref(start_id, "kb_name")),
                _var("limit", _literal(50), var_type="int", required=False),
                _var("with_segments", _literal(True), var_type="boolean", required=False),
            ],
            outputs=[_var("text", _generated())],
        ),
        _node(
            pick_id,
            "code",
            "筛选视频素材",
            {"x": 120, "y": 0},
            code=_PICK_CODE,
            inputs=[_var("docs", _ref(list_id, "text"))],
            outputs=[
                _var("document_ids", _generated()),
                _var("materials", _generated()),
            ],
        ),
        _node(
            batch_id,
            "tool",
            "批量分析素材",
            {"x": 180, "y": 0},
            tool_type="builtin_tool",
            provider_id="vision_tools",
            tool_id="video_batch_analyze",
            inputs=[
                _var("document_ids", _ref(pick_id, "document_ids")),
                _var("frame_count", _literal(4), var_type="int", required=False),
                _var("concurrency", _literal(3), var_type="int", required=False),
                _var("prompt", _ref(start_id, "requirements"), required=False),
            ],
            outputs=[_var("text", _generated())],
        ),
        _node(
            llm_id,
            "llm",
            "生成剪辑计划",
            {"x": 240, "y": 0},
            model_config=model_config,
            prompt=(
                "你是短视频剪辑师。根据素材清单与逐段画面分析，设计一条可发布的短视频，"
                "只输出一个 JSON 对象（不要解释、不要 Markdown 代码块）。\n"
                "素材清单：{{#" + str(pick_id) + ".materials#}}\n"
                "逐段画面分析：{{#" + str(batch_id) + ".text#}}\n"
                "目标：时长 {{#" + str(start_id) + ".duration#}} 秒（空或 0 时按 30 秒）；"
                "画幅 {{#" + str(start_id) + ".aspect#}}（空时 9:16）；"
                "主题：{{#" + str(start_id) + ".topic#}}；额外要求：{{#" + str(start_id) + ".requirements#}}\n"
                "输出 schema：\n"
                '{"clips":[{"document_id":"素材id","in_sec":0,"out_sec":4}],'
                '"transitions":{"type":"fade","duration_sec":0.4},'
                '"audio":{"loudness_lufs":-14,"bgm":{"document_id":"","gain_db":-18,"duck":true}},'
                '"subtitles":{"cues":[{"start":0,"end":3,"text":"标题","role":"title"}],"safe_area":true},'
                '"output":{"width":1080,"height":1920,"fps":30,"name":"成片名"}}\n'
                "规则：每段 2–5 秒、首尾干净；总长接近目标时长；字幕每行不超过 14 字；"
                "首条 cue 用 role=title 作为开场大标题；没有合适 BGM 时 bgm.document_id 留空。"
            ),
            outputs=[_var("output", _generated())],
        ),
        _node(
            check_id,
            "code",
            "校验剪辑计划",
            {"x": 300, "y": 0},
            code=_CHECK_PLAN_CODE,
            inputs=[_var("plan_text", _ref(llm_id, "output"))],
            outputs=[_var("plan", _generated())],
        ),
        _node(
            finish_id,
            "tool",
            "精修出片",
            {"x": 360, "y": 0},
            tool_type="builtin_tool",
            provider_id="video_edit_tools",
            tool_id="video_finish",
            inputs=[
                _var("knowledge_base_id", _ref(start_id, "kb_name")),
                _var("plan", _ref(check_id, "plan")),
            ],
            outputs=[_var("text", _generated())],
        ),
        _node(
            end_id,
            "end",
            "结束",
            {"x": 420, "y": 0},
            outputs=[_var("result", _ref(finish_id, "text"))],
        ),
    ]

    edges = [
        _edge(start_id, "start", list_id, "tool"),
        _edge(list_id, "tool", pick_id, "code"),
        _edge(pick_id, "code", batch_id, "tool"),
        _edge(batch_id, "tool", llm_id, "llm"),
        _edge(llm_id, "llm", check_id, "code"),
        _edge(check_id, "code", finish_id, "tool"),
        _edge(finish_id, "tool", end_id, "end"),
    ]

    return WorkflowConfig(
        account_id=account_id if isinstance(account_id, UUID) else UUID(str(account_id)),
        name=name,
        description=description,
        nodes=nodes,
        edges=edges,
    )


def workflow_graph(config: WorkflowConfig) -> dict:
    """把 WorkflowConfig 序列化为可落库的 graph（nodes/edges）。

    注意：不能直接用 ``config.model_dump()``——``WorkflowConfig.nodes`` 声明为
    ``list[BaseNodeData]``，pydantic 会按父类序列化，子类字段（LLM 的 prompt、
    tool 的 provider_id 等）会全部丢失（发布校验会报「prompt 缺失」）。
    这里逐节点 dump，保留多态字段。
    """
    return {
        "nodes": [node.model_dump(mode="json") for node in config.nodes],
        "edges": [edge.model_dump(mode="json") for edge in config.edges],
    }
