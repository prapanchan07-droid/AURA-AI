import { useLayoutEffect, useRef, type FormEvent, type KeyboardEvent, type ReactNode } from 'react'
import { MicIcon, SendIcon } from './Icons'

const MAX_LENGTH = 4000
const MAX_HEIGHT_PX = 200

interface Props {
  draft: string
  onDraft: (value: string) => void
  onSend: () => void
  sendBlocked: boolean
  cooldownSeconds: number
  listening: boolean
  micBusy: boolean
  micDisabled: boolean
  onMic: () => void
  /** Left side of the toolbar. */
  controls: ReactNode
}

export function Composer(props: Props) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const canSend = Boolean(props.draft.trim()) && !props.sendBlocked && props.cooldownSeconds <= 0

  useLayoutEffect(() => {
    const textarea = textareaRef.current
    if (!textarea) return
    textarea.style.height = 'auto'
    textarea.style.height = `${Math.min(textarea.scrollHeight, MAX_HEIGHT_PX)}px`
  }, [props.draft])

  const submit = (event?: FormEvent) => {
    event?.preventDefault()
    if (canSend) props.onSend()
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // isComposing: Enter is confirming an input-method candidate (common when typing Indic scripts).
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
    event.preventDefault()
    submit()
  }

  return (
    <form className="composer" onSubmit={submit}>
      <label className="visually-hidden" htmlFor="chat-message">Your message</label>
      <textarea
        id="chat-message"
        ref={textareaRef}
        rows={1}
        value={props.draft}
        onChange={(event) => props.onDraft(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder="Message AURA…"
        maxLength={MAX_LENGTH}
      />
      <div className="composer-toolbar">
        <div className="composer-left">{props.controls}</div>
        <div className="composer-right">
          {props.cooldownSeconds > 0 ? (
            <span className="composer-note" role="status">Wait {props.cooldownSeconds}s</span>
          ) : (
            props.draft && <span className="composer-count">{props.draft.length}/{MAX_LENGTH}</span>
          )}
          <button
            type="button"
            className={`round-button mic-button${props.listening ? ' is-live' : ''}`}
            onClick={props.onMic}
            disabled={props.micDisabled}
            aria-pressed={props.listening}
            aria-label={props.micBusy ? 'Stopping voice' : props.listening ? 'Stop listening' : 'Start listening'}
            title={props.listening ? 'Stop listening' : 'Start listening'}
          >
            {props.listening ? (
              <span className="waveform" aria-hidden="true"><i /><i /><i /><i /></span>
            ) : (
              <MicIcon />
            )}
          </button>
          <button type="submit" className="round-button send-button" disabled={!canSend} aria-label="Send message">
            <SendIcon />
          </button>
        </div>
      </div>
    </form>
  )
}
