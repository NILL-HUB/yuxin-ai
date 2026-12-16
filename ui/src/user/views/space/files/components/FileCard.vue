<script setup lang="ts">
/**
 * 文件中心卡片：AppCard 基座派生的业务卡片。
 *
 * 负责文件图标 / 图片缩略图（含失败回退）、来源标签与 hover 操作；
 * 打开/进入由调用方在组件上绑定原生 click（操作区已阻止冒泡）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { formatFileCenterShort } from '../utils/file-time'

const props = withDefaults(
  defineProps<{
    name: string
    isFolder?: boolean
    source?: string
    /** 文件的后端访问 URL（目录为 null） */
    url?: string | null
    /** 是否展示重命名/移动/删除操作（「全部文件」视图不展示） */
    showOps?: boolean
    /** 是否展示「加入知识库」操作 */
    showAddToKnowledge?: boolean
    /** 文件大小（字节；目录为 null） */
    size?: number | null
    /** 入树时间（ISO 字符串） */
    createdAt?: string | null
    /** 只读知识来源（来自知识库、未入文件中心目录树） */
    readOnly?: boolean
    /** 已被「我的资产」收录 */
    inMyAssets?: boolean
    /** 被知识库引用数量 */
    knowledgeCount?: number
  }>(),
  {
    isFolder: false,
    source: 'upload',
    url: null,
    showOps: true,
    showAddToKnowledge: false,
    size: null,
    createdAt: null,
    readOnly: false,
    inMyAssets: false,
    knowledgeCount: 0,
  },
)

const emit = defineEmits<{
  (e: 'rename'): void
  (e: 'move'): void
  (e: 'delete'): void
  (e: 'add-to-knowledge'): void
}>()

const { t, te } = useI18n()

const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg']
const VIDEO_EXTS = ['mp4', 'mov', 'webm', 'avi', 'mkv']
const AUDIO_EXTS = ['mp3', 'wav', 'ogg', 'flac', 'm4a', 'aac']

const extOf = (name: string) => name.split('.').pop()?.toLowerCase() || ''
const isImageName = (name: string) => IMAGE_EXTS.includes(extOf(name))

/** 按扩展名映射文件图标（未注册的图标名会解析失败，新增时同步 plugins/arco.ts） */
const fileIconName = (name: string) => {
  const ext = extOf(name)
  if (IMAGE_EXTS.includes(ext)) return 'icon-file-image'
  if (ext === 'pdf') return 'icon-file-pdf'
  if (VIDEO_EXTS.includes(ext)) return 'icon-file-video'
  if (AUDIO_EXTS.includes(ext)) return 'icon-file-audio'
  return 'icon-file'
}

const sourceText = computed(() => {
  const key = `fileCenter.sources.${props.source}`
  return te(key) ? t(key) : props.source
})

/** 缩略图加载失败后回退为类型图标 */
const thumbFailed = ref(false)
const canUseThumb = computed(
  () => !props.isFolder && !!props.url && isImageName(props.name) && !thumbFailed.value,
)
const iconName = computed(() => (props.isFolder ? 'icon-folder' : fileIconName(props.name)))

/** 人类可读文件大小（B / KB / MB / GB） */
const sizeText = computed(() => {
  if (props.isFolder || props.size === null || props.size === undefined) return ''
  const bytes = Number(props.size)
  if (!Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
})

/** 入树时间（简短展示，后端 UTC-naive 时间统一按 UTC 解析后转本地时区） */
const timeText = computed(() => formatFileCenterShort(props.createdAt))
</script>

<template>
  <AppCard class="file-card" variant="surface" interactive>
    <template #media>
      <div class="file-card__media">
        <img
          v-if="canUseThumb"
          :src="url as string"
          :alt="name"
          loading="lazy"
          @error="thumbFailed = true"
        />
        <component :is="iconName" v-else class="file-card__icon" :class="{ 'is-folder': isFolder }" />
      </div>
    </template>
    <template #title>
      <span class="file-card__name" :title="name">{{ name }}</span>
    </template>
    <template #meta>
      <AppTag variant="brand" size="small">{{ sourceText }}</AppTag>
      <AppTag v-if="readOnly" variant="neutral" size="small">
        {{ t('fileCenter.readOnlyKnowledge') }}
      </AppTag>
      <AppTag v-if="inMyAssets" variant="success" size="small">
        {{ t('fileCenter.myAssetsBadge') }}
      </AppTag>
      <AppTag v-else-if="knowledgeCount > 0" variant="info" size="small">
        {{ t('fileCenter.knowledgeBadge') }} {{ knowledgeCount }}
      </AppTag>
      <span v-if="sizeText" class="file-card__meta-text">{{ sizeText }}</span>
      <span v-if="timeText" class="file-card__meta-text">{{ timeText }}</span>
    </template>
    <template v-if="showOps || (showAddToKnowledge && !isFolder && !readOnly)" #actions>
      <AppButton
        v-if="showAddToKnowledge && !isFolder && !readOnly"
        variant="ghost"
        size="mini"
        icon-only
        :title="t('fileCenter.addToKnowledge')"
        data-test="add-to-knowledge"
        @click="emit('add-to-knowledge')"
      >
        <template #icon><icon-book /></template>
      </AppButton>
      <AppButton
        v-if="showOps"
        variant="ghost"
        size="mini"
        icon-only
        :title="t('fileCenter.rename')"
        @click="emit('rename')"
      >
        <template #icon><icon-edit /></template>
      </AppButton>
      <AppButton
        v-if="showOps"
        variant="ghost"
        size="mini"
        icon-only
        :title="t('fileCenter.move')"
        @click="emit('move')"
      >
        <template #icon><icon-relation /></template>
      </AppButton>
      <AppButton
        v-if="showOps"
        variant="ghost"
        size="mini"
        icon-only
        status="danger"
        :title="t('fileCenter.delete')"
        @click="emit('delete')"
      >
        <template #icon><icon-delete /></template>
      </AppButton>
    </template>
  </AppCard>
</template>

<style scoped>
.file-card__media {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  aspect-ratio: 4 / 3;
}

.file-card__media img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.file-card__icon {
  font-size: 34px;
  color: var(--aicss-muted);
}

.file-card__meta-text {
  font-size: 11px;
  color: var(--aicss-muted);
}

.file-card__icon.is-folder {
  color: var(--aicss-accent);
}

.file-card__name {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
