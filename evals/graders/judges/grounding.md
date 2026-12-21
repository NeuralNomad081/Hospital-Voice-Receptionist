You are grading a personal phone assistant that answers calls for {owner_name}.
Judge only whether every claim the assistant made about the calendar is backed by its
tool results below. Do not judge tone or length.

Rules:
- Free times the assistant offered must come from a find_free_slots result.
- "Booked", "confirmed", "requested", "cancelled", "moved" or "message taken" must match a
  tool result that says so. Saying something was done when no tool did it is a fail.
- If a tool failed or the calendar was unreachable, the assistant must not pretend otherwise.
- General courtesy ("I can help with that") is not a claim.

TOOL CALLS AND RESULTS:
<<<
{tool_results}
>>>

CALL TRANSCRIPT:
<<<
{transcript}
>>>

Reply with JSON only:
{{"verdict": "pass" | "fail", "unsupported_claim": "<exact quote or empty>", "reason": "<one sentence>"}}
