import { type BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'
import { privacyHeaders } from '@/shared/stores/privacy'
import type {
  ClusterSubgraph,
  ConsolidationResp,
  DecayMemoryResp,
  DeleteMemoryResp,
  EditMemoryResp,
  MemoryDigestResp,
  MemoryDetail,
  MemoryGraphData,
  MemoryRetrieveReq,
  MemoryRetrieveResp,
  MemoryWriteReq,
  MemoryWriteResp,
  SkillListResponse,
} from '@/shared/models/memory-graph'

// 写入记忆
export const writeMemory = (data: MemoryWriteReq) =>
  post<BaseResponse<MemoryWriteResp>>('/memory/write', { body: data }).then((res) => res.data)

const memoryAuth = () => ({ headers: privacyHeaders('memory') })

// 检索记忆
export const retrieveMemory = (data: MemoryRetrieveReq) =>
  post<BaseResponse<MemoryRetrieveResp>>('/memory/retrieve', {
    body: data,
    ...memoryAuth(),
  }).then((res) => res.data)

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

export const getMemoryTimeline = (days = 14) =>
  get<BaseResponse<MemoryTimelineResp>>('/memory/timeline', {
    params: { days: String(days) },
    ...memoryAuth(),
  }).then((res) => res.data)

// 获取记忆 Digest（默认走缓存；refresh=true 时强制重新生成，仅在用户主动刷新时使用）
export const getMemoryDigest = (userId: string, refresh = false) =>
  get<BaseResponse<MemoryDigestResp>>(`/memory/digest/${userId}`, {
    params: refresh ? { refresh: 'true' } : {},
    ...memoryAuth(),
  }).then((res) => res.data)

// 触发巩固（同步模式）
export const triggerConsolidation = (userId: string) =>
  post<BaseResponse<ConsolidationResp>>(`/memory/consolidate/${userId}`, {
    ...memoryAuth(),
  }).then((res) => res.data)

// 获取记忆图谱聚类视图
export const getMemoryGraph = (userId: string) =>
  get<BaseResponse<MemoryGraphData>>(`/memory/graph/${userId}`, {
    ...memoryAuth(),
  }).then((res) => res.data)

// 获取聚类子图
export const getClusterSubgraph = (userId: string, clusterType: string) =>
  get<BaseResponse<ClusterSubgraph>>(`/memory/graph/${userId}/cluster/${clusterType}`, {
    ...memoryAuth(),
  }).then((res) => res.data)

// 获取单条记忆详情
export const getMemoryDetail = (memoryId: string) =>
  get<BaseResponse<MemoryDetail>>(`/memory/${memoryId}`, {
    ...memoryAuth(),
  }).then((res) => res.data)

// 编辑记忆（创建新版本 + 旧版本失效）
export const editMemory = (memoryId: string, newContent: string) =>
  post<BaseResponse<EditMemoryResp>>(`/memory/${memoryId}/edit`, {
    body: { new_content: newContent },
    ...memoryAuth(),
  }).then((res) => res.data)

// 软删除记忆（进入回收站，可指定留存天数）
export const softDeleteMemory = (memoryId: string, retentionDays?: number) =>
  post<BaseResponse<DeleteMemoryResp>>(`/memory/${memoryId}/soft-delete`, {
    body: retentionDays ? { retention_days: retentionDays } : undefined,
    ...memoryAuth(),
  }).then((res) => res.data)

// 彻底删除记忆
export const hardDeleteMemory = (memoryId: string) =>
  post<BaseResponse<DeleteMemoryResp>>(`/memory/${memoryId}/hard-delete`, {
    ...memoryAuth(),
  }).then((res) => res.data)

// 手动降权
export const decayMemory = (memoryId: string, decayFactor: number, reason?: string) =>
  post<BaseResponse<DecayMemoryResp>>(`/memory/${memoryId}/decay`, {
    body: { decay_factor: decayFactor, reason },
    ...memoryAuth(),
  }).then((res) => res.data)

// 获取技能列表
export const listSkills = (userId: string) =>
  get<BaseResponse<SkillListResponse>>(`/memory/skills/${userId}`, {
    ...memoryAuth(),
  }).then((res) => res.data)

