import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { VoiceSessionClient, type SocketLike, type VoiceSessionCallbacks } from './session'

class FakeSocket implements SocketLike {
  binaryType = 'blob'
  readyState = 0
  sent: Array<string | ArrayBuffer> = []
  onopen: SocketLike['onopen'] = null
  onmessage: SocketLike['onmessage'] = null
  onclose: SocketLike['onclose'] = null
  onerror: SocketLike['onerror'] = null
  closedByClient = false

  send(data: string | ArrayBuffer): void {
    this.sent.push(data)
  }
  close(): void {
    this.closedByClient = true
    this.readyState = 3
  }
  open(): void {
    this.readyState = 1
    this.onopen?.({})
  }
  receive(message: object): void {
    this.onmessage?.({ data: JSON.stringify(message) })
  }
  serverClose(code?: number): void {
    this.readyState = 3
    this.onclose?.(code !== undefined ? { code } : {})
  }
  get json(): Array<Record<string, unknown>> {
    return this.sent.filter((s): s is string => typeof s === 'string').map((s) => JSON.parse(s))
  }
  get frames(): ArrayBuffer[] {
    return this.sent.filter((s): s is ArrayBuffer => typeof s !== 'string')
  }
}

const frame = (n: number) => new Uint8Array([n, 0]).buffer
const firstByte = (f: ArrayBuffer) => new Uint8Array(f)[0]
const ready = { type: 'ready', session_id: 's', max_session_seconds: 540 }

describe('VoiceSessionClient', () => {
  let sockets: FakeSocket[]
  let calls: {
    states: string[]
    interim: Array<[string, string]>
    finals: Array<{ utteranceId: string; text: string; detectedLocale: string | null }>
    errors: Array<[string, string]>
    unsupported: number
  }
  let callbacks: VoiceSessionCallbacks

  const make = (locale: string | null = 'en-US', extra = {}) =>
    new VoiceSessionClient(
      {
        url: 'ws://test/sessions',
        locale,
        createSocket: () => {
          const socket = new FakeSocket()
          sockets.push(socket)
          return socket
        },
        backoffMs: [100, 200],
        ...extra,
      },
      callbacks,
    )

  beforeEach(() => {
    vi.useFakeTimers()
    sockets = []
    calls = { states: [], interim: [], finals: [], errors: [], unsupported: 0 }
    callbacks = {
      onState: (s) => calls.states.push(s),
      onInterim: (text, id) => calls.interim.push([text, id]),
      // detected language is covered by the dedicated test below
      onFinal: (u) => calls.finals.push(u),
      onUnsupportedLocale: () => {
        calls.unsupported += 1
      },
      onError: (code, message) => calls.errors.push([code, message]),
    }
  })
  afterEach(() => vi.useRealTimers())

  it('sends start on open, streams after ready, and reports interim and final text', () => {
    const client = make('en-US')
    client.start()
    sockets[0]!.open()
    expect(sockets[0]!.json[0]).toEqual({ type: 'start', locale: 'en-US' })
    expect(sockets[0]!.binaryType).toBe('arraybuffer')

    sockets[0]!.receive(ready)
    client.sendAudio(frame(1))
    expect(sockets[0]!.frames).toHaveLength(1)

    sockets[0]!.receive({ type: 'interim', utterance_id: 'u1', text: 'hel' })
    sockets[0]!.receive({ type: 'final', utterance_id: 'u1', text: 'hello', detected_locale: null })
    expect(calls.interim).toEqual([['hel', 'u1']])
    expect(calls.finals).toEqual([{ utteranceId: 'u1', text: 'hello', detectedLocale: null, languageConfidence: null }])
    expect(calls.states).toEqual(['connecting', 'streaming'])
  })

  it('auto-detect: start sends a null locale and language metadata is forwarded', () => {
    const interimLanguages: Array<string | null> = []
    callbacks.onInterim = (_text, _id, language) => interimLanguages.push(language)
    const client = make(null)
    client.start()
    sockets[0]!.open()
    expect(sockets[0]!.json[0]).toEqual({ type: 'start', locale: null })
    sockets[0]!.receive(ready)
    sockets[0]!.receive({ type: 'interim', utterance_id: 'u1', text: 'வண', detected_locale: 'ta-IN' })
    sockets[0]!.receive({ type: 'interim', utterance_id: 'u1', text: 'வணக்', detected_locale: 5 })
    sockets[0]!.receive({
      type: 'final',
      utterance_id: 'u1',
      text: 'வணக்கம் meeting',
      detected_locale: 'ta-IN',
      language_confidence: 0.93,
    })
    sockets[0]!.receive({ type: 'final', utterance_id: 'u2', text: 'ok', detected_locale: 'en-IN', language_confidence: 7 })
    sockets[0]!.receive({ type: 'final', utterance_id: 'u3', text: 'ok', detected_locale: null, language_confidence: 'high' })
    expect(interimLanguages).toEqual(['ta-IN', null])
    expect(calls.finals).toEqual([
      { utteranceId: 'u1', text: 'வணக்கம் meeting', detectedLocale: 'ta-IN', languageConfidence: 0.93 },
      { utteranceId: 'u2', text: 'ok', detectedLocale: 'en-IN', languageConfidence: null },
      { utteranceId: 'u3', text: 'ok', detectedLocale: null, languageConfidence: null },
    ])
  })

  it('buffers audio before ready and flushes it in order afterwards', () => {
    const client = make(null)
    client.start()
    client.sendAudio(frame(1))
    sockets[0]!.open()
    client.sendAudio(frame(2))
    expect(sockets[0]!.frames).toHaveLength(0)
    expect(sockets[0]!.json[0]).toEqual({ type: 'start', locale: null })
    sockets[0]!.receive(ready)
    expect(sockets[0]!.frames.map(firstByte)).toEqual([1, 2])
  })

  it('drops the oldest audio when the buffer limit is exceeded', () => {
    const client = make('en-US', { maxBufferedBytes: 4 })
    client.start()
    for (const n of [1, 2, 3, 4]) client.sendAudio(frame(n)) // 2 bytes each, keeps the last 2
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    expect(sockets[0]!.frames.map(firstByte)).toEqual([3, 4])
  })

  it('reconnects immediately on session_expired and resends buffered audio', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.receive({ type: 'error', code: 'session_expired', message: '', retryable: true })
    sockets[0]!.receive({ type: 'closed', reason: 'session_expired' })
    sockets[0]!.serverClose()
    expect(sockets).toHaveLength(2) // no backoff delay
    client.sendAudio(frame(7)) // while the new session is not ready
    sockets[1]!.open()
    expect(sockets[1]!.json[0]).toEqual({ type: 'start', locale: 'en-US' })
    sockets[1]!.receive(ready)
    expect(sockets[1]!.frames.map(firstByte)).toEqual([7])
    expect(calls.errors).toEqual([])
    expect(calls.states).toContain('reconnecting')
  })

  it('reconnects with backoff after an abrupt close, then gives up', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.serverClose()
    expect(sockets).toHaveLength(1)
    vi.advanceTimersByTime(99)
    expect(sockets).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(sockets).toHaveLength(2)
    sockets[1]!.serverClose() // never became ready: second attempt (200 ms)
    vi.advanceTimersByTime(200)
    expect(sockets).toHaveLength(3)
    sockets[2]!.serverClose() // backoff list exhausted
    expect(calls.errors).toEqual([['connection_lost', 'The connection to AURA was lost.']])
    expect(calls.states.at(-1)).toBe('failed')
    vi.advanceTimersByTime(10_000)
    expect(sockets).toHaveLength(3)
  })

  it('resets the retry budget once a session is ready again', () => {
    const client = make()
    client.start()
    sockets[0]!.serverClose()
    vi.advanceTimersByTime(100)
    sockets[1]!.open()
    sockets[1]!.receive(ready)
    sockets[1]!.serverClose()
    vi.advanceTimersByTime(100) // first backoff step again, not the second
    expect(sockets).toHaveLength(3)
  })

  it('retries a retryable provider_failed with backoff', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive({ type: 'error', code: 'provider_failed', message: '', retryable: true })
    sockets[0]!.serverClose()
    vi.advanceTimersByTime(100)
    expect(sockets).toHaveLength(2)
    expect(calls.errors).toEqual([])
  })

  it.each(['provider_unavailable', 'invalid_message', 'audio_too_large'] as const)(
    'does not reconnect after non-retryable %s',
    (code) => {
      const client = make()
      client.start()
      sockets[0]!.open()
      sockets[0]!.receive({ type: 'error', code, message: 'nope', retryable: false })
      sockets[0]!.serverClose()
      vi.advanceTimersByTime(60_000)
      expect(sockets).toHaveLength(1)
      expect(calls.errors).toEqual([[code, 'nope']])
      expect(calls.states.at(-1)).toBe('failed')
    },
  )

  it('signals fallback on unsupported_locale without reporting an error', () => {
    const client = make('ta-IN')
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive({
      type: 'error',
      code: 'unsupported_locale',
      message: '',
      retryable: false,
    })
    sockets[0]!.serverClose()
    vi.advanceTimersByTime(60_000)
    expect(calls.unsupported).toBe(1)
    expect(calls.errors).toEqual([])
    expect(sockets).toHaveLength(1)
    expect(calls.states.at(-1)).toBe('stopped')
  })

  it('stop sends stop, waits for the server to close, and stops buffering', async () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    let resolved = false
    const stopped = client.stop().then(() => {
      resolved = true
    })
    expect(sockets[0]!.json.at(-1)).toEqual({ type: 'stop' })
    client.sendAudio(frame(9)) // ignored after stop
    expect(sockets[0]!.frames).toHaveLength(0)
    await Promise.resolve()
    expect(resolved).toBe(false)
    sockets[0]!.receive({ type: 'final', utterance_id: 'u9', text: 'last', detected_locale: null })
    sockets[0]!.receive({ type: 'closed', reason: 'client_stop' })
    sockets[0]!.serverClose()
    await stopped
    expect(resolved).toBe(true)
    expect(calls.finals.map((f) => f.text)).toEqual(['last'])
    vi.advanceTimersByTime(60_000)
    expect(sockets).toHaveLength(1) // no reconnect after a deliberate stop
  })

  it('stop force-closes when the server never answers', async () => {
    const client = make('en-US', { stopTimeoutMs: 1_000 })
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    const stopped = client.stop()
    vi.advanceTimersByTime(1_000)
    await stopped
    expect(sockets[0]!.closedByClient).toBe(true)
  })

  it('stop while reconnecting cancels the pending reconnect', async () => {
    const client = make()
    client.start()
    sockets[0]!.serverClose() // schedules a reconnect
    await client.stop()
    vi.advanceTimersByTime(60_000)
    expect(sockets).toHaveLength(1)
    expect(calls.states.at(-1)).toBe('stopped')
  })

  it('ignores malformed, binary and unknown messages, and messages from stale sockets', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.onmessage?.({ data: 'not json' })
    sockets[0]!.onmessage?.({ data: new ArrayBuffer(2) })
    sockets[0]!.receive({ type: 'mystery' })
    sockets[0]!.receive({ type: 'final', utterance_id: 5, text: 'x' })
    sockets[0]!.receive({ type: 'error', code: 'made_up', message: '', retryable: true })
    expect(calls.finals).toEqual([])
    expect(calls.errors).toEqual([])
    sockets[0]!.serverClose()
    vi.advanceTimersByTime(100)
    sockets[0]!.receive({
      type: 'final',
      utterance_id: 'old',
      text: 'stale',
      detected_locale: null,
    })
    expect(calls.finals).toEqual([]) // the old socket is no longer current
  })

  it('reports provider selection and fallback messages', () => {
    const providerEvents: Array<{ provider: string; reason: string; previous: string | null }> = []
    callbacks.onProvider = (info) => providerEvents.push(info)
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.receive({
      type: 'provider',
      provider: 'sarvam',
      reason: 'selected',
      previous: null,
    })
    sockets[0]!.receive({
      type: 'provider',
      provider: 'elevenlabs',
      reason: 'fallback',
      previous: 'sarvam',
    })
    expect(providerEvents).toEqual([
      { provider: 'sarvam', reason: 'selected', previous: null },
      { provider: 'elevenlabs', reason: 'fallback', previous: 'sarvam' },
    ])
  })

  it('stops cleanly without reconnecting when server sends closed client_stop', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.receive({ type: 'closed', reason: 'client_stop' })
    sockets[0]!.serverClose()
    vi.advanceTimersByTime(60_000)
    expect(sockets).toHaveLength(1)
    expect(calls.states.at(-1)).toBe('stopped')
    expect(calls.errors).toEqual([])
  })

  it('reconnects immediately when server sends closed session_expired without error frame', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.receive({ type: 'closed', reason: 'session_expired' })
    sockets[0]!.serverClose()
    expect(sockets).toHaveLength(2)
    expect(calls.states).toContain('reconnecting')
    expect(calls.errors).toEqual([])
  })

  it('sends preferred provider in start when configured (v1.3)', () => {
    const client = make('ta-IN', { provider: 'sarvam' })
    client.start()
    sockets[0]!.open()
    expect(sockets[0]!.json[0]).toEqual({ type: 'start', locale: 'ta-IN', provider: 'sarvam' })
  })

  it('abort immediately closes socket, clears timers, and ignores late frames', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    client.abort()
    expect(sockets[0]!.closedByClient).toBe(true)
    expect(calls.states.at(-1)).toBe('stopped')
    sockets[0]!.receive({ type: 'final', utterance_id: 'late', text: 'nope', detected_locale: null })
    expect(calls.finals).toEqual([])
  })

  it('sanitizes HTML and stack traces in WebSocket error messages', () => {
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive({
      type: 'error',
      code: 'invalid_message',
      message: '<b>Bad</b> frame\n\tat handler (server.py:12)',
      retryable: false,
    })
    sockets[0]!.serverClose()
    expect(calls.errors).toEqual([['invalid_message', 'Bad frame']])
  })

  it('retries with backoff on WebSocket close 1013 (server busy) and explains exhaustion', () => {
    const client = make()
    client.start()
    sockets[0]!.serverClose(1013)
    expect(calls.states).toEqual(['connecting', 'reconnecting'])
    vi.advanceTimersByTime(100)
    expect(sockets).toHaveLength(2)
    sockets[1]!.serverClose(1013)
    vi.advanceTimersByTime(200)
    expect(sockets).toHaveLength(3)
    sockets[2]!.serverClose(1013)
    expect(calls.errors).toEqual([
      ['connection_lost', 'The speech server is busy. Please try again in a moment.'],
    ])
    expect(calls.states.at(-1)).toBe('failed')
  })

  it('triggers onBargeIn for intentional speech while ignoring ambient fillers', () => {
    const bargeIns: Array<{ utteranceId: string; text: string; isFinal: boolean }> = []
    callbacks.onBargeIn = (event) => bargeIns.push(event)
    const client = make()
    client.start()
    sockets[0]!.open()
    sockets[0]!.receive(ready)
    sockets[0]!.receive({ type: 'interim', utterance_id: 'u1', text: 'uh' })
    sockets[0]!.receive({ type: 'final', utterance_id: 'u1', text: 'hmm', detected_locale: null })
    sockets[0]!.receive({ type: 'interim', utterance_id: 'u2', text: 'stop talking' })
    sockets[0]!.receive({ type: 'final', utterance_id: 'u2', text: 'stop talking', detected_locale: null })
    expect(bargeIns).toEqual([
      { utteranceId: 'u2', text: 'stop talking', isFinal: false },
      { utteranceId: 'u2', text: 'stop talking', isFinal: true },
    ])
  })
})
