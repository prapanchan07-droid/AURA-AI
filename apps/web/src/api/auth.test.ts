import { describe, expect, it, vi } from 'vitest'
import {
  createMemoryAuthStorage,
  getAuthHeaders,
  getSupabaseClient,
  hasOAuthCallbackParams,
  setAccessTokenForTesting,
  shouldDetectSessionInUrl,
  signInWithGoogle,
} from './auth'

describe('auth memory storage and headers', () => {
  it('stores auth entries only in memory and formats Bearer headers', () => {
    const storage = createMemoryAuthStorage()
    storage.setItem('sb-key', 'secret-token')
    expect(storage.getItem('sb-key')).toBe('secret-token')
    storage.removeItem('sb-key')
    expect(storage.getItem('sb-key')).toBeNull()

    setAccessTokenForTesting(null)
    expect(getAuthHeaders()).toEqual({})
    setAccessTokenForTesting('jwt-123')
    expect(getAuthHeaders()).toEqual({ Authorization: 'Bearer jwt-123' })
    setAccessTokenForTesting(null)
  })

  it('handles Google OAuth invocation and sanitizes OAuth errors', async () => {
    const client = getSupabaseClient()
    if (!client) {
      const result = await signInWithGoogle()
      expect(result.error).toBe('Authentication is not configured.')
      return
    }
    const spy = vi.spyOn(client.auth, 'signInWithOAuth').mockResolvedValueOnce({
      data: { provider: 'google', url: null },
      error: { message: '<b>Provider</b> disabled\n\tat auth.js:1' } as never,
    })
    const result = await signInWithGoogle()
    expect(spy).toHaveBeenCalledWith({ provider: 'google' })
    expect(result.error).toBe('Provider disabled')
    spy.mockRestore()
  })

  it('detects OAuth callback query params and hash fragments', () => {
    expect(hasOAuthCallbackParams({ search: '', hash: '' })).toBe(false)
    expect(hasOAuthCallbackParams({ search: '?code=abc', hash: '' })).toBe(true)
    expect(hasOAuthCallbackParams({ search: '', hash: '#access_token=xyz&token_type=bearer' })).toBe(true)
    expect(hasOAuthCallbackParams({ search: '?error=access_denied', hash: '' })).toBe(true)
    expect(shouldDetectSessionInUrl({ search: '', hash: '#access_token=xyz' })).toBe(true)
  })
})
