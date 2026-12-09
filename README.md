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
python -m uvicorn aura_api.main:app --reload --port 8000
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

Send `POST /api/v1/chat/messages` with a `message` and optional `locale`. The response includes a `conversation_id`; pass it on later requests to continue that conversation. The starter uses a credential-free echo adapter behind the `ChatProvider` interface. Replace that adapter when an LLM provider is selected; do not put provider secrets in this repository.

## Agent workflow

Read [AGENTS.md](AGENTS.md) before working. Codex, Claude Code, and Antigravity should use separate feature branches, coordinate changes through the shared contracts, and review changes through pull requests. Keep secrets out of Git and update example configuration when adding settings.

## Planned architecture (not wired up yet)

- React + TypeScript + Vite frontend; Python + FastAPI backend.
- LiveKit/WebRTC real-time media.
- Supabase/PostgreSQL with pgvector and Redis.
- Provider-agnostic LLM, multilingual ASR/TTS, and vision adapters.
- Future Unreal Engine / MetaHuman avatar renderer.
