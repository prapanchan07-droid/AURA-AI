import type { ProvidersResponse } from '../types/providers'
import { getAuthHeaders } from './auth'
import { readErrorDetail } from './errors'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export async function getProviders(): Promise<ProvidersResponse> {
  const response = await fetch(`${apiBaseUrl}/api/v1/providers`, {
    headers: getAuthHeaders(),
  })
  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail ? `AURA API returned ${response.status}: ${detail}` : `AURA API returned ${response.status}`)
  }
  return response.json() as Promise<ProvidersResponse>
}
