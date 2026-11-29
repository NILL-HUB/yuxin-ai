<script setup lang="ts">
/**
 * 计费与成本（合并「成本面板」与「计费中心」两个菜单）。
 *
 * 为什么合并（2026-11-30 用户反馈「定位太模糊、似乎重叠」）：
 * 两者都在回答「钱」，但视角不同、数据源也不同——
 *
 * | 视角 | 数据源 | 回答的问题 |
 * |---|---|---|
 * | 调用成本（本页 Tab 1） | `routing_log` | 钱花在哪个档位/入口/Agent 池（**路由调优**） |
 * | 计费明细（本页 Tab 2） | `billing_usage_event` | 谁付了钱、平台赚了多少（**财务对账**） |
 *
 * 分开挂在两个菜单时用户不知道看哪个、且计费页没有任何设计基座；
 * 合并为一页两个 Tab 后，导航只剩一个入口，语义也清楚了。
 *
 * Tab 1 直接复用既有的 `CostDashboardView`（趋势图 + 六维排行 + Token 用量，已成熟），
 * Tab 2 用 `BillingDetailPanel`（重做为 AppCard/AppTable 基座）。
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

import CostDashboardView from '@/admin/views/CostDashboardView.vue'
import BillingDetailPanel from '@/admin/components/BillingDetailPanel.vue'

const { t } = useI18n()

type TabKey = 'cost' | 'billing'
const activeTab = ref<TabKey>('cost')

const tabs: Array<{ key: TabKey; labelKey: string }> = [
  { key: 'cost', labelKey: 'admin.billingCenter.tabs.cost' },
  { key: 'billing', labelKey: 'admin.billingCenter.tabs.billing' },
]
</script>

<template>
  <div class="billing-cost-page">
    <nav class="bc-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        class="bc-tabs__btn"
        :class="{ 'is-on': activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        {{ t(tab.labelKey) }}
      </button>
    </nav>

    <CostDashboardView v-if="activeTab === 'cost'" embedded />
    <BillingDetailPanel v-else />
  </div>
</template>

<style scoped>
.billing-cost-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px 24px;
}
.bc-tabs {
  display: flex;
  gap: 6px;
  padding: 4px;
  border-radius: 10px;
  background: var(--aicss-surface-3);
  width: fit-content;
}
.bc-tabs__btn {
  padding: 7px 18px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.bc-tabs__btn.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font-weight: 600;
  box-shadow: var(--aicss-shadow-sm, 0 1px 2px rgb(0 0 0 / 6%));
}
</style>
