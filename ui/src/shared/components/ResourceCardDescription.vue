<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

withDefaults(defineProps<{
  text?: string
  fallback?: string
}>(), {
  text: '',
  fallback: '',
})
const { t } = useI18n()
</script>

<template>
  <div class="text-sm text-gray-600 h-[60px] overflow-hidden">
    <MarkdownContent
      :content="text"
      variant="compact"
      :empty-text="fallback || t('chat.resource.noDescription')"
    />
  </div>
</template>
