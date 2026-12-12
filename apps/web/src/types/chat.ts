// Keep these types aligned with contracts/openapi.yaml.
export interface ChatMessageRequest {
  conversation_id?: string | null
  message: string
  locale?: string | null
  provider?: string | null
  model?: string | null
  interrupted_reply?: string | null
}

export interface ChatMessageResponse {
  conversation_id: string
  message_id: string
  role: 'assistant'
  content: string
  created_at: string
  provider?: string | null
  model?: string | null
}

export interface ChatHistoryMessage {
  message_id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
}

export interface ChatHistoryResponse {
  conversation_id: string
  messages: ChatHistoryMessage[]
}
