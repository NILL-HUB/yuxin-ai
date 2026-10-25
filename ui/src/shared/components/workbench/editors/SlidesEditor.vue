<script setup lang="ts">
/**
 * 幻灯片可视化编辑器（pptx）——自研扩展包（2026-10-19）。
 *
 * 交互基准：PPTist 的「页列表 + 文本编辑」——左侧页列表（选中 / 加页 / 删页），
 * 右侧编辑标题与正文要点。保存不生成二进制：diff 成结构化 ops
 * （set_slide_title / set_slide_bullets / add_slide / delete_slide），由后端
 * DocumentEditService 应用（与「让小钰改」同一版本链，双快照 + base_version 乐观锁）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

type SlideShape = { shape_index: number; role?: string; name?: string; text: string }
type SlideItem = { index: number; layout?: string; shapes: SlideShape[] }

const props = defineProps<{
  structure: { slides?: SlideItem[]; truncated?: boolean }
  saving?: boolean
}>()
const emit = defineEmits<{
  (e: 'save', ops: Record<string, unknown>[]): void
  (e: 'cancel'): void
}>()

const { t } = useI18n()

const slides = computed<SlideItem[]>(() => props.structure.slides || [])
const deleted = ref<Record<number, boolean>>({})
const titleEdits = ref<Record<number, string>>({})
const bulletEdits = ref<Record<number, string[]>>({})
const newSlides = ref<Array<{ title: string; bullets: string[] }>>([])
const selection = ref<{ kind: 'slide' | 'new'; index: number }>({ kind: 'slide', index: 0 })

const visibleSlides = computed(() => slides.value.filter((slide) => !deleted.value[slide.index]))

const splitLines = (text: string): string[] =>
  String(text || '')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)

const titleOf = (slide: SlideItem): string =>
  slide.shapes.find((shape) => shape.role === 'title')?.text || ''
const bodyOf = (slide: SlideItem): SlideShape | undefined =>
  slide.shapes.find((shape) => shape.role === 'body')

const activeSlide = computed<SlideItem | null>(() => {
  if (selection.value.kind !== 'slide') return null
  return slides.value.find((slide) => slide.index === selection.value.index) || null
})
const activeNew = computed(() =>
  selection.value.kind === 'new' ? newSlides.value[selection.value.index] || null : null,
)

const currentTitle = computed({
  get: () => {
    if (activeNew.value) return activeNew.value.title
    const slide = activeSlide.value
    if (!slide) return ''
    return titleEdits.value[slide.index] ?? titleOf(slide)
  },
  set: (value: string) => {
    if (selection.value.kind === 'new') {
      const item = newSlides.value[selection.value.index]
      if (item) item.title = value
      return
    }
    const slide = activeSlide.value
    if (!slide) return
    titleEdits.value = { ...titleEdits.value, [slide.index]: value }
  },
})

const currentBullets = computed<string[]>({
  get: () => {
    if (activeNew.value) return activeNew.value.bullets
    const slide = activeSlide.value
    if (!slide) return []
    return bulletEdits.value[slide.index] ?? splitLines(bodyOf(slide)?.text || '')
  },
  set: (value: string[]) => {
    if (selection.value.kind === 'new') {
      const item = newSlides.value[selection.value.index]
      if (item) item.bullets = value
      return
    }
    const slide = activeSlide.value
    if (!slide) return
    bulletEdits.value = { ...bulletEdits.value, [slide.index]: value }
  },
})

const hasBody = computed(() => {
  if (activeNew.value) return true
  return Boolean(activeSlide.value && bodyOf(activeSlide.value))
})

const selectSlide = (index: number) => {
  selection.value = { kind: 'slide', index }
}

const selectNewSlide = (index: number) => {
  selection.value = { kind: 'new', index }
}

const addSlide = () => {
  newSlides.value = [...newSlides.value, { title: '', bullets: [''] }]
  selection.value = { kind: 'new', index: newSlides.value.length - 1 }
}

const deleteCurrentSlide = () => {
  if (selection.value.kind === 'new') {
    newSlides.value = newSlides.value.filter((_, index) => index !== selection.value.index)
    selection.value = visibleSlides.value.length
      ? { kind: 'slide', index: visibleSlides.value[0].index }
      : { kind: 'new', index: Math.max(newSlides.value.length - 1, 0) }
    return
  }
  const slide = activeSlide.value
  if (!slide || visibleSlides.value.length <= 1) return
  deleted.value = { ...deleted.value, [slide.index]: true }
  const remaining = visibleSlides.value.find((item) => item.index !== slide.index)
  if (remaining) selection.value = { kind: 'slide', index: remaining.index }
}

const updateBullet = (index: number, value: string) => {
  const next = [...currentBullets.value]
  next[index] = value
  currentBullets.value = next
}

const addBullet = () => {
  currentBullets.value = [...currentBullets.value, '']
}

const removeBullet = (index: number) => {
  currentBullets.value = currentBullets.value.filter((_, idx) => idx !== index)
}

const buildOps = (): Record<string, unknown>[] => {
  const ops: Record<string, unknown>[] = []
  for (const [indexRaw, text] of Object.entries(titleEdits.value)) {
    const slideIndex = Number(indexRaw)
    const slide = slides.value.find((item) => item.index === slideIndex)
    if (!slide) continue
    if (text !== titleOf(slide)) {
      ops.push({ op: 'set_slide_title', slide: slideIndex, text })
    }
  }
  for (const [indexRaw, bullets] of Object.entries(bulletEdits.value)) {
    const slideIndex = Number(indexRaw)
    const slide = slides.value.find((item) => item.index === slideIndex)
    if (!slide) continue
    const original = splitLines(bodyOf(slide)?.text || '')
    if (JSON.stringify(bullets) !== JSON.stringify(original)) {
      ops.push({
        op: 'set_slide_bullets',
        slide: slideIndex,
        bullets: bullets.filter(Boolean),
      })
    }
  }
  // 先删（降序，避免索引漂移），再加（追加到末尾）——edit_document 按 ops 顺序执行
  const deletedIndexes = Object.keys(deleted.value)
    .map(Number)
    .sort((left, right) => right - left)
  for (const slideIndex of deletedIndexes) {
    ops.push({ op: 'delete_slide', slide: slideIndex })
  }
  for (const item of newSlides.value) {
    ops.push({
      op: 'add_slide',
      title: item.title,
      bullets: item.bullets.filter(Boolean),
    })
  }
  return ops
}

const submit = () => {
  if (props.saving) return
  const ops = buildOps()
  if (!ops.length) {
    emit('cancel')
    return
  }
  emit('save', ops)
}
</script>

<template>
  <div class="slides-editor" data-test="slides-editor">
    <div class="slides-toolbar">
      <button type="button" class="slides-btn" @click="addSlide">
        {{ t('workbench.slides.addSlide') }}
      </button>
      <button type="button" class="slides-btn" @click="deleteCurrentSlide">
        {{ t('workbench.slides.deleteSlide') }}
      </button>
      <span class="slides-spacer" />
      <button
        type="button"
        class="slides-btn primary"
        :disabled="saving"
        data-test="slides-save"
        @click="submit"
      >
        {{ saving ? t('workbench.slides.saving') : t('workbench.slides.save') }}
      </button>
      <button type="button" class="slides-btn" :disabled="saving" @click="emit('cancel')">
        {{ t('workbench.slides.cancel') }}
      </button>
    </div>
    <p v-if="structure.truncated" class="slides-hint">
      {{ t('workbench.slides.truncated', { count: 60 }) }}
    </p>
    <div class="slides-body">
      <aside class="slides-list">
        <button
          v-for="slide in visibleSlides"
          :key="slide.index"
          type="button"
          class="slide-item"
          :class="{
            active: selection.kind === 'slide' && selection.index === slide.index,
          }"
          @click="selectSlide(slide.index)"
        >
          <span class="slide-no">{{ t('workbench.slides.page', { n: slide.index + 1 }) }}</span>
          <span class="slide-title">{{ titleOf(slide) || t('workbench.slides.title') }}</span>
        </button>
        <button
          v-for="(item, index) in newSlides"
          :key="`new-${index}`"
          type="button"
          class="slide-item"
          :class="{ active: selection.kind === 'new' && selection.index === index }"
          @click="selectNewSlide(index)"
        >
          <span class="slide-no">
            {{ t('workbench.slides.page', { n: visibleSlides.length + index + 1 }) }}
          </span>
          <span class="slide-title">{{ item.title || t('workbench.slides.title') }}</span>
        </button>
      </aside>
      <section v-if="activeSlide || activeNew" class="slide-form">
        <label class="slide-field">
          <span>{{ t('workbench.slides.title') }}</span>
          <input v-model="currentTitle" type="text" data-test="slide-title-input" />
        </label>
        <div class="slide-field">
          <span>{{ t('workbench.slides.bullets') }}</span>
          <p v-if="!hasBody" class="slides-hint">{{ t('workbench.slides.noBody') }}</p>
          <div v-else class="bullet-list">
            <div v-for="(bullet, index) in currentBullets" :key="index" class="bullet-row">
              <input
                :value="bullet"
                type="text"
                data-test="slide-bullet-input"
                @input="updateBullet(index, ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="slides-btn" @click="removeBullet(index)">
                {{ t('workbench.slides.removeBullet') }}
              </button>
            </div>
            <button type="button" class="slides-btn" @click="addBullet">
              {{ t('workbench.slides.addBullet') }}
            </button>
          </div>
        </div>
      </section>
      <section v-else class="slide-form">
        <p class="slides-hint">{{ t('workbench.slides.truncated', { count: 60 }) }}</p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.slides-editor {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.slides-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 2px 8px;
  flex: none;
  flex-wrap: wrap;
}
.slides-spacer {
  flex: 1;
}
.slides-btn {
  padding: 3px 10px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12px;
  cursor: pointer;
}
.slides-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.slides-btn.primary {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent, #2d6bff);
  color: #fff;
}
.slides-hint {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--aicss-text-2, #6b7280);
}
.slides-body {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 10px;
}
.slides-list {
  width: 148px;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  overflow: auto;
  padding-right: 4px;
}
.slide-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  background: var(--aicss-card, #fff);
  text-align: left;
  cursor: pointer;
}
.slide-item.active {
  border-color: var(--aicss-accent, #2d6bff);
  background: var(--aicss-accent-soft, rgba(45, 107, 255, 0.08));
}
.slide-no {
  font-size: 11px;
  color: var(--aicss-text-2, #6b7280);
}
.slide-title {
  font-size: 12px;
  color: var(--aicss-text, #111827);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.slide-form {
  flex: 1;
  min-width: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.slide-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--aicss-text-2, #6b7280);
}
.slide-field > input {
  padding: 6px 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 13px;
}
.bullet-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.bullet-row {
  display: flex;
  gap: 6px;
}
.bullet-row > input {
  flex: 1;
  padding: 5px 8px;
  border: 1px solid var(--aicss-border, #e5e7eb);
  border-radius: 8px;
  background: var(--aicss-card, #fff);
  color: var(--aicss-text, #111827);
  font-size: 12.5px;
}
</style>
