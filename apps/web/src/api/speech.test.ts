import { afterEach, describe, expect, it, vi } from 'vitest'
import { SpeechApiError, synthesizeSpeech, transcribeAudio } from './speech'

describe('synthesizeSpeech transient 502 retry', () => {
  const originalFetch = globalThis.fetch

  afterEach(() => {
    globalThis.fetch = originalFetch
  })

  it('retries once on HTTP 502 and returns audio if the retry succeeds', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Temporary gateway error' }), {
          status: 502,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(new Uint8Array([1, 2, 3]), {
          status: 200,
          headers: { 'Content-Type': 'audio/wav' },
        }),
      )
    globalThis.fetch = fetchMock

    const result = await synthesizeSpeech({ text: 'Hello', locale: 'en-IN' }, 0)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(result.contentType).toBe('audio/wav')
  })

  it('throws SpeechApiError with Retry-After after a repeated 502 or 429', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Still failing' }), {
          status: 502,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Still failing' }), {
          status: 502,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
    globalThis.fetch = fetchMock

    await expect(synthesizeSpeech({ text: 'Hello', locale: 'en-IN' }, 0)).rejects.toMatchObject({
      status: 502,
      detail: 'Still failing',
    })

    globalThis.fetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Slow down' }), {
        status: 429,
        headers: { 'Content-Type': 'application/json', 'Retry-After': '7' },
      }),
    )
    try {
      await synthesizeSpeech({ text: 'Hello', locale: 'en-IN' }, 0)
      expect.unreachable('should have thrown')
    } catch (error) {
      expect(error).toBeInstanceOf(SpeechApiError)
      expect((error as SpeechApiError).retryAfterSeconds).toBe(7)
    }
  })

  it.each([
    [403, 'Origin not allowed'],
    [413, 'Audio upload exceeds 25 MiB'],
  ])('surfaces transcription HTTP %s failures without retrying', async (status, detail) => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ detail }), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    globalThis.fetch = fetchMock

    await expect(transcribeAudio(new Blob(['audio'], { type: 'audio/wav' }), 'en-IN')).rejects.toMatchObject({
      status,
      detail,
    })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
