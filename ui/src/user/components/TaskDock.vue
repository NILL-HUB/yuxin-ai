<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import TaskDockChips from '@/shared/components/chat/TaskDockChips.vue'
import {
  listRunningTasks,
  operateRunningTask,
  resumeSubtask,
  type RunningTaskAction,
  type RunningTaskItem,
} from '@/shared/services/running-tasks'
import { getErrorMessage } from '@/shared/utils/error'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'

const props = defineProps<{ conversationId: string }>()
const { t } = useI18n()

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const triggerRef = ref<HTMLElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)
const panelStyle = ref<Record<string, string>>({})
const loading = ref(false)
const acting = ref('')
const items = ref<RunningTaskItem[]>([])
let inflight = false
const POLL_IDLE_MS = 5000
const POLL_OPEN_MS = 2000
// 常驻自适应轮询：服务端 running_tasks 信号即时唤醒；无信号时按 2s(展开)/5s(收起)，
// 连续无变化退避到 60s 兜底；页面隐藏自动暂停。
const taskPoller = createAdaptivePolling({
  run: () => load({ silent: true }),
  activeMs: POLL_IDLE_MS,
  idleMs: 60_000,
  idleAfter: 3,
})
let offRealtimeSignal: (() => void) | null = null
// 运行时长文本的刷新节拍：只更新文本节点，不替换 items 引用（避免整列表重渲染闪烁）。
// 独立 1s 定时器：轮询在「无变化」时退避到 60s，若耗时只靠轮询 tick 会冻结
// （实测：任务坞「运行中 0:06」连续 60 秒不动，用户以为任务卡死）。
const clockTick = ref(0)
let clockTimer: ReturnType<typeof setInterval> | null = null
let positionRaf: number | null = null
let anchorObserver: ResizeObserver | null = null

const count = computed(() => items.value.length)
const ACTIVE_STATUSES = [
  'running',
  'queued',
  'suspended',
  'waiting_person',
  'killing',
  'stalled',
]
// 运行中（用于自动弹出）；终态子代理保留在面板里可回看（ZCode 式胶囊）。
const runningItems = computed(() =>
  items.value.filter((item) => ACTIVE_STATUSES.includes(item.status)),
)
const taskSignature = computed(() =>
  runningItems.value
    .map((item) => `${item.kind}:${item.id}`)
    .sort()
    .join('|'),
)
// 用户手动收起过的「任务批次」：同一批任务不再自动弹出；出现新任务会重新弹。
const dismissedSignatures = ref<Set<string>>(new Set())

const STATUS_KEYS: Record<string, string> = {
  queued: 'taskDock.status.queued',
  running: 'taskDock.status.running',
  suspended: 'taskDock.status.suspended',
  waiting_person: 'taskDock.status.waiting_person',
  killing: 'taskDock.status.killing',
  completed: 'taskDock.status.completed',
  failed: 'taskDock.status.failed',
  cancelled: 'taskDock.status.cancelled',
  stalled: 'taskDock.status.stalled',
  lost: 'taskDock.status.lost',
}

const statusLabel = (status: string) => {
  const key = STATUS_KEYS[status]
  return key ? t(key) : status || '—'
}

const statusClass = (status: string) => {
  if (status === 'stalled') return 'bg-amber-600'
  if (status === 'suspended') return 'bg-amber-500'
  if (status === 'waiting_person') return 'bg-orange-500'
  if (status === 'failed') return 'bg-red-500'
  if (status === 'lost' || status === 'cancelled') return 'bg-slate-500'
  if (status === 'queued' || status === 'killing') return 'bg-slate-400'
  return 'bg-emerald-500'
}

const kindLabel = (kind: string) => t(`taskDock.kinds.${kind}`)

const formatElapsed = (startedAt: number) => {
  if (!startedAt) return ''
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - startedAt))
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  return `${minutes}:${String(rest).padStart(2, '0')}`
}

/** 运行时长：依赖 clockTick 以按轮询节拍刷新，但不触发 items 替换。 */
const elapsedLabel = (startedAt: number) => {
  void clockTick.value
  return formatElapsed(startedAt)
}

// 终态子代理的结果摘要展开状态（key = kind:id）
const expanded = ref<Set<string>>(new Set())
const itemKey = (item: RunningTaskItem) => `${item.kind}:${item.id}`
const isExpanded = (item: RunningTaskItem) => expanded.value.has(itemKey(item))
const toggleExpand = (item: RunningTaskItem) => {
  const next = new Set(expanded.value)
  if (next.has(itemKey(item))) next.delete(itemKey(item))
  else next.add(itemKey(item))
  expanded.value = next
}
/**
 * 任务结果预览：后端存的是 Markdown 原文，胶囊面板空间小且不渲染格式，
 * 直接展示会出现 `##`、`|---|`、`**加粗**` 等纯文本符号。
 * 这里做**纯文本归一**（去标题/加粗/表格分隔/列表符号），只保留可读内容。
 */
const toPlainPreview = (text: string) =>
  text
    .replace(/^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/gm, '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*(.+?)\*\*/g, '$1')
    .replace(/`{1,3}/g, '')
    .replace(/^\s*[-*+]\s+/gm, '')
    .replace(/\|/g, ' ')
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\n{2,}/g, '\n')
    .trim()

const resultPreview = (item: RunningTaskItem) => {
  const value = item.detail?.result_preview
  return typeof value === 'string' ? toPlainPreview(value) : ''
}
const childConversationId = (item: RunningTaskItem) => {
  const value = item.detail?.child_conversation_id
  return typeof value === 'string' ? value : ''
}
const durationLabel = (item: RunningTaskItem) => {
  const value = item.detail?.duration_seconds
  if (typeof value !== 'number' || value <= 0) return ''
  const minutes = Math.floor(value / 60)
  const seconds = value % 60
  return minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`
}

/** 用「ID + 状态 + 标题」判断数据是否变化；不变时不替换数组引用。 */
const itemsSignature = (list: RunningTaskItem[]) =>
  list
    .map((item) => `${item.kind}:${item.id}:${item.status}:${item.title}`)
    .sort()
    .join('|')

const load = async (options: { silent?: boolean } = {}): Promise<boolean> => {
  if (!props.conversationId || inflight) return false
  inflight = true
  if (!options.silent) loading.value = true
  let changed = false
  try {
    const resp = await listRunningTasks(props.conversationId)
    const next = resp.data?.items || []
    if (itemsSignature(next) !== itemsSignature(items.value)) {
      items.value = next
      changed = true
    }
    clockTick.value += 1
    maybeAutoOpen()
  } catch {
    // 面板轮询失败不打扰对话，保留上一次结果
  } finally {
    inflight = false
    if (!options.silent) loading.value = false
  }
  return changed
}

const schedulePolling = () => {
  taskPoller.setActiveMs(open.value ? POLL_OPEN_MS : POLL_IDLE_MS)
}

const stopPolling = () => {
  taskPoller.stop()
}

const startPolling = () => {
  taskPoller.start()
}

/** 检测到新的运行中任务时自动展开（用户收起过的同一批任务不重复弹）。 */
const maybeAutoOpen = () => {
  const signature = taskSignature.value
  if (!signature || open.value) return
  if (dismissedSignatures.value.has(signature)) return
  open.value = true
  schedulePolling()
}

const toggle = () => {
  if (open.value) {
    close()
    return
  }
  open.value = true
  schedulePolling()
}

const close = () => {
  if (taskSignature.value) dismissedSignatures.value.add(taskSignature.value)
  open.value = false
  schedulePolling()
}

const onDocumentPointerDown = (event: PointerEvent) => {
  if (!open.value) return
  const target = event.target as Node
  // 浮层 Teleport 到 body，不在 root 内，需单独判断
  if (root.value?.contains(target) || panelRef.value?.contains(target)) return
  close()
}

/**
 * 浮层定位：标题卡带 backdrop-blur，会创建层叠上下文，absolute + z-index 会被
 * 消息区盖住。改为 Teleport 到 body + fixed，位置按触发按钮的视口坐标实时计算。
 */
const updatePanelPosition = () => {
  const element = triggerRef.value
  if (!element) return
  const rect = element.getBoundingClientRect()
  const width = Math.min(420, Math.max(240, window.innerWidth - 24))
  // 以触发胶囊的**左边缘**对齐并夹在视口内：旧实现用 right 偏移，胶囊在左侧时
  // 会把面板推到屏幕外，组件里只露出窄窄一条（2026-11-24 截图：点开只看得到一点点）。
  const left = Math.min(
    Math.max(12, rect.left),
    Math.max(12, window.innerWidth - width - 12),
  )
  // 胶囊已挪到输入框上方：优先向上弹出（避免盖住输入区），上方不够再向下
  const spaceAbove = rect.top
  const placeAbove = spaceAbove > 320
  panelStyle.value = placeAbove
    ? {
        position: 'fixed',
        left: `${left}px`,
        bottom: `${Math.max(12, window.innerHeight - rect.top + 8)}px`,
        width: `${width}px`,
        zIndex: '2147483000',
      }
    : {
        position: 'fixed',
        left: `${left}px`,
        top: `${Math.max(12, Math.min(rect.bottom + 8, window.innerHeight - 160))}px`,
        width: `${width}px`,
        zIndex: '2147483000',
      }
}

const cancelScheduledPanelPosition = () => {
  if (positionRaf !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(positionRaf)
  }
  positionRaf = null
}

/**
 * 等本次 DOM 更新完成后再测锚点：任务胶囊首次出现时会让输入区整体上移，
 * 在同一 tick 里读 triggerRef 拿到的是胶囊插入前的旧 bottom → 面板会压住输入框
 * （2026-12-17 用户反馈：首次自动展开位置错，关闭再打开才对）。
 * nextTick 后先算一次，下一帧再校准一次（字体/布局稳定）。
 */
const schedulePanelPosition = () => {
  if (typeof window === 'undefined') return
  void nextTick(() => {
    if (!open.value) return
    updatePanelPosition()
    if (typeof requestAnimationFrame === 'function') {
      cancelScheduledPanelPosition()
      positionRaf = requestAnimationFrame(() => {
        positionRaf = null
        if (open.value) updatePanelPosition()
      })
    }
  })
}

const onDocumentKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape') close()
}

// 继续执行一个已结束的子任务（在它的子会话里发起新一轮）
const resuming = ref('')
const resumeItem = async (item: RunningTaskItem) => {
  if (resuming.value) return
  resuming.value = item.id
  try {
    const resp = await resumeSubtask(props.conversationId, item.id)
    if (resp.data?.ok === false) {
      Message.error(resp.data?.error || t('taskDock.actionFailed'))
    } else {
      // 后端可能返回 note（如设备失联时「已在本地结束该任务」）：直接展示，
      // 用户需要知道这次终止并没有真正送达设备，只是本地收口。
      const note = String(resp.data?.note || '').trim()
      Message.success(note || t('taskDock.actionDone'))
      await load()
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('taskDock.actionFailed')))
  } finally {
    resuming.value = ''
  }
}

const confirmCancel = (item: RunningTaskItem) => {
  Modal.warning({
    title: t('taskDock.confirmCancelTitle'),
    content: t('taskDock.confirmCancelContent', { name: item.title || t('taskDock.title') }),
    okText: t('taskDock.actions.cancel'),
    cancelText: t('common.cancel'),
    onOk: () => act(item, 'cancel'),
  })
}

const act = async (item: RunningTaskItem, action: RunningTaskAction) => {  if (acting.value) return
  acting.value = `${item.id}:${action}`
  try {
    const resp = await operateRunningTask(props.conversationId, item.kind, item.id, action)
    if (resp.data?.ok === false) {
      Message.error(resp.data?.error || t('taskDock.actionFailed'))
    } else {
      Message.success(t('taskDock.actionDone'))
      await load()
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('taskDock.actionFailed')))
  } finally {
    acting.value = ''
  }
}

watch(
  () => props.conversationId,
  () => {
    // 新会话首轮由服务端建会话后立即拉取任务（否则轮询处于 60s 退避，任务坞长时间空白）
    void load()
    taskPoller.wake()
    if (open.value) startPolling()
  },
)

watch(
  open,
  (value) => {
    if (typeof window === 'undefined') return
    schedulePolling()
    cancelScheduledPanelPosition()
    if (value) {
      // flush:'post'：等任务胶囊/浮层插入 DOM 后再测锚点；schedule 再做下一帧校准
      updatePanelPosition()
      schedulePanelPosition()
      window.addEventListener('resize', updatePanelPosition)
      window.addEventListener('scroll', updatePanelPosition, true)
    } else {
      window.removeEventListener('resize', updatePanelPosition)
      window.removeEventListener('scroll', updatePanelPosition, true)
    }
  },
  { flush: 'post' },
)

// 胶囊数量变化（新增终端/任务）会改变输入区高度与锚点位置：展开中同步重算
watch(taskSignature, () => {
  if (open.value) schedulePanelPosition()
})

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  document.addEventListener('keydown', onDocumentKeydown)
  // 常驻轮询：即使面板收起，也要能感知新任务并自动展开、更新收起态条目。
  startPolling()
  // 服务端任务状态变化 → 立即刷新（任务出现/开始/结束、会话绑定）
  offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal === 'running_tasks' || signal === 'conversations') taskPoller.wake()
  })
  // 锚点尺寸变化（胶囊出现/增减、字体或布局变化）时重算浮层位置
  if (typeof ResizeObserver !== 'undefined' && triggerRef.value) {
    anchorObserver = new ResizeObserver(() => {
      if (open.value) schedulePanelPosition()
    })
    anchorObserver.observe(triggerRef.value)
  }
  // 秒表与数据轮询解耦：耗时每秒刷新，不受退避影响
  clockTimer = setInterval(() => {
    clockTick.value += 1
  }, 1000)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
  offRealtimeSignal?.()
  offRealtimeSignal = null
  cancelScheduledPanelPosition()
  anchorObserver?.disconnect()
  anchorObserver = null
  if (clockTimer) clearInterval(clockTimer)
  clockTimer = null
  stopPolling()
})
</script>

<template>
  <div ref="root" class="relative">
    <span ref="triggerRef" class="inline-flex">
      <TaskDockChips :items="items" :expanded="open" @toggle="toggle" />
    </span>

    <Teleport to="body">
      <div
        v-if="open"
        ref="panelRef"
        data-test="task-dock-panel"
        class="max-w-[calc(100vw-1.5rem)] overflow-hidden rounded-xl border border-border-c/70 bg-surface shadow-lg"
        :style="panelStyle"
        @click.stop
      >
      <header class="flex items-center justify-between border-b border-border-c/50 px-3 py-2">
        <span class="text-sm font-semibold text-text">
          {{ t('taskDock.title') }}
          <span v-if="count" class="text-xs font-normal text-subtle">({{ count }})</span>
        </span>
        <button
          type="button"
          class="rounded px-1.5 py-0.5 text-xs text-subtle hover:bg-surface-2"
          :disabled="loading"
          @click="load()"
        >
          {{ t('taskDock.refresh') }}
        </button>
      </header>

      <div class="max-h-[420px] overflow-y-auto p-2">
        <AppEmpty
          v-if="!loading && items.length === 0"
          variant="inline"
          :title="t('taskDock.empty')"
        />
        <ul v-else class="flex flex-col gap-1.5">
          <li
            v-for="item in items"
            :key="`${item.kind}:${item.id}`"
            class="rounded-lg border border-border-c/40 bg-surface-2/40 px-2.5 py-2"
          >
            <div class="flex items-start gap-2">
              <span
                class="mt-1.5 h-2 w-2 shrink-0 rounded-full"
                :class="statusClass(item.status)"
              />
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-1.5">
                  <span class="shrink-0 rounded bg-surface-3 px-1.5 py-0.5 text-[10px] text-muted">
                    {{ kindLabel(item.kind) }}
                  </span>
                  <span class="truncate text-sm font-medium text-text" :title="item.title">
                    {{ item.title }}
                  </span>
                </div>
                <div class="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11px] text-subtle">
                  <span>{{ statusLabel(item.status) }}</span>
                  <span v-if="item.started_at">
                    {{
                      ACTIVE_STATUSES.includes(item.status)
                        ? elapsedLabel(item.started_at)
                        : durationLabel(item)
                    }}
                  </span>
                  <span v-if="item.kind === 'terminal' && item.detail?.cwd" class="truncate">
                    {{ item.detail.cwd }}
                  </span>
                </div>
                <div
                  v-if="resultPreview(item)"
                  class="mt-1.5 rounded-md bg-surface-3/40 px-2 py-1 text-[11px] leading-relaxed text-muted"
                >
                  <p :class="isExpanded(item) ? 'whitespace-pre-wrap' : 'line-clamp-2'">
                    {{ resultPreview(item) }}
                  </p>
                  <button
                    v-if="resultPreview(item).length > 80"
                    type="button"
                    class="mt-0.5 text-[11px] text-accent hover:underline"
                    @click="toggleExpand(item)"
                  >
                    {{
                      isExpanded(item)
                        ? t('taskDock.actions.collapse')
                        : t('taskDock.actions.expand')
                    }}
                  </button>
                </div>
              </div>
            </div>

            <div class="mt-1.5 flex flex-wrap items-center justify-end gap-1">
              <AppButton
                v-if="item.cancellable"
                variant="text"
                size="mini"
                :loading="acting === `${item.id}:cancel`"
                :title="t('taskDock.hints.cancel')"
                @click="confirmCancel(item)"
              >
                {{ t('taskDock.actions.cancel') }}
              </AppButton>
              <AppButton
                v-if="item.resumable"
                variant="text"
                size="mini"
                :loading="acting === `${item.id}:resume`"
                :title="t('taskDock.hints.resume')"
                @click="act(item, 'resume')"
              >
                {{ t('taskDock.actions.resume') }}
              </AppButton>
              <AppButton
                v-if="item.kind === 'subtask' && !ACTIVE_STATUSES.includes(item.status)"
                variant="text"
                size="mini"
                :loading="resuming === item.id"
                :title="t('taskDock.hints.continueTask')"
                @click="resumeItem(item)"
              >
                {{ t('taskDock.actions.continueTask') }}
              </AppButton>
              <AppButton
                v-if="childConversationId(item)"
                variant="text"
                size="mini"
                :title="t('taskDock.hints.openChild')"
                @click="
                  $router.push({
                    path: '/home',
                    query: { conversation_id: childConversationId(item) },
                  })
                "
              >
                {{ t('taskDock.actions.openChild') }}
              </AppButton>
              <AppButton
                v-if="item.kind === 'confirmation'"
                variant="text"
                size="mini"
                @click="$router.push('/approvals')"
              >
                {{ t('taskDock.actions.goReview') }}
              </AppButton>
            </div>
          </li>
        </ul>
      </div>
    </div>
    </Teleport>
  </div>
</template>
