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
python -m uvicorn aura_api.main:app --reload --port 8000 --env-file .env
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
3. Start the API with `python -m uvicorn aura_api.main:app --reload --port 8000 --env-file .env`.

Never commit `.env` or provider credentials. The chat API does not yet include user authentication, so use it only in a private development environment until the auth module is added.

## Agent workflow

Read [AGENTS.md](AGENTS.md) before working. Codex, Claude Code, and Antigravity should use separate feature branches, coordinate changes through the shared contracts, and review changes through pull requests. Keep secrets out of Git and update example configuration when adding settings.

## Planned architecture (not wired up yet)

- React + TypeScript + Vite frontend; Python + FastAPI backend.
- LiveKit/WebRTC real-time media.
- Supabase/PostgreSQL with pgvector and Redis.
- Provider-agnostic LLM, multilingual ASR/TTS, and vision adapters.
- Future Unreal Engine / MetaHuman avatar renderer.
