# AURA Voice Session contract (v1.3)

WebSocket contract for continuous speech recognition. OpenAPI 3.1 cannot describe WebSockets, so
this document is the source of truth for the endpoint; `openapi.yaml` links here. The batch
`POST /api/v1/speech/transcriptions` endpoint is unchanged and remains the fallback path.

Backend: `apps/api/src/aura_api/speech_session.py`. Frontend: `apps/web/src/voice/` and
`apps/web/src/types/voice.ts`. Change this document first, then both implementations.

## Endpoint

`GET /api/v1/speech/sessions` upgraded to WebSocket (`ws://localhost:8000/api/v1/speech/sessions`).

- **Origin:** a request whose `Origin` header is present and not in the API's allowed web origins
  is refused during the handshake (HTTP 403). A missing `Origin` (non-browser client) is allowed.
  Allowed origins come from `AURA_ALLOWED_WEB_ORIGINS` (default: localhost and 127.0.0.1 `:5173`).
- **Limits:** per client address, concurrent sessions and new sessions per minute are capped; an
  excess handshake is refused (close code 1013). Retry with backoff. Text messages over 4096
  characters are `invalid_message`.
- **Authentication:** none in v1, like the rest of the API. Use only in a private environment.
- **Credentials:** provider keys stay on the server and never appear in any message.
- **One session, one active recognizer at a time.** With routing (see below) a session may move
  to another provider connection after a failure. Sessions are independent; there is no resume
  token.

## Audio

Binary frames of raw PCM: signed 16-bit little-endian, **16 000 Hz, mono**. Recommended frame
~100 ms (3 200 bytes). Each frame must be non-empty, an even number of bytes and at most 65 536
bytes. Total audio per session is capped at `(max_session_seconds + 15) * 32 000` bytes.

## Client -> server messages (JSON text frames)

| Message | Fields | Notes |
| --- | --- | --- |
| `start` | `type: "start"`, `locale?: string \| null` (BCP 47, 2-35 chars), `provider?: string \| null` | Must be the first message, within 10 s of connecting. `null`/omitted locale lets the provider auto-detect. `provider` is a preference (v1.3), see Provider routing. |
| `stop` | `type: "stop"` | Flush: the server finishes pending recognition, then sends `closed` (`client_stop`). |

Audio sent before `start`, an unknown message type or malformed JSON produces
`error` `invalid_message`.

## Server -> client messages (JSON text frames)

| Message | Fields |
| --- | --- |
| `ready` | `type`, `session_id: string`, `max_session_seconds: number`. Audio may be sent after this. |
| `interim` | `type`, `utterance_id: string`, `text: string`, `detected_locale?: string \| null`. Replaces any earlier interim text for the same `utterance_id`. Display only; never submit. |
| `final` | `type`, `utterance_id: string`, `text: string`, `detected_locale: string \| null`, `language_confidence?: number \| null` (0-1). Text is non-empty and final, in the language spoken (never translated). |
| `provider` | `type`, `provider: string`, `reason: "selected" \| "fallback" \| "fallback_partial"`, `previous: string \| null`. Which speech recognizer serves the session (sent after `ready` when several are routed, and again whenever it changes). Informational: it is not a transcript and never carries text. |
| `error` | `type`, `code: ErrorCode`, `message: string` (generic, no provider detail), `retryable: boolean`. |
| `closed` | `type`, `reason: "client_stop" \| "session_expired" \| "error"`. Last message; the server then closes the socket. |

### Provider routing (v1.2)

The server may route a session between recognizers (for example Sarvam and ElevenLabs) and
recover from a provider failure without ending the session. `provider` reports the active
recognizer: `selected` is the initial choice; `fallback` means the session moved to another
provider after a failure and the audio not yet covered by a final transcript was replayed;
`fallback_partial` means the replay may be incomplete, so a few words around the switch may be
missing. Providers report no audio positions, so the server takes the last pause in the audio as
the boundary of a final. Recovery is best-effort: a transcript that spans the switch keeps its
`utterance_id`, and a replayed copy of the last final (same words, three or more) is dropped, but
exactly-once delivery across a switch cannot be guaranteed. If no provider can continue, the usual `provider_failed` error
follows. Clients must ignore `provider` messages they do not understand; v1/v1.1 clients that
ignore unknown message types remain compatible.

`start.provider` (v1.3) asks for a recognizer by name. It applies only when several are routed
and the named one is configured and supports the locale; otherwise it is ignored and the server's
normal order applies. The `provider` message reports what is actually used. Models are chosen by
server configuration and cannot be set per session.

### Utterance IDs and duplicates

`utterance_id` is a server-generated unique string. Every `interim` for an utterance and its
`final` share one ID. The server sends at most one `final` per ID, and IDs are never reused,
including across reconnects. Clients must submit a given `utterance_id` to chat **at most once**
and ignore repeats.

### Error codes

| Code | Retryable | Meaning |
| --- | --- | --- |
| `provider_unavailable` | no | No streaming provider is configured. Clients may use the batch fallback (below) so voice still works with only the batch provider configured. |
| `unsupported_locale` | no | The streaming provider does not support the requested locale. Clients should switch to the batch fallback (VAD + `POST /api/v1/speech/transcriptions`). |
| `provider_failed` | yes | The provider connection failed or returned an invalid result. |
| `session_expired` | yes | The maximum session length was reached. Reconnect and continue. |
| `invalid_message` | no | Protocol violation (bad JSON, bad frame, wrong order). |
| `audio_too_large` | no | A frame or the session total exceeded the limits above. |

Each `error` is followed by `closed` (`session_expired` for expiry, otherwise `error`).

## Batch fallback

When the server answers `unsupported_locale` (or `provider_unavailable`), the web client keeps the
microphone open and switches to phrase-by-phrase mode: it detects the end of each phrase locally
(energy-based voice activity detection), wraps the phrase as WAV and posts it to the existing
`POST /api/v1/speech/transcriptions` endpoint. There is no interim text in this mode. Whether the
batch provider recognizes a given language is a property of that provider, not of this contract.

## Lifecycle, reconnection and buffering

1. Client connects, sends `start`, waits for `ready`.
2. Client streams audio. The server emits `interim`/`final` as speech is recognized
   (provider-side automatic voice activity detection).
3. `stop` ends the session cleanly. Closing the socket without `stop` may lose pending text.
   Before `session_expired` the server also tries, for up to 2 s, to deliver pending text as a
   `final`; audio sent during that time is discarded.
4. On `session_expired`, a retryable `provider_failed`, or an unexpected socket close, the client
   reconnects with a **new** session. While not connected it buffers the most recent audio
   (up to 10 s) and sends it after `ready`. Audio older than that is dropped. A sentence that
   spans the reconnect may be split or partially lost.
5. Retry with backoff (0.5 s, 1 s, 2 s, 4 s, 8 s), then give up and show an error.

## Language support

### Automatic language detection (v1.1)

When `start.locale` is `null`/omitted, the provider detects the language per utterance, so clients
need no language selector and the language may change between utterances. `detected_locale` is a
BCP 47 tag (for example `ta-IN`) when the provider reports one, otherwise `null`;
`language_confidence` is optional and provider-defined. Both are advisory: clients may pass the
tag to chat as a hint but must treat `null` as "unknown", and must not assume romanized text is
English. v1.1 only adds optional fields, so v1 clients keep working.

Language routing is decided by the server. Provider-specific language tables stay server-side.
Tamil (`ta`) is not in Gemini's published streaming table, so when Gemini is the only streaming
provider, `start` with a Tamil locale returns `unsupported_locale`. Sarvam and ElevenLabs accept
Tamil, alone or routed. Recognition quality for any language, including Tamil and
mixed-language speech, is **not** claimed by this contract.

## Chat integration

The server does not call chat. For each `final`, the client submits `text` to the existing
`POST /api/v1/chat/messages` endpoint, one at a time in arrival order.
