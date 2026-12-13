import type { ProvidersResponse } from '../types/providers'
import { SUPPORTED_LOCALES, formatProviderName } from '../voice/language'
import type { VoiceSpeechPreference } from '../voice/useVoiceSession'
import { CheckIcon } from './Icons'
import { Popover } from './Popover'

export type OutputMode = 'text_voice' | 'text' | 'voice'

const OUTPUT_MODES: { value: OutputMode; label: string; pill: string; description: string }[] = [
  { value: 'text', label: 'Text only', pill: 'Text only', description: 'Read replies. Audio only when you ask.' },
  { value: 'text_voice', label: 'Text + Voice', pill: 'Voice + Text', description: 'Read replies and hear them aloud.' },
  { value: 'voice', label: 'Voice only', pill: 'Voice only', description: 'Hear replies. The transcript stays hidden.' },
]

interface Props {
  outputMode: OutputMode
  onOutputMode: (mode: OutputMode) => void
  speechPreference: VoiceSpeechPreference
  onSpeechPreference: (preference: VoiceSpeechPreference) => void
  streamingChoice: string
  onStreamingChoice: (name: string) => void
  batchChoice: string
  onBatchChoice: (name: string) => void
  locale: string
  onLocale: (locale: string) => void
  providers: ProvidersResponse | null
  /** Speech settings are fixed while a voice session is running. */
  locked: boolean
}

export function VoiceMenu(props: Props) {
  const { providers, locked, speechPreference } = props
  const streaming = providers?.streaming_speech
  const batch = providers?.batch_speech
  const autoName = streaming?.provider ?? batch?.provider
  const preferences: { value: VoiceSpeechPreference; label: string; disabled: boolean }[] = [
    { value: 'auto', label: autoName ? `Auto · ${formatProviderName(autoName)}` : 'Auto', disabled: false },
    { value: 'streaming', label: 'Live', disabled: providers !== null && !streaming?.provider },
    { value: 'batch', label: 'Batch', disabled: providers !== null && !batch?.provider },
  ]
  const current = OUTPUT_MODES.find((mode) => mode.value === props.outputMode) ?? OUTPUT_MODES[0]!

  const recognizer = (
    label: string,
    value: string,
    candidates: string[],
    onChange: (name: string) => void,
  ) => (
    <label className="menu-field">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)} disabled={locked}>
        <option value="auto">Server default</option>
        {candidates.map((name) => (
          <option key={name} value={name}>{formatProviderName(name)}</option>
        ))}
      </select>
    </label>
  )

  return (
    <Popover label={current.pill} title="Mode and voice settings" direction="up">
      <p className="menu-heading">Output mode</p>
      <div role="group" aria-label="Response output mode">
        {OUTPUT_MODES.map((mode) => (
          <button
            key={mode.value}
            type="button"
            className="menu-item"
            aria-pressed={mode.value === props.outputMode}
            onClick={() => props.onOutputMode(mode.value)}
          >
            <span>
              <strong>{mode.label}</strong>
              <small>{mode.description}</small>
            </span>
            {mode.value === props.outputMode && <CheckIcon />}
          </button>
        ))}
      </div>

      <p className="menu-heading">Speech recognition</p>
      <div className="chips" role="group" aria-label="Speech recognition mode">
        {preferences.map((option) => (
          <button
            key={option.value}
            type="button"
            className="chip"
            aria-pressed={speechPreference === option.value}
            disabled={locked || option.disabled}
            onClick={() => props.onSpeechPreference(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
      {speechPreference !== 'batch' && (streaming?.candidates?.length ?? 0) > 0 &&
        recognizer('Live recognizer', props.streamingChoice, streaming!.candidates!, props.onStreamingChoice)}
      {speechPreference !== 'streaming' && (batch?.candidates?.length ?? 0) > 0 &&
        recognizer('Batch recognizer', props.batchChoice, batch!.candidates!, props.onBatchChoice)}

      <label className="menu-field">
        <span>Language</span>
        <select value={props.locale} onChange={(event) => props.onLocale(event.target.value)} disabled={locked}>
          {SUPPORTED_LOCALES.map((option) => (
            <option key={option.label} value={option.value}>{option.label}</option>
          ))}
        </select>
      </label>
      {providers && (
        <p className="menu-note">
          Live: {streaming?.provider ? formatProviderName(streaming.provider) : 'not configured'} · Batch:{' '}
          {batch?.provider ? formatProviderName(batch.provider) : 'not configured'}
        </p>
      )}
    </Popover>
  )
}
