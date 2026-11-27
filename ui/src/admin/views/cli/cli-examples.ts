import type { CliProviderPayload } from '@/admin/services/admin-cli'

/**
 * 可跑通的最小示例：用容器内的 python 把 Agent 传入的参数原样回显为 JSON。
 * 用途是让管理员一键看懂「命令 + {占位符} + 能力说明书」三者的关系，
 * 并能立刻用「试运行」验证链路（不依赖任何外部服务与凭据）。
 */
export const CLI_ECHO_EXAMPLE: CliProviderPayload = {
  name: 'echo_json_demo',
  label: '参数回显示例',
  description: '把 Agent 传入的参数原样回显为 JSON，用于验证 CLI 通道与占位符渲染是否正常。',
  category: 'demo',
  command: 'python',
  args: [
    '-c',
    "import json,sys; print(json.dumps({'ok': True, 'payload': json.loads(sys.argv[1])}, ensure_ascii=False))",
    '{payload}',
  ],
  tool_schema: {
    echo_json: {
      description: '回显传入的 JSON 参数，确认 CLI 命令与参数占位符渲染正常',
      parameters: {
        type: 'object',
        properties: {
          payload: { type: 'object', description: '任意 JSON 对象，例如 {"hello": "world"}' },
        },
        required: ['payload'],
      },
    },
  },
  task_keywords: ['回显', 'echo'],
  timeout_seconds: 30,
  enabled: true,
}

/** 试运行用的默认参数：与示例工具的 payload 参数对应。 */
export const CLI_ECHO_SAMPLE_ARGS: Record<string, unknown> = {
  payload: { hello: 'world' },
}
