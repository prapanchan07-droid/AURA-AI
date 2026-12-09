# AURA AI contributor notes

## Project boundaries
- `apps/web`: React + TypeScript + Vite browser application.
- `apps/api`: Python + FastAPI service.
- `contracts`: versioned interfaces shared by frontend and backend. Treat these as the source of truth for cross-service payloads.
- Keep provider-specific AI integrations behind adapters. Do not add a provider dependency without an agreed milestone.
- LiveKit/WebRTC, Supabase/PostgreSQL, pgvector, Redis, vision, and Unreal/MetaHuman are planned architecture, not configured in this starter.

## Agent workflow
- Codex, Claude Code, and Antigravity share the same interfaces and repository.
- Before implementation, agree on the affected interface and file ownership.
- Work on a named feature branch; do not commit directly to the default branch.
- Submit changes as a pull request for review. Keep each change focused and update the contract before changing its implementations.
- Never commit credentials or real `.env` files. Update `.env.example` when configuration changes.
