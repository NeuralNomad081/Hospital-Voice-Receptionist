# Personal Assistant

A single-owner assistant you can run for free. Chat with it on Telegram or in a small web app. It manages your Google Calendar, keeps your to-dos, reminds you of things, sends a morning briefing, and remembers what you tell it about people. If you want it to, it also answers the calls you miss, in Hindi, English or Hinglish.

Component diagrams are in [Architecture.md](Architecture.md). The eval harness is in [evals/](evals/README.md).

---

## What it does

**For you (Telegram or the web app):**
- **Chat by text or voice note on Telegram**, or by voice at `/chat` in the web app. It's a general assistant, not only a scheduler.
- **Calendar:** see what's on, and book, move or cancel events. A move keeps the event's length and refuses a time that clashes.
- **To-dos and reminders:** "remind me to call the bank at 4" sends a Telegram message at 4, with *Done* and *In 1 hour* buttons.
- **Morning briefing** on Telegram at a time you choose: today's events, open to-dos, waiting requests and yesterday's calls.
- **Notes about people:** "note that Meera prefers mornings". Ask about someone later and it reads the notes back. Callers never see them.
- **Calls and requests:** "who called today?" or "approve request 3", straight from chat.

**For callers (optional; needs a phone number):**
- Your carrier forwards unanswered calls to an Exotel or Plivo number, and the assistant picks up.
- Contacts you've marked *can book directly* get a confirmed slot. Everyone else's request goes to you on Telegram, with Approve, Decline or Other time.
- It takes messages, and every call is summarised to Telegram.

---

## Runs on free tiers

| Piece | Service | Cost |
|---|---|---|
| Agent | Gemini 2.5 Flash (Google AI Studio key) | free tier |
| Speech-to-text | Groq Whisper | free tier |
| Text-to-speech | Microsoft Edge voices via `edge-tts` | free |
| Database | Postgres (Supabase or Neon) | free tier |
| Owner messaging | Telegram bot | free |
| Reminders scheduler | GitHub Actions cron ([tick.yml](.github/workflows/tick.yml)) | free |
| Sign-in | your passcode; no auth service | free |
| API and web app | Vercel | free tier |
| Phone calls (optional) | Exotel or Plivo number, and an always-on host for `call_service` | paid |

Without phone calls, the whole assistant runs on free tiers.

---

## The decisions that shape it

### Permissions live in code, not the prompt
Who may do what depends on the caller's role (`owner`, `known`, `unknown`). `ROLE_TOOLS` in `app/tools/assistant_tools.py` is the single source of truth. The LLM is offered only its role's tools, and `guarded_tool_node` refuses any other call. Every owner tool (to-dos, notes, call log, approvals, calendar edits) is out of a caller's reach, whatever a caller says.

### Caller ID is not trusted for owner access
Some carriers forward calls with *your* number as the caller ID. Owner access over the phone is off unless `OWNER_CALLER_ID_TRUSTED=true`. Only turn it on after a test call shows the original caller's number.

### Every booking re-validates
The LLM proposes a time; `app/services/booking.py` decides. It checks fresh calendar data, your working hours, buffer and daily limit, and other callers' pending requests. This blocks double-booking and booking at 3 AM, whatever the model says.

### One timezone
`OWNER_TIMEZONE` drives scheduling, spoken times, reminders and the briefing. The Settings page shows it but can't change it, so the two can't drift apart.

### Reminders without a worker
Free hosts sleep, so nothing in the app runs on a timer. A GitHub Actions cron calls `POST /api/tasks/tick` every 5 minutes, using `CRON_SECRET`. Each reminder and each day's briefing is sent once. A reminder that fires late (GitHub can delay scheduled runs) says when it was due. Any other pinger, such as cron-job.org, works too.

### Free speech, and its trade-off
Phone calls use Groq Whisper and edge-tts, the same as the web chat. Whisper detects the language on each turn (leave `STT_LANGUAGE` empty), and a prompt nudges it to write Hindi in Devanagari and English in Latin. Replies with Devanagari get a Hindi voice. Whisper is less steady than paid code-mix models on fast Hinglish. If callers struggle, set `STT_LANGUAGE=hi` or `en`.

### Telegram for the owner
Indian SMS needs DLT template registration, and WhatsApp Business needs a second number and approved templates. A Telegram bot is free and instant, has buttons, and takes voice notes.

### Two processes, one image
The API is serverless-friendly (Vercel). A live call holds a WebSocket open for minutes, so the optional `call_service` runs on an always-on host (Railway config included). Both ship from the same Docker image and share `app/`.

---

## Setup

1. **Keys:** Gemini (`GOOGLE_API_KEY`), Groq (`GROQ_API_KEY`), a Postgres URL, a Telegram bot from @BotFather, and a Google Cloud OAuth client (Web) with the Calendar API on.
2. **Env:** copy `.env.example` to `.env` and fill it in. Pick an `OWNER_PASSCODE`, and generate `SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY` and `CRON_SECRET` (the file shows how).
3. **Database:**

   ```bash
   alembic upgrade head
   ```

4. **Run locally:**

   ```bash
   uvicorn app.main:app --reload
   ```

   ```bash
   cd frontend && npm run dev
   ```

5. **Wire it up:**
   - **Telegram:** register the webhook. It carries button presses and your messages.

     ```bash
     python scripts/set_telegram_webhook.py https://<api-host>/api/telegram/webhook
     ```

   - **Google:** sign in to the web app, open Settings, and click *Connect Google*.
   - **Reminders:** add the repository secrets `BACKEND_URL` and `CRON_SECRET`. [tick.yml](.github/workflows/tick.yml) then runs every 5 minutes.

### Phone calls (optional)

1. Get an Exotel or Plivo Indian number (KYC first; it can take days).
2. Run the call service on an always-on host:

   ```bash
   pip install -r call_service/requirements.txt
   ```

   ```bash
   python -m call_service.server
   ```

3. **Exotel:** point the Voicebot applet at `wss://<call-host>/ws`. **Plivo:** set the answer URL to `https://<call-host>/plivo/answer`.
4. Set conditional call forwarding (no answer, busy, unreachable) to the virtual number, using your carrier's codes.

### Tests

```bash
pytest
```

The tests use SQLite and need no API keys. `python -m evals validate` checks the eval scenarios.

---

## Repository layout

```
app/
  api/            auth.py (passcode sign-in), routes.py (web voice chat), owner_routes.py,
                  telegram_routes.py (chat + buttons), task_routes.py (reminder tick)
  graph/          LangGraph state, nodes (role- and channel-aware chat + guarded tools), memory, builder
  services/       scheduling, booking, callers, calls, calendar_service, google_oauth,
                  telegram, owner_chat, tasks (reminders + briefing), crypto, audio
  tools/          assistant_tools.py (ROLE_TOOLS), calendar_tools, owner_tools, task_tools, people_tools
  db/             models (owner_settings, contacts, calls, pending_bookings, tasks)
call_service/     optional phone line: Pipecat server, Groq STT, edge-tts, LangGraph processor
frontend/         Next.js app: approvals, calls, contacts, settings, chat
evals/            scenario-based eval harness for the agent
alembic/          migrations
```
