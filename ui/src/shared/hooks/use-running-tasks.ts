/**
 * 运行中任务共享状态（任务坞胶囊 / 面板共用一份轮询，避免两处各轮询一遍）。
 *
 * 单一权威：`useRunningTasks(conversationId)` 在页面级创建一次，胶囊与面板
 * 都消费同一份 items、同一个自适应轮询与实时信号唤醒。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  listRunningTasks,
  type RunningTaskItem,
} from '@/shared/services/running-tasks'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'

export const RUNNING_TASK_ACTIVE_STATUSES = [
  'running',
  'queued',
  'suspended',
  'waiting_person',
  'killing',
  'stalled',
] as const

const POLL_IDLE_MS = 5000
const POLL_OPEN_MS = 2000

const itemsSignature = (list: RunningTaskItem[]) =>
  list
    .map((item) => `${item.kind}:${item.id}:${item.status}:${item.title}`)
    .sort()
    .join('|')

export const useRunningTasks = (getConversationId: () => string) => {
  const items = ref<RunningTaskItem[]>([])
  const loading = ref(false)
  const clockTick = ref(0)
  let inflight = false
  let open = false
  let offRealtimeSignal: (() => void) | null = null

  const taskPoller = createAdaptivePolling({
    run: () => load({ silent: true }),
    activeMs: POLL_IDLE_MS,
    idleMs: 60_000,
    idleAfter: 3,
  })

  const runningItems = computed(() =>
    items.value.filter((item) =>
      (RUNNING_TASK_ACTIVE_STATUSES as readonly string[]).includes(item.status),
    ),
  )
  const count = computed(() => items.value.length)

  const load = async (options: { silent?: boolean } = {}): Promise<boolean> => {
    const conversationId = String(getConversationId() || '').trim()
    if (!conversationId || inflight) return false
    inflight = true
    if (!options.silent) loading.value = true
    let changed = false
    try {
      const resp = await listRunningTasks(conversationId)
      const next = resp.data?.items || []
      if (itemsSignature(next) !== itemsSignature(items.value)) {
        items.value = next
        changed = true
      }
      clockTick.value += 1
    } catch {
      // 轮询失败不打扰对话，保留上一次结果
    } finally {
      inflight = false
      if (!options.silent) loading.value = false
    }
    return changed
  }

  /** 面板展开时提高轮询频率（收起时低频，隐藏时自适应轮询自身暂停）。 */
  const setExpanded = (expanded: boolean) => {
    open = expanded
    taskPoller.setActiveMs(expanded ? POLL_OPEN_MS : POLL_IDLE_MS)
  }

  const start = () => {
    taskPoller.start()
    offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
      if (signal === 'running_tasks' || signal === 'chat_queue') taskPoller.wake()
    })
  }

  const stop = () => {
    taskPoller.stop()
    offRealtimeSignal?.()
    offRealtimeSignal = null
  }

  onMounted(() => {
    void load()
    start()
  })
  onBeforeUnmount(stop)
  watch(
    () => String(getConversationId() || '').trim(),
    () => {
      items.value = []
      void load()
    },
  )

  return {
    items,
    runningItems,
    count,
    loading,
    clockTick,
    load,
    setExpanded,
    refresh: () => load({ silent: true }),
  }
}
