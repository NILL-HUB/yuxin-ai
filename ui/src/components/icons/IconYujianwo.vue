<template>
  <!-- full：仅环形图标（无文字），用于收起态与登录页 hero -->
  <img
    v-if="type === 'full'"
    :src="ringImage"
    :width="size"
    :height="size"
    :class="className"
    alt=""
    aria-hidden="true"
  />

  <!--
    character：环形图标 + 品牌名文本（侧边栏展开态）。

    历史问题：该形态原先用的是**位图**（`xiaoyu_character.png`），图里画着旧品牌字
    "OPENAGENT"——代码里搜不到、改不动，导致左上角长期显示旧品牌名。改为
    「图标 + 文本」后，品牌名取自 `@/config/brand` 的 `YUJIANWO_BRAND_NAME`
    （全站品牌名的**单一事实源**，登录页/首页/会话弹窗同源），换名只改常量，
    不会再留下画死在图片里的旧字。
  -->
  <span v-else :class="['inline-flex items-center', className]">
    <img :src="ringImage" :width="size" :height="size" alt="" aria-hidden="true" class="shrink-0" />
    <span class="brand-wordmark" :style="{ fontSize: `${wordmarkSize}px` }">{{ brandName }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import ringImage from '@/assets/images/xiaoyu.png'
import { YUJIANWO_BRAND_NAME } from '@/config/brand'

interface Props {
  /** character 为「图标 + 品牌名」，full 为纯环形图标 */
  type?: 'character' | 'full'
  /** 环形图标的边长（px）；文字按比例跟随 */
  size?: number
  className?: string
}

const props = withDefaults(defineProps<Props>(), {
  type: 'full',
  size: 24,
  className: '',
})

const brandName = YUJIANWO_BRAND_NAME

/** 文字大小跟随图标：0.62 倍接近原位图（环形 28px / 字高约 17px）的视觉比例 */
const wordmarkSize = computed(() => Math.max(11, Math.round(props.size * 0.62)))
</script>

<style scoped>
.brand-wordmark {
  margin-left: 0.5em;
  font-weight: 700;
  letter-spacing: 0.02em;
  line-height: 1;
  color: var(--aicss-accent-text, currentColor);
  white-space: nowrap;
}
</style>
