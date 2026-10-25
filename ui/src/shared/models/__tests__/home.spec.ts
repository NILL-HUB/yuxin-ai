import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import type { HomeIntentData } from '@/shared/models/home'

const readHomeModel = () =>
  readFileSync(resolve(process.cwd(), 'src/shared/models/home.ts'), 'utf8')

const orchestrationData: HomeIntentData = {
  intent: '编程任务',
  confidence: 0.9,
  should_ask_continue: false,
  resume_question: '',
  suggested_actions: [],
  is_default: false,
  task_plan_summary: {
    execution_mode: 'multi_agent_parallel',
    reason: 'complex_multi_domain',
    task_count: 2,
    items: [
      {
        task_id: 'task-1',
        title: '研究',
        agent_pool: 'research',
        execution_order: 0,
        risk_level: 'safe',
      },
    ],
  },
  synthesis_summary: {
    final_answer: '',
    summary: 'execution_not_started',
    confidence: 0,
    visible_sources: [],
    user_warnings: [],
  },
  matched_agent_pools: [],
  matched_tool_pools: [],
  recommended_agents: [],
  recommended_tools: [],
}

describe('Home models', () => {
  it('should expose phase 6 summaries without raw agent output', () => {
    expect(orchestrationData.task_plan_summary.task_count).toBe(2)
    expect(orchestrationData.synthesis_summary.summary).toBe(
      'execution_not_started',
    )

    const source = readHomeModel()
    expect(source).toContain('task_plan_summary')
    expect(source).toContain('synthesis_summary')
    expect(source).not.toContain('raw_agent_outputs')
    expect(source).not.toContain('internal_notes')
  })
})
