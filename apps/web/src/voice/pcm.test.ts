import { describe, expect, it } from 'vitest'
import {
  AudioRingBuffer,
  FrameChunker,
  PcmResampler,
  encodeWav,
  floatToInt16,
  int16ToLittleEndianBytes,
} from './pcm'

describe('floatToInt16', () => {
  it('maps the range and clamps out-of-range values', () => {
    expect(floatToInt16(0)).toBe(0)
    expect(floatToInt16(1)).toBe(32767)
    expect(floatToInt16(-1)).toBe(-32768)
    expect(floatToInt16(2)).toBe(32767)
    expect(floatToInt16(-3)).toBe(-32768)
    expect(floatToInt16(0.5)).toBe(16384)
  })
})

describe('PcmResampler', () => {
  it('downsamples 48 kHz to 16 kHz at one third the sample count', () => {
    const resampler = new PcmResampler(48_000)
    const out = resampler.push(new Float32Array(4_800).fill(0.5))
    expect(out.length).toBe(1_600)
    expect(new Set(out)).toEqual(new Set([16384]))
  })

  it('gives the same output however the input is split into chunks', () => {
    const input = Float32Array.from({ length: 4_410 }, (_, i) => Math.sin(i / 20))
    const whole = new PcmResampler(44_100).push(input)
    const parts = new PcmResampler(44_100)
    const pieces = [
      input.slice(0, 1),
      input.slice(1, 130),
      input.slice(130, 1_000),
      input.slice(1_000),
    ]
    const joined = pieces.flatMap((piece) => Array.from(parts.push(piece)))
    expect(joined).toEqual(Array.from(whole))
    expect(whole.length).toBeGreaterThanOrEqual(1_598)
    expect(whole.length).toBeLessThanOrEqual(1_600)
  })

  it('passes 16 kHz input through sample for sample', () => {
    const out = new PcmResampler(16_000).push(Float32Array.from([0, 0.25, 0.5, -0.5]))
    expect(Array.from(out)).toEqual([0, floatToInt16(0.25), floatToInt16(0.5), floatToInt16(-0.5)])
  })

  it('rejects invalid sample rates', () => {
    expect(() => new PcmResampler(0)).toThrow(RangeError)
  })
})

describe('FrameChunker', () => {
  it('emits fixed-size frames and keeps the remainder for the next push', () => {
    const chunker = new FrameChunker(4)
    expect(chunker.push(Int16Array.from([1, 2, 3]))).toEqual([])
    const frames = chunker.push(Int16Array.from([4, 5, 6, 7, 8, 9]))
    expect(frames.map((f) => Array.from(f))).toEqual([
      [1, 2, 3, 4],
      [5, 6, 7, 8],
    ])
    expect(chunker.push(Int16Array.from([10, 11, 12])).map((f) => Array.from(f))).toEqual([
      [9, 10, 11, 12],
    ])
  })
})

describe('int16ToLittleEndianBytes', () => {
  it('writes little-endian two-byte samples', () => {
    const bytes = new Uint8Array(int16ToLittleEndianBytes(Int16Array.from([1, -2, 0x1234])))
    expect(Array.from(bytes)).toEqual([0x01, 0x00, 0xfe, 0xff, 0x34, 0x12])
  })
})

describe('AudioRingBuffer', () => {
  it('drops the oldest frames beyond the byte limit and drains in order', () => {
    const ring = new AudioRingBuffer(6)
    for (const n of [1, 2, 3, 4]) ring.push(new Uint8Array([n, n]).buffer)
    expect(ring.size).toBe(6)
    expect(ring.drain().map((f) => new Uint8Array(f)[0])).toEqual([2, 3, 4])
    expect(ring.size).toBe(0)
    expect(ring.drain()).toEqual([])
  })
})

describe('encodeWav', () => {
  it('produces a valid mono 16-bit PCM header followed by the samples', () => {
    const wav = encodeWav(Int16Array.from([1, -1]), 16_000)
    const view = new DataView(wav)
    const text = (offset: number) => String.fromCharCode(...new Uint8Array(wav, offset, 4))
    expect([text(0), text(8), text(12), text(36)]).toEqual(['RIFF', 'WAVE', 'fmt ', 'data'])
    expect(view.getUint32(4, true)).toBe(36 + 4)
    expect(view.getUint16(22, true)).toBe(1)
    expect(view.getUint32(24, true)).toBe(16_000)
    expect(view.getUint16(34, true)).toBe(16)
    expect(view.getUint32(40, true)).toBe(4)
    expect(view.getInt16(44, true)).toBe(1)
    expect(view.getInt16(46, true)).toBe(-1)
    expect(wav.byteLength).toBe(48)
  })
})
