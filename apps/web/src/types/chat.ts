// Keep these types aligned with contracts/openapi.yaml.
export interface ChatMessageRequest {
  conversation_id?: string
  message: string
  locale?: string
}

export interface ChatMessageResponse {
  conversation_id: string
  message_id: string
  role: 'assistant'
  content: string
  created_at: string
}
