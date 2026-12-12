// Energy-based utterance segmenter for the batch fallback (languages the streaming provider
// does not support). Thresholds are starting points and have NOT been tuned on real
// microphones; adjust after manual testing.
export interface SegmenterOptions {
  /** RMS level (0..1) above which a frame counts as speech. */
  speechThreshold: number
  /** Consecutive speech frames needed to start an utterance. */
  minSpeechFrames: number
  /** Silent frames that end an utterance. */
  hangoverFrames: number
  /** Frames of audio kept from before speech was detected. */
  preRollFrames: number
  /** Hard cap; longer speech is cut and submitted. */
  maxUtteranceFrames: number
}

export const DEFAULT_SEGMENTER_OPTIONS: SegmenterOptions = {
  speechThreshold: 0.015,
  minSpeechFrames: 2,
  hangoverFrames: 8,
  preRollFrames: 3,
  maxUtteranceFrames: 300,
}

export function frameRms(frame: Int16Array): number {
  if (frame.length === 0) return 0
  let sum = 0
  for (const sample of frame) sum += (sample / 0x8000) ** 2
  return Math.sqrt(sum / frame.length)
}

function concat(frames: Int16Array[]): Int16Array {
  const out = new Int16Array(frames.reduce((total, frame) => total + frame.length, 0))
  let offset = 0
  for (const frame of frames) {
    out.set(frame, offset)
    offset += frame.length
  }
  return out
}

export class UtteranceSegmenter {
  private readonly options: SegmenterOptions
  private preRoll: Int16Array[] = []
  private utterance: Int16Array[] = []
  private speechRun = 0
  private silenceRun = 0
  private speaking = false

  constructor(options: Partial<SegmenterOptions> = {}) {
    this.options = { ...DEFAULT_SEGMENTER_OPTIONS, ...options }
  }

  /** Feed one frame; returns a finished utterance when one ends, otherwise null. */
  push(frame: Int16Array): Int16Array | null {
    const loud = frameRms(frame) >= this.options.speechThreshold

    if (!this.speaking) {
      this.preRoll.push(frame)
      if (this.preRoll.length > this.options.preRollFrames + this.options.minSpeechFrames) {
        this.preRoll.shift()
      }
      this.speechRun = loud ? this.speechRun + 1 : 0
      if (this.speechRun >= this.options.minSpeechFrames) {
        this.speaking = true
        this.silenceRun = 0
        this.utterance = [...this.preRoll]
        this.preRoll = []
      }
      return null
    }

    this.utterance.push(frame)
    this.silenceRun = loud ? 0 : this.silenceRun + 1
    if (
      this.silenceRun >= this.options.hangoverFrames ||
      this.utterance.length >= this.options.maxUtteranceFrames
    ) {
      return this.finish()
    }
    return null
  }

  /** Returns any utterance still in progress (used when listening stops). */
  flush(): Int16Array | null {
    return this.speaking ? this.finish() : null
  }

  private finish(): Int16Array {
    const samples = concat(this.utterance)
    this.utterance = []
    this.preRoll = []
    this.speaking = false
    this.speechRun = 0
    this.silenceRun = 0
    return samples
  }
}
