# Personal Assistant — Phase 1 (Answering Calls to Me) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the hospital receptionist with a single-owner assistant that answers forwarded phone calls on an Indian number, schedules callers into the owner's Google Calendar under mixed autonomy, and reports to the owner on Telegram.

**Architecture:** The existing FastAPI app keeps the LangGraph agent, memory, auth and the web voice channel; the hospital domain is replaced by contacts, pending bookings, calls and owner settings. A new always-on `call_service` process (Pipecat) bridges Exotel/Plivo call audio to the same agent via a custom frame processor, importing `app.*` directly (same repo, same image). Scheduling rules live in a pure module; booking goes through a service that takes a calendar port so it is testable with fakes.

**Tech Stack:** Python 3.12, FastAPI, LangGraph + Gemini 2.5 Flash, SQLAlchemy + Alembic (Postgres; SQLite in tests), Google Calendar API (owner OAuth), `phonenumbers`, `cryptography` (Fernet), Pipecat (Exotel or Plivo serializer, Silero VAD, Sarvam STT/TTS), Telegram Bot API over `httpx`, Next.js 16 + Clerk.

**Spec:** `docs/superpowers/specs/2026-12-18-personal-assistant-inbound-calls-design.md`

## Global Constraints

- Single owner. Every owner endpoint requires the Clerk user id to equal `OWNER_CLERK_USER_ID`.
- Owner timezone default `Asia/Kolkata`; naive datetimes from the LLM are interpreted in the owner timezone.
- Scheduling defaults: Mon–Fri 10:00–19:00, 30-min default duration, 15-min buffer, max 5 meetings/day.
- Pending booking expiry: 24 h.
- `book_event` is callable only for caller roles `known` and `owner` — enforced in code (tool guard), never only in the prompt.
- Unknown callers are told only the owner's first name (`OWNER_FIRST_NAME`); never phone, email or address.
- The assistant never claims to be the owner.
- Languages: Hindi, English, Hinglish; reply in the caller's language.
- Latency target: < 1.2 s from caller stop to first assistant audio.
- No SMS anywhere (India DLT). Caller confirmation = Google Calendar invite when an email is given.
- Owner notifications go to Telegram only.
- Google refresh token encrypted at rest with Fernet (`TOKEN_ENCRYPTION_KEY`).
- Keep `install_pii_filter()` on every process (API and call_service); never log transcripts or raw phone numbers.
- `call_service` cannot run on Vercel; it ships as a separate entrypoint of the same Docker image.

## Review Focus

1. **Forwarded calls showing the owner's own number as caller ID** — must never grant owner role. Owner role over phone is off unless `OWNER_CALLER_ID_TRUSTED=true`. (Test: Task 2.)
2. **LLM picks a time that isn't actually free** (past, outside hours, a full day, inside a buffer, naive time string) — `book_now`/`create_pending` re-validate server-side and refuse. (Tests: Task 5.)
3. **Two callers want the same slot** (one pending, then a known caller) — pending holds are excluded from offers and from `book_now`. (Test: Task 5.)
4. **Google token revoked/expired mid-call** — tools return a speakable fallback ("I can't reach the calendar, I'll take a message"), the owner gets a Telegram alert, the call continues. (Tests: Tasks 4, 6.)
5. **Telegram button pressed twice, after expiry, or from another chat** — idempotent; only `pending → approved` once; foreign chats ignored. (Tests: Tasks 5, 7.)

---

### Task 0: Owner prerequisites (manual, blocks Tasks 10 and 12 only)

No code. The owner does these; record results in `docs/superpowers/plans/phase1-setup-notes.md` (not committed if it holds secrets — keep only non-secret facts).

- [ ] **Step 1:** Apply for an Indian virtual number with Exotel; if KYC for an individual is refused, try Plivo. Record which provider and whether it supports bidirectional media streaming (Exotel "Voicebot" applet / Plivo `<Stream bidirectional="true">`).
- [ ] **Step 2:** On the owner's handset, set conditional forwarding (no answer, busy, unreachable) to the virtual number using the carrier's codes.
- [ ] **Step 3:** From a second phone, call the owner's number, let it forward, and record the `from` value the provider reports in its call log. Record: original caller's number, or the owner's number? (Drives `OWNER_CALLER_ID_TRUSTED`; see Review Focus 1.)
- [ ] **Step 4:** Create a Telegram bot with BotFather; send it a message; record the owner's chat id.
- [ ] **Step 5:** Create a Google Cloud OAuth client (Web), enable Calendar API, add redirect `https://<api-host>/api/google/callback`.
- [ ] **Step 6:** Get a Sarvam API key.

---

### Task 1: Remove the hospital domain; new data model and config

**Files:**
- Delete: `app/tools/db_tools.py`, `app/tools/rag_tool.py`, `app/db/seed.py`, `scripts/build_index.py`, `scripts/setup_google_calendar.py`, `data/policies/`
- Modify: `app/db/models.py` (replace contents), `app/config.py`, `app/main.py` (drop seed + vector store + Whisper startup steps), `app/graph/nodes.py` (temporarily bind no hospital tools — Task 6 rebinds), `requirements.txt` (drop `pgvector`; add `phonenumbers>=8.13`, `cryptography>=42`), `.github/workflows/ci.yml` (drop pgvector image → `postgres:16`)
- Create: `alembic/versions/0002_personal_assistant.py`, `tests/conftest.py`, `tests/test_models.py`

**Interfaces:**
- Produces (in `app/db/models.py`):
  - `OwnerSettings` (`owner_settings`, single row `id=1`): `google_refresh_token_enc: str|None`, `timezone: str='Asia/Kolkata'`, `work_days: str='0,1,2,3,4'`, `work_start: str='10:00'`, `work_end: str='19:00'`, `default_duration_min: int=30`, `buffer_min: int=15`, `max_per_day: int=5`, `updated_at`.
  - `Contact` (`contacts`): `id`, `name`, `phone_e164` (unique, indexed), `email|None`, `auto_book: bool=False`, `notes|None`, `created_at`.
  - `Call` (`calls`): `id`, `provider_call_id` (unique), `from_e164|None`, `role: str` (`owner|known|unknown`), `contact_id|None` FK, `started_at`, `ended_at|None`, `summary|None`, `outcome: str='no_action'` (`booked|pending|message|no_action`), `message|None`, `callback_requested: bool=False`.
  - `PendingBooking` (`pending_bookings`): `id`, `call_id` FK, `caller_name`, `caller_e164|None`, `caller_email|None`, `start_at` (tz-aware UTC), `end_at`, `purpose`, `status: str='pending'` (`pending|approved|declined|expired`), `event_id|None`, `created_at`, `decided_at|None`.
  - `get_owner_settings(db) -> OwnerSettings` — returns row 1, creating it with defaults if absent.
- Produces (in `app/config.py`): rename `hospital_timezone` → `owner_timezone`; add `owner_first_name: str=""`, `owner_phone: str=""`, `owner_clerk_user_id: str=""`, `owner_caller_id_trusted: bool=False`, `token_encryption_key: str=""`, `google_oauth_client_id: str=""`, `google_oauth_client_secret: str=""`, `google_oauth_redirect_uri: str=""`, `frontend_base_url: str="http://localhost:3000"`, `telegram_bot_token: str=""`, `telegram_owner_chat_id: str=""`, `telegram_webhook_secret: str=""`, `sarvam_api_key: str=""`, `pending_expiry_hours: int=24`. Remove service-account fields and `policies_dir`. Production validation adds `OWNER_CLERK_USER_ID`, `TOKEN_ENCRYPTION_KEY`, `TELEGRAM_*`, `GOOGLE_OAUTH_*`.
- Produces (in `tests/conftest.py`): fixture `db` — SQLite in-memory session with `Base.metadata.create_all`.

- [ ] **Step 1: Write failing tests** in `tests/test_models.py`:
  - `test_get_owner_settings_creates_defaults`: first call returns row with `timezone=='Asia/Kolkata'`, `work_start=='10:00'`, `work_end=='19:00'`, `default_duration_min==30`, `buffer_min==15`, `max_per_day==5`; second call returns same `id==1`.
  - `test_contact_phone_unique`: inserting two `Contact`s with the same `phone_e164` raises `IntegrityError`.
- [ ] **Step 2:** Run `pytest tests/test_models.py -v` → FAIL (import errors).
- [ ] **Step 3:** Delete hospital files, replace models, update config/main/nodes/requirements/CI, write migration `0002` (drop `slot_reservations`, `appointment_slots`, `patients`, `doctors`, langchain pgvector tables if present; create the four new tables).
- [ ] **Step 4:** Run `pytest -v` → PASS (including `tests/test_memory.py`); `ruff check .` clean; `python -c "import app.main"` succeeds.
- [ ] **Step 5:** Commit `refactor: replace hospital domain with personal-assistant data model`.

---

### Task 2: Phone normalisation and caller classification

**Files:**
- Create: `app/services/callers.py`, `tests/test_callers.py`

**Interfaces:**
- Produces:
  - `normalize_phone(raw: str | None, default_region: str = "IN") -> str | None` — E.164 or `None` for empty/withheld/unparseable (`"anonymous"`, `"private"`, `""`).
  - `CallerRole = Literal["owner", "known", "unknown"]`
  - `classify_caller(db, from_raw: str | None) -> tuple[CallerRole, Contact | None]` — owner only if `settings.owner_caller_id_trusted` and number equals normalised `settings.owner_phone`; `known` if a `Contact` with that number has `auto_book=True`; otherwise `unknown` (a contact without `auto_book` is `unknown` but the contact is returned so the agent knows the name).

- [ ] **Step 1: Write failing tests:**
  - `test_normalize_variants`: `"+91 98765 43210"`, `"09876543210"`, `"9876543210"`, `"+919876543210"` all → `"+919876543210"`.
  - `test_normalize_withheld`: `None`, `""`, `"anonymous"`, `"private"` → `None`.
  - `test_owner_number_not_trusted_by_default`: owner_phone set, flag false, from = owner number → role `"unknown"`.
  - `test_owner_number_trusted`: flag true → `"owner"`.
  - `test_known_contact_auto_book`: contact with `auto_book=True` → `("known", contact)`.
  - `test_contact_without_auto_book_is_unknown`: → `("unknown", contact)`.
  - `test_withheld_is_unknown`: `None` → `("unknown", None)`.
- [ ] **Step 2:** Run `pytest tests/test_callers.py -v` → FAIL.
- [ ] **Step 3:** Implement with `phonenumbers.parse` + `format_number(E164)`; patch settings in tests via `monkeypatch.setattr(settings, ...)`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: caller classification by phone number`.

---

### Task 3: Scheduling engine (pure)

**Files:**
- Create: `app/services/scheduling.py`, `tests/test_scheduling.py`

**Interfaces:**
- Produces:
  - `Interval = tuple[datetime, datetime]` (tz-aware)
  - `@dataclass(frozen=True) SchedulingPrefs`: `timezone: str`, `work_days: frozenset[int]` (0=Mon), `work_start: time`, `work_end: time`, `default_duration_min: int`, `buffer_min: int`, `max_per_day: int`, `grid_min: int = 30`, `lead_min: int = 60`.
  - `prefs_from_settings(row: OwnerSettings) -> SchedulingPrefs`
  - `free_slots(busy: list[Interval], prefs: SchedulingPrefs, duration_min: int, window_start: datetime, window_end: datetime, now: datetime) -> list[Interval]` — candidates start on the `grid_min` grid in the owner timezone; must lie fully inside working hours on a work day; must start ≥ `now + lead_min`; must not overlap any busy interval widened by `buffer_min` on both sides; a day whose busy-interval count (by start date, owner tz) is ≥ `max_per_day` yields nothing. Chronological.
  - `is_free(busy, prefs, start: datetime, duration_min: int, now: datetime) -> bool` — `True` iff `(start, start+duration)` would be returned by `free_slots` for a window covering that day.

- [ ] **Step 1: Write failing tests** (prefs = defaults above; `now` = Monday 2027-01-04 08:00 IST):
  - `test_first_slot_is_10am`: empty busy → first slot `10:00–10:30` IST Monday.
  - `test_no_weekend`: window Sat–Sun → `[]`.
  - `test_last_slot_ends_by_7pm`: last Monday slot is `18:30–19:00`.
  - `test_buffer_respected`: busy `11:00–12:00` → no slot overlaps `10:45–12:15`; `10:00–10:30` present, `10:30–11:00` absent, `12:30–13:00` present.
  - `test_lead_time`: `now` = Monday 13:10 → first slot `14:30`.
  - `test_max_per_day`: five busy events Monday → no Monday slots, Tuesday slots present.
  - `test_is_free_rejects_past_and_off_hours`: Monday 09:00 → False; Sunday 11:00 → False; Monday 10:00 with now=Monday 12:00 → False; Monday 15:00 → True.
- [ ] **Step 2:** Run `pytest tests/test_scheduling.py -v` → FAIL.
- [ ] **Step 3:** Implement. Iterate day-by-day in owner tz; do all comparisons in aware datetimes.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: pure scheduling engine for free slots`.

---

### Task 4: Owner Google OAuth and calendar port

**Files:**
- Create: `app/services/crypto.py`, `app/services/google_oauth.py`, `tests/test_google_oauth.py`, `tests/test_calendar_service.py`
- Modify: `app/services/calendar_service.py` (rewrite around owner credentials), `app/tools/calendar_tools.py` (keep list/edit/cancel; use owner tz; remove doctor/patient logic)

**Interfaces:**
- Produces:
  - `encrypt(plain: str) -> str`, `decrypt(token: str) -> str` (Fernet, key `settings.token_encryption_key`).
  - `build_auth_url(state: str) -> str` — scope `https://www.googleapis.com/auth/calendar.events` + `calendar.readonly`, `access_type=offline`, `prompt=consent`.
  - `sign_state(user_id: str) -> str` / `verify_state(state: str) -> str | None` — HMAC-SHA256 over user id + 10-min expiry, key derived from `token_encryption_key`.
  - `exchange_code(db, code: str) -> None` — stores `encrypt(refresh_token)` on `OwnerSettings`.
  - `class CalendarUnavailable(Exception)` — raised when no token or Google returns `invalid_grant`/401.
  - `class CalendarPort(Protocol)`: `list_busy(start: datetime, end: datetime) -> list[Interval]`; `create_event(summary: str, start: datetime, end: datetime, description: str, attendee_email: str | None) -> dict` (returns at least `id`, `htmlLink`).
  - `get_owner_calendar(db) -> CalendarPort` — Google-backed implementation; `list_busy` uses `events.list(singleEvents=True, orderBy="startTime")`, skips `transparency=="transparent"` and events the owner declined, skips all-day events; `create_event` passes `sendUpdates="all"` when an attendee is present.

- [ ] **Step 1: Write failing tests:**
  - `test_encrypt_roundtrip`.
  - `test_state_roundtrip_and_tamper`: `verify_state(sign_state("u1")) == "u1"`; altered string → `None`; expired (freeze time +11 min) → `None`.
  - `test_list_busy_filters` (mock the discovery `service` object): input events = one normal, one transparent, one declined-by-self, one all-day → only the normal one returned as an aware interval.
  - `test_no_token_raises`: `get_owner_calendar(db)` with no stored token → `CalendarUnavailable`.
  - `test_invalid_grant_raises`: mocked `RefreshError("invalid_grant")` during `list_busy` → `CalendarUnavailable`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement with `google.oauth2.credentials.Credentials(refresh_token=..., client_id, client_secret, token_uri)`; keep the module-level Redis cache only for `list_busy` (60 s TTL), invalidated on `create_event`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: owner Google OAuth and calendar port`.

---

### Task 5: Booking service (book, pending, approve, expire)

**Files:**
- Create: `app/services/booking.py`, `tests/fakes.py` (`FakeCalendar` implementing `CalendarPort` in memory), `tests/test_booking.py`

**Interfaces:**
- Consumes: `free_slots`, `is_free`, `prefs_from_settings` (Task 3); `CalendarPort` (Task 4); models (Task 1).
- Produces:
  - `held_intervals(db, now) -> list[Interval]` — unexpired `pending` bookings.
  - `expire_stale_pending(db, now) -> int` — `pending` older than `settings.pending_expiry_hours` → `expired`.
  - `offer_slots(db, cal, now, duration_min: int | None = None, window_start: datetime | None = None, window_end: datetime | None = None, limit: int = 3) -> list[Interval]` — window defaults `now`…`now+7d`; busy = `cal.list_busy` + `held_intervals`; calls `expire_stale_pending` first.
  - `@dataclass BookingResult`: `ok: bool`, `reason: Literal["booked","pending","not_free","calendar_unavailable"]`, `event: dict | None = None`, `pending_id: int | None = None`.
  - `book_now(db, cal, call_id: int | None, start: datetime, duration_min: int, caller_name: str, purpose: str, caller_email: str | None, now: datetime) -> BookingResult` — re-checks `is_free` against fresh busy + holds; creates event titled `"{purpose} — {caller_name}"`; sets `Call.outcome="booked"`.
  - `create_pending(db, cal, call_id: int | None, start, duration_min, caller_name, caller_e164, purpose, caller_email, now) -> BookingResult` — same validation; inserts `PendingBooking`; sets `Call.outcome="pending"`. Does **not** notify (caller of this function does).
  - `approve_pending(db, cal, pending_id: int, now) -> Literal["approved","already_decided","expired","slot_taken","calendar_unavailable"]` — expired check first; re-validates against busy + other holds (excluding itself); on success creates event with attendee email, stores `event_id`, `status="approved"`, `decided_at`.
  - `decline_pending(db, pending_id: int, now) -> Literal["declined","already_decided"]`.
  - All functions catch `CalendarUnavailable` and return the `calendar_unavailable` reason instead of raising.

- [ ] **Step 1: Write failing tests** (`now` = Monday 2027-01-04 08:00 IST, `FakeCalendar` empty unless stated):
  - `test_offer_excludes_pending_hold`: pending Mon 10:00–10:30 → `offer_slots` first slot is Mon `11:00` (10:30 falls inside the 15-min buffer).
  - `test_book_now_rejects_not_free`: start Mon 09:00 → `reason=="not_free"`, no event in fake.
  - `test_book_now_rejects_held_slot`: pending at Mon 15:00, then `book_now` Mon 15:00 → `not_free`.
  - `test_book_now_converts_ist_to_utc`: `book_now` at `datetime(2027,1,4,15,0,tzinfo=ZoneInfo("Asia/Kolkata"))` → fake event start equals `2027-01-04T09:30Z`.
  - `test_book_now_sets_outcome`: with a `Call` row → `outcome=="booked"`.
  - `test_approve_twice`: first → `"approved"` with `event_id` set; second → `"already_decided"`; fake has exactly one event with attendee email.
  - `test_approve_expired`: `now + 25h` → `"expired"`, status `expired`.
  - `test_approve_slot_taken`: fake gains a busy event at that time after pending created → `"slot_taken"`, status stays `pending`.
  - `test_calendar_unavailable`: fake raising `CalendarUnavailable` → `book_now(...).reason=="calendar_unavailable"`.
- [ ] **Step 2:** Run `pytest tests/test_booking.py -v` → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: booking service with pending approvals`.

---

### Task 6: Agent — role-aware tools, guard, multilingual prompt

**Files:**
- Create: `app/tools/assistant_tools.py`, `tests/test_assistant_tools.py`, `tests/test_tool_guard.py`
- Modify: `app/graph/state.py`, `app/graph/nodes.py`, `app/graph/builder.py` (use guarded tool node), `app/api/routes.py` (web channel sets `caller_role="owner"`, `call_id=None`; rename `patient_id` → `user_id`)

**Interfaces:**
- Consumes: booking service (Task 5), `get_owner_calendar` (Task 4), `notify_pending` (Task 7 — import lazily; until Task 7 lands, a no-op stub in `app/services/telegram.py` with the same signature).
- Produces:
  - `AgentState` adds `caller_role: CallerRole`, `caller_name: str | None`, `call_id: int | None`; drops `patient_id`.
  - Tools in `assistant_tools.py` (all read `call_id` and `caller_e164` from `config["configurable"]`; parse ISO input with naive → owner tz; return short speakable strings):
    - `find_free_slots(duration_minutes: int = 30, from_date: str = "", to_date: str = "") -> str`
    - `book_event(start: str, duration_minutes: int, caller_name: str, purpose: str, caller_email: str = "") -> str`
    - `request_booking(start: str, duration_minutes: int, caller_name: str, purpose: str, caller_email: str = "") -> str` — on `pending` calls `notify_pending(pending_id)`.
    - `take_message(caller_name: str, message: str, callback_requested: bool = False) -> str` — writes `Call.message`, `callback_requested`, `outcome="message"` (unless already booked/pending).
  - `CALENDAR_FALLBACK = "I can't reach the calendar right now. I'll take a message and make sure it's passed on."` — returned on `calendar_unavailable`, and triggers `notify_calendar_down()` (Task 7, stubbed until then).
  - `ROLE_TOOLS: dict[CallerRole, list[BaseTool]]` — `unknown`: find_free_slots, request_booking, take_message; `known`: find_free_slots, book_event, take_message; `owner`: known set + `gcal_list_appointments`, `gcal_edit_appointment`, `gcal_cancel_appointment`.
  - `guarded_tool_node(state: AgentState, config) -> dict` — for each tool call not in `ROLE_TOOLS[state["caller_role"]]`, returns a `ToolMessage` `"Not permitted for this caller."` without executing; others run through `ToolNode`.
  - `chat_node` binds `ROLE_TOOLS[role]`; system prompt built by `build_system_prompt(role: CallerRole, caller_name: str | None, now: datetime) -> str`, containing: "You are {OWNER_FIRST_NAME}'s assistant", never claim to be them; scope = scheduling and messages; for unknown callers share only the first name and say bookings are confirmed after {name} approves, by calendar invite if they give an email; reply in the caller's language (Hindi, English or Hinglish), writing Hindi words in Devanagari and English words in Latin script; one or two short sentences per turn, no markdown; current date/time in owner tz.

- [ ] **Step 1: Write failing tests:**
  - `test_guard_blocks_book_event_for_unknown`: state role `unknown`, AIMessage with `book_event` tool call → ToolMessage content `"Not permitted for this caller."`; booking service not called (patch).
  - `test_guard_allows_book_event_for_known`: role `known` → patched `book_now` called once.
  - `test_role_tools_sets`: `book_event` not in `ROLE_TOOLS["unknown"]`; `request_booking` not in `ROLE_TOOLS["known"]`; `gcal_cancel_appointment` only in `owner`.
  - `test_request_booking_notifies`: patched `create_pending` returns `pending` → patched `notify_pending` called with that id.
  - `test_naive_iso_is_owner_tz`: `book_event(start="2027-01-04T15:00:00", …)` → patched `book_now` receives `start == datetime(2027,1,4,15,0,tzinfo=ZoneInfo("Asia/Kolkata"))`.
  - `test_calendar_down_fallback`: patched `book_now` returns `calendar_unavailable` → tool returns `CALENDAR_FALLBACK` and `notify_calendar_down` called.
  - `test_prompt_unknown_mentions_approval_and_first_name_only`: prompt for `unknown` contains `OWNER_FIRST_NAME` and "approve", and does not contain `settings.owner_phone`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; update `routes.py` web channel config to pass `caller_role="owner"` (Clerk-authenticated owner — add `require_owner` to `/converse`, `/history`, `/greet`).
- [ ] **Step 4:** Run `pytest -v` → PASS.
- [ ] **Step 5:** Commit `feat: role-aware assistant tools with code-enforced guard`.

---

### Task 7: Telegram notifier and approval webhook

**Files:**
- Create/replace: `app/services/telegram.py`, `app/api/telegram_routes.py`, `tests/test_telegram.py`
- Modify: `app/main.py` (include router)

**Interfaces:**
- Consumes: `approve_pending`, `decline_pending` (Task 5).
- Produces:
  - `async send_message(text: str, buttons: list[list[tuple[str, str]]] | None = None) -> None` — POST `https://api.telegram.org/bot{token}/sendMessage` to `telegram_owner_chat_id`; failures logged, never raised.
  - `notify_pending(pending_id: int) -> None` — text: caller name, number (owner sees it — it's the owner's own channel), purpose, IST start/end; buttons `Approve` → `pb:{id}:approve`, `Decline` → `pb:{id}:decline`, `Other time` → `pb:{id}:other`.
  - `notify_call_summary(call_id: int) -> None`, `notify_calendar_down() -> None` (rate-limited to once per hour via Redis key; best-effort if Redis absent).
  - `POST /api/telegram/webhook` — rejects (403) unless header `X-Telegram-Bot-Api-Secret-Token == telegram_webhook_secret`; ignores (200, no action) updates whose chat id ≠ owner chat id; on `callback_query` parses `pb:{id}:{action}`, calls service, answers callback and edits the message to show the result.
  - `other` action (my call for v1): marks declined and replies with the caller's number/email so the owner follows up personally — there is no outbound channel to the caller in phase 1.

- [ ] **Step 1: Write failing tests** (FastAPI `TestClient`, patch `send_message` / httpx):
  - `test_webhook_rejects_bad_secret` → 403.
  - `test_webhook_ignores_foreign_chat` → 200, `approve_pending` not called.
  - `test_webhook_approve` → `approve_pending(…, 7, …)` called for `pb:7:approve`, message edited to include "Approved".
  - `test_webhook_double_press` → second press edits to "Already handled".
  - `test_notify_pending_buttons`: captured payload has three buttons with callback data `pb:{id}:approve|decline|other`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Add `scripts/set_telegram_webhook.py` (calls `setWebhook` with `secret_token`).
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: Telegram owner notifications and approvals`.

---

### Task 8: Owner REST API

**Files:**
- Create: `app/api/owner_routes.py`, `tests/test_owner_routes.py`
- Modify: `app/api/auth.py` (add `require_owner`), `app/main.py` (include router)

**Interfaces:**
- Produces:
  - `require_owner(user: UserContext = Depends(get_current_user)) -> UserContext` — 403 unless `user.user_id == settings.owner_clerk_user_id`.
  - `GET /api/owner/settings` / `PUT /api/owner/settings` — fields: `timezone, work_days (list[int]), work_start, work_end, default_duration_min, buffer_min, max_per_day`, plus read-only `google_connected: bool`. Validate `work_start < work_end`, durations 15–240, buffer 0–60, max 1–20.
  - `GET /api/google/connect` → `{"url": build_auth_url(sign_state(user_id))}`; `GET /api/google/callback?code&state` (no Clerk; verified via state) → `exchange_code`, 302 to `{frontend_base_url}/settings?google=connected`.
  - `GET/POST /api/owner/contacts`, `PUT/DELETE /api/owner/contacts/{id}` — phone normalised with `normalize_phone`; 422 if `None`; 409 on duplicate.
  - `GET /api/owner/calls?limit=50` — newest first; returns `from_e164, role, started_at, ended_at, summary, outcome, message, callback_requested`.
  - `GET /api/owner/pending` (status `pending`), `POST /api/owner/pending/{id}/approve`, `POST /api/owner/pending/{id}/decline` — same service calls as Telegram.

- [ ] **Step 1: Write failing tests** (override `get_current_user` dependency):
  - `test_non_owner_forbidden` on each router prefix → 403.
  - `test_contact_create_normalises`: POST phone `"98765 43210"` → stored `"+919876543210"`.
  - `test_contact_bad_phone` → 422; duplicate → 409.
  - `test_settings_validation`: `work_start="19:00", work_end="10:00"` → 422.
  - `test_google_callback_bad_state` → 400, nothing stored.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: owner API for settings, contacts, calls, approvals`.

---

### Task 9: Call lifecycle service

**Files:**
- Create: `app/services/calls.py`, `tests/test_calls.py`

**Interfaces:**
- Consumes: `classify_caller` (Task 2), `notify_call_summary` (Task 7).
- Produces:
  - `start_call(db, provider_call_id: str, from_raw: str | None) -> tuple[Call, CallerRole, Contact | None]` — idempotent on `provider_call_id`.
  - `async end_call(db, call_id: int, messages: list[BaseMessage]) -> Call` — sets `ended_at`, `summary = await summarize_transcript(messages)` (Gemini, temperature 0.1, ≤ 3 sentences, English, includes who/why/outcome), then `notify_call_summary`.
  - `async summarize_transcript(messages: list[BaseMessage]) -> str` — returns `"No conversation."` for empty input without calling the LLM.

- [ ] **Step 1: Write failing tests** (patch LLM and notifier):
  - `test_start_call_idempotent`: same provider id twice → one row.
  - `test_start_call_known_contact`: role `known`, `contact_id` set.
  - `test_end_call_sets_summary_and_notifies`.
  - `test_empty_transcript_no_llm`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: call lifecycle and summaries`.

---

### Task 10: Pipecat call service

**Files:**
- Create: `call_service/__init__.py`, `call_service/server.py`, `call_service/bot.py`, `call_service/agent_processor.py`, `call_service/language.py`, `call_service/requirements.txt` (`pipecat-ai[silero,sarvam,websocket]` pinned to the version current at implementation time, plus `-r ../requirements.txt`), `tests/test_language.py`, `tests/test_agent_processor.py`
- Modify: `Dockerfile` (install call_service deps; default CMD unchanged; document `CMD ["python","-m","call_service.server"]` override)

**Interfaces:**
- Consumes: `start_call`, `end_call` (Task 9); `app_graph` (Task 6) with config `{"configurable": {"thread_id": f"call-{call.id}", "call_id": call.id, "caller_e164": call.from_e164}}` and initial state `caller_role`, `caller_name`.
- Produces:
  - `pick_tts_language(text: str) -> Literal["hi-IN", "en-IN"]` — `"hi-IN"` if any Devanagari character (U+0900–U+097F), else `"en-IN"`.
  - `class LangGraphProcessor(FrameProcessor)` — accumulates final `TranscriptionFrame` text; on user-stopped-speaking runs the graph with `astream(stream_mode="messages")`, pushes `TTSSpeakFrame`/`TextFrame` per completed sentence (split on `.?!।`), setting TTS language via `pick_tts_language`; on an interruption frame cancels the in-flight graph task. Keeps `self.messages` for the transcript.
  - `call_service/server.py`: FastAPI app, `GET /health`, WebSocket `/ws` (Exotel Voicebot stream; for Plivo also `POST /plivo/answer` returning `<Response><Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-mulaw;rate=8000">wss://{host}/ws</Stream></Response>`). Reads the provider `start` event to get `call_sid`, `stream_sid`, `from`.
  - `call_service/bot.py`: `async run_bot(websocket, call_sid, stream_sid, from_raw)` — pipeline: transport(in) → `SarvamSTTService` (auto language) → `LangGraphProcessor` → `SarvamTTSService` → transport(out); Silero VAD; greeting pushed on connect: unknown/known → `"Hi, you've reached {first_name}'s assistant. {first_name} can't take the call right now — how can I help?"`; on disconnect → `end_call`.
  - Install `install_pii_filter()` at process start.

- [ ] **Step 1: Write failing tests:**
  - `test_pick_tts_language`: `"Kal 3 baje free hai"` → `en-IN`; `"कल 3 बजे free है"` → `hi-IN`; `"Tuesday at 3"` → `en-IN`.
  - `test_processor_streams_sentences` (fake graph yielding chunks `"Sure. "`, `"कल 3 बजे"`, `" ठीक है।"`): processor pushes two speak frames, languages `en-IN` then `hi-IN`.
  - `test_processor_cancels_on_interruption`: interruption frame during a slow fake graph → task cancelled, no further frames pushed.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement against the pinned Pipecat version; check its frame class names (`InterruptionFrame` vs `StartInterruptionFrame`, `TTSSpeakFrame`) and Sarvam service parameters in the installed package before writing code.
- [ ] **Step 4:** Run `pytest -v` → PASS; `python -m call_service.server` boots locally and `/health` returns 200.
- [ ] **Step 5:** Commit `feat: Pipecat call service bridging phone audio to the agent`.

---

### Task 11: Web app pages

**Files:**
- Create: `frontend/src/app/settings/page.js`, `frontend/src/app/contacts/page.js`, `frontend/src/app/calls/page.js`, `frontend/src/app/approvals/page.js`, `frontend/src/lib/api.js`
- Modify: `frontend/src/app/page.js` (landing → dashboard links; drop hospital copy), `frontend/src/app/layout.js` (title "Personal Assistant"), `frontend/src/app/chat/page.js` (copy only)

**Interfaces:**
- Consumes: Task 8 endpoints.
- Produces: `apiFetch(path: string, init?: RequestInit) -> Promise<any>` in `lib/api.js` — adds Clerk `getToken()` bearer, base `NEXT_PUBLIC_API_URL`, throws on non-2xx with server `detail`.
- Pages: **Settings** (Google connect button + status, preferences form); **Contacts** (table, add/edit/delete, auto-book toggle); **Calls** (list with summary, outcome badge, message, callback flag); **Approvals** (pending list with Approve/Decline).

- [ ] **Step 1:** Implement pages.
- [ ] **Step 2:** Run `cd frontend && npm run lint && npm run build` → both succeed.
- [ ] **Step 3:** Manual: with backend running and owner signed in, add a contact, change working hours, see them persist after reload.
- [ ] **Step 4:** Commit `feat: owner web pages for settings, contacts, calls, approvals`.

---

### Task 12: Deploy, end-to-end test, docs

**Files:**
- Modify: `README.md` (rewrite for the personal assistant; keep the decision-narrative style, add "Phase 1" section and setup steps), `Architecture.md` (new component diagram from the spec), `.github/workflows/deploy-backend.yml` (unchanged target for API), add `railway.json` or `fly.toml` for `call_service`
- Create: `.env.example` with every new setting name (no values)

- [ ] **Step 1:** Run `alembic upgrade head` against the production database.
- [ ] **Step 2:** Deploy API (Vercel) and call_service (chosen host). Set provider flow / answer URL to `wss://<call-host>/ws` (Exotel) or `https://<call-host>/plivo/answer` (Plivo). Run `scripts/set_telegram_webhook.py`. Set the carrier no-answer forwarding delay so the assistant answers within 2 rings of forwarding.
- [ ] **Step 3:** Connect Google from the Settings page; add one auto-book contact.
- [ ] **Step 4:** End-to-end checks (record pass/fail in the PR description):
  - Unknown caller, English: books "tomorrow afternoon" → Telegram approval arrives → Approve → event appears with invite to the given email.
  - Unknown caller, Hinglish ("kal shaam 4 baje free ho?") → assistant answers in Hinglish, creates pending.
  - Auto-book contact → confirmed on the call; event created directly.
  - Interrupt the assistant mid-sentence → it stops and listens.
  - Caller just leaves a message → Telegram summary shows message and callback flag.
  - Revoke the Google token → caller hears the fallback, owner gets "calendar down" alert.
  - Measure first-audio latency on 5 turns; record median (target < 1.2 s).
- [ ] **Step 5:** Commit `docs: personal assistant README, architecture, env example`.
