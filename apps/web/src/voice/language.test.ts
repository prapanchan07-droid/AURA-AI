import { describe, expect, it } from 'vitest'
import {
  describeDetection,
  describeLanguage,
  describeVoiceProvider,
  formatProviderName,
  inferLocaleFromText,
  isValidBcp47Locale,
  voiceStatusText,
} from './language'

describe('describeLanguage', () => {
  it('names the South Indian languages and English', () => {
    expect(describeLanguage('ta-IN')).toBe('Tamil (ta-IN)')
    expect(describeLanguage('te-IN')).toBe('Telugu (te-IN)')
    expect(describeLanguage('kn-IN')).toBe('Kannada (kn-IN)')
    expect(describeLanguage('ml-IN')).toBe('Malayalam (ml-IN)')
    expect(describeLanguage('en-IN')).toBe('English (en-IN)')
  })

  it('returns null for unknown and the raw tag for unrecognized codes', () => {
    expect(describeLanguage(null)).toBeNull()
    expect(describeLanguage('')).toBeNull()
    expect(describeLanguage('not a tag!!')).toBe('not a tag!!')
  })
})

describe('describeDetection', () => {
  it('adds a rounded confidence only when present', () => {
    expect(describeDetection('ta-IN', 0.974)).toBe('Tamil (ta-IN) · 97%')
    expect(describeDetection('ta-IN', null)).toBe('Tamil (ta-IN)')
    expect(describeDetection(null, 0.9)).toBeNull()
  })
})

describe('voiceStatusText', () => {
  const base = { listening: false, reconnecting: false, hasInterim: false, thinking: false }
  it('covers the voice states', () => {
    expect(voiceStatusText(base)).toBeNull()
    expect(voiceStatusText({ ...base, thinking: true })).toBe('AURA is thinking…')
    expect(voiceStatusText({ ...base, listening: true })).toBe('Listening…')
    expect(voiceStatusText({ ...base, listening: true, hasInterim: true })).toBe(
      'Listening · hearing you…',
    )
    expect(voiceStatusText({ ...base, listening: true, thinking: true })).toBe(
      'Listening · AURA is thinking…',
    )
    expect(voiceStatusText({ ...base, listening: true, reconnecting: true })).toBe(
      'Reconnecting the voice session…',
    )
    expect(voiceStatusText({ ...base, listening: true, starting: true })).toBe(
      'Starting voice session…',
    )
    expect(voiceStatusText({ ...base, stopping: true })).toBe('Stopping voice session…')
  })
})

describe('inferLocaleFromText', () => {
  it('detects South Indian scripts and defaults to en-IN', () => {
    expect(inferLocaleFromText('வணக்கம்')).toBe('ta-IN')
    expect(inferLocaleFromText('నమస్కారం')).toBe('te-IN')
    expect(inferLocaleFromText('ನಮಸ್ಕಾರ')).toBe('kn-IN')
    expect(inferLocaleFromText('നമസ്കാരം')).toBe('ml-IN')
    expect(inferLocaleFromText('Hello AURA')).toBe('en-IN')
  })
})

describe('formatProviderName', () => {
  it('formats gemini, sarvam, elevenlabs, and unknown provider names', () => {
    expect(formatProviderName('gemini')).toBe('Gemini')
    expect(formatProviderName('sarvam')).toBe('Sarvam')
    expect(formatProviderName('elevenlabs')).toBe('ElevenLabs')
    expect(formatProviderName('echo')).toBe('Echo')
    expect(formatProviderName(null)).toBe('none')
    expect(formatProviderName('custom-asr')).toBe('Custom Asr')
  })
})

describe('describeVoiceProvider', () => {
  it('formats selected and fallback provider events', () => {
    expect(describeVoiceProvider(null)).toBeNull()
    expect(describeVoiceProvider({ provider: 'sarvam', reason: 'selected', previous: null })).toBe(
      'Speech recognizer: Sarvam',
    )
    expect(
      describeVoiceProvider({ provider: 'elevenlabs', reason: 'fallback', previous: 'sarvam' }),
    ).toBe('Speech recognizer fallback: Sarvam → ElevenLabs')
    expect(
      describeVoiceProvider({
        provider: 'gemini',
        reason: 'fallback_partial',
        previous: 'sarvam',
      }),
    ).toBe('Speech recognizer switched (Sarvam → Gemini · partial replay)')
  })
})

describe('isValidBcp47Locale', () => {
  it('accepts valid 2-35 char BCP 47 tags and rejects malformed inputs', () => {
    expect(isValidBcp47Locale('en')).toBe(true)
    expect(isValidBcp47Locale('en-IN')).toBe(true)
    expect(isValidBcp47Locale('ta-IN')).toBe(true)
    expect(isValidBcp47Locale('zh-Hans-CN')).toBe(true)
    expect(isValidBcp47Locale('es-419')).toBe(true)

    expect(isValidBcp47Locale('')).toBe(false)
    expect(isValidBcp47Locale('a')).toBe(false)
    expect(isValidBcp47Locale('en_US')).toBe(false)
    expect(isValidBcp47Locale('en-')).toBe(false)
    expect(isValidBcp47Locale('123')).toBe(false)
    expect(isValidBcp47Locale('<script>')).toBe(false)
    expect(isValidBcp47Locale('en US')).toBe(false)
    expect(isValidBcp47Locale('en--US')).toBe(false)
    expect(isValidBcp47Locale('en-😀')).toBe(false)
    expect(isValidBcp47Locale('en-!SYSTEM')).toBe(false)
    expect(isValidBcp47Locale('i-klingon')).toBe(false)
    expect(isValidBcp47Locale('en-' + 'a'.repeat(35))).toBe(false)
  })
})
