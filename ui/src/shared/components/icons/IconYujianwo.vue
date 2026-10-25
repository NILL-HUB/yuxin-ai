<template>
  <!-- full：仅篆印图标（无文字），用于收起态与登录页 hero -->
  <img
    v-if="type === 'full'"
    :src="sealImage"
    :width="size"
    :height="size"
    :class="className"
    alt=""
    aria-hidden="true"
  />

  <!--
    character：篆印图标 + 品牌名文本（侧边栏展开态）。

    历史问题：该形态原先用的是**位图**（`xiaoyu_character.png`），图里画着旧品牌字
    "OPENAGENT"——代码里搜不到、改不动，导致左上角长期显示旧品牌名。现在图标是
    矢量篆印（`yujianwo-seal.svg`），品牌名取自 `@/shared/config/brand` 的
    `YUJIANWO_BRAND_NAME`（全站品牌名**单一事实源**），换名只改常量。
  -->
  <span v-else :class="['inline-flex items-center', className]">
    <img :src="sealImage" :width="size" :height="size" alt="" aria-hidden="true" class="shrink-0" />
    <span class="brand-wordmark" :style="{ fontSize: `${wordmarkSize}px` }">{{ brandName }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
// 图纸案源：desktop/assets/brand/logo-seal.svg（标准朱文）；改母版后同步复制到此处。
import sealImage from '@/shared/assets/images/yujianwo-seal.svg'
import { YUJIANWO_BRAND_NAME } from '@/shared/config/brand'

interface Props {
  /** character 为「篆印 + 品牌名」，full 为纯篆印图标 */
  type?: 'character' | 'full'
  /** 篆印图标的边长（px）；文字按比例跟随 */
  size?: number
  className?: string
}

const props = withDefaults(defineProps<Props>(), {
  type: 'full',
  size: 24,
  className: '',
})

const brandName = YUJIANWO_BRAND_NAME

/** 文字大小跟随图标：0.62 倍接近原侧边栏（图标 28px / 字高约 17px）的视觉比例 */
const wordmarkSize = computed(() => Math.max(11, Math.round(props.size * 0.62)))
</script>

<style scoped>
.brand-wordmark {
  margin-left: 0.5em;
  font-weight: 700;
  letter-spacing: 0.02em;
  line-height: 1;
  /* 朱砂印旁用墨色字，避免与主题的粉紫强调色冲突 */
  color: var(--aicss-text, currentColor);
  white-space: nowrap;
}
</style>
