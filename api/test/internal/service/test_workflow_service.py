from types import SimpleNamespace
from uuid import uuid4
import random

import pytest

from internal.core.workflow.entities.node_entity import NodeType
from internal.entity.workflow_entity import WorkflowStatus
from internal.exception import FailException, ValidateErrorException
from internal.model import ApiTool, KnowledgeBase
from internal.service.workflow_service import WorkflowService as _WorkflowService


class _DummyQuery:
    def __init__(self, result):
        self.result = result

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def one_or_none(self):
        return self.result


class _DummySession:
    def __init__(self):
        self.query_result = None
        self.added = []
        self.commit_calls = 0

    def query(self, _model):
        return _DummyQuery(self.query_result)

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.commit_calls += 1


class _DummyDB:
    def __init__(self):
        self.session = _DummySession()


def _new_workflow_service(**kwargs):
    kwargs.setdefault("icon_generator_service", SimpleNamespace())
    return _WorkflowService(**kwargs)


def _build_service() -> _WorkflowService:
    return _new_workflow_service(
        db=_DummyDB(),
        builtin_provider_manager=SimpleNamespace(),
    )


def _build_create_req(tool_call_name: str = "wf_tool"):
    return SimpleNamespace(
        tool_call_name=SimpleNamespace(data=tool_call_name),
        data={
            "name": "workflow",
            "tool_call_name": tool_call_name,
            "icon": "https://a.com/wf.png",
            "description": "desc",
        },
    )


class TestWorkflowService:
    def test_create_workflow_should_raise_when_tool_call_name_duplicated(self):
        service = _build_service()
        service.db.session.query_result = SimpleNamespace(id=uuid4())

        with pytest.raises(ValidateErrorException):
            service.create_workflow(_build_create_req("dup_tool"), SimpleNamespace(id=uuid4()))

    def test_create_workflow_should_call_create_with_expected_payload(self, monkeypatch):
        service = _build_service()
        service.db.session.query_result = None
        account = SimpleNamespace(id=uuid4())

        captured = {}
        workflow = SimpleNamespace(id=uuid4())

        def fake_create(model, **kwargs):
            captured["model"] = model
            captured["kwargs"] = kwargs
            return workflow

        monkeypatch.setattr(service, "create", fake_create)

        result = service.create_workflow(_build_create_req(" wf_tool "), account)

        assert result is workflow
        assert captured["kwargs"]["account_id"] == account.id
        assert captured["kwargs"]["status"] == WorkflowStatus.DRAFT.value
        assert captured["kwargs"]["tool_call_name"] == "wf_tool"
        assert captured["kwargs"]["draft_graph"] == {"nodes": [], "edges": []}

    def test_generate_icon_preview_should_return_icon_url(self):
        service = _build_service()
        service.icon_generator_service = SimpleNamespace(
            generate_icon=lambda name, description: f"https://preview/{name}/{description or 'empty'}"
        )

        icon_url = service.generate_icon_preview("workflow-preview", "")

        assert icon_url == "https://preview/workflow-preview/empty"

    def test_generate_icon_preview_should_raise_fail_exception_when_generator_failed(self):
        service = _build_service()

        def _raise_preview_error(**_kwargs):
            raise RuntimeError("preview-failed")

        service.icon_generator_service = SimpleNamespace(
            generate_icon=_raise_preview_error
        )

        with pytest.raises(FailException):
            service.generate_icon_preview("workflow-preview", "desc")

    def test_build_executable_graph_should_keep_only_start_to_end_path(self):
        service = _build_service()
        start_id = uuid4()
        code_id = uuid4()
        dangling_id = uuid4()
        end_id = uuid4()
        graph = {
            "nodes": [
                {"id": str(start_id), "node_type": NodeType.START.value},
                {"id": str(code_id), "node_type": NodeType.CODE.value},
                {"id": str(dangling_id), "node_type": NodeType.CODE.value},
                {"id": str(end_id), "node_type": NodeType.END.value},
            ],
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": str(start_id),
                    "source_type": NodeType.START.value,
                    "target": str(code_id),
                    "target_type": NodeType.CODE.value,
                },
                {
                    "id": str(uuid4()),
                    "source": str(code_id),
                    "source_type": NodeType.CODE.value,
                    "target": str(end_id),
                    "target_type": NodeType.END.value,
                },
            ],
        }

        executable_graph = service._build_executable_graph(graph)

        node_ids = {node["id"] for node in executable_graph["nodes"]}
        assert str(start_id) in node_ids
        assert str(code_id) in node_ids
        assert str(end_id) in node_ids
        assert str(dangling_id) not in node_ids
        assert len(executable_graph["edges"]) == 2

    def test_prepare_tool_node_should_fill_default_fields_and_outputs(self):
        service = _build_service()
        prepared = service._prepare_tool_node(
            {
                "id": str(uuid4()),
                "node_type": NodeType.TOOL.value,
                "title": "ToolNode",
                "meta": {"type": "api_tool"},
            }
        )

        assert prepared["tool_type"] == "api_tool"
        assert prepared["provider_id"] == "default_provider"
        assert prepared["tool_id"] == "default_tool"
        assert prepared["params"] == {}
        assert prepared["inputs"] == []
        assert prepared["outputs"][0]["name"] == "text"

    def test_prepare_tool_node_should_keep_existing_outputs(self):
        service = _build_service()
        outputs = [{"name": "result", "type": "string", "value": {"type": "generated"}}]

        prepared = service._prepare_tool_node(
            {
                "id": str(uuid4()),
                "node_type": NodeType.TOOL.value,
                "title": "ToolNode",
                "outputs": outputs.copy(),
            }
        )

        assert prepared["outputs"] == outputs

    def test_validate_graph_should_trim_knowledge_base_ids_for_valid_graph(self):
        class _DatasetQuery:
            def __init__(self, datasets):
                self.datasets = datasets

            def filter(self, *_args, **_kwargs):
                return self

            def all(self):
                return self.datasets

        class _Session:
            def __init__(self, datasets):
                self.datasets = datasets

            def query(self, model):
                if model is KnowledgeBase:
                    return _DatasetQuery(self.datasets)
                raise AssertionError(f"unexpected model query: {model}")

        account = SimpleNamespace(id=uuid4())
        owned_dataset = SimpleNamespace(id=uuid4(), account_id=account.id)
        service = _new_workflow_service(
            db=SimpleNamespace(session=_Session([owned_dataset])),
            builtin_provider_manager=SimpleNamespace(),
        )
        start_id = uuid4()
        dataset_node_id = uuid4()
        end_id = uuid4()
        valid_edge_id = uuid4()
        graph = {
            "nodes": [
                {
                    "id": str(start_id),
                    "node_type": NodeType.START.value,
                    "title": "start",
                    "inputs": [],
                },
                {
                    "id": str(dataset_node_id),
                    "node_type": NodeType.DATASET_RETRIEVAL.value,
                    "title": "dataset",
                    "knowledge_base_ids": [str(owned_dataset.id), str(uuid4())],
                    "retrieval_config": {"retrieval_strategy": "semantic", "k": 2, "score": 0.4},
                    "inputs": [
                        {
                            "name": "query",
                            "type": "string",
                            "required": True,
                            "value": {"type": "literal", "content": "hi"},
                        }
                    ],
                },
                {
                    "id": str(end_id),
                    "node_type": NodeType.END.value,
                    "title": "end",
                    "outputs": [],
                },
            ],
            "edges": [
                {
                    "id": str(valid_edge_id),
                    "source": str(start_id),
                    "source_type": NodeType.START.value,
                    "target": str(dataset_node_id),
                    "target_type": NodeType.DATASET_RETRIEVAL.value,
                },
            ],
        }

        validated = service._validate_graph(graph, account)

        assert len(validated["nodes"]) == 3
        assert len(validated["edges"]) == 1
        dataset_node = next(node for node in validated["nodes"] if node["node_type"] == NodeType.DATASET_RETRIEVAL.value)
        # _validate_graph 会根据权限过滤 knowledge_base_ids，仅保留当前账号可访问的知识库。
        assert dataset_node["knowledge_base_ids"] == [str(owned_dataset.id)]

    def test_validate_graph_should_raise_validate_error_for_invalid_node_or_edge(self):
        class _InvalidPayload:
            def __init__(self, value):
                self.value = value

            def get(self, key, default=None):
                if key == "id":
                    return self.value
                return default

        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        start_id = uuid4()
        end_id = uuid4()
        invalid_node_graph = {
            "nodes": [
                {"id": str(start_id), "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": str(end_id), "node_type": NodeType.END.value, "title": "end", "outputs": []},
                _InvalidPayload("bad-node"),
            ],
            "edges": [
                {"id": str(uuid4()), "source": str(start_id), "source_type": NodeType.START.value, "target": str(end_id), "target_type": NodeType.END.value},
            ],
        }

        with pytest.raises(ValidateErrorException) as node_exc:
            service._validate_graph(invalid_node_graph, account)
        assert "节点验证失败" in str(node_exc.value)

        invalid_edge_graph = {
            "nodes": [
                {"id": str(start_id), "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": str(end_id), "node_type": NodeType.END.value, "title": "end", "outputs": []},
            ],
            "edges": [
                _InvalidPayload("bad-edge"),
            ],
        }

        with pytest.raises(ValidateErrorException) as edge_exc:
            service._validate_graph(invalid_edge_graph, account)
        assert "边验证失败" in str(edge_exc.value)

    def test_validate_graph_should_call_prepare_tool_node_for_tool_nodes(self, monkeypatch):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        start_id = str(uuid4())
        tool_id = str(uuid4())
        end_id = str(uuid4())
        called = {"count": 0}
        original_prepare = service._prepare_tool_node

        def _capture_prepare(node):
            called["count"] += 1
            return original_prepare(node)

        monkeypatch.setattr(service, "_prepare_tool_node", _capture_prepare)
        graph = {
            "nodes": [
                {"id": start_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": tool_id, "node_type": NodeType.TOOL.value, "title": "tool", "meta": {"type": "builtin_tool"}},
                {"id": end_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
            ],
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": tool_id,
                    "target_type": NodeType.TOOL.value,
                },
                {
                    "id": str(uuid4()),
                    "source": tool_id,
                    "source_type": NodeType.TOOL.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
            ],
        }

        validated = service._validate_graph(graph, account)

        assert called["count"] == 1
        assert len(validated["nodes"]) == 3
        assert len(validated["edges"]) == 2

    def test_validate_graph_should_raise_when_node_type_unsupported(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        start_id = str(uuid4())
        end_id = str(uuid4())
        graph = {
            "nodes": [
                {"id": start_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": end_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
                {"id": str(uuid4()), "node_type": "unsupported-node", "title": "bad"},
            ],
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
            ],
        }

        with pytest.raises(ValidateErrorException, match="不支持的节点类型"):
            service._validate_graph(graph, account)

    def test_validate_graph_should_raise_when_node_id_duplicated(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        duplicated_id = str(uuid4())
        graph = {
            "nodes": [
                {"id": duplicated_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": duplicated_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
            ],
            "edges": [],
        }

        with pytest.raises(ValidateErrorException, match="重复的节点ID"):
            service._validate_graph(graph, account)

    def test_validate_graph_should_raise_when_node_title_duplicated(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        graph = {
            "nodes": [
                {"id": str(uuid4()), "node_type": NodeType.START.value, "title": "dup", "inputs": []},
                {"id": str(uuid4()), "node_type": NodeType.END.value, "title": "dup", "outputs": []},
            ],
            "edges": [],
        }

        with pytest.raises(ValidateErrorException, match="重复的节点标题"):
            service._validate_graph(graph, account)

    def test_validate_graph_should_raise_when_start_or_end_node_count_exceeds_one(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        two_starts_graph = {
            "nodes": [
                {"id": str(uuid4()), "node_type": NodeType.START.value, "title": "start-a", "inputs": []},
                {"id": str(uuid4()), "node_type": NodeType.START.value, "title": "start-b", "inputs": []},
                {"id": str(uuid4()), "node_type": NodeType.END.value, "title": "end", "outputs": []},
            ],
            "edges": [],
        }
        with pytest.raises(ValidateErrorException, match="工作流只能有一个开始节点"):
            service._validate_graph(two_starts_graph, account)

        two_ends_graph = {
            "nodes": [
                {"id": str(uuid4()), "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": str(uuid4()), "node_type": NodeType.END.value, "title": "end-a", "outputs": []},
                {"id": str(uuid4()), "node_type": NodeType.END.value, "title": "end-b", "outputs": []},
            ],
            "edges": [],
        }
        with pytest.raises(ValidateErrorException, match="工作流只能有一个结束节点"):
            service._validate_graph(two_ends_graph, account)

    def test_validate_graph_should_raise_when_node_id_missing_and_node_invalid(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        graph = {
            "nodes": [
                {"id": str(uuid4()), "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": str(uuid4()), "node_type": NodeType.END.value, "title": "end", "outputs": []},
                {"title": "bad-node-without-id"},
            ],
            "edges": [],
        }

        with pytest.raises(ValidateErrorException, match=r"节点验证失败\(id=None"):
            service._validate_graph(graph, account)

    def test_validate_graph_should_raise_for_edge_duplicate_id_source_target_and_connection(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        start_id = str(uuid4())
        end_id = str(uuid4())
        base_nodes = [
            {"id": start_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
            {"id": end_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
        ]
        edge_id = str(uuid4())

        duplicate_id_graph = {
            "nodes": base_nodes,
            "edges": [
                {
                    "id": edge_id,
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
                {
                    "id": edge_id,
                    "source": end_id,
                    "source_type": NodeType.END.value,
                    "target": start_id,
                    "target_type": NodeType.START.value,
                },
            ],
        }
        with pytest.raises(ValidateErrorException, match="重复的边ID"):
            service._validate_graph(duplicate_id_graph, account)

        missing_source_graph = {
            "nodes": base_nodes,
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": str(uuid4()),
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
            ],
        }
        with pytest.raises(ValidateErrorException, match="源节点不存在"):
            service._validate_graph(missing_source_graph, account)

        missing_target_graph = {
            "nodes": base_nodes,
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": str(uuid4()),
                    "target_type": NodeType.END.value,
                },
            ],
        }
        with pytest.raises(ValidateErrorException, match="目标节点不存在"):
            service._validate_graph(missing_target_graph, account)

        duplicate_connection_graph = {
            "nodes": base_nodes,
            "edges": [
                {
                    "id": str(uuid4()),
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
                {
                    "id": str(uuid4()),
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
            ],
        }
        with pytest.raises(ValidateErrorException, match="重复的边连接"):
            service._validate_graph(duplicate_connection_graph, account)

    def test_validate_graph_should_raise_when_edge_id_missing(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        start_id = str(uuid4())
        end_id = str(uuid4())
        graph = {
            "nodes": [
                {"id": start_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
                {"id": end_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
            ],
            "edges": [
                {
                    "source": start_id,
                    "source_type": NodeType.START.value,
                    "target": end_id,
                    "target_type": NodeType.END.value,
                },
            ],
        }

        with pytest.raises(ValidateErrorException, match=r"边验证失败\(id=None"):
            service._validate_graph(graph, account)

    def test_collect_reachable_node_ids_should_handle_cycles(self):
        adjacency = {
            "start": {"a", "b"},
            "a": {"c"},
            "b": {"c"},
            "c": set(),
        }

        reachable = _WorkflowService._collect_reachable_node_ids("start", adjacency)

        assert reachable == {"start", "a", "b", "c"}

    def test_collect_reachable_node_ids_should_skip_already_visited_neighbor(self):
        adjacency = {
            "start": {"start"},
        }

        reachable = _WorkflowService._collect_reachable_node_ids("start", adjacency)

        assert reachable == {"start"}

    def test_collect_reachable_node_ids_should_include_root_even_when_missing_in_adjacency(self):
        adjacency = {
            "a": {"b"},
            "b": set(),
        }

        reachable = _WorkflowService._collect_reachable_node_ids("orphan-root", adjacency)

        assert reachable == {"orphan-root"}

    def test_build_executable_graph_should_return_original_when_nodes_or_edges_not_list(self):
        service = _build_service()
        graph = {
            "nodes": {"id": "n1"},
            "edges": [],
        }

        assert service._build_executable_graph(graph) is graph

    def test_build_executable_graph_should_raise_when_start_cannot_reach_end_and_skip_invalid_edges(self):
        service = _build_service()
        start_id = str(uuid4())
        end_id = str(uuid4())
        graph = {
            "nodes": [
                {"id": start_id, "node_type": NodeType.START.value},
                {"id": end_id, "node_type": NodeType.END.value},
                "not-a-node",
                {"id": "", "node_type": NodeType.CODE.value},
            ],
            "edges": [
                "not-an-edge",
                {"id": str(uuid4()), "source": start_id, "target": str(uuid4())},
            ],
        }

        with pytest.raises(ValidateErrorException):
            service._build_executable_graph(graph)

    def test_build_executable_graph_should_return_original_when_start_or_end_missing(self):
        service = _build_service()
        rng = random.Random(20260306)

        for _ in range(12):
            has_start = rng.choice([True, False])
            has_end = rng.choice([True, False])
            if has_start and has_end:
                # 本测试专注 start/end 缺失场景
                continue

            nodes = []
            if has_start:
                nodes.append({"id": str(uuid4()), "node_type": NodeType.START.value})
            if has_end:
                nodes.append({"id": str(uuid4()), "node_type": NodeType.END.value})
            nodes.extend(
                {"id": str(uuid4()), "node_type": NodeType.CODE.value}
                for _ in range(rng.randint(1, 5))
            )

            edges = [
                {"id": str(uuid4()), "source": str(uuid4()), "target": str(uuid4())}
                for _ in range(rng.randint(1, 5))
            ]
            graph = {"nodes": nodes, "edges": edges}

            assert service._build_executable_graph(graph) is graph

    def test_build_executable_graph_should_satisfy_path_properties_for_random_graphs(self):
        service = _build_service()
        rng = random.Random(20260303)

        def _build_adjacency(edge_list, node_ids):
            adjacency = {node_id: set() for node_id in node_ids}
            for edge in edge_list:
                adjacency[edge["source"]].add(edge["target"])
            return adjacency

        for _ in range(30):
            start_id = str(uuid4())
            end_id = str(uuid4())
            middle_ids = [str(uuid4()) for _ in range(rng.randint(2, 7))]
            all_ids = [start_id, end_id, *middle_ids]

            nodes = (
                [{"id": start_id, "node_type": NodeType.START.value}]
                + [{"id": mid, "node_type": NodeType.CODE.value} for mid in middle_ids]
                + [{"id": end_id, "node_type": NodeType.END.value}]
                + ["invalid-node-payload", {"id": "", "node_type": NodeType.CODE.value}]
            )

            path_middle = rng.sample(middle_ids, rng.randint(1, len(middle_ids)))
            path = [start_id, *path_middle, end_id]

            edges = []
            for source, target in zip(path, path[1:]):
                edges.append(
                    {
                        "id": str(uuid4()),
                        "source": source,
                        "source_type": NodeType.CODE.value,
                        "target": target,
                        "target_type": NodeType.CODE.value,
                    }
                )

            for _ in range(rng.randint(5, 25)):
                source = rng.choice(all_ids)
                target = rng.choice(all_ids)
                edges.append(
                    {
                        "id": str(uuid4()),
                        "source": source,
                        "source_type": NodeType.CODE.value,
                        "target": target,
                        "target_type": NodeType.CODE.value,
                    }
                )

            edges.append({"id": str(uuid4()), "source": "ghost-node", "target": start_id})
            edges.append("invalid-edge-payload")

            executable = service._build_executable_graph({"nodes": nodes, "edges": edges})
            executable_node_ids = {node["id"] for node in executable["nodes"]}

            assert start_id in executable_node_ids
            assert end_id in executable_node_ids

            for edge in executable["edges"]:
                assert edge["source"] in executable_node_ids
                assert edge["target"] in executable_node_ids

            forward = _build_adjacency(executable["edges"], executable_node_ids)
            reverse = _build_adjacency(
                [
                    {"source": edge["target"], "target": edge["source"]}
                    for edge in executable["edges"]
                ],
                executable_node_ids,
            )
            reachable_from_start = _WorkflowService._collect_reachable_node_ids(start_id, forward)
            reachable_to_end = _WorkflowService._collect_reachable_node_ids(end_id, reverse)

            assert end_id in reachable_from_start
            assert executable_node_ids == reachable_from_start & reachable_to_end

    def test_build_executable_graph_should_raise_for_random_disconnected_graphs(self):
        service = _build_service()
        rng = random.Random(20260304)

        for _ in range(20):
            start_id = str(uuid4())
            end_id = str(uuid4())
            middle_ids = [str(uuid4()) for _ in range(rng.randint(2, 6))]
            valid_targets = [start_id, *middle_ids]

            nodes = (
                [{"id": start_id, "node_type": NodeType.START.value}]
                + [{"id": mid, "node_type": NodeType.CODE.value} for mid in middle_ids]
                + [{"id": end_id, "node_type": NodeType.END.value}]
            )

            edges = []
            for _ in range(rng.randint(3, 12)):
                source = rng.choice(valid_targets)
                target = rng.choice(valid_targets)
                edges.append(
                    {
                        "id": str(uuid4()),
                        "source": source,
                        "source_type": NodeType.CODE.value,
                        "target": target,
                        "target_type": NodeType.CODE.value,
                    }
                )

            # 添加非法边噪声，验证鲁棒性：这些边会被忽略，不应影响断连判断。
            edges.append({"id": str(uuid4()), "source": "ghost", "target": end_id})
            edges.append("invalid-edge-payload")

            with pytest.raises(ValidateErrorException):
                service._build_executable_graph({"nodes": nodes, "edges": edges})

    def test_validate_graph_should_raise_for_random_malformed_nodes_and_edges(self):
        service = _build_service()
        account = SimpleNamespace(id=uuid4())
        rng = random.Random(20260305)

        for _ in range(20):
            start_id = str(uuid4())
            end_id = str(uuid4())
            graph = {
                "nodes": [
                    {"id": start_id, "node_type": NodeType.START.value, "title": "start", "inputs": []},
                    {"id": end_id, "node_type": NodeType.END.value, "title": "end", "outputs": []},
                ],
                "edges": [
                    {
                        "id": str(uuid4()),
                        "source": start_id,
                        "source_type": NodeType.START.value,
                        "target": end_id,
                        "target_type": NodeType.END.value,
                    }
                ],
            }

            malformed_node_count = rng.randint(3, 8)
            for _ in range(malformed_node_count):
                if rng.random() < 0.5:
                    graph["nodes"].append("malformed-node")
                else:
                    graph["nodes"].append({"id": str(uuid4()), "title": "missing-node-type"})

            malformed_edge_count = rng.randint(3, 8)
            for _ in range(malformed_edge_count):
                if rng.random() < 0.5:
                    graph["edges"].append("malformed-edge")
                else:
                    graph["edges"].append(
                        {
                            "id": str(uuid4()),
                            "source": "ghost",
                            "source_type": NodeType.START.value,
                            "target": "ghost-target",
                            "target_type": NodeType.END.value,
                        }
                    )

            with pytest.raises(ValidateErrorException):
                service._validate_graph(graph, account)

    def test_build_executable_graph_should_remain_safe_under_iterative_edge_mutations(self):
        service = _build_service()
        rng = random.Random(20260307)

        start_id = str(uuid4())
        end_id = str(uuid4())
        middle_ids = [str(uuid4()) for _ in range(5)]
        valid_node_ids = {start_id, end_id, *middle_ids}
        nodes = (
            [{"id": start_id, "node_type": NodeType.START.value}]
            + [{"id": node_id, "node_type": NodeType.CODE.value} for node_id in middle_ids]
            + [{"id": end_id, "node_type": NodeType.END.value}]
            + ["invalid-node-payload"]
        )

        mutation_edges = [
            {
                "id": str(uuid4()),
                "source": start_id,
                "source_type": NodeType.START.value,
                "target": middle_ids[0],
                "target_type": NodeType.CODE.value,
            },
            {
                "id": str(uuid4()),
                "source": middle_ids[0],
                "source_type": NodeType.CODE.value,
                "target": middle_ids[1],
                "target_type": NodeType.CODE.value,
            },
            {
                "id": str(uuid4()),
                "source": middle_ids[1],
                "source_type": NodeType.CODE.value,
                "target": end_id,
                "target_type": NodeType.END.value,
            },
        ]

        def _has_valid_path(candidate_edges: list[dict]) -> bool:
            adjacency = {node_id: set() for node_id in valid_node_ids}
            for edge in candidate_edges:
                source = edge.get("source")
                target = edge.get("target")
                if source in valid_node_ids and target in valid_node_ids:
                    adjacency[source].add(target)
            reachable = _WorkflowService._collect_reachable_node_ids(start_id, adjacency)
            return end_id in reachable

        for _ in range(120):
            action = rng.choice(["add_valid", "add_noise", "remove"])
            if action == "add_valid":
                source = rng.choice(list(valid_node_ids))
                target = rng.choice(list(valid_node_ids))
                mutation_edges.append(
                    {
                        "id": str(uuid4()),
                        "source": source,
                        "source_type": NodeType.CODE.value,
                        "target": target,
                        "target_type": NodeType.CODE.value,
                    }
                )
            elif action == "add_noise":
                mutation_edges.append(
                    {
                        "id": str(uuid4()),
                        "source": "ghost-source",
                        "source_type": NodeType.CODE.value,
                        "target": rng.choice(list(valid_node_ids)),
                        "target_type": NodeType.CODE.value,
                    }
                )
            elif mutation_edges:
                mutation_edges.pop(rng.randrange(len(mutation_edges)))

            graph = {
                "nodes": nodes,
                "edges": mutation_edges + ["invalid-edge-payload"],
            }

            if _has_valid_path(mutation_edges):
                executable = service._build_executable_graph(graph)
                executable_node_ids = {node["id"] for node in executable["nodes"]}

                assert start_id in executable_node_ids
                assert end_id in executable_node_ids
                assert executable_node_ids <= valid_node_ids
                for edge in executable["edges"]:
                    assert edge["source"] in executable_node_ids
                    assert edge["target"] in executable_node_ids
            else:
                with pytest.raises(ValidateErrorException):
                    service._build_executable_graph(graph)
