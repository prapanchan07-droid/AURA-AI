import type { VoiceProviderReason } from '../types/voice'

export const SUPPORTED_LOCALES = [
  { value: '', label: 'Auto-detect' },
  { value: 'en-IN', label: 'English (en-IN)' },
  { value: 'ta-IN', label: 'Tamil (ta-IN)' },
  { value: 'hi-IN', label: 'Hindi (hi-IN)' },
  { value: 'te-IN', label: 'Telugu (te-IN)' },
  { value: 'kn-IN', label: 'Kannada (kn-IN)' },
  { value: 'ml-IN', label: 'Malayalam (ml-IN)' },
] as const

const BCP47_LOCALE_RE = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$/

/** Validates a non-empty BCP 47 language tag (2-35 chars, well-formed subtags). */
export function isValidBcp47Locale(tag: string): boolean {
  const trimmed = tag.trim()
  if (trimmed.length < 2 || trimmed.length > 35) return false
  if (!BCP47_LOCALE_RE.test(trimmed)) return false
  try {
    return Intl.getCanonicalLocales(trimmed).length > 0
  } catch {
    return false
  }
}

/** Infers a BCP 47 tag from South Indian Unicode script characters, defaulting to en-IN. */
export function inferLocaleFromText(text: string): string {
  if (/[\u0B80-\u0BFF]/.test(text)) return 'ta-IN'
  if (/[\u0C00-\u0C7F]/.test(text)) return 'te-IN'
  if (/[\u0C80-\u0CFF]/.test(text)) return 'kn-IN'
  if (/[\u0D00-\u0D7F]/.test(text)) return 'ml-IN'
  return 'en-IN'
}

const PROVIDER_DISPLAY_NAMES: Record<string, string> = {
  claude: 'Claude',
  gemini: 'Gemini',
  sarvam: 'Sarvam',
  elevenlabs: 'ElevenLabs',
  openai: 'OpenAI',
  openai_compatible: 'OpenAI Compatible',
  echo: 'Echo',
}

/** Formats backend provider adapter keys (e.g. "gemini", "sarvam", "elevenlabs") for UI display. */
export function formatProviderName(name: string | null | undefined): string {
  const trimmed = name?.trim()
  if (!trimmed) return 'none'
  const mapped = PROVIDER_DISPLAY_NAMES[trimmed.toLowerCase()]
  if (mapped) return mapped
  return trimmed
    .split(/[-_\s]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

/** Human-readable description of the active or fallback speech recognizer. */
export function describeVoiceProvider(
  info: { provider: string; reason: VoiceProviderReason; previous: string | null } | null,
): string | null {
  if (!info) return null
  const current = formatProviderName(info.provider)
  if (info.reason === 'selected') return `Speech recognizer: ${current}`
  const transition = info.previous
    ? `${formatProviderName(info.previous)} → ${current}`
    : current
  if (info.reason === 'fallback_partial') {
    return `Speech recognizer switched (${transition} · partial replay)`
  }
  return `Speech recognizer fallback: ${transition}`
}

/** Human-readable label for a BCP 47 tag, e.g. "ta-IN" -> "Tamil (ta-IN)". Unknown -> the tag. */
export function describeLanguage(tag: string | null | undefined): string | null {
  if (!tag) return null
  try {
    const name = new Intl.DisplayNames(['en'], { type: 'language' }).of(tag.split('-')[0] ?? tag)
    return name && name !== tag.split('-')[0] ? `${name} (${tag})` : tag
  } catch {
    return tag
  }
}

/** "Tamil (ta-IN) · 97%" - confidence is shown only when the recognizer provided one. */
export function describeDetection(
  tag: string | null | undefined,
  confidence: number | null | undefined,
): string | null {
  const label = describeLanguage(tag)
  if (!label) return null
  return typeof confidence === 'number' ? `${label} · ${Math.round(confidence * 100)}%` : label
}

/** One-line status for the voice panel. Never depends on TTS or an avatar. */
export function voiceStatusText(input: {
  listening: boolean
  starting?: boolean
  stopping?: boolean
  reconnecting: boolean
  hasInterim: boolean
  thinking: boolean
}): string | null {
  if (input.stopping) return 'Stopping voice session…'
  if (!input.listening) return input.thinking ? 'AURA is thinking…' : null
  if (input.starting) return 'Starting voice session…'
  if (input.reconnecting) return 'Reconnecting the voice session…'
  if (input.thinking) return 'Listening · AURA is thinking…'
  return input.hasInterim ? 'Listening · hearing you…' : 'Listening…'
}
