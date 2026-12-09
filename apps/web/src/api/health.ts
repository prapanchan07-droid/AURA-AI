import type { HealthResponse } from '../types/health'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000'

export async function getHealth(): Promise<HealthResponse> {
  const response = await fetch(`${apiBaseUrl}/api/v1/health`)
  if (!response.ok) {
    throw new Error(`AURA API returned ${response.status}`)
  }
  return response.json() as Promise<HealthResponse>
}
