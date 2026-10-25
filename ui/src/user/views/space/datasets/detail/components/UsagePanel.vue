<script setup lang="ts">
import { onMounted } from 'vue'

import StorageUsageCard from '@/shared/components/StorageUsageCard.vue'
import { useStorageUsage } from '@/shared/hooks/use-storage-usage'
import { resolveUpgradeUrl } from '@/shared/services/storage-usage'

const { usage, loading, failed, refresh } = useStorageUsage()

const goUpgrade = () => {
  window.location.href = resolveUpgradeUrl()
}

onMounted(refresh)
</script>

<template>
  <StorageUsageCard
    variant="panel"
    :usage="usage"
    :loading="loading"
    :failed="failed"
    @refresh="refresh"
    @upgrade="goUpgrade"
  />
</template>
