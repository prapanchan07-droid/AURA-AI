import type { ConversationListResponse, ConversationSummary } from '../types/chat'
import { getAuthHeaders } from './auth'
import { ChatApiError, ChatConnectionError } from './chat'
import { readErrorDetail, readRetryAfterSeconds } from './errors'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

async function request(path: string, init: RequestInit): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}/api/v1/chat/conversations${path}`, {
      ...init,
      headers: getAuthHeaders(),
    })
  } catch {
    throw new ChatConnectionError()
  }
  if (!response.ok) {
    throw new ChatApiError(
      response.status,
      await readErrorDetail(response),
      readRetryAfterSeconds(response),
    )
  }
  return response
}

/** The signed-in user's conversations, newest first. */
export async function listConversations(): Promise<ConversationSummary[]> {
  const response = await request('', { method: 'GET' })
  return ((await response.json()) as ConversationListResponse).conversations
}

export async function deleteConversation(conversationId: string): Promise<void> {
  await request(`/${encodeURIComponent(conversationId)}`, { method: 'DELETE' })
}
