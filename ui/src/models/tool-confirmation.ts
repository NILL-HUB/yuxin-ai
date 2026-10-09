export type ToolConfirmationPrompt = {
  id: string
  tool_name: string
  risk_level: 'medium' | 'high' | 'sensitive'
  spent_credits: number
  tool_input: Record<string, unknown>
  target_system?: string
  target_environment?: string
  impact_scope?: string
  rollback_strategy?: string
  audit_hint?: string
  status?: 'pending' | 'confirmed' | 'cancelled'
  execution_summary?: string
}

export type ToolConfirmation = {
  id: string
  tool_name: string
  risk_level: 'medium' | 'high' | 'sensitive'
  tool_input: Record<string, unknown>
  status: 'pending' | 'confirmed' | 'cancelled'
  spent_credits: number
  reason: string
  execution_summary?: string
  // 审批中心上下文（可空）：来源会话/消息与兜底取消期限
  conversation_id?: string | null
  message_id?: string | null
  expires_at?: string | null
  created_at: string
  updated_at: string
}
