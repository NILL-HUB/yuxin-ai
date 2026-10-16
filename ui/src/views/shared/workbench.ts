/**
 * 工作台（右侧通用面板）状态：单例响应式，供任意入口打开/关闭作业面。
 *
 * 设计（2026-10-15 与用户确认）：
 * - 工作台是**通用容器**，所有「大型可视化作业」都在上面展示（出片草稿 / 文件预览 /
 *   图片查看与编辑 / 以及后续的图文卡片、发布实时画面等）；
 * - 打开协议与对话内 `user_action` 同一条机制：「工具声明 → 进度载荷 → 前端渲染」——
 *   工具结果含 `workbench={type,id,...}` 时，前端在**终态**自动打开对应作业面；
 * - 同作业面幂等：同一 type:id 已打开时不重开（只更新数据），避免流式期间抖动。
 */
import { reactive } from 'vue'

export type WorkbenchPayload = {
  /** 作业面类型（registry 键）：video_draft / video_draft_list / file / image / image_edit */
  type: string
  /** 作业面主键（草稿 id / 文档 id 等） */
  id?: string
  /** 顶栏标题（缺省用 registry 默认标题） */
  title?: string
  /** 文件/图片预览：可访问地址（签名 URL 或本地存储路由） */
  url?: string
  /** 文件/图片预览：文件名与扩展名 */
  name?: string
  extension?: string
  /** 文档 ID（file / image / image_edit 作业面用它拉取与保存） */
  document_id?: string
  /** 文档所属知识库（document_id 直接预览时必填；有 url 时可省） */
  knowledge_base_id?: string
  /** 多图浏览（图片作业面）：[{url, name, document_id?}]；缺省为单图模式 */
  items?: Array<{ url?: string; name?: string; document_id?: string }>
}

export const workbenchState = reactive({
  open: false,
  payload: null as WorkbenchPayload | null,
  /** 已处理过的作业面键（type:id），用于「同作业面幂等」 */
  activeKey: '',
})

const keyOf = (payload: WorkbenchPayload) =>
  `${String(payload.type || '')}:${String(payload.id || payload.document_id || '')}`

/** 打开（或更新）工作台到指定作业面。 */
export const openWorkbench = (payload: WorkbenchPayload | null | undefined) => {
  if (!payload || !String(payload.type || '').trim()) return
  workbenchState.payload = { ...payload }
  workbenchState.activeKey = keyOf(payload)
  workbenchState.open = true
}

export const closeWorkbench = () => {
  workbenchState.open = false
}

/**
 * 工作台「首页」作业面：最近草稿列表。
 *
 * 为什么需要（2026-10-16 用户实测反馈）：工作台此前只有「工具声明 → 自动打开」一条
 * 入口，payload 又是内存态——刷新页面 / 从未触发过草稿时，右侧**连入口都不存在**
 * （web 与桌面端共用同一 UI，两端都复现）。常驻入口在无作业面可恢复时打开本页。
 */
export const openWorkbenchHome = () => {
  openWorkbench({ type: 'video_draft_list' })
}

/**
 * 消费进度载荷里的 `workbench` 声明（chat 流事件处调用）。
 *
 * 规则：仅终态（success/error）打开；同作业面已打开时静默跳过（不抖动）。
 */
export const consumeWorkbenchDeclaration = (
  workbench: unknown,
  status: unknown,
) => {
  if (!workbench || typeof workbench !== 'object' || Array.isArray(workbench)) return
  const candidate = workbench as Record<string, unknown>
  const type = String(candidate.type || '').trim()
  if (!type) return
  if (String(status || '').trim() === 'running') return
  const payload: WorkbenchPayload = {
    type,
    id: String(candidate.id || '').trim(),
    title: String(candidate.title || '').trim(),
    url: String(candidate.url || '').trim(),
    name: String(candidate.name || '').trim(),
    extension: String(candidate.extension || '').trim(),
    document_id: String(candidate.document_id || '').trim(),
  }
  if (workbenchState.open && workbenchState.activeKey === keyOf(payload)) return
  openWorkbench(payload)
}
