<script setup lang="ts">
/**
 * 小钰符号（玉环）：子代理/任务卡片的状态徽标。
 *
 * 为什么不用通用机器人图标：子代理是「小钰分出去的一缕心神」，用玉环表达
 * 完整/运转/等人/断裂/收束五种状态，比换个颜色的机器人脸更能让用户记住
 * 「这是小钰在并行干活」。颜色只跟随父级 currentColor（卡片 tone 已决定
 * 品牌色），符号本身不加第二套配色。
 */
import { computed } from 'vue'
import {
  normalizeXiaoyuMarkStatus,
  xiaoyuRingDash,
  xiaoyuShowsCore,
} from '@/shared/views/xiaoyu-mark'

const props = withDefaults(
  defineProps<{
    /** 任意卡片状态（queued/completed/needs_attention… 会被归一化） */
    status?: string
    /** 像素尺寸（宽度=高度） */
    size?: number
  }>(),
  { status: 'pending', size: 16 },
)

const normalized = computed(() => normalizeXiaoyuMarkStatus(props.status))
const ringDash = computed(() => xiaoyuRingDash(normalized.value))
const showsCore = computed(() => xiaoyuShowsCore(normalized.value))
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    :class="['xiaoyu-mark', `is-${normalized}`]"
    aria-hidden="true"
    data-test="xiaoyu-mark"
  >
    <!-- 玉环外圈：缺口/虚线/实线由状态决定 -->
    <circle
      cx="12"
      cy="12"
      r="8.5"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      :stroke-dasharray="ringDash"
      opacity="0.92"
    />
    <!-- 运转：一段圆弧沿环旋转（唯一动效，running 才出现） -->
    <circle
      v-if="normalized === 'running'"
      class="xiaoyu-mark__arc"
      cx="12"
      cy="12"
      r="8.5"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-dasharray="14 40"
    />
    <!-- 中心：已成事一点 / 等人时呼吸 -->
    <circle
      v-if="showsCore"
      class="xiaoyu-mark__core"
      cx="12"
      cy="12"
      r="2.4"
      fill="currentColor"
    />
  </svg>
</template>

<style scoped>
.xiaoyu-mark {
  display: inline-block;
  flex: none;
  vertical-align: middle;
  overflow: visible;
}

.xiaoyu-mark.is-cancelled {
  opacity: 0.55;
}

.xiaoyu-mark.is-running .xiaoyu-mark__arc {
  transform-origin: 12px 12px;
  animation: xiaoyu-arc 1.15s linear infinite;
}

.xiaoyu-mark.is-pending .xiaoyu-mark__core {
  transform-origin: 12px 12px;
  animation: xiaoyu-pulse 1.8s ease-in-out infinite;
}

@keyframes xiaoyu-arc {
  from {
    transform: rotate(0deg);
  }
  to {
    transform: rotate(360deg);
  }
}

@keyframes xiaoyu-pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.8);
  }
  50% {
    opacity: 1;
    transform: scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .xiaoyu-mark.is-running .xiaoyu-mark__arc,
  .xiaoyu-mark.is-pending .xiaoyu-mark__core {
    animation: none;
  }
}
</style>
