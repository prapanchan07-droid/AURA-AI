export interface ProviderStatus {
  provider: string | null
  is_ai?: boolean | null
  strategy?: string | null
  candidates?: string[] | null
}

/** Mirrors GET /api/v1/providers in contracts/openapi.yaml (names only, never credentials). */
export interface ProvidersResponse {
  chat: ProviderStatus
  streaming_speech: ProviderStatus
  batch_speech: ProviderStatus
  web_search?: { enabled: boolean; provider: string | null }
}
