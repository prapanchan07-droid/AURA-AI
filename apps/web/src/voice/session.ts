import { sanitizeErrorText } from '../api/errors'
import type {
  VoiceClientMessage,
  VoiceClosedReason,
  VoiceErrorCode,
  VoiceProviderReason,
} from '../types/voice'
import { VOICE_ERROR_CODES } from '../types/voice'
import { AudioRingBuffer } from './pcm'
import { isIntentionalBargeInTranscript } from './utterances'

const SOCKET_OPEN = 1
const WS_CLOSE_BUSY = 1013

function extractCloseCode(event: unknown): number | undefined {
  if (typeof event === 'object' && event !== null && 'code' in event) {
    const code = (event as { code?: unknown }).code
    if (typeof code === 'number') return code
  }
  return undefined
}

/** The subset of WebSocket this client needs, so tests can inject a fake. */
export interface SocketLike {
  binaryType: string
  readyState: number
  send(data: string | ArrayBuffer): void
  close(code?: number): void
  onopen: ((event: unknown) => void) | null
  onmessage: ((event: { data: unknown }) => void) | null
  onclose: ((event: unknown) => void) | null
  onerror: ((event: unknown) => void) | null
}

export type VoiceSessionState =
  | 'idle'
  | 'connecting'
  | 'streaming'
  | 'reconnecting'
  | 'stopped'
  | 'failed'

export type VoiceSessionFailure = VoiceErrorCode | 'connection_lost'

export interface VoiceProviderInfo {
  provider: string
  reason: VoiceProviderReason
  previous: string | null
}

export interface VoiceSessionCallbacks {
  onState(state: VoiceSessionState): void
  onInterim(text: string, utteranceId: string, detectedLocale: string | null): void
  onFinal(utterance: {
    utteranceId: string
    text: string
    detectedLocale: string | null
    languageConfidence: number | null
  }): void
  /** Fired on intentional user speech (`final` or sustained non-filler `interim`) for barge-in. */
  onBargeIn?(event: { utteranceId: string; text: string; isFinal: boolean }): void
  /** The server selected or switched the active speech recognition provider. */
  onProvider?(info: VoiceProviderInfo): void
  /** The server cannot stream this language; switch to the batch fallback. */
  onUnsupportedLocale(): void
  /** The session ended for a reason the user should know about. */
  onError(code: VoiceSessionFailure, message: string): void
}

export interface VoiceSessionOptions {
  url: string
  locale: string | null
  /** Optional preferred streaming recognizer name (v1.3). */
  provider?: string | null
  createSocket: (url: string) => SocketLike
  /** Reconnect delays; exhausting them ends the session with `connection_lost`. */
  backoffMs?: readonly number[]
  /** Most recent audio kept while disconnected (default 10 s of 16 kHz PCM16). */
  maxBufferedBytes?: number
  /** How long stop() waits for the server's `closed` before closing the socket. */
  stopTimeoutMs?: number
}

export const DEFAULT_BACKOFF_MS = [500, 1_000, 2_000, 4_000, 8_000] as const
export const DEFAULT_BUFFER_BYTES = 10 * 32_000

function isErrorCode(value: unknown): value is VoiceErrorCode {
  return typeof value === 'string' && (VOICE_ERROR_CODES as readonly string[]).includes(value)
}

export class VoiceSessionClient {
  private state: VoiceSessionState = 'idle'
  private socket: SocketLike | null = null
  private attempts = 0
  private stopping = false
  private finished = false
  private lastError: { code: VoiceErrorCode; message: string; retryable: boolean } | null = null
  private lastClosedReason: VoiceClosedReason | null = null
  private reconnectTimer: ReturnType<typeof setTimeout> | undefined
  private stopTimer: ReturnType<typeof setTimeout> | undefined
  private stopWaiters: Array<() => void> = []
  private readonly ring: AudioRingBuffer
  private readonly backoff: readonly number[]

  private readonly options: VoiceSessionOptions
  private readonly callbacks: VoiceSessionCallbacks

  constructor(options: VoiceSessionOptions, callbacks: VoiceSessionCallbacks) {
    this.options = options
    this.callbacks = callbacks
    this.ring = new AudioRingBuffer(options.maxBufferedBytes ?? DEFAULT_BUFFER_BYTES)
    this.backoff = options.backoffMs ?? DEFAULT_BACKOFF_MS
  }

  start(): void {
    this.stopping = false
    this.finished = false
    this.attempts = 0
    this.connect('connecting')
  }

  /** Sends audio when streaming; otherwise keeps the most recent audio for after reconnect. */
  sendAudio(frame: ArrayBuffer): void {
    if (this.stopping || this.finished) return
    if (this.state === 'streaming' && this.socket?.readyState === SOCKET_OPEN) {
      this.socket.send(frame)
    } else {
      this.ring.push(frame)
    }
  }

  /** Ends the session; resolves once the server has flushed and closed (or after a timeout). */
  stop(): Promise<void> {
    if (this.finished) return Promise.resolve()
    this.stopping = true
    clearTimeout(this.reconnectTimer)
    return new Promise<void>((resolve) => {
      this.stopWaiters.push(resolve)
      const socket = this.socket
      if (socket && this.state === 'streaming' && socket.readyState === SOCKET_OPEN) {
        this.sendJson(socket, { type: 'stop' })
        this.stopTimer = setTimeout(() => this.forceClose(), this.options.stopTimeoutMs ?? 5_000)
      } else {
        this.forceClose()
      }
    })
  }

  /** Immediately closes the socket and clears timers/buffers without waiting for a flush. */
  abort(): void {
    if (this.finished) return
    this.stopping = true
    this.forceClose()
  }

  private connect(state: VoiceSessionState): void {
    this.setState(state)
    this.lastError = null
    this.lastClosedReason = null
    let socket: SocketLike
    try {
      socket = this.options.createSocket(this.options.url)
    } catch {
      this.scheduleReconnect()
      return
    }
    socket.binaryType = 'arraybuffer'
    socket.onopen = () => {
      if (this.socket === socket) {
        this.sendJson(socket, {
          type: 'start',
          locale: this.options.locale,
          ...(this.options.provider?.trim() ? { provider: this.options.provider.trim() } : {}),
        })
      }
    }
    socket.onmessage = (event) => this.handleMessage(socket, event.data)
    socket.onclose = (event) => this.handleClose(socket, event)
    socket.onerror = () => undefined // a close event always follows
    this.socket = socket
  }

  private sendJson(socket: SocketLike, message: VoiceClientMessage): void {
    try {
      socket.send(JSON.stringify(message))
    } catch {
      // The close handler takes care of a socket that went away.
    }
  }

  private handleMessage(socket: SocketLike, data: unknown): void {
    if (socket !== this.socket || typeof data !== 'string') return
    let message: unknown
    try {
      message = JSON.parse(data)
    } catch {
      return
    }
    if (typeof message !== 'object' || message === null) return
    const m = message as Record<string, unknown>

    if (m.type === 'ready') {
      this.attempts = 0
      this.setState('streaming')
      for (const frame of this.ring.drain()) socket.send(frame)
    } else if (
      m.type === 'interim' &&
      typeof m.text === 'string' &&
      typeof m.utterance_id === 'string'
    ) {
      if (isIntentionalBargeInTranscript(m.text, false)) {
        this.callbacks.onBargeIn?.({ utteranceId: m.utterance_id, text: m.text, isFinal: false })
      }
      this.callbacks.onInterim(
        m.text,
        m.utterance_id,
        typeof m.detected_locale === 'string' ? m.detected_locale : null,
      )
    } else if (
      m.type === 'final' &&
      typeof m.text === 'string' &&
      typeof m.utterance_id === 'string'
    ) {
      if (isIntentionalBargeInTranscript(m.text, true)) {
        this.callbacks.onBargeIn?.({ utteranceId: m.utterance_id, text: m.text, isFinal: true })
      }
      this.callbacks.onFinal({
        utteranceId: m.utterance_id,
        text: m.text,
        detectedLocale: typeof m.detected_locale === 'string' ? m.detected_locale : null,
        languageConfidence:
          typeof m.language_confidence === 'number' &&
            m.language_confidence >= 0 &&
            m.language_confidence <= 1
            ? m.language_confidence
            : null,
      })
    } else if (
      m.type === 'provider' &&
      typeof m.provider === 'string' &&
      (m.reason === 'selected' || m.reason === 'fallback' || m.reason === 'fallback_partial')
    ) {
      this.callbacks.onProvider?.({
        provider: m.provider,
        reason: m.reason,
        previous: typeof m.previous === 'string' ? m.previous : null,
      })
    } else if (m.type === 'error' && isErrorCode(m.code)) {
      this.lastError = {
        code: m.code,
        message: typeof m.message === 'string' ? sanitizeErrorText(m.message) : '',
        retryable: m.retryable === true,
      }
      if (m.code === 'unsupported_locale') this.callbacks.onUnsupportedLocale()
    } else if (
      m.type === 'closed' &&
      (m.reason === 'client_stop' || m.reason === 'session_expired' || m.reason === 'error')
    ) {
      this.lastClosedReason = m.reason
    }
  }

  private handleClose(socket: SocketLike, event?: unknown): void {
    if (socket !== this.socket) return
    this.socket = null
    if (this.stopping || this.lastClosedReason === 'client_stop') {
      this.finish('stopped')
      return
    }
    if (extractCloseCode(event) === WS_CLOSE_BUSY) {
      this.scheduleReconnect('The speech server is busy. Please try again in a moment.')
      return
    }
    const error = this.lastError
    if (error?.code === 'unsupported_locale') {
      this.finish('stopped')
    } else if (error?.code === 'session_expired' || this.lastClosedReason === 'session_expired') {
      this.attempts = 0
      this.connect('reconnecting') // expected: continue immediately in a new session
    } else if (!error) {
      this.scheduleReconnect() // abrupt close
    } else if (error.retryable) {
      this.scheduleReconnect()
    } else {
      this.fail(error.code, error.message)
    }
  }

  private scheduleReconnect(exhaustedMessage = 'The connection to AURA was lost.'): void {
    if (this.attempts >= this.backoff.length) {
      this.fail('connection_lost', exhaustedMessage)
      return
    }
    const delay = this.backoff[this.attempts] ?? 0
    this.attempts += 1
    this.setState('reconnecting')
    this.reconnectTimer = setTimeout(() => this.connect('reconnecting'), delay)
  }

  private fail(code: VoiceSessionFailure, message: string): void {
    this.callbacks.onError(code, message)
    this.finish('failed')
  }

  private forceClose(): void {
    const socket = this.socket
    this.socket = null
    if (socket) {
      socket.onopen = null
      socket.onmessage = null
      socket.onclose = null
      socket.onerror = null
      try {
        socket.close(1000)
      } catch {
        // Already closed.
      }
    }
    this.finish('stopped')
  }

  private finish(state: 'stopped' | 'failed'): void {
    if (this.finished) return
    this.finished = true
    clearTimeout(this.reconnectTimer)
    clearTimeout(this.stopTimer)
    this.ring.drain()
    this.setState(state)
    const waiters = this.stopWaiters
    this.stopWaiters = []
    for (const resolve of waiters) resolve()
  }

  private setState(state: VoiceSessionState): void {
    if (this.state === state) return
    this.state = state
    this.callbacks.onState(state)
  }
}
