import { describe, expect, it } from 'vitest'
import contract from '../../../../contracts/voice-session.md?raw'
import { VOICE_ERROR_CODES, VOICE_SERVER_MESSAGE_TYPES } from '../types/voice'

function firstColumnNames(heading: string): string[] {
  const start = contract.indexOf(heading)
  expect(start).toBeGreaterThan(-1)
  const rest = contract.slice(start + heading.length)
  const next = rest.search(/\n#{2,3} /)
  const body = next === -1 ? rest : rest.slice(0, next)
  return [...body.matchAll(/^\| `([a-z_]+)`/gm)].map((match) => match[1] as string)
}

describe('voice-session.md stays in sync with the frontend types', () => {
  it('targets the v1.3 contract', () => {
    expect(contract).toMatch(/^# AURA Voice Session contract \(v1\.3\)/m)
  })

  it('lists exactly the error codes the client understands', () => {
    expect(firstColumnNames('### Error codes').sort()).toEqual([...VOICE_ERROR_CODES].sort())
  })

  it('lists exactly the server message types the client understands', () => {
    expect(firstColumnNames('## Server -> client messages').sort()).toEqual(
      [...VOICE_SERVER_MESSAGE_TYPES].sort(),
    )
  })
})
