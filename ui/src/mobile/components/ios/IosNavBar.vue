<template>
  <div class="ios-nav-wrap">
    <header class="ios-nav" :class="{ 'ios-nav--plain': plain }">
      <button
        v-if="back"
        type="button"
        class="ios-nav__back"
        :aria-label="t('mobile.common.back')"
        @click="goBack"
      >
        <icon-left />
      </button>
      <h1 v-if="!large && title" class="ios-nav__title">{{ title }}</h1>
      <span v-else class="ios-nav__title" />
      <div class="ios-nav__right">
        <slot name="right" />
      </div>
    </header>
    <h1 v-if="large && title" class="ios-large-title">{{ title }}</h1>
    <p v-if="large && subtitle" class="ios-large-subtitle">{{ subtitle }}</p>
  </div>
</template>

<script setup lang="ts">
/** iOS 导航栏（移动端唯一实现）：44px + 毛玻璃 + 强调色 chevron；large 模式标题落为 Large Title。 */
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'

const props = withDefaults(
  defineProps<{
    title?: string
    /** Large Title 模式：导航栏只留返回与右动作，标题 34px 渲染在下方 */
    large?: boolean
    subtitle?: string
    back?: boolean
    backTo?: string
    plain?: boolean
  }>(),
  { title: '', large: false, subtitle: '', back: true, backTo: '', plain: false },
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
