import { useEffect, useRef, useState } from 'react'
import { safeSources, sourceLabel } from '../search'
import type { ChatMessageResponse } from '../types/chat'
import { formatProviderName } from '../voice/language'
import { CheckIcon, CopyIcon, SpeakerIcon, StopIcon } from './Icons'

export interface Message {
  role: 'user' | 'assistant'
  content: string
  created_at: string
  message_id?: string
  provider?: ChatMessageResponse['provider']
  model?: ChatMessageResponse['model']
  sources?: ChatMessageResponse['sources']
}

interface Props {
  messages: Message[]
  interim: string
  sending: boolean
  searching: boolean
  playingKey: string | undefined
  synthesizingKey: string | undefined
  speakDisabled: boolean
  onSpeak: (content: string, key: string) => void
}

export function MessageList(props: Props) {
  const scrollRef = useRef<HTMLDivElement>(null)
  // Follow new content unless the reader has scrolled up to look at something earlier.
  const followRef = useRef(true)
  const [copiedKey, setCopiedKey] = useState<string>()
  const last = props.messages[props.messages.length - 1]

  useEffect(() => {
    if (last?.role === 'user') followRef.current = true
  }, [last])

  useEffect(() => {
    const element = scrollRef.current
    if (element && followRef.current) element.scrollTop = element.scrollHeight
  }, [props.messages, props.interim, props.sending])

  async function copy(content: string, key: string) {
    try {
      await navigator.clipboard.writeText(content)
      setCopiedKey(key)
      window.setTimeout(() => setCopiedKey((current) => (current === key ? undefined : current)), 1500)
    } catch {
      // Clipboard permission denied; the text can still be selected by hand.
    }
  }

  return (
    <div
      className="feed"
      ref={scrollRef}
      onScroll={(event) => {
        const element = event.currentTarget
        followRef.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80
      }}
    >
      <div className="column" aria-live="polite" aria-relevant="additions text">
        {props.messages.map((message, index) => {
          const key = message.message_id ?? `${message.created_at}-${index}`
          return (
            <article className={`message message-${message.role}`} key={key}>
              {message.role === 'assistant' && (
                <span className="message-author">
                  {['AURA', message.provider ? formatProviderName(message.provider) : null, message.model || null]
                    .filter(Boolean)
                    .join(' · ')}
                </span>
              )}
              <p>{message.content}</p>
              {message.role === 'assistant' && safeSources(message.sources).length > 0 && (
                <ul className="message-sources" aria-label="Sources">
                  {safeSources(message.sources).map((source) => (
                    <li key={source.url}>
                      <a href={source.url} target="_blank" rel="noopener noreferrer" title={source.title}>
                        {sourceLabel(source)}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
              {message.role === 'assistant' && (
                <div className="message-actions">
                  <button type="button" onClick={() => void copy(message.content, key)}>
                    {copiedKey === key ? <CheckIcon /> : <CopyIcon />}
                    {copiedKey === key ? 'Copied' : 'Copy'}
                  </button>
                  <button
                    type="button"
                    disabled={props.speakDisabled}
                    onClick={() => props.onSpeak(message.content, key)}
                  >
                    {props.playingKey === key ? <StopIcon /> : <SpeakerIcon />}
                    {props.playingKey === key
                      ? 'Stop audio'
                      : props.synthesizingKey === key ? 'Preparing audio…' : 'Listen'}
                  </button>
                </div>
              )}
            </article>
          )
        })}
        {props.interim && <p className="typing interim" role="status">{props.interim}…</p>}
        {props.sending && <p className="typing" role="status">
            {props.searching ? 'Searching the web…' : 'AURA is thinking…'}
          </p>}
      </div>
    </div>
  )
}
