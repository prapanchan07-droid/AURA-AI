import type { ChatMessageRequest, ChatMessageResponse } from '../types/chat'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export async function sendChatMessage(
  request: ChatMessageRequest,
): Promise<ChatMessageResponse> {
  const response = await fetch(`${apiBaseUrl}/api/v1/chat/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  })
  if (!response.ok) {
    throw new Error(`AURA API returned ${response.status}`)
  }
  return response.json() as Promise<ChatMessageResponse>
}
