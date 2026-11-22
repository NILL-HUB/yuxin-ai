"""参考视频拆解工作流模板（对标学习 → 拆片包）。

用途
----
用户给一条参考/对标视频，要「拆解它怎么做的、想复刻同款」时，模型调用一次
``wf_reference_study``，由工作流在用户设备执行 rea-video decompose，返回
VIDEO.md 摘要（镜头/制作方式/节奏/包装/声音/复刻方案）与报告目录。

与 video_studio 组合
--------------------
指挥官先调 `wf_reference_study` 拿拆解摘要，再把摘要作为 ``wf_video_studio``
的 ``requirements``/``topic`` 输入，即可按原片节奏与包装复刻；两步都是确定性
工作流，不需要模型在现场反复编排。
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from internal.core.workflow.entities.workflow_entity import WorkflowConfig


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


def build_reference_study_workflow(
    *,
    account_id: UUID | str,
    name: str = "reference_study",
    description: str = (
        "参考视频拆解：逐镜头判定实拍/AI/3D/代码渲染，拆相机运镜、打光调色、"
        "字幕时间轴与样式、音效卡拍，并给出复刻方案。用户给出对标视频、问"
        "「这条怎么做的/是不是 AI/怎么复刻/做一条同款」时调用。"
    ),
) -> WorkflowConfig:
    """构造「参考视频拆解」工作流（start → video_deconstruct → end）。"""
    start_id, tool_id, end_id = uuid4(), uuid4(), uuid4()

    nodes = [
        _node(
            start_id,
            "start",
            "开始",
            {"x": 0, "y": 0},
            inputs=[
                _var(
                    "reference_video",
                    _generated(),
                    required=True,
                    description=(
                        "参考视频：http(s) URL，或用户设备上可访问的文件路径。"
                        "知识库素材请先落到设备（或传云端签名 URL）。"
                    ),
                ),
                _var(
                    "lang",
                    _generated(),
                    required=False,
                    description="报告语言：zh（默认）/ en",
                ),
            ],
        ),
        _node(
            tool_id,
            "tool",
            "逆向拆解",
            {"x": 60, "y": 0},
            tool_type="builtin_tool",
            provider_id="host_os",
            tool_id="video_deconstruct",
            inputs=[
                _var("video", _ref(start_id, "reference_video")),
                _var("lang", _ref(start_id, "lang"), required=False),
            ],
            outputs=[_var("text", _generated())],
        ),
        _node(
            end_id,
            "end",
            "结束",
            {"x": 120, "y": 0},
            outputs=[_var("result", _ref(tool_id, "text"))],
        ),
    ]

    edges = [
        _edge(start_id, "start", tool_id, "tool"),
        _edge(tool_id, "tool", end_id, "end"),
    ]

    return WorkflowConfig(
        account_id=account_id if isinstance(account_id, UUID) else UUID(str(account_id)),
        name=name,
        description=description,
        nodes=nodes,
        edges=edges,
    )


def workflow_graph(config: WorkflowConfig) -> dict:
    """逐节点多态 dump（与 video_studio 相同：直接 model_dump 会丢子类字段）。"""
    return {
        "nodes": [node.model_dump(mode="json") for node in config.nodes],
        "edges": [edge.model_dump(mode="json") for edge in config.edges],
    }
