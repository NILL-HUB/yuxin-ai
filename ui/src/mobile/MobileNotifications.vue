<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <h1 class="m-page__title">{{ t('mobile.notifications.title') }}</h1>
      <button type="button" class="m-iconbtn" :aria-label="t('mobile.common.refresh')" @click="load">
        <icon-refresh />
      </button>
    </header>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <!-- 卡片内的摘要是块级容器（PlainTextBlock），不能放在 <button> 里；
           用可聚焦容器保持点击与键盘行为一致 -->
      <div
        v-for="item in items"
        :key="item.id"
        role="button"
        tabindex="0"
        class="m-notify"
        @click="openApproval(item)"
        @keydown.enter.prevent="openApproval(item)"
        @keydown.space.prevent="openApproval(item)"
      >
        <span class="m-notify__ico"><icon-check-circle /></span>
        <span class="m-notify__main">
          <span class="m-notify__title">
            {{ t('mobile.notifications.approvalTitle', { tool: item.tool_name }) }}
          </span>
          <PlainTextBlock
            class="m-notify__sub"
            :content="item.execution_summary || item.reason"
            :line-clamp="2"
          />
        </span>
        <span class="m-notify__time">{{ formatTime(item.created_at) }}</span>
      </div>

      <div v-if="!items.length" class="m-empty">
        <icon-notification class="m-empty__icon" />
        <p class="m-empty__title">{{ t('mobile.notifications.empty') }}</p>
        <p class="m-empty__hint">{{ t('mobile.notifications.emptyHint') }}</p>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端通知中心（首期）：接入**待确认的审批**这一现成的待办数据源。
 *
 * 成品完成 / 定时任务结果 / 文件落库等更多事件类型的聚合在落地计划阶段 5
 * 评估（需要服务端事件落库），本页先保证「需要你决策的事」手机端可见可办。
 */
import { inject, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'

const { t } = useI18n()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav } = useMobileShell()

const items = ref<ToolConfirmation[]>([])
const loading = ref(false)

const formatTime = (raw: string) => {
  if (!raw) return ''
  const date = new Date(raw.replace(' ', 'T'))
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const load = async () => {
  loading.value = true
  try {
    const result = await getToolConfirmations({ status: 'pending', page_size: 50 })
    items.value = result.items
  } catch {
    items.value = []
  } finally {
    loading.value = false
  }
}

const openApproval = (item: ToolConfirmation) => {
  // 决策落在审批中心（除确认/取消外还有执行详情与历史）
  void router.push({ path: '/approvals', query: { confirmation_id: item.id } })
}

onMounted(load)
</script>

<style scoped>
.m-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding-bottom: 20px;
}
.m-page__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 6px;
}
.m-page__title { flex: 1; min-width: 0; font-size: 16px; font-weight: 500; margin: 0; padding-left: 2px; }
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }
.m-state { padding: 24px 16px; color: var(--aicss-muted); text-align: center; }

.m-notify {
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  /* 卡片由 <button> 改为可聚焦容器：块级元素不会像 button 那样收缩，
     显式按原视觉宽度（父宽 - 左右 margin）收口 */
  width: calc(100% - 24px);
  box-sizing: border-box;
  margin: 0 12px 8px;
  padding: 11px 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  cursor: pointer;
}
.m-notify:focus-visible {
  outline: 2px solid var(--aicss-accent);
  outline-offset: 2px;
}
.m-notify__ico {
  width: 32px;
  height: 32px;
  border-radius: 999px;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.m-notify__main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.m-notify__title { color: var(--aicss-text); font-size: 13.5px; font-weight: 500; }
.m-notify__sub {
  font-size: 11.5px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.m-notify__time { font-size: 11px; color: var(--aicss-subtle); flex: 0 0 auto; }

.m-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 44px 24px 20px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-empty__icon { font-size: 30px; color: var(--aicss-subtle); }
.m-empty__title { color: var(--aicss-text); margin: 6px 0 0; }
.m-empty__hint { font-size: 12px; margin: 0; line-height: 1.6; }
</style>
