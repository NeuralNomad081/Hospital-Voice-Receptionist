# Architecture — Voice AI Hospital Receptionist

This is the component-level companion to [README.md](README.md). The README is the design narrative; this file shows how the pieces fit together and the trade-offs I made at each boundary.

---

## 1. The system in one diagram

```
                  ┌───────────────────────────────────┐
                  │  CLIENT (Next.js 16 on Vercel)    │
                  │  • Clerk JWT                      │
                  │  • Silero VAD v5 (ONNX/WASM)      │
                  │  • Push-to-talk OR VAD auto       │
                  │  • Web Audio API playback         │
                  └────────┬──────────────────────────┘
                           │  Bearer JWT + multipart audio
                           ▼
                  ┌───────────────────────────────────┐
                  │  API (FastAPI)                    │
                  │  • Clerk JWT verify               │
                  │  • CORS allowlist                 │
                  │  • slowapi rate limit             │
                  │  • Content-Length precheck        │
                  │  • Root-logger PII redaction      │
                  │  • Inline SSE on POST /converse   │
                  └────────┬──────────────────────────┘
                           │
                           ▼
                  ┌───────────────────────────────────┐
                  │  AUDIO PIPELINE                   │
                  │  • STT: Groq whisper-large-v3-    │
                  │    turbo (HTTP, keep-alive)       │
                  │  • TTS: edge-tts, parallel        │
                  │    sentence synth, ordered emit   │
                  └────────┬──────────────────────────┘
                           │
                           ▼
                  ┌───────────────────────────────────┐
                  │  LANGGRAPH ORCHESTRATOR           │
                  │  • prune (rolling summary)        │
                  │  • chat (Gemini 2.5 Flash)        │
                  │  • tools (ToolNode)               │
                  │  • AsyncPostgresSaver in prod     │
                  └────┬─────────────────┬────────────┘
                       │                 │
                       ▼                 ▼
            ┌────────────────────┐  ┌──────────────────────┐
            │  POSTGRES          │  │  REDIS (optional)    │
            │  • doctors         │  │  • LangChain cache   │
            │  • appointment_    │  │  • Calendar cache    │
            │    slots           │  │  • Greeting audio    │
            │  • slot_           │  └──────────────────────┘
            │    reservations    │
            │  • pgvector RAG    │
            │  • LangGraph       │
            │    checkpoints     │
            └────────────────────┘
                       │
                       ▼
            ┌─────────────────────────┐
            │  GOOGLE APIs            │
            │  • Gemini 2.5 Flash     │
            │  • Calendar v3          │
            │    (doctor_id + patient_│
            │     id in private       │
            │     extendedProperties) │
            └─────────────────────────┘
```

The shape of the system is intentional: every long-lived piece of state lives in Postgres or Redis, never in a Python process. That's what lets it scale from one box to many without rewriting anything.

---

## 2. A turn, end to end

Tracing one voice turn through the system clarifies a lot of design choices:

1. **Capture (client).** I capture audio in one of two modes — push-to-talk with `MediaRecorder` (24 kbps Opus) or VAD-driven with Silero v5 running locally in a WebAssembly worklet. I picked Silero v5 over WebRTC's built-in VAD because it's much better at suppressing room noise, and because running it client-side means I never ship "uncertain" silence to the backend. I disabled multi-threading in the ONNX runtime so the app doesn't need COOP/COEP cross-origin isolation headers — fewer Vercel config knobs to get wrong.

2. **Request (client → server).** A single `POST /api/converse` carries the audio file + session ID + Bearer JWT. The client uses `@microsoft/fetch-event-source` to consume the response as a Server-Sent Events stream. I get the audio upload and the SSE downstream on one HTTP exchange.

3. **Gate (FastAPI ingress).** Four checks run before I touch the audio bytes:
   - Content-Length cap (rejects oversized requests before reading the body).
   - Clerk JWT verify (signature + `iss` + `exp` + `nbf` + `iat`).
   - slowapi rate limit, keyed on a JWT prefix (so per-user limits work behind a CDN).
   - Audio MIME + size + session-id regex.
   Everything past this point can assume the request is authenticated and well-formed.

4. **STT (audio service).** I post the audio to Groq's OpenAI-compatible `/audio/transcriptions` endpoint. I keep a process-level `httpx.AsyncClient` open so connection setup amortises. There's a small hallucination allowlist — Whisper's tendency to emit "you", "thank you", "subtitles by..." on silence — that I filter out before forwarding to the LLM. I emit a `status` event then a `stt_result` event so the UI can update mid-turn.

5. **Graph (LangGraph).** The state machine fires `prune → chat → tools? → END`. The `prune` node is the interesting one — see §4. The `chat` node calls Gemini 2.5 Flash with all tools bound, with `timeout=30s` and `max_retries=2`. The whole turn is wrapped in `asyncio.wait_for(..., 45s)` as a hard ceiling — even if the SDK's retry storm goes long, I'll cancel and surface an error.

6. **Tools.** Whatever the model called — `search_hospital_policy`, `check_availability`, `book_appointment`, `gcal_*`. These run synchronously inside the graph, then the graph loops back to `chat` to formulate the response.

7. **TTS (audio service).** I split the response into sentences with a simple punctuation regex, fire off all TTS calls in parallel via `asyncio.as_completed`, and emit `audio_chunk` events in original order by walking a results buffer. The user hears the first sentence as soon as it's synthesised, even if sentence 3 finishes before sentence 2.

8. **Done.** I emit a `done` event and the SSE stream closes. The client played each `audio_chunk` as it arrived through the Web Audio API, queuing them so they play sequentially.

p50 happy path on my Mac, end to end: ~2.5 s. The dominant cost is Gemini reasoning + TTS for the first sentence. STT is essentially free at this scale.

---

## 3. Why this graph topology

The graph is small on purpose:

```
START → prune → chat ─┬→ tools → prune (loop back to chat)
                       └→ END
```

A few things I considered and rejected:

- **Adding an `intent` classifier node up front.** Tested it; the latency cost (an extra LLM call) outweighed the routing accuracy improvement. Gemini's function calling is good enough.
- **A `verify` node before `tools` that re-asks the LLM "are you sure?".** Bloats latency, doesn't catch prompt injection any better than a stricter system prompt. The right place to gate a destructive op is a typed schema, not another LLM call.
- **A separate `respond` node distinct from `chat`.** Single `chat` node is enough — the response and the next tool call both come from the same function-calling output.

The `prune` node runs *before* `chat` on every iteration. That means it also runs after tool execution (because the graph loops `tools → prune → chat`). It's idempotent below the threshold, so this is cheap.

---

## 4. Memory — the rolling-summary trick

A receptionist conversation has a long tail of useful facts: patient name, preferred specialty, the slot they were eyeing. A naïve truncation-based memory loses these in long conversations. A naïve full-history approach blows token costs.

My compromise:

- Keep the last `KEEP_LAST_N * 2 = 8` non-system messages verbatim. This is 4 turn pairs.
- Above `KEEP_LAST_N * 2 + PRUNE_BUFFER = 12` messages, the `prune` node fires.
- It picks a split point, walks forward to a `HumanMessage` boundary (Gemini's API rejects partial tool-call sequences), then asks Gemini for a 5-bullet summary of the evicted messages. The summary lives in `state["chat_summary"]`.
- The next time `chat` runs, it rebuilds the system message with that summary prepended as "earlier conversation context".

Three design choices in there worth flagging:
- **Split on `HumanMessage`** specifically because Gemini's API enforces alternating turns and rejects a history that starts mid-tool-call. The first version of this pruner triggered 400s in production once a tool-heavy turn happened to land at the split point.
- **Rolling summarisation** (each summary feeds into the next) instead of summarise-the-whole-history-each-time. Cheaper, and the summary stays a reasonable size because the LLM compresses redundant content.
- **The summary lives in graph state**, not in a separate database. That means it travels with the checkpoint and is automatically multi-instance-safe via PostgresSaver.

---

## 5. Checkpointing — why I moved off MemorySaver

LangGraph's `MemorySaver` is a dictionary. It's fine for one process. It collapses in any of three scenarios:

1. **Cold start.** The container restarts and the patient's session is gone.
2. **Load balancing.** Turn 1 lands on instance A, turn 2 on instance B; instance B has no idea who the patient is.
3. **Crash recovery.** Anything mid-turn is lost.

`AsyncPostgresSaver` solves all three by writing checkpoints into a dedicated set of tables in the same Postgres I'm already using. Setup is one async context manager in the FastAPI lifespan; the graph compilation is otherwise unchanged. In dev I fall back to `MemorySaver` automatically because I don't want to require running Postgres locally for `npm run dev` to work.

The implementation detail that matters: I wrapped the compiled graph in a `_LazyGraphProxy`. The module can be imported without a live DB connection (so tests, Alembic, scripts work), and the actual compile happens on first use after `setup_checkpointer()` runs.

---

## 6. The booking race — and how the reservation table closes it

This is the one place in the codebase where a real concurrency bug existed in the original design. Two patients hit `check_availability` for the same specialty within the same second, both see slot #42, both confirm with the LLM, both call `book_appointment(42, ...)`. The first wins; the second gets an error and the conversation has to recover.

I added `slot_reservations`:

```sql
CREATE TABLE slot_reservations (
    id          SERIAL PRIMARY KEY,
    slot_id     INTEGER UNIQUE REFERENCES appointment_slots(id),
    user_id     TEXT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL
);
```

- `check_availability` upserts a row per surfaced slot with a 90-second TTL.
- A live reservation by *another* user makes the slot invisible to my `check_availability`.
- `book_appointment` checks: if the slot is held by the calling user, succeed (and delete the reservation); if held by someone else, refuse; if free or expired, acquire it with `SELECT ... FOR UPDATE`.

The 90 seconds is a UX number. It's long enough for a typical "yes I want that one" turn but short enough that an abandoned conversation doesn't freeze slots. Expired reservations are reaped lazily at the start of every `check_availability` call — no cron needed.

Two collateral fixes:
- `UNIQUE(doctor_id, slot_datetime)` constraint, because the old code could insert duplicate slot rows under concurrent calls.
- One `commit()` per `check_availability` instead of ~50 (the old code committed per slot inside a triple-nested loop).

---

## 7. Tools — what each one does and why

| Tool | What | Notable design choice |
|---|---|---|
| `search_hospital_policy(query)` | k=3 similarity search on pgvector | I used a custom `GeminiEmbedding2` class because `langchain-google-genai`'s built-in adapter mis-handles gemini-embedding-2's batch response shape. ~30 lines of code, much simpler than working around the bug downstream. |
| `check_availability(specialty)` | Slot list with reservations | The slot grid is generated on-the-fly (9-17, half-hour increments, weekdays only) rather than pre-populated. Cheaper to seed; the only persisted slot rows are ones that were surfaced or booked. |
| `book_appointment(slot_id, name)` | Confirm a booking | Returns the `doctor_id` in plain text so the LLM can pass it to `gcal_book_appointment` in the next turn. This is how the model crosses the boundary between the slot DB and the calendar event. |
| `gcal_list_appointments(days_ahead)` | Read upcoming events | Results cached in Redis (5 min) keyed by `calendar:{patient_id}:{days_ahead}`. Cache invalidation uses a tracked-key set rather than a `KEYS` scan — see §8. |
| `gcal_book_appointment(..., doctor_id)` | Create an event | Writes `doctor_id` and `patient_id` into `extendedProperties.private` so that availability checks can match without parsing the event summary. |
| `gcal_edit_appointment` / `gcal_cancel_appointment` | The obvious | The system prompt instructs the model to *confirm* before cancelling, but there's no programmatic gate. For a real deploy this would become a confirmation node. |

---

## 8. Calendar cache — and why I'm not using KEYS

The naïve cache invalidation strategy after a booking is:

```python
for key in redis_client.keys("calendar:*"):
    redis_client.delete(key)
```

`KEYS` is O(N) on the entire Redis keyspace and blocks the server. Fine at toy scale; awful in any real Redis instance with thousands of unrelated keys.

I maintain a Redis SET (`calendar_keys_index`) of every cache key I've written. Invalidation walks that set, filters by prefix, deletes matching members, and removes them from the set. O(|tracked|), not O(|keyspace|). No `KEYS`, no `SCAN`, no blocking.

---

## 9. Operational concerns — what I built and what I skipped

### What's in

- **Health endpoint** (`GET /healthz`) for container liveness probes.
- **Body-cap middleware** so a malicious upload can never push the process into OOM territory.
- **slowapi rate limits** per route, JWT-keyed.
- **PII redaction filter** on the root logger — hashes Clerk user IDs, masks emails, masks 10+ digit numbers, truncates raw transcripts.
- **Alembic migrations** with a baseline migration (`0001_initial_schema.py`) covering doctors, slots, patients, reservations.
- **`detect-secrets` pre-commit hook** + local hooks blocking `credentials.json` and `.env*` commits.

### What's out (and why)

- **Sentry / OpenTelemetry.** Terminal logging is enough for a POC. Adding tracing infrastructure pre-prod is the kind of YAGNI that calcifies.
- **HIPAA-compliant log sink.** The redaction filter is defence-in-depth; for real HIPAA I'd need a BAA-covered destination, access controls, retention policy. Not a code change.
- **Programmatic confirmation gate before cancellation.** The system prompt asks the model to confirm; a prompt-injected attack could bypass it. Real fix is a graph node, not a prompt instruction.
- **Automatic RAG index refresh.** Policy updates need a manual `python scripts/build_index.py`. The watcher / cron alternative is more complexity than the value warrants for a small policy set.

---

## 10. Scaling story

The same code that runs on my laptop is designed to run unchanged on a fleet of containers behind a load balancer. The properties that make that possible:

- **No per-instance state.** The connection manager + background task pattern in the first version was the only thing pinning a turn to a specific worker. I removed it; SSE is inline on `POST /converse`.
- **Postgres-backed graph state.** LangGraph checkpoints are in Postgres in prod. Two turns of the same conversation can land on different workers.
- **Redis as cache, not source of truth.** Every code path that uses Redis degrades gracefully when it's down. Worst case: more LLM calls, more Calendar API calls.
- **Stateless audio service.** STT is now an HTTP call to Groq; nothing local to cache. TTS is per-request; nothing to keep warm.
- **Lazy resource loading.** No more pgvector probe at startup, no Whisper model load, no eager Redis ping. Cold start is measured in hundreds of milliseconds rather than tens of seconds.

The scaling curve looks like:

| Load | What changes | What I do |
|---|---|---|
| Demo (1-10 users / day) | nothing | Run the FastAPI process. Skip Redis. SQLite would even work. |
| Small prod (100-1,000 users / day) | enable PostgresSaver | Supabase + Upstash + Vercel (frontend + Python backend). ~$0-20/mo (Hobby covers it, Pro for streaming SSE > 60s). |
| Scale-out (10k-100k / day) | horizontal | Multiple backend instances; PostgresSaver makes sticky sessions unnecessary. Per-turn cost (LLM + STT + TTS) becomes the bottleneck, not infra. |
| Big (1M+ / day) | premium TTS, dedicated STT pool | edge-tts won't survive; swap to ElevenLabs / Cartesia with streaming. Move STT/TTS to a dedicated autoscaling pool. Sharded Postgres for the slot table. |

I haven't *had* to do anything past the second tier. But the architecture leaves the doors open for each step.
