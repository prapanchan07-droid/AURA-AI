import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { AuthScreen } from './components/AuthScreen'
import { Composer } from './components/Composer'
import { CloseIcon, SidebarIcon } from './components/Icons'
import { MessageList, type Message } from './components/MessageList'
import { ModelMenu } from './components/ModelMenu'
import { Sidebar, type ApiState } from './components/Sidebar'
import { VoiceMenu, type OutputMode } from './components/VoiceMenu'
import { deleteConversation } from './api/conversations'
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
import { likelyNeedsSearch } from './search'
import {
  SpeechApiError,
  SpeechConnectionError,
  synthesizeSpeech,
} from './api/speech'
import type { ChatMessageResponse, ConversationSummary } from './types/chat'
import type { HealthResponse } from './types/health'
import type { ProvidersResponse } from './types/providers'
import {
  describeDetection,
  describeVoiceProvider,
  formatProviderName,
  inferLocaleFromText,
  isValidBcp47Locale,
  voiceStatusText,
} from './voice/language'
import type { UtteranceMeta } from './voice/utterances'
import { useVoiceSession, type VoiceSpeechPreference } from './voice/useVoiceSession'
import { useConversations } from './useConversations'

const baseConversationStorageKey = 'aura.conversationId'
const NARROW_SCREEN = '(max-width: 800px)'

function getConversationStorageKey(userId: string | null | undefined): string {
  return userId ? `${baseConversationStorageKey}.${userId}` : baseConversationStorageKey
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
  const [searching, setSearching] = useState(false)
  const [chatError, setChatError] = useState<string>()
  // Blank = detect the spoken language automatically (no manual selection needed).
  const [locale, setLocale] = useState('')
  const [lastSpokenLocale, setLastSpokenLocale] = useState<string | null>(null)
  const [outputMode, setOutputMode] = useState<OutputMode>('text')
  const [showVoiceTranscript, setShowVoiceTranscript] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(() => !window.matchMedia(NARROW_SCREEN).matches)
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
  // The thread the microphone was started in; speech is never posted into a different one.
  const voiceGenRef = useRef(0)
  const newChatRef = useRef(handleNewConversation)

  const conversations = useConversations(authUser?.id ?? null)

  // Keep refs synchronized for async callbacks and the long-lived voice session.
  useEffect(() => {
    sendMessageRef.current = sendMessage
    handleBargeInRef.current = handleBargeIn
    newChatRef.current = handleNewConversation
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
      if (voiceGenRef.current !== conversationGenRef.current) return Promise.resolve()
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

    const controller = loadConversation(savedConversationId)
    return () => {
      controller.abort()
      if (historyAbortRef.current === controller) {
        historyAbortRef.current = null
      }
    }
  }, [authReady, conversationStorageKey])

  function rememberConversation(conversationId: string | undefined) {
    try {
      if (conversationId) window.localStorage.setItem(conversationStorageKey, conversationId)
      else window.localStorage.removeItem(conversationStorageKey)
    } catch {
      // Storage may be disabled; the current session can still continue.
    }
  }

  function loadConversation(id: string): AbortController {
    const controller = new AbortController()
    historyAbortRef.current = controller
    const loadGen = conversationGenRef.current
    setLoadingHistory(true)

    getChatHistory(id, controller.signal)
      .then((history) => {
        if (controller.signal.aborted || conversationGenRef.current !== loadGen) return
        conversationIdRef.current = history.conversation_id
        setConversationId(history.conversation_id)
        setMessages(history.messages)
        rememberConversation(history.conversation_id)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || conversationGenRef.current !== loadGen) return
        if (error instanceof ChatApiError && error.status === 404) {
          rememberConversation(undefined)
          conversations.forget(id)
          setConversationId(undefined)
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
          `AURA could not open this conversation${detail}. Please try again.`,
        )
        if (error instanceof ChatConnectionError) setApiState('offline')
      })
      .finally(() => {
        if (!controller.signal.aborted && conversationGenRef.current === loadGen) {
          setLoadingHistory(false)
        }
      })
    return controller
  }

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

  /** Drops everything belonging to the thread on screen. */
  function resetThread() {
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
    void voice.stop()
    voice.clearError()
    stopPlayback()
    abortSynthesis()
  }

  function closeDrawer() {
    if (window.matchMedia(NARROW_SCREEN).matches) setSidebarOpen(false)
  }

  function handleNewConversation() {
    resetThread()
    rememberConversation(undefined)
    closeDrawer()
  }

  function handleSelectConversation(id: string) {
    closeDrawer()
    if (id === conversationIdRef.current) return
    resetThread()
    rememberConversation(id)
    setConversationId(id) // highlight and title at once; history follows
    loadConversation(id)
  }

  async function handleDeleteConversation(item: ConversationSummary) {
    if (!window.confirm(`Delete “${item.title}”? This can’t be undone.`)) return
    try {
      await deleteConversation(item.conversation_id)
    } catch (error) {
      // 404: already gone, so drop it from the list all the same.
      if (!(error instanceof ChatApiError && error.status === 404)) {
        setChatError('AURA could not delete that chat. Please try again.')
        return
      }
    }
    conversations.forget(item.conversation_id)
    if (item.conversation_id === conversationIdRef.current) handleNewConversation()
  }

  async function handleSend() {
    const message = draft.trim()
    if (!message || sending || loadingHistory || chatCooldownSeconds > 0) return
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

    const sendGen = conversationGenRef.current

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
        // Still queued when the user moved to another chat: do not post it there.
        if (conversationGenRef.current !== sendGen) return
        setSearching(Boolean(providers?.web_search?.enabled) && likelyNeedsSearch(message))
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
        rememberConversation(reply.conversation_id)
        setMessages((current) => [...current, reply])
        if (apiState !== 'online' && providers === null) {
          void getProviders().then(setProviders).catch(() => undefined)
        }
        setApiState('online')

        const activeOutputMode = outputModeRef.current
        if (activeOutputMode === 'text_voice' || activeOutputMode === 'voice') {
          const speakLocale = trimmedLocale || lastSpokenLocale || inferLocaleFromText(reply.content)
          void handleSpeak(reply.content, reply.message_id, speakLocale)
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
            rememberConversation(undefined)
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
        void conversations.refresh()
        if (activeChatAbortRef.current === chatController) {
          activeChatAbortRef.current = null
        }
        activeChatSendingRef.current = false
        setSearching(false)
        pendingSendsRef.current = Math.max(0, pendingSendsRef.current - 1)
        if (pendingSendsRef.current === 0) {
          setSending(false)
        }
      }
    })

    chatQueueRef.current = task.catch(() => undefined)
    return task
  }

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'k') return
      event.preventDefault()
      newChatRef.current()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  function handleMic() {
    if (voice.listening) {
      void voice.stop()
      return
    }
    voiceGenRef.current = conversationGenRef.current
    void voice.start()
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

  const transcriptVisible = outputMode !== 'voice' || showVoiceTranscript
  const isEmpty = messages.length === 0 && !loadingHistory && !voice.interim
  const showThread = !isEmpty && transcriptVisible
  const title =
    conversations.items.find((item) => item.conversation_id === conversationId)?.title ??
    messages.find((message) => message.role === 'user')?.content ??
    'New chat'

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

  if (supabaseConfigured && !authUser) {
    return (
      <AuthScreen
        authMode={authMode}
        email={authEmail}
        password={authPassword}
        busy={authBusy}
        error={authError}
        notice={authNotice}
        onEmail={setAuthEmail}
        onPassword={setAuthPassword}
        onSubmit={handleAuthSubmit}
        onGoogle={() => void handleGoogleSignIn()}
        onToggleMode={() => {
          setAuthMode((current) => (current === 'signin' ? 'signup' : 'signin'))
          setAuthError(undefined)
          setAuthNotice(undefined)
        }}
      />
    )
  }

  const errors = [
    { key: 'chat', message: chatError, dismiss: () => setChatError(undefined) },
    { key: 'speech', message: speechError, dismiss: () => setSpeechError(undefined) },
    { key: 'voice', message: voice.error, dismiss: voice.clearError },
  ]
  const statusNotes = [
    // The visible thread already shows its own waiting line.
    showThread && voiceStatus === 'AURA is thinking…' ? null : voiceStatus,
    activeSttNote,
    voice.listening && detection ? `Detected language: ${detection}` : null,
    voice.listening && voice.mode === 'batch'
      ? 'Listening phrase by phrase: live streaming is not available for this setup or language.'
      : null,
  ].filter(Boolean)

  return (
    <div className="shell">
      <Sidebar
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onNewChat={handleNewConversation}
        conversations={conversations.items}
        listStatus={conversations.status}
        signedIn={Boolean(authUser)}
        activeId={conversationId}
        onSelect={handleSelectConversation}
        onDelete={(item) => void handleDeleteConversation(item)}
        onReload={() => void conversations.refresh()}
        apiState={apiState}
        serviceVersion={health ? `${health.service} · v${health.version}` : null}
        onRetry={() => {
          void refreshConnection()
          void conversations.refresh()
        }}
        userEmail={authUser ? authUser.email ?? 'Signed in' : null}
        onSignOut={() => void handleSignOut()}
        signOutBusy={authBusy}
      />

      <main className={`workspace${showThread ? '' : ' is-empty'}`}>
        <header className="workspace-header">
          {!sidebarOpen && (
            <button type="button" className="icon-button" onClick={() => setSidebarOpen(true)} aria-label="Open sidebar">
              <SidebarIcon />
            </button>
          )}
          <ModelMenu
            providers={providers}
            unavailableLabel={apiState === 'checking' ? 'Checking…' : 'Unavailable'}
            choice={chatModelChoice}
            onChoice={setChatModelChoice}
            model={chatModelName}
            onModel={setChatModelName}
          />
          <h1 className="thread-title" title={title}>{title}</h1>
          {outputMode === 'voice' && messages.length > 0 && (
            <button type="button" className="link-button" onClick={() => setShowVoiceTranscript((current) => !current)}>
              {showVoiceTranscript ? 'Hide transcript' : `Show transcript (${messages.length})`}
            </button>
          )}
        </header>

        {showThread ? (
          messages.length === 0 && loadingHistory ? (
            <div className="feed"><p className="typing column">Restoring your conversation…</p></div>
          ) : (
            <MessageList
              messages={messages}
              interim={voice.interim}
              sending={sending}
              searching={searching}
              playingKey={playingMessage}
              synthesizingKey={synthesizingMessage}
              speakDisabled={apiState !== 'online' || synthesizingMessage !== undefined}
              onSpeak={(content, key) => void handleSpeak(content, key)}
            />
          )
        ) : (
          <section className="greeting">
            <div className={`orb${voice.listening || playingMessage ? ' is-active' : ''}`} aria-hidden="true" />
            <p className="greeting-small" role="status">
              {isEmpty
                ? 'Good to see you'
                : playingMessage
                  ? 'Speaking AURA’s reply…'
                  : synthesizingMessage ? 'Preparing speech audio…' : sending ? 'AURA is thinking…' : 'Voice-only mode'}
            </p>
            <h2>{isEmpty ? 'What’s on your mind?' : 'Replies are spoken automatically.'}</h2>
          </section>
        )}

        <div className="dock">
          <div className="column">
            {providers?.chat.is_ai === false && (
              <p className="banner" role="alert">
                Echo mode: replies only repeat your message and are not AI. Configure a chat provider API key on the API server.
              </p>
            )}
            {errors.map((error) =>
              error.message ? (
                <div className="banner" role="alert" key={error.key}>
                  <span>{error.message}</span>
                  <button type="button" onClick={error.dismiss} aria-label={`Dismiss ${error.key} error`}>
                    <CloseIcon />
                  </button>
                </div>
              ) : null,
            )}
            {statusNotes.length > 0 && <p className="status-line" role="status">{statusNotes.join(' · ')}</p>}
            <Composer
              draft={draft}
              onDraft={(value) => {
                setDraft(value)
                setChatError(undefined)
              }}
              onSend={() => void handleSend()}
              sendBlocked={sending || loadingHistory}
              cooldownSeconds={chatCooldownSeconds}
              listening={voice.listening}
              micBusy={voice.stopping}
              micDisabled={
                voice.stopping ||
                (!voice.listening &&
                  (apiState !== 'online' || loadingHistory || synthesizingMessage !== undefined))
              }
              onMic={handleMic}
              controls={
                <VoiceMenu
                  outputMode={outputMode}
                  onOutputMode={setOutputMode}
                  speechPreference={speechPreference}
                  onSpeechPreference={setSpeechPreference}
                  streamingChoice={streamingProviderChoice}
                  onStreamingChoice={setStreamingProviderChoice}
                  batchChoice={batchProviderChoice}
                  onBatchChoice={setBatchProviderChoice}
                  locale={locale}
                  onLocale={setLocale}
                  providers={providers}
                  locked={voice.listening || voice.stopping}
                />
              }
            />
          </div>
        </div>
      </main>
    </div>
  )
}
