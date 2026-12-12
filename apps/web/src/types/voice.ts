// Keep aligned with contracts/voice-session.md (a test checks the lists below against it).
export const VOICE_ERROR_CODES = [
  'provider_unavailable',
  'unsupported_locale',
  'provider_failed',
  'session_expired',
  'invalid_message',
  'audio_too_large',
] as const
export type VoiceErrorCode = (typeof VOICE_ERROR_CODES)[number]

export const VOICE_SERVER_MESSAGE_TYPES = [
  'ready',
  'interim',
  'final',
  'provider',
  'error',
  'closed',
] as const

export type VoiceProviderReason = 'selected' | 'fallback' | 'fallback_partial'

export type VoiceClosedReason = 'client_stop' | 'session_expired' | 'error'

export type VoiceServerMessage =
  | { type: 'ready'; session_id: string; max_session_seconds: number }
  | { type: 'interim'; utterance_id: string; text: string; detected_locale?: string | null }
  | {
    type: 'final'
    utterance_id: string
    text: string
    detected_locale: string | null
    language_confidence?: number | null
  }
  | {
    type: 'provider'
    provider: string
    reason: VoiceProviderReason
    previous: string | null
  }
  | { type: 'error'; code: VoiceErrorCode; message: string; retryable: boolean }
  | { type: 'closed'; reason: VoiceClosedReason }

export type VoiceClientMessage =
  | { type: 'start'; locale: string | null; provider?: string | null }
  | { type: 'stop' }
