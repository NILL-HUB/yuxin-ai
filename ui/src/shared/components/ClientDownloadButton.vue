<script setup lang="ts">
/**
 * 客户端下载入口（共用）：用户端/管理端侧边栏、登录页、Widget。
 *
 * 可见性由公开接口 `GET /client-downloads` 决定：总开关关闭、后台未配置任何
 * 安装包、或接口不可用时整体不渲染，避免死按钮。
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import ClientDownloadDialog from '@/shared/components/ClientDownloadDialog.vue'
import { getClientDownloads, type ClientDownloads } from '@/shared/services/client-downloads'
import { isNativeApp } from '@/shared/utils/native-bridge'
import { isDesktopClient } from '@/shared/config'

const props = withDefaults(
  defineProps<{
    /**
     * sidebar：侧边栏入口；link：Widget/嵌入处的轻量文字入口；
     * block：登录页等需要明确「按钮感」的场景（描边按钮，移动端占满一行）。
     */
    variant?: 'sidebar' | 'link' | 'block'
    /** 侧边栏收起态：只显示图标 */
    collapsed?: boolean
  }>(),
  { variant: 'sidebar', collapsed: false },
)

const { t } = useI18n()

const data = ref<ClientDownloads | null>(null)
const visible = ref(false)

const hasAvailable = computed(() => {
  // 原生壳（Capacitor Android/iOS）内不展示下载入口：用户已经在 App 里，
  // 再提供「下载 App」既无意义也可能引导去装重复的包（2026-11-29 实机反馈）。
  // 桌面客户端同理（Electron 壳内也不需要再下载桌面端）。
  if (isNativeApp() || isDesktopClient()) return false
  const value = data.value
  if (!value?.enabled) return false
  return Boolean(value.desktop.available || value.android.available)
})
const showLabel = computed(() => !(props.variant === 'sidebar' && props.collapsed))

onMounted(async () => {
  try {
    const response = await getClientDownloads()
    data.value = response.data ?? null
  } catch {
    data.value = null
  }
})
</script>

<template>
  <AppButton
    v-if="hasAvailable"
    class="client-download-trigger"
    :class="{
      'client-download-trigger--link': variant === 'link',
      'client-download-trigger--block': variant === 'block',
    }"
    :variant="variant === 'link' ? 'text' : variant === 'block' ? 'outline' : 'ghost'"
    :size="variant === 'link' ? 'mini' : 'small'"
    :icon-only="variant === 'sidebar' && collapsed"
    :title="t('downloads.button')"
    @click="visible = true"
  >
    <template #icon>
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M12 3v10" />
        <path d="m8 9 4 4 4-4" />
        <path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" />
      </svg>
    </template>
    <span v-if="showLabel">{{ t('downloads.button') }}</span>
  </AppButton>

  <ClientDownloadDialog v-model:visible="visible" :data="data" />
</template>

<style scoped>
.client-download-trigger {
  display: inline-flex;
  width: 100%;
  justify-content: flex-start;
  color: var(--aicss-muted);
}

.client-download-trigger:hover {
  color: var(--aicss-text);
}

.client-download-trigger--link {
  width: auto;
  justify-content: center;
}

/* block：描边按钮，桌面端自适应宽度、移动端占满一行（登录页底部用） */
.client-download-trigger--block {
  width: auto;
  justify-content: center;
  gap: 6px;
  color: var(--aicss-text);
}

@media (max-width: 768px) {
  .client-download-trigger--block {
    width: 100%;
    justify-content: center;
  }
}

/* 收起态：圆形图标位不拉伸 */
.client-download-trigger.app-button--icon-only {
  width: auto;
}
</style>
