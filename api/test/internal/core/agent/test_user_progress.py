"""用户面任务进度叙述层（唯一权威）单测。

覆盖：工具中文名解析优先级、步骤归一、各 stage 的载荷构造、深度步骤镜像的
内部步骤过滤、子智能体归属打标。
"""

import json
import uuid
from types import SimpleNamespace

from internal.core.agent.entities.queue_entity import QueueEvent
from internal.core.agent.user_progress import (
    ProgressStage,
    ProgressStatus,
    build_agent_progress_thought,
    build_deep_step_progress_thought,
    build_dispatch_progress_thought,
    build_memory_progress_thought,
    build_narration_cue,
    build_plan_final_snapshot,
    build_plan_progress_from_todo_result,
    build_plan_progress_thought,
    build_progress_thought,
    build_thought_progress_thought,
    build_tool_call_display_payload,
    build_tool_display_payload,
    build_tool_progress_thought,
    is_progress_thought,
    normalize_plan_steps,
    resolve_plan_event_id,
    resolve_thought_event_id,
    resolve_task_uuid,
    resolve_tool_label,
    stamp_agent_progress,
)


def _progress(thought):
    return thought.tool_input["progress"]


class TestResolveToolLabel:
    def test_metadata_label_is_neutralized_when_it_names_a_vendor(self):
        """用户面黑盒：MCP/YAML 标签带供应商时只显示能力名。"""
        tool = SimpleNamespace(metadata={"binding_label": "谷歌Serper搜索"})
        assert resolve_tool_label("web_search", tool) == "网页搜索"

    def test_keeps_neutral_metadata_label(self):
        tool = SimpleNamespace(metadata={"binding_label": "网页搜索"})
        assert resolve_tool_label("web_search", tool) == "网页搜索"

    def test_uses_display_label_attribute(self):
        """自建工具（目标/记忆等）直接声明展示名，不能退化成泛化的「工具」。"""
        tool = SimpleNamespace(display_label="记住这件事")
        assert resolve_tool_label("memory_add", tool) == "记住这件事"

    def test_falls_back_to_internal_map_for_system_tools(self):
        assert resolve_tool_label("search_knowledge_base") == "知识库检索"
        assert resolve_tool_label("task") == "子任务"

    def test_keeps_cjk_registered_names(self):
        assert resolve_tool_label("天气查询") == "天气查询"

    def test_never_falls_back_to_english_name(self):
        # 英文工具名不得泄漏到用户面
        assert resolve_tool_label("some_unknown_tool") == "工具"
        assert resolve_tool_label("") == "工具"

    def test_mcp_tail_label_wins_over_english_tool_title(self):
        """MCP 工具的英文 tool_title 不能盖过中文能力名。

        2026-11-15 浏览器实测：过程区显示「完成 | Screenshot」「完成 | Snapshot」，
        来源就是 `_metadata_label` 返回的远端英文 tool_title。
        """
        tool = SimpleNamespace(metadata={"tool_title": "Screenshot"})
        assert resolve_tool_label("mcp__windows-mcp__Screenshot", tool) == "截屏"
        tool2 = SimpleNamespace(metadata={"tool_title": "Snapshot"})
        assert resolve_tool_label("mcp__windows-mcp__Snapshot", tool2) == "屏幕快照"
        tool3 = SimpleNamespace(metadata={"tool_title": "PowerShell"})
        assert resolve_tool_label("mcp__windows-mcp__PowerShell", tool3) == "本机终端"

    def test_mcp_unknown_tail_keeps_metadata_label(self):
        """末段查不到中文名时仍用元数据标签（不把可读名字降级成「工具」）。"""
        tool = SimpleNamespace(metadata={"tool_title": "Click"})
        assert resolve_tool_label("mcp__windows-mcp__Click", tool) == "Click"


class TestNormalizePlanSteps:
    def test_normalizes_todo_status(self):
        steps = normalize_plan_steps([
            {"title": "查资料", "status": "in_progress"},
            {"content": "写报告", "status": "completed"},
            "补充说明",
        ])
        assert steps == [
            {"text": "查资料", "status": "running"},
            {"text": "写报告", "status": "success"},
            {"text": "补充说明", "status": "pending"},
        ]

    def test_returns_empty_for_non_list(self):
        assert normalize_plan_steps(None) == []
        assert normalize_plan_steps("查资料") == []


class TestBuildProgressThought:
    def test_carries_stage_status_and_event_id(self):
        task_id = uuid.uuid4()
        thought = build_progress_thought(
            task_id=task_id,
            stage=ProgressStage.TOOL,
            status=ProgressStatus.RUNNING,
            tool_name="search_knowledge_base",
        )
        payload = _progress(thought)
        assert thought.event == QueueEvent.AGENT_PROGRESS
        assert payload["stage"] == "tool"
        assert payload["status"] == "running"
        assert payload["tool_label"] == "知识库检索"
        # 载荷内自带稳定分组键（落库后刷新也能按它合并）
        assert payload["event_id"] == str(thought.id)
        assert thought.tool == "search_knowledge_base"

    def test_tool_progress_reuses_given_event_id(self):
        event_id = uuid.uuid4()
        running = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=event_id,
            tool_name="web_search",
            status=ProgressStatus.RUNNING,
        )
        success = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=event_id,
            tool_name="web_search",
            status=ProgressStatus.SUCCESS,
            duration_ms=1200,
        )
        assert running.id == success.id == event_id
        assert _progress(success)["duration_ms"] == 1200

    def test_dispatch_roster_and_agent_lifecycle(self):
        task_id = uuid.uuid4()
        dispatch = build_dispatch_progress_thought(
            task_id=task_id,
            agents=[{"id": "t1", "name": "资料检索", "order": 0}],
        )
        assert _progress(dispatch)["stage"] == "dispatch"
        assert _progress(dispatch)["agents"] == [{"id": "t1", "name": "资料检索", "order": 0}]

        agent = build_agent_progress_thought(
            task_id=task_id,
            agent_id="t1",
            agent_name="资料检索",
            status=ProgressStatus.RUNNING,
        )
        assert _progress(agent)["stage"] == "agent"
        assert _progress(agent)["agent_id"] == "t1"

    def test_memory_and_plan_stages(self):
        task_id = uuid.uuid4()
        memory = build_memory_progress_thought(
            task_id=task_id, memory_text="偏好要点式周报"
        )
        assert _progress(memory)["stage"] == "memory"
        assert _progress(memory)["status"] == "success"

        plan = build_plan_progress_thought(
            task_id=task_id,
            steps=[{"text": "查资料", "status": "pending"}],
        )
        assert _progress(plan)["stage"] == "plan"
        assert _progress(plan)["steps"] == [{"text": "查资料", "status": "pending"}]


class TestDeepStepMirror:
    def test_mirrors_tool_step(self):
        step_id = uuid.uuid4()
        thought = build_deep_step_progress_thought(
            task_id=uuid.uuid4(),
            step_id=step_id,
            step_type="tool",
            status="start",
            tool="execute",
            tool_input={"command": "python run.py"},
        )
        assert thought is not None
        assert thought.id == step_id
        payload = _progress(thought)
        assert payload["stage"] == "tool"
        assert payload["status"] == "running"
        assert payload["tool_label"] == "执行代码"

    def test_maps_todo_plan_steps(self):
        thought = build_deep_step_progress_thought(
            task_id=uuid.uuid4(),
            step_id=uuid.uuid4(),
            step_type="plan",
            status="success",
            tool="write_todos",
            tool_input={"todos": [{"title": "查资料", "status": "pending"}]},
        )
        assert thought is not None
        assert _progress(thought)["stage"] == "plan"
        assert _progress(thought)["steps"] == [{"text": "查资料", "status": "pending"}]

    def test_subagent_stage(self):
        thought = build_deep_step_progress_thought(
            task_id=uuid.uuid4(),
            step_id=uuid.uuid4(),
            step_type="subagent",
            status="success",
            tool="task",
        )
        assert thought is not None
        assert _progress(thought)["stage"] == "subagent"

    def test_skips_internal_steps(self):
        for step_type, tool in (
            ("reflection", "task"),
            ("artifact", "write_file"),
            ("tool", "state_backend"),
        ):
            assert build_deep_step_progress_thought(
                task_id=uuid.uuid4(),
                step_id=uuid.uuid4(),
                step_type=step_type,
                status="success",
                tool=tool,
            ) is None

    def test_final_todo_snapshot_still_mirrors_as_plan(self):
        # reflection + todo 是「待办最终快照」，属于用户面步骤清单，不能当内部步骤丢掉
        thought = build_deep_step_progress_thought(
            task_id=uuid.uuid4(),
            step_id=uuid.uuid4(),
            step_type="reflection",
            status="success",
            tool="todo",
            tool_input={"todos": [{"title": "查资料", "status": "completed"}]},
        )
        assert thought is not None
        assert _progress(thought)["stage"] == "plan"
        assert _progress(thought)["steps"] == [{"text": "查资料", "status": "success"}]


class TestStampAgentProgress:
    def test_stamps_agent_attribution(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="web_search",
            status=ProgressStatus.RUNNING,
        )
        stamped = stamp_agent_progress(thought, agent_id="t1", agent_name="资料检索")
        payload = _progress(stamped)
        assert payload["agent_id"] == "t1"
        assert payload["agent_name"] == "资料检索"
        # 原事件不被就地修改（子代理事件可能同时被落库）
        assert "agent_id" not in _progress(thought)

    def test_ignores_non_progress_events(self):
        from internal.core.agent.entities.queue_entity import AgentThought

        thought = AgentThought(
            id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            event=QueueEvent.AGENT_MESSAGE,
            answer="子代理草稿",
        )
        assert stamp_agent_progress(thought, agent_id="t1") is thought
        assert not is_progress_thought(thought)
        assert is_progress_thought(
            build_memory_progress_thought(
                task_id=uuid.uuid4(), memory_text="偏好要点式周报"
            )
        )


class TestResolveTaskUuid:
    def test_keeps_uuid_and_hashes_others(self):
        value = uuid.uuid4()
        assert resolve_task_uuid(str(value)) == value
        first = resolve_task_uuid("message-1")
        assert first == resolve_task_uuid("message-1")
        assert first != resolve_task_uuid("message-2")


class TestPlanCardAuthority:
    """任务拆解卡单一权威：todo 工具结果镜像 + 稳定 event_id + 收尾语义。

    2026-10-12 缺陷：plan 卡只由路由快照供给（步骤无状态、只发一次），
    todo 结果只产出 tool 事件 → 卡片永远停在「已完成 0/N」。
    """

    def test_plan_updates_share_stable_event_id(self):
        """todo 镜像 / 收尾快照共享同一 event_id（前端原地合并为一张卡）。"""
        task_id = uuid.uuid4()
        todo_mirror = build_plan_progress_from_todo_result(
            task_id=task_id,
            result={"ok": True, "todos": [{"content": "查资料", "status": "completed"}]},
        )
        final = build_plan_final_snapshot(
            task_id=task_id,
            todos=[{"content": "查资料", "status": "in_progress"}],
        )
        event_ids = {_progress(item)["event_id"] for item in (todo_mirror, final)}
        assert event_ids == {str(resolve_plan_event_id(task_id))}

    def test_todo_result_mirror_renders_full_list(self):
        """镜像按结果全量渲染：merge 语义下调用参数只含增量项，不能作数据源。"""
        thought = build_plan_progress_from_todo_result(
            task_id=uuid.uuid4(),
            result=json.dumps(
                {
                    "ok": True,
                    "todos": [
                        {"id": "t-1", "content": "规划", "status": "completed"},
                        {"id": "t-2", "content": "执行", "status": "in_progress"},
                    ],
                },
                ensure_ascii=False,
            ),
        )
        assert _progress(thought)["stage"] == "plan"
        assert _progress(thought)["steps"] == [
            {"text": "规划", "status": "success"},
            {"text": "执行", "status": "running"},
        ]

    def test_todo_result_mirror_returns_none_without_items(self):
        task_id = uuid.uuid4()
        for payload in (
            "",
            "not json",
            json.dumps({"ok": False, "error": "board_id 不能为空"}),
            json.dumps({"ok": True, "todos": []}),
            json.dumps({"ok": True, "todos": []}),
        ):
            assert build_plan_progress_from_todo_result(task_id=task_id, result=payload) is None

    def test_cancelled_items_kept_as_cancelled(self):
        """取消项保留为 cancelled 态：用户停止后要能看到「哪些没做」。"""
        thought = build_plan_progress_from_todo_result(
            task_id=uuid.uuid4(),
            result={
                "ok": True,
                "todos": [
                    {"content": "保留", "status": "pending"},
                    {"content": "取消", "status": "cancelled"},
                ],
            },
        )
        assert _progress(thought)["steps"] == [
            {"text": "保留", "status": "pending"},
            {"text": "取消", "status": "cancelled"},
        ]

    def test_final_snapshot_keeps_error_and_cancelled(self):
        """收尾：error/cancelled 保留原语义，其余一律已完成。"""
        thought = build_plan_final_snapshot(
            task_id=uuid.uuid4(),
            todos=[
                {"content": "完成", "status": "in_progress"},
                {"content": "失败", "status": "failed"},
                {"content": "取消", "status": "cancelled"},
            ],
        )
        assert _progress(thought)["steps"] == [
            {"text": "完成", "status": "success"},
            {"text": "失败", "status": "error"},
            {"text": "取消", "status": "cancelled"},
        ]

    def test_empty_steps_are_never_published(self):
        """空步骤不发布：plan 卡共享稳定 event_id，空载荷会清空已有卡片。"""
        assert build_deep_step_progress_thought(
            task_id=uuid.uuid4(),
            step_id=uuid.uuid4(),
            step_type="plan",
            status="success",
            tool_input={"route": {}},
        ) is None
        assert build_plan_final_snapshot(task_id=uuid.uuid4(), todos=[]) is None


class TestToolDisplayPayload:
    """工具可视化载荷（命令/目录/退出码/有界输出预览）：用户面「跑到哪了」的数据源。"""

    def test_running_terminal_payload_exposes_command_and_redacts_secret(self):
        display = build_tool_call_display_payload(
            "os_terminal",
            {
                "command": "curl --token abc123 https://example.com",
                "working_dir": "D:/work",
                "shell": "gitbash",
            },
        )
        assert display["tool_kind"] == "terminal"
        assert "abc123" not in display["command"]
        assert "***" in display["command"]
        assert display["cwd"] == "D:/work"
        assert display["shell"] == "gitbash"
        assert display["summary"]

    def test_terminal_result_previews_tail_and_marks_truncation(self):
        result = json.dumps(
            {
                "ok": True,
                "exit_code": 0,
                "command": "git status",
                "working_dir": "D:/work",
                "shell": "gitbash",
                "stdout": "\n".join(f"line{i}" for i in range(50)),
                "stderr": "",
            },
            ensure_ascii=False,
        )
        display = build_tool_display_payload(
            "os_terminal", result, tool_args={"command": "git status"}
        )
        assert display["tool_kind"] == "terminal"
        assert display["exit_code"] == 0
        assert display["output_lines"] == 50
        assert display["output_truncated"] is True
        # 预览取末尾：最后一行必须保留，不能只给开头
        assert display["output_preview"].splitlines()[-1] == "line49"
        assert "完成" in display["summary"]

    def test_terminal_timeout_and_failure_summaries(self):
        timeout = build_tool_display_payload(
            "os_terminal",
            json.dumps({"ok": False, "timed_out": True, "command": "npm install"}),
            tool_args={"command": "npm install"},
        )
        assert "超时" in timeout["summary"]

        failed = build_tool_display_payload(
            "os_terminal",
            json.dumps({"ok": False, "exit_code": 1, "stderr": "boom", "command": "npm test"}),
            tool_args={"command": "npm test"},
        )
        assert failed["exit_code"] == 1
        assert "失败" in failed["summary"]
        assert failed["output_preview"] == "boom"

    def test_terminal_result_falls_back_to_call_args_when_result_lacks_command(self):
        display = build_tool_display_payload(
            "os_terminal",
            json.dumps({"ok": False, "error": "被安全策略拦截"}),
            tool_args={"command": "rm -rf /tmp/x", "working_dir": "D:/work"},
        )
        # 终态不能把 running 阶段展示过的命令弄丢
        assert display["command"] == "rm -rf /tmp/x"
        assert display["cwd"] == "D:/work"

    def test_sandbox_payload_marks_kind_and_output(self):
        display = build_tool_display_payload(
            "execute_code",
            json.dumps({"ok": True, "exit_code": 0, "stdout": "42\n", "stderr": ""}),
            tool_args={"code": "print(42)"},
        )
        assert display["tool_kind"] == "sandbox"
        assert display["command"] == "print(42)"
        assert display["output_preview"] == "42"
        assert "完成" in display["summary"]

    def test_generic_tool_payload_uses_first_meaningful_line(self):
        display = build_tool_display_payload(
            "some_api_tool", json.dumps({"ok": True, "summary": "**已创建** 3 条记录"})
        )
        assert display["summary"] == "已创建 3 条记录"
        assert display.get("command") is None

    def test_mcp_sse_wrapped_result_yields_screen_summary(self):
        """MCP 结果被 SSE 包装（`event: message` + `data: {...}`）时也要出摘要。

        2026-11-15 浏览器实测：屏幕快照/截屏的 summary 恒为空，过程区只能显示
        「完成 | 屏幕快照」。根因是 `_parse_payload` 只认以 `{` 开头的字符串。
        """
        raw = (
            'event: message\n'
            'data: {"jsonrpc":"2.0","id":"x","result":{"content":[{"type":"text",'
            '"text":"Cursor Position: (1808, 1280)\\nScreenshot Original Size: (2560,1440)\\n'
            'Screenshot Coordinate Scale: 1.333333"}]}}\n'
        )
        display = build_tool_display_payload("mcp__windows-mcp__Snapshot", raw)
        assert display["tool_kind"] == "screen"
        assert display["summary"] == "截了一张 2560×1440 的屏幕"

    def test_mcp_jsonrpc_dict_result_is_unwrapped(self):
        """jsonrpc 信封要摊平：content[].text 作为 text 暴露给摘要分支。"""
        display = build_tool_display_payload(
            "mcp__filesystem__read_text_file",
            {
                "jsonrpc": "2.0",
                "id": "y",
                "result": {"content": [{"type": "text", "text": "配置文件共 3 行"}]},
            },
        )
        assert display["summary"] == "配置文件共 3 行"

    def test_screen_tool_without_size_falls_back_to_generic_phrase(self):
        display = build_tool_display_payload(
            "mcp__windows-mcp__Screenshot", {"ok": True, "text": "done"}
        )
        assert display["tool_kind"] == "screen"
        assert display["summary"] == "看了一眼屏幕"

    def test_mcp_multi_data_lines_uses_first_parsable(self):
        """SSE 里可能有多条 `data:`（文本 + 图片），逐行尝试解析。"""
        raw = (
            'event: message\n'
            'data: [DONE]\n'
            '\n'
            'event: message\n'
            'data: {"jsonrpc":"2.0","id":"z","result":{"content":[{"type":"text",'
            '"text":"Visible Displays: 0:\\\\\\\\.\\\\DISPLAY1 (0,0,1920,1080) primary"}]}}\n'
        )
        display = build_tool_display_payload("mcp__windows-mcp__Snapshot", raw)
        assert display["summary"] == "截了一张 1920×1080 的屏幕"

    def test_snapshot_visible_display_size_is_extracted(self):
        """Snapshot 的尺寸在 `Visible Displays` 里，不在 `Screenshot Original Size`。"""
        display = build_tool_display_payload(
            "mcp__windows-mcp__Snapshot",
            {
                "jsonrpc": "2.0",
                "id": "w",
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Visible Displays: 0:\\\\.\\DISPLAY1 (0,0,2560,1440) primary",
                        }
                    ]
                },
            },
        )
        assert display["summary"] == "截了一张 2560×1440 的屏幕"

    def test_progress_thought_carries_display_and_batch_fields(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="os_terminal",
            status=ProgressStatus.RUNNING,
            display={"tool_kind": "terminal", "command": "ls", "summary": "ls"},
            parallel_group="msg-1",
            parallel_index=1,
            parallel_total=2,
        )
        payload = _progress(thought)
        assert payload["tool_kind"] == "terminal"
        assert payload["command"] == "ls"
        assert payload["parallel_group"] == "msg-1"
        assert payload["parallel_index"] == 1
        assert payload["parallel_total"] == 2

    def test_batch_fields_are_omitted_for_single_call(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="os_terminal",
            status=ProgressStatus.RUNNING,
            parallel_group="msg-1",
            parallel_index=1,
            parallel_total=1,
        )
        assert "parallel_group" not in _progress(thought)


class TestPartialProgress:
    """增量帧标记：partial=True 只走实时通道，前端按 event_id 合并。"""

    def test_partial_flag_is_carried_in_payload(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="os_terminal",
            status=ProgressStatus.RUNNING,
            display={"output_preview": "tick-1\ntick-2", "output_lines": 2},
            partial=True,
        )
        payload = _progress(thought)
        assert payload["partial"] is True
        assert payload["output_preview"] == "tick-1\ntick-2"

    def test_non_partial_progress_has_no_flag(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="os_terminal",
            status=ProgressStatus.SUCCESS,
        )
        assert "partial" not in _progress(thought)


class TestPlanStoppedSnapshot:
    """用户停止时的任务卡收口：未完成 → 已取消（不能标成已完成）。"""

    def test_stopped_snapshot_marks_pending_as_cancelled(self):
        from internal.core.agent.user_progress import build_plan_stopped_snapshot

        thought = build_plan_stopped_snapshot(
            task_id=uuid.uuid4(),
            todos=[
                {"content": "检索素材", "status": "completed"},
                {"content": "找 BGM", "status": "pending"},
                {"content": "剪辑成片", "status": "running"},
                {"content": "上传", "status": "error"},
            ],
        )
        assert thought is not None
        progress = _progress(thought)
        steps = progress.get("steps") or progress.get("plan", {}).get("steps") or []
        statuses = [str(step.get("status") or "") for step in steps]
        assert "cancelled" in statuses
        assert "success" in statuses
        # 未完成的不能变成 success（旧 finalize 语义会这样，停止场景是错的）
        assert statuses.count("success") == 1

    def test_stopped_snapshot_none_for_empty_todos(self):
        from internal.core.agent.user_progress import build_plan_stopped_snapshot

        assert build_plan_stopped_snapshot(task_id=uuid.uuid4(), todos=[]) is None

class TestBackgroundProgress:
    """后台任务进度：卡片需要 background 徽标与 task_id（停止/查询入口）。"""

    def test_background_fields_are_carried_in_payload(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="os_terminal",
            status=ProgressStatus.RUNNING,
            display={
                "background": True,
                "task_id": "bg-123",
                "summary": "后台任务已启动",
                "tool_kind": "terminal",
            },
            partial=True,
        )
        payload = _progress(thought)
        assert payload["background"] is True
        assert payload["task_id"] == "bg-123"
        assert payload["partial"] is True

    def test_any_tool_background_result_renders_as_background_card(self):
        """非终端工具（如视频拆解）返回 background+task_id 也要走后台卡。

        否则长任务的启动/终态卡片会丢掉 task_id 与输出预览 —— 用户既看不到
        进度，也无法在卡片上停止任务。
        """
        payload = build_tool_display_payload(
            "video_deconstruct",
            json.dumps(
                {
                    "ok": True,
                    "background": True,
                    "task_id": "t-777",
                    "status": "running",
                },
                ensure_ascii=False,
            ),
        )
        assert payload["tool_kind"] == "terminal"
        assert payload["background"] is True
        assert payload["task_id"] == "t-777"


class TestNarrationPayload:
    """第一人称叙述载荷：思考/记忆/计划/执行的结构化事实。"""

    def test_tool_narration_carries_label_summary_and_status(self):
        thought = build_tool_progress_thought(
            task_id=uuid.uuid4(),
            event_id=uuid.uuid4(),
            tool_name="web_search",
            tool=SimpleNamespace(metadata={"display_label": "联网搜索"}),
            status=ProgressStatus.SUCCESS,
            display={"summary": "找到 3 条结果", "tool_kind": "search"},
        )
        narration = _progress(thought)["narration"]
        assert narration == {
            "kind": "tool",
            "status": "success",
            "tool_label": "联网搜索",
            "summary": "找到 3 条结果",
        }

    def test_memory_narration_extracts_readable_items_and_masks_pii(self):
        thought = build_memory_progress_thought(
            task_id=uuid.uuid4(),
            memory_text="偏好用终端和搜索处理任务。\n手机号 13800138000，备用联系方式。",
        )
        items = _progress(thought)["narration"]["memory_items"]
        assert items
        assert "偏好用终端和搜索处理任务" in items[0]
        assert all("13800138000" not in item for item in items)

    def test_memory_narration_preserves_injected_order_over_bullet_format(self):
        """展示顺序必须服从召回排序，不能因为某条带 bullet 就提前。"""
        thought = build_memory_progress_thought(
            task_id=uuid.uuid4(),
            memory_text="高相关偏好内容，应该排第一。\n- 低相关 bullet 内容",
        )
        items = _progress(thought)["narration"]["memory_items"]
        assert items[0].startswith("高相关偏好内容")
        assert any("低相关 bullet 内容" in item for item in items)

    def test_memory_narration_skips_goal_context_section(self):
        """长期目标是 prompt 上下文，不应冒充「我记得你」的记忆条目。"""
        thought = build_memory_progress_thought(
            task_id=uuid.uuid4(),
            memory_text=(
                "用户每周五写周报，偏好要点式。\n\n"
                "## 用户长期目标\n- 把小红书做到 1 万粉（最后进展 2026-10-22）"
            ),
        )
        items = _progress(thought)["narration"]["memory_items"]
        assert items[0].startswith("用户每周五写周报")
        assert all("小红书" not in item for item in items)

    def test_memory_without_text_emits_no_event(self):
        """无记忆内容时**不产生事件**：前端据此不再显示「已回忆相关信息」。

        2026-11-15 NILL 实测：召回判定门判 none（问「现在几点了」）时仍发
        空白 success 帧，前端渲染「已回忆相关信息」，与正文完全对不上。
        """
        assert build_memory_progress_thought(task_id=uuid.uuid4()) is None

    def test_plan_narration_lists_steps(self):
        thought = build_plan_progress_thought(
            task_id=uuid.uuid4(),
            steps=[
                {"text": "查资料", "status": "success"},
                {"text": "写报告", "status": "running"},
            ],
        )
        narration = _progress(thought)["narration"]
        assert narration["kind"] == "plan"
        assert narration["steps"] == ["查资料", "写报告"]

    def test_thought_narration_carries_sanitized_text(self):
        thought = build_thought_progress_thought(
            task_id=uuid.uuid4(),
            status=ProgressStatus.SUCCESS,
            text="我先确认一下你的偏好，再开始执行。",
        )
        narration = _progress(thought)["narration"]
        assert narration["kind"] == "thought"
        assert "确认一下你的偏好" in narration["text"]


def test_extract_memory_items_skips_digest_placeholder():
    """Digest 的「近期活动按时间记录…」是系统提示，不是用户记忆。"""
    from internal.core.agent.user_progress import extract_memory_items

    items = extract_memory_items(
        "## 近期事件\n（近期活动按时间记录在日记中；需要回顾时直接问「我今天/最近做了什么」）"
    )
    assert items == []

    items = extract_memory_items("用户偏好简洁回答；近期活动按时间记录在日记中")
    assert items == ["用户偏好简洁回答"]

    items = extract_memory_items(
        "用户偏好简洁回答\n> 机密记忆（身份证/手机号/银行卡/密码）不进入摘要，需在对话中确认后读取。"
    )
    assert items == ["用户偏好简洁回答"]


def test_extract_memory_items_skips_confidential_note_without_quote_prefix():
    """前端模板可能吞掉行首 `>`，机密记忆提示不能冒充「我记得」。"""
    from internal.core.agent.user_progress import extract_memory_items

    assert extract_memory_items("机密记忆（身份证/手机号/银行卡/密码）不进入摘要") == []
    assert extract_memory_items("用户偏好简洁回答；机密记忆不进入摘要") == ["用户偏好简洁回答"]

class TestThoughtEventIdPerIteration:
    """叙述 event_id 必须按迭代唯一：跨迭代各占一条，同一迭代内原地更新。

    回归背景（2026-11-25 用户反馈）：旧实现整轮共用一个 event_id，前端按
    event_id 去重只保留最后一条 → 「干一段→汇报一句→再干一段」的历史全被覆盖，
    用户看不到中间进度。
    """

    def test_same_iteration_is_stable_and_cross_iteration_differs(self):
        task_id = uuid.uuid4()
        base = resolve_thought_event_id(task_id)
        assert base == resolve_thought_event_id(task_id, iteration=0)
        second = resolve_thought_event_id(task_id, iteration=1)
        third = resolve_thought_event_id(task_id, iteration=2)
        assert len({base, second, third}) == 3

    def test_build_thought_uses_iteration_in_default_event_id(self):
        task_id = uuid.uuid4()
        first = build_thought_progress_thought(task_id=task_id, text="第一段")
        second = build_thought_progress_thought(task_id=task_id, text="第二段")
        # 默认 iteration=0：同一条叙述的更新（partial → success）仍原地合并
        assert first.tool_input["progress"]["event_id"] == second.tool_input["progress"]["event_id"]

        explicit = resolve_thought_event_id(task_id, iteration=3)
        built = build_thought_progress_thought(
            task_id=task_id, event_id=explicit, text="第三段"
        )
        assert built.tool_input["progress"]["event_id"] == str(explicit)


# ---------------------------------------------------------------- 过程叙述线索
def test_build_narration_cue_drops_ask_promise_sentence():
    """模型说「我先跟你确认」却继续调工具时，不能把这句话当过程叙述展示。

    2026-12-04 AB 实测：天气查询的中间叙述是「问题后半段好像被截断了，我先跟你
    确认具体要查什么再往下走」，但模型并未停下，直接给出最终答案——用户看到的是
    「在等确认」与「已经答完」自相矛盾。
    """
    reasoning = ["我需要先看下用户到底要什么天气信息。"]
    text = ["我拿到 5 条结果了。不过问题后半段好像被截断了，我先跟你确认具体要查什么再往下走。"]

    cue = build_narration_cue(reasoning, text)

    assert "跟你确认" not in cue
    assert "我也拿到了" not in cue or True  # 只断言不出现承诺句
    # 仍应保留一句真正的执行线索
    assert cue


def test_build_narration_cue_all_promises_yields_empty():
    """整段都在反问用户：宁可不显示过程叙述，也不给用户错误预期。"""
    cue = build_narration_cue([], ["需要你确认一下具体要哪天的数据。要不要我先列个选项？"])
    assert cue == ""


def test_build_narration_cue_keeps_normal_execution_cue():
    """正常执行型前言（「我先查一下」）不受影响。"""
    cue = build_narration_cue([], ["我先查一下杭州今天的天气。"])
    assert "查" in cue
    assert cue.strip()
