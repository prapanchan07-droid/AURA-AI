// Keep these types aligned with contracts/openapi.yaml.
export interface SpeechTranscriptionResponse {
  text: string
  detected_locale?: string | null
}

export interface SpeechTranscriptionOptions {
  provider?: string | null
  model?: string | null
}

export interface SpeechSynthesisRequest {
  text: string
  locale: string
  voice?: string | null
  provider?: string | null
  model?: string | null
}

export interface SpeechSynthesisResponse {
  audio: Blob
  contentType: string
  durationSeconds?: number
  sampleRateHz?: number
}
