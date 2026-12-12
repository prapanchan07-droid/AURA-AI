import type {
  SpeechSynthesisRequest,
  SpeechSynthesisResponse,
  SpeechTranscriptionOptions,
  SpeechTranscriptionResponse,
} from '../types/speech'
import { getAuthHeaders } from './auth'
import { readErrorDetail, readRetryAfterSeconds } from './errors'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'
const TTS_TRANSIENT_RETRY_DELAY_MS = 300

export class SpeechApiError extends Error {
  readonly status: number
  readonly detail?: string
  readonly retryAfterSeconds?: number

  constructor(status: number, detail?: string, retryAfterSeconds?: number) {
    super(detail ? `AURA speech API returned ${status}: ${detail}` : `AURA speech API returned ${status}`)
    this.name = 'SpeechApiError'
    this.status = status
    this.detail = detail
    this.retryAfterSeconds = retryAfterSeconds
  }
}

export class SpeechConnectionError extends Error {
  constructor() {
    super('Could not connect to the AURA speech API')
    this.name = 'SpeechConnectionError'
  }
}

function extensionForMime(mime: string): string {
  if (mime.includes('ogg')) return 'ogg'
  if (mime.includes('mp4')) return 'mp4'
  if (mime.includes('m4a')) return 'm4a'
  if (mime.includes('mpeg') || mime.includes('mp3')) return 'mp3'
  if (mime.includes('flac')) return 'flac'
  if (mime.includes('wav') || mime.includes('wave')) return 'wav'
  return 'webm'
}

export async function transcribeAudio(
  audio: Blob,
  locale: string,
  options?: SpeechTranscriptionOptions,
): Promise<SpeechTranscriptionResponse> {
  const form = new FormData()
  const extension = extensionForMime(audio.type.toLowerCase())
  const filename = `recording.${extension}`
  form.append('audio', audio, filename)
  if (locale.trim()) form.append('locale', locale.trim())
  if (options?.provider?.trim()) form.append('provider', options.provider.trim())
  if (options?.model?.trim()) form.append('model', options.model.trim())

  let response: Response
  try {
    response = await fetch(`${apiBaseUrl}/api/v1/speech/transcriptions`, {
      method: 'POST',
      headers: getAuthHeaders(),
      body: form,
    })
  } catch {
    throw new SpeechConnectionError()
  }
  if (!response.ok) {
    throw new SpeechApiError(
      response.status,
      await readErrorDetail(response),
      readRetryAfterSeconds(response),
    )
  }
  return response.json() as Promise<SpeechTranscriptionResponse>
}

function sleepAbortable(ms: number, signal?: AbortSignal): Promise<void> {
  if (ms <= 0) return Promise.resolve()
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

export async function synthesizeSpeech(
  request: SpeechSynthesisRequest,
  retryDelayMs = TTS_TRANSIENT_RETRY_DELAY_MS,
  signal?: AbortSignal,
): Promise<SpeechSynthesisResponse> {
  let response: Response | undefined
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      response = await fetch(`${apiBaseUrl}/api/v1/speech/syntheses`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...getAuthHeaders(),
        },
        body: JSON.stringify(request),
        ...(signal ? { signal } : {}),
      })
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error
      throw new SpeechConnectionError()
    }
    if (response.status === 502 && attempt === 0) {
      await sleepAbortable(retryDelayMs, signal)
      continue
    }
    break
  }
  if (!response) throw new SpeechConnectionError()
  if (!response.ok) {
    throw new SpeechApiError(
      response.status,
      await readErrorDetail(response),
      readRetryAfterSeconds(response),
    )
  }

  const contentType = response.headers.get('Content-Type') ?? 'application/octet-stream'
  if (!contentType.toLowerCase().startsWith('audio/')) throw new SpeechApiError(502)
  const duration = response.headers.get('X-Audio-Duration-Seconds')
  const sampleRate = response.headers.get('X-Audio-Sample-Rate-Hz')
  return {
    audio: await response.blob(),
    contentType,
    ...(duration ? { durationSeconds: Number(duration) } : {}),
    ...(sampleRate ? { sampleRateHz: Number(sampleRate) } : {}),
  }
}
