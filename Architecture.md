# Architecture — Personal Voice Assistant

Component-level companion to [README.md](README.md).

## 1. The system in one diagram

```
Caller ──► your mobile (no answer / busy) ──forward──► Exotel / Plivo Indian number
                                                             │ WebSocket media stream (8 kHz)
                                                             ▼
                         call_service (Pipecat, always-on host)
                           VAD (Silero) → Sarvam STT (codemix) → user turns
                             → LangGraphProcessor → Sarvam TTS → back to caller
                                         │
                                         ▼  same agent, same tools
                 ┌───────────── LangGraph agent (Gemini 2.5 Flash) ─────────────┐
                 │  prune (rolling summary) → chat (role-aware) → guarded tools │
                 └──────────┬──────────────────────┬───────────────────┬────────┘
                            ▼                      ▼                   ▼
             Google Calendar (owner OAuth)   Postgres                Telegram bot
                                             contacts, calls,        approvals + summaries
                                             pending_bookings,         │ webhook
                                             owner_settings,           ▼
                                             LangGraph checkpoints   API (FastAPI, Vercel)
                                                     ▲                 │
                                                     └──── web app (Next.js + Clerk) ┘
                                                           approvals · calls · contacts · settings · chat
```

## 2. Roles and tools

| Caller role | How it's decided | Tools |
|---|---|---|
| `unknown` | anyone not below, including withheld numbers and contacts without auto-book | `find_free_slots`, `request_booking`, `take_message` |
| `known` | saved contact with `auto_book` | `find_free_slots`, `book_event`, `take_message` |
| `owner` | web chat (Clerk owner), or phone only with `OWNER_CALLER_ID_TRUSTED=true` | the above + list / edit / cancel calendar events |

The chat node binds only the role's tools, and `guarded_tool_node` refuses anything else.

## 3. A booking, end to end

1. `find_free_slots` → `booking.offer_slots`: fresh busy times from Google, plus unexpired pending holds, run through `scheduling.free_slots`. The working day, buffer, daily max, lead time and 30-minute grid all come from `owner_settings`.
2. Known caller: `book_event` → `booking.book_now`, which re-checks the slot and then creates the event (with an invite if there's an email).
3. Unknown caller: `request_booking` → `booking.create_pending` (same check), then `telegram.notify_pending`.
4. Owner taps Approve → `/api/telegram/webhook` (secret header and owner chat id checked) → `booking.approve_pending`. This re-checks the slot, creates the event, and is idempotent.
5. Pending requests expire after `PENDING_EXPIRY_HOURS`. Expiry is checked lazily whenever bookings are read.

## 4. Failure behaviour

| Failure | What the caller hears | What the owner gets |
|---|---|---|
| Google token revoked or missing | "I can't reach the calendar right now. I'll take a message…" | Telegram alert, at most once an hour |
| Slot taken between offer and booking | Nearby alternatives | — |
| Agent or tool error | "Sorry, I had trouble with that. Could you say it again?" | Logged (PII-scrubbed) |
| Telegram down | Nothing changes | Message lost (best-effort delivery) |

## 5. Deploy

| Process | Host | Entrypoint |
|---|---|---|
| API | Vercel (unchanged workflow) | `app.main:app` |
| Call service | Railway / Fly / Render (`railway.json` included) | `python -m call_service.server` |
| Web app | Vercel | `frontend/` |

Both Python processes use the same image and the same Postgres database.
