const FILLER_TOKENS = new Set([
  'um',
  'umm',
  'uh',
  'uhh',
  'er',
  'err',
  'ah',
  'ahh',
  'eh',
  'oh',
  'mm',
  'mmm',
  'hmm',
  'hmmm',
  'mhm',
  'huh',
  'hm',
  'shh',
  'tsk',
  'ha',
  'la',
])

const BARGE_IN_COMMANDS = new Set([
  'stop',
  'wait',
  'pause',
  'cancel',
  'quiet',
  'hold',
  'skip',
  'mute',
  'enough',
])

/**
 * Returns true only for intentional user speech (`final` non-filler transcripts, or sustained
 * multi-word / explicit-command interim speech), ignoring ambient noise and single-syllable fillers.
 */
export function isIntentionalBargeInTranscript(text: string, isFinal: boolean): boolean {
  const normalized = text
    .replace(/[.,!?…\-—'"()[\]{}]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!normalized) return false

  const meaningful = normalized
    .split(' ')
    .filter(Boolean)
    .filter((token) => {
      if (!/[\p{L}\p{N}]/u.test(token)) return false
      return !FILLER_TOKENS.has(token.toLowerCase())
    })

  if (meaningful.length === 0) return false

  if (isFinal) {
    return meaningful.length >= 2 || (meaningful[0]?.length ?? 0) >= 2
  }

  if (meaningful.length >= 2) return true
  const single = meaningful[0] ?? ''
  return BARGE_IN_COMMANDS.has(single.toLowerCase()) || single.length >= 6
}

/**
 * Submits finalized utterances one at a time, in arrival order, and never twice.
 * An utterance ID that was already accepted is ignored (duplicate protection).
 */
export interface UtteranceMeta {
  /** BCP 47 tag reported by the recognizer, or null when unknown. */
  detectedLocale: string | null
  /** 0-1 recognizer confidence in `detectedLocale`, or null. */
  languageConfidence: number | null
}

export class SerialSubmitter {
  private readonly seen = new Set<string>()
  private chain: Promise<void> = Promise.resolve()
  private readonly submit: (
    text: string,
    utteranceId: string,
    meta: UtteranceMeta | undefined,
  ) => Promise<void>
  private readonly maxRememberedIds: number

  constructor(
    submit: (text: string, utteranceId: string, meta: UtteranceMeta | undefined) => Promise<void>,
    maxRememberedIds = 500,
  ) {
    this.submit = submit
    this.maxRememberedIds = maxRememberedIds
  }

  /** Returns false when the ID was already seen or the text is blank. */
  enqueue(utteranceId: string, text: string, meta?: UtteranceMeta): boolean {
    const trimmed = text.trim()
    if (!trimmed || this.seen.has(utteranceId)) return false
    this.seen.add(utteranceId)
    if (this.seen.size > this.maxRememberedIds) {
      const oldest = this.seen.values().next().value
      if (oldest !== undefined) this.seen.delete(oldest)
    }
    this.chain = this.chain
      .then(() => this.submit(trimmed, utteranceId, meta))
      .catch(() => undefined) // one failed submission must not block later utterances
    return true
  }

  /** Resolves when everything queued so far has been submitted. */
  idle(): Promise<void> {
    return this.chain
  }
}
