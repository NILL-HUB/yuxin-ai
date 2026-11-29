<script setup lang="ts">
/**
 * 站点备案页脚（ICP 备案 + 公安备案）——**三端首屏唯一实现**。
 *
 * 使用场景：用户端登录/注册页、移动端登录与「我的」、管理端登录页、用户首页页脚。
 * 数据与拼装规则全在 `use-site-filing`（单一权威），这里只负责渲染与排版。
 *
 * 变体（variant）：
 * - `inline`：单行紧凑（首页/侧边栏底部），字号最小；
 * - `block`：居中两行（登录页卡片下方），移动端友好。
 */
import FilingIcon from '@/shared/assets/images/FilingIcon.png'
import { useSiteFiling } from '@/shared/hooks/use-site-filing'

withDefaults(
  defineProps<{
    variant?: 'inline' | 'block'
    /** 浅色底（登录页白卡）用 muted；深色底（管理端侧边栏）用 inherit */
    tone?: 'muted' | 'inherit'
  }>(),
  { variant: 'inline', tone: 'muted' },
)

const { filing, icpText, publicSecurityText } = useSiteFiling()
</script>

<template>
  <div
    class="site-filing"
    :class="[`is-${variant}`, `tone-${tone}`]"
    data-test="site-filing"
  >
    <a
      :href="filing.icp_url"
      target="_blank"
      rel="noopener noreferrer"
      class="filing-link"
      data-test="site-filing-icp"
    >
      {{ icpText }}
    </a>
    <a
      :href="filing.public_security_url"
      target="_blank"
      rel="noopener noreferrer"
      class="filing-link"
      data-test="site-filing-police"
    >
      <img :src="FilingIcon" :alt="filing.public_security_label" class="filing-icon" />
      <span>{{ publicSecurityText }}</span>
    </a>
  </div>
</template>

<style scoped>
.site-filing {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  row-gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
  line-height: 1.4;
  min-width: 0;
}
.site-filing.is-block {
  flex-direction: column;
  gap: 6px;
}
.filing-link {
  display: inline-flex;
  align-items: center;
  white-space: nowrap;
  transition: opacity 0.15s ease;
  color: inherit;
  text-decoration: none;
}
.filing-link:hover {
  opacity: 0.75;
}
.filing-icon {
  width: 12px;
  height: 12px;
  margin-right: 3px;
  display: block;
  flex: none;
}
.tone-muted {
  color: var(--aicss-muted, #86909c);
}
.tone-inherit {
  color: inherit;
  opacity: 0.85;
}
</style>
