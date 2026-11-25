<script setup lang="ts">
/**
 * 弹窗外壳基座：统一的弹窗容器与底部操作区（取消 / 确认 + loading / 危险变体）。
 *
 * 内容经默认插槽传入；确认类弹窗（AppConfirmModal）与表单/选择类弹窗均基于本基座，
 * 避免各页面重复实现 footer 按钮区与文案默认值。
 */
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'

withDefaults(
  defineProps<{
    visible: boolean
    title?: string
    cancelText?: string
    confirmText?: string
    confirmVariant?: 'primary' | 'danger'
    loading?: boolean
    /** 隐藏底部操作区（纯展示弹窗） */
    hideFooter?: boolean
    width?: number | string
    /**
     * 关闭即销毁内容。默认 false（保留表单草稿）；
     * 选择类/一次交互弹窗应开 true——隐藏后的按钮仍可被 Tab 聚焦、被读屏朗读
     * （2026-11-25 前端 QC：「立即发送（打断）」在零高度弹窗里仍可聚焦）。
     */
    unmountOnClose?: boolean
  }>(),
  {
    title: '',
    cancelText: '',
    confirmText: '',
    confirmVariant: 'primary',
    loading: false,
    hideFooter: false,
    width: undefined,
    unmountOnClose: false,
  },
)

const emit = defineEmits<{ (e: 'update:visible', value: boolean): void; (e: 'confirm'): void }>()

const { t } = useI18n()

const close = () => emit('update:visible', false)
</script>

<template>
  <a-modal
    :visible="visible"
    :title="title"
    :footer="false"
    :width="width"
    :unmount-on-close="unmountOnClose"
    @cancel="close"
  >
    <slot />
    <div v-if="!hideFooter" class="app-modal__footer">
      <AppButton variant="text" @click="close">
        {{ cancelText || t('common.cancel') }}
      </AppButton>
      <AppButton :variant="confirmVariant" :loading="loading" @click="emit('confirm')">
        {{ confirmText || t('common.actions.confirm') }}
      </AppButton>
    </div>
  </a-modal>
</template>

<style scoped>
.app-modal__footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}
</style>
