# AURA AI: Project Context
Root: `C:\Users\vshar\AIML\my_project\AURA AI`. Keep `CONTEXT.md` and `CLAUDE.md` identical. Also read `AGENTS.md`.

## A. Overview
- Vision: cloud-first, multilingual personal AI companion (English, Tamil, Telugu, Kannada, Malayalam, code-mixed).
- Milestone: live voice to text chat (streaming ASR with routing/fallback, Claude/Gemini/Sarvam reasoning, stored history).
- Suggested next priorities (not yet owner-confirmed): apply migration 0002, web sign-in, speech-route auth, live-verify providers, browser E2E test, commit the work.

## B. Stack
- Frontend: React 19, TypeScript, Vite 8, Vitest; npm workspace `@aura/web`; AudioWorklet capture.
- Backend: Python 3.11+, FastAPI, Pydantic, httpx, asyncpg, `websockets` (not listed directly in pyproject), Ruff.
- Database: Supabase PostgreSQL (in-memory fallback when `AURA_DATABASE_URL` is unset).
- AI: chat = Claude Messages / Gemini `generateContent` / Sarvam-105B / OpenAI-compatible / echo; streaming ASR = Sarvam `saaras:v4`, ElevenLabs `scribe_v2_realtime`, Gemini Live; batch ASR = Sarvam, ElevenLabs, OpenAI; TTS = ElevenLabs, Sarvam, OpenAI (MP3). Language detection is done by the ASR provider. No vision. Web search = Serper.
- Communication: REST + one WebSocket. Contracts in `contracts/` (OpenAPI 0.4.0, voice session v1.3).

## C. Architecture
- API base: `VITE_API_BASE_URL`, default `http://localhost:8000`.
- Routes (`/api/v1`): GET `health`, GET `providers`, POST `chat/messages`, GET `chat/conversations` (+ `/{id}/messages`), DELETE `chat/conversations/{id}`, POST `speech/transcriptions`, POST `speech/syntheses`, WS `speech/sessions`.
- Voice: mic -> 16 kHz PCM16 -> WS (`start`, audio, `stop`) -> server `ready/provider/interim/final/error/closed` -> each final is POSTed to `chat/messages` with the detected locale. Session default 540 s (clamp 30-590).
- Batch fallback: if streaming is unavailable or locale unsupported, browser VAD sends WAV phrases to `speech/transcriptions`.
- Streaming ASR: `factory.py` reads all selection config. Two or more eligible providers -> `AsrRouter` (Indian or unknown locale: Sarvam first; other known locale: ElevenLabs first; failover, circuit breaker, audio replay, dedup). Gemini Live joins only if named primary/fallback or sole provider. `AURA_SPEECH_STREAMING_PROVIDER` pins one.
- Chat default: `AURA_LLM_PROVIDER` -> Claude (`ANTHROPIC_API_KEY`) -> Gemini (`GEMINI_API_KEY` or `AURA_SPEECH_GEMINI_API_KEY`, only without `AURA_LLM_*`) -> Sarvam -> OpenAI-compatible -> echo (not AI). `ChatRouter`: named provider, else Sarvam for `ta/te/kn/ml/hi` locales, else default; then the other healthy ones. Transient errors (429/502/503/504/network; Claude also 500/529) get 3 attempts when Claude or Gemini is configured, else 1. Models: `AURA_CLAUDE_CHAT_MODEL` (default `claude-haiku-5-5`), `AURA_GEMINI_CHAT_MODEL` (default `gemini-2.5-flash`; vendor shutdown date 2026-12-01, set a current one).
- Preferences: requests may name `provider`/`model` (voice: `start.provider`). Models and voices must be allow-listed or well-formed (`AURA_*_ALLOWED_MODELS`); anything unavailable or failing falls back.
- Batch ASR/TTS: `SttRouter`/`TtsRouter` (same locale order, OpenAI last; 2 attempts per vendor, then failover). TTS adapts: `bulbul:v2` rejected -> `bulbul:v3`; ElevenLabs uses `eleven_v3` for te/kn/ml. Sarvam REST STT suits clips under 30 s.
- Adaptation: `build_adaptation_block` infers language, tone, length and stated preferences from the conversation's user messages.
- Reasoning: system prompt (reply in user's language) + adaptation block + history (Claude, Gemini, Sarvam: last 40) + message; non-streaming. A Claude refusal returns a fixed reply, with no fallback. Sarvam effort default `low`; one retry without reasoning if the reply is empty due to length.
- Web search (`providers/search/`, needs `SERPER_API_KEY`): Claude and Gemini call a `web_search` tool; Sarvam and OpenAI-compatible get results in the prompt when `needs_web_search` matches; echo never searches. Max 2 searches per message, 5 s timeout; failure never fails the turn. The model sees titles, snippets and site names, not URLs. `sources` is on the live reply only (not stored). `providers.web_search` reports it.
- Persistence: user and assistant rows stored in one transaction only after a successful reply. History ordered by `ordinal`. Browser keeps `aura.conversationId` in localStorage. Titles come from the first user message (no title column, no rename); the list is signed-in only.
- Auth (`auth.py`): off unless a `SUPABASE_*` variable is set. On: chat and history need a bearer token (HS256 via `SUPABASE_JWT_SECRET`, else Supabase `/auth/v1/user` with URL + anon key); conversations are per user (others get 404); unowned rows are hidden. Speech routes, `providers` and `health` need no token. The web app signs in with Supabase and sends the token (not on the voice socket).
- Barge-in: `is_barge_in` / `interrupted_reply` add a delimited prompt block for that answer only.
- Profile (`providers/profile.py`): signed-in users only; counters and fixed labels (register, vocabulary, structure, domain level), never message text. `AURA_USER_PROFILE_ENABLED=false` turns it off.

## D. File map (API paths relative to `apps/api/src/aura_api/`)
- Backend entry / chat + health + providers routes and their models: `main.py`; Supabase auth: `auth.py`
- Origin policy, rate/body limits, safe errors: `security.py`
- Routers: `speech.py` (REST speech + schemas), `speech_session.py` (WebSocket)
- Storage: `conversations.py` (protocol, in-memory), `postgres.py`
- Chat providers: `providers/{chat,chat_router,retry,profile,claude_chat,gemini_chat,sarvam_chat,chat_completions}.py`; search: `providers/search/{serper,intent,session}.py`, web `apps/web/src/search.ts`
- Speech interfaces: `providers/speech/{asr,tts,streaming}.py`
- Speech routing: `providers/speech/{factory,router,tts_router,capabilities}.py`
- Speech adapters: `providers/speech/{sarvam_stt,elevenlabs_stt,gemini_live}.py` (streaming), `{rest_stt,sarvam_tts,elevenlabs_tts,openai,http}.py` (REST)
- Frontend entry: `apps/web/index.html`, `apps/web/src/main.tsx`, `apps/web/src/App.tsx` (state), `apps/web/src/components/*.tsx` (shell UI), `useConversations.ts`, `apps/web/vite.config.ts`
- Frontend API: `apps/web/src/api/{auth,chat,conversations,health,providers,speech,voice}.ts`
- Frontend types: `apps/web/src/types/{chat,health,providers,speech,voice}.ts`
- Frontend voice: `apps/web/src/voice/{useVoiceSession,session,utterances,pcm,vad,language}.ts`, `capture-worklet.js`
- Database: `apps/api/migrations/{0001_conversation_storage,0002_user_ownership_and_profiles}.sql`
- Contracts/config: `contracts/openapi.yaml`, `contracts/voice-session.md`, `.env.example`, `README.md`
- Tests: `apps/api/tests/test_*.py`, `apps/web/src/**/*.test.ts`
- Agent handoffs (git-ignored): `.ai/handoffs/{backend,frontend,qa}.md`

## E. Database (`public`; 0001 verified 2026-12-10, 0002 NOT yet applied or verified)
- `aura_conversations`: `id uuid` PK; `created_at`, `updated_at` `timestamptz NOT NULL DEFAULT now()`.
- `aura_chat_messages`: `id uuid` PK; `conversation_id uuid NOT NULL` FK -> conversations `ON DELETE CASCADE`; `role text NOT NULL` CHECK `user|assistant`; `content text NOT NULL`; `locale text` NULL; `created_at timestamptz NOT NULL DEFAULT now()`; `ordinal bigserial NOT NULL UNIQUE`.
- Indexes: both PKs, unique `ordinal`, `(conversation_id, created_at, id)`.
- RLS is disabled on both; `anon` and `authenticated` have no SELECT/INSERT/UPDATE/DELETE.
- Verified DB has no profile, settings, memory, embedding or provider-config tables; pgvector is not installed.
- 0002 adds `aura_conversations.user_id uuid` NULL (index `(user_id, updated_at DESC)`) and `aura_user_profiles` (`user_id` PK, `profile jsonb`, `updated_at`; RLS on, API roles revoked), with FKs to `auth.users` when present. The API refuses to start on a database without it.

## F. Status (2026-12-13)
Verified with mocks only: API ruff + 211 tests, web 78 Vitest tests and `build:web` (2026-12-13). No live provider or search call verified.
- Round 1: fixed duplicate ElevenLabs finals, router replay/dedup and `stop` grace; added provider/model preferences and style adaptation; OpenAPI 0.4.0.
- Round 2: web wired to 0.4.0 / v1.3 (`build:web` passed 2026-12-11); QA added adaptation, fallback and voice tests.
- Round 3: backend security hardening (section F2) and config docs.
- Round 4: Gemini chat, chat/TTS/batch-STT routers with retry and failover, locale-based routing. Round 5: Claude chat provider, primary when `ANTHROPIC_API_KEY` is set.
- Round 6: Supabase auth, per-user conversations, migration 0002, barge-in context, user profile.
- Round 7: full-viewport chat workspace, conversation list and delete. Round 8 (uncommitted): Serper web search with source links.

| Feature | Status |
|---|---|
| Sarvam, ElevenLabs, Gemini streaming ASR; routing/fallback | Implemented; mock tests; no live run or benchmarks |
| Claude, Gemini and Sarvam-105B reasoning, multilingual replies, language detection | Implemented; mock tests; quality unverified |
| Web search and citations | Serper; mock tests; no live run |
| Conversation history | Implemented; per user when auth is on; live Supabase writes and migration 0002 unverified |
| TTS and batch STT (Sarvam, ElevenLabs, OpenAI) | On when a vendor key is set; mock tests; request shapes from docs only |
| Supabase auth, barge-in context, user profile | Backend and web sign-in; mock tests |
| Token streaming, avatar, vision, memory/embeddings | Not implemented |
| LiveKit/WebRTC, pgvector, Redis, Unreal/MetaHuman | Planned |

Gaps: README omits ElevenLabs, Claude and Gemini chat, routing, allow-list and security variables. `capabilities.py` cites `apps/api/evals/asr`, which does not exist. `AGENTS.md` still calls Supabase planned. ElevenLabs realtime rejects `hi`, so Hindi has no streaming failover. `test_speech_session.py` has been intermittently flaky.

## F2. Security controls (keep these intact)
- Logs carry provider names, error classes and status codes only: never audio, transcripts, chat text, search queries or results, keys or DSNs. Unhandled errors -> generic 500 / WS 1011; 422 never echoes input.
- Origins: `AURA_ALLOWED_WEB_ORIGINS` (exact, no wildcard; default localhost/127.0.0.1 `:5173`). Disallowed Origin -> 403 on writes and WS.
- Limits per client IP on chat and speech: 120/min, 6 concurrent (429; WS close 1013). In-process only.
- Bodies capped while streaming: audio 25 MiB, JSON 64 KiB (413); WS control text 4096 chars.
- Prompt: quoted user preferences are filtered and delimited; `locale` is pattern-checked.
- Search: verified user only (auth off: loopback peer with no forwarding headers); `AURA_SEARCH_RATE_LIMIT_PER_MINUTE` (15) per user/client, no global or daily cap. Results are cleaned, delimited and marked untrusted. Queries (for non-tool providers, the message) go to Serper.
- DB: statement cache off on transaction-pooler port 6543. With auth off, run only in a private environment; speech routes are unauthenticated even with auth on.

## G. Commands (PowerShell; from README and package files)
- Backend setup (`apps/api`): `py -3.11 -m venv .venv; .venv\Scripts\Activate.ps1; python -m pip install -e ".[dev]"`
- Backend run (`apps/api`): `python -m uvicorn aura_api.main:app --reload --port 8000 --env-file ..\..\.env`
- Backend tests (`apps/api`): `python -m unittest discover -s tests`; lint: `ruff check .`
- Frontend (root): `npm install`, then `npm run dev:web`
- Frontend tests (root): `npm run test --workspace @aura/web`
- Production build (root): `npm run build:web`

## H. Strict development rules
0. Parallel agents write status ONLY to their own `.ai/handoffs/<role>.md`; only the agent the owner assigns edits shared docs. Stay inside the assigned paths.
1. Never read `.env` or expose credentials.
2. Never scan ignored folders or dependency directories (`.venv`, `node_modules`, `__pycache__`, `.git`, `Datasets`, caches, `dist`).
3. Never dump complete database tables or user conversation rows.
4. Preserve existing uncommitted changes.
5. Never reset, clean, stash or overwrite existing work.
6. Never switch branches while uncommitted changes exist.
7. Do not commit or push without explicit approval.
8. Do not perform live API calls without permission.
9. Prefer minimal targeted edits.
10. Output only changed functions or unified diffs instead of full-file rewrites.
11. Run relevant tests after each milestone.
12. Do not implement unrelated features without approval.

## I. Git convention
- Atomic, tested milestone commits: `feat:` new functionality, `fix:` bug fixes, `refactor:` structure.
- One logical milestone per commit. Never commit automatically; get explicit approval first.

## J. Context maintenance
- Update when a milestone completes or an API route, provider architecture, model/schema, DB relationship or major file structure changes; not for trivial edits.
- Edit only the relevant lines in `CONTEXT.md`, apply the identical edit to `CLAUDE.md`, keep each under 120 lines.
- Record only verified status; update the file map when paths change; update DB docs only after verified schema changes.
