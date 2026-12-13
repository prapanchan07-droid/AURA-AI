import { useCallback, useEffect, useRef, useState } from 'react'
import { listConversations } from './api/conversations'
import type { ConversationSummary } from './types/chat'

export type ListStatus = 'loading' | 'ready' | 'error'

/** The sidebar's list of past chats. Only a signed-in user (`userId`) has one. */
export function useConversations(userId: string | null) {
  const [items, setItems] = useState<ConversationSummary[]>([])
  const [status, setStatus] = useState<ListStatus>('loading')
  const userRef = useRef(userId)
  const requestRef = useRef(0)

  const refresh = useCallback(async () => {
    if (!userRef.current) return
    const request = ++requestRef.current
    try {
      const list = await listConversations()
      if (request !== requestRef.current) return // a newer request or user replaced this one
      setItems(list)
      setStatus('ready')
    } catch {
      if (request === requestRef.current) setStatus('error')
    }
  }, [])

  useEffect(() => {
    userRef.current = userId
    requestRef.current += 1
    setItems([])
    setStatus('loading')
    void refresh()
  }, [refresh, userId])

  const forget = useCallback((conversationId: string) => {
    setItems((current) => current.filter((item) => item.conversation_id !== conversationId))
  }, [])

  return { items, status, refresh, forget }
}
