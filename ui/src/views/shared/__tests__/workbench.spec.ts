/**
 * 工作台 store 单测（打开协议 / 终态幂等 / 空载荷防御）。
 *
 * 协议：工具结果里的 `workbench={type,id,...}` 经进度载荷透传（后端
 * `_extract_workbench` → `build_tool_progress_thought`），前端在**终态**打开。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import {
  closeWorkbench,
  consumeWorkbenchDeclaration,
  openWorkbench,
  openWorkbenchHome,
  workbenchState,
} from '../workbench'

describe('workbench store', () => {
  beforeEach(() => {
    closeWorkbench()
    workbenchState.payload = null
    workbenchState.activeKey = ''
  })

  it('home entry opens the drafts list without any payload', () => {
    // 常驻浮标：无内存态作业面时打开「我的草稿」列表（入口永远可达——
    // 2026-10-16 用户实测反馈：此前刷新页面后连入口都不存在）
    expect(workbenchState.payload).toBeNull()
    openWorkbenchHome()
    expect(workbenchState.open).toBe(true)
    expect(workbenchState.payload?.type).toBe('video_draft_list')
  })

  it('opens with a valid payload', () => {
    openWorkbench({ type: 'video_draft', id: 'd1', title: '抄经短片' })
    expect(workbenchState.open).toBe(true)
    expect(workbenchState.payload?.id).toBe('d1')
    expect(workbenchState.activeKey).toBe('video_draft:d1')
  })

  it('ignores payloads without type', () => {
    openWorkbench({ type: '' })
    openWorkbench(null)
    expect(workbenchState.open).toBe(false)
  })

  it('declaration opens the panel on terminal status', () => {
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd2' }, 'success')
    expect(workbenchState.open).toBe(true)
    expect(workbenchState.payload?.id).toBe('d2')
  })

  it('declaration is ignored while running', () => {
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd3' }, 'running')
    expect(workbenchState.open).toBe(false)
  })

  it('same panel declaration keeps existing payload (idempotent, no re-open churn)', () => {
    openWorkbench({ type: 'file', id: 'x', title: '保留标题' })
    consumeWorkbenchDeclaration({ type: 'file', id: 'x' }, 'success')
    expect(workbenchState.payload?.title).toBe('保留标题')
  })

  it('different panel declaration switches the panel', () => {
    openWorkbench({ type: 'file', id: 'x', title: '文件' })
    consumeWorkbenchDeclaration({ type: 'video_draft', id: 'd9' }, 'success')
    expect(workbenchState.payload?.type).toBe('video_draft')
    expect(workbenchState.payload?.id).toBe('d9')
  })

  it('declaration carries preview fields through', () => {
    consumeWorkbenchDeclaration(
      { type: 'image', document_id: 'doc-1', url: 'https://x/a.png', name: 'a.png', extension: 'png' },
      'success',
    )
    expect(workbenchState.payload?.document_id).toBe('doc-1')
    expect(workbenchState.payload?.url).toBe('https://x/a.png')
    expect(workbenchState.payload?.extension).toBe('png')
  })
})
