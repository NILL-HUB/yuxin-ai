<script setup lang="ts">
/**
 * 出片草稿作业面（右侧工作台第一个作业面）：完整时间轴编辑。
 *
 * 能做什么（用户需求 2026-10-15）：一键成片后预览的是**草稿**——在这里手动调整
 * （拖动片段边界改 in/out、拖动排序、拖字幕/贴纸改时间、改 BGM 增益……），
 * 或点「让小钰改」把指令发给小钰精调；确认后「渲染成片」。
 *
 * 编辑语义：
 * - 所有拖拽/表单改动先进**本地副本**（plan），保存时与服务端基线对账生成
 *   **最小路径编辑集**（`edits[]`）一次性提交（版本 +1，可回滚）；
 * - 撤销栈在本地（Ctrl+Z），最多 50 步；未保存离开时提示。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { getErrorMessage } from '@/shared/utils/error'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { useCredentialStore } from '@/shared/stores/credential'
import {
  getVideoDraft,
  patchVideoDraft,
  renderVideoDraft,
  rollbackVideoDraft,
  type VideoDraftEdit,
  type VideoDraftPayload,
} from '@/shared/services/video-drafts'
import type { WorkbenchPayload } from '@/shared/views/workbench'
import { workbenchState } from '@/shared/views/workbench'
import TimelinePreview from './TimelinePreview.vue'
import {
  clipDuration as planClipDuration,
  clipOffsets as planClipOffsets,
  totalDuration as planTotalDuration,
  type PlanClip,
} from '@/shared/views/video-plan'

const props = defineProps<{ payload: WorkbenchPayload }>()
const emit = defineEmits<{ (e: 'compose', text: string): void }>()
const { t } = useI18n()
const credentialStore = useCredentialStore()

type AnyRecord = Record<string, unknown>
// 输出/音频/转场在检查器里直接 v-model，需要具体形状（其余字段仍按宽松记录读取）
type PlanOutput = { width?: number; height?: number; fps?: number }
type PlanAudio = { loudness_lufs?: number; bgm?: AnyRecord }
type PlanTransitions = { type?: string; duration_sec?: number }
type PlanSubtitles = { cues?: AnyRecord[] }
type PlanShape = {
  output: PlanOutput
  subtitles?: PlanSubtitles
  audio: PlanAudio
  transitions: PlanTransitions
  [key: string]: unknown
}

const draft = ref<VideoDraftPayload | null>(null)
const plan = ref<PlanShape>({ output: {}, audio: {}, transitions: {} })
const basePlan = ref<AnyRecord>({})
const loading = ref(false)
const saving = ref(false)
const rendering = ref(false)
const errorText = ref('')
const zoom = ref(3)
const showHistory = ref(false)
const askText = ref('')
const undoStack = ref<string[]>([])
const timelineRef = ref<HTMLElement | null>(null)
const selection = ref<{ kind: '' | 'clip' | 'cue' | 'overlay' | 'bgm' | 'output'; index: number }>({
  kind: '',
  index: -1,
})

const deepClone = <T,>(value: T): T => JSON.parse(JSON.stringify(value ?? null)) as T
const round1 = (value: number) => Math.round(value * 10) / 10

// ── 数据加载 ────────────────────────────────────────────────────────────────

// 渲染是**异步**的（提交即返回，算力在用户桌面端，通常 1–3 分钟）：提交后按固定
// 间隔轮询草稿状态，rendering → rendered/failed 即收敛。30 分钟上限兜底防泄漏。
const RENDER_POLL_INTERVAL_MS = 4000
const RENDER_POLL_MAX_MS = 30 * 60 * 1000
let renderPollTimer: ReturnType<typeof setTimeout> | null = null

const stopRenderPolling = () => {
  if (renderPollTimer) {
    clearTimeout(renderPollTimer)
    renderPollTimer = null
  }
}

const scheduleRenderPoll = (draftId: string, startedAt: number) => {
  stopRenderPolling()
  renderPollTimer = setTimeout(() => {
    void pollRenderStatus(draftId, startedAt)
  }, RENDER_POLL_INTERVAL_MS)
}

const pollRenderStatus = async (draftId: string, startedAt: number) => {
  if (Date.now() - startedAt > RENDER_POLL_MAX_MS) {
    // 超上限仍未收敛（极端情况）：停止轮询，保留 rendering 态让用户手动刷新/重试
    rendering.value = false
    stopRenderPolling()
    return
  }
  try {
    const fresh = await getVideoDraft(draftId)
    draft.value = fresh
    if (fresh.status === 'rendered') {
      rendering.value = false
      stopRenderPolling()
      Message.success(t('workbench.videoDraft.renderDone'))
      return
    }
    if (fresh.status === 'failed') {
      rendering.value = false
      stopRenderPolling()
      Message.error(String(fresh.last_error || t('workbench.videoDraft.renderFailed')))
      return
    }
  } catch {
    // 单次轮询失败（网络抖动）不中断，下一轮继续
  }
  scheduleRenderPoll(draftId, startedAt)
}

const load = async () => {
  const draftId = String(props.payload.id || '')
  if (!draftId) {
    errorText.value = t('workbench.videoDraft.missingId')
    return
  }
  loading.value = true
  errorText.value = ''
  try {
    const data = await getVideoDraft(draftId)
    // 会话归属校验：工作台只服务当前会话，旧草稿不能串到别的会话里展示
    const scopeConversationId = String(workbenchState.conversationId || '').trim()
    const draftConversationId = String(data.source_conversation_id || '').trim()
    if (
      scopeConversationId
      && draftConversationId
      && scopeConversationId !== draftConversationId
    ) {
      draft.value = null
      errorText.value = t('workbench.videoDraft.notInSession')
      return
    }
    draft.value = data
    plan.value = deepClone(data.plan || {}) as PlanShape
    basePlan.value = deepClone(data.plan || {}) as AnyRecord
    undoStack.value = []
    selection.value = { kind: '', index: -1 }
    void loadArtwork()
    // 打开时若草稿正在渲染（例如从对话里跳转过来）：恢复轮询进度
    if (data.status === 'rendering') {
      rendering.value = true
      scheduleRenderPoll(draftId, Date.now())
    }
  } catch (error) {
    errorText.value = getErrorMessage(error, t('workbench.videoDraft.loadFailed'))
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
  window.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointermove', onPointerMove)
  stopRenderPolling()
  // 释放封面/胶片/帧缓存 object URL（避免内存泄漏）
  Object.values(clipStripUrls.value).forEach((url) => URL.revokeObjectURL(url))
  Object.values(overlayPosterUrls.value).forEach((url) => URL.revokeObjectURL(url))
})

// ── 时间轴几何 ──────────────────────────────────────────────────────────────

const clips = computed<AnyRecord[]>(() => (plan.value.clips as AnyRecord[]) || [])
const cues = computed<AnyRecord[]>(
  () => ((plan.value.subtitles?.cues as AnyRecord[]) || []),
)
const overlays = computed<AnyRecord[]>(() => (plan.value.overlays as AnyRecord[]) || [])
const bgm = computed<AnyRecord | null>(() => plan.value.audio?.bgm || null)

// 时间几何（片段时长/偏移/总长）走共用单一权威——预览播放器用同一实现，
// 避免两处各写一份随时间换算漂移（详见 ui/src/views/shared/video-plan.ts）
const clipDuration = (clip: AnyRecord) => planClipDuration(clip as PlanClip)
const totalDuration = computed(() => planTotalDuration(clips.value as PlanClip[]))
const clipOffsets = computed(() => planClipOffsets(clips.value as PlanClip[]))
const pxPerSec = computed(() => 8 * zoom.value)
const trackWidth = computed(() => Math.max(320, totalDuration.value * pxPerSec.value))
const timePercent = (seconds: number) => {
  if (!totalDuration.value) return 0
  return Math.min(100, Math.max(0, (seconds / totalDuration.value) * 100))
}

// ── 素材封面（时间轴可视化的画面层）────────────────────────────────────
// 用户 2026-10-16：「时间轴完全看不懂、只有小钰看得懂怎么改」——纯色数据条升级
// 为**画面轨道**：每个片段拉素材封面帧（视频首帧 / 图片原图；走 poster 接口，
// 服务端磁盘缓存二次秒回），铺在时间轴块上。拉取失败**静默**（色块兜底，
// 不阻塞编辑）。
// 片段 → **多帧胶片条**（时间轴底图，剪映式）；贴纸 → 单帧原图
const clipStripUrls = ref<Record<number, string>>({})
const overlayPosterUrls = ref<Record<number, string>>({})

const fetchDocumentBlobUrl = async (path: string) => {
  const token = String(credentialStore.credential.access_token || '').trim()
  const response = await fetch(`/api${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  })
  if (!response.ok) throw new Error(`poster ${response.status}`)
  return URL.createObjectURL(await response.blob())
}

const loadArtwork = async () => {
  const tasks: Promise<void>[] = []
  // 片段：多帧胶片条（覆盖源区间 [in_sec, out_sec]——speed 不影响帧区间）
  clips.value.forEach((clip, index) => {
    const docId = String(clip.document_id || '').trim()
    if (!docId) return
    const start = Number(clip.in_sec || 0) + 0.1
    const out = clip.out_sec == null ? start + 8 : Number(clip.out_sec)
    const duration = Math.max(0.3, out - start)
    tasks.push(
      fetchDocumentBlobUrl(
        `/documents/${encodeURIComponent(docId)}/poster-strip?start=${start.toFixed(2)}&duration=${duration.toFixed(2)}`,
      )
        .then((url) => {
          clipStripUrls.value = { ...clipStripUrls.value, [index]: url }
        })
        .catch(() => {
          // 失败静默：色块兜底（编辑不受影响）
        }),
    )
  })
  // 贴纸/画中画：图片素材，原图即封面
  overlays.value.forEach((overlay, index) => {
    const docId = String(overlay.document_id || '').trim()
    if (!docId) return
    tasks.push(
      fetchDocumentBlobUrl(`/documents/${encodeURIComponent(docId)}/poster?at=0`)
        .then((url) => {
          overlayPosterUrls.value = { ...overlayPosterUrls.value, [index]: url }
        })
        .catch(() => {}),
    )
  })
  await Promise.allSettled(tasks)
}

const stripStyle = (index: number) => {
  const url = clipStripUrls.value[index]
  return url ? { backgroundImage: `url("${url}")` } : {}
}

const overlayStyle = (index: number) => {
  const url = overlayPosterUrls.value[index]
  return url ? { backgroundImage: `url("${url}")` } : {}
}

// ── 时间刻度尺 + 播放头（剪映式定位）───────────────────────────────────
const timelineStageRef = ref<HTMLElement | null>(null)
const TRACK_LABEL_WIDTH = 52 // 与样式 .vd-track-name 宽度同源
const TRACK_GAP = 6 // 与 .vd-track gap 同源
const CONTENT_OFFSET = TRACK_LABEL_WIDTH + TRACK_GAP

const playheadSec = ref<number | null>(null)

const rulerTicks = computed(() => {
  const duration = totalDuration.value
  if (!duration) return [] as { sec: number; left: number; label: string }[]
  const targetGap = 64 / pxPerSec.value
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60].find((candidate) => candidate >= targetGap) ?? 60
  const ticks: { sec: number; left: number; label: string }[] = []
  for (let sec = 0; sec <= duration + 0.0001; sec += step) {
    ticks.push({
      sec,
      left: sec * pxPerSec.value,
      label: `${fmt(sec, Number.isInteger(sec) ? 0 : 1)}s`,
    })
  }
  return ticks
})

const playheadLeft = computed(() =>
  playheadSec.value === null ? 0 : CONTENT_OFFSET + playheadSec.value * pxPerSec.value,
)

const seekFromClientX = (clientX: number) => {
  const stage = timelineStageRef.value
  if (!stage) return
  const rect = stage.getBoundingClientRect()
  const seconds = (clientX - rect.left - CONTENT_OFFSET) / pxPerSec.value
  playheadSec.value = Math.min(Math.max(0, seconds), totalDuration.value)
  if (!syncingFromPreview) {
    void previewRef.value?.seek(playheadSec.value)
  }
}

const beginPlayheadDrag = (event: PointerEvent) => {
  seekFromClientX(event.clientX)
  const onMove = (moveEvent: PointerEvent) => seekFromClientX(moveEvent.clientX)
  const onUp = () => {
    window.removeEventListener('pointermove', onMove)
    window.removeEventListener('pointerup', onUp)
  }
  window.addEventListener('pointermove', onMove)
  window.addEventListener('pointerup', onUp)
}

// ── 拖拽（pointer 事件；0.1s 网格吸附；越界实时夹紧，不产生非法中间态）───────

type DragKind = 'clip' | 'cue' | 'overlay' | 'bgm'
type DragMode = 'move' | 'left' | 'right'
const dragState = ref<null | {
  kind: DragKind
  mode: DragMode
  index: number
  startX: number
  origin: AnyRecord
}>(null)

const listOf = (kind: DragKind): AnyRecord[] => {
  if (kind === 'clip') return clips.value
  if (kind === 'cue') return cues.value
  if (kind === 'overlay') return overlays.value
  return bgm.value ? [bgm.value] : []
}

const pushUndo = () => {
  undoStack.value.push(JSON.stringify(plan.value))
  if (undoStack.value.length > 50) undoStack.value.shift()
}

const beginDrag = (event: PointerEvent, kind: DragKind, index: number, mode: DragMode) => {
  if (event.button !== 0) return
  const list = listOf(kind)
  const origin = list[index]
  if (!origin) return
  pushUndo()
  dragState.value = { kind, mode, index, startX: event.clientX, origin: deepClone(origin) }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', endDrag, { once: true })
  event.preventDefault()
  event.stopPropagation()
}

const onPointerMove = (event: PointerEvent) => {
  const drag = dragState.value
  if (!drag) return
  const rawDelta = (event.clientX - drag.startX) / pxPerSec.value
  const deltaSec = round1(rawDelta)
  if (drag.kind === 'clip') {
    if (drag.mode === 'move') reorderClipByPointer(event)
    else applyClipEdge(drag, deltaSec)
    return
  }
  const target = listOf(drag.kind)[drag.index]
  if (!target) return
  if (drag.kind === 'bgm') {
    target.in_sec = round1(Math.max(0, Number(drag.origin.in_sec || 0) + deltaSec))
    return
  }
  // cue / overlay
  const start = Number(drag.origin.start || 0)
  const end = Number(drag.origin.end || 0)
  if (drag.mode === 'move') {
    const span = Math.max(0.1, end - start)
    const nextStart = Math.max(0, round1(start + deltaSec))
    target.start = nextStart
    target.end = round1(nextStart + span)
  } else if (drag.mode === 'left') {
    target.start = round1(Math.min(Math.max(0, start + deltaSec), end - 0.1))
  } else {
    target.end = round1(Math.max(start + 0.1, end + deltaSec))
  }
}

const applyClipEdge = (
  drag: { mode: DragMode; origin: AnyRecord; index: number },
  deltaSec: number,
) => {
  const clip = clips.value[drag.index]
  if (!clip) return
  const speed = Number(drag.origin.speed || 1) || 1
  const originIn = Number(drag.origin.in_sec || 0)
  const originOut = drag.origin.out_sec == null ? originIn + 8 : Number(drag.origin.out_sec)
  if (drag.mode === 'left') {
    clip.in_sec = round1(Math.max(0, Math.min(originIn + deltaSec * speed, originOut - 0.2)))
  } else {
    clip.out_sec = round1(Math.max(originIn + 0.2, originOut + deltaSec * speed))
  }
}

const reorderClipByPointer = (event: PointerEvent) => {
  const drag = dragState.value
  const rect = timelineRef.value?.getBoundingClientRect()
  if (!drag || !rect || !clips.value.length) return
  const pointerSec = (event.clientX - rect.left) / pxPerSec.value
  let targetIndex = clips.value.length - 1
  let acc = 0
  for (let index = 0; index < clips.value.length; index += 1) {
    const duration = clipDuration(clips.value[index])
    if (pointerSec < acc + duration / 2) {
      targetIndex = index
      break
    }
    acc += duration
  }
  if (targetIndex !== drag.index) {
    const [item] = clips.value.splice(drag.index, 1)
    clips.value.splice(targetIndex, 0, item)
    drag.index = targetIndex
  }
}

const endDrag = () => {
  window.removeEventListener('pointermove', onPointerMove)
  dragState.value = null
}

// ── 撤销 ────────────────────────────────────────────────────────────────────

const undo = () => {
  const snapshot = undoStack.value.pop()
  if (!snapshot) return
  plan.value = JSON.parse(snapshot)
  selection.value = { kind: '', index: -1 }
}

const onKeydown = (event: KeyboardEvent) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
    event.preventDefault()
    undo()
  }
}

// ── 保存（与服务端基线对账 → 最小路径编辑集）────────────────────────────────

const buildEditsFromDiff = (base: AnyRecord, current: AnyRecord): VideoDraftEdit[] => {
  const edits: VideoDraftEdit[] = []
  const eq = (left: unknown, right: unknown) =>
    JSON.stringify(left ?? null) === JSON.stringify(right ?? null)

  const diffArray = (path: string, baseArr: unknown, curArr: unknown) => {
    const baseList = Array.isArray(baseArr) ? (baseArr as AnyRecord[]) : []
    const curList = Array.isArray(curArr) ? (curArr as AnyRecord[]) : []
    const identity = (item: AnyRecord) => String(item?.document_id ?? item?.text ?? '')
    const sameShape =
      baseList.length === curList.length &&
      baseList.every(
        (item, index) => identity(item) === identity(curList[index]) || eq(item, curList[index]),
      )
    if (!sameShape) {
      edits.push({ path, value: curList })
      return
    }
    curList.forEach((item, index) => {
      if (!eq(item, baseList[index])) edits.push({ path: `${path}[${index}]`, value: item })
    })
  }

  const diffObject = (path: string, baseObj: unknown, curObj: unknown) => {
    const baseSource = (baseObj && typeof baseObj === 'object' ? baseObj : {}) as AnyRecord
    const curSource = (curObj && typeof curObj === 'object' ? curObj : {}) as AnyRecord
    const keys = new Set([...Object.keys(baseSource), ...Object.keys(curSource)])
    keys.forEach((key) => {
      const before = baseSource[key]
      const after = curSource[key]
      if (eq(before, after)) return
      const childPath = path ? `${path}.${key}` : key
      if (path === 'audio' && key === 'bgm') {
        if (before == null || after == null) {
          edits.push({ path: 'audio.bgm', value: after ?? null })
        } else {
          diffObject('audio.bgm', before, after)
        }
        return
      }
      if (after && typeof after === 'object' && !Array.isArray(after)) {
        diffObject(childPath, before, after)
        return
      }
      edits.push({ path: childPath, value: after ?? null })
    })
  }

  diffArray('clips', base.clips, current.clips)
  diffArray(
    'subtitles.cues',
    (base.subtitles as PlanSubtitles | undefined)?.cues,
    (current.subtitles as PlanSubtitles | undefined)?.cues,
  )
  diffArray('overlays', base.overlays, current.overlays)
  diffObject('transitions', base.transitions, current.transitions)
  diffObject('audio', base.audio, current.audio)
  diffObject('output', base.output, current.output)
  return edits
}

const hasPendingChanges = computed(
  () => buildEditsFromDiff(basePlan.value, plan.value).length > 0,
)

const save = async () => {
  if (!draft.value || saving.value) return
  const edits = buildEditsFromDiff(basePlan.value, plan.value)
  if (!edits.length) {
    Message.info(t('workbench.videoDraft.noChanges'))
    return
  }
  saving.value = true
  try {
    const result = await patchVideoDraft(draft.value.draft_id, edits)
    draft.value = { ...draft.value, ...result.draft }
    plan.value = deepClone(result.draft.plan || {}) as PlanShape
    basePlan.value = deepClone(result.draft.plan || {}) as AnyRecord
    undoStack.value = []
    Message.success(t('workbench.videoDraft.saved', { version: result.draft.version }))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.videoDraft.saveFailed')))
  } finally {
    saving.value = false
  }
}

// ── 渲染 / 回滚 / 让小钰改 ──────────────────────────────────────────────────

// ── 脚本（分镜表）──────────────────────────────────────────────────────────
// 脚本态草稿（script.only=true、clips 为空）先展示分镜；素材补齐后一键物化成 clips。
// 数据源就是 plan.script（后端 normalize_script 归一后的形状），前端不做二次推断。
type ScriptShot = {
  index?: number
  duration_sec?: number
  visual?: string
  subtitle?: string
  material?: { status?: string; document_id?: string; note?: string }
}
type ScriptShape = {
  only?: boolean
  hook?: string
  cta?: string
  shots?: ScriptShot[]
  planned_duration_sec?: number
  missing_count?: number
}
const script = computed<ScriptShape | null>(() => {
  const raw = plan.value.script
  return raw && typeof raw === 'object' ? (raw as ScriptShape) : null
})
const scriptShots = computed<ScriptShot[]>(() =>
  Array.isArray(script.value?.shots) ? (script.value!.shots as ScriptShot[]) : [],
)
const scriptPlanned = computed(() => {
  const explicit = Number(script.value?.planned_duration_sec || 0)
  if (explicit > 0) return Math.round(explicit * 10) / 10
  const sum = scriptShots.value.reduce((acc, s) => acc + Number(s.duration_sec || 0), 0)
  return Math.round(sum * 10) / 10
})
const scriptMissing = computed(() => {
  const explicit = script.value?.missing_count
  if (typeof explicit === 'number') return explicit
  return scriptShots.value.filter((s) =>
    ['needs_generate', 'missing'].includes(String(s.material?.status || '')),
  ).length
})
// 有可用素材（ready/needs_edit 且有 document_id）才允许物化
const scriptReadyCount = computed(
  () =>
    scriptShots.value.filter(
      (s) =>
        ['ready', 'needs_edit'].includes(String(s.material?.status || '')) &&
        String(s.material?.document_id || '').trim(),
    ).length,
)
const materializing = ref(false)
const materializeFromScript = async () => {
  if (!draft.value || materializing.value) return
  materializing.value = true
  try {
    const result = await patchVideoDraft(draft.value.draft_id, [
      { op: 'materialize' } as unknown as VideoDraftEdit,
    ])
    draft.value = { ...draft.value, ...result.draft }
    plan.value = deepClone(result.draft.plan || {}) as PlanShape
    basePlan.value = deepClone(result.draft.plan || {}) as AnyRecord
    undoStack.value = []
    const built = ((result.draft.plan?.clips as unknown[]) || []).length
    Message.success(t('workbench.videoDraft.scriptMaterialized', { count: built }))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.videoDraft.scriptMaterializeFailed')))
  } finally {
    materializing.value = false
  }
}
const scriptMaterialLabel = (status?: string) => {
  switch (String(status || '')) {
    case 'ready':
      return t('workbench.videoDraft.scriptMaterialReady')
    case 'needs_edit':
      return t('workbench.videoDraft.scriptMaterialNeedsEdit')
    case 'needs_generate':
      return t('workbench.videoDraft.scriptMaterialNeedsGenerate')
    default:
      return t('workbench.videoDraft.scriptMaterialMissing')
  }
}
const scriptMaterialTagVariant = (status?: string) => {
  switch (String(status || '')) {
    case 'ready':
      return 'success' as const
    case 'needs_edit':
      return 'warning' as const
    case 'needs_generate':
      return 'info' as const
    default:
      return 'neutral' as const
  }
}

const render = async () => {
  if (!draft.value || rendering.value) return
  if (hasPendingChanges.value) {
    Message.warning(t('workbench.videoDraft.saveBeforeRender'))
    return
  }
  rendering.value = true
  try {
    const result = await renderVideoDraft(draft.value.draft_id)
    // 提交成功：服务端已置 rendering 并派发渲染任务（异步）
    draft.value = { ...draft.value, ...result.draft }
    Message.info(t('workbench.videoDraft.renderQueued'))
    scheduleRenderPoll(draft.value.draft_id, Date.now())
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.videoDraft.renderFailed')))
    rendering.value = false
  }
}

const rollback = async (version: number) => {
  if (!draft.value) return
  try {
    const updated = await rollbackVideoDraft(draft.value.draft_id, version)
    draft.value = { ...draft.value, ...updated }
    plan.value = deepClone(updated.plan || {}) as PlanShape
    basePlan.value = deepClone(updated.plan || {}) as AnyRecord
    showHistory.value = false
    Message.success(t('workbench.videoDraft.rolledBack', { version }))
  } catch (error) {
    Message.error(getErrorMessage(error, t('workbench.videoDraft.rollbackFailed')))
  }
}

const askAgent = () => {
  const text = askText.value.trim()
  if (!text) return
  emit('compose', t('workbench.videoDraft.askTemplate', { instruction: text }))
  askText.value = ''
}

// ── 选择与参数面板 ──────────────────────────────────────────────────────────

// ── 预览播放器（连续播放）：与播放头双向联动 ─────────────────────────
const previewRef = ref<InstanceType<typeof TimelinePreview> | null>(null)
const previewPlaying = ref(false)
// 播放器驱动播放头时置位，避免"更新播放头 → 再 seek 播放器"的回环
let syncingFromPreview = false

const onPreviewTime = (seconds: number) => {
  syncingFromPreview = true
  playheadSec.value = seconds
  Promise.resolve().then(() => {
    syncingFromPreview = false
  })
}

const onTogglePlay = () => {
  previewRef.value?.toggle()
}

const select = (kind: typeof selection.value.kind, index: number) => {
  selection.value = { kind, index }
  // 点选片段：播放头跳到该片段起点 + 播放器定位显示该片段画面（剪映式交互）
  if (kind === 'clip' && index >= 0) {
    const target = clipOffsets.value[index] ?? 0
    playheadSec.value = target
    void previewRef.value?.seek(target)
  }
}

const selectedClip = computed(() =>
  selection.value.kind === 'clip' ? clips.value[selection.value.index] : null,
)
const selectedCue = computed(() =>
  selection.value.kind === 'cue' ? cues.value[selection.value.index] : null,
)
const selectedOverlay = computed(() =>
  selection.value.kind === 'overlay' ? overlays.value[selection.value.index] : null,
)

const gradeOptions = [
  'none',
  'warm_soft',
  'clean_cool',
  'vivid',
  'cinematic',
  'mono',
  'fresh',
  'film',
]

// ── 变速曲线（子弹时间预设；写入 clip.speed_curve——与后端渲染同 schema）──
// 点位式曲线编辑对非技术用户过重：预设 + 三个参数（中心/时长/倍率）生成 6 个点位
// （两端匀速 → 快速进入慢区 → 慢区 → 恢复匀速）。
const bulletAt = ref(2.0) // 慢放中心（素材区间内，秒）
const bulletDur = ref(1.2) // 慢放窗口时长（秒）
const bulletFactor = ref(0.4) // 慢放倍率

const curvePresetOf = (clip: AnyRecord) =>
  Array.isArray(clip.speed_curve) && clip.speed_curve.length >= 2 ? 'bullet' : 'none'

const applyCurvePreset = (preset: string) => {
  const clip = selectedClip.value as AnyRecord | null
  if (!clip) return
  pushUndo()
  if (preset === 'none') {
    delete clip.speed_curve
    return
  }
  const span = Math.max(0.4, Number(clip.out_sec || 0) - Number(clip.in_sec || 0))
  const center = Math.min(Math.max(0.1, Number(bulletAt.value) || 0), span - 0.1)
  const half = Math.max(0.1, (Number(bulletDur.value) || 0) / 2)
  const p1 = Math.min(Math.max(0, (center - half) / span), 1)
  const p2 = Math.min(Math.max(p1 + 0.02, (center + half) / span), 1)
  const factor = Math.min(1, Math.max(0.25, Number(bulletFactor.value) || 0.4))
  const ramp = Math.max(0.02, (p2 - p1) * 0.2)
  clip.speed_curve = [
    { pos: 0, speed: 1 },
    { pos: Math.max(0, p1 - ramp), speed: 1 },
    { pos: Math.min(p1 + ramp, (p1 + p2) / 2), speed: factor },
    { pos: Math.max(p2 - ramp, (p1 + p2) / 2), speed: factor },
    { pos: Math.min(1, p2 + ramp), speed: 1 },
    { pos: 1, speed: 1 },
  ]
}

const setInterpolate = (enabled: boolean) => {
  const clip = selectedClip.value as AnyRecord | null
  if (!clip) return
  clip.interpolate = enabled ? 'optical_flow' : 'none'
}

// 转场枚举（与后端 _TRANSITION_TYPES 同源——预览对 fade 系/slide 系有近似）
const transitionOptions = [
  'fade',
  'dissolve',
  'fadeblack',
  'fadewhite',
  'slideleft',
  'slideright',
  'slideup',
  'slidedown',
  'circleopen',
  'circleclose',
  'radial',
  'smoothleft',
  'smoothright',
  'pixelize',
  'wipeleft',
  'wiperight',
  'none',
]
const anchorOptions = ['top_left', 'top_right', 'bottom_left', 'bottom_right', 'center']

const statusLabel = computed(() => {
  const status = String(draft.value?.status || '')
  const map: Record<string, string> = {
    draft: t('workbench.videoDraft.statusDraft'),
    rendering: t('workbench.videoDraft.statusRendering'),
    rendered: t('workbench.videoDraft.statusRendered'),
    failed: t('workbench.videoDraft.statusFailed'),
  }
  return map[status] || status
})

const fmt = (value: unknown, digits = 1) => {
  const number = Number(value)
  return Number.isFinite(number) ? number.toFixed(digits) : '—'
}
</script>

<template>
  <div class="vd-panel">
    <p v-if="loading" class="vd-hint">{{ t('workbench.videoDraft.loading') }}</p>
    <p v-else-if="errorText" class="vd-hint vd-hint-error">{{ errorText }}</p>

    <template v-else-if="draft">
      <!-- 顶部：版本 / 状态 / 操作；摘要独立一行（不再与版本挤在同一行） -->
      <div class="vd-toolbar">
        <div class="vd-toolbar-head">
          <span class="vd-version">v{{ draft.version }}</span>
          <span class="vd-status" :data-status="draft.status">{{ statusLabel }}</span>
        </div>
        <div class="vd-toolbar-actions">
          <button
            v-if="hasPendingChanges"
            type="button"
            class="vd-btn vd-btn-primary"
            :disabled="saving"
            @click="save"
          >
            {{ saving ? t('workbench.videoDraft.saving') : t('workbench.videoDraft.save') }}
          </button>
          <button
            type="button"
            class="vd-btn"
            :disabled="!undoStack.length"
            :title="t('workbench.videoDraft.undoHint')"
            @click="undo"
          >
            {{ t('workbench.videoDraft.undo') }}
          </button>
          <button type="button" class="vd-btn" @click="showHistory = !showHistory">
            {{ t('workbench.videoDraft.history') }}
          </button>
          <button
            type="button"
            class="vd-btn vd-btn-primary"
            :disabled="rendering || draft.status === 'rendering'"
            @click="render"
          >
            {{ rendering || draft.status === 'rendering'
              ? t('workbench.videoDraft.rendering')
              : t('workbench.videoDraft.render') }}
          </button>
        </div>
      </div>
      <PlainTextBlock
        v-if="draft.summary"
        class="vd-summary"
        :title="draft.summary"
        :content="draft.summary"
        :line-clamp="2"
      />
      <p v-if="draft.last_error" class="vd-hint vd-hint-error">{{ draft.last_error }}</p>

      <!-- 分镜脚本：脚本态草稿先看这一块（时间轴会因 clips 为空而不显示） -->
      <section v-if="scriptShots.length" class="vd-script">
        <header class="vd-script-head">
          <span class="vd-script-title">{{ t('workbench.videoDraft.scriptTitle') }}</span>
          <span class="vd-script-meta">
            {{ t('workbench.videoDraft.scriptMeta', { shots: scriptShots.length, seconds: scriptPlanned }) }}
          </span>
          <AppTag
            v-if="scriptMissing > 0"
            variant="warning"
            size="small"
          >
            {{ t('workbench.videoDraft.scriptMissing', { count: scriptMissing }) }}
          </AppTag>
          <AppTag v-else variant="success" size="small">
            {{ t('workbench.videoDraft.scriptAllReady') }}
          </AppTag>
          <span class="vd-script-spacer" />
          <button
            v-if="!clips.length && scriptReadyCount > 0"
            type="button"
            class="vd-btn vd-btn-primary"
            :disabled="materializing"
            :title="t('workbench.videoDraft.scriptMaterializeHint')"
            @click="materializeFromScript"
          >
            {{ t('workbench.videoDraft.scriptMaterialize') }}
          </button>
        </header>
        <ol class="vd-script-shots">
          <li
            v-for="(shot, index) in scriptShots"
            :key="index"
            class="vd-script-shot"
            :data-status="shot.material?.status || 'missing'"
          >
            <span class="vd-script-no">{{ Number(shot.index || index + 1) }}</span>
            <span class="vd-script-dur">{{ Number(shot.duration_sec || 0) }}s</span>
            <span class="vd-script-visual">{{ shot.visual }}</span>
            <span v-if="shot.subtitle" class="vd-script-sub">{{ shot.subtitle }}</span>
            <AppTag :variant="scriptMaterialTagVariant(shot.material?.status)" size="small">
              {{ scriptMaterialLabel(shot.material?.status) }}
            </AppTag>
          </li>
        </ol>
      </section>

      <!-- 时间轴 -->
      <!-- 监视器：连续播放预览（canvas 实时合成）+ 控制列 -->
      <div v-if="totalDuration > 0" class="vd-monitor">
        <div class="vd-monitor-stage">
          <TimelinePreview
            ref="previewRef"
            :plan="plan"
            @time="onPreviewTime"
            @playing="(value) => (previewPlaying = value)"
          />
        </div>
        <div class="vd-monitor-side">
          <span class="vd-monitor-time">{{ fmt(playheadSec ?? 0) }}s</span>
          <button
            type="button"
            class="vd-btn vd-btn-primary vd-monitor-play"
            @click="onTogglePlay"
          >
            {{ previewPlaying ? t('workbench.videoDraft.pause') : t('workbench.videoDraft.play') }}
          </button>
          <span class="vd-monitor-hint">{{ t('workbench.videoDraft.monitorHint') }}</span>
        </div>
      </div>
      <div class="vd-timeline-head">
        <span class="vd-track-label">{{ t('workbench.videoDraft.timeline') }}</span>
        <span class="vd-duration">{{ t('workbench.videoDraft.approxSeconds', { seconds: fmt(totalDuration) }) }}</span>
        <label class="vd-zoom">
          <span>{{ t('workbench.videoDraft.zoom') }}</span>
          <input v-model.number="zoom" type="range" min="1" max="8" step="0.5" />
        </label>
      </div>
      <div ref="timelineStageRef" class="vd-stage">
        <!-- 时间刻度尺：点击/拖动定位播放头（不干扰块拖拽） -->
        <div class="vd-ruler" @pointerdown.prevent="beginPlayheadDrag">
          <span class="vd-ruler-pad" />
          <div class="vd-ruler-body" :style="{ width: trackWidth + 'px' }">
            <span
              v-for="tick in rulerTicks"
              :key="tick.sec"
              class="vd-tick"
              :style="{ left: tick.left + 'px' }"
            >
              {{ tick.label }}
            </span>
          </div>
        </div>
      <div ref="timelineRef" class="vd-timeline">
        <div class="vd-track">
          <span class="vd-track-name">{{ t('workbench.videoDraft.trackClips') }}</span>
          <div class="vd-track-body" :style="{ width: trackWidth + 'px' }">
            <div
              v-for="(clip, index) in clips"
              :key="`clip-${index}`"
              class="vd-block vd-block-clip"
              :class="{
                selected: selection.kind === 'clip' && selection.index === index,
                'has-poster': !!clipStripUrls[index],
              }"
              :style="{
                left: clipOffsets[index] * pxPerSec + 'px',
                width: Math.max(36, clipDuration(clip) * pxPerSec) + 'px',
                ...stripStyle(index),
              }"
              @pointerdown="beginDrag($event, 'clip', index, 'move')"
              @click="select('clip', index)"
            >
              <span class="vd-block-title">#{{ index + 1 }}</span>
              <span class="vd-block-tag">
                {{ fmt(clipDuration(clip)) }}s<template v-if="Number(clip.speed ?? 1) !== 1">
                  ×{{ clip.speed }}</template>
              </span>
              <span
                class="vd-handle vd-handle-left"
                @pointerdown.stop="beginDrag($event, 'clip', index, 'left')"
              />
              <span
                class="vd-handle vd-handle-right"
                @pointerdown.stop="beginDrag($event, 'clip', index, 'right')"
              />
            </div>
          </div>
        </div>

        <div class="vd-track">
          <span class="vd-track-name">{{ t('workbench.videoDraft.trackSubtitles') }}</span>
          <div class="vd-track-body" :style="{ width: trackWidth + 'px' }">
            <div
              v-for="(cue, index) in cues"
              :key="`cue-${index}`"
              class="vd-block vd-block-cue"
              :class="{
                selected: selection.kind === 'cue' && selection.index === index,
                title: String(cue.role || '') === 'title',
              }"
              :style="{
                left: timePercent(Number(cue.start || 0)) + '%',
                width: 'max(16px, ' + (Number(cue.end || 0) - Number(cue.start || 0)) * pxPerSec + 'px)',
              }"
              @pointerdown="beginDrag($event, 'cue', index, 'move')"
              @click="select('cue', index)"
            >
              <span class="vd-block-title">{{ String(cue.text || '') }}</span>
              <span class="vd-handle vd-handle-left" @pointerdown.stop="beginDrag($event, 'cue', index, 'left')" />
              <span class="vd-handle vd-handle-right" @pointerdown.stop="beginDrag($event, 'cue', index, 'right')" />
            </div>
          </div>
        </div>

        <div class="vd-track">
          <span class="vd-track-name">{{ t('workbench.videoDraft.trackOverlays') }}</span>
          <div class="vd-track-body" :style="{ width: trackWidth + 'px' }">
            <div
              v-for="(overlay, index) in overlays"
              :key="`overlay-${index}`"
              class="vd-block vd-block-overlay"
              :class="{
                selected: selection.kind === 'overlay' && selection.index === index,
                'has-poster': !!overlayPosterUrls[index],
              }"
              :style="{
                left: timePercent(Number(overlay.start || 0)) + '%',
                width: 'max(36px, ' + (Number(overlay.end || 0) - Number(overlay.start || 0)) * pxPerSec + 'px)',
                ...overlayStyle(index),
              }"
              @pointerdown="beginDrag($event, 'overlay', index, 'move')"
              @click="select('overlay', index)"
            >
              <span class="vd-block-title">PiP #{{ index + 1 }}</span>
              <span class="vd-block-tag">
                {{ fmt(Number(overlay.end || 0) - Number(overlay.start || 0)) }}s
              </span>
              <span class="vd-handle vd-handle-left" @pointerdown.stop="beginDrag($event, 'overlay', index, 'left')" />
              <span class="vd-handle vd-handle-right" @pointerdown.stop="beginDrag($event, 'overlay', index, 'right')" />
            </div>
          </div>
        </div>

        <div class="vd-track">
          <span class="vd-track-name">{{ t('workbench.videoDraft.trackBgm') }}</span>
          <div class="vd-track-body" :style="{ width: trackWidth + 'px' }">
            <div
              v-if="bgm"
              class="vd-block vd-block-bgm"
              :class="{ selected: selection.kind === 'bgm' }"
              style="left: 0; right: 0"
              @pointerdown="beginDrag($event, 'bgm', 0, 'move')"
              @click="select('bgm', 0)"
            >
              <span class="vd-block-title">BGM {{ bgm.gain_db ?? -18 }}dB</span>
            </div>
            <span v-else class="vd-track-empty">{{ t('workbench.videoDraft.noBgm') }}</span>
          </div>
        </div>
      </div>
        <!-- 播放头（跨轨道竖线 + 时间气泡） -->
        <div
          v-if="playheadSec !== null"
          class="vd-playhead"
          :style="{ left: playheadLeft + 'px' }"
        >
          <span class="vd-playhead-label">{{ fmt(playheadSec) }}s</span>
        </div>
      </div>
      <p class="vd-tip">{{ t('workbench.videoDraft.dragHint') }}</p>

      <!-- 参数面板 -->
      <div class="vd-inspector">
        <p v-if="!selection.kind" class="vd-hint">{{ t('workbench.videoDraft.selectHint') }}</p>

        <template v-else-if="selectedClip">
          <h4 class="vd-inspector-title">{{ t('workbench.videoDraft.clipTitle', { index: selection.index + 1 }) }}</h4>
          <div class="vd-grid">
            <label>in_sec<input v-model.number="selectedClip.in_sec" type="number" step="0.1" min="0" /></label>
            <label>out_sec<input v-model.number="selectedClip.out_sec" type="number" step="0.1" min="0" /></label>
            <label>speed<input v-model.number="selectedClip.speed" type="number" step="0.05" min="0.5" max="2" /></label>
            <label>grade
              <select v-model="selectedClip.grade">
                <option v-for="option in gradeOptions" :key="option" :value="option">{{ option }}</option>
              </select>
            </label>
            <label class="vd-wide">{{ t('workbench.videoDraft.curvePreset') }}
              <select
                :value="curvePresetOf(selectedClip)"
                @change="applyCurvePreset(String(($event.target as HTMLSelectElement).value))"
              >
                <option value="none">{{ t('workbench.videoDraft.curveNone') }}</option>
                <option value="bullet">{{ t('workbench.videoDraft.curveBullet') }}</option>
              </select>
            </label>
            <template v-if="curvePresetOf(selectedClip) === 'bullet'">
              <label>{{ t('workbench.videoDraft.bulletCenter') }}<input v-model.number="bulletAt" type="number" step="0.2" min="0" /></label>
              <label>{{ t('workbench.videoDraft.bulletDuration') }}<input v-model.number="bulletDur" type="number" step="0.2" min="0.2" /></label>
              <label>{{ t('workbench.videoDraft.bulletFactor') }}<input v-model.number="bulletFactor" type="number" step="0.05" min="0.25" max="1" /></label>
            </template>
            <label class="vd-check vd-wide" :title="t('workbench.videoDraft.opticalFlowHint')">
              <input
                type="checkbox"
                :checked="selectedClip.interpolate === 'optical_flow'"
                @change="setInterpolate(($event.target as HTMLInputElement).checked)"
              />{{ t('workbench.videoDraft.opticalFlow') }}
            </label>
            <label class="vd-check"><input v-model="selectedClip.stabilize" type="checkbox" />{{ t('workbench.videoDraft.stabilize') }}</label>
            <label class="vd-check"><input v-model="selectedClip.denoise" type="checkbox" />{{ t('workbench.videoDraft.denoise') }}</label>
          </div>
          <button type="button" class="vd-btn vd-btn-danger" @click="clips.splice(selection.index, 1); select('', -1)">
            {{ t('workbench.videoDraft.removeClip') }}
          </button>
        </template>

        <template v-else-if="selectedCue">
          <h4 class="vd-inspector-title">{{ t('workbench.videoDraft.cueTitle', { index: selection.index + 1 }) }}</h4>
          <div class="vd-grid">
            <label class="vd-wide">text<input v-model="selectedCue.text" type="text" /></label>
            <label>start<input v-model.number="selectedCue.start" type="number" step="0.1" min="0" /></label>
            <label>end<input v-model.number="selectedCue.end" type="number" step="0.1" min="0" /></label>
            <label>role
              <select v-model="selectedCue.role">
                <option value="default">default</option>
                <option value="title">title</option>
              </select>
            </label>
          </div>
          <button type="button" class="vd-btn vd-btn-danger" @click="cues.splice(selection.index, 1); select('', -1)">
            {{ t('workbench.videoDraft.removeCue') }}
          </button>
        </template>

        <template v-else-if="selectedOverlay">
          <h4 class="vd-inspector-title">{{ t('workbench.videoDraft.overlayTitle', { index: selection.index + 1 }) }}</h4>
          <div class="vd-grid">
            <label>start<input v-model.number="selectedOverlay.start" type="number" step="0.1" min="0" /></label>
            <label>end<input v-model.number="selectedOverlay.end" type="number" step="0.1" min="0" /></label>
            <label>width<input v-model.number="selectedOverlay.width" type="number" step="10" min="60" /></label>
            <label>margin<input v-model.number="selectedOverlay.margin" type="number" step="5" min="0" /></label>
            <label>opacity<input v-model.number="selectedOverlay.opacity" type="number" step="0.05" min="0.05" max="1" /></label>
            <label>anchor
              <select v-model="selectedOverlay.anchor">
                <option v-for="option in anchorOptions" :key="option" :value="option">{{ option }}</option>
              </select>
            </label>
          </div>
          <button type="button" class="vd-btn vd-btn-danger" @click="overlays.splice(selection.index, 1); select('', -1)">
            {{ t('workbench.videoDraft.removeOverlay') }}
          </button>
        </template>

        <template v-else-if="selection.kind === 'bgm' && bgm">
          <h4 class="vd-inspector-title">{{ t('workbench.videoDraft.bgmTitle') }}</h4>
          <div class="vd-grid">
            <label>gain_db<input v-model.number="bgm.gain_db" type="number" step="1" min="-40" max="0" /></label>
            <label>fade_out_sec<input v-model.number="bgm.fade_out_sec" type="number" step="0.5" min="0" /></label>
            <label>in_sec<input v-model.number="bgm.in_sec" type="number" step="0.5" min="0" /></label>
            <label class="vd-check"><input v-model="bgm.duck" type="checkbox" />{{ t('workbench.videoDraft.duck') }}</label>
            <label class="vd-check"><input v-model="bgm.loop" type="checkbox" />{{ t('workbench.videoDraft.loop') }}</label>
          </div>
        </template>

        <template v-else-if="selection.kind === 'output'">
          <h4 class="vd-inspector-title">{{ t('workbench.videoDraft.outputTitle') }}</h4>
          <div class="vd-grid">
            <label>width<input v-model.number="plan.output.width" type="number" step="1" min="320" max="4096" /></label>
            <label>height<input v-model.number="plan.output.height" type="number" step="1" min="320" max="4096" /></label>
            <label>fps<input v-model.number="plan.output.fps" type="number" step="1" min="24" max="60" /></label>
            <label>loudness_lufs<input v-model.number="plan.audio.loudness_lufs" type="number" step="0.5" min="-24" max="-8" /></label>
            <label>{{ t('workbench.videoDraft.transition') }}
              <select v-model="plan.transitions.type">
                <option v-for="option in transitionOptions" :key="option" :value="option">
                  {{ option }}
                </option>
              </select>
            </label>
            <label>{{ t('workbench.videoDraft.transitionDuration') }}<input v-model.number="plan.transitions.duration_sec" type="number" step="0.1" min="0.1" max="1" /></label>
          </div>
        </template>
      </div>

      <button type="button" class="vd-output-link" @click="select('output', -1)">
        {{ t('workbench.videoDraft.outputLink') }}
      </button>

      <!-- 让小钰改 -->
      <div class="vd-ask">
        <input
          v-model="askText"
          type="text"
          :placeholder="t('workbench.videoDraft.askPlaceholder')"
          @keydown.enter.prevent="askAgent"
        />
        <button type="button" class="vd-btn vd-btn-primary" :disabled="!askText.trim()" @click="askAgent">
          {{ t('workbench.videoDraft.ask') }}
        </button>
      </div>

      <!-- 版本历史（抽屉式浮层） -->
      <div v-if="showHistory" class="vd-history">
        <div class="vd-history-head">
          <span>{{ t('workbench.videoDraft.historyTitle') }}</span>
          <button type="button" class="vd-btn" @click="showHistory = false">{{ t('workbench.close') }}</button>
        </div>
        <ul>
          <li v-for="revision in draft.revisions || []" :key="revision.version">
            <span class="vd-history-version">v{{ revision.version }}</span>
            <span class="vd-history-summary" :title="revision.change_summary">{{ revision.change_summary }}</span>
            <span class="vd-history-by">{{ revision.edited_by }}</span>
            <button
              v-if="revision.version !== draft.version"
              type="button"
              class="vd-btn"
              @click="rollback(revision.version)"
            >
              {{ t('workbench.videoDraft.rollback') }}
            </button>
          </li>
        </ul>
      </div>
    </template>
  </div>
</template>

<style scoped>
/* ──────────────────────────────────────────────────────────────────────────
   ZCode 风视觉规范（2026-10-19 重做）：中性表面 + 细分隔线 + 小圆角 + 紧凑
   排版；主题色（--aicss-accent）只用于强调（选中/主按钮/播放头/进度点）。
   类名与旧版一一对应（模板未改），整块重写而非追加覆盖（避免样式补丁堆）。
   ────────────────────────────────────────────────────────────────────────── */
.vd-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  font-size: 12.5px;
  color: var(--aicss-text, #111827);
}
.vd-hint { color: var(--aicss-text-2, #6b7280); padding: 10px 2px; font-size: 12.5px; }
.vd-hint-error { color: var(--aicss-danger, #dc2626); }

/* ── 工具条：版本徽标 / 状态点 / 摘要 / 操作 ── */
.vd-toolbar { display: flex; flex-direction: column; gap: 8px; }
.vd-toolbar-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.vd-version {
  font-size: 11.5px;
  font-weight: 600;
  font-family: var(--aicss-font-mono, ui-monospace);
  color: var(--aicss-text-2, #6b7280);
  background: rgba(15, 23, 42, 0.05);
  padding: 1px 6px;
  border-radius: 4px;
}
.vd-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  color: var(--aicss-text-2, #6b7280);
}
.vd-status::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.8;
}
.vd-status[data-status='rendered'] { color: #16a34a; }
.vd-status[data-status='failed'] { color: #dc2626; }
.vd-status[data-status='rendering'] { color: var(--aicss-accent, #2d6bff); }
.vd-summary {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-text-2, #6b7280);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 分镜脚本（脚本态草稿先看这一块） */
.vd-script {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--aicss-surface-2, #f8f9fb);
}
.vd-script-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.vd-script-title { font-size: 12.5px; font-weight: 600; color: var(--aicss-text-1, #111827); }
.vd-script-meta { font-size: 12px; color: var(--aicss-text-2, #6b7280); }
.vd-script-spacer { flex: 1 1 auto; }
.vd-script-shots {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.vd-script-shot {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-text-2, #6b7280);
}
.vd-script-no {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  background: var(--aicss-surface-3, #eef0f4);
  color: var(--aicss-text-2, #6b7280);
}
.vd-script-dur { flex: none; font-variant-numeric: tabular-nums; }
.vd-script-visual {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--aicss-text-1, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.vd-script-sub {
  flex: none;
  max-width: 40%;
  color: var(--aicss-text-3, #9ca3af);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.vd-toolbar-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.vd-btn {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  background: #fff;
  color: var(--aicss-text, #111827);
  cursor: pointer;
  font-size: 12px;
  line-height: 1.4;
  transition:
    background 0.15s ease,
    border-color 0.15s ease;
}
.vd-btn:hover:not(:disabled) {
  background: rgba(15, 23, 42, 0.04);
  border-color: rgba(15, 23, 42, 0.16);
}
.vd-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.vd-btn-primary {
  background: var(--aicss-accent, #2d6bff);
  border-color: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.vd-btn-primary:hover:not(:disabled) {
  background: var(--aicss-accent, #2d6bff);
  border-color: var(--aicss-accent, #2d6bff);
  filter: brightness(1.06);
}
.vd-btn-danger { color: #dc2626; border-color: rgba(220, 38, 38, 0.3); background: transparent; }

/* ── 时间轴头 + 刻度尺 + 播放头 ── */
.vd-timeline-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--aicss-text-2, #6b7280);
}
.vd-duration { font-family: var(--aicss-font-mono, ui-monospace); }
.vd-zoom { margin-left: auto; display: flex; align-items: center; gap: 6px; }
.vd-zoom input { width: 84px; }
.vd-stage { position: relative; }
.vd-ruler {
  display: flex;
  align-items: flex-end;
  gap: 6px;
  height: 16px;
  cursor: pointer;
  user-select: none;
  touch-action: none;
}
.vd-ruler-pad { width: 48px; flex: none; }
.vd-ruler-body { position: relative; height: 100%; flex: none; }
.vd-tick {
  position: absolute;
  bottom: 1px;
  transform: translateX(-50%);
  font-size: 10px;
  line-height: 1;
  color: var(--aicss-text-3, #9ca3af);
  white-space: nowrap;
}
.vd-playhead {
  position: absolute;
  top: 16px;
  bottom: 0;
  width: 1px;
  margin-left: -0.5px;
  background: var(--aicss-accent, #2d6bff);
  z-index: 3;
  pointer-events: none;
}
.vd-playhead::before {
  content: '';
  position: absolute;
  top: -1px;
  left: -3px;
  border: 4px solid transparent;
  border-top-color: var(--aicss-accent, #2d6bff);
}
.vd-playhead-label {
  position: absolute;
  top: -16px;
  left: 50%;
  transform: translateX(-50%);
  font-size: 10px;
  line-height: 1.5;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
  white-space: nowrap;
}

/* ── 轨道 ── */
.vd-timeline {
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-x: auto;
  padding: 6px;
  border: 1px solid rgba(15, 23, 42, 0.07);
  border-radius: 8px;
  background: #fcfcfd;
}
.vd-track { display: flex; align-items: stretch; gap: 6px; }
.vd-track-name {
  width: 48px;
  flex: none;
  font-size: 11px;
  color: var(--aicss-text-3, #9ca3af);
  padding-top: 4px;
}
.vd-track-body { position: relative; min-height: 36px; flex: none; }
.vd-track-empty { color: var(--aicss-text-3, #9ca3af); font-size: 11px; line-height: 36px; }
.vd-track-label { font-size: 11.5px; color: var(--aicss-text-2, #6b7280); }
.vd-block {
  position: absolute;
  top: 0;
  height: 36px;
  border-radius: 5px;
  display: flex;
  align-items: center;
  padding: 0 4px;
  overflow: hidden;
  cursor: grab;
  user-select: none;
  touch-action: none;
  /* 剪映式胶片条：缩略图竖向填满、横向按比例重复平铺 */
  background-size: auto 100%;
  background-repeat: repeat-x;
  background-position: left center;
}
.vd-block.has-poster::after {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(0, 0, 0, 0.02), rgba(0, 0, 0, 0.38));
  pointer-events: none;
}
.vd-block.selected { outline: 1.5px solid var(--aicss-accent, #2d6bff); outline-offset: -1px; }
.vd-block-clip { background-color: rgba(45, 107, 255, 0.09); border: 1px solid rgba(45, 107, 255, 0.22); }
.vd-block-cue { background-color: rgba(22, 163, 74, 0.1); border: 1px solid rgba(22, 163, 74, 0.22); }
.vd-block-cue.title { background-color: rgba(245, 158, 11, 0.12); border-color: rgba(245, 158, 11, 0.28); }
.vd-block-overlay { background-color: rgba(139, 92, 246, 0.1); border: 1px solid rgba(139, 92, 246, 0.24); }
.vd-block-bgm { background-color: rgba(14, 165, 233, 0.09); border: 1px solid rgba(14, 165, 233, 0.22); }
.vd-block-title {
  position: relative;
  z-index: 1;
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.vd-block.has-poster .vd-block-title { color: #fff; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.6); }
.vd-block-tag {
  position: absolute;
  right: 3px;
  bottom: 2px;
  z-index: 1;
  font-size: 10px;
  line-height: 1.4;
  padding: 0 4px;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.85);
  color: #374151;
  white-space: nowrap;
}
.vd-block.has-poster .vd-block-tag { background: rgba(0, 0, 0, 0.5); color: #fff; }
.vd-handle { position: absolute; top: 0; width: 10px; height: 100%; cursor: ew-resize; z-index: 2; }
.vd-handle::after {
  content: '';
  position: absolute;
  top: 6px;
  bottom: 6px;
  left: 50%;
  width: 2px;
  transform: translateX(-50%);
  border-radius: 1px;
  background: transparent;
  transition: background 0.12s ease;
}
.vd-block:hover .vd-handle::after,
.vd-block.selected .vd-handle::after { background: rgba(255, 255, 255, 0.85); }
.vd-block:not(.has-poster):hover .vd-handle::after,
.vd-block:not(.has-poster).selected .vd-handle::after { background: var(--aicss-accent, #2d6bff); }
.vd-handle-left { left: 0; }
.vd-handle-right { right: 0; }
.vd-tip { color: var(--aicss-text-3, #9ca3af); font-size: 11.5px; line-height: 1.5; }

/* ── 监视器（紧凑；深底仅用于视频呈现）── */
.vd-monitor {
  display: flex;
  align-items: stretch;
  gap: 10px;
  padding: 8px;
  border: 1px solid rgba(15, 23, 42, 0.07);
  border-radius: 8px;
  background: #fafbfc;
}
.vd-monitor-stage {
  width: 96px;
  height: 170px;
  flex: none;
  border-radius: 5px;
  overflow: hidden;
  background: #111827;
}
.vd-monitor-side {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 8px;
  min-width: 0;
}
.vd-monitor-time {
  font-size: 16px;
  font-weight: 600;
  font-family: var(--aicss-font-mono, ui-monospace);
  letter-spacing: -0.3px;
  color: var(--aicss-text, #111827);
}
.vd-monitor-play { align-self: flex-start; padding: 4px 14px; font-size: 12px; }
.vd-monitor-hint { font-size: 11px; line-height: 1.5; color: var(--aicss-text-3, #9ca3af); }

/* ── 参数面板 ── */
.vd-inspector { border-top: 1px solid rgba(15, 23, 42, 0.07); padding-top: 10px; }
.vd-inspector-title { margin: 0 0 8px; font-size: 12px; font-weight: 600; color: var(--aicss-text-2, #6b7280); }
.vd-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 8px; }
.vd-grid label { display: flex; flex-direction: column; gap: 3px; font-size: 11px; color: var(--aicss-text-3, #9ca3af); }
.vd-grid input[type='number'],
.vd-grid input[type='text'],
.vd-grid select {
  padding: 5px 7px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 5px;
  background: #fff;
  color: var(--aicss-text, #111827);
  font-size: 12px;
}
.vd-grid input:focus,
.vd-grid select:focus { outline: none; border-color: var(--aicss-accent, #2d6bff); }
.vd-wide { grid-column: span 2; }
.vd-check { flex-direction: row; align-items: center; gap: 5px; font-size: 12px; color: var(--aicss-text-2, #6b7280); }
.vd-ask { display: flex; gap: 6px; }
.vd-ask input {
  flex: 1;
  padding: 6px 9px;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 6px;
  font-size: 12px;
}
.vd-output-link {
  align-self: flex-start;
  border: none;
  background: none;
  color: var(--aicss-accent, #2d6bff);
  cursor: pointer;
  font-size: 11.5px;
  padding: 0;
}

/* ── 版本历史弹层 ── */
.vd-history {
  position: absolute;
  right: 6px;
  bottom: 6px;
  width: min(92%, 340px);
  max-height: 60%;
  overflow: auto;
  background: #fff;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
  padding: 10px;
  z-index: 5;
}
.vd-history-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
  font-size: 12px;
  font-weight: 600;
}
.vd-history ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.vd-history li { display: flex; align-items: center; gap: 6px; font-size: 11.5px; }
.vd-history-version { font-family: var(--aicss-font-mono, ui-monospace); font-weight: 600; }
.vd-history-summary {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-text-2, #6b7280);
}
.vd-history-by { color: var(--aicss-text-3, #9ca3af); font-size: 10.5px; }
</style>
