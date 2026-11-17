<template>
  <header class="m2-top" :class="{ 'm2-top--plain': plain }">
    <button
      v-if="back"
      type="button"
      class="m2-back"
      :aria-label="t('mobile.common.back')"
      @click="goBack"
    >
      <icon-left />
    </button>
    <h1 v-if="title" class="m2-top__title">{{ title }}</h1>
    <slot />
    <div class="m2-top__right">
      <slot name="right" />
    </div>
  </header>
</template>

<script setup lang="ts">
/** 统一移动端二级页顶栏：返回 + 标题 + 右侧动作（单一实现，页面不再各写一套）。 */
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'

const props = withDefaults(
  defineProps<{
    title?: string
    back?: boolean
    /** 指定返回目标；缺省 router.back()，直接深链打开时回落到首屏。 */
    backTo?: string
    plain?: boolean
  }>(),
  {
    title: '',
    back: true,
    backTo: '',
    plain: false,
  },
)

const router = useRouter()
const { t } = useI18n()

const goBack = () => {
  const fallback = props.backTo || '/m/home'
  if (window.history.length > 1) {
    router.back()
    return
  }
  void router.replace(fallback)
}
</script>
