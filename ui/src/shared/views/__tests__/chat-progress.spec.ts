import { describe, expect, it } from 'vitest'
import { QueueEvent } from '@/shared/config'
import { collectProgressEntries } from '../chat-progress'

const progressThought = (
  id: string,
  progress: Record<string, unknown>,
  position = 0,
) => ({
  id,
  position,
  event: QueueEvent.agentProgress,
  tool_input: { progress: { event_id: id, ...progress } },
})

describe('chat-progress 数据装配', () => {
  it('merges entries of the same event id keeping the last state', () => {
    const entries = collectProgressEntries([
      progressThought('tool-1', { stage: 'tool', status: 'running', tool_label: '知识库检索' }, 1),
      progressThought('tool-1', { stage: 'tool', status: 'success', tool_label: '知识库检索' }, 2),
    ])

    expect(entries).toHaveLength(1)
    expect(entries[0].payload.status).toBe('success')
  })

  it('merges fields across running → final so command/output preview is not lost', () => {
    const entries = collectProgressEntries([
      progressThought(
        'tool-1',
        {
          stage: 'tool',
          status: 'running',
          tool_kind: 'terminal',
          command: 'npm test',
          cwd: 'D:/work',
          parallel_total: 2,
          parallel_index: 1,
        },
        1,
      ),
      progressThought(
        'tool-1',
        {
          stage: 'tool',
          status: 'success',
          summary: '命令执行完成',
          exit_code: 0,
          output_preview: '2 passed',
          output_truncated: true,
        },
        2,
      ),
    ])

    expect(entries).toHaveLength(1)
    const payload = entries[0].payload
    expect(payload.status).toBe('success')
    expect(payload.summary).toBe('命令执行完成')
    expect(payload.output_preview).toBe('2 passed')
    // running 阶段已有的命令/目录/同批信息必须保留
    expect(payload.command).toBe('npm test')
    expect(payload.cwd).toBe('D:/work')
    expect(payload.parallel_total).toBe(2)
  })

  it('ignores non-progress events and keeps position order', () => {
    const entries = collectProgressEntries([
      { id: 'x', position: 1, event: QueueEvent.agentThought, tool_input: {} },
      progressThought('b', { stage: 'memory', status: 'success' }, 3),
      progressThought('a', { stage: 'memory', status: 'success' }, 2),
    ])

    expect(entries.map((entry) => entry.key)).toEqual(['a', 'b'])
  })

  it('marks running tool/plan steps as cancelled when the message is stopped', () => {
    const entries = collectProgressEntries(
      [
        progressThought('tool-1', { stage: 'tool', status: 'running', tool_label: '网页内容提取' }, 1),
        progressThought('tool-2', { stage: 'tool', status: 'success', tool_label: '统一网页搜索' }, 2),
        progressThought(
          'plan-1',
          {
            stage: 'plan',
            status: 'running',
            steps: [
              { text: '已完成', status: 'success' },
              { text: '进行中', status: 'running' },
              { text: '待执行', status: 'pending' },
            ],
          },
          3,
        ),
      ],
      { stopped: true },
    )

    expect(entries[0].payload.status).toBe('cancelled')
    expect(entries[1].payload.status).toBe('success')
    expect(entries[2].payload.steps?.map((step) => step.status)).toEqual([
      'success',
      'cancelled',
      'cancelled',
    ])
  })

  it('keeps terminal status when a duplicate running row arrives later (history out of order)', () => {
    const entries = collectProgressEntries([
      progressThought('tool-1', { stage: 'tool', status: 'success', tool_label: '网页内容提取' }, 1),
      progressThought('tool-1', { stage: 'tool', status: 'running', tool_label: '网页内容提取' }, 2),
    ])

    expect(entries).toHaveLength(1)
    expect(entries[0].payload.status).toBe('success')
  })
})
