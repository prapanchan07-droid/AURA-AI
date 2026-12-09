import { useEffect, useState, type FormEvent } from 'react'
import {
  ChatApiError,
  ChatConnectionError,
  getChatHistory,
  sendChatMessage,
} from './api/chat'
import { getHealth } from './api/health'
import type { ChatMessageResponse } from './types/chat'
import type { HealthResponse } from './types/health'

type ApiState = 'checking' | 'online' | 'offline'
const conversationStorageKey = 'aura.conversationId'
type Message = Pick<ChatMessageResponse, 'role' | 'content' | 'created_at'> | {
  role: 'user'
  content: string
  created_at: string
}

export default function App() {
  const [apiState, setApiState] = useState<ApiState>('checking')
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [conversationId, setConversationId] = useState<string>()
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [chatError, setChatError] = useState<string>()

  useEffect(() => {
    let active = true
    getHealth()
      .then((result) => {
        if (active) {
          setHealth(result)
          setApiState('online')
        }
      })
      .catch(() => {
        if (active) setApiState('offline')
      })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    let active = true
    let savedConversationId: string | null = null
    try {
      savedConversationId = window.localStorage.getItem(conversationStorageKey)
    } catch {
      return
    }
    if (!savedConversationId) return

    getChatHistory(savedConversationId)
      .then((history) => {
        if (!active) return
        setConversationId(history.conversation_id)
        setMessages(history.messages)
      })
      .catch((error: unknown) => {
        if (!active) return
        if (error instanceof ChatApiError && error.status === 404) {
          try {
            window.localStorage.removeItem(conversationStorageKey)
          } catch {
            // Storage may be disabled; the current session can still continue.
          }
          return
        }
        setChatError('AURA could not restore this conversation. Your saved conversation ID is kept.')
        if (error instanceof ChatConnectionError) setApiState('offline')
      })

    return () => {
      active = false
    }
  }, [])

  async function handleSend(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = draft.trim()
    if (!message || sending) return

    setDraft('')
    setChatError(undefined)
    setMessages((current) => [...current, {
      role: 'user', content: message, created_at: new Date().toISOString(),
    }])
    setSending(true)
    try {
      const reply = await sendChatMessage({
        ...(conversationId ? { conversation_id: conversationId } : {}),
        message,
      })
      setConversationId(reply.conversation_id)
      try {
        window.localStorage.setItem(conversationStorageKey, reply.conversation_id)
      } catch {
        // The conversation remains available until this page is closed.
      }
      setMessages((current) => [...current, reply])
      setApiState('online')
    } catch (error) {
      setMessages((current) => current.slice(0, -1))
      setDraft(message)
      if (error instanceof ChatConnectionError) {
        setChatError('AURA is unreachable. Your message is back in the draft.')
        setApiState('offline')
      } else if (error instanceof ChatApiError) {
        setApiState('online')
        setChatError(error.status === 422
          ? 'AURA could not accept that message. Edit it and try again.'
          : 'AURA received the request but could not reply. Your message is back in the draft.')
      } else {
        setApiState('online')
        setChatError('AURA returned an unreadable reply. Your message is back in the draft.')
      }
    } finally {
      setSending(false)
    }
  }

  return (
    <main className="shell">
      <header className="topbar">
        <a className="brand" href="#home" aria-label="AURA AI home">
          <span className="brand-mark" aria-hidden="true">A</span>
          <span>AURA</span>
        </a>
        <span className="topbar-label">PERSONAL AI COMPANION</span>
      </header>

      <section className="hero" id="home">
        <div className="eyebrow"><span className="eyebrow-dot" /> YOUR SPACE, YOUR AURA</div>
        <h1>A little more<br /><span>understood.</span></h1>
        <p className="intro">A thoughtful companion for the things you want to say, explore, and remember.</p>
        <div className="orb-wrap" aria-hidden="true">
          <div className="orb orb-glow" />
          <div className="orb orb-core" />
          <div className="orbit orbit-one" />
          <div className="orbit orbit-two" />
        </div>
        <div className="connection" role="status">
          <span className={`status-dot ${apiState}`} />
          <span>{apiState === 'checking' ? 'Connecting to AURA' : apiState === 'online' ? 'AURA is ready' : 'API is offline'}</span>
          {health && <span className="service-version">{health.service} · v{health.version}</span>}
        </div>
      </section>

      <section className="chat-panel" aria-labelledby="chat-title">
        <div className="chat-heading">
          <div>
            <div className="eyebrow"><span className="eyebrow-dot" /> AURA CHAT</div>
            <h2 id="chat-title">What’s on your mind?</h2>
          </div>
          {conversationId && <span className="conversation-label">Conversation started</span>}
        </div>
        <div className="messages" aria-live="polite" aria-relevant="additions text">
          {messages.length === 0 && (
            <p className="empty-chat">Start with anything. This first version replies through a local provider adapter.</p>
          )}
          {messages.map((message, index) => (
            <article className={`message message-${message.role}`} key={`${message.created_at}-${index}`}>
              <span className="message-author">{message.role === 'assistant' ? 'AURA' : 'YOU'}</span>
              <p>{message.content}</p>
            </article>
          ))}
          {sending && <p className="typing" role="status">AURA is thinking…</p>}
        </div>
        <form className="chat-form" onSubmit={handleSend}>
          <label className="visually-hidden" htmlFor="chat-message">Your message</label>
          <textarea
            id="chat-message"
            value={draft}
            onChange={(event) => {
              setDraft(event.target.value)
              setChatError(undefined)
            }}
            placeholder="Write a message…"
            maxLength={4000}
            rows={2}
            disabled={sending}
          />
          <div className="chat-form-bottom">
            <span className="character-count">{draft.length}/4000</span>
            <button type="submit" disabled={!draft.trim() || sending}>
              {sending ? 'Sending…' : 'Send'} <span aria-hidden="true">↗</span>
            </button>
          </div>
        </form>
        {chatError && <p className="chat-error" role="alert">{chatError}</p>}
        <p className="provider-note">Local echo provider · no external AI service configured</p>
      </section>

      <footer className="footer"><span>Built to meet you where you are.</span><span>01 — AURA CORE</span></footer>
    </main>
  )
}
