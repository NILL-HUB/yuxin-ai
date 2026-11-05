<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { useI18n } from 'vue-i18n'
import type { ClusterSubgraph, MemoryNode } from '@/shared/models/memory-graph'

const props = defineProps<{
  subgraph: ClusterSubgraph | null
  loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'select-node', nodeId: string): void
}>()

const { t } = useI18n()

const chartContainer = ref<HTMLDivElement | null>(null)
let chartInstance: echarts.ECharts | null = null

// memory_type 对应的颜色（粉色主题系深浅变化，替代原彩虹色）
const TYPE_COLORS: Record<string, string> = {
  profile: '#e91e63',
  preference: '#ec407a',
  relationship: '#d81b60',
  event: '#f06292',
  project: '#ff5c8d',
  secret: '#c2185b',
  entity: '#ad1457',
  episode: '#f48fb1',
  habit: '#ec407a',
  goal: '#d81b60',
  identity: '#e91e63',
  capability: '#ff80ab',
  confidential: '#c2185b',
}

const typeLabel = (type: string) => {
  const key = `memory.memoryType.${type}`
  const translated = t(key)
  return translated === key ? t('memory.memoryType.unknown') : translated
}

// 截断内容显示
const truncateContent = (content: string, maxLen: number = 30) => {
  if (!content) return ''
  return content.length > maxLen ? content.slice(0, maxLen) + '…' : content
}

/**
 * 节点可读标题：按节点类型取字段。
 *
 * 实体节点**没有** `content` 属性（可读信息在 `name`/`summary`），只用
 * `content` 渲染会得到空标签——图谱里"一堆没有名字的节点"正是这么来的；
 * 情景节点反过来只有 `content`。
 */
const nodeTitle = (node: MemoryNode, maxLen: number = 30) => {
  const text = node.name || node.content || node.summary || ''
  return truncateContent(text, maxLen)
}

/** 节点详情正文：实体给"名称：描述"，情景给正文。 */
const nodeBody = (node: MemoryNode) => {
  if (node.memory_type === 'entity' || (!node.content && node.name)) {
    if (node.name && node.summary) return `${node.name}：${node.summary}`
    return node.name || node.summary || ''
  }
  return node.content || node.summary || ''
}

// 构建 ECharts 图谱配置
const buildChartOption = () => {
  if (!props.subgraph || !props.subgraph.nodes) {
    return { series: [{ type: 'graph', data: [], links: [] }] }
  }

  const nodeCount = props.subgraph.nodes.length
  // 节点多时只给权重最高的 12 个显示常驻标签，其余 hover 看 tooltip；
  // 否则 48 个「用户：每天早上…」会糊成一片。
  const topLabelIds = new Set(
    [...props.subgraph.nodes]
      .sort((a, b) => Number(b.weight || 0) - Number(a.weight || 0))
      .slice(0, 12)
      .map((item) => item.id || item.node_id),
  )
  const nodes = props.subgraph.nodes.map((node: MemoryNode) => ({
    // 历史数据兜底：早期 agent_curated 节点只有 node_id，没有 id。
    id: node.id || node.node_id,
    // 实体用 name、情景用 content——只取 content 会让实体节点没有标签
    name: nodeTitle(node),
    // 最小尺寸抬高：力导向布局每次随机，节点过小会导致"点了没点中"的体感（像点不开）
    symbolSize: Math.max(30, Math.min(64, 26 + (node.weight || 0) * 40)),
    itemStyle: {
      color: TYPE_COLORS[node.memory_type] || '#f8bbd0',
      shadowBlur: 6,
      shadowColor: 'rgba(233, 30, 99, 0.25)',
      borderColor: '#fff',
      borderWidth: node.weight && node.weight > 0.7 ? 2 : 1,
    },
    label: {
      show: nodeCount <= 20 || topLabelIds.has(node.id || node.node_id),
      position: 'bottom',
      fontSize: 9,
      color: '#a64b74',
      width: 72,
      overflow: 'truncate',
    },
    rawData: node,
  }))

  const links = (props.subgraph.edges || []).map((edge) => ({
    source: edge.source,
    target: edge.target,
    value: edge.type,
    lineStyle: {
      color: '#c2185b',
      width: Math.max(1.5, (edge.weight || 0) * 3.5),
      opacity: 0.55,
      curveness: 0.1,
    },
  }))

  return {
    tooltip: {
      trigger: 'item',
      backgroundColor: 'rgba(49, 0, 21, 0.92)',
      borderWidth: 0,
      textStyle: { color: '#fff', fontSize: 12 },
      formatter: (params: Record<string, unknown>) => {
        if (params.dataType === 'node') {
          const rawData = (params.data as { rawData?: MemoryNode } | undefined)?.rawData
          if (rawData) {
            const node = rawData as MemoryNode
            const entityType = node.type
              ? `<span style="color:#f8bbd0;font-size:12px;margin-left:6px">${node.type}</span>`
              : ''
            return `<div style="max-width:300px">
              <div style="font-weight:600;margin-bottom:4px;color:#ff9ec5">${typeLabel(node.memory_type)}${entityType}</div>
              <div style="color:#ffe0ec">${nodeBody(node)}</div>
              <div style="color:#f8bbd0;font-size:12px;margin-top:4px">
                weight: ${node.weight?.toFixed(2) ?? '-'} | tier: ${node.tier ?? '-'}
              </div>
            </div>`
          }
        }
        if (params.dataType === 'edge') {
          return String((params.data as { value?: unknown } | undefined)?.value ?? '')
        }
        return ''
      },
    },
    series: [
      {
        type: 'graph',
        layout: 'force',
        roam: true,
        draggable: true,
        // 节点多时默认缩小视图，避免力导向布局把节点甩出画布；
        // 标签在 >30 节点时隐藏，hover/tooltip 仍可看内容。
        zoom: nodes.length > 40 ? 0.55 : nodes.length > 20 ? 0.72 : 0.9,
        label: {
          show: true,
        },
        labelLayout: {
          hideOverlap: true,
        },
        force: {
          repulsion: 200,
          edgeLength: [80, 200],
          gravity: 0.1,
        },
        data: nodes,
        links: links,
        emphasis: {
          focus: 'adjacency',
          lineStyle: {
            width: 4,
          },
          label: {
            show: true,
          },
        },
      },
    ],
  }
}

const initChart = () => {
  if (!chartContainer.value) return
  chartInstance = echarts.init(chartContainer.value)
  chartInstance.setOption(buildChartOption())
  chartInstance.on('click', (params: Record<string, unknown>) => {
    const data = params.data as { id?: string } | undefined
    if (params.dataType === 'node' && data?.id) {
      emit('select-node', data.id)
    }
  })
}

const updateChart = () => {
  if (!chartInstance) {
    initChart()
    return
  }
  chartInstance.setOption(buildChartOption(), true)
}

const handleResize = () => {
  chartInstance?.resize()
}

watch(
  () => props.subgraph,
  () => {
    nextTick(() => updateChart())
  },
  { deep: true },
)

watch(
  () => props.loading,
  () => {
    nextTick(() => updateChart())
  },
)

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  chartInstance?.dispose()
  chartInstance = null
})

// 初始化
nextTick(() => {
  initChart()
  window.addEventListener('resize', handleResize)
})

// 暴露 resize 方法供父组件调用
defineExpose({
  resize: handleResize,
})
</script>

<template>
  <div class="graph-shell relative h-[460px] w-full overflow-hidden border bg-[var(--aicss-bg-subtle)]">
    <div
      v-if="loading"
      class="absolute inset-0 z-10 flex items-center justify-center"
      style="background: rgba(255, 245, 249, 0.6)"
    >
      <a-spin :loading="true" />
    </div>
    <div
      v-if="!loading && (!subgraph || !subgraph.nodes || subgraph.nodes.length === 0)"
      class="absolute inset-0 flex flex-col items-center justify-center text-[var(--aicss-muted)]"
    >
      <icon-bookmark class="mb-3 text-5xl text-[var(--aicss-subtle)]" />
      <p>{{ t('memory.graph.emptySubgraph') }}</p>
    </div>
    <div
      v-if="subgraph?.truncated"
      class="absolute right-3 top-3 z-10 rounded-full bg-[rgba(230,162,60,0.15)] px-3 py-1 text-xs text-[#b3741a]"
    >
      {{ t('memory.graph.truncated') }}
    </div>
    <div ref="chartContainer" class="h-full w-full"></div>
  </div>
</template>
