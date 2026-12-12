import appSource from './App.tsx?raw'
import { describe, expect, it } from 'vitest'

describe('transcript storage boundary', () => {
  it('persists only the opaque conversation identifier in localStorage', () => {
    // Keep this regression check tied to the app's persistence call without a DOM dependency.
    const writes = [...appSource.matchAll(/localStorage\.setItem\(([^\n]+)\)/g)].map(
      (match) => match[1]?.trim(),
    )

    expect(writes).toEqual(["conversationStorageKey, reply.conversation_id"])
    expect(appSource).not.toMatch(/localStorage\.setItem\([^\n]*(?:message|transcript|content|text)/i)
  })

  it('scopes conversation IDs by user and removes the active user key on sign-out', () => {
    expect(appSource).toContain('function getConversationStorageKey(userId: string | null | undefined)')
    expect(appSource).toContain('`${baseConversationStorageKey}.${userId}`')

    const signOut = appSource.match(
      /async function handleSignOut\(\)[\s\S]*?(?=\n  function handleNewConversation)/,
    )?.[0]
    expect(signOut).toContain('const activeStorageKey = conversationStorageKey')
    expect(signOut).toMatch(/localStorage\.removeItem\(activeStorageKey\)/)
  })
})
