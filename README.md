# AURA AI

A cloud-first, multilingual personal AI companion. This repository starts with a small web/API foundation; real-time media, AI providers, persistence, vision, and avatar layers will be added behind shared interfaces in later milestones.

## Repository layout

```text
apps/
  api/       FastAPI service
  web/       React + TypeScript + Vite application
contracts/   Cross-service OpenAPI contracts
```

## Prerequisites
- Node.js 20.19+ (or 22.12+); the Vite app uses Vite 8.
- Python 3.11+.

## Start locally

In one terminal, start the API:

```powershell
cd apps/api
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m uvicorn aura_api.main:app --reload --port 8000 --env-file ..\..\.env
```

In a second terminal from the repository root, install and start the web app:

```powershell
npm install
npm run dev:web
```

The web app is at <http://localhost:5173>. The API health route is <http://localhost:8000/api/v1/health>; interactive API docs are at <http://localhost:8000/docs>.

## Shared contract

`contracts/openapi.yaml` is the cross-agent contract for the first API slice. Update it before changing request or response shapes, then keep the FastAPI response model and TypeScript types aligned with it.

## Chat milestone

Send `POST /api/v1/chat/messages` with a `message` and optional `locale`. The response includes a `conversation_id`; pass it on later requests to continue that conversation. `GET /api/v1/chat/conversations/{conversation_id}/messages` returns the stored transcript. The web client remembers the active conversation ID locally and restores its transcript when reopened.

The starter uses a credential-free echo adapter behind the `ChatProvider` interface when no LLM is configured. For any OpenAI-compatible chat-completions endpoint, set `AURA_LLM_BASE_URL` and `AURA_LLM_MODEL` in the local `.env`; set `AURA_LLM_API_KEY` there when the endpoint requires a key. The adapter sends stored conversation history and the optional locale. No vendor SDK is required, and credentials must not go in Git. Copy `.env.example` to `.env` before first use; leave provider settings blank to keep using the echo adapter.

Conversation storage uses an in-memory repository when `AURA_DATABASE_URL` is unset; that mode loses history when the API process restarts. For PostgreSQL or Supabase persistence:

1. Copy `.env.example` to `.env` and set `AURA_DATABASE_URL` to your database connection string.
2. Apply `apps/api/migrations/0001_conversation_storage.sql` using the database SQL console or `psql`.
3. Start the API with `python -m uvicorn aura_api.main:app --reload --port 8000 --env-file ..\..\.env`.

Never commit `.env` or provider credentials. The chat API does not yet include user authentication, so use it only in a private development environment until the auth module is added.

## Speech providers (optional OpenAI)

`POST /api/v1/speech/transcriptions` and `POST /api/v1/speech/syntheses` return `503` until a speech provider is configured; no fake provider is substituted. Speech settings are separate from the chat `AURA_LLM_*` settings. To enable the OpenAI adapters:

1. Create an API key in the OpenAI dashboard and put it in your local `.env` as `AURA_SPEECH_OPENAI_API_KEY`.
2. Set `AURA_SPEECH_ASR_MODEL` (transcription) and/or `AURA_SPEECH_TTS_MODEL` (synthesis). Each direction is enabled only when the key and its model are both set. There are no defaults because OpenAI retires models. As of OpenAI's docs: `gpt-transcribe` is the current transcription model (`whisper-1`, `gpt-4o-transcribe` and `gpt-4o-mini-transcribe` shut down 2027-02-26). For synthesis, `/v1/audio/speech` has no supported non-deprecated model: `tts-1`, `tts-1-hd` and `gpt-4o-mini-tts` shut down 2027-01-06, and the documented replacement (`gpt-realtime-2.1-mini`) is a Realtime API model that is not supported on `/v1/audio/speech`. This adapter does not implement the Realtime flow, so leave `AURA_SPEECH_TTS_MODEL` blank (speech synthesis returns 503) unless you accept the legacy models until their shutdown date.
3. Optionally set `AURA_SPEECH_TTS_VOICE` (default `alloy`) or `AURA_SPEECH_OPENAI_BASE_URL`.
4. Restart the API. Requests use `httpx`; no SDK is needed.

Notes: the BCP 47 locale hint is reduced to its ISO-639-1 code. It is sent as `languages[]` for `gpt-transcribe` (which also reports the detected language, returned as `detected_locale`) and as `language` for the other models, which report none. The `languages[]` multipart encoding follows OpenAI's convention for array fields but is not spelled out in their docs and has not been tested live. Synthesis returns MP3 (`audio/mpeg`) without duration or sample-rate headers, and infers language from the text. Upstream failures return `502` with a generic message; provider responses and credentials are never exposed or logged. Run the mocked tests with `cd apps/api && python -m unittest discover -s tests`.

## Voice sessions (Start Listening)

The web app has one **Start Listening / Stop Listening** button. While listening, the browser streams microphone audio (16 kHz PCM16) to the API over a WebSocket (`/api/v1/speech/sessions`, specified in [contracts/voice-session.md](contracts/voice-session.md)). The API relays it to the streaming provider (Sarvam Saaras v4 by default when `SARVAM_API_KEY` is set; Gemini Live is a configurable alternative), which detects the end of each utterance and, with no language selected, the spoken language. Interim text appears while you speak, with the detected language. Each finalized utterance is sent to the existing chat endpoint, shown as your message, and AURA's text reply follows; listening continues until you stop. There is no TTS or wake word in this milestone. Provider keys stay on the server.

- **Sarvam (preferred):** set `SARVAM_API_KEY` in the root `.env` (server-side only). It enables Saaras v4 streaming transcription with automatic language detection (English, Tamil, Telugu, Kannada, Malayalam and mixes; transcripts keep the original language and are never translated) and Sarvam-105B for replies in the user's language. `AURA_LLM_PROVIDER=echo` forces the non-AI echo placeholder; the web app shows an "Echo mode" warning whenever it is active. Tulu is not supported.
- **Gemini alternative:** set `AURA_SPEECH_GEMINI_API_KEY` and `AURA_SPEECH_GEMINI_MODEL` (see `.env.example`). Sessions are capped (default 540 s; Google documents a 10-minute limit), and the browser reconnects automatically, buffering up to 10 s of audio while reconnecting.
- **Phrase-by-phrase fallback:** if streaming is not configured, or Gemini does not support the chosen language tag, the browser detects phrases locally and sends each one to the existing batch endpoint (OpenAI settings above). There is no interim text in this mode. The silence threshold is an untuned starting value.
- **Languages:** Sarvam recognition and reply quality for Tamil, Telugu, Kannada, Malayalam and code-mixed speech has not been tested live here; verify manually. Gemini's published table (83 codes) does not include Tamil. OpenAI's documentation does not list Tamil for `gpt-transcribe` either, and no Tamil or mixed-language (for example Tanglish) quality has been tested, so none is claimed. Treat those as unverified until you test them manually.
- **Tests:** `cd apps/api && python -m unittest discover -s tests`, and `npm run test --workspace @aura/web` from the repository root. All use mocked providers; none call a live service.

## Agent workflow

Read [AGENTS.md](AGENTS.md) before working. Codex, Claude Code, and Antigravity should use separate feature branches, coordinate changes through the shared contracts, and review changes through pull requests. Keep secrets out of Git and update example configuration when adding settings.

## Planned architecture (not wired up yet)

- React + TypeScript + Vite frontend; Python + FastAPI backend.
- LiveKit/WebRTC real-time media.
- Supabase/PostgreSQL with pgvector and Redis.
- Provider-agnostic LLM, multilingual ASR/TTS, and vision adapters.
- Future Unreal Engine / MetaHuman avatar renderer.
