import type { SocketLike } from '../voice/session'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

/** Builds the voice-session WebSocket URL (ws/wss) from the API's HTTP base URL. */
export function buildVoiceSessionUrl(baseUrl: string): string {
  const url = new URL('/api/v1/speech/sessions', baseUrl)
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export const voiceSessionUrl = buildVoiceSessionUrl(apiBaseUrl)

export function createVoiceSocket(url: string): SocketLike {
  return new WebSocket(url) as unknown as SocketLike
}
