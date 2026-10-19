/**
 * 工作台（右侧通用多功能侧边栏）状态：单例响应式，供任意入口打开/导航作业面。
 *
 * 设计（2026-10-16 重构，参考 ZCode 侧栏模型）：
 * - 工作台是**通用容器**，所有「大型可视化作业」都在上面展示（出片草稿 / 文件预览 /
 *   图片查看与编辑 / 后续的文档·表格·PPT·PDF 预览等）；
 * - **导航栈**：`stack` 末位为当前作业面，长度 >1 时容器头部显示「返回」——
 *   「我的草稿 → 某草稿详情」这类层级导航用 `pushWorkbench` 压栈、`workbenchBack` 弹栈；
 *   工具声明/外部跳转用 `openWorkbench`（**重置栈**，语义是"切到新作业"而非"进入子页"）；
 * - 打开协议与对话内 `user_action` 同一条机制：「工具声明 → 进度载荷 → 前端渲染」——
 *   工具结果含 `workbench={type,id,...}` 时，前端在**终态**自动打开对应作业面；
 * - 同作业面幂等：栈顶已是该 type:id 时不重开（只更新数据），避免流式期间抖动。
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
  /** 文件中心节点 id（文件作业面据此保存编辑；无则不提供编辑） */
  entry_id?: string
  /** 当前上传版本（保存编辑时的 base_version 乐观锁令牌） */
  upload_file_id?: string
  /** 文档 ID（file / image / image_edit 作业面用它拉取与保存） */
  document_id?: string
  /** 文档所属知识库（document_id 直接预览时必填；有 url 时可省） */
  knowledge_base_id?: string
  /** 多图浏览（图片作业面）：[{url, name, document_id?}]；缺省为单图模式 */
  items?: Array<{ url?: string; name?: string; document_id?: string }>
}

export const workbenchState = reactive({
  open: false,
  /** 导航栈：末位为当前作业面；长度 > 1 表示容器头部应显示「返回」 */
  stack: [] as WorkbenchPayload[],
})

const keyOf = (payload: WorkbenchPayload) =>
  `${String(payload.type || '')}:${String(payload.id || payload.document_id || '')}`

/** 当前作业面（栈顶）；栈空返回 null。 */
export const currentWorkbench = (): WorkbenchPayload | null =>
  workbenchState.stack.length > 0
    ? workbenchState.stack[workbenchState.stack.length - 1]
    : null

/** 栈顶作业面键（type:id）——「同作业面不重开」的判据。 */
export const currentWorkbenchKey = (): string => {
  const top = currentWorkbench()
  return top ? keyOf(top) : ''
}

/** 是否可返回（栈深 > 1）。 */
export const canWorkbenchBack = (): boolean => workbenchState.stack.length > 1

/**
 * **切到**指定作业面（重置导航栈）。
 *
 * 适用：工具声明（对话内自动打开）、外部跳转——语义是"展示这个作业"，
 * 不保留来路（用户关掉/再开浮标不会回到上一个作业面）。
 */
export const openWorkbench = (payload: WorkbenchPayload | null | undefined) => {
  if (!payload || !String(payload.type || '').trim()) return
  workbenchState.stack = [{ ...payload }]
  workbenchState.open = true
}

/**
 * **进入**指定作业面（压栈，可返回）。
 *
 * 适用：层级导航——「我的草稿」列表点开某草稿、详情里再进子页（如素材预览）。
 * 栈顶已是同一作业面时不重复压（幂等）。
 */
export const pushWorkbench = (payload: WorkbenchPayload | null | undefined) => {
  if (!payload || !String(payload.type || '').trim()) return
  const item = { ...payload }
  if (workbenchState.open && currentWorkbenchKey() === keyOf(item)) return
  workbenchState.stack = [...workbenchState.stack, item]
  workbenchState.open = true
}

/** 返回上一层（弹栈）；已在栈底（无来路）时关闭工作台。 */
export const workbenchBack = () => {
  if (workbenchState.stack.length > 1) {
    workbenchState.stack = workbenchState.stack.slice(0, -1)
    return
  }
  workbenchState.open = false
}

export const closeWorkbench = () => {
  workbenchState.open = false
}

/**
 * 重新打开工作台（**保留原导航栈**——浮标点击用：与关闭前的层级完全一致，
 * 返回按钮该在还在）。栈为空时返回 false，由调用方决定打开默认页。
 */
export const reopenWorkbench = (): boolean => {
  if (workbenchState.stack.length === 0) return false
  workbenchState.open = true
  return true
}

/**
 * 工作台「首页」作业面：最近草稿列表（常驻入口的落点）。
 *
 * 为什么需要（2026-10-16 用户实测反馈）：工作台此前只有「工具声明 → 自动打开」一条
 * 入口，payload 又是内存态——刷新页面 / 从未触发过草稿时，右侧**连入口都不存在**
 * （web 与桌面端共用同一 UI，两端都复现）。
 */
export const openWorkbenchHome = () => {
  openWorkbench({ type: 'video_draft_list' })
}

/**
 * 消费进度载荷里的 `workbench` 声明（chat 流事件处调用）。
 *
 * 规则：仅终态（success/error）打开；栈顶已是同一作业面时静默跳过（不抖动）。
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
    entry_id: String(candidate.entry_id || '').trim(),
    upload_file_id: String(candidate.upload_file_id || '').trim(),
    document_id: String(candidate.document_id || '').trim(),
  }
  if (workbenchState.open && currentWorkbenchKey() === keyOf(payload)) return
  openWorkbench(payload)
}
