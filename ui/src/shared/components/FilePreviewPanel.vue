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
 *   - docx / xlsx / pptx / pdf → `@vue-office/*`（docx-preview / SheetJS / pdf.js 的 Vue 封装），
 *     带 rendered/error 状态与「URL 直连 → ArrayBuffer 重试 → 下载兜底」三级降级
 *   - Markdown → 与对话同源的 `useMarkdownRenderer`（markdown-it + highlight.js + 安全链接校验）
 *   - CSV / TSV → 解析成表格（上限 200 行 × 30 列，超出提示）
 *   - JSON → 格式化缩进；其它文本/代码 → `<pre>`
 *   - 旧版 Office（doc/xls/ppt）→ 明确提示「另存为新格式」，并给下载
 *
 * 复用面：admin 存储页、用户端右侧「工作台」文件面板（产物预览/编辑）共用本组件。
 */
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { saveArtifact } from '@/shared/utils/download-artifact'
import { useI18n } from 'vue-i18n'
import '@vue-office/docx/lib/index.css'
import '@vue-office/excel/lib/index.css'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

// 四种文档渲染库各自数 MB：按扩展名惰性加载——预览 docx 不再连带下载 pdf/xlsx/pptx。
const VueOfficeDocx = defineAsyncComponent(() => import('@vue-office/docx'))
const VueOfficeExcel = defineAsyncComponent(() => import('@vue-office/excel'))
const VueOfficePdf = defineAsyncComponent(() => import('@vue-office/pdf'))
const VueOfficePptx = defineAsyncComponent(() => import('@vue-office/pptx'))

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

/**
 * PDF 中文渲染所需的字符映射表 / 标准字体由**构建期**注入（`ui/scripts/prepare-preview-assets.mjs`
 * 从锁定版 pdfjs-dist 复制到 `public/pdfjs/`，随产物发布）。不让渲染器回退到 unpkg CDN：
 * 离线/国内生产环境拉不到会表现为「PDF 空白或中文缺字」。
 * 用 BASE_URL 兼容 web（`/`）与桌面端（`./`）两种构建。
 */
const pdfStaticFileUrl = `${String(import.meta.env.BASE_URL || '/').replace(/\/?$/, '/')}pdfjs/`

const { t } = useI18n()

const IMAGE_EXT = ['jpg', 'jpeg', 'png', 'webp', 'gif', 'svg', 'bmp', 'avif']
const VIDEO_EXT = ['mp4', 'mov', 'webm', 'mkv', 'avi']
const AUDIO_EXT = ['mp3', 'wav', 'm4a', 'aac', 'flac', 'ogg']
const MARKDOWN_EXT = ['md', 'markdown', 'mdown', 'mkd']
const DELIMITED_EXT = ['csv', 'tsv']
const JSON_EXT = ['json']
const TEXT_EXT = [
  'txt', 'log', 'yaml', 'yml', 'xml', 'html', 'htm', 'jsonl',
  'js', 'ts', 'py', 'java', 'go', 'sql', 'sh', 'css', 'ini', 'conf', 'toml',
]

type PreviewKind =
  | 'image' | 'video' | 'audio'
  | 'docx' | 'excel' | 'pptx' | 'pdf'
  | 'markdown' | 'delimited' | 'json' | 'text'
  | 'unsupported'

const handleDownload = async () => {
  if (!props.url) return
  await saveArtifact(props.url, props.name)
}

const ext = computed(() => {

  const explicit = String(props.extension || '').trim().toLowerCase().replace(/^\./, '')
  if (explicit) return explicit
  const name = String(props.name || '').trim().toLowerCase()
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1) : ''
})

const kind = computed<PreviewKind>(() => {
  const value = ext.value
  if (IMAGE_EXT.includes(value)) return 'image'
  if (VIDEO_EXT.includes(value)) return 'video'
  if (AUDIO_EXT.includes(value)) return 'audio'
  if (value === 'docx') return 'docx'
  if (value === 'xlsx' || value === 'xls') return 'excel'
  if (value === 'pptx') return 'pptx'
  if (value === 'pdf') return 'pdf'
  if (MARKDOWN_EXT.includes(value)) return 'markdown'
  if (DELIMITED_EXT.includes(value)) return 'delimited'
  if (JSON_EXT.includes(value)) return 'json'
  if (TEXT_EXT.includes(value)) return 'text'
  return 'unsupported'
})

const isTextLike = computed(() =>
  ['markdown', 'delimited', 'json', 'text'].includes(kind.value),
)

/** 旧版 Office 格式：浏览器侧渲染器不支持，给「另存为」指引而不是笼统的“渲染不了”。 */
const legacyTarget = computed(() => {
  if (ext.value === 'doc') return 'docx'
  if (ext.value === 'xls') return 'xlsx'
  if (ext.value === 'ppt') return 'pptx'
  return ''
})

// ── 文本类（markdown / csv / json / 纯文本）──────────────────────────────────
const TEXT_LIMIT = 200_000
const CSV_MAX_ROWS = 200
const CSV_MAX_COLS = 30

const textContent = ref('')
const textError = ref('')
const textLoading = ref(false)
const textTruncated = ref(false)

const loadText = async () => {
  textContent.value = ''
  textError.value = ''
  textTruncated.value = false
  textLoading.value = false
  if (!isTextLike.value || !props.url) return
  textLoading.value = true
  try {
    const resp = await fetch(String(props.url))
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    const raw = await resp.text()
    // 预览不追求完整：截断超长文本（几十 MB 的日志直接渲染会卡死页面）
    textTruncated.value = raw.length > TEXT_LIMIT
    textContent.value = textTruncated.value ? raw.slice(0, TEXT_LIMIT) : raw
  } catch (err) {
    textError.value = err instanceof Error ? err.message : String(err)
  } finally {
    textLoading.value = false
  }
}

/** Markdown 渲染统一走 MarkdownContent（与对话同一套安全策略与代码块样式）。 */

/** CSV/TSV 解析：支持引号包裹、引号内换行与 "" 转义。 */
const parseDelimited = (raw: string, delimiter: string): string[][] => {
  const source = raw.replace(/^\uFEFF/, '')
  const rows: string[][] = []
  let row: string[] = []
  let cell = ''
  let quoted = false
  for (let i = 0; i < source.length; i += 1) {
    const char = source[i]
    if (quoted) {
      if (char === '"') {
        if (source[i + 1] === '"') {
          cell += '"'
          i += 1
        } else {
          quoted = false
        }
      } else {
        cell += char
      }
      continue
    }
    if (char === '"') {
      quoted = true
    } else if (char === delimiter) {
      row.push(cell)
      cell = ''
    } else if (char === '\n' || char === '\r') {
      if (char === '\r' && source[i + 1] === '\n') i += 1
      row.push(cell)
      rows.push(row)
      row = []
      cell = ''
    } else {
      cell += char
    }
  }
  if (cell.length > 0 || row.length > 0) {
    row.push(cell)
    rows.push(row)
  }
  return rows
}

const delimited = computed(() => {
  const rows = parseDelimited(textContent.value, ext.value === 'tsv' ? '\t' : ',')
  const cols = rows.reduce((max, row) => Math.max(max, row.length), 0)
  const limitedRows = rows.slice(0, CSV_MAX_ROWS)
  return {
    header: limitedRows[0] || [],
    body: limitedRows.slice(1).map((row) => row.slice(0, CSV_MAX_COLS)),
    truncated: rows.length > CSV_MAX_ROWS || cols > CSV_MAX_COLS,
  }
})

/** JSON 格式化；解析失败时按原文展示（不阻断预览）。 */
const prettyJson = computed(() => {
  try {
    return JSON.stringify(JSON.parse(textContent.value), null, 2)
  } catch {
    return textContent.value
  }
})

watch(() => [props.url, kind.value], () => void loadText(), { immediate: true })

// ── Office / PDF：URL → ArrayBuffer 重试 → 下载兜底 ─────────────────────────
type OfficeState = 'loading' | 'ready' | 'error'
const OFFICE_KINDS = ['docx', 'excel', 'pptx', 'pdf']

const officeState = ref<OfficeState>('loading')
const officeError = ref('')
const officeSource = ref<string | ArrayBuffer>('')
const officeRetried = ref(false)

const isOffice = computed(() => OFFICE_KINDS.includes(kind.value))

const resetOffice = () => {
  officeState.value = 'loading'
  officeError.value = ''
  officeRetried.value = false
  officeSource.value = props.url ? String(props.url) : ''
}

watch(() => [props.url, kind.value], resetOffice, { immediate: true })

const onOfficeRendered = () => {
  officeState.value = 'ready'
}

const onOfficeError = async (event: unknown) => {
  const message = event instanceof Error
    ? event.message
    : typeof event === 'string'
      ? event
      : ''
  // 第一层降级：URL 直连失败（部分存储的 Range/Headers 不友好）→ 自行拉字节再交给渲染器
  if (!officeRetried.value && props.url) {
    officeRetried.value = true
    try {
      const resp = await fetch(String(props.url))
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      officeSource.value = await resp.arrayBuffer()
      officeState.value = 'loading'
      return
    } catch (err) {
      officeError.value = err instanceof Error ? err.message : String(err)
    }
  } else {
    officeError.value = message
  }
  officeState.value = 'error'
}
</script>

<template>
  <div class="file-preview" data-test="file-preview">
    <template v-if="url">
      <!-- 图片 / 音视频：原生能力 -->
      <img v-if="kind === 'image'" :src="url" class="file-preview__image" alt="" />
      <video v-else-if="kind === 'video'" :src="url" class="file-preview__video" controls />
      <audio v-else-if="kind === 'audio'" :src="url" class="file-preview__audio" controls />

      <!-- Office / PDF：渲染器 + 三级降级 -->
      <div v-else-if="isOffice" class="file-preview__office-wrap">
        <template v-if="officeState !== 'error'">
          <VueOfficeDocx
            v-if="kind === 'docx'"
            :src="officeSource"
            :style="{ height: contentHeight }"
            class="file-preview__office"
            @rendered="onOfficeRendered"
            @error="onOfficeError"
          />
          <VueOfficeExcel
            v-else-if="kind === 'excel'"
            :src="officeSource"
            :style="{ height: contentHeight }"
            class="file-preview__office"
            @rendered="onOfficeRendered"
            @error="onOfficeError"
          />
          <VueOfficePptx
            v-else-if="kind === 'pptx'"
            :src="officeSource"
            :style="{ height: contentHeight }"
            class="file-preview__office"
            @rendered="onOfficeRendered"
            @error="onOfficeError"
          />
          <VueOfficePdf
            v-else-if="kind === 'pdf'"
            :src="officeSource"
            :static-file-url="pdfStaticFileUrl"
            :style="{ height: contentHeight }"
            class="file-preview__office"
            @rendered="onOfficeRendered"
            @error="onOfficeError"
          />
          <p v-if="officeState === 'loading'" class="file-preview__notice">
            {{ t('filePreview.officeLoading') }}
          </p>
        </template>
        <div v-else class="file-preview__unsupported" data-test="file-preview-office-error">
          <div>{{ t('filePreview.officeFailed', { reason: officeError || 'unknown' }) }}</div>
          <button type="button" class="link-button" @click="handleDownload">{{ t('filePreview.download') }}</button>
        </div>
      </div>

      <!-- Markdown：与对话同源的渲染器 -->
      <div v-else-if="kind === 'markdown'" class="file-preview__scroll" :style="{ maxHeight: contentHeight }">
        <div v-if="textLoading" class="file-preview__notice">{{ t('filePreview.loading') }}</div>
        <div v-else-if="textError" class="file-preview__unsupported" data-test="file-preview-text-error">
          <div>{{ t('filePreview.loadFailed', { reason: textError }) }}</div>
          <button type="button" class="link-button" @click="handleDownload">{{ t('filePreview.download') }}</button>
        </div>
        <template v-else>
          <MarkdownContent
            :content="textContent"
            class="file-preview__markdown"
            data-test="file-preview-markdown"
          />
          <p v-if="textTruncated" class="file-preview__notice">
            {{ t('filePreview.textTruncated', { size: '200 KB' }) }}
          </p>
        </template>
      </div>

      <!-- CSV / TSV：解析成表格 -->
      <div v-else-if="kind === 'delimited'" class="file-preview__scroll" :style="{ maxHeight: contentHeight }">
        <div v-if="textLoading" class="file-preview__notice">{{ t('filePreview.loading') }}</div>
        <div v-else-if="textError" class="file-preview__unsupported" data-test="file-preview-text-error">
          <div>{{ t('filePreview.loadFailed', { reason: textError }) }}</div>
          <button type="button" class="link-button" @click="handleDownload">{{ t('filePreview.download') }}</button>
        </div>
        <template v-else>
          <table class="file-preview__table" data-test="file-preview-table">
            <thead>
              <tr>
                <th v-for="(cell, index) in delimited.header" :key="`h-${index}`">{{ cell }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rowIndex) in delimited.body" :key="`r-${rowIndex}`">
                <td v-for="(cell, cellIndex) in row" :key="`c-${rowIndex}-${cellIndex}`">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="delimited.truncated" class="file-preview__notice">
            {{ t('filePreview.tableTruncated', { rows: 200, cols: 30 }) }}
          </p>
        </template>
      </div>

      <!-- JSON：格式化缩进 -->
      <pre
        v-else-if="kind === 'json'"
        class="file-preview__text"
        :style="{ maxHeight: contentHeight }"
        data-test="file-preview-json"
      >{{ textLoading ? t('filePreview.loading') : (textError ? t('filePreview.loadFailed', { reason: textError }) : prettyJson) }}</pre>

      <!-- 其它文本 / 代码 -->
      <pre
        v-else-if="kind === 'text'"
        class="file-preview__text"
        :style="{ maxHeight: contentHeight }"
        data-test="file-preview-text"
      >{{ textLoading ? t('filePreview.loading') : (textError ? t('filePreview.loadFailed', { reason: textError }) : textContent) }}</pre>

      <!-- 旧版 Office：给「另存为」指引 -->
      <div
        v-else-if="legacyTarget"
        class="file-preview__unsupported"
        data-test="file-preview-unsupported"
      >
        <div>{{ t('filePreview.unsupportedLegacy', { ext: ext || '?', target: legacyTarget }) }}</div>
        <button type="button" class="link-button" @click="handleDownload">{{ t('filePreview.download') }}</button>
      </div>

      <div v-else class="file-preview__unsupported" data-test="file-preview-unsupported">
        <div>{{ t('filePreview.unsupported', { ext: ext || '?' }) }}</div>
        <button type="button" class="link-button" @click="handleDownload">{{ t('filePreview.download') }}</button>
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

.link-button {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  cursor: pointer;
}
.link-button:hover {
  text-decoration: underline;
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

.file-preview__office-wrap {
  position: relative;
  width: 100%;
  min-height: 120px;
}

.file-preview__office {
  width: 100%;
  overflow: auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.file-preview__scroll {
  overflow: auto;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

/* Markdown 渲染结果：排版来自全局 markdown.css，这里只补容器间距与滚动 */
.file-preview__markdown {
  padding: 12px 16px;
  font-size: 14px;
  line-height: 1.7;
  color: var(--aicss-text);
}

.file-preview__markdown :deep(.markdown-body) {
  color: var(--aicss-text);
  line-height: 1.7;
}

.file-preview__markdown :deep(table) {
  display: table;
  width: 100%;
}

.file-preview__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  color: var(--aicss-text);
}

.file-preview__table th,
.file-preview__table td {
  max-width: 320px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--aicss-border, rgba(127, 127, 127, 0.2));
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-preview__table th {
  position: sticky;
  top: 0;
  background: var(--aicss-surface-1, var(--aicss-surface-2));
  font-weight: 600;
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

.file-preview__notice {
  margin: 0;
  padding: 8px 12px;
  color: var(--aicss-text-secondary, var(--aicss-text));
  font-size: 12px;
  opacity: 0.8;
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
