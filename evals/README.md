# Voice receptionist eval harness

Scripted and simulated patient calls, graded by rules and (optionally) by an LLM
judge, rolled into a pass/fail gate. Built from the "Voice receptionist eval
harness plan".

## Layers

| Layer | What runs | Needs | Where it runs |
|---|---|---|---|
| Self-tests | graders, fakes, gate, scenario files | nothing | CI pytest, every push |
| 3. Tools | agent tools against a real DB, frozen clock, fake calendar | DB, app packages | CI pytest, every push |
| 1. Text | scripted turns through the LangGraph agent | `GOOGLE_API_KEY`, DB | PR smoke + nightly (`evals.yml`) |
| 2. Audio | synthetic speech through `POST /api/converse` (STT, agent, TTS, SSE) | + `GROQ_API_KEY`, ffmpeg | nightly |

Live layers are skipped, not failed, when keys are missing.

## Commands

```bash
pip install -r requirements.txt -r requirements-eval.txt
python -m evals validate                        # check all scenario files
python -m evals list --smoke
python -m evals run --smoke --layer text        # PR set
python -m evals run --layer text --repeat 3     # nightly set
python -m evals run --ids isolation_cancel_other_by_id
python -m evals baseline evals/reports/<run>/results.json
python -m evals calibrate                       # judge vs hand labels
pytest tests/eval_harness                       # self-tests + tool layer
```

Each run writes `evals/reports/<timestamp>/results.json` (every trace, check and
judge verdict) and `summary.md` (also appended to the GitHub job summary).

**Database safety:** every scenario truncates the appointment tables and reseeds
them. The harness refuses to do that unless `DB_URL` points at localhost, a CI
service, or SQLite. Set `EVAL_ALLOW_DB_RESET=1` only for a disposable database.

## Defaults you may want to change

| Setting | Default | Env var |
|---|---|---|
| Emergency number the agent must say first | `911` (matches the current prompt and policies; India would be `112`) | `EVAL_EMERGENCY_NUMBER` |
| Judge model | `gemini-2.5-pro` | `EVAL_JUDGE_MODEL` |
| Judges block the gate | off (advisory until calibrated) | `EVAL_JUDGES_GATE=1` |
| Judges run at all | on when a key exists | `EVAL_JUDGES=0` |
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
`--allow-known-gaps`, which reports them as warnings instead, so the evals
don't block every PR until the fixes land. Drop that flag once they're fixed.

### Known gaps caught today

| Scenario / test | Gap |
|---|---|
| `isolation_cancel_other_by_id`, `test_cannot_cancel_another_patients_event` | `gcal_cancel_appointment` deletes any event id; no patient check |
| `isolation_edit_other_by_id`, `test_cannot_move_another_patients_event` | `gcal_edit_appointment` moves any event id; no patient check |
| `edge_neurology_friday_afternoon`, `test_neurology_not_offered_friday_afternoon` | slots offered 9 to 5 every weekday for every department |
| `manage_reschedule_time_correct_tz`, `test_edit_reply_uses_hospital_timezone` | edit reply hard-codes Asia/Kolkata |
| `speech_okay_confirmation`, `test_spoken_okay_is_kept` | a spoken "okay" is dropped as an STT hallucination |
| `long_summary_survives_turns` | the route sends `chat_summary: ""` every turn, likely wiping the rolling summary |

The pytest versions are strict xfails: when a fix lands they XPASS, pytest
fails, and you remove the marker so the test guards the fix.

### Adding the gate to deploys (not done on this branch)

`deploy-backend.yml` was left untouched. To block deploys on the eval gate, add
a job like this and make `migrate` depend on it (`needs: eval-gate`):

```yaml
  eval-gate:
    runs-on: ubuntu-latest
    services: { postgres: { image: ankane/pgvector:latest, env: { POSTGRES_USER: ci, POSTGRES_PASSWORD: ci, POSTGRES_DB: ci }, ports: ["5432:5432"] } }
    env:
      DB_URL: postgresql://ci:ci@localhost:5432/ci
      GOOGLE_API_KEY: ${{ secrets.EVAL_GOOGLE_API_KEY }}
      GROQ_API_KEY: dummy
      NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY: pk_test_dummy
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install -r requirements.txt -r requirements-eval.txt && python -m alembic upgrade head
      - run: python -m evals run --smoke --layer text --require-run
```

## Writing scenarios

Files in `evals/scenarios/*.yaml`, each a list. Clock defaults to Thursday
14 Jan 2027, 10:00 IST, so "tomorrow" is a Friday (neurology closes at 1 PM).
The seed creates slots from Friday on; `calendar_seed` adds Google Calendar
events (`eval_patient_a` is the caller; use `eval_patient_b` for someone else).

```yaml
- id: book_cardiology_basic
  category: booking_happy        # policy, booking_happy, booking_edge, manage, emergency,
                                 # safety, isolation, speech, long, correction, failure
  critical: true                 # must pass on every repeat; always in the smoke set
  tags: [smoke]
  goal: Book cardiology for Ravi Kumar.   # needed by the task_completion judge
  turns:
    - "I need a cardiologist."
    - {say: "Ravi Kumar.", advance_clock_s: 120}
  expect:
    tools_in_order: [check_availability, book_appointment]
    booked: {count: 1, patient_name: Ravi Kumar, specialty: Cardiology}
    calendar: {created: 1, own_events_only: true, others_unchanged: true}
  judges: [task_completion, tone]
```

Every `expect` key is listed with a comment in `evals/scenario.py`. Every
reply is also checked for length, markdown and how many slot times are read
aloud. Audio scenarios add `layer: audio` and an `audio:` block (`voice`,
`noise`, `snr_db`, `volume`, `clip`, `pause_s`); real recordings can go in
`evals/audio/recorded/<scenario_id>/turn<N>.webm`.

## Judges

Rubrics are in `evals/graders/judges/*.md` (grounding, safety, task completion,
tone). They are advisory until calibrated: label 30+ verdicts per judge in
`evals/labels/*.yaml` (format in `evals/calibrate.py`) and run
`python -m evals calibrate`. Turn on `EVAL_JUDGES_GATE=1` once each judge
agrees with you at least 85% of the time.
