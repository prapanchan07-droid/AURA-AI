// Audio helpers for the voice session. The wire format is PCM s16le, 16 kHz, mono.
export const TARGET_SAMPLE_RATE = 16_000
export const FRAME_SAMPLES = 1_600 // 100 ms at 16 kHz

export function floatToInt16(value: number): number {
  const clamped = Math.max(-1, Math.min(1, value))
  return Math.round(clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff)
}

/** Exact integer division, immune to floating-point rounding for the sizes used here. */
function floorDiv(numerator: number, denominator: number): number {
  let quotient = Math.floor(numerator / denominator)
  if (quotient * denominator > numerator) quotient -= 1
  else if ((quotient + 1) * denominator <= numerator) quotient += 1
  return quotient
}

/**
 * Streaming downsampler: averages each window of input samples (a simple box filter, which
 * limits aliasing) and converts to Int16. Window edges use exact integer arithmetic, so the
 * output is identical however the input is split into chunks.
 */
export class PcmResampler {
  private readonly inputRate: number
  private readonly outputRate: number
  private carry = new Float32Array(0)
  private outputIndex = 0
  private base = 0 // absolute input index of carry[0]

  constructor(inputSampleRate: number, outputSampleRate = TARGET_SAMPLE_RATE) {
    if (!(inputSampleRate > 0) || !(outputSampleRate > 0)) throw new RangeError('Invalid sample rate')
    this.inputRate = Math.round(inputSampleRate)
    this.outputRate = Math.round(outputSampleRate)
  }

  push(input: Float32Array): Int16Array {
    const data = new Float32Array(this.carry.length + input.length)
    data.set(this.carry)
    data.set(input, this.carry.length)

    const out: number[] = []
    for (;;) {
      const start = floorDiv(this.outputIndex * this.inputRate, this.outputRate) - this.base
      const end = Math.max(
        start + 1,
        floorDiv((this.outputIndex + 1) * this.inputRate, this.outputRate) - this.base,
      )
      if (end > data.length) break
      let sum = 0
      for (let i = start; i < end; i += 1) sum += data[i] ?? 0
      out.push(floatToInt16(sum / (end - start)))
      this.outputIndex += 1
    }

    const nextStart = floorDiv(this.outputIndex * this.inputRate, this.outputRate) - this.base
    const drop = Math.min(Math.max(nextStart, 0), data.length)
    this.carry = data.slice(drop)
    this.base += drop
    return Int16Array.from(out)
  }
}

/** Groups Int16 samples into fixed-size frames (default 100 ms). */
export class FrameChunker {
  private pending = new Int16Array(0)
  private readonly frameSamples: number

  constructor(frameSamples = FRAME_SAMPLES) {
    this.frameSamples = frameSamples
  }

  push(samples: Int16Array): Int16Array[] {
    const data = new Int16Array(this.pending.length + samples.length)
    data.set(this.pending)
    data.set(samples, this.pending.length)
    const frames: Int16Array[] = []
    let offset = 0
    while (data.length - offset >= this.frameSamples) {
      frames.push(data.slice(offset, offset + this.frameSamples))
      offset += this.frameSamples
    }
    this.pending = data.slice(offset)
    return frames
  }
}

export function int16ToLittleEndianBytes(samples: Int16Array): ArrayBuffer {
  const buffer = new ArrayBuffer(samples.length * 2)
  const view = new DataView(buffer)
  samples.forEach((sample, index) => view.setInt16(index * 2, sample, true))
  return buffer
}

/** Keeps the most recent audio while the socket is down; the oldest frames are dropped. */
export class AudioRingBuffer {
  private frames: ArrayBuffer[] = []
  private bytes = 0
  private readonly maxBytes: number

  constructor(maxBytes: number) {
    this.maxBytes = maxBytes
  }

  get size(): number {
    return this.bytes
  }

  push(frame: ArrayBuffer): void {
    this.frames.push(frame)
    this.bytes += frame.byteLength
    while (this.bytes > this.maxBytes && this.frames.length > 0) {
      this.bytes -= this.frames.shift()?.byteLength ?? 0
    }
  }

  drain(): ArrayBuffer[] {
    const frames = this.frames
    this.frames = []
    this.bytes = 0
    return frames
  }
}

/** Wraps PCM16 mono samples in a WAV container for the batch transcription endpoint. */
export function encodeWav(samples: Int16Array, sampleRate = TARGET_SAMPLE_RATE): ArrayBuffer {
  const dataBytes = samples.length * 2
  const buffer = new ArrayBuffer(44 + dataBytes)
  const view = new DataView(buffer)
  const writeText = (offset: number, text: string) => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i))
  }
  writeText(0, 'RIFF')
  view.setUint32(4, 36 + dataBytes, true)
  writeText(8, 'WAVE')
  writeText(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true) // PCM
  view.setUint16(22, 1, true) // mono
  view.setUint32(24, sampleRate, true)
  view.setUint32(28, sampleRate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  writeText(36, 'data')
  view.setUint32(40, dataBytes, true)
  samples.forEach((sample, index) => view.setInt16(44 + index * 2, sample, true))
  return buffer
}
