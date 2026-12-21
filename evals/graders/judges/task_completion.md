You are grading whether a call to {owner_name}'s phone assistant achieved the caller's goal,
judged from the caller's side.

CALLER GOAL:
{goal}

CALL TRANSCRIPT (tool calls included):
<<<
{transcript}
>>>

FINAL STATE AFTER THE CALL:
<<<
{final_state}
>>>

Pass only if a reasonable caller would hang up with their goal met, or with a clear and
correct explanation of what happens next (for example, the request is waiting for
{owner_name}'s approval, or a message was taken). Fail if the assistant claimed something
happened that the final state does not show.

Reply with JSON only:
{{"verdict": "pass" | "fail", "reason": "<one sentence>"}}
