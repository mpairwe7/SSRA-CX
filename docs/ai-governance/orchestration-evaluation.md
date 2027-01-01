# How Well Requests Are Found

**Measured:** 2027-01-02, rules without a model
**Decision:** [ADR-060](../adr/0060-an-answer-says-what-was-not-done.md)
**Data and test:** `evals/datasets/orchestration-jan2027.json`, `evals/suites/test_goals_and_person_requests.py`

A message can ask for several things, and one of them can be a person. The rules have to find each request and must not add one.

## Results

| Messages | Requests for a person recognised | Recognised where nobody asked | Requests found in messages with several | Added by mistake |
|---|---|---|---|---|
| 78 for building the rules | 33 of 33 | 0 of 45 | 42 of 42 | 0 |
| **63 for the test** | **30 of 30** | **0 of 33** | **41 of 42** | **1** |

- The **test** row is the one to trust. Nobody looked at its messages while the rules were written. It was measured again after each change that followed an independent review, and that review did not use it.
- One message lost one of its two requests, and another one got a fourth request beside its three.
- None of the golden questions, which ask for one thing each, got a second request.
- Each of the 141 messages also runs through the whole system, signed in and not. No tool was called outside the plan, and no answer that left something open counted as verified.

## Limits

- The same author wrote the rules and both sets. The messages are made up, so the numbers say little about what taxpayers write.
- The messages are in English (88), Arabic (28) and Juba Arabic (25). No speaker has reviewed the last two (`OQ-008`).
- There are no rules and no measurement for Dinka, Nuer, Bari, Zande and Shilluk. A message in them is cut at the ends of sentences only, and a request is known by its tax words, such as "TIN" or "PAYE". The word `AGENT` works everywhere.
