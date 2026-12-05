import { describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import AgentThought from "../AgentThought.vue";
import { QueueEvent } from "@/shared/config";

vi.mock("@/shared/hooks/use-audio", () => ({
  useAudioPlayer: () => ({
    activeMessageId: { value: "" },
    activeThoughtId: { value: "" },
    activeStreamType: { value: "" },
    thoughtAudioLoading: { value: false },
    startThoughtAudioStream: vi.fn(),
    stopAudioStream: vi.fn(),
  }),
}));

vi.mock("vue-i18n", () => ({
  useI18n: () => ({
    t: (key: string) => (key.startsWith("chat.thought.events.") ? key.split(".").pop() : key),
  }),
}));

vi.mock("@arco-design/web-vue", () => ({
  Message: { warning: vi.fn(), success: vi.fn() },
}));

const mountThought = (props: Record<string, unknown> = {}) =>
  mount(AgentThought, {
    props: {
      loading: false,
      agent_thoughts: [
        {
          id: "thought-1",
          event: QueueEvent.agentThought,
          thought: "????????????????????",
          latency: 1.2,
        },
        {
          id: "thought-2",
          event: QueueEvent.agentAction,
          tool: "create_app",
          tool_input: { timeline: { todos: [{ content: "??????", status: "done" }] } },
          observation: "???????",
          latency: 0.8,
        },
      ],
      default_visible: true,
      ...props,
    },
    global: { stubs: { "icon-copy": true, "icon-pause": true, "icon-play-circle": true, "icon-loading": true } },
  });

describe("AgentThought AICSS render", () => {
  it("renders the reasoning header and tool call cards", () => {
    const wrapper = mountThought();
    expect(wrapper.find(".agent-thought__header").exists()).toBe(true);
    expect(wrapper.find(".agent-thought__cards").exists()).toBe(true);
    expect(wrapper.findAll(".agent-thought-card")).toHaveLength(2);
    expect(wrapper.findAll(".aicss-tool-call")).toHaveLength(2);
    expect(wrapper.find(".aicss-tool-call__status-dot").exists()).toBe(true);
    expect(wrapper.text()).toContain("????????????????????");
    expect(wrapper.text()).toContain("create_app");
  });

  it("filters orchestrator routing observability from user thought cards", () => {
    const wrapper = mountThought({
      agent_thoughts: [
        {
          id: "routing-1",
          event: QueueEvent.agentThought,
          thought: "Orchestrator routing decision",
          observation: JSON.stringify({
            intent: "tool_task",
            execution_mode: "single_agent_with_tools",
            recommended_model_tier: "2",
          }),
          tool: "orchestrator",
          tool_input: {
            intent: "tool_task",
          },
          latency: 0,
        },
        {
          id: "thought-1",
          event: QueueEvent.agentThought,
          thought: "先检查磁盘空间，再生成清理计划",
          latency: 1.2,
        },
      ],
    });

    expect(wrapper.findAll(".agent-thought-card")).toHaveLength(1);
    expect(wrapper.text()).not.toContain("tool_task");
    expect(wrapper.text()).not.toContain("Orchestrator routing decision");
    expect(wrapper.text()).toContain("先检查磁盘空间，再生成清理计划");
  });
});

describe("AgentThought 渲染 attachment_notes（2026-12-05 审计补）", () => {
  /**
   * 后端在附件被分层摘要 / 部分页识别失败 / 解析整体失败时下发
   * `event: attachment_notes` + `{notes: string[]}`。
   *
   * 修复前的断链：`chat-stream.ts` 已把 notes 写进 `agent_thoughts`，
   * 但 `AgentThought.vue` 的渲染白名单**不含该事件** → 仍然静默。
   * 这条测试锁定「白名单包含它且能渲染出文案」。
   */
  it("renders attachment notes as a visible card", () => {
    const wrapper = mountThought({
      agent_thoughts: [
        {
          id: "n1",
          event: "attachment_notes",
          observation: "文档较长，已做分层摘要\n第 3 页图片识别失败",
        },
      ],
    })

    const text = wrapper.text()
    expect(text).toContain("分层摘要")
    expect(text).toContain("识别失败")
  })

  it("does not render an empty attachment_notes card", () => {
    // 空 observation 的卡片会变成「只有标题没有内容」的噪声，与既有过滤口径一致
    const wrapper = mountThought({
      agent_thoughts: [{ id: "n2", event: "attachment_notes", observation: "" }],
    })
    expect(wrapper.findAll(".agent-thought-card")).toHaveLength(0)
  })
})
