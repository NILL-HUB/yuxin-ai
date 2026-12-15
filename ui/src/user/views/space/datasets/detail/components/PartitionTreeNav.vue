<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { createPartition, deletePartition, getPartitions } from '@/shared/services/knowledge-base'
import { getErrorMessage } from '@/shared/utils/error'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'

const props = defineProps<{ knowledgeBaseId: string }>()
const emit = defineEmits<{ (e: 'select', partitionId: string): void }>()
const { t } = useI18n()

type PartitionNode = {
  id: string
  name: string
  partition_key: string
  parent_id: string
  sort_order: number
}

const treeData = ref<PartitionNode[]>([])
const selectedKey = ref('')

// 两级分区：一级平铺为根，子分区缩进在其父节点之后
const displayList = computed<Array<PartitionNode & { depth: number }>>(() => {
  const nodes = treeData.value
  const ordered: Array<PartitionNode & { depth: number }> = []
  const seen = new Set<string>()
  for (const n of nodes) {
    if (!n.parent_id) {
      ordered.push({ ...n, depth: 0 })
      seen.add(n.id)
      for (const c of nodes) {
        if (c.parent_id === n.id) {
          ordered.push({ ...c, depth: 1 })
          seen.add(c.id)
        }
      }
    }
  }
  for (const c of nodes) {
    if (c.parent_id && !seen.has(c.id)) {
      ordered.push({ ...c, depth: 1 })
    }
  }
  return ordered
})

const newPartitionName = ref('')
const creating = ref(false)
const deleteTarget = ref<PartitionNode | null>(null)
const deleting = ref(false)

const reloadPartitions = async () => {
  try {
    const resp = await getPartitions(props.knowledgeBaseId)
    treeData.value = (resp.data || []) as PartitionNode[]
  } catch {
    treeData.value = []
  }
}

onMounted(reloadPartitions)

const handleCreate = async () => {
  const name = newPartitionName.value.trim()
  if (!name) return
  creating.value = true
  try {
    await createPartition(props.knowledgeBaseId, { name })
    newPartitionName.value = ''
    await reloadPartitions()
    Message.success(t('space.datasets.detail.partitions.createSuccess'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.partitions.createFailed')))
  } finally {
    creating.value = false
  }
}

const confirmDelete = async () => {
  const target = deleteTarget.value
  if (!target) return
  deleting.value = true
  try {
    await deletePartition(props.knowledgeBaseId, target.id)
    deleteTarget.value = null
    await reloadPartitions()
    if (selectedKey.value === target.id) selectAll()
    Message.success(t('space.datasets.detail.partitions.deleteSuccess'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.partitions.deleteFailed')))
  } finally {
    deleting.value = false
  }
}

const selectAll = () => {
  selectedKey.value = ''
  emit('select', '')
}

const selectPartition = (node: PartitionNode) => {
  selectedKey.value = node.id
  emit('select', node.id)
}
</script>

<template>
  <div class="flex flex-col gap-1 p-2">
    <p class="px-3 pt-2 pb-1 text-xs font-semibold text-muted">
      {{ t('space.datasets.detail.partitions.title') }}
    </p>
    <button
      data-test="nav-all"
      type="button"
      class="rounded-lg px-3 py-2 text-left text-sm transition"
      :class="selectedKey === '' ? 'bg-brand-soft text-brand-text' : 'text-text-2 hover:bg-surface-2'"
      @click="selectAll"
    >
      {{ t('space.datasets.detail.partitions.all') }}
    </button>
    <div
      v-for="node in displayList"
      :key="node.id"
      class="group flex items-center gap-1"
      :class="node.depth > 0 ? 'pl-4' : ''"
    >
      <button
        :data-test="`nav-partition-${node.id}`"
        type="button"
        class="flex-1 rounded-lg px-3 py-2 text-left text-sm transition"
        :class="selectedKey === node.id ? 'bg-brand-soft text-brand-text' : 'text-text-2 hover:bg-surface-2'"
        @click="selectPartition(node)"
      >
        {{ node.name }}
      </button>
      <button
        type="button"
        class="rounded p-1 text-xs text-muted opacity-0 transition hover:text-danger-text group-hover:opacity-100"
        :aria-label="t('space.datasets.detail.partitions.delete')"
        @click.stop="deleteTarget = node"
      >
        ×
      </button>
    </div>
  </div>

  <div class="mt-3 space-y-2 border-t border-border-c px-2 pt-3">
    <div class="flex gap-1">
      <a-input
        v-model="newPartitionName"
        size="mini"
        :placeholder="t('space.datasets.detail.partitions.createPlaceholder')"
        @press-enter="handleCreate"
      />
      <a-button size="mini" :loading="creating" @click="handleCreate">
        {{ t('space.datasets.detail.partitions.create') }}
      </a-button>
    </div>
  </div>

  <AppConfirmModal
    :visible="deleteTarget !== null"
    :title="t('space.datasets.detail.partitions.delete')"
    :message="t('space.datasets.detail.partitions.deleteConfirm')"
    :target="deleteTarget?.name || ''"
    :confirm-text="t('space.datasets.detail.partitions.delete')"
    confirm-variant="danger"
    :loading="deleting"
    @update:visible="(value: boolean) => !value && (deleteTarget = null)"
    @confirm="confirmDelete"
  />
</template>