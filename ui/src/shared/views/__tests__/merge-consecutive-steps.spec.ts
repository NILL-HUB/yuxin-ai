import { describe, it, expect } from 'vitest'
import { mergeConsecutiveSteps } from '@/shared/views/chat-progress'

const mk = (event_id: string, label: string, status = 'success') => ({
  key: event_id,
  position: 0,
  payload: { event_id, tool_label: label, status } as never,
})

describe('mergeConsecutiveSteps', () => {
  it('连续同类工具归并并记录次数', () => {
    const merged = mergeConsecutiveSteps([
      mk('1', '查看知识库素材'),
      mk('2', '查看知识库素材'),
      mk('3', '视频分析'),
      mk('4', '查看知识库素材'),
    ])
    expect(merged).toHaveLength(3)
    expect(merged[0].repeat).toBe(2)
    expect(merged[1].repeat).toBe(1)
    // 不跨工具合并：查素材→分析→再查素材 保持三段
    expect(merged[2].repeat).toBe(1)
  })

  it('归并组以最后一条的状态为准', () => {
    const merged = mergeConsecutiveSteps([
      mk('1', '查看知识库素材', 'running'),
      mk('2', '查看知识库素材', 'success'),
    ])
    expect(merged).toHaveLength(1)
    expect(merged[0].payload.status).toBe('success')
  })
})
