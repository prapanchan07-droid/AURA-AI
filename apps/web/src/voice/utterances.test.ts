import { describe, expect, it } from 'vitest'
import { SerialSubmitter, isIntentionalBargeInTranscript } from './utterances'

describe('SerialSubmitter', () => {
  it('passes language metadata through and preserves a mid-conversation language change', async () => {
    const seen: Array<[string, string | null | undefined]> = []
    const submitter = new SerialSubmitter(async (text, _id, meta) => {
      seen.push([text, meta?.detectedLocale])
    })
    submitter.enqueue('a', 'வணக்கம்', { detectedLocale: 'ta-IN', languageConfidence: 0.9 })
    submitter.enqueue('b', 'what is the weather', { detectedLocale: 'en-IN', languageConfidence: 0.95 })
    submitter.enqueue('b', 'what is the weather', { detectedLocale: 'en-IN', languageConfidence: 0.95 })
    submitter.enqueue('c', 'no metadata')
    await submitter.idle()
    expect(seen).toEqual([
      ['வணக்கம்', 'ta-IN'],
      ['what is the weather', 'en-IN'],
      ['no metadata', undefined],
    ])
  })

  it('submits in arrival order, one at a time', async () => {
    const log: string[] = []
    let active = 0
    let maxActive = 0
    const submitter = new SerialSubmitter(async (text) => {
      active += 1
      maxActive = Math.max(maxActive, active)
      await new Promise((resolve) => setTimeout(resolve, text === 'first' ? 20 : 0))
      log.push(text)
      active -= 1
    })
    submitter.enqueue('a', 'first')
    submitter.enqueue('b', 'second')
    submitter.enqueue('c', 'third')
    await submitter.idle()
    expect(log).toEqual(['first', 'second', 'third'])
    expect(maxActive).toBe(1)
  })

  it('ignores duplicate utterance IDs and blank text', async () => {
    const log: string[] = []
    const submitter = new SerialSubmitter(async (text, id) => {
      log.push(`${id}:${text}`)
    })
    expect(submitter.enqueue('u1', ' hello ')).toBe(true)
    expect(submitter.enqueue('u1', 'hello again')).toBe(false)
    expect(submitter.enqueue('u2', '   ')).toBe(false)
    expect(submitter.enqueue('u2', 'real')).toBe(true) // blank text did not use up the ID
    await submitter.idle()
    expect(log).toEqual(['u1:hello', 'u2:real'])
  })

  it('keeps going after a failed submission', async () => {
    const log: string[] = []
    const submitter = new SerialSubmitter(async (text) => {
      if (text === 'boom') throw new Error('chat down')
      log.push(text)
    })
    submitter.enqueue('1', 'ok1')
    submitter.enqueue('2', 'boom')
    submitter.enqueue('3', 'ok3')
    await submitter.idle()
    expect(log).toEqual(['ok1', 'ok3'])
  })

  it('forgets only the oldest IDs beyond its memory limit', async () => {
    const submitter = new SerialSubmitter(async () => undefined, 2)
    submitter.enqueue('1', 'a')
    submitter.enqueue('2', 'b')
    submitter.enqueue('3', 'c')
    expect(submitter.enqueue('3', 'c')).toBe(false)
    expect(submitter.enqueue('1', 'a')).toBe(true) // evicted
    await submitter.idle()
  })
})

describe('isIntentionalBargeInTranscript', () => {
  it('ignores ambient noise and single-syllable fillers while accepting intentional speech', () => {
    expect(isIntentionalBargeInTranscript('', false)).toBe(false)
    expect(isIntentionalBargeInTranscript('... !!', true)).toBe(false)
    expect(isIntentionalBargeInTranscript('uh hmm', true)).toBe(false)
    expect(isIntentionalBargeInTranscript('um', false)).toBe(false)
    expect(isIntentionalBargeInTranscript('hi', false)).toBe(false)

    expect(isIntentionalBargeInTranscript('stop', false)).toBe(true)
    expect(isIntentionalBargeInTranscript('wait a second', false)).toBe(true)
    expect(isIntentionalBargeInTranscript('வணக்கம்', false)).toBe(true)
    expect(isIntentionalBargeInTranscript('no', true)).toBe(true)
    expect(isIntentionalBargeInTranscript('tell me more', true)).toBe(true)
  })

  it('does not interrupt on filler or noise fragments, but accepts commands and sustained speech', () => {
    for (const noise of ['um', 'uhh', 'hmm', 'shh', '... !!', '[noise]']) {
      expect(isIntentionalBargeInTranscript(noise, false), noise).toBe(false)
    }
    expect(isIntentionalBargeInTranscript('go', false)).toBe(false)
    expect(isIntentionalBargeInTranscript('stop', false)).toBe(true)
    expect(isIntentionalBargeInTranscript('can you wait', false)).toBe(true)
    expect(isIntentionalBargeInTranscript('a real sentence', true)).toBe(true)
  })
})
