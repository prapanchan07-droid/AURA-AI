import { describe, expect, it } from 'vitest'
import { likelyNeedsSearch, safeSources, sourceLabel } from './search'

describe('web search helpers', () => {
  it('guesses which messages will be searched', () => {
    expect(likelyNeedsSearch('What is the weather today?')).toBe(true)
    expect(likelyNeedsSearch('Explain photosynthesis')).toBe(false)
  })

  it('renders only web links', () => {
    const sources = [
      { title: 'ok', url: 'https://www.example.com/a' },
      { title: 'bad', url: 'javascript:alert(1)' },
    ]
    expect(safeSources(sources)).toEqual([sources[0]])
    expect(safeSources(undefined)).toEqual([])
    expect(sourceLabel(sources[0]!)).toBe('example.com')
  })
})
