const DEFAULT_MAX_ERROR_LENGTH = 180

/**
 * Sanitizes surfaced backend/network error text so HTML, stack traces, control characters,
 * and overly long payloads are never rendered in the UI.
 */
export function sanitizeErrorText(raw: string, maxLength = DEFAULT_MAX_ERROR_LENGTH): string {
  const trimmed = raw.trim()
  if (!trimmed) return ''
  if (/^\s*(?:<!doctype\s+html|<html\b)/i.test(trimmed)) return ''

  const withoutTrace = trimmed
    .split(/\r?\n\s+at\s+|\r?\nTraceback \(most recent call last\):|\r?\n\s*File ".*", line \d+/i)[0] ?? ''

  const cleaned = withoutTrace
    .replace(/<[^>]*>/g, ' ')
    .replace(/[\u0000-\u001f\u007f]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()

  if (!cleaned) return ''
  if (cleaned.length <= maxLength) return cleaned
  return `${cleaned.slice(0, maxLength - 1).trimEnd()}…`
}

/** Parses the integer `Retry-After` header in seconds, when present and positive. */
export function readRetryAfterSeconds(response: Response): number | undefined {
  const raw = response.headers.get('Retry-After')?.trim()
  if (!raw) return undefined
  if (/^\d+$/.test(raw)) {
    const seconds = Number.parseInt(raw, 10)
    return seconds >= 1 ? seconds : undefined
  }
  const timestamp = Date.parse(raw)
  if (Number.isFinite(timestamp)) {
    const deltaSeconds = Math.ceil((timestamp - Date.now()) / 1000)
    return deltaSeconds >= 1 ? deltaSeconds : undefined
  }
  return undefined
}

/** Formats shared HTTP 403, 413, and 429 API error responses for user-facing banners. */
export function describeCommonHttpError(
  status: number,
  action: 'chat' | 'transcribe' | 'synthesize',
  detail?: string,
  retryAfterSeconds?: number,
): string | undefined {
  const safeDetail = detail ? sanitizeErrorText(detail) : ''
  if (status === 401) {
    return safeDetail
      ? `Sign-in required (${safeDetail}).`
      : 'Your session is missing or expired. Please sign in and try again.'
  }
  if (status === 403) {
    return safeDetail
      ? `This browser origin was rejected by the API (${safeDetail}).`
      : 'This browser origin is not allowed by the AURA API. Check AURA_ALLOWED_WEB_ORIGINS.'
  }
  if (status === 413) {
    if (action === 'transcribe') {
      return safeDetail || 'That recording is too large. Try a shorter clip.'
    }
    return safeDetail || 'That request is too large (max 64 KiB). Shorten your text and try again.'
  }
  if (status === 429) {
    return retryAfterSeconds
      ? `Too many requests. Please wait ${retryAfterSeconds}s before trying again.`
      : 'Too many requests. Please wait a moment before trying again.'
  }
  return undefined
}

/** Extracts a sanitized, human-readable `detail` message from an AURA API error response. */
export async function readErrorDetail(response: Response): Promise<string | undefined> {
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body?.detail === 'string') {
      const sanitized = sanitizeErrorText(body.detail)
      if (sanitized) return sanitized
    }
    if (Array.isArray(body?.detail)) {
      const messages = body.detail
        .map((item) =>
          typeof item === 'object' && item !== null && 'msg' in item && typeof item.msg === 'string'
            ? sanitizeErrorText(item.msg, 100)
            : '',
        )
        .filter((msg) => msg.length > 0)
      if (messages.length > 0) {
        const joined = sanitizeErrorText(messages.join('; '))
        return joined || undefined
      }
    }
  } catch {
    // Non-JSON error bodies are ignored; callers fall back to HTTP status messaging.
  }
  return undefined
}
