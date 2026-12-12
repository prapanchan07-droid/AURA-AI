import { describe, expect, it } from 'vitest'
import { UtteranceSegmenter, frameRms } from './vad'

const loud = (n = 1) => new Int16Array(160).fill(8_000 + n)
const quiet = () => new Int16Array(160)
const opts = { minSpeechFrames: 2, hangoverFrames: 3, preRollFrames: 2, maxUtteranceFrames: 20 }

describe('UtteranceSegmenter', () => {
  it('measures RMS', () => {
    expect(frameRms(new Int16Array(0))).toBe(0)
    expect(frameRms(quiet())).toBe(0)
    expect(frameRms(new Int16Array(4).fill(16_384))).toBeCloseTo(0.5, 5)
  })

  it('ignores silence', () => {
    const segmenter = new UtteranceSegmenter(opts)
    for (let i = 0; i < 50; i += 1) expect(segmenter.push(quiet())).toBeNull()
    expect(segmenter.flush()).toBeNull()
  })

  it('ignores a single loud blip shorter than the minimum speech length', () => {
    const segmenter = new UtteranceSegmenter(opts)
    const frames = [quiet(), loud(), quiet(), quiet(), quiet(), quiet()]
    expect(frames.map((f) => segmenter.push(f)).every((r) => r === null)).toBe(true)
    expect(segmenter.flush()).toBeNull()
  })

  it('emits an utterance, including pre-roll, after the hangover of silence', () => {
    const segmenter = new UtteranceSegmenter(opts)
    segmenter.push(quiet())
    segmenter.push(quiet())
    expect(segmenter.push(loud(1))).toBeNull()
    expect(segmenter.push(loud(2))).toBeNull() // speech detected here
    expect(segmenter.push(loud(3))).toBeNull()
    expect(segmenter.push(quiet())).toBeNull()
    expect(segmenter.push(quiet())).toBeNull()
    const utterance = segmenter.push(quiet()) // third silent frame ends it
    expect(utterance).not.toBeNull()
    expect(utterance!.length % 160).toBe(0)
    // 2 quiet pre-roll + 3 loud + 3 trailing quiet frames at least
    expect(utterance!.length / 160).toBeGreaterThanOrEqual(8)
    expect(Array.from(utterance!.slice(0, 160)).every((s) => s === 0)).toBe(true)
    expect(segmenter.push(quiet())).toBeNull() // back to waiting
  })

  it('cuts very long speech at the maximum length', () => {
    const segmenter = new UtteranceSegmenter(opts)
    let emitted: Int16Array | null = null
    for (let i = 0; i < 100 && !emitted; i += 1) emitted = segmenter.push(loud(i))
    expect(emitted).not.toBeNull()
    expect(emitted!.length / 160).toBeLessThanOrEqual(opts.maxUtteranceFrames)
  })

  it('flush returns the utterance in progress exactly once', () => {
    const segmenter = new UtteranceSegmenter(opts)
    for (let i = 0; i < 4; i += 1) segmenter.push(loud(i))
    expect(segmenter.flush()).not.toBeNull()
    expect(segmenter.flush()).toBeNull()
  })
})
