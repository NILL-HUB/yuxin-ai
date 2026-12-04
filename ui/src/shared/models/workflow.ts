/**
 * 工作流组件的数据契约（2026-12-04 收缩后）。
 *
 * 工作流只作为**确定性组件**被 App/Agent 以 `wf_*` 工具调用；独立的
 * 「工作流应用」、图编辑器与执行回放已下线，因此这里只保留管理端
 * 创建/导入/草稿图相关的类型。
 */

// 新增工作流请求
export type CreateWorkflowRequest = {
  name: string
  tool_call_name: string
  icon: string
  description: string
}

// 获取指定工作流图草稿配置
export type GetDraftGraphResponse = {
  data: {
    nodes: Record<string, unknown>[]
    edges: Record<string, unknown>[]
  }
}

// 更新指定工作流图草稿配置
export type UpdateDraftGraphRequest = {
  nodes: Record<string, unknown>[]
  edges: Record<string, unknown>[]
}
