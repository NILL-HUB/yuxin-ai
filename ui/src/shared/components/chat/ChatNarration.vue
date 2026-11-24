<script setup lang="ts">
/**
 * 小钰的第一人称过程叙述（对话 UI 组件层）。
 *
 * 输入是 `agent_progress` 里的结构化 `narration` 事实（thought/memory/plan/tool/
 * dispatch/agent），本组件按当前语言组织成「我想了一下 / 我记得你 / {tool}…」的
 * 口语流。工具参数、JSON、原始输出仍留在下方折叠卡里，叙述层不展示技术字段。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import IconYujianwo from '@/shared/components/icons/IconYujianwo.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'
import type { ProgressEntry } from '@/shared/views/chat-progress'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const props = withDefaults(
  defineProps<{
    entries: ProgressEntry[]
    /** 是否显示「过程」标题：时间线里只有第一段叙述显示，避免每段重复标题 */
    showHeader?: boolean
  }>(),
  { showHeader: true },
)

const { t, locale } = useI18n()
const expanded = ref(false)

type Narration = NonNullable<TaskProgressPayload['narration']>

const itemSeparator = computed(() => (locale.value.startsWith('zh') ? '；' : '; '))

const joinItems = (items?: string[]) =>
  (items || []).map((item) => String(item || '').trim()).filter(Boolean).join(itemSeparator.value)

const renderLine = (narration: Narration): string => {
  const kind = String(narration.kind || '')
  const status = String(narration.status || '')
  const tool = String(narration.tool_label || t('chat.progress.fallbackTool'))
  const summary = String(narration.summary || '').trim()
  if (kind === 'thought') {
    const text = String(narration.text || '').trim()
    if (!text) {
      // 模型这一轮没有前言/摘要（只有工具计划）：报一句「接下来用 X」，
      // 让「干一段 → 汇报一句 → 再干一段」的节奏不断档（2026-11-25 用户反馈：
      // 旧实现整条丢弃，多轮任务只剩最后一次汇报）。
      // 没有下一步工具时才静默——「先理一下你的需求」这类空话仍然不显示。
      const nextTool = String(narration.tool_label || '').trim()
      return nextTool ? t('chat.narration.thoughtNext', { tool: nextTool }) : ''
    }
    // 异步摘要已经是口语旁白，不再套「我想了一下：」前缀。
    if (String(narration.source || '') === 'async_summary') return text
    return t('chat.narration.thought', { text })
  }
  if (kind === 'memory') {
    // 2026-11-15（NILL 实测）：此前把召回的**原文**拼进固定话术
    // （「我记得你之前提到过：用户：…；助手：…」），在聊天流里读起来像复读机，
    // 且原文本身可能是对话流水（不该当事实展示）。这里只报条数，
    // 具体记忆去「记忆」页看（那里有完整上下文与来源）。
    const count = (narration.memory_items || []).filter((x) => String(x || '').trim()).length
    return count ? t('chat.narration.memory', { count }) : ''
  }
  if (kind === 'plan') {
    const steps = (narration.steps || []).map((step) => String(step || '').trim()).filter(Boolean)
    if (!steps.length) return ''
    if (steps.length === 1) return t('chat.narration.planSingle', { step: steps[0] })
    return t('chat.narration.plan', { count: steps.length, steps: joinItems(steps) })
  }
  if (kind === 'tool') {
    if (status === 'error') {
      return t('chat.narration.toolError', {
        summary: summary || t('chat.progress.reason.error'),
      })
    }
    if (status === 'success') {
      return summary
        ? t('chat.narration.toolSuccess', { tool, summary })
        : t('chat.narration.toolSuccessNoSummary', { tool })
    }
    if (status === 'pending') return t('chat.narration.toolPending', { tool })
    return summary
      ? t('chat.narration.toolRunningWithSummary', { tool, summary })
      : t('chat.narration.toolRunning', { tool })
  }
  if (kind === 'dispatch') {
    const names = joinItems(narration.agent_names)
    return t('chat.narration.dispatch', {
      count: Number(narration.agent_count || 0) || (narration.agent_names || []).length,
      names: names || '…',
    })
  }
  if (kind === 'ask') {
    const askKind = String(narration.ask_kind || '')
    if (askKind === 'memory') {
      return t('chat.narration.askMemory', {
        count: Number(narration.count || 0) || 1,
      })
    }
    if (askKind === 'clarify') {
      // 不复述问题全文：追问正文 / ChatClarifyCard 已经展示了一遍，
      // 过程区再贴一遍就是同一段话出现两次（2026-11-15 浏览器实测）。
      return t('chat.narration.askClarify')
    }
    if (askKind === 'action') return t('chat.narration.askAction')
    return t('chat.narration.ask')
  }
  if (kind === 'agent') {
    const name = String(narration.agent_name || '').trim()
    if (!name) return ''
    if (status === 'error') return t('chat.narration.agentError', { name })
    if (status === 'success') return t('chat.narration.agentSuccess', { name })
    return t('chat.narration.agentRunning', { name })
  }
  return ''
}

type NarrationLine = {
  key: string
  kind: string
  status: string
  text: string
  label: string
  /** 该行是否来自「无执行摘要的成功工具」（可被合并成一句） */
  toolWithoutSummary?: boolean
  /** 工具展示名（合并时用于拼接「A、B、C 都跑完了」） */
  toolName?: string
  /** 模型生成、可能含 Markdown（列表/代码/多行）的叙述才按 Markdown 渲染 */
  markdown: boolean
  /**
   * Markdown 叙述的模板前缀（纯文本，如「我想了一下：」）。
   * 仅当模型文本首行是块级 Markdown 标记时才拆出来：整段拼成一个字符串
   * 交给 Markdown 时，`- ` 等标记会被并进前缀那一行，列表/代码块不解析。
   * 普通散文不拆（prefix/body 均为 undefined），沿用整段渲染。
   */
  prefix?: string
  /** Markdown 叙述的模型文本（仅拆前缀时给出） */
  body?: string
}

/**
 * 哪些叙述来自模型自由生成、需要 Markdown 渲染：
 * - thought.text：模型思考原文；
 * - tool.summary：模型/异步摘要给出的结果概述；
 * - ask(clarify).question：模型向用户追问的问题。
 * 其余都是模板化短句（记忆条目、计划步骤、子代理名等），保持纯文本，
 * 避免把用户数据里的 `_`、`*` 误解析成格式。
 */
const isMarkdownNarration = (narration: Narration): boolean => {
  const kind = String(narration.kind || '')
  const status = String(narration.status || '')
  if (kind === 'thought') {
    return Boolean(String(narration.text || '').trim())
  }
  if (kind === 'tool') {
    return status !== 'pending' && Boolean(String(narration.summary || '').trim())
  }
  return false
}

/**
 * 模板前缀 + 模型文本 的拆分（仅覆盖「前缀在句首、模型文本在句尾」的模板）。
 *
 * 只有模型文本**首行**是 Markdown 块级标记（列表/标题/引用/围栏代码/表格/分隔线）
 * 时才拆分：这类文本拼在前缀后面会被当成普通段落，标记不生效。普通散文
 * （如「先确认一下你的偏好」）仍按原样整段渲染，保持「前缀 + 正文」一行的视觉。
 *
 * tool 的 error 分支把摘要嵌在句中括号里（`这一步没成功（{summary}）…`），
 * 拆成前/中/后三段会让句子断成三行，故保持整段 Markdown 渲染（见报告遗留项）。
 */
const startsWithBlockMarkdown = (text: string): boolean =>
  /^(?:[-*+]\s|\d+[.)]\s|#{1,6}\s|>\s|```|\||(?:---|===)\s*$)/.test(text)

const splitNarration = (prefix: string, body: string): { prefix: string; body: string } | null =>
  startsWithBlockMarkdown(body) ? { prefix, body } : null

const markdownParts = (narration: Narration): { prefix: string; body: string } | null => {
  const kind = String(narration.kind || '')
  const status = String(narration.status || '')
  const tool = String(narration.tool_label || t('chat.progress.fallbackTool'))
  if (kind === 'thought') {
    const text = String(narration.text || '').trim()
    if (!text) return null
    // 异步摘要直接整段按 Markdown 渲染，不加前缀
    if (String(narration.source || '') === 'async_summary') return null
    return splitNarration(t('chat.narration.thoughtPrefix'), text)
  }
  if (kind === 'tool' && status !== 'pending' && status !== 'error') {
    const summary = String(narration.summary || '').trim()
    if (!summary) return null
    const prefix = status === 'success'
      ? t('chat.narration.toolSuccessPrefix', { tool })
      : t('chat.narration.toolRunningPrefix', { tool })
    return splitNarration(prefix, summary)
  }
  return null
}

const lines = computed<NarrationLine[]>(() =>
  props.entries
    .filter((entry) => entry.payload.narration && String(entry.payload.narration.kind || ''))
    .map((entry) => {
      const narration = entry.payload.narration as Narration
      const kind = String(narration.kind || '')
      const status = String(narration.status || '')
      const tool = String(narration.tool_label || t('chat.progress.fallbackTool'))
      const parts = markdownParts(narration)
      let label =
        kind === 'thought' && String(narration.source || '') === 'async_summary'
          ? t('chat.narration.labels.progress')
          : t('chat.narration.labels.thought')
      if (kind === 'memory') label = t('chat.narration.labels.memory')
      else if (kind === 'plan') label = t('chat.narration.labels.plan')
      else if (kind === 'tool') {
        label = status === 'success'
          ? t('chat.narration.labels.toolDone')
          : status === 'error'
            ? t('chat.narration.labels.toolError')
            : t('chat.narration.labels.tool')
      } else if (kind === 'dispatch') label = t('chat.narration.labels.dispatch')
      else if (kind === 'agent') label = t('chat.narration.labels.agent')
      else if (kind === 'ask') label = t('chat.narration.labels.ask')
      const toolWithoutSummary =
        kind === 'tool' && status === 'success' && !String(narration.summary || '').trim()
      return {
        key: entry.key,
        kind,
        status,
        text: renderLine(narration),
        label,
        markdown: isMarkdownNarration(narration),
        prefix: parts?.prefix,
        body: parts?.body,
        toolWithoutSummary,
        toolName: kind === 'tool' ? tool : undefined,
      }
    })
    .filter((line) => line.text),
)

/**
 * 连续「无执行摘要的成功工具」合并成一句。
 *
 * 2026-11-15 NILL 实测：一次闲聊触发了 Screenshot / 本机终端 / Snapshot 三步，
 * 过程区刷出 4 行一模一样的「完成」，看不出发生了什么。合并后读作
 * 「Screenshot、本机终端、Snapshot 都跑完了」；展开过程仍逐条可见。
 */
const mergeToolRuns = (items: NarrationLine[]): NarrationLine[] => {
  const out: NarrationLine[] = []
  let run: NarrationLine[] = []
  const flush = () => {
    if (run.length === 1) {
      out.push(run[0])
    } else if (run.length > 1) {
      // 同名工具去重后计数：此前直接把 30 个「查看知识库素材」拼成一句话，
      // 读起来像刷屏的纯文本（2026-11-24 截图）。同一工具只出现一次并标 ×N。
      const counts = new Map<string, number>()
      for (const line of run) {
        const name = line.toolName || ''
        if (!name) continue
        counts.set(name, (counts.get(name) || 0) + 1)
      }
      const names = [...counts.entries()].map(([name, count]) =>
        count > 1 ? `${name} ×${count}` : name,
      )
      out.push({
        key: `toolgroup:${run.map((line) => line.key).join(',')}`,
        kind: 'tool',
        status: 'success',
        text: names.length
          ? t('chat.narration.toolGroup', { tools: names.join(itemSeparator.value) })
          : t('chat.narration.toolGroup', { tools: '…' }),
        label: t('chat.narration.labels.toolDone'),
        markdown: false,
      })
    }
    run = []
  }
  for (const line of items) {
    if (line.toolWithoutSummary) {
      run.push(line)
      continue
    }
    flush()
    out.push(line)
  }
  flush()
  return out
}

// 合并一次、两种状态共用：展开时也不能把 30 条同名工具原样铺开（ZCode 的
// 展开是「更多步骤」而不是「重复明细」）。
const mergedLines = computed(() => mergeToolRuns(lines.value))

const visibleLines = computed(() => {
  if (expanded.value) return mergedLines.value
  // 默认视图优先保留「思考/记忆/计划/分工/帮手」这条叙事主线，
  // 工具执行只取最近 3 条，避免连续 10 次「网页内容提取」把记忆和思考挤掉。
  const narrativeKinds = new Set(['thought', 'memory', 'plan', 'dispatch', 'agent', 'ask'])
  const narrative = mergedLines.value.filter((line) => narrativeKinds.has(line.kind)).slice(-4)
  const tools = mergedLines.value.filter((line) => line.kind === 'tool').slice(-3)
  const keep = new Set([...narrative, ...tools].map((line) => line.key))
  return mergedLines.value.filter((line) => keep.has(line.key))
})
const canExpand = computed(() => mergedLines.value.length > visibleLines.value.length)
</script>

<template>
  <div v-if="lines.length" class="chat-narration" data-test="chat-narration" aria-live="polite">
    <div v-if="showHeader" class="chat-narration__head">
      <span class="chat-narration__avatar" aria-hidden="true">
        <IconYujianwo type="full" :size="18" />
      </span>
      <span class="chat-narration__title">{{ t('chat.narration.title') }}</span>
      <button
        v-if="canExpand"
        type="button"
        class="chat-narration__toggle"
        @click="expanded = !expanded"
      >
        {{ expanded ? t('chat.narration.collapse') : t('chat.narration.expand') }}
      </button>
    </div>
    <ol class="chat-narration__lines">
      <li
        v-for="line in visibleLines"
        :key="line.key"
        class="chat-narration__line"
        :class="[
          `chat-narration__line--${line.kind}`,
          `chat-narration__line--${line.status || 'pending'}`,
        ]"
      >
        <span class="chat-narration__label">{{ line.label }}</span>
        <div class="chat-narration__content">
          <template v-if="line.markdown">
            <span v-if="line.prefix" class="chat-narration__prefix">{{ line.prefix }}</span>
            <MarkdownContent
              :content="line.body || line.text"
              variant="compact"
              class="chat-narration__text"
            />
          </template>
          <PlainTextBlock v-else :content="line.text" class="chat-narration__text" />
        </div>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.chat-narration {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-md, 12px);
  background: var(--aicss-surface);
}

.chat-narration__head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.chat-narration__avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 8px;
  background: var(--aicss-surface-2);
}

.chat-narration__title {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--aicss-text);
  font-size: 12.5px;
  font-weight: 600;
}

.chat-narration__toggle {
  flex: none;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font-size: 11.5px;
  cursor: pointer;
  padding: 0;
}

.chat-narration__lines {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.chat-narration__line {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  color: var(--aicss-text);
  font-size: 13px;
  line-height: 1.55;
}

.chat-narration__label {
  flex: none;
  min-width: 30px;
  margin-top: 1px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-muted);
  font-size: 10.5px;
  line-height: 17px;
  text-align: center;
}

.chat-narration__content {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

/* 模板前缀保持纯文本：与模型文本分开渲染，避免前缀吞掉首行列表标记 */
.chat-narration__prefix {
  color: inherit;
  overflow-wrap: anywhere;
}

.chat-narration__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}

/* 紧凑 Markdown 叙述：跟随叙述行字号/颜色，去掉首尾段间距 */
.chat-narration__text :deep(.markdown-body) {
  color: inherit;
  font-size: 13px !important;
  line-height: 1.55;
}

.chat-narration__text :deep(.markdown-body > :first-child) {
  margin-top: 0;
}

.chat-narration__text :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}

.chat-narration__line--thought .chat-narration__label {
  color: var(--aicss-accent-text);
}

.chat-narration__line--memory .chat-narration__label {
  color: var(--aicss-warning);
}

.chat-narration__line--tool.chat-narration__line--success .chat-narration__label {
  color: var(--aicss-success);
}

.chat-narration__line--tool.chat-narration__line--error .chat-narration__label {
  color: var(--aicss-danger);
}
</style>
