import { afterEach, describe, expect, it, vi } from 'vitest'
import { setAccessTokenForTesting } from './auth'
import { ChatApiError, getChatHistory, sendChatMessage } from './chat'

describe('sendChatMessage common HTTP failures', () => {
  const originalFetch = globalThis.fetch

  afterEach(() => {
    globalThis.fetch = originalFetch
    setAccessTokenForTesting(null)
  })

  it('injects the current Bearer token into chat and history requests', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(JSON.stringify({}), { status: 200 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ conversation_id: 'conversation-1', messages: [] }), {
          status: 200,
        }),
      )
    globalThis.fetch = fetchMock
    setAccessTokenForTesting('supabase-access-token')

    await sendChatMessage({ message: 'hello' })
    await getChatHistory('conversation-1')

    expect(fetchMock.mock.calls[0]?.[1]?.headers).toMatchObject({
      Authorization: 'Bearer supabase-access-token',
    })
    expect(fetchMock.mock.calls[1]?.[1]?.headers).toMatchObject({
      Authorization: 'Bearer supabase-access-token',
    })
  })

  it('preserves 429 and Retry-After so the caller can start its cooldown', async () => {
    globalThis.fetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Too many requests' }), {
        status: 429,
        headers: { 'Content-Type': 'application/json', 'Retry-After': '9' },
      }),
    )

    await expect(sendChatMessage({ message: 'hello' })).rejects.toMatchObject({
      status: 429,
      detail: 'Too many requests',
      retryAfterSeconds: 9,
    })
  })

  it.each([
    [403, 'Origin not allowed'],
    [413, 'Request body is too large'],
  ])('preserves HTTP %s error details for user-facing handling', async (status, detail) => {
    globalThis.fetch = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ detail }), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    try {
      await sendChatMessage({ message: 'hello' })
      expect.unreachable('request should reject')
    } catch (error) {
      expect(error).toBeInstanceOf(ChatApiError)
      expect(error).toMatchObject({ status, detail })
    }
  })
})
