# Personal Voice Assistant — Phase 1: Answering Calls to Me

Status: draft, awaiting approval
Date: 2026-12-18

## Intent

Turn this repo from a hospital receptionist into a personal assistant that
manages one person's calendar — interviews, calls, any request — and is
reachable over real phone calls and WhatsApp, not just a web page.

The full product has three call directions, built in this order:

1. **People calling me** (this doc): when I don't pick up, the assistant
   answers, learns who it is and what they want, and schedules them.
2. **Me calling it**: I call the same number to manage my own schedule.
   Mostly falls out of phase 1 — same line, recognised by my caller ID.
3. **It calling businesses for me**: outbound calls to book slots (clinic,
   salon). Hardest; separate design later.

## Goals (phase 1)

- Missed / busy / declined calls on my Indian mobile number are forwarded to
  the assistant's number, and the assistant answers within 2 rings.
- It holds a natural phone conversation: low latency (target < 1.2 s from
  caller stopping to assistant audio starting), handles being interrupted.
- It reads my real Google Calendar and proposes free slots that respect my
  working hours and buffers.
- **Mixed autonomy:**
  - Caller on my approved-contacts list → books directly, tells them it's
    confirmed.
  - Unknown caller → offers slots, records their choice as *pending*, asks
    me to approve; on approval the event is created and the caller is
    notified.
- Non-scheduling calls → takes a message.
- **Languages:** callers may speak Hindi, English, or Hinglish (code-mixed,
  switching mid-sentence). The assistant replies in the language the caller
  is using.
- After every call I get a summary: who, why, outcome, link to the event.

## Non-goals (phase 1)

- Outbound calls of any kind (phase 3).
- WhatsApp calling (phase 1b, after the phone path works — see Open items).
- Reading or joining calls I do pick up. Not possible on iOS/Android for a
  third-party app; out of scope permanently.
- Multi-user / SaaS. Single owner.

## Anti-goals (failure even if it "works")

- A stranger can put arbitrary events in my calendar without my approval.
- The assistant pretends to be me, or promises things beyond scheduling
  (agreeing to terms, sharing my personal details beyond first name).
- Calls feel robotic enough that recruiters hang up: > 2 s silences, talking
  over the caller, not stopping when interrupted.
- Call audio or transcripts leak into logs (keep the existing PII filter).

## Constraints

- **India telephony.** Twilio doesn't practically serve Indian voice numbers.
  Use **Exotel** or **Plivo** for an Indian virtual number. Both require KYC;
  confirm early what they accept from an individual (this can block
  everything — do it first).
- **Call forwarding** is configured by me on my handset with carrier codes
  (no-answer / busy / unreachable). Whether the provider sees the *original*
  caller's number on a forwarded call (vs. my number) must be verified with a
  test call — approved-contacts matching depends on it.
- **SMS in India needs DLT template registration.** Don't rely on SMS to
  notify unknown callers in v1.
- **Hosting.** A live call needs a long-lived WebSocket. Vercel functions
  can't hold one. The call service runs on an always-on host (Railway / Fly /
  Render). The web app and REST API can stay on Vercel.
- **Calendar access** must be *my* Google account via OAuth (offline refresh
  token), not the current service account.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Hosted voice-AI platform (Vapi / Retell / Bolna) on an Exotel/Plivo number; this repo is a tool webhook | Fastest, polished call quality; existing voice pipeline + LangGraph agent mostly unused; per-minute platform fee; lock-in |
| B | Fully custom: provider streams raw audio to FastAPI, hand-rolled VAD/barge-in/streaming | Most control, cheapest; rebuilds real-time voice from scratch; current ~3 s turn-based loop is unusable on phone |
| **C** | **Pipecat (open-source) pipeline with Exotel/Plivo transport; existing LangGraph agent as the brain** | **Chosen.** Real-time turn-taking and telephony serializers come for free; keeps and reuses the agent, memory, and calendar tools; more setup than A |

Picked: **C**, by the owner.

## Design

### Components

```
Caller ──► my mobile (no answer/busy) ──forward──► Exotel/Plivo IN number
                                                        │  WebSocket media stream
                                                        ▼
                                     call-service (Pipecat, always-on host)
                                       STT ─► LangGraph agent ─► TTS
                                                 │ tools
                     ┌───────────────────────────┼────────────────────────┐
                     ▼                           ▼                        ▼
             Google Calendar (my OAuth)   Postgres (contacts,       Owner notifier
                                          pending bookings,         (approve / summary)
                                          call log, checkpoints)
                                                                          ▲
     web app (Next.js on Vercel): sign-in, Google connect, contacts,      │
     preferences, call log, approve/decline ──────────────────────────────┘
```

### call-service (new)

- Pipecat pipeline: provider transport (Exotel or Plivo serializer) → VAD →
  streaming STT → agent processor → streaming TTS → transport.
- **Agent processor** wraps the existing LangGraph graph: feeds final
  transcripts in, streams text out sentence-by-sentence to TTS. One LangGraph
  thread per call (`thread_id = call SID`), checkpointed to Postgres as today.
- On call start: look up caller number → `known_contact | unknown | owner`.
  Injected into agent state; it drives the system prompt and which booking
  tool is allowed.
- On call end: write call log row, generate summary, notify owner.

### Agent changes

- New system prompt: "You are <owner first name>'s assistant." Scope:
  scheduling and taking messages. Never claims to be the owner.
- Tools:
  - `find_free_slots(duration, date_range)` — reads calendar, applies
    preferences (working hours, buffers, max meetings/day).
  - `book_event(...)` — **only exposed when caller is a known contact** (or
    owner). Enforced in code, not prompt.
  - `request_booking(...)` — creates a *pending booking* and triggers owner
    approval. Used for unknown callers.
  - `take_message(text, callback_requested)`.
  - Existing edit/cancel tools — owner only.
- Keep the rolling-summary memory node.

### Owner approval & notifications

- Delivered via a Telegram bot (webhook into the API).
- Owner gets: after-call summary for every call; approve/decline prompt for
  each pending booking (Approve / Decline / Suggest other time).
- On approve: create the event; if the caller gave an email, it goes on the
  invite as an attendee so Google sends them the confirmation.
- Pending bookings expire if not answered (default 24 h); the slot is not
  held in the calendar meanwhile, but the assistant avoids double-offering it
  to other callers.

### Data (replaces hospital tables)

Drop: `doctors`, `appointment_slots`, `patients`, `slot_reservations`,
policy vector store.

Add:
- `owner_settings` — Google refresh token (encrypted at rest), timezone
  (default Asia/Kolkata), working hours, default duration, buffer, max/day,
  notification channel.
- `contacts` — name, phone (E.164), email, `auto_book` flag, notes.
- `calls` — provider call id, from number, classification, started/ended,
  summary, outcome.
- `pending_bookings` — call id, caller name/number/email, proposed
  start/end, purpose, status (pending/approved/declined/expired).

### Web app changes

- Keep Next.js + Clerk (single owner account).
- Pages: Connect Google · Contacts (add/edit, mark auto-book) · Preferences ·
  Call log with summaries · Pending approvals.
- The existing browser voice chat stays as a dev/test channel to the same
  agent.

### Defaults (my calls, owner can change)

- Working hours Mon–Fri 10:00–19:00 IST, 30-min default, 15-min buffer,
  max 5 meetings/day.
- **Owner channel: Telegram bot** (owner's choice: "whatever is easier").
  Free, instant, inline Approve / Decline / Suggest-other-time buttons, no
  message templates or 24 h window. WhatsApp notifications can come later.
- Pending booking expiry 24 h.
- Unknown callers get the owner's first name only, never phone/email/address.

## What's left to the builder

- Exotel vs. Plivo: pick whichever completes KYC for an individual and
  supports bidirectional media streaming; both have Pipecat serializers.
- STT/TTS vendors: must meet the latency target and handle Hindi, English
  and code-mixed Hinglish. Starting point: **Sarvam** for both STT and TTS
  (built for Indian languages and code-mixing, supported by Pipecat). Groq
  Whisper struggles with Hinglish and drifts between scripts; keep it only as
  a fallback. Gemini handles Hinglish fine as the LLM.
- Host for call-service (Railway / Fly / Render).
- Repo restructure, README rewrite, removal of hospital code and migrations.

## Open items (phase 1b and later)

- WhatsApp: callers reach the assistant on a separate WhatsApp Business
  number via Meta's Business Calling API. Confirm availability for Indian
  numbers and Pipecat support before committing.
- Phase 2 (owner calls in) and phase 3 (outbound) get their own designs.
