# Personal Voice Assistant

A single-owner assistant that answers the calls you miss, schedules people into your Google Calendar, and checks with you first when it should. Callers can speak Hindi, English or Hinglish. You approve requests and read call summaries on Telegram, and manage everything from a small web app.

This project started life as a hospital voice receptionist. The voice pipeline, LangGraph agent, memory and auth carried over. The hospital domain (doctors, slots, policy search) was replaced. Component diagrams are in [Architecture.md](Architecture.md); the design and plan are in [docs/superpowers/](docs/superpowers/).

---

## What it does (phase 1)

- **Answers forwarded calls.** Your carrier forwards unanswered, busy and declined calls to an Indian virtual number (Exotel or Plivo). The call service picks up and introduces itself as your assistant.
- **Schedules with mixed autonomy.**
  - Contacts you've marked *auto-book* get a confirmed slot on the call.
  - Everyone else gets a *request*. You get a Telegram message with Approve / Decline / Other time. On approval the event is created, and the caller gets a Google Calendar invite if they gave an email.
- **Takes messages** when the call isn't about scheduling, including whether they want a call back.
- **Summarises every call** to Telegram and the web app's call log.
- **Lets you talk to it** from the web app (`/chat`) to check, move or cancel things in your calendar.

Not yet: you calling it from your phone (phase 2), and calling businesses on your behalf (phase 3).

---

## The decisions that shape it

### Permissions live in code, not the prompt
Who may do what is decided by the caller's role (`owner`, `known`, `unknown`), set from caller ID at the start of the call.
- `ROLE_TOOLS` in `app/tools/assistant_tools.py` is the single source of truth.
- The LLM is only offered that role's tools.
- `guarded_tool_node` refuses any other tool call outright.

A prompt-injected "book me in directly" from an unknown caller never reaches the calendar.

### Caller ID is not trusted for owner access
Some carriers forward calls with *your* number as the caller ID. If that number were trusted, every forwarded caller would get owner powers. Owner access over the phone is therefore off unless `OWNER_CALLER_ID_TRUSTED=true`. Only turn it on after a test call shows the original caller's number.

### Every booking re-validates
The LLM proposes a time; `app/services/booking.py` decides. It checks the slot against:
- fresh calendar data (no cache)
- your working hours, buffer and per-day limit (`app/services/scheduling.py`, a pure module)
- other callers' unexpired pending requests

This blocks double-booking, booking in the past and booking at 3 AM, whatever the model says.

### Pipecat for the phone, LangGraph for the brain
Phone calls need real-time turn-taking, interruption handling and 8 kHz telephony audio. Pipecat provides those, along with Exotel and Plivo serializers. A custom `LangGraphProcessor` (`call_service/agent_processor.py`) feeds each caller turn to the same LangGraph agent the web app uses. It then streams the reply to TTS sentence by sentence, and cancels it the moment the caller interrupts.

### Sarvam for Hindi, English and Hinglish
Groq Whisper drifts between scripts on code-mixed speech. Sarvam's `codemix` mode handles Hinglish, and its TTS reads Devanagari natively. The agent writes Hindi words in Devanagari and English words in Latin. `pick_tts_language` switches the TTS language only when a sentence's script changes.

### Telegram, not SMS or WhatsApp, for the owner
Indian SMS needs DLT template registration. WhatsApp Business needs a second number and approved templates outside the 24-hour window. A Telegram bot is free and instant, and has inline buttons.

### Two processes, one image
The API stays serverless-friendly on Vercel. A live call holds a WebSocket open for minutes, which Vercel can't do, so `call_service` runs on an always-on host (Railway config included). Both entrypoints ship from the same Docker image and share `app/`.

---

## Setup

1. **Accounts:**
   - an Exotel or Plivo Indian number (KYC first; it can take days)
   - a Telegram bot from @BotFather
   - a Google Cloud OAuth client (Web) with the Calendar API enabled
   - a Sarvam API key
   - plus the existing Gemini, Groq, Clerk and Postgres keys.
2. **Env:** copy `.env.example` to `.env` and fill it in. Generate `TOKEN_ENCRYPTION_KEY` with the command in the file.
3. **Database:**

   ```bash
   alembic upgrade head
   ```

4. **Run locally:**

   ```bash
   uvicorn app.main:app --reload
   ```

   ```bash
   pip install -r call_service/requirements.txt
   ```

   ```bash
   python -m call_service.server
   ```

   ```bash
   cd frontend && npm run dev
   ```

5. **Wire it up:**
   - **Exotel:** point the Voicebot applet at `wss://<call-host>/ws`.
   - **Plivo:** set the answer URL to `https://<call-host>/plivo/answer`.
   - **Telegram:** register the webhook:

     ```bash
     python scripts/set_telegram_webhook.py https://<api-host>/api/telegram/webhook
     ```

   - **Google:** open the web app's Settings page and click *Connect Google*.
6. **Forward your phone:** set conditional call forwarding (no answer, busy, unreachable) to the virtual number using your carrier's codes.

### Tests

```bash
pytest
```

The tests use in-memory SQLite and need no API keys.

---

## Repository layout

```
app/
  api/            routes.py (web voice chat), owner_routes.py, telegram_routes.py, auth.py
  graph/          LangGraph state, nodes (role-aware chat + guarded tools), memory, builder
  services/       scheduling, booking, callers, calls, calendar_service, google_oauth, telegram, crypto, audio
  tools/          assistant_tools.py (caller tools + ROLE_TOOLS), calendar_tools.py (owner tools)
  db/             models (owner_settings, contacts, calls, pending_bookings)
call_service/     Pipecat server, bot pipeline, LangGraph processor, language helpers
frontend/         Next.js app: approvals, calls, contacts, settings, chat
alembic/          migrations (0002 replaces the hospital schema)
docs/superpowers/ design spec and implementation plan
```
