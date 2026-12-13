<template>
  <Teleport to="body">
    <div v-if="visible" class="ios-sheet-mask" @click.self="close">
      <div class="ios-sheet" role="dialog" aria-modal="true">
        <div class="ios-sheet__grabber" aria-hidden="true" />
        <div class="ios-sheet__head">
          <span class="ios-sheet__title">{{ title }}</span>
          <button type="button" class="ios-sheet__cancel" @click="close">{{ cancelText }}</button>
        </div>
        <div class="ios-sheet__body">
          <slot />
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/** iOS 底部 Sheet：遮罩 + 抓手 + 标题 + 取消；v-model:visible 控制。 */
import { useI18n } from 'vue-i18n'

withDefaults(defineProps<{ visible: boolean; title?: string }>(), { title: '' })
const emit = defineEmits<{ (e: 'update:visible', value: boolean): void }>()
const { t } = useI18n()
const cancelText = t('common.actions.cancel')

const close = () => emit('update:visible', false)
</script>
