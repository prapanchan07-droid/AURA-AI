import { describe, expect, it } from 'vitest'
import {
  describeCommonHttpError,
  readErrorDetail,
  readRetryAfterSeconds,
  sanitizeErrorText,
} from './errors'

describe('sanitizeErrorText', () => {
  it('strips HTML tags, stack traces, control chars, and truncates long strings', () => {
    expect(sanitizeErrorText('<!doctype html><html><body>502 Bad Gateway</body></html>')).toBe('')
    expect(sanitizeErrorText('<b>Bad</b> input\x00\n\tat fn (app.js:1:2)')).toBe('Bad input')
    expect(sanitizeErrorText('Error\nTraceback (most recent call last):\n  File "x.py", line 1')).toBe('Error')
    const long = 'x'.repeat(250)
    const result = sanitizeErrorText(long, 50)
    expect(result.length).toBe(50)
    expect(result.endsWith('…')).toBe(true)
  })
})

describe('readErrorDetail', () => {
  it('extracts and sanitizes FastAPI string and validation array details', async () => {
    const res1 = new Response(JSON.stringify({ detail: '  <i>Missing</i> key\n\tat foo.py  ' }), {
      status: 502,
      headers: { 'Content-Type': 'application/json' },
    })
    expect(await readErrorDetail(res1)).toBe('Missing key')

    const res2 = new Response(
      JSON.stringify({ detail: [{ msg: 'Field required' }, { msg: 'Invalid locale' }] }),
      { status: 422, headers: { 'Content-Type': 'application/json' } },
    )
    expect(await readErrorDetail(res2)).toBe('Field required; Invalid locale')

    const res3 = new Response('<html>500</html>', { status: 500 })
    expect(await readErrorDetail(res3)).toBeUndefined()
  })
})

describe('readRetryAfterSeconds & describeCommonHttpError', () => {
  it('parses Retry-After integer headers and formats 403/413/429 cleanly', () => {
    const res = new Response('', { status: 429, headers: { 'Retry-After': '12' } })
    expect(readRetryAfterSeconds(res)).toBe(12)
    expect(readRetryAfterSeconds(new Response('', { status: 429 }))).toBeUndefined()

    expect(describeCommonHttpError(403, 'chat')).toContain('origin is not allowed')
    expect(describeCommonHttpError(413, 'chat')).toContain('64 KiB')
    expect(describeCommonHttpError(413, 'transcribe')).toContain('shorter clip')
    expect(describeCommonHttpError(429, 'synthesize', undefined, 12)).toBe(
      'Too many requests. Please wait 12s before trying again.',
    )
  })
})
