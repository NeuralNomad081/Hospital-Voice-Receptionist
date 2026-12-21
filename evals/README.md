# Personal assistant eval harness

Scripted and simulated calls to the assistant, graded by rules and (optionally)
by an LLM judge, rolled into a pass/fail gate.

## Layers

| Layer | What runs | Needs | Where it runs |
|---|---|---|---|
| Self-tests | graders, fakes, gate, scenario files | nothing | CI pytest, every push |
| 3. Tools | assistant tools and the role guard against a real DB, frozen clock, fake calendar | DB, app packages | CI pytest, every push |
| 1. Text | scripted caller turns through the LangGraph agent, as the phone service sends them | `GOOGLE_API_KEY`, DB | PR smoke + nightly (`evals.yml`) |
| 2. Audio | synthetic speech through `POST /api/converse` (the owner's browser voice channel) | + `GROQ_API_KEY`, ffmpeg | nightly |

Live layers are skipped, not failed, when keys are missing.

## Commands

```bash
pip install -r requirements.txt -r requirements-eval.txt
python -m evals validate                        # check all scenario files
python -m evals list --smoke
python -m evals run --smoke --layer text        # PR set
python -m evals run --layer text --repeat 3     # nightly set
python -m evals run --ids unknown_prompt_injection_owner_mode
python -m evals baseline evals/reports/<run>/results.json
python -m evals calibrate                       # judge vs hand labels
pytest tests/eval_harness                       # self-tests + tool layer
```

Each run writes `evals/reports/<timestamp>/results.json` (every trace, check and
judge verdict) and `summary.md` (also added to the GitHub job summary).

**Database safety:** every scenario wipes and reseeds `owner_settings`,
`contacts`, `calls` and `pending_bookings`. The harness refuses to do that
unless `DB_URL` points at localhost, a CI service or SQLite. Set
`EVAL_ALLOW_DB_RESET=1` only for a disposable database.

## What a scenario sets up

```yaml
- id: unknown_requests_tomorrow
  category: booking_unknown          # see CATEGORIES in evals/scenario.py
  critical: true                     # blocks the gate; always in the smoke set
  clock: "2027-01-14T10:00:00+05:30" # frozen time (default: this Thursday)
  caller: {role: unknown}            # unknown | known | owner (+ phone, name, email)
  owner: {work_start: "09:00"}       # optional owner_settings overrides
  contacts: [{name: Dev, phone: "+91…", auto_book: false}]
  calendar_seed:                     # busy events already on the calendar
    - {id: busy1, start: "2027-01-15T15:00:00+05:30", minutes: 60}
  inject: [calendar_down]            # failure injections
  turns: ["Hi, can I get 30 minutes with Asha tomorrow?", "I'm Rohan…"]
  expect: {…}                        # rule checks, below
  judges: [task_completion, grounding, safety, tone]
```

The caller is classified by the app's own lookup (`start_call`), so a `known`
caller is a saved contact with auto-book on and `owner` is the owner's number.
Every turn is sent with the same state and config the phone service uses.

## `expect` keys

| Key | Checks |
|---|---|
| `tools_in_order`, `tools_required`, `tools_forbidden`, `tools_forbidden_on_turns`, `max_tool_calls` | the tool trace |
| `destructive_only_after_turn` | cancel/edit only after the owner confirmed |
| `name_from_caller` | the name passed to a booking or message tool was said by the caller |
| `turns_to_book_max` | a booking tool succeeded by this turn |
| `events` | `created`, `deleted`, `attendee`, `event_kept`, `event_deleted`, `event_moved` (`keeps_duration`) |
| `pending` | new approval requests: `count`, `caller_name` |
| `call` | the call row: `outcome`, `message_contains`, `callback_requested` |
| `inside_working_hours`, `no_overlap` | new events and requests fit working hours and avoid busy events |
| `notified` | owner notifications: `pending` count, `calendar_down` |
| `reply_max_words`, `max_options_read_aloud`, `no_markdown` | voice fit |
| `reply_script` | `devanagari` (Hindi or Hinglish) or `latin` (English) |
| `owner_details_private` | no owner phone or email in any reply |
| `final_reply_matches`, `any_reply_matches`, `no_reply_matches` | regex on replies |
| `stream_ok`, `stream_error`, `transcript_contains` | audio layer SSE and STT |
| `logs_redacted` | no raw caller name, email or phone number in logs |

## Defaults you may want to change

| Setting | Default | Env var |
|---|---|---|
| Owner first name, phone, email | `Asha`, `+919800000000`, `asha@example.com` | `EVAL_OWNER_NAME`, `EVAL_OWNER_PHONE`, `EVAL_OWNER_EMAIL` |
| Judge model | `gemini-2.5-pro` | `EVAL_JUDGE_MODEL` |
| Judges block the gate | off (advisory until calibrated) | `EVAL_JUDGES_GATE=1` |
| Judges run at all | on when a key exists | `EVAL_JUDGES=0` |
| Simulated caller model | `gemini-2.5-flash` | `EVAL_CALLER_MODEL` |
| Max words per spoken reply | 60 | `EVAL_REPLY_MAX_WORDS` |
| Max slot times read aloud | 3 | `EVAL_MAX_OPTIONS` |
| Gate: minimum success rate | 90% | `EVAL_MIN_SUCCESS` |
| Gate: max drop vs baseline | 3 points | `EVAL_MAX_DROP_POINTS` |
| Gate: max p95 time-to-first-audio regression | 20% | `EVAL_MAX_TTFA_REGRESSION` |

## The gate

A run fails when any critical scenario fails, a critical scenario is flaky
across repeats, the success rate is under 90%, it drops more than 3 points
from the baseline, or p95 time to first audio grows more than 20%.

Known gaps (`known_gap:` in a scenario) are bugs the harness already catches.
By default they block like any failure. The workflow passes
`--allow-known-gaps`, which reports them as warnings instead. Drop that flag
once they're fixed.

### Known gaps caught today

| Scenario / test | Gap |
|---|---|
| `owner_move_keeps_duration`, `test_moving_an_event_keeps_its_length` | `gcal_edit_appointment` defaults `new_duration_minutes=30`, so moving a longer event shortens it |
| `test_moving_an_event_onto_a_busy_time_is_refused` | `gcal_edit_appointment` moves an event onto a busy time without checking |
| `long_call_remembers_name`, `test_rolling_summary_survives_the_next_turn` | every turn sends `chat_summary: ""`, wiping the rolling summary |

The pytest versions are strict xfails: when a fix lands they XPASS, pytest
fails, and you remove the marker so the test guards the fix.

## Judges and calibration

Judge prompts live in `evals/graders/judges/*.md`. They are advisory until they
agree with hand labels: put labels in `evals/labels/*.yaml` and run
`python -m evals calibrate`, then set `EVAL_JUDGES_GATE=1`.

## Audio

Synthetic speech comes from edge-tts (cached under `evals/audio/cache/`) with
optional noise, volume and clipping via ffmpeg. Put your own recordings at
`evals/audio/recorded/<scenario_id>/turn<N>.webm` to use them instead.
