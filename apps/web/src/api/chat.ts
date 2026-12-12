import type {
  ChatHistoryResponse,
  ChatMessageRequest,
  ChatMessageResponse,
} from '../types/chat'
import { getAuthHeaders } from './auth'
import { readErrorDetail, readRetryAfterSeconds } from './errors'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export class ChatApiError extends Error {
  readonly status: number
  readonly detail?: string
  readonly retryAfterSeconds?: number

  constructor(status: number, detail?: string, retryAfterSeconds?: number) {
    super(detail ? `AURA API returned ${status}: ${detail}` : `AURA API returned ${status}`)
    this.name = 'ChatApiError'
    this.status = status
    this.detail = detail
    this.retryAfterSeconds = retryAfterSeconds
  }
}

export class ChatConnectionError extends Error {
  constructor() {
    super('Could not connect to the AURA API')
    this.name = 'ChatConnectionError'
  }
}

export async function getChatHistory(
  conversationId: string,
  signal?: AbortSignal,
): Promise<ChatHistoryResponse> {
  let response: Response
  try {
    response = await fetch(
      `${apiBaseUrl}/api/v1/chat/conversations/${encodeURIComponent(conversationId)}/messages`,
      {
        headers: getAuthHeaders(),
        ...(signal ? { signal } : {}),
      },
    )
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ChatConnectionError()
  }
  if (!response.ok) {
    throw new ChatApiError(
      response.status,
      await readErrorDetail(response),
      readRetryAfterSeconds(response),
    )
  }
  return response.json() as Promise<ChatHistoryResponse>
}

export async function sendChatMessage(
  request: ChatMessageRequest,
  signal?: AbortSignal,
): Promise<ChatMessageResponse> {
  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}/api/v1/chat/messages`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeaders(),
      },
      body: JSON.stringify(request),
      ...(signal ? { signal } : {}),
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ChatConnectionError()
  }
  if (!response.ok) {
    throw new ChatApiError(
      response.status,
      await readErrorDetail(response),
      readRetryAfterSeconds(response),
    )
  }
  return response.json() as Promise<ChatMessageResponse>
}
