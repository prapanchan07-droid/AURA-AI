import { describe, expect, it } from 'vitest'
import { buildVoiceSessionUrl } from './voice'

describe('buildVoiceSessionUrl', () => {
  it('maps http to ws and https to wss and uses the contract path', () => {
    expect(buildVoiceSessionUrl('http://localhost:8000')).toBe(
      'ws://localhost:8000/api/v1/speech/sessions',
    )
    expect(buildVoiceSessionUrl('https://api.example.com')).toBe(
      'wss://api.example.com/api/v1/speech/sessions',
    )
  })
})
