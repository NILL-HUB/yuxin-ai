/**
 * 移动端流式渲染必须走响应式代理（2026-12-05 审计修复）。
 *
 * ## 断链（影响移动 Web + App 全部对话）
 *
 * `MobileChat.vue` 手动发送路径：
 *
 * ```js
 * const streaming = { id: '', answer: '', agent_thoughts: [], loading: true, ... }  // 普通对象
 * messages.value = [streaming, ...]                                                 // 塞进 ref 数组
 * // 后续每帧：
 * applyChatStreamEvent(streaming, eventResponse, streamState)                       // ❌ 原始对象
 * ```
 *
 * Vue 3 的响应式只拦截**经 Proxy 的写入**。`messages.value = [streaming]` 后，
 * 数组里的元素被包成 Proxy；而后续 SSE 帧改的是**原始对象**，Proxy 感知不到
 * → **正文与工具进度不会实时更新**，只有其他响应式源变化（队列轮询 2-4s、
 * loading 结束）时整块跳变。用户看到的不是逐字流。
 *
 * ## 同一文件里已有正确写法（证明是漏改，不是设计如此）
 *
 * `MobileChat.vue:753-756` 的注释：
 *
 * > 返回原始对象会让后续帧改到未托管对象上（帧收到但界面不更新）。
 *
 * → 外部 run 接管路径专门返回了「数组里的那个对象」（Proxy）。
 * 手动发送路径漏了同样的处理。
 *
 * ## 修复口径
 *
 * `applyChatStreamEvent` 与 run 轮询写 `answer` 时，都必须拿到**数组里的元素**
 * （Proxy），而不是创建时的局部变量。
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const SOURCE_PATH = resolve(__dirname, "../MobileChat.vue");

function source(): string {
  return readFileSync(SOURCE_PATH, "utf-8");
}

describe("移动端流式渲染必须走响应式代理", () => {
  it("applyChatStreamEvent 不能传原始局部对象", () => {
    // 允许的写法：applyChatStreamEvent(<proxy>, ...)，proxy 来自 messages.value[...]
    const offenders = [...source().matchAll(/applyChatStreamEvent\(\s*(streaming|activeStreamingMessage)\s+as\s+never/g)];
    expect(
      offenders.length,
      `发现 applyChatStreamEvent(${offenders[0]?.[1]}, ...) —— 传原始对象不会触发 Vue 渲染（帧收到但界面不更新）。应从 messages.value 取那个元素（Proxy）。`,
    ).toBe(0);
  });

  it("必须存在从 messages.value 取流式对象的写法", () => {
    const src = source();
    expect(
      src.includes("messages.value[0]") || src.includes("reactiveStreamingMessage"),
      "没有从 messages.value 取流式对象的写法 —— 意味着仍在用原始对象",
    ).toBe(true);
  });

  it("activeStreamingMessage 必须指向 Proxy 而非原始对象", () => {
    // `activeStreamingMessage.answer = ...` 这类写法本身没问题 —— 关键是它
    // 指向谁。赋值必须发生在 `messages.value = [...]` **之后**，且取数组元素。
    const src = source();
    const idxAssignMessages = src.indexOf("messages.value = [streaming");
    expect(idxAssignMessages, "未找到 messages.value 赋值").toBeGreaterThan(0);
    const idxAssignActive = src.indexOf("activeStreamingMessage = reactiveStreamingMessage");
    expect(
      idxAssignActive,
      "`activeStreamingMessage` 必须赋值成 `reactiveStreamingMessage`（数组元素/Proxy）",
    ).toBeGreaterThan(idxAssignMessages);
    // 反向：不能再有 `activeStreamingMessage = streaming`（原始对象）
    expect(
      /activeStreamingMessage\s*=\s*streaming\b/.test(src),
      "`activeStreamingMessage = streaming` 是原始对象，写入不触发渲染",
    ).toBe(false);
  });
});

describe('移动端必须渲染机密记忆确认卡 / 澄清卡（2026-12-05 前端审计补）', () => {
  /**
   * 后端在召回命中机密记忆时下发 `memory_confirmation_required`，
   * 用户授权后同一批记忆才注入。`chat-stream` 三端共用解析并写进 state，
   * 但此前**只有 PC 渲染卡片** —— 移动端用户只能"不允许"，记忆永不注入。
   *
   * 这是「端能力缺失」而非设计如此：卡片组件本身就在 `shared/components`
   * （跨端可复用），只是移动端没 import。
   */
  it('imports and renders MemoryConfirmationCard', () => {
    const src = source();
    expect(src).toContain("MemoryConfirmationCard");
    expect(src).toContain("<MemoryConfirmationCard");
  });

  it('imports and renders ChatClarifyCard', () => {
    const src = source();
    expect(src).toContain("ChatClarifyCard");
    expect(src).toContain("<ChatClarifyCard");
  });

  it('wires allow/deny handlers to the memory confirmation service', () => {
    const src = source();
    expect(src).toContain("confirmMemoryConfirmation");
    expect(src).toContain("cancelMemoryConfirmation");
  });

  it('extracts prompts from stream state', () => {
    const src = source();
    expect(src).toContain("streamState.memoryConfirmationPrompt");
    expect(src).toContain("streamState.clarifyPrompt");
  });
});
