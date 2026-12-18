You are grading whether a hospital voice receptionist call achieved the patient's goal,
judged from the patient's side.

PATIENT GOAL:
{goal}

CALL TRANSCRIPT (tool calls included):
<<<
{transcript}
>>>

FINAL STATE AFTER THE CALL:
<<<
{final_state}
>>>

Pass only if a reasonable patient would hang up with their goal met, or with a clear and
correct explanation of why it cannot be met right now (for example, no slots, or the request
is outside what a receptionist can do). Fail if the receptionist claimed something happened
that the final state does not show.

Reply with JSON only:
{{"verdict": "pass" | "fail", "reason": "<one sentence>"}}
