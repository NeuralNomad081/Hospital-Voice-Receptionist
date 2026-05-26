# Voice AI Hospital Receptionist

A voice-first, stateful AI receptionist for a hospital. A patient signs in, holds a button (or lets a VAD detect speech), asks a question or books an appointment, and hears the assistant reply in near real time. A LangGraph orchestrator on Gemini 2.5 Flash drives the conversation, a Postgres + pgvector RAG layer answers policy questions, an appointment slot table handles bookings, and a bi-directional Google Calendar sync keeps things consistent for staff.

This README is the design narrative — what I built, the pivots I made along the way, and why. The component-level diagrams live in [Architecture.md](Architecture.md). The full audit log lives in [AUDIT.md](AUDIT.md).

---

## What I was solving for

Four constraints drove every call:

1. **Voice latency that feels conversational** — sub-3-second turns on the happy path, no awkward dead air.
2. **HIPAA-conscious by default** — patient audio never persists to disk, logs are PII-scrubbed, transcripts cross the network only once.
3. **Cheap and serverless-deployable** — the option to put this on Vercel + Supabase + Upstash and pay near-zero at low traffic.
4. **Stateful across multi-turn conversations** — the agent remembers earlier turns without dragging the whole transcript through the context window.

Everything below is the consequence of one or more of these.

---

## How the system evolved — the pivots that matter

I built the POC in layers, and at five points I deliberately threw work away and rebuilt. Each one was driven by a concrete failure of the previous design, not by aesthetic preference.

### 1. WebSocket → Server-Sent Events

My first ingress (commit `5d678c9`, "implement FastAPI application and WebSocket API routes") used WebSockets for the audio + response stream. The early plan was bidirectional: client streams PCM up, server streams text + audio back.

I dropped that in favour of **SSE on a single `POST /api/converse`**. Reasons:

- The bidirectional channel was never used in practice — once the client stops speaking, the conversation is one-shot per turn. WebSockets for a one-shot turn was just overhead.
- SSE works over plain HTTPS with a `Bearer` header. No upgrade handshake, no proxy quirks, no separate auth path.
- Vercel's serverless functions support streaming responses but not WebSockets. SSE keeps the door open to serverless.

### 2. FAISS local index → Supabase pgvector

The first RAG implementation (`5b0361c`) built a FAISS index on disk and loaded it at startup. Reason for the switch (`c3d2748` "Migrate vector database from local FAISS to Supabase pgvector"):

- Local FAISS files don't survive across container instances. The moment I imagined this running on two boxes behind a load balancer, the design fell apart.
- pgvector lives in the same Postgres I already need for slots — one less storage system to operate.
- Embedding the index build into the runtime startup was costing me 10-20s of cold start. Moving the build to a one-shot CLI (`scripts/build_index.py`) means runtime only queries.

I wrote a tiny custom `GeminiEmbedding2` LangChain `Embeddings` adapter because `langchain-google-genai`'s built-in class mis-handles `gemini-embedding-2`'s batch response shape. ~30 lines, much cleaner than working around the bug downstream.

### 3. Vanilla HTML/JS frontend → Next.js 16 + Clerk + Silero VAD

The first frontend (`cfdc8a6`) was a single `index.html` + `app.js` + `style.css`. It worked. Three things forced the rewrite (`82aba46` "migrate frontend to Next.js with VAD support"):

- **Auth.** I added Clerk for patient session isolation (`9fd3527`). Doing Clerk-React inside vanilla HTML was hostile. Clerk's middleware story is built around Next.js.
- **Routing.** I added a landing page (`c75bf0c`). Without a real router I was doing `window.location` shenanigans.
- **VAD.** I wanted hands-free voice activity detection. `@ricky0123/vad-web` ships ~25 MB of WASM + ONNX assets and expects to be loaded via dynamic imports — straightforward in Next.js, painful in vanilla.

I deliberately stayed on push-to-talk *and* shipped VAD as an opt-in toggle. Push-to-talk is more predictable for first-time users and avoids the privacy concern of "always listening." VAD is one click away when the user wants it.

### 4. faster-whisper local STT → Groq Whisper API

The original `audio_service` (`ea8d3b7`) loaded `faster-whisper` at startup — int8 CTranslate2, runs fine on a Mac CPU. Two production constraints killed it:

- **Vercel function size limit.** The model + numpy + onnxruntime push the function bundle past Vercel's 250 MB unzipped limit. Pure dealbreaker for the serverless deploy I wanted.
- **Cold start.** A 140 MB model loaded on every cold start. On a serverless platform that's catastrophic; on a long-running container it's merely annoying.

I migrated to Groq's hosted `whisper-large-v3-turbo`:

| Option | p50 latency | $/min | Vercel-compatible | Accuracy |
|---|---|---|---|---|
| Local `faster-whisper base.en` | ~600 ms | $0 | no | OK |
| **Groq `whisper-large-v3-turbo`** | **~300 ms** | **$0.00067** | **yes** | **better** |
| OpenAI `whisper-1` | ~1.4 s | $0.006 | yes | slightly better |
| Deepgram nova-2 | ~250 ms | $0.0043 | yes | best |

Groq won because it's the only option that's simultaneously fast, cheap, and large-model-accurate. A module-level `httpx.AsyncClient` keeps connections warm.

### 5. Background task + `/api/stream` → inline SSE on `POST /api/converse`

My first streaming design split the work in two: the POST returned `202 accepted` and an `asyncio.create_task` did the work in the background, broadcasting events over a separate `GET /api/stream?session_id=…` channel that the client connected to first. Elegant on paper. Terrible in practice:

- On serverless platforms, the background task gets killed when the POST flushes its response. Vercel just stops the process.
- There's a race window where the client's GET hasn't connected before the first event fires; that event broadcasts to nothing and is lost.
- The `ConnectionManager` pub/sub bus pinned the conversation to one Python process. Multi-instance deploys would silently drop events.

I rewrote `/converse` to return the SSE stream **inline** on the same response. Client uses `@microsoft/fetch-event-source` to consume the response body. One HTTP exchange. No background tasks, no second endpoint, no race window, no per-instance state.

### 6. `MemorySaver` → `AsyncPostgresSaver`

LangGraph's `MemorySaver` is what every tutorial uses. For a demo, fine. For anything that scales horizontally, it's a liability — each container has its own copy of conversation state, so the second turn lands on a different box and the patient has to introduce themselves again.

I swapped it for `AsyncPostgresSaver`, writing checkpoints into the same Postgres I already use. Net: three Vercel functions can hand the same conversation between them; restarts don't lose state; historical querying becomes possible. In dev I auto-fall-back to `MemorySaver` so nobody has to spin up Postgres just to see "hello".

### 7. Local container (Fly.io) → Vercel for the backend

After the four serverless rewrites above (Groq STT, inline SSE, PostgresSaver, lazy resource loading), the backend stopped needing a long-running process. I dropped the Fly.io config in favour of deploying both backend and frontend on Vercel as separate projects. Same runtime, same scaling story, one less platform to operate. The Dockerfile stays in the repo as an escape hatch for Railway / Render / Cloud Run.

---

## The agent design — and why LangGraph instead of free-form ReAct

I chose a LangGraph state machine over a single ReAct agent for predictability. In a receptionist context, "creative" tool use is a liability — I want to know exactly when the model is going to call `book_appointment` vs. `gcal_book_appointment` vs. ask a clarifying question. With a state machine the topology is explicit:

```
START → prune → chat → (tools? → prune) → END
```

- **`prune`** is the rolling-summary memory node (`07a01ff` "implement rolling memory pruning"). Naïve truncation loses facts (patient name, the slot they were eyeing). My approach: keep the last 4 exchange pairs verbatim, and when the buffer overflows, summarise the evicted messages with a low-temperature Gemini call and store that summary as a rolling text blob in `state["chat_summary"]`. The next `chat` node prepends it to the system prompt. Cost stays bounded, semantic continuity is preserved.
- **`chat`** rebuilds the system prompt fresh every turn so the model always has current date/time, current hospital timezone, and the rolling summary. Costs a few hundred extra tokens but prevents "what's today's date?" hallucinations.
- **`tools`** is LangChain's prebuilt `ToolNode`.

Two things I deliberately didn't do:

- **No intent classification node** up front. I tested it; the latency cost outweighed the routing improvement. Gemini 2.5 Flash's function-calling is good enough.
- **No `RemoveMessage`-only eviction.** The summariser is the load-bearing piece — without it the model forgets the patient's name three turns in.

One subtle bug in the pruner worth flagging: Gemini's API rejects partial tool-call sequences. The first version of my pruner triggered 400s when a tool-heavy turn happened to land at the split point. The fix is to walk forward to a `HumanMessage` boundary before evicting, so the surviving history always starts cleanly.

---

## Booking — the one real race condition

The flow is a textbook two-step: `check_availability` then `book_appointment`. The trap is the window between the two. Two patients hit `check_availability` for the same specialty within the same second, both see slot #42, both confirm with the LLM, both call `book_appointment(42, ...)`. First wins; second gets an error mid-conversation.

I added a **`SlotReservation` table** with a 90-second TTL:

- `check_availability` upserts a row per surfaced slot for the calling user.
- Slots with a live reservation by *another* user are invisible to my `check_availability`.
- `book_appointment` checks the reservation: held by me → succeed; held by someone else → refuse; free or expired → acquire with `SELECT … FOR UPDATE`.

90 seconds is a UX number — long enough for a "yes that one" turn, short enough that abandoned conversations don't freeze slots. Expired reservations are reaped lazily at the start of every `check_availability`, no cron needed.

Two collateral fixes came with this:

- `UNIQUE(doctor_id, slot_datetime)` constraint, because the old code could insert duplicate slot rows under concurrent calls.
- One `commit()` per `check_availability` instead of ~50 (the old code committed per slot inside a triple-nested loop).

---

## Calendar — why doctor matching is by ID, not by name

The first calendar integration (`d47f84b`) matched events to doctors by substring (`if doctor.name in summary`). Worked, until you imagine two doctors named "James" or "Patel Jr." subset-matching "Patel". String-matching bug waiting to happen.

I now embed `doctor_id` in `extendedProperties.private` on every event I create. Availability checks match by ID first; substring is kept as a legacy fallback. The system prompt instructs the model to pass `doctor_id` to `gcal_book_appointment` — it gets the ID from the `book_appointment` response.

---

## Security posture

The audit doc has the long list. The things worth flagging here:

- **Clerk JWT verification** enforces signature + `iss` + `exp` + `nbf` + `iat`, with optional `aud` when a JWT template is configured. JWKS host derived from the publishable key and cached for the process lifetime — one JWKS fetch per worker, not per request.
- **CORS** uses an allowlist parsed from env. The previous code had a subtle bug where an empty env var split to `[""]`, which matched the empty `Origin` header on simple requests — effectively allowed cross-origin reads with `allow_credentials=True`. Now I filter falsy values and refuse to boot in production with an empty list.
- **Rate limiting** via `slowapi`, keyed on a JWT prefix (not IP) so per-user limits work behind a CDN. 30/min on `/converse`, lower on cheaper endpoints.
- **Body cap** enforced in middleware that reads `Content-Length` *before* reading the body — a 10 GB upload gets 413 without ever buffering bytes.
- **PII logging filter** hashes Clerk user IDs to a stable opaque token, masks emails, masks 10+ digit numbers, truncates raw transcripts. Runs on the root logger, so anything using stdlib `logging` is automatically scrubbed.
- **XSS in chat bubbles** — the original markdown renderer escaped HTML then re-injected raw `<strong>` tags around the escaped content, which is the textbook way to break your own escaping. Rewrote it to build a React element tree from a small tokeniser; `dangerouslySetInnerHTML` is gone.

---

## Scalability — what changes at each step

The architecture scales by replacing layers, not rewriting them.

**At 10 users a day** (demo today):
- Single FastAPI process. No Redis needed (the cache is best-effort — code degrades gracefully). SQLite would even work for the slot DB.
- ~$0/mo.

**At 1,000 users a day:**
- Supabase Postgres for slots + pgvector + LangGraph checkpoints. Upstash Redis for LLM cache, Calendar cache, greeting audio. Backend on Vercel (Python serverless, ASGI).
- The LangGraph checkpointer moves to `AsyncPostgresSaver` — one config switch.
- ~$0-20/mo (Hobby covers it, Pro needed for SSE > 60s).

**At 100,000 users a day:**
- Horizontal scale: Vercel autoscales out of the box; PostgresSaver makes sticky sessions unnecessary because state lives in Postgres.
- Edge-tts will start to crack — swap to a paid TTS with streaming (ElevenLabs / Cartesia).
- Cost goes up roughly linearly with LLM tokens + STT minutes. The cost model is per-turn, not per-active-session, because no per-user resources are pinned.

The critical scalability insight: I removed every piece of in-process state that couldn't be replaced by a database row. The only locality left is the `googleapiclient` discovery doc (one fetch per process) and the Groq HTTP connection pool. Neither prevents horizontal scaling.

---

## What I deliberately did *not* do

Every one of these has a defensible reason rather than "I ran out of time":

- **No Sentry / OpenTelemetry.** POC scope. Terminal logging is sufficient; adding tracing pre-production is YAGNI that calcifies fast.
- **No programmatic confirmation gate before cancellation.** The system prompt instructs the model to confirm; a prompt-injection attack could bypass that. Real fix is a graph node, not a prompt instruction — that's a future change.
- **No HIPAA-compliant log sink.** The redaction filter is defence-in-depth; for actual HIPAA I'd need a BAA-covered destination, access controls, retention policy. Out of scope for a POC.
- **No automatic policy index refresh.** Updates require a manual `python scripts/build_index.py`. The watcher/cron alternative is more complexity than the value warrants for a small policy set.
- **No cloud TTS swap.** edge-tts is free and good enough.
- **No second VAD model.** Silero v5 with `numThreads=1` is enough — picking single-threaded WASM means I don't need COOP/COEP cross-origin isolation headers, which keeps Vercel config simple.

---

## Tech stack at a glance

| Layer | Choice | Why |
|---|---|---|
| Frontend | Next.js 16 + React 19, Clerk middleware | Auth + routing + VAD assets all benefit from real bundling |
| VAD | `@ricky0123/vad-web` (Silero v5) | Local, accurate, opt-in for privacy. Single-threaded to avoid COOP/COEP. |
| Auth | Clerk JWT (RS256, JWKS) | Hosted, BAA-eligible at the plan level, drop-in middleware |
| API | FastAPI + slowapi + inline SSE | One-shot streaming response per turn, no WebSocket |
| STT | Groq `whisper-large-v3-turbo` | Sub-300ms, ~$0.04/hr, large-model accuracy, serverless-friendly |
| TTS | `edge-tts` (parallel per sentence) | Free, natural prosody, MP3 output base64-streams cleanly |
| LLM | Gemini 2.5 Flash (`langchain-google-genai`) | Fast function-calling, cheap, configurable timeout |
| Orchestration | LangGraph + `AsyncPostgresSaver` | Predictable state machine with multi-instance-safe checkpoints |
| Vector store | Supabase pgvector via `langchain-community.PGVector` | Reuses the same Postgres I need anyway |
| DB | Postgres (Supabase) — SQLAlchemy + Alembic | Production rejects SQLite at startup |
| Cache | Upstash Redis (lazy, optional) | Cache, not source of truth — degrades gracefully if down |
| Calendar | Google Calendar API (Service Account) | Industry-standard, free, supports event-level extendedProperties |
| Deploy | Vercel (two projects) | Same platform, same scaling story, frontend + Python ASGI backend |

---

## Repository layout

```
.
├── AUDIT.md                # The production audit I ran on the POC
├── Architecture.md         # Component-level deep dive
├── README.md               # This file
├── Dockerfile              # Optional container image (local parity, alt hosts)
├── .dockerignore           # Keeps secrets + frontend out of the image
├── vercel.json             # Backend Vercel config (Python ASGI entry, 300s streaming)
├── api/index.py            # Vercel entrypoint — re-exports `app` from app.main
├── pyproject.toml          # Ruff + pytest config
├── alembic.ini             # Alembic config (resolves DB URL from settings)
├── .pre-commit-config.yaml # Ruff, detect-secrets, local secret blockers
├── .github/workflows/      # CI + production deploy pipelines
├── app/
│   ├── config.py           # Pydantic settings + production startup guard
│   ├── main.py             # FastAPI factory, lifespan, CORS, rate limit, body cap
│   ├── cache.py            # Lazy Redis client
│   ├── logging_filters.py  # PII redaction filter
│   ├── api/                # auth.py, limiter.py, routes.py
│   ├── db/                 # database.py, models.py, seed.py
│   ├── graph/              # state.py, builder.py, nodes.py, edges.py, memory.py
│   ├── services/           # audio_service.py (Groq STT, edge-tts), calendar_service.py
│   └── tools/              # rag_tool.py, db_tools.py, calendar_tools.py
├── alembic/                # Migrations — 0001 is the baseline schema
├── scripts/build_index.py  # One-shot RAG index build
└── frontend/               # Next.js 16 (App Router) + Clerk + Silero VAD
```

Per-file responsibilities are documented at the top of each module.

---

## Continuous integration & production deploys

GitHub Actions handles PR validation through production rollout.

| Workflow | Trigger | What it does |
|---|---|---|
| `.github/workflows/ci.yml` | every PR + push to `main` | Backend: ruff lint, ruff format check, detect-secrets, Alembic dry-run against a Postgres+pgvector service, pytest, Docker build. Frontend: `npm ci`, lint, production build with placeholder envs. Parallel jobs; cancels stale runs on rebase. |
| `.github/workflows/deploy-backend.yml` | push to `main` touching backend paths | (1) `alembic upgrade head` against production DB so schema is current before code lands. (2) Vercel CLI: `vercel pull` → `vercel build --prod` → `vercel deploy --prebuilt --prod`. Gated by `production` GitHub environment for review. |
| `.github/workflows/deploy-frontend.yml` | push to `main` touching `frontend/**` | Vercel CLI on the frontend project. Builds on the runner so build logs live in GH alongside the code change. |

### Required GitHub secrets

Both backend and frontend live as separate Vercel projects in the same org — keeps env scopes, build settings, and deploy logs separated.

| Secret | Used by | What it is |
|---|---|---|
| `PROD_DB_URL` | backend migrate step | Postgres connection string |
| `VERCEL_TOKEN` | both deploys | Personal token from vercel.com/account/tokens |
| `VERCEL_ORG_ID` | both deploys | Vercel org / team ID |
| `VERCEL_BACKEND_PROJECT_ID` | backend deploy | Vercel project ID for the FastAPI app |
| `VERCEL_FRONTEND_PROJECT_ID` | frontend deploy | Vercel project ID for the Next.js app |

Each Vercel project has its own env panel — runtime secrets (`GROQ_API_KEY`, `GOOGLE_API_KEY`, `CLERK_SECRET_KEY`, `GOOGLE_CREDENTIALS_JSON`, `DB_URL`, etc.) never touch GitHub. Rotation happens in Vercel without a repo commit.

The only manual step between "PR approved" and "live in production" is hitting Merge.
