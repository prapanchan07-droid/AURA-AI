import type { ProvidersResponse } from '../types/providers'
import { formatProviderName } from '../voice/language'
import { CheckIcon } from './Icons'
import { Popover } from './Popover'

interface Props {
  providers: ProvidersResponse | null
  /** Shown while the provider list is not available. */
  unavailableLabel: string
  choice: string
  onChoice: (name: string) => void
  model: string
  onModel: (model: string) => void
}

export function ModelMenu({ providers, unavailableLabel, choice, onChoice, model, onModel }: Props) {
  const defaultName = providers ? formatProviderName(providers.chat.provider) : unavailableLabel
  const label =
    choice === 'auto'
      ? `Server default · ${defaultName}${providers?.chat.is_ai === false ? ' (not AI)' : ''}`
      : formatProviderName(choice)

  return (
    <Popover label={label} title="Chat provider and model" direction="down">
      <p className="menu-heading">Chat provider</p>
      {['auto', ...(providers?.chat.candidates ?? [])].map((name) => (
        <button
          key={name}
          type="button"
          className="menu-item"
          aria-pressed={choice === name}
          onClick={() => onChoice(name)}
        >
          <strong>{name === 'auto' ? `Server default · ${defaultName}` : formatProviderName(name)}</strong>
          {choice === name && <CheckIcon />}
        </button>
      ))}
      <label className="menu-field">
        <span>Model (optional)</span>
        <input
          value={model}
          onChange={(event) => onModel(event.target.value)}
          placeholder="Server default"
          maxLength={100}
        />
      </label>
    </Popover>
  )
}
