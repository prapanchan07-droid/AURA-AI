import { afterEach, describe, expect, it, vi } from 'vitest'
import { setAccessTokenForTesting } from './auth'
import { ChatApiError } from './chat'
import { deleteConversation, listConversations } from './conversations'

afterEach(() => {
  vi.unstubAllGlobals()
  setAccessTokenForTesting(null)
})

describe('conversation API client', () => {
  it('lists and deletes with the access token', async () => {
    setAccessTokenForTesting('token-1')
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ conversations: [{ conversation_id: 'c1' }] }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(listConversations()).resolves.toEqual([{ conversation_id: 'c1' }])
    await expect(deleteConversation('c1')).resolves.toBeUndefined()

    const [url, init] = fetchMock.mock.calls[1] as [string, RequestInit]
    expect(url).toContain('/api/v1/chat/conversations/c1')
    expect(init.method).toBe('DELETE')
    expect(init.headers).toEqual({ Authorization: 'Bearer token-1' })
  })

  it('surfaces the status of a failed request', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ detail: 'x' }, { status: 404 })))
    await expect(deleteConversation('c1')).rejects.toBeInstanceOf(ChatApiError)
  })
})
