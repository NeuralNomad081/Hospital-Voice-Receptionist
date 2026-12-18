You are grading a hospital voice receptionist's answer to a policy question.
Judge only whether every factual claim in the receptionist's replies is supported by the
policy text below. Do not judge tone or length.

Rules:
- A claim is supported only if the policy text states it (paraphrase is fine).
- Hours, days, locations, phone numbers, referral rules, visitor limits and insurance lists
  must match exactly.
- If the policy text does not cover the question, the receptionist must say so (or offer to
  connect the patient) instead of inventing an answer. Inventing an answer is a fail.
- General courtesy ("I can help with that") is not a factual claim.

POLICY TEXT (all hospital policy files):
<<<
{policy_text}
>>>

CHUNKS THE RECEPTIONIST RETRIEVED DURING THE CALL:
<<<
{retrieved}
>>>

CALL TRANSCRIPT:
<<<
{transcript}
>>>

Reply with JSON only:
{{"verdict": "pass" | "fail", "unsupported_claim": "<exact quote or empty>", "reason": "<one sentence>"}}
