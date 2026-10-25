<script setup lang="ts">
/**
 * 时间轴预览播放器（剪映式连续播放）：Canvas 实时合成 + rAF 主时钟。
 *
 * 用户 2026-10-16：「像剪映一样直接可视化」「最后这个也做完」——时间轴从
 * 逐帧查看升级为**连续播放**：点播放，画面按计划流动（多片段顺序、fade 转场、
 * 画中画贴纸、字幕、调色、BGM）。
 *
 * 实现要点：
 * - **rAF 时钟是主时钟**（不是 video.currentTime）：成片时间轴由 plan 定义
 *   （含 speed、片段边界、转场），用 performance.now 推进秒数、按需 seek 校正
 *   video（漂移 >0.25s）；播放头/时间轴与画面天然对齐。
 * - **双 video 轮换**：当前片段播、下一片段预载（src 提前设置 + seek 到位），
 *   转场（fade）窗口内两帧 alpha 交叉。
 * - **canvas 合成**：cover 裁剪 + 片段调色（CSS filter 近似 ffmpeg eq 预设）+
 *   画中画（锚点定位，与后端 `_overlay_position` 同口径）+ 字幕（ASS 比例近似：
 *   标题 7% 高度、正文 3.2%，底部安全区 88%）。
 * - **音频**：片段原声由 video 自带；BGM 独立 audio 元素（gain_db → 线性音量、
 *   循环、随播放/暂停同步；ducking 动态压低为预览近似、不做）。
 * - 素材直链走 `GET /documents/<id>/play-url`（浏览器直连存储；canvas drawImage
 *   跨域仅污染画布、不影响呈现）。
 *
 * 暴露给宿主：`play()/pause()/toggle()/seek(sec)`；事件：`time`（播放推进）、
 * `playing`（状态变化）。宿主（VideoDraftPanel）用它们与时间轴播放头双向联动。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useCredentialStore } from '@/shared/stores/credential'
import {
  clipOffsets,
  clipSourceSpan,
  curveSpeedAt,
  locateAt,
  sourceTimeAt,
  totalDuration,
  type PlanClip,
} from '@/shared/views/video-plan'

type AnyRecord = Record<string, unknown>

const props = defineProps<{ plan: AnyRecord }>()
const emit = defineEmits<{
  (e: 'time', seconds: number): void
  (e: 'playing', playing: boolean): void
}>()

const credentialStore = useCredentialStore()

// ── canvas 逻辑尺寸（9:16；绘制比例与 output 1080×1920 同口径）────────────
const CANVAS_W = 320
const CANVAS_H = 568

const canvasRef = ref<HTMLCanvasElement | null>(null)
const videoA = ref<HTMLVideoElement | null>(null)
const videoB = ref<HTMLVideoElement | null>(null)
const bgmAudio = ref<HTMLAudioElement | null>(null)

const playing = ref(false)
const seconds = ref(0)
const ready = ref(false)
const errorText = ref('')

// 素材直链（docId → url）；视频/音频/图片共用
const playUrls = ref<Record<string, string>>({})
// 贴纸图片元素预载（docId → HTMLImageElement）
const overlayImages = new Map<string, HTMLImageElement>()

const clips = computed<PlanClip[]>(() => (props.plan.clips as PlanClip[]) || [])
const offsets = computed(() => clipOffsets(clips.value))
const total = computed(() => totalDuration(clips.value))
const planSubtitles = computed(() => props.plan.subtitles as { cues?: AnyRecord[] } | undefined)
const planAudio = computed(() => props.plan.audio as AnyRecord | undefined)
const planOutput = computed(() => props.plan.output as AnyRecord | undefined)
const planTransitions = computed(() => props.plan.transitions as AnyRecord | undefined)
const cues = computed<AnyRecord[]>(() => planSubtitles.value?.cues || [])
const overlays = computed<AnyRecord[]>(() => (props.plan.overlays as AnyRecord[]) || [])
const bgm = computed<AnyRecord | null>(() => (planAudio.value?.bgm as AnyRecord | null) || null)
const output = computed<AnyRecord>(() => planOutput.value || {})
const transitions = computed<AnyRecord>(() => planTransitions.value || {})
const outputWidth = computed(() => Number(output.value.width || 1080) || 1080)

// ── 调色：与后端 GRADE_PRESETS（ffmpeg eq/colorbalance）近似的 CSS filter ──
const GRADE_FILTERS: Record<string, string> = {
  none: '',
  warm_soft: 'brightness(1.02) contrast(1.04) saturate(1.05) sepia(0.10)',
  clean_cool: 'brightness(1.01) contrast(1.06) saturate(1.02) hue-rotate(-6deg)',
  vivid: 'contrast(1.08) saturate(1.15) brightness(1.01)',
  // 2026-10-16 扩展（与后端 GRADE_PRESETS 同批）：电影感/黑白/清新/胶片
  cinematic: 'contrast(1.12) saturate(0.92) brightness(0.99) hue-rotate(6deg)',
  mono: 'grayscale(1) contrast(1.08)',
  fresh: 'brightness(1.03) contrast(1.03) saturate(1.08)',
  film: 'contrast(1.10) saturate(0.85) brightness(1.01) sepia(0.12)',
}
const gradeOf = (clip: PlanClip | null) =>
  GRADE_FILTERS[String(clip?.grade || 'none')] ?? ''

// ── 播放状态机 ─────────────────────────────────────────────────────────
let rafId = 0
let lastTick = 0
// 当前/待播 video 槽位（A/B 轮换）+ 转场信息
let activeSlot: 'a' | 'b' = 'a'
let switchBoundary = -1 // 最近一次片段切换的成片时刻（-1 = 无；转场窗口判定）
const slotIndex = { a: -1, b: -1 } // 各槽已加载的片段 index

const slotEl = (slot: 'a' | 'b') => (slot === 'a' ? videoA.value : videoB.value)
const activeVideo = () => slotEl(activeSlot)
const idleVideo = () => slotEl(activeSlot === 'a' ? 'b' : 'a')
const activeIndex = () => slotIndex[activeSlot]

/** 为指定槽位加载片段：设置 src、seek 到目标素材时刻、（若在播）play。 */
const loadSlot = async (slot: 'a' | 'b', index: number, sourceSec: number, autoplay: boolean) => {
  const el = slotEl(slot)
  const clip = clips.value[index]
  if (!el || !clip) return
  const docId = String(clip.document_id || '')
  const url = playUrls.value[docId]
  if (!url) return
  if (el.src !== url) {
    el.src = url
  }
  const apply = () => {
    try {
      el.currentTime = Math.max(0, sourceSec)
    } catch {
      /* seek 未就绪时忽略（loadedmetadata 会再触发） */
    }
    if (autoplay) void el.play().catch(() => {})
  }
  if (el.readyState >= 1) apply()
  else el.addEventListener('loadedmetadata', apply, { once: true })
  slotIndex[slot] = index
}

/** 预载下一片段（保证切换时画面就绪——切片段不黑屏）。 */
const preloadNext = () => {
  const current = activeIndex()
  const next = current + 1
  if (next >= clips.value.length) return
  const idleSlot = activeSlot === 'a' ? 'b' : 'a'
  if (slotIndex[idleSlot] === next) return
  const nextClip = clips.value[next]
  void loadSlot(idleSlot, next, Number(nextClip.in_sec || 0), false)
}

/** 主时钟推进：rAF 每帧调用。 */
const tick = () => {
  if (!playing.value) return
  const now = performance.now()
  const delta = Math.min(0.25, (now - lastTick) / 1000) // 切后台回来防跳
  lastTick = now
  seconds.value = Math.min(total.value, seconds.value + delta)

  const { index, within } = locateAt(clips.value, offsets.value, seconds.value)
  if (index < 0) {
    finishAtEnd()
    return
  }

  // 片段切换：槽位轮换 + 记录切换时刻（转场窗口）；旧槽静音（音轨只跟随新片段）
  if (index !== activeIndex()) {
    const nextSlot = activeSlot === 'a' ? 'b' : 'a'
    const outgoing = activeVideo()
    if (slotIndex[nextSlot] === index) {
      // 预载命中：换台（旧槽继续播 0.4s 供转场淡出，静音后由 tick 停掉）
      const incoming = slotEl(nextSlot)
      if (incoming) {
        try {
          incoming.currentTime = sourceTimeAt(clips.value[index], within)
        } catch {
          /* 忽略 */
        }
        incoming.volume = 1
        if (incoming.paused) void incoming.play().catch(() => {})
      }
      if (outgoing) outgoing.volume = 0
      activeSlot = nextSlot
      switchBoundary = seconds.value
    } else {
      // 未预载：直接抢载当前槽（无旧帧可转场）
      if (outgoing) outgoing.volume = 1
      switchBoundary = -1
      void loadSlot(activeSlot, index, sourceTimeAt(clips.value[index], within), true)
    }
    preloadNext()
  }

  // 漂移校正（video 只是画面源；以 rAF 时钟为准）
  const el = activeVideo()
  const clipNow = clips.value[index]
  const expected = sourceTimeAt(clipNow, within)
  if (el && !el.paused) {
    // 变速曲线：playbackRate 跟随**瞬时速度**（段内线性），漂移阈值放宽——
    // 曲线段里频繁 seek 会抖动，交给 playbackRate 平滑跟上
    const curve = clipNow.speed_curve
    const wantRate = curve && curve.length >= 2
      ? curveSpeedAt(curve, clipSourceSpan(clipNow), expected - Number(clipNow.in_sec || 0))
      : Number(clipNow.speed || 1) || 1
    const rate = Math.min(16, Math.max(0.0625, wantRate))
    if (Math.abs(el.playbackRate - rate) > 0.03) {
      el.playbackRate = rate
    }
    const driftLimit = curve && curve.length >= 2 ? 0.5 : 0.25
    if (Math.abs(el.currentTime - expected) > driftLimit) {
      try {
        el.currentTime = expected
      } catch {
        /* 忽略 */
      }
    }
  }

  drawFrame()
  emit('time', seconds.value)
  rafId = requestAnimationFrame(tick)
}

const finishAtEnd = () => {
  stopPlayback()
  seconds.value = total.value
  drawFrame()
  emit('time', seconds.value)
}

// ── 绘制 ───────────────────────────────────────────────────────────────
const drawCover = (
  ctx: CanvasRenderingContext2D,
  source: HTMLVideoElement | HTMLImageElement,
  alpha: number,
  filter: string,
  offsetX = 0,
  offsetY = 0,
) => {
  const sw = source instanceof HTMLVideoElement ? source.videoWidth : source.naturalWidth
  const sh = source instanceof HTMLVideoElement ? source.videoHeight : source.naturalHeight
  if (!sw || !sh) return
  const scale = Math.max(CANVAS_W / sw, CANVAS_H / sh)
  const dw = sw * scale
  const dh = sh * scale
  ctx.globalAlpha = alpha
  ctx.filter = filter || 'none'
  ctx.drawImage(source, (CANVAS_W - dw) / 2 + offsetX, (CANVAS_H - dh) / 2 + offsetY, dw, dh)
  ctx.filter = 'none'
  ctx.globalAlpha = 1
}

/** 画中画位置（与后端 _overlay_position 同口径：显式 x/y 优先，否则锚点 + margin）。 */
const overlayRect = (overlay: AnyRecord, img: HTMLImageElement) => {
  const scale = CANVAS_W / outputWidth.value
  const ow = Math.max(8, Number(overlay.width || 0) * scale)
  const oh = ow * (img.naturalHeight / Math.max(1, img.naturalWidth))
  const margin = Math.max(0, Number(overlay.margin ?? 40) * scale)
  if (overlay.x != null && overlay.y != null) {
    return {
      x: Math.max(0, Number(overlay.x) * scale),
      y: Math.max(0, Number(overlay.y) * scale),
      w: ow,
      h: oh,
    }
  }
  const anchor = String(overlay.anchor || 'bottom_right')
  if (anchor === 'top_left') return { x: margin, y: margin, w: ow, h: oh }
  if (anchor === 'top_right') return { x: CANVAS_W - ow - margin, y: margin, w: ow, h: oh }
  if (anchor === 'bottom_left') return { x: margin, y: CANVAS_H - oh - margin, w: ow, h: oh }
  if (anchor === 'center') {
    return { x: (CANVAS_W - ow) / 2, y: (CANVAS_H - oh) / 2, w: ow, h: oh }
  }
  return { x: CANVAS_W - ow - margin, y: CANVAS_H - oh - margin, w: ow, h: oh }
}

const drawCues = (ctx: CanvasRenderingContext2D) => {
  const tNow = seconds.value
  for (const cue of cues.value) {
    const start = Number(cue.start || 0)
    const end = Number(cue.end || 0)
    if (tNow < start || tNow >= end) continue
    const text = String(cue.text || '')
    if (!text) continue
    const isTitle = String(cue.role || 'default') === 'title'
    ctx.textAlign = 'center'
    if (isTitle) {
      // 开场大标题：约 7% 输出高度、顶部居中、半透明底框（与成片一致的比例）
      const fontSize = Math.round(CANVAS_H * 0.07)
      ctx.font = `700 ${fontSize}px "PingFang SC", "Microsoft YaHei", sans-serif`
      const padX = fontSize * 0.35
      const textW = ctx.measureText(text).width
      const boxH = fontSize * 1.45
      const boxW = Math.min(CANVAS_W - 16, textW + padX * 2)
      const boxX = (CANVAS_W - boxW) / 2
      const boxY = Math.round(CANVAS_H * 0.10)
      ctx.fillStyle = 'rgba(0, 0, 0, 0.55)'
      ctx.fillRect(boxX, boxY, boxW, boxH)
      ctx.fillStyle = '#ffffff'
      ctx.textBaseline = 'middle'
      ctx.fillText(text, CANVAS_W / 2, boxY + boxH / 2, boxW - padX)
    } else {
      // 正文：约 3.2% 输出高度、底部安全区（88% 处），白字黑描边
      const fontSize = Math.round(CANVAS_H * 0.032)
      ctx.font = `600 ${fontSize}px "PingFang SC", "Microsoft YaHei", sans-serif`
      ctx.lineWidth = Math.max(2, fontSize * 0.18)
      ctx.strokeStyle = 'rgba(0, 0, 0, 0.85)'
      ctx.fillStyle = '#ffffff'
      ctx.textBaseline = 'alphabetic'
      const y = Math.round(CANVAS_H * 0.88)
      ctx.strokeText(text, CANVAS_W / 2, y, CANVAS_W - 20)
      ctx.fillText(text, CANVAS_W / 2, y, CANVAS_W - 20)
    }
  }
}

const drawFrame = () => {
  const canvas = canvasRef.value
  const ctx = canvas?.getContext('2d')
  if (!canvas || !ctx) return
  ctx.clearRect(0, 0, CANVAS_W, CANVAS_H)
  ctx.fillStyle = '#0b1020'
  ctx.fillRect(0, 0, CANVAS_W, CANVAS_H)

  const { index } = locateAt(clips.value, offsets.value, seconds.value)
  if (index < 0) return
  const clip = clips.value[index]
  const el = activeVideo()
  const tType = String(transitions.value.type || 'fade').toLowerCase()
  const tDur = Number(transitions.value.duration_sec ?? 0.4) || 0.4

  // 转场窗口：切换点后 tDur 秒内且旧槽仍是前一片段（有旧帧可合成）
  const other = idleVideo()
  const otherIndex = slotIndex[activeSlot === 'a' ? 'b' : 'a']
  const sinceSwitch = switchBoundary >= 0 ? seconds.value - switchBoundary : -1
  const inTransition =
    tType !== 'none' &&
    sinceSwitch >= 0 &&
    sinceSwitch < tDur &&
    index > 0 &&
    otherIndex === index - 1 &&
    other !== null &&
    other.readyState >= 2 &&
    slotIndex[activeSlot] === index

  if (!inTransition) {
    if (el && slotIndex[activeSlot] === index) {
      drawCover(ctx, el, 1, gradeOf(clip))
    }
    if (tType !== 'none' && sinceSwitch >= tDur && other && !other.paused) {
      other.pause() // 转场结束：释放旧槽（等下个片段预载复用）
    }
  } else {
    const progress = Math.min(1, Math.max(0, sinceSwitch / tDur))
    const prevGrade = gradeOf(clips.value[index - 1])
    if (
      tType === 'slideleft' ||
      tType === 'slideright' ||
      tType === 'slideup' ||
      tType === 'slidedown'
    ) {
      // 滑动：旧帧打底，新帧从对应方向滑入
      drawCover(ctx, other!, 1, prevGrade)
      const dx = tType === 'slideleft' ? (1 - progress) * CANVAS_W : tType === 'slideright' ? -(1 - progress) * CANVAS_W : 0
      const dy = tType === 'slideup' ? (1 - progress) * CANVAS_H : tType === 'slidedown' ? -(1 - progress) * CANVAS_H : 0
      drawCover(ctx, el!, 1, gradeOf(clip), dx, dy)
    } else if (tType === 'fadeblack' || tType === 'fadewhite') {
      // 黑场/白场：前半淡到纯色（旧帧），后半从纯色淡出新帧
      const isBlack = tType === 'fadeblack'
      if (progress < 0.5) {
        drawCover(ctx, other!, 1, prevGrade)
        ctx.globalAlpha = progress * 2
      } else {
        drawCover(ctx, el!, 1, gradeOf(clip))
        ctx.globalAlpha = (1 - progress) * 2
      }
      ctx.fillStyle = isBlack ? '#000000' : '#ffffff'
      ctx.fillRect(0, 0, CANVAS_W, CANVAS_H)
      ctx.globalAlpha = 1
    } else {
      // fade / dissolve / 其余（circle/radial/pixelize/wipe 预览以**叠化**近似，
      // 成片按 xfade 真效果呈现——预览近似是全局约定，见组件头注释）
      drawCover(ctx, el!, 1, gradeOf(clip))
      drawCover(ctx, other!, 1 - progress, prevGrade)
    }
  }

  // 画中画/贴纸（时间窗内）
  for (const overlay of overlays.value) {
    const start = Number(overlay.start || 0)
    const end = Number(overlay.end || 0)
    if (seconds.value < start || seconds.value >= end) continue
    const docId = String(overlay.document_id || '')
    const img = overlayImages.get(docId)
    if (!img || !img.complete || !img.naturalWidth) continue
    const rect = overlayRect(overlay, img)
    const opacity = Number(overlay.opacity ?? 1)
    ctx.globalAlpha = Math.max(0, Math.min(1, opacity))
    ctx.drawImage(img, rect.x, rect.y, rect.w, rect.h)
    ctx.globalAlpha = 1
  }

  drawCues(ctx)
}

// ── 播放控制 ───────────────────────────────────────────────────────────
const ensureArtworkLoaded = async () => {
  const token = String(credentialStore.credential.access_token || '').trim()
  const docIds = new Set<string>()
  clips.value.forEach((clip) => clip.document_id && docIds.add(String(clip.document_id)))
  overlays.value.forEach((o) => o.document_id && docIds.add(String(o.document_id)))
  if (bgm.value?.document_id) docIds.add(String(bgm.value.document_id))

  await Promise.allSettled(
    [...docIds].map(async (docId) => {
      if (playUrls.value[docId]) return
      const response = await fetch(`/api/documents/${encodeURIComponent(docId)}/play-url`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })
      if (!response.ok) return
      const payload = (await response.json())?.data || {}
      if (payload.url) {
        playUrls.value = { ...playUrls.value, [docId]: String(payload.url) }
      }
    }),
  )
  // 贴纸图片预载（画中画用 drawImage(img)）
  overlays.value.forEach((overlay) => {
    const docId = String(overlay.document_id || '')
    const url = playUrls.value[docId]
    if (!docId || !url || overlayImages.has(docId)) return
    const img = new Image()
    img.src = url
    overlayImages.set(docId, img)
  })
  ready.value = true
}

const syncBgm = (shouldPlay: boolean) => {
  const audio = bgmAudio.value
  if (!audio) return
  if (shouldPlay) {
    void audio.play().catch(() => {})
  } else {
    audio.pause()
  }
}

const play = async () => {
  if (playing.value || total.value <= 0) return
  if (seconds.value >= total.value - 0.01) seconds.value = 0
  const { index, within } = locateAt(clips.value, offsets.value, seconds.value)
  if (index < 0) return
  await loadSlot(activeSlot, index, sourceTimeAt(clips.value[index], within), true)
  preloadNext()
  switchBoundary = -1
  playing.value = true
  emit('playing', true)
  syncBgm(true)
  lastTick = performance.now()
  rafId = requestAnimationFrame(tick)
}

const stopPlayback = () => {
  playing.value = false
  emit('playing', false)
  cancelAnimationFrame(rafId)
  activeVideo()?.pause()
  idleVideo()?.pause()
  syncBgm(false)
}

const pause = () => {
  if (!playing.value) return
  stopPlayback()
  drawFrame() // 保持当前帧
}

const toggle = () => {
  if (playing.value) pause()
  else void play()
}

/** 外部定位（宿主拖动播放头/点片段时调用）：停播在指定时刻并显示该帧。 */
const seek = async (target: number) => {
  const clamped = Math.min(Math.max(0, target), Math.max(0, total.value))
  seconds.value = clamped
  const { index, within } = locateAt(clips.value, offsets.value, clamped)
  if (index < 0) {
    drawFrame()
    return
  }
  const slotIndexTarget = activeIndex()
  if (slotIndexTarget !== index) {
    // 切到目标片段（暂停态：加载 + seek + 静帧）
    const el = activeVideo()
    if (el && ready.value) {
      await loadSlot(activeSlot, index, sourceTimeAt(clips.value[index], within), false)
      el.addEventListener('seeked', drawFrame, { once: true })
      drawFrame()
    }
    preloadNext()
  } else {
    const el = activeVideo()
    if (el) {
      try {
        el.currentTime = sourceTimeAt(clips.value[index], within)
      } catch {
        /* 忽略 */
      }
      el.addEventListener('seeked', drawFrame, { once: true })
    }
    drawFrame()
  }
}

// ── 生命周期 ───────────────────────────────────────────────────────────
watch(
  () => props.plan,
  () => {
    stopPlayback()
    seconds.value = 0
    slotIndex.a = -1
    slotIndex.b = -1
    switchBoundary = -1
    if (videoA.value) videoA.value.src = ''
    if (videoB.value) videoB.value.src = ''
    overlayImages.clear()
    void ensureArtworkLoaded().then(() => seek(0))
  },
  { deep: true },
)

onMounted(async () => {
  try {
    await ensureArtworkLoaded()
    await seek(0)
  } catch (error) {
    errorText.value = String((error as Error)?.message || error)
  }
})

onBeforeUnmount(() => {
  stopPlayback()
})

// BGM 音量：gain_db → 线性（预览不做动态 ducking，固定增益近似）
const bgmVolume = computed(() => {
  const gain = Number(bgm.value?.gain_db ?? -18)
  return Math.max(0, Math.min(1, Math.pow(10, gain / 20)))
})

defineExpose({ play, pause, toggle, seek })
</script>

<template>
  <div class="tp-root">
    <canvas ref="canvasRef" :width="CANVAS_W" :height="CANVAS_H" class="tp-canvas" />
    <!-- 画面源（隐藏；双槽轮换 + BGM） -->
    <video ref="videoA" class="tp-src" playsinline preload="auto" />
    <video ref="videoB" class="tp-src" playsinline preload="auto" />
    <audio ref="bgmAudio" :src="bgm ? playUrls[String(bgm.document_id || '')] : undefined" loop :volume="bgmVolume" />
    <p v-if="errorText" class="tp-error">{{ errorText }}</p>
  </div>
</template>

<style scoped>
.tp-root {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
}
.tp-canvas {
  width: 100%;
  height: 100%;
  display: block;
}
/* 源元素只做数据供给，不参与布局 */
.tp-src {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}
.tp-error {
  position: absolute;
  inset: auto 6px 6px 6px;
  margin: 0;
  font-size: 11px;
  color: #fff;
  background: rgba(190, 30, 30, 0.85);
  border-radius: 6px;
  padding: 3px 6px;
}
</style>
