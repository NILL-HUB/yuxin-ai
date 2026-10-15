<script setup lang="ts">
/**
 * 文件预览面板（自研统一入口，**不依赖外部预览服务**）。
 *
 * 为什么自研而不是继续用 kkfileview（2026-10-14 决策，用户拍板）：
 * - 外部预览服务是「服务端抓文件 → 转 HTML → iframe 整页」：**够不到用户本机文件**
 *   （本地知识库/草稿都在用户电脑上）、界面不可主题化、没有可编程接口（拖时间轴、
 *   跳片段、叠加我们的 UI 都做不到）；
 * - 且它是个**未鉴权的 SSRF 入口**（实测：可用内部地址让它抓内网并渲染），
 *   而用户侧根本没用它——只有 admin 存储页的 iframe 在用。
 *
 * 现方案：**浏览器侧渲染**，全部走开源组件/原生能力，零服务端依赖：
 *   - 图片/视频/音频 → 原生 `<img>` / `<video>` / `<audio>`（视频带原生时间轴与播放控制）
 *   - docx / xlsx / pptx / pdf → `@vue-office/*`（docx-preview / SheetJS / pdf.js 的 Vue 封装）
 *   - 文本/代码/JSON/CSV → `<pre>`（文本类直接展示，避免为预览再引一套）
 *   - 其它（含旧格式 doc/xls/ppt）→ 明确提示「浏览器无法直接渲染」+ 下载
 *
 * 复用面：admin 存储页当前用它；后续用户端右侧「工作台」面板（产物预览/成片时间轴）同样用它。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import VueOfficeDocx from '@vue-office/docx'
import VueOfficeExcel from '@vue-office/excel'
import VueOfficePdf from '@vue-office/pdf'
import VueOfficePptx from '@vue-office/pptx'
import '@vue-office/docx/lib/index.css'
import '@vue-office/excel/lib/index.css'

const props = withDefaults(
  defineProps<{
    /** 可访问的文件地址（签名 URL 或本地存储路由） */
    url?: string | null
    /** 文件名（用于推断类型；与 extension 二选一） */
    name?: string
    /** 扩展名（不含点，优先于 name 推断） */
    extension?: string
    /** 文本类内容的行高上限（避免超长文本撑爆面板） */
    maxHeight?: string
    /**
     * 撑满容器模式（右侧工作台用）：根元素 h-full、内容区内部滚动；
     * admin 存储页保持默认（maxHeight 限高）。
     */
    fill?: boolean
  }>(),
  { url: '', name: '', extension: '', maxHeight: '70vh', fill: false },
)

const contentHeight = computed(() => (props.fill ? '100%' : props.maxHeight))

const { t } = useI18n()

const IMAGE_EXT = ['jpg', 'jpeg', 'png', 'webp', 'gif', 'svg', 'bmp', 'avif']
const VIDEO_EXT = ['mp4', 'mov', 'webm', 'mkv', 'avi']
const AUDIO_EXT = ['mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg']
const TEXT_EXT = [
  'txt', 'md', 'markdown', 'json', 'csv', 'log', 'yaml', 'yml', 'xml', 'html', 'htm',
  'js', 'ts', 'py', 'java', 'go', 'sql', 'sh', 'css',
]

const ext = computed(() => {
  const explicit = String(props.extension || '').trim().toLowerCase().replace(/^\./, '')
  if (explicit) return explicit
  const name = String(props.name || '').trim().toLowerCase()
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1) : ''
})

const kind = computed<'image' | 'video' | 'audio' | 'docx' | 'excel' | 'pptx' | 'pdf' | 'text' | 'unsupported'>(() => {
  const value = ext.value
  if (IMAGE_EXT.includes(value)) return 'image'
  if (VIDEO_EXT.includes(value)) return 'video'
  if (AUDIO_EXT.includes(value)) return 'audio'
  if (value === 'docx') return 'docx'
  if (value === 'xlsx' || value === 'xls' || value === 'csv') return value === 'csv' ? 'text' : 'excel'
  if (value === 'pptx') return 'pptx'
  if (value === 'pdf') return 'pdf'
  if (TEXT_EXT.includes(value)) return 'text'
  return 'unsupported'
})

const textContent = ref('')
const textError = ref('')

const loadText = async () => {
  textContent.value = ''
  textError.value = ''
  if (kind.value !== 'text' || !props.url) return
  try {
    const resp = await fetch(String(props.url))
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const raw = await resp.text()
    // 预览不追求完整：截断超长文本（几十 MB 的日志直接渲染会卡死页面）
    textContent.value = raw.slice(0, 200_000)
  } catch (err) {
    textError.value = err instanceof Error ? err.message : String(err)
  }
}

watch(() => [props.url, kind.value], () => void loadText(), { immediate: true })
</script>

<template>
  <div class="file-preview" data-test="file-preview">
    <template v-if="url">
      <img v-if="kind === 'image'" :src="url" class="file-preview__image" alt="" />
      <video v-else-if="kind === 'video'" :src="url" class="file-preview__video" controls />
      <audio v-else-if="kind === 'audio'" :src="url" class="file-preview__audio" controls />
      <VueOfficeDocx
        v-else-if="kind === 'docx'"
        :src="url"
        :style="{ height: contentHeight }"
        class="file-preview__office"
      />
      <VueOfficeExcel
        v-else-if="kind === 'excel'"
        :src="url"
        :style="{ height: contentHeight }"
        class="file-preview__office"
      />
      <VueOfficePptx
        v-else-if="kind === 'pptx'"
        :src="url"
        :style="{ height: contentHeight }"
        class="file-preview__office"
      />
      <VueOfficePdf
        v-else-if="kind === 'pdf'"
        :src="url"
        :style="{ height: contentHeight }"
        class="file-preview__office"
      />
      <pre
        v-else-if="kind === 'text'"
        class="file-preview__text"
        :style="{ maxHeight: contentHeight }"
        data-test="file-preview-text"
      >{{ textError ? textError : textContent }}</pre>
      <div v-else class="file-preview__unsupported" data-test="file-preview-unsupported">
        <div>{{ t('filePreview.unsupported', { ext: ext || '?' }) }}</div>
        <a :href="url" target="_blank" rel="noreferrer">{{ t('filePreview.download') }}</a>
      </div>
    </template>
    <div v-else class="file-preview__unsupported">{{ t('filePreview.noUrl') }}</div>
  </div>
</template>

<style scoped>
.file-preview {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  min-height: 120px;
  /* 工作台 fill 模式：撑满容器高度，内容区内部滚动 */
  height: v-bind("fill ? '100%' : 'auto'");
}

.file-preview__image,
.file-preview__video {
  max-width: 100%;
  max-height: v-bind(contentHeight);
  margin: 0 auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.file-preview__audio {
  width: 100%;
}

.file-preview__office {
  width: 100%;
  overflow: auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.file-preview__text {
  margin: 0;
  padding: 12px;
  overflow: auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.file-preview__unsupported {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 24px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text-secondary, var(--aicss-text));
  font-size: 13px;
}
</style>
