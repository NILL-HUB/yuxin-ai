// 记忆图谱前端类型定义

// 记忆节点
// 可读标识按节点类型取：情景（episode）用 content，实体（entity）用 name/summary
// ——实体节点**没有** content 属性，只用 content 渲染会得到空节点（历史缺陷）。
export type MemoryNode = {
  id: string
  /** 历史 agent_curated 节点只写 node_id；图谱交互兜底用 */
  node_id?: string
  memory_type: string
  content: string
  /** 实体节点的名称（如 "GPT"、"杭州"）；情景节点为空 */
  name?: string
  /** 实体节点的简要描述 */
  summary?: string
  /** 实体的业务类型（如 "产品"、"人物"、"地点"） */
  type?: string
  confidence: number
  /** 0-1 权重；缺失语义为"未衰减"（服务端兜底 1.0） */
  weight: number
  tier: 'HOT' | 'WARM' | 'COLD'
  is_active: boolean
  created_at: string
  last_accessed_at?: string
  source_conversation_id?: string
  metadata?: Record<string, unknown>
}

// 记忆边
export type MemoryEdge = {
  source: string
  target: string
  type: string
  weight: number
}

// 聚类摘要
export type MemoryCluster = {
  memory_type: string
  node_count: number
  last_updated_at: string
}

// 图谱总览数据
export type MemoryGraphData = {
  user_id: string
  clusters: MemoryCluster[]
  total_nodes: number
}

// 聚类子图
export type ClusterSubgraph = {
  nodes: MemoryNode[]
  edges: MemoryEdge[]
  truncated: boolean
}

// 关联节点
// 除 id 外必须带可读标识，否则 UI 只能显示 UUID 片段（用户看到的是"看不懂的 id"）
export type RelatedNode = {
  node_id: string
  weight: number
  relation: string
  name?: string
  summary?: string
  content?: string
  memory_type?: string
}

// 记忆详情
// 情景（episode）读 content；实体（entity）读 name/summary/entity_type
export type MemoryDetail = {
  memory_id: string
  content: string
  /** 内容为机密记忆（未授权时 content 是打码预览） */
  has_confidential?: boolean
  /** 实体节点名称；情景节点为空 */
  name?: string
  /** 实体节点描述 */
  summary?: string
  /** 实体业务类型（如 "产品"、"地点"） */
  entity_type?: string
  memory_type?: string
  confidence?: number
  source_conversation_id?: string
  created_at?: string
  last_accessed_at?: string
  /** 0-1 权重；服务端兜底 1.0 */
  weight?: number
  tier?: string
  related: RelatedNode[]
}

// 技能状态
export type SkillStatus = 'candidate' | 'emerging' | 'active' | 'stale' | 'deprecated'

// 技能信息
export type SkillInfo = {
  skill_id?: string
  name: string
  description?: string
  template?: string
  parameters?: Array<{ name: string; type: string; description: string }>
  status: SkillStatus
  maturity?: number
  use_count?: number
  frequency?: number
  first_seen_at?: string
  last_used_at?: string
  last_updated_at?: string
  cached?: boolean
}

// 技能列表响应
export type SkillListResponse = {
  user_id: string
  skills: SkillInfo[]
  total: number
}

// 记忆写入请求
export type MemoryWriteReq = {
  content: string
  memory_type?: string
}

// 记忆写入响应
export type MemoryWriteResp = {
  status: string
  memory_id: string | null
  created_at: string
  score: number
  entity_count: number | null
  edge_count: number | null
  vector_id: string | null
}

// 记忆检索请求
export type MemoryRetrieveReq = {
  query: string
  top_k?: number
  time_range_days?: number
  budget_tokens?: number
}

// 检索结果项
export type RetrievalResultItem = {
  memory_id?: string
  content: string
  memory_type?: string
  score?: number
  weight?: number
  source?: string
}

// 记忆检索响应
export type MemoryRetrieveResp = {
  results: RetrievalResultItem[]
  summary: string | null
  intent: string | null
  retrieval_path: string
  latency_ms: number
}

// 记忆 Digest 响应
export type MemoryDigestResp = {
  user_id: string
  digest: string
  cached: boolean
}

// 巩固响应
export type ConsolidationResp = {
  user_id: string
  success: boolean
  total_items: number
  phase_results: Record<string, unknown>
  errors: string[]
  task_id: string | null
}

// 编辑记忆响应
export type EditMemoryResp = {
  success: boolean
  new_memory_id?: string
  error?: string
}

// 删除记忆响应
export type DeleteMemoryResp = {
  deleted: boolean
}

// 降权响应
export type DecayMemoryResp = {
  memory_id: string
  new_weight: number
}

// 健康检查响应
export type MemoryHealth = {
  status: string
  version: string
  neo4j: string
  pgvector: string
  redis: string
  uptime_seconds: number
}

// 记忆时间线（按天聚合日记；用户侧「最近我做了什么」的回看入口）
export interface MemoryTimelineItem {
  memory_id: string
  content: string
  created_at: string | null
  digest_kind: string
  period_start?: string | null
  period_end?: string | null
}

export interface MemoryTimelineDay {
  date: string
  /** 当天的 daily 摘要；没有摘要时只列 raw 流水 */
  summary: MemoryTimelineItem | null
  /** 当天 raw 流水 */
  items: MemoryTimelineItem[]
  total: number
}

export interface MemoryTimelineResp {
  days: MemoryTimelineDay[]
  /** weekly / monthly 摘要（跨天，单独一节「阶段回顾」） */
  periods: MemoryTimelineItem[]
  total: number
}
