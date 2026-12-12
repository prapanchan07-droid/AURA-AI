import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import {
  getInitialAuthUser,
  isSupabaseConfigured,
  signInWithEmail,
  signInWithGoogle,
  signOutUser,
  signUpWithEmail,
  subscribeAuthChanges,
  type AuthUserSummary,
} from './api/auth'
import { describeCommonHttpError, sanitizeErrorText } from './api/errors'
import {
  ChatApiError,
  ChatConnectionError,
  getChatHistory,
  sendChatMessage,
} from './api/chat'
import { getHealth } from './api/health'
import { getProviders } from './api/providers'
import {
  SpeechApiError,
  SpeechConnectionError,
  synthesizeSpeech,
} from './api/speech'
import type { ChatMessageResponse } from './types/chat'
import type { HealthResponse } from './types/health'
import type { ProvidersResponse } from './types/providers'
import {
  SUPPORTED_LOCALES,
  describeDetection,
  describeVoiceProvider,
  formatProviderName,
  inferLocaleFromText,
  isValidBcp47Locale,
  voiceStatusText,
} from './voice/language'
import type { UtteranceMeta } from './voice/utterances'
import { useVoiceSession, type VoiceSpeechPreference } from './voice/useVoiceSession'

type ApiState = 'checking' | 'online' | 'offline'
type OutputMode = 'text_voice' | 'text' | 'voice'
const baseConversationStorageKey = 'aura.conversationId'
const presetLocaleValues = new Set<string>(SUPPORTED_LOCALES.map((item) => item.value))

function getConversationStorageKey(userId: string | null | undefined): string {
  return userId ? `${baseConversationStorageKey}.${userId}` : baseConversationStorageKey
}

type Message =
  | Pick<ChatMessageResponse, 'role' | 'content' | 'created_at' | 'provider' | 'model'>
  | {
    role: 'user'
    content: string
    created_at: string
  }

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function getSavedConversationId(storageKey: string): string | null {
  try {
    const saved = window.localStorage.getItem(storageKey)
    if (!saved) return null
    if (!UUID_RE.test(saved)) {
      window.localStorage.removeItem(storageKey)
      return null
    }
    return saved
  } catch {
    return null
  }
}

export default function App() {
  const supabaseConfigured = isSupabaseConfigured()
  const [authReady, setAuthReady] = useState(!supabaseConfigured)
  const [authUser, setAuthUser] = useState<AuthUserSummary | null>(null)
  const [authMode, setAuthMode] = useState<'signin' | 'signup'>('signin')
  const [authEmail, setAuthEmail] = useState('')
  const [authPassword, setAuthPassword] = useState('')
  const [authBusy, setAuthBusy] = useState(false)
  const [authError, setAuthError] = useState<string>()
  const [authNotice, setAuthNotice] = useState<string>()

  const conversationStorageKey = getConversationStorageKey(authUser?.id)
  const [apiState, setApiState] = useState<ApiState>('checking')
  const [health, setHealth] = useState<HealthResponse | null>(null)
  const [conversationId, setConversationId] = useState<string>()
  const [loadingHistory, setLoadingHistory] = useState(() =>
    supabaseConfigured ? false : Boolean(getSavedConversationId(baseConversationStorageKey)),
  )
  const [messages, setMessages] = useState<Message[]>([])
  const [draft, setDraft] = useState('')
  const [sending, setSending] = useState(false)
  const [chatError, setChatError] = useState<string>()
  // Blank = detect the spoken language automatically (no manual selection needed).
  const [locale, setLocale] = useState('')
  const [customLocaleMode, setCustomLocaleMode] = useState(false)
  const [lastSpokenLocale, setLastSpokenLocale] = useState<string | null>(null)
  const [outputMode, setOutputMode] = useState<OutputMode>('text')
  const [showVoiceTranscript, setShowVoiceTranscript] = useState(false)
  const [speechPreference, setSpeechPreference] = useState<VoiceSpeechPreference>('auto')
  const [streamingProviderChoice, setStreamingProviderChoice] = useState('auto')
  const [batchProviderChoice, setBatchProviderChoice] = useState('auto')
  const [chatModelChoice, setChatModelChoice] = useState('auto')
  const [chatModelName, setChatModelName] = useState('')
  const [chatCooldownSeconds, setChatCooldownSeconds] = useState(0)
  const [providers, setProviders] = useState<ProvidersResponse | null>(null)
  const [speechError, setSpeechError] = useState<string>()
  const [synthesizingMessage, setSynthesizingMessage] = useState<string>()
  const [playingMessage, setPlayingMessage] = useState<string>()

  const audioRef = useRef<HTMLAudioElement | null>(null)
  const audioUrlRef = useRef<string | undefined>(undefined)
  const playingTextRef = useRef<string | null>(null)
  const ttsAbortRef = useRef<AbortController | null>(null)
  const ttsGenRef = useRef(0)
  const activeSynthesisTextRef = useRef<string | null>(null)
  const activeChatAbortRef = useRef<AbortController | null>(null)
  const activeChatSendingRef = useRef(false)
  const interruptedReplyRef = useRef<string | null>(null)
  const sendMessageRef = useRef(sendMessage)
  const handleBargeInRef = useRef(handleBargeIn)
  const outputModeRef = useRef<OutputMode>(outputMode)
  const chatProviderRef = useRef(chatModelChoice)
  const chatModelNameRef = useRef(chatModelName)
  // Updated synchronously so back-to-back turns continue one conversation (keeps history).
  const conversationIdRef = useRef<string | undefined>(undefined)
  const conversationGenRef = useRef(0)
  const historyAbortRef = useRef<AbortController | null>(null)
  const chatQueueRef = useRef<Promise<void>>(Promise.resolve())
  const pendingSendsRef = useRef(0)
  const prevAuthUserIdRef = useRef<string | null | undefined>(undefined)

  // Keep refs synchronized for async callbacks and the long-lived voice session.
  useEffect(() => {
    sendMessageRef.current = sendMessage
    handleBargeInRef.current = handleBargeIn
    outputModeRef.current = outputMode
    chatProviderRef.current = chatModelChoice
    chatModelNameRef.current = chatModelName
  })

  const voice = useVoiceSession({
    locale,
    preferredMode: speechPreference,
    preferredProvider: streamingProviderChoice === 'auto' ? null : streamingProviderChoice,
    preferredBatchProvider: batchProviderChoice === 'auto' ? null : batchProviderChoice,
    onBargeIn: () => {
      handleBargeInRef.current()
    },
    onUtterance: (text, _id, meta?: UtteranceMeta) => {
      if (meta?.detectedLocale) setLastSpokenLocale(meta.detectedLocale)
      return sendMessageRef.current(text, meta?.detectedLocale || locale)
    },
  })

  useEffect(() => {
    if (chatCooldownSeconds <= 0) return
    const timer = window.setTimeout(() => {
      setChatCooldownSeconds((current) => Math.max(0, current - 1))
    }, 1_000)
    return () => window.clearTimeout(timer)
  }, [chatCooldownSeconds])

  const refreshConnection = useCallback(() => {
    setApiState('checking')
    const healthReq = getHealth()
      .then((result) => {
        setHealth(result)
        setApiState('online')
      })
      .catch(() => {
        setApiState('offline')
      })
    const providersReq = getProviders()
      .then((result) => {
        setProviders(result)
      })
      .catch(() => undefined)
    return Promise.all([healthReq, providersReq])
  }, [])

  useEffect(() => {
    if (!supabaseConfigured) {
      setAuthReady(true)
      return
    }
    let active = true
    const unsubscribe = subscribeAuthChanges((nextUser) => {
      if (!active) return
      setAuthUser(nextUser)
    })
    void getInitialAuthUser().then((initialUser) => {
      if (!active) return
      setAuthUser(initialUser)
      setAuthReady(true)
    })
    return () => {
      active = false
      unsubscribe()
    }
  }, [supabaseConfigured])

  useEffect(() => {
    if (!authReady) return
    const nextUserId = authUser?.id ?? null
    if (prevAuthUserIdRef.current === undefined) {
      prevAuthUserIdRef.current = nextUserId
      return
    }
    if (prevAuthUserIdRef.current === nextUserId) return
    prevAuthUserIdRef.current = nextUserId

    conversationGenRef.current += 1
    historyAbortRef.current?.abort()
    historyAbortRef.current = null
    activeChatAbortRef.current?.abort()
    activeChatAbortRef.current = null
    activeChatSendingRef.current = false
    interruptedReplyRef.current = null
    stopPlayback()
    abortSynthesis()
    void voice.stop()
    conversationIdRef.current = undefined
    setConversationId(undefined)
    setMessages([])
    setLastSpokenLocale(null)
    setChatCooldownSeconds(0)
    setChatError(undefined)
    setSpeechError(undefined)
    voice.clearError()
    void getProviders().then(setProviders).catch(() => undefined)
  }, [authReady, authUser?.id])

  useEffect(() => {
    const cleanupAudio = () => {
      audioRef.current?.pause()
      audioRef.current = null
      playingTextRef.current = null
      ttsAbortRef.current?.abort()
      ttsAbortRef.current = null
      if (audioUrlRef.current) {
        URL.revokeObjectURL(audioUrlRef.current)
        audioUrlRef.current = undefined
      }
    }
    window.addEventListener('pagehide', cleanupAudio)
    return () => {
      window.removeEventListener('pagehide', cleanupAudio)
      cleanupAudio()
    }
  }, [])

  useEffect(() => {
    if (!authReady || (supabaseConfigured && !authUser)) return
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
    getProviders()
      .then((result) => {
        if (active) setProviders(result)
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [authReady, authUser, supabaseConfigured])

  useEffect(() => {
    if (!authReady || (supabaseConfigured && !authUser)) return
    const savedConversationId = getSavedConversationId(conversationStorageKey)
    if (!savedConversationId) {
      setLoadingHistory(false)
      return
    }

    const controller = new AbortController()
    historyAbortRef.current = controller
    const loadGen = conversationGenRef.current
    setLoadingHistory(true)

    getChatHistory(savedConversationId, controller.signal)
      .then((history) => {
        if (controller.signal.aborted || conversationGenRef.current !== loadGen) return
        conversationIdRef.current = history.conversation_id
        setConversationId(history.conversation_id)
        setMessages(history.messages)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || conversationGenRef.current !== loadGen) return
        if (error instanceof ChatApiError && error.status === 404) {
          try {
            window.localStorage.removeItem(conversationStorageKey)
          } catch {
            // Storage may be disabled; the current session can still continue.
          }
          return
        }
        if (error instanceof ChatApiError && error.status === 401) {
          setChatError(describeCommonHttpError(401, 'chat', error.detail))
          return
        }
        if (error instanceof ChatApiError && error.status === 403) {
          setChatError(describeCommonHttpError(403, 'chat', error.detail))
          return
        }
        const safeDetail = error instanceof ChatApiError && error.detail ? sanitizeErrorText(error.detail) : ''
        const detail = safeDetail ? ` (${safeDetail})` : ''
        setChatError(
          `AURA could not restore this conversation${detail}. Your saved conversation ID is kept.`,
        )
        if (error instanceof ChatConnectionError) setApiState('offline')
      })
      .finally(() => {
        if (!controller.signal.aborted && conversationGenRef.current === loadGen) {
          setLoadingHistory(false)
        }
      })

    return () => {
      controller.abort()
      if (historyAbortRef.current === controller) {
        historyAbortRef.current = null
      }
    }
  }, [authReady, conversationStorageKey])

  function stopPlayback() {
    audioRef.current?.pause()
    audioRef.current = null
    playingTextRef.current = null
    if (audioUrlRef.current) URL.revokeObjectURL(audioUrlRef.current)
    audioUrlRef.current = undefined
    setPlayingMessage(undefined)
  }

  function abortSynthesis() {
    ttsGenRef.current += 1
    ttsAbortRef.current?.abort()
    ttsAbortRef.current = null
    activeSynthesisTextRef.current = null
    setSynthesizingMessage(undefined)
  }

  function handleBargeIn() {
    const playingText = playingTextRef.current
    const synthText = activeSynthesisTextRef.current
    const chatInFlight = activeChatSendingRef.current
    if (!playingText && !synthText && !chatInFlight) return

    const interrupted = playingText || synthText || 'AURA was replying when interrupted.'
    stopPlayback()
    abortSynthesis()
    if (chatInFlight) {
      activeChatAbortRef.current?.abort()
      activeChatAbortRef.current = null
    }
    interruptedReplyRef.current = interrupted.slice(0, 500)
    setSpeechError(undefined)
  }

  function explainSpeechError(error: unknown, action: 'transcribe' | 'synthesize') {
    if (error instanceof SpeechConnectionError) return 'AURA speech service is unreachable.'
    if (error instanceof SpeechApiError) {
      const common = describeCommonHttpError(
        error.status,
        action,
        error.detail,
        error.retryAfterSeconds,
      )
      if (common) return common
      const detail = error.detail ? sanitizeErrorText(error.detail) : ''
      const suffix = detail ? `: ${detail}` : ''
      if (error.status === 503) {
        return detail || 'Speech providers are not configured yet. Text chat is still available.'
      }
      if (error.status === 415) {
        return detail || 'The speech provider does not support this recording format.'
      }
      if (error.status === 422) {
        return detail || 'Check the audio and language tag, then try again.'
      }
      if (error.status === 502 && action === 'synthesize') {
        return detail
          ? `AURA speech synthesis failed after retrying: ${detail}. Text replies remain available.`
          : 'AURA speech synthesis failed after retrying. Text replies remain available.'
      }
      return `AURA could not ${action === 'transcribe' ? 'transcribe that recording' : 'create speech audio'}${suffix}.`
    }
    return action === 'transcribe'
      ? 'AURA could not transcribe that recording.'
      : 'AURA could not play that response.'
  }

  async function handleSpeak(text: string, messageKey: string, preferredLocale?: string) {
    if (playingMessage === messageKey) {
      stopPlayback()
      return
    }
    const rawLocale = (preferredLocale ?? (locale.trim() || lastSpokenLocale || '')).trim()
    if (rawLocale && !isValidBcp47Locale(rawLocale)) {
      setSpeechError('Enter a valid BCP 47 language tag (e.g. en-IN or ta-IN), or choose Auto-detect.')
      return
    }
    const speechLocale = rawLocale || inferLocaleFromText(text)
    stopPlayback()
    abortSynthesis()
    const synthGen = ++ttsGenRef.current
    const controller = new AbortController()
    ttsAbortRef.current = controller
    activeSynthesisTextRef.current = text
    setSpeechError(undefined)
    setSynthesizingMessage(messageKey)
    try {
      const result = await synthesizeSpeech(
        { text, locale: speechLocale },
        undefined,
        controller.signal,
      )
      if (controller.signal.aborted || ttsGenRef.current !== synthGen) return
      const url = URL.createObjectURL(result.audio)
      const player = new Audio(url)
      audioUrlRef.current = url
      audioRef.current = player
      playingTextRef.current = text
      player.onended = stopPlayback
      player.onerror = () => {
        stopPlayback()
        setSpeechError('AURA returned audio that this browser could not play.')
      }
      await player.play()
      if (controller.signal.aborted || ttsGenRef.current !== synthGen) {
        stopPlayback()
        return
      }
      setPlayingMessage(messageKey)
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return
      stopPlayback()
      setSpeechError(explainSpeechError(error, 'synthesize'))
    } finally {
      if (ttsAbortRef.current === controller) ttsAbortRef.current = null
      if (ttsGenRef.current === synthGen) {
        activeSynthesisTextRef.current = null
        setSynthesizingMessage(undefined)
      }
    }
  }

  async function handleAuthSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const email = authEmail.trim()
    if (!email || !authPassword || authBusy) return
    setAuthBusy(true)
    setAuthError(undefined)
    setAuthNotice(undefined)
    try {
      if (authMode === 'signin') {
        const result = await signInWithEmail(email, authPassword)
        if (result.error) {
          setAuthError(result.error)
          return
        }
        setAuthUser(result.user)
        setAuthPassword('')
      } else {
        const result = await signUpWithEmail(email, authPassword)
        if (result.error) {
          setAuthError(result.error)
          return
        }
        setAuthPassword('')
        if (result.needsConfirmation) {
          setAuthNotice('Check your email to confirm your account before signing in.')
          setAuthMode('signin')
        } else {
          setAuthUser(result.user)
        }
      }
    } finally {
      setAuthBusy(false)
    }
  }

  async function handleSignOut() {
    if (authBusy) return
    setAuthBusy(true)
    setAuthError(undefined)
    setAuthNotice(undefined)
    const activeStorageKey = conversationStorageKey
    try {
      window.localStorage.removeItem(activeStorageKey)
    } catch {
      // Ignore storage error.
    }
    try {
      const result = await signOutUser()
      if (result.error) setAuthError(result.error)
      setAuthUser(null)
    } finally {
      setAuthBusy(false)
    }
  }

  async function handleGoogleSignIn() {
    if (authBusy) return
    setAuthBusy(true)
    setAuthError(undefined)
    setAuthNotice(undefined)
    try {
      const result = await signInWithGoogle()
      if (result.error) setAuthError(result.error)
    } finally {
      setAuthBusy(false)
    }
  }

  function handleNewConversation() {
    conversationGenRef.current += 1
    historyAbortRef.current?.abort()
    historyAbortRef.current = null
    activeChatAbortRef.current?.abort()
    activeChatAbortRef.current = null
    activeChatSendingRef.current = false
    interruptedReplyRef.current = null
    setLoadingHistory(false)
    conversationIdRef.current = undefined
    setConversationId(undefined)
    setMessages([])
    setLastSpokenLocale(null)
    setChatCooldownSeconds(0)
    setChatError(undefined)
    setSpeechError(undefined)
    voice.clearError()
    stopPlayback()
    abortSynthesis()
    try {
      window.localStorage.removeItem(conversationStorageKey)
    } catch {
      // Ignore disabled storage.
    }
  }

  async function handleSend(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const message = draft.trim()
    if (!message || sending || chatCooldownSeconds > 0) return

    const trimmedLocale = locale.trim()
    if (trimmedLocale && !isValidBcp47Locale(trimmedLocale)) {
      setChatError('Enter a valid BCP 47 language tag (e.g. en-IN or ta-IN), or choose Auto-detect.')
      return
    }

    setDraft('')
    await sendMessage(message)
  }

  // Serialized across typed and spoken inputs so concurrent turns never race or corrupt state.
  function sendMessage(message: string, messageLocale = locale): Promise<void> {
    const trimmedLocale = messageLocale.trim()
    if (trimmedLocale && !isValidBcp47Locale(trimmedLocale)) {
      setChatError('Enter a valid BCP 47 language tag (e.g. en-IN or ta-IN), or choose Auto-detect.')
      return Promise.resolve()
    }

    // Cancel any pending initial history load so it cannot overwrite messages sent right away.
    const sendGen = conversationGenRef.current + (loadingHistory ? 1 : 0)
    if (loadingHistory) {
      conversationGenRef.current = sendGen
      historyAbortRef.current?.abort()
      historyAbortRef.current = null
      setLoadingHistory(false)
    }

    const optimisticMessage: Message = {
      role: 'user',
      content: message,
      created_at: new Date().toISOString(),
    }

    setChatError(undefined)
    setMessages((current) => [...current, optimisticMessage])
    pendingSendsRef.current += 1
    setSending(true)

    const task = chatQueueRef.current.then(async () => {
      const chatController = new AbortController()
      activeChatAbortRef.current = chatController
      activeChatSendingRef.current = true
      const interruptedReply = interruptedReplyRef.current
      interruptedReplyRef.current = null
      try {
        const preferredProvider =
          chatProviderRef.current !== 'auto' ? chatProviderRef.current : undefined
        const preferredModel = chatModelNameRef.current.trim() || undefined
        const baseRequest = {
          ...(conversationIdRef.current ? { conversation_id: conversationIdRef.current } : {}),
          message,
          ...(trimmedLocale ? { locale: trimmedLocale } : {}),
          ...(preferredProvider ? { provider: preferredProvider } : {}),
          ...(preferredModel ? { model: preferredModel } : {}),
        }
        let reply: ChatMessageResponse
        try {
          reply = await sendChatMessage(
            {
              ...baseRequest,
              ...(interruptedReply ? { interrupted_reply: interruptedReply } : {}),
            },
            chatController.signal,
          )
        } catch (firstError) {
          if (
            interruptedReply &&
            firstError instanceof ChatApiError &&
            firstError.status === 422 &&
            !chatController.signal.aborted
          ) {
            const contextPrefix = `[Context: user interrupted AURA's previous reply ("${interruptedReply.slice(0, 180)}")]\n`
            const contextualMessage = `${contextPrefix}${message}`.slice(0, 4000)
            reply = await sendChatMessage(
              { ...baseRequest, message: contextualMessage },
              chatController.signal,
            )
          } else {
            throw firstError
          }
        }
        if (chatController.signal.aborted || conversationGenRef.current !== sendGen) return

        conversationIdRef.current = reply.conversation_id
        setConversationId(reply.conversation_id)
        try {
          window.localStorage.setItem(conversationStorageKey, reply.conversation_id)
        } catch {
          // The conversation remains available until this page is closed.
        }
        let replyIndex = 0
        setMessages((current) => {
          replyIndex = current.length
          return [...current, reply]
        })
        if (apiState !== 'online' && providers === null) {
          void getProviders().then(setProviders).catch(() => undefined)
        }
        setApiState('online')

        const activeOutputMode = outputModeRef.current
        if (activeOutputMode === 'text_voice' || activeOutputMode === 'voice') {
          const speakLocale = trimmedLocale || lastSpokenLocale || inferLocaleFromText(reply.content)
          void handleSpeak(reply.content, `${reply.created_at}-${replyIndex}`, speakLocale)
        }
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return
        if (conversationGenRef.current !== sendGen) return
        setMessages((current) => current.filter((item) => item !== optimisticMessage))
        setDraft((current) => (current.trim() ? `${current.trimEnd()} ${message}` : message))

        if (error instanceof ChatConnectionError) {
          setChatError('AURA is unreachable. Your message is back in the draft.')
          setApiState('offline')
        } else if (error instanceof ChatApiError) {
          setApiState('online')
          const commonError = describeCommonHttpError(
            error.status,
            'chat',
            error.detail,
            error.retryAfterSeconds,
          )
          if (commonError) {
            if (error.status === 429 && error.retryAfterSeconds) {
              setChatCooldownSeconds(Math.min(error.retryAfterSeconds, 300))
            }
            setChatError(commonError)
          } else if (error.status === 404) {
            conversationIdRef.current = undefined
            setConversationId(undefined)
            try {
              window.localStorage.removeItem(conversationStorageKey)
            } catch {
              // Ignore storage error.
            }
            const safeDetail = error.detail ? sanitizeErrorText(error.detail) : ''
            const detail = safeDetail ? ` (${safeDetail})` : ''
            setChatError(
              `Previous conversation expired or was not found${detail}. Resetting — send again to start fresh.`,
            )
          } else if (error.status === 422) {
            const safeDetail = error.detail ? sanitizeErrorText(error.detail) : ''
            setChatError(
              safeDetail
                ? `AURA could not accept that message: ${safeDetail}`
                : 'AURA could not accept that message. Edit it and try again.',
            )
          } else {
            const safeDetail = error.detail ? sanitizeErrorText(error.detail) : ''
            const detail = safeDetail ? `: ${safeDetail}` : ''
            setChatError(
              `AURA received the request but could not reply${detail}. Your message is back in the draft.`,
            )
          }
        } else {
          setApiState('online')
          setChatError('AURA returned an unreadable reply. Your message is back in the draft.')
        }
      } finally {
        if (activeChatAbortRef.current === chatController) {
          activeChatAbortRef.current = null
        }
        activeChatSendingRef.current = false
        pendingSendsRef.current = Math.max(0, pendingSendsRef.current - 1)
        if (pendingSendsRef.current === 0) {
          setSending(false)
        }
      }
    })

    chatQueueRef.current = task.catch(() => undefined)
    return task
  }

  const detection = describeDetection(
    voice.detectedLocale ?? lastSpokenLocale,
    voice.languageConfidence,
  )
  const voiceStatus = voiceStatusText({
    listening: voice.listening,
    starting: voice.status === 'starting',
    stopping: voice.stopping,
    reconnecting: voice.status === 'reconnecting',
    hasInterim: Boolean(voice.interim),
    thinking: sending,
  })
  const activeSttNote =
    voice.mode === 'batch' && voice.listening
      ? `Batch VAD (${formatProviderName(providers?.batch_speech.provider)})`
      : describeVoiceProvider(voice.activeProvider)

  const chatProviderLabel = providers
    ? `${formatProviderName(providers.chat.provider)}${providers.chat.is_ai === false ? ' (Echo · not AI)' : ' (AI active)'}`
    : apiState === 'checking'
      ? 'Checking…'
      : 'Unavailable'

  const streamingCandidates = providers?.streaming_speech.candidates ?? []
  const streamingStrategy = providers?.streaming_speech.strategy
  const batchCandidates = providers?.batch_speech.candidates ?? []
  const chatCandidates = providers?.chat.candidates ?? []
  const streamingProviderLabel = providers?.streaming_speech.provider
    ? formatProviderName(providers.streaming_speech.provider)
    : 'not configured'
  const batchProviderLabel = providers?.batch_speech.provider
    ? formatProviderName(providers.batch_speech.provider)
    : 'not configured'
  const formatCandidatesNote = (items: string[]) =>
    items.length > 1 ? ` [${items.map((item) => formatProviderName(item)).join(', ')}]` : ''
  const providerNote = providers
    ? `Chat: ${formatProviderName(providers.chat.provider)}${formatCandidatesNote(chatCandidates)}${providers.chat.is_ai === false ? ' (not AI)' : ''} · Live speech: ${streamingProviderLabel}${streamingStrategy ? ` (${streamingStrategy})` : ''}${formatCandidatesNote(streamingCandidates)} · Batch speech: ${batchProviderLabel}${formatCandidatesNote(batchCandidates)}`
    : 'Provider status unavailable'

  const selectLocaleValue = customLocaleMode
    ? '__custom__'
    : presetLocaleValues.has(locale)
      ? locale
      : '__custom__'
  const customLocaleInvalid = Boolean(locale.trim() && !isValidBcp47Locale(locale))

  const transcriptVisible = outputMode !== 'voice' || showVoiceTranscript
  const lastAssistantMessage = [...messages].reverse().find((m) => m.role === 'assistant')

  if (supabaseConfigured && !authReady) {
    return (
      <main className="auth-screen">
        <section className="auth-card auth-card-loading" aria-label="Loading AURA AI">
          <div className="auth-brand">
            <span className="auth-brand-mark" aria-hidden="true">A</span>
            <span className="auth-brand-name">AURA AI</span>
          </div>
          <p className="auth-greeting">Checking your session…</p>
        </section>
      </main>
    )
  }

  if (supabaseConfigured && authReady && !authUser) {
    return (
      <main className="auth-screen">
        <section className="auth-card" aria-label="Account sign in">
          <div className="auth-brand">
            <span className="auth-brand-mark" aria-hidden="true">A</span>
            <span className="auth-brand-name">AURA AI</span>
          </div>
          <h1 className="auth-greeting">
            {authMode === 'signin' ? 'Hi, Welcome Back!' : 'Create your AURA account'}
          </h1>

          <form className="auth-form" onSubmit={handleAuthSubmit}>
            <label className="auth-field" htmlFor="auth-email">
              <span>Username</span>
              <input
                id="auth-email"
                type="email"
                value={authEmail}
                onChange={(event) => setAuthEmail(event.target.value)}
                placeholder="you@example.com"
                autoComplete="email"
                required
                disabled={authBusy}
              />
            </label>

            <label className="auth-field" htmlFor="auth-password">
              <span>Password</span>
              <input
                id="auth-password"
                type="password"
                value={authPassword}
                onChange={(event) => setAuthPassword(event.target.value)}
                placeholder="Enter your password"
                autoComplete={authMode === 'signin' ? 'current-password' : 'new-password'}
                minLength={6}
                required
                disabled={authBusy}
              />
            </label>

            <button className="auth-submit" type="submit" disabled={authBusy}>
              {authBusy ? 'Please wait…' : authMode === 'signin' ? 'Login' : 'Create account'}
            </button>
          </form>

          <div className="auth-divider" aria-hidden="true">
            <span>Or</span>
          </div>

          <button
            className="auth-google"
            type="button"
            onClick={() => void handleGoogleSignIn()}
            disabled={authBusy}
          >
            <svg className="auth-google-icon" viewBox="0 0 24 24" aria-hidden="true">
              <path
                fill="#4285F4"
                d="M23.49 12.27c0-.79-.07-1.54-.2-2.27H12v4.51h6.47a5.54 5.54 0 0 1-2.4 3.64v3.02h3.88c2.27-2.09 3.54-5.17 3.54-8.9z"
              />
              <path
                fill="#34A853"
                d="M12 24c3.24 0 5.95-1.07 7.94-2.91l-3.88-3.02c-1.07.72-2.44 1.15-4.06 1.15-3.12 0-5.77-2.11-6.72-4.96H1.28v3.11A12 12 0 0 0 12 24z"
              />
              <path
                fill="#FBBC05"
                d="M5.28 14.26A7.2 7.2 0 0 1 4.9 12c0-.78.14-1.54.38-2.26V6.63H1.28A12 12 0 0 0 0 12c0 1.94.46 3.77 1.28 5.37l4-3.11z"
              />
              <path
                fill="#EA4335"
                d="M12 4.78c1.76 0 3.34.61 4.58 1.8l3.44-3.44C17.95 1.19 15.24 0 12 0 7.31 0 3.26 2.69 1.28 6.63l4 3.11c.95-2.85 3.6-4.96 6.72-4.96z"
              />
            </svg>
            <span>Continue with Google</span>
          </button>

          <div className="auth-footer">
            <span>{authMode === 'signin' ? 'New to AURA?' : 'Already have an account?'}</span>
            <button
              className="auth-switch"
              type="button"
              disabled={authBusy}
              onClick={() => {
                setAuthMode((current) => (current === 'signin' ? 'signup' : 'signin'))
                setAuthError(undefined)
                setAuthNotice(undefined)
              }}
            >
              {authMode === 'signin' ? 'Create account' : 'Login'}
            </button>
          </div>

          {authError && <p className="auth-error" role="alert">{authError}</p>}
          {authNotice && <p className="auth-notice" role="status">{authNotice}</p>}
        </section>
      </main>
    )
  }

  return (
    <main className="shell">
      <header className="topbar">
        <a className="brand" href="#home" aria-label="AURA AI home">
          <span className="brand-mark" aria-hidden="true">A</span>
          <span>AURA</span>
        </a>
        <div className="topbar-right">
          {supabaseConfigured && authUser ? (
            <div className="auth-pill">
              <span className="auth-user">{authUser.email ?? 'Signed in'}</span>
              <button
                className="auth-button"
                type="button"
                onClick={() => void handleSignOut()}
                disabled={authBusy}
              >
                Sign out
              </button>
            </div>
          ) : (
            <span className="topbar-label">PERSONAL AI COMPANION</span>
          )}
        </div>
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
          {apiState === 'offline' && (
            <button
              className="retry-button"
              type="button"
              onClick={() => void refreshConnection()}
            >
              Retry
            </button>
          )}
        </div>
      </section>

      <section className="chat-panel" aria-labelledby="chat-title">
        <div className="chat-heading">
          <div>
            <div className="eyebrow"><span className="eyebrow-dot" /> AURA CHAT</div>
            <h2 id="chat-title">What’s on your mind?</h2>
          </div>
          <div className="chat-heading-actions">
            {conversationId && <span className="conversation-label">Conversation active</span>}
            <button
              className="new-chat-button"
              type="button"
              onClick={handleNewConversation}
              disabled={sending || voice.stopping}
            >
              New conversation
            </button>
          </div>
        </div>

        <div className="tool-bar" role="region" aria-label="AI and voice preferences">
          <div className="tool-group">
            <span className="tool-label">Output mode</span>
            <div className="segmented-control" role="group" aria-label="Response output mode">
              <button
                type="button"
                className={outputMode === 'text_voice' ? 'is-active' : undefined}
                aria-pressed={outputMode === 'text_voice'}
                onClick={() => setOutputMode('text_voice')}
              >
                Text + Voice
              </button>
              <button
                type="button"
                className={outputMode === 'text' ? 'is-active' : undefined}
                aria-pressed={outputMode === 'text'}
                onClick={() => setOutputMode('text')}
              >
                Text only
              </button>
              <button
                type="button"
                className={outputMode === 'voice' ? 'is-active' : undefined}
                aria-pressed={outputMode === 'voice'}
                onClick={() => setOutputMode('voice')}
              >
                Voice only
              </button>
            </div>
          </div>

          <label className="tool-select-field" htmlFor="chat-provider-select">
            <span className="tool-label">Chat provider</span>
            <select
              id="chat-provider-select"
              value={chatModelChoice}
              onChange={(event) => setChatModelChoice(event.target.value)}
            >
              <option value="auto">Server default · {chatProviderLabel}</option>
              {chatCandidates.map((candidate) => (
                <option key={candidate} value={candidate}>
                  {formatProviderName(candidate)}
                </option>
              ))}
              {providers?.chat.is_ai === false &&
                !chatCandidates.includes('sarvam') &&
                !chatCandidates.includes('gemini') && (
                  <option value="sarvam" disabled>
                    Sarvam / Gemini AI (configure API key on server)
                  </option>
                )}
            </select>
          </label>

          <label className="tool-select-field" htmlFor="chat-model-input">
            <span className="tool-label">Chat model (optional)</span>
            <input
              id="chat-model-input"
              value={chatModelName}
              onChange={(event) => setChatModelName(event.target.value)}
              placeholder="Server default"
              maxLength={100}
              disabled={sending}
            />
          </label>

          <label className="tool-select-field" htmlFor="speech-mode-select">
            <span className="tool-label">Speech recognition</span>
            <select
              id="speech-mode-select"
              value={speechPreference}
              onChange={(event) => setSpeechPreference(event.target.value as VoiceSpeechPreference)}
              disabled={voice.listening || voice.stopping}
            >
              <option value="auto">
                Auto (Live: {streamingProviderLabel} · Batch: {batchProviderLabel})
              </option>
              <option value="streaming" disabled={providers !== null && !providers.streaming_speech.provider}>
                Live streaming ({streamingProviderLabel})
              </option>
              <option value="batch" disabled={providers !== null && !providers.batch_speech.provider}>
                Batch phrase VAD ({batchProviderLabel})
              </option>
            </select>
          </label>

          {streamingCandidates.length > 0 && speechPreference !== 'batch' && (
            <label className="tool-select-field" htmlFor="streaming-provider-select">
              <span className="tool-label">
                Streaming recognizer{streamingStrategy ? ` (${streamingStrategy})` : ''}
              </span>
              <select
                id="streaming-provider-select"
                value={streamingProviderChoice}
                onChange={(event) => setStreamingProviderChoice(event.target.value)}
                disabled={voice.listening || voice.stopping}
              >
                <option value="auto">
                  Server order{streamingStrategy ? ` · ${streamingStrategy}` : ''}
                </option>
                {streamingCandidates.map((candidate) => (
                  <option key={candidate} value={candidate}>
                    {formatProviderName(candidate)}
                  </option>
                ))}
              </select>
            </label>
          )}

          {batchCandidates.length > 0 && speechPreference !== 'streaming' && (
            <label className="tool-select-field" htmlFor="batch-provider-select">
              <span className="tool-label">Batch recognizer</span>
              <select
                id="batch-provider-select"
                value={batchProviderChoice}
                onChange={(event) => setBatchProviderChoice(event.target.value)}
                disabled={voice.listening || voice.stopping}
              >
                <option value="auto">Server default ({batchProviderLabel})</option>
                {batchCandidates.map((candidate) => (
                  <option key={candidate} value={candidate}>
                    {formatProviderName(candidate)}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        {outputMode === 'voice' && (
          <div className="voice-only-bar">
            <span className="voice-only-summary">
              {playingMessage
                ? 'Speaking AURA’s reply…'
                : synthesizingMessage
                  ? 'Preparing speech audio…'
                  : lastAssistantMessage
                    ? 'Voice-only mode active. Replies are spoken automatically.'
                    : 'Voice-only mode active. Start speaking or send a message.'}
            </span>
            <button
              className="transcript-toggle"
              type="button"
              onClick={() => setShowVoiceTranscript((current) => !current)}
            >
              {showVoiceTranscript ? 'Hide transcript' : `Show transcript (${messages.length})`}
            </button>
          </div>
        )}

        <div
          className={`messages${transcriptVisible ? '' : ' is-sr-only'}`}
          aria-live="polite"
          aria-relevant="additions text"
        >
          {loadingHistory && messages.length === 0 && (
            <p className="empty-chat">Restoring your conversation…</p>
          )}
          {!loadingHistory && messages.length === 0 && (
            <p className="empty-chat">Start with anything, in English, Tamil, Telugu, Kannada or Malayalam. Type, or press Start Listening and speak.</p>
          )}
          {messages.map((message, index) => (
            <article className={`message message-${message.role}`} key={`${message.created_at}-${index}`}>
              <span className="message-author">
                {message.role === 'assistant'
                  ? [
                    'AURA',
                    message.provider ? formatProviderName(message.provider) : null,
                    message.model || null,
                  ]
                    .filter(Boolean)
                    .join(' · ')
                  : 'YOU'}
              </span>
              <p>{message.content}</p>
              {message.role === 'assistant' && (
                <button
                  className="message-audio"
                  type="button"
                  disabled={apiState !== 'online' || synthesizingMessage !== undefined}
                  onClick={() => void handleSpeak(message.content, `${message.created_at}-${index}`)}
                >
                  {playingMessage === `${message.created_at}-${index}`
                    ? 'Stop audio'
                    : synthesizingMessage === `${message.created_at}-${index}` ? 'Preparing audio…' : 'Listen'}
                </button>
              )}
            </article>
          ))}
          {voice.interim && <p className="typing interim" role="status">{voice.interim}…</p>}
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
            <button type="submit" disabled={!draft.trim() || sending || chatCooldownSeconds > 0}>
              {chatCooldownSeconds > 0
                ? `Wait ${chatCooldownSeconds}s`
                : sending
                  ? 'Sending…'
                  : 'Send'}{' '}
              <span aria-hidden="true">↗</span>
            </button>
          </div>
        </form>

        <div className="speech-controls">
          <div className="locale-controls">
            <label className="locale-field" htmlFor="speech-locale-preset">
              Language
              <select
                id="speech-locale-preset"
                value={selectLocaleValue}
                disabled={voice.listening || voice.stopping || synthesizingMessage !== undefined}
                onChange={(event) => {
                  const next = event.target.value
                  if (next === '__custom__') {
                    setCustomLocaleMode(true)
                  } else {
                    setCustomLocaleMode(false)
                    setLocale(next)
                  }
                }}
              >
                {SUPPORTED_LOCALES.map((option) => (
                  <option key={option.label} value={option.value}>
                    {option.label}
                  </option>
                ))}
                <option value="__custom__">Custom BCP 47…</option>
              </select>
            </label>
            {selectLocaleValue === '__custom__' && (
              <label className="locale-field" htmlFor="speech-locale">
                BCP 47 tag
                <input
                  id="speech-locale"
                  value={locale}
                  onChange={(event) => setLocale(event.target.value)}
                  placeholder="e.g. hi-IN"
                  maxLength={35}
                  aria-invalid={customLocaleInvalid}
                  disabled={voice.listening || voice.stopping || synthesizingMessage !== undefined}
                />
              </label>
            )}
          </div>
          <button
            className={`record-button${voice.listening ? ' is-recording' : ''}`}
            type="button"
            onClick={voice.listening ? () => void voice.stop() : () => void voice.start()}
            disabled={
              (!voice.listening && (apiState !== 'online' || customLocaleInvalid)) ||
              voice.stopping ||
              synthesizingMessage !== undefined
            }
          >
            {voice.stopping ? 'Stopping…' : voice.listening ? 'Stop Listening' : 'Start Listening'}
          </button>
        </div>

        {customLocaleInvalid && (
          <p className="chat-error" role="alert">
            Invalid BCP 47 language tag. Use format like en-IN, ta-IN, or zh-Hans-CN.
          </p>
        )}

        {chatError && (
          <div className="error-banner" role="alert">
            <span>{chatError}</span>
            <button type="button" onClick={() => setChatError(undefined)} aria-label="Dismiss chat error">
              ×
            </button>
          </div>
        )}
        {speechError && (
          <div className="error-banner" role="alert">
            <span>{speechError}</span>
            <button type="button" onClick={() => setSpeechError(undefined)} aria-label="Dismiss speech error">
              ×
            </button>
          </div>
        )}
        {voice.error && (
          <div className="error-banner" role="alert">
            <span>{voice.error}</span>
            <button type="button" onClick={voice.clearError} aria-label="Dismiss voice error">
              ×
            </button>
          </div>
        )}
        {voiceStatus && (
          <p className="provider-note voice-status" role="status">{voiceStatus}</p>
        )}
        {activeSttNote && (
          <p className="provider-note voice-status" role="status">{activeSttNote}</p>
        )}
        {voice.listening && detection && (
          <p className="provider-note language-indicator" role="status">Detected language: {detection}</p>
        )}
        {voice.listening && voice.mode === 'batch' && (
          <p className="provider-note" role="status">
            Listening phrase by phrase: live streaming is not available for this setup or language.
          </p>
        )}
        {providers?.chat.is_ai === false && (
          <p className="chat-error provider-warning" role="alert">
            Echo mode: replies only repeat your message and are not AI. Configure a chat provider API key (such as Sarvam or Gemini) on the API server for real answers.
          </p>
        )}
        <p className="provider-note">{providerNote}</p>
      </section>

      <footer className="footer"><span>Built to meet you where you are.</span><span>01 — AURA CORE</span></footer>
    </main>
  )
}
