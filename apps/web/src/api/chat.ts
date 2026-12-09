import type {
  ChatHistoryResponse,
  ChatMessageRequest,
  ChatMessageResponse,
} from '../types/chat'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export class ChatApiError extends Error {
  readonly status: number

  constructor(status: number) {
    super(`AURA API returned ${status}`)
    this.name = 'ChatApiError'
    this.status = status
  }
}

export class ChatConnectionError extends Error {
  constructor() {
    super('Could not connect to the AURA API')
    this.name = 'ChatConnectionError'
  }
}

export async function getChatHistory(conversationId: string): Promise<ChatHistoryResponse> {
  let response: Response
  try {
    response = await fetch(
      `${apiBaseUrl}/api/v1/chat/conversations/${encodeURIComponent(conversationId)}/messages`,
    )
  } catch {
    throw new ChatConnectionError()
  }
  if (!response.ok) {
    throw new ChatApiError(response.status)
  }
  return response.json() as Promise<ChatHistoryResponse>
}

export async function sendChatMessage(
  request: ChatMessageRequest,
): Promise<ChatMessageResponse> {
  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}/api/v1/chat/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
    })
  } catch {
    throw new ChatConnectionError()
  }
  if (!response.ok) {
    throw new ChatApiError(response.status)
  }
  return response.json() as Promise<ChatMessageResponse>
}
