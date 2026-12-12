import { useCallback, useEffect, useRef, useState } from 'react'
import { describeCommonHttpError, sanitizeErrorText } from '../api/errors'
import { createVoiceSocket, voiceSessionUrl } from '../api/voice'
import { SpeechApiError, SpeechConnectionError, transcribeAudio } from '../api/speech'
import { isValidBcp47Locale } from './language'
import {
  FrameChunker,
  PcmResampler,
  encodeWav,
  int16ToLittleEndianBytes,
} from './pcm'
import {
  VoiceSessionClient,
  type VoiceProviderInfo,
  type VoiceSessionFailure,
  type VoiceSessionState,
} from './session'
import {
  SerialSubmitter,
  isIntentionalBargeInTranscript,
  type UtteranceMeta,
} from './utterances'
import { UtteranceSegmenter } from './vad'

export type VoiceStatus = 'idle' | 'starting' | 'listening' | 'reconnecting' | 'stopping' | 'error'
/** `streaming` = live provider transcripts; `batch` = phrase-by-phrase fallback. */
export type VoiceMode = 'streaming' | 'batch'
export type VoiceSpeechPreference = 'auto' | 'streaming' | 'batch'

interface Options {
  /** BCP 47 tag; blank lets the provider detect the language. */
  locale: string
  /** Preferred recognition mode (`auto` tries streaming then falls back to batch). */
  preferredMode?: VoiceSpeechPreference
  /** Optional preferred streaming recognizer name (v1.3 `start.provider`). */
  preferredProvider?: string | null
  /** Optional preferred batch recognizer name when batch candidates are exposed. */
  preferredBatchProvider?: string | null
  /** Called on intentional user speech (`final` or sustained non-filler `interim`) for barge-in. */
  onBargeIn?: (event: { utteranceId: string; text: string; isFinal: boolean }) => void
  /** Called once per finalized utterance, in order. Resolve when the chat turn is done. */
  onUtterance: (text: string, utteranceId: string, meta?: UtteranceMeta) => Promise<void>
}

interface Pipeline {
  stream: MediaStream
  context: AudioContext
  source: MediaStreamAudioSourceNode
  node: AudioWorkletNode
  silentSink: GainNode
}

const workletUrl = new URL('./capture-worklet.js', import.meta.url)

export function explainVoiceFailure(code: VoiceSessionFailure): string {
  switch (code) {
    case 'connection_lost':
      return 'AURA lost the voice connection. Press Start Listening to try again.'
    case 'provider_failed':
      return 'Speech recognition failed. Press Start Listening to try again.'
    case 'unsupported_locale':
      return 'This language is not supported for live recognition.'
    default:
      return 'The voice session ended unexpectedly. Press Start Listening to try again.'
  }
}

function explainBatchFailure(error: unknown): string {
  if (error instanceof SpeechConnectionError) return 'AURA speech service is unreachable.'
  if (error instanceof SpeechApiError) {
    const common = describeCommonHttpError(
      error.status,
      'transcribe',
      error.detail,
      error.retryAfterSeconds,
    )
    if (common) return common
    const detail = error.detail ? sanitizeErrorText(error.detail) : ''
    if (error.status === 503) {
      return detail || 'Speech providers are not configured yet. Text chat is still available.'
    }
    return detail
      ? `AURA could not transcribe that phrase: ${detail}`
      : 'AURA could not transcribe that phrase.'
  }
  return 'AURA could not transcribe that phrase.'
}

export function useVoiceSession({
  locale,
  preferredMode = 'auto',
  preferredProvider = null,
  preferredBatchProvider = null,
  onBargeIn,
  onUtterance,
}: Options) {
  const [status, setStatus] = useState<VoiceStatus>('idle')
  const [mode, setMode] = useState<VoiceMode>('streaming')
  const [interim, setInterim] = useState('')
  const [error, setError] = useState<string>()
  const [activeProvider, setActiveProvider] = useState<VoiceProviderInfo | null>(null)
  /** Language of the most recent transcript as reported by the recognizer (null = unknown). */
  const [detectedLocale, setDetectedLocale] = useState<string | null>(null)
  const [languageConfidence, setLanguageConfidence] = useState<number | null>(null)

  const localeRef = useRef(locale)
  const preferredModeRef = useRef<VoiceSpeechPreference>(preferredMode)
  const preferredProviderRef = useRef<string | null>(preferredProvider)
  const preferredBatchProviderRef = useRef<string | null>(preferredBatchProvider)
  const onBargeInRef = useRef(onBargeIn)
  const onUtteranceRef = useRef(onUtterance)
  const bargeInNotifiedIdsRef = useRef<Set<string>>(new Set())
  const pipelineRef = useRef<Pipeline | null>(null)
  const clientRef = useRef<VoiceSessionClient | null>(null)
  const modeRef = useRef<VoiceMode>('streaming')
  const activeRef = useRef(false)
  const startRunIdRef = useRef(0)
  const stoppingPromiseRef = useRef<Promise<void> | null>(null)
  const segmenterRef = useRef(new UtteranceSegmenter())
  const batchChainRef = useRef<Promise<void>>(Promise.resolve())
  const batchCounterRef = useRef(0)
  const submitterRef = useRef<SerialSubmitter | null>(null)

  useEffect(() => {
    localeRef.current = locale
    preferredModeRef.current = preferredMode
    preferredProviderRef.current = preferredProvider
    preferredBatchProviderRef.current = preferredBatchProvider
    onBargeInRef.current = onBargeIn
    onUtteranceRef.current = onUtterance
  })

  const notifyBargeIn = useCallback((event: { utteranceId: string; text: string; isFinal: boolean }) => {
    const seen = bargeInNotifiedIdsRef.current
    if (seen.has(event.utteranceId)) return
    seen.add(event.utteranceId)
    if (seen.size > 200) {
      const oldest = seen.values().next().value
      if (oldest !== undefined) seen.delete(oldest)
    }
    onBargeInRef.current?.(event)
  }, [])

  // One submitter for the whole component lifetime so utterance IDs stay de-duplicated.
  if (submitterRef.current === null) {
    submitterRef.current = new SerialSubmitter((text, id, meta) =>
      onUtteranceRef.current(text, id, meta),
    )
  }

  const releaseMicrophone = useCallback(() => {
    const pipeline = pipelineRef.current
    pipelineRef.current = null
    if (!pipeline) return
    pipeline.node.port.onmessage = null
    try {
      pipeline.node.port.close()
    } catch {
      // Port may already be closed.
    }
    try {
      pipeline.source.disconnect()
    } catch {
      // Already disconnected.
    }
    try {
      pipeline.node.disconnect()
    } catch {
      // Already disconnected.
    }
    try {
      pipeline.silentSink.disconnect()
    } catch {
      // Already disconnected.
    }
    pipeline.stream.getTracks().forEach((track) => track.stop())
    void pipeline.context.close().catch(() => undefined)
  }, [])

  const transcribeBatch = useCallback((samples: Int16Array) => {
    batchCounterRef.current += 1
    const utteranceId = `batch-${Date.now()}-${batchCounterRef.current}`
    const clip = new Blob([encodeWav(samples)], { type: 'audio/wav' })
    batchChainRef.current = batchChainRef.current.then(async () => {
      try {
        const batchProvider = preferredBatchProviderRef.current?.trim()
        const result = await transcribeAudio(
          clip,
          localeRef.current,
          batchProvider ? { provider: batchProvider } : undefined,
        )
        const detected = result.detected_locale ?? null
        if (detected) {
          setDetectedLocale(detected)
          setLanguageConfidence(null)
        }
        setError(undefined)
        if (isIntentionalBargeInTranscript(result.text, true)) {
          notifyBargeIn({ utteranceId, text: result.text, isFinal: true })
        }
        submitterRef.current?.enqueue(utteranceId, result.text, {
          detectedLocale: detected,
          languageConfidence: null,
        })
      } catch (failure) {
        setError(explainBatchFailure(failure))
        if (failure instanceof SpeechApiError && (failure.status === 503 || failure.status === 403)) {
          activeRef.current = false
          releaseMicrophone()
          setInterim('')
          setStatus('error')
        }
      }
    })
  }, [releaseMicrophone])

  const enterBatchMode = useCallback(() => {
    modeRef.current = 'batch'
    segmenterRef.current = new UtteranceSegmenter()
    setMode('batch')
    setActiveProvider(null)
    setInterim('')
    setStatus('listening')
  }, [])

  const startSessionClient = useCallback(() => {
    const client = new VoiceSessionClient(
      {
        url: voiceSessionUrl,
        locale: localeRef.current.trim() || null,
        provider: preferredProviderRef.current?.trim() || null,
        createSocket: createVoiceSocket,
      },
      {
        onState: (state: VoiceSessionState) => {
          if (state === 'streaming') setStatus('listening')
          else if (state === 'reconnecting') setStatus('reconnecting')
        },
        onInterim: (text, _id, language) => {
          setInterim(text)
          if (language) setDetectedLocale(language)
        },
        onFinal: ({ utteranceId, text, detectedLocale: language, languageConfidence: confidence }) => {
          setInterim('')
          setDetectedLocale(language)
          setLanguageConfidence(confidence)
          submitterRef.current?.enqueue(utteranceId, text, {
            detectedLocale: language,
            languageConfidence: confidence,
          })
        },
        onProvider: (info) => {
          setActiveProvider(info)
        },
        onBargeIn: (event) => {
          notifyBargeIn(event)
        },
        onUnsupportedLocale: enterBatchMode,
        onError: (code, message) => {
          if (code === 'provider_unavailable') {
            enterBatchMode() // live streaming is not configured; keep listening in batch mode
            return
          }
          activeRef.current = false
          releaseMicrophone()
          setInterim('')
          setActiveProvider(null)
          const safeMessage = message ? sanitizeErrorText(message) : ''
          setError(safeMessage || explainVoiceFailure(code))
          setStatus('error')
        },
      },
    )
    clientRef.current = client
    client.start()
  }, [enterBatchMode, releaseMicrophone])

  const start = useCallback(async () => {
    if (activeRef.current || stoppingPromiseRef.current) return
    setError(undefined)
    setInterim('')
    setActiveProvider(null)
    setDetectedLocale(null)
    setLanguageConfidence(null)
    const trimmedLocale = localeRef.current.trim()
    if (trimmedLocale && !isValidBcp47Locale(trimmedLocale)) {
      setError('Enter a valid BCP 47 language tag (e.g. en-IN or ta-IN), or choose Auto-detect.')
      setStatus('error')
      return
    }
    if (
      !navigator.mediaDevices?.getUserMedia ||
      typeof AudioContext === 'undefined' ||
      typeof AudioWorkletNode === 'undefined'
    ) {
      setError('This browser does not support live microphone streaming.')
      setStatus('error')
      return
    }

    const runId = ++startRunIdRef.current
    activeRef.current = true
    setStatus('starting')
    const initialMode: VoiceMode = preferredModeRef.current === 'batch' ? 'batch' : 'streaming'
    modeRef.current = initialMode
    setMode(initialMode)
    segmenterRef.current = new UtteranceSegmenter()

    let stream: MediaStream | undefined
    let context: AudioContext | undefined
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
      })
      if (!activeRef.current || startRunIdRef.current !== runId) {
        stream.getTracks().forEach((track) => track.stop())
        return
      }
      context = new AudioContext()
      await context.audioWorklet.addModule(workletUrl)
      if (!activeRef.current || startRunIdRef.current !== runId) {
        stream.getTracks().forEach((track) => track.stop())
        void context.close().catch(() => undefined)
        return
      }
      const source = context.createMediaStreamSource(stream)
      const node = new AudioWorkletNode(context, 'aura-capture')
      const silentSink = context.createGain()
      silentSink.gain.value = 0 // keeps the graph running without playing the mic back
      source.connect(node)
      node.connect(silentSink)
      silentSink.connect(context.destination)

      const resampler = new PcmResampler(context.sampleRate)
      const chunker = new FrameChunker()
      node.port.onmessage = (event: MessageEvent<Float32Array>) => {
        for (const frame of chunker.push(resampler.push(event.data))) {
          if (modeRef.current === 'streaming') {
            clientRef.current?.sendAudio(int16ToLittleEndianBytes(frame))
          } else {
            const utterance = segmenterRef.current.push(frame)
            if (utterance) transcribeBatch(utterance)
          }
        }
      }
      pipelineRef.current = { stream, context, source, node, silentSink }
    } catch {
      stream?.getTracks().forEach((track) => track.stop())
      void context?.close().catch(() => undefined)
      if (startRunIdRef.current === runId) {
        activeRef.current = false
        setError('Microphone access was denied or is unavailable.')
        setStatus('error')
      }
      return
    }
    if (!activeRef.current || startRunIdRef.current !== runId) {
      releaseMicrophone()
      return
    }
    if (initialMode === 'batch') {
      enterBatchMode()
    } else {
      startSessionClient()
    }
  }, [enterBatchMode, releaseMicrophone, startSessionClient, transcribeBatch])

  const stop = useCallback(async () => {
    if (stoppingPromiseRef.current) return stoppingPromiseRef.current
    if (!activeRef.current) return
    activeRef.current = false
    startRunIdRef.current += 1
    setStatus('stopping')
    releaseMicrophone() // no more audio from here on
    if (modeRef.current === 'batch') {
      const rest = segmenterRef.current.flush()
      if (rest) transcribeBatch(rest)
    }
    const client = clientRef.current
    clientRef.current = null
    const pendingStop = Promise.all([client?.stop(), batchChainRef.current]).then(() => {
      setInterim('')
      setActiveProvider(null)
      setStatus((current) => (current === 'stopping' ? 'idle' : current))
      stoppingPromiseRef.current = null
    })
    stoppingPromiseRef.current = pendingStop
    return pendingStop
  }, [releaseMicrophone, transcribeBatch])

  const emergencyTeardown = useCallback(() => {
    activeRef.current = false
    startRunIdRef.current += 1
    releaseMicrophone()
    const client = clientRef.current
    clientRef.current = null
    client?.abort()
  }, [releaseMicrophone])

  useEffect(() => {
    const onVisibilityChange = () => {
      if (
        typeof document !== 'undefined' &&
        document.visibilityState === 'hidden' &&
        (activeRef.current || pipelineRef.current || clientRef.current)
      ) {
        void stop()
      }
    }
    const onUnload = () => {
      emergencyTeardown()
    }
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibilityChange)
    }
    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', onUnload)
      window.addEventListener('beforeunload', onUnload)
    }
    return () => {
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibilityChange)
      }
      if (typeof window !== 'undefined') {
        window.removeEventListener('pagehide', onUnload)
        window.removeEventListener('beforeunload', onUnload)
      }
      emergencyTeardown()
    }
  }, [emergencyTeardown, stop])

  return {
    status,
    mode,
    interim,
    activeProvider,
    detectedLocale,
    languageConfidence,
    error,
    listening: status === 'starting' || status === 'listening' || status === 'reconnecting',
    stopping: status === 'stopping',
    start,
    stop,
    clearError: () => setError(undefined),
  }
}
