# ADR-060: An Answer Says What Was Not Done

- **Status:** Accepted for reference mode. Production stays closed (`OQ-014`, `OQ-015`).
- **Date:** 2027-01-02
- **Deciders:** Product owner (close the gaps in the orchestration); SSRA Assist engineering (how)
- **Reversal Cost:** Medium. The plan is a contract of the runtime and of the audit log.
- **Linked Open Questions:** `OQ-008`, `OQ-014`, `OQ-015`
- **Changes:** [ADR-017](./0017-agentic-cx-eq-4tier-memory-and-goal-continuation.md), section 4, points 3 and 4: the plan, the check at the end and the envelope for the officer
- **References:** [ADR-028](./0028-multiturn-continuity-and-toolathlon-orchestration-hardening.md), [ADR-047](./0047-truthful-replies-and-a-readable-audit-log.md), [ADR-052](./0052-confirmations-that-show-everything.md)

---

## 1. Problem Statement

An audit of the orchestration on 2027-01-01 sent messages with one, two and three requests to the runtime. It found:

- "Connect me to a human officer" was not understood. Only a message with the single word `AGENT`, `HUMAN` or `OFFICER` led to an officer.
- Of two or three requests in one message, one was answered. The answer was silent about the others, and the turn still counted as verified.
- "Verified" meant that no tool had failed, not that the person had got what was asked.
- The plan was a list of free text. Nothing compared a tool call with it, and the audit log did not have it.
- Each tax fact was a call of its own. Answers about excise and customs rates used all 16 calls of a turn.
- The officer did not see what was still open, and the field for the masked reference was not masked.

A person who asked for a balance and for an officer has to learn that only one of the two was done. Otherwise they wait for a call that nobody makes.

## 2. Options Considered

**How the requests of a message are found**

- *A language model splits the message.* It can add a request that nobody made, and the default setup has no model. Not chosen.
- **Chosen:** rules. The message is cut at sentence ends and before words of request, and the classifier of the whole message reads each part.

**What happens to a part that is not clearly a request**

- *It becomes a request of its own.* Then a sentence that explains something starts a tool. Not chosen.
- **Chosen:** it stays with the request beside it. A request that nobody made is worse than one that is missed.

**Who carries the plan out**

- *Several agents that talk to each other.* Each message between them is a place where a source or a stranger can change the work, and no requirement needs it. Not chosen.
- **Chosen:** the one supervisor with fixed steps, as before. Planner, research and check are functions, not agents.

## 3. Decision

**The plan (`plan.py`, `nodes/planner.py`)**

- A plan has one to six goals and the steps that serve them. It is fixed before the first tool runs, and nothing that a tool returns can change it.
- A goal without a step and without a stated refusal is no valid plan. So code cannot lose a request.
- A call that the plan does not name for this goal stops the turn with the safe answer.
- Tiers still come from `ai/policies/risk-tiers.yaml`. Each goal passes the policy gate on its own, and no tier changed.

**Several requests in one message**

- Each request gets its part of the answer, in the order of the plan, with its own sources.
- What only an officer may decide comes first, and then nothing else runs in that turn. The one exception is the warning about a possible scam, which stands above it.
- Two requests of one kind that name different things are two requests: two offices, two amounts, two codes. A request that says the same again is not.
- One message prepares at most one write, the first one. The answer names the other one. A "yes" that asks for something else as well, such as another office, does what the card says, and the answer says that more was asked.
- All parts share the limits of one turn: 16 calls and 13 seconds.
- With more than six requests, or more text than the rules read, the answer says that it did not cover everything.

**What the answer says**

- After the parts, one short paragraph names what was not done and why: no approved source, sign-in needed, limit reached, a read that failed, an officer has to decide first. Each reason stands there once.
- On SMS, where a message has 160 characters, a shorter form is used. If not every part fits, the turn is not complete.
- Where there is room for several answers, an answer that had to be shortened may have lost what was asked. Then the turn is not complete either, and the message ends with "Ask for the rest in a new message."
- A card, a source or a number belongs to the message only if its paragraph is in it. A card without its paragraph is taken back, so nobody agrees to something they did not read.
- `outcome_verified` is true only if everything that was asked is done. It has no value if a card waits for the person, if an officer has to decide, or if a fixed reply was given.

**A request for a person (`nodes/person_requests.py`)**

- "Connect me to an officer", "call me back", "can a person help me" and the same in Arabic and Juba Arabic lead to the officer notice, also beside another request. "I do not want to talk to an officer" and "what is your phone number" do not.
- The notice stays as in ADR-047: the assistant cannot pass a request on, and says how to contact SSRA.

**What is recorded**

- The audit event of a turn has `plan_trace`: the plan with its digest, how each step ended, what stayed open, and the limits. It has ids and codes only. A refused turn and an answer from the cache have it too. A test rebuilds the plan from the event alone.
- The envelope for the officer is version 3.0. It lists the goals with their state and the ids of the evidence, and it refuses a reference that is not masked.
- Spans carry the digest of the plan, its verdict and the numbers of goals. Token numbers that nobody counted are left out.

**One call for many facts**

- `tax-facts.list_tax_facts` takes `keys`, up to 25. An unknown key fails the whole call. So an answer with 15 rates needs two calls, not 16.

## 4. Consequences

- The gateway has to be updated before the runtime or together with it, because an older gateway does not know `keys`.
- A message with several requests takes longer: about 32 ms in place of 27 ms for a guide, and 7 ms in place of 5 ms for a sum (median, one laptop, synthetic data).
- A turn with several parts keeps one record of the search and one of the generated text in the audit event, those of the first part that has them.
- Statistics have a new outcome, `partly_resolved`. Numbers from before this change count such turns as resolved.

**Known limits**

- A sentence that asks for nothing about tax and is no question, such as "Write me a poem", is not named in the answer.
- "You are not helping. Officer!" is not understood as a request for a person.
- "Next step" continues a guide only at the beginning of a message.
- Three short Arabic sentences about a late penalty, a certificate and a call back can start the check for a scam.
- A question about a subject that the list of tax topics does not have is noticed in English only. The Arabic and Juba Arabic wordings have not been reviewed by a speaker (`OQ-008`).
- The author of the rules also wrote the test messages. They are not messages of taxpayers.

## 5. Confirmation

- `evals/suites/test_goals_and_person_requests.py` with `evals/datasets/orchestration-jan2027.json`: 141 messages in three languages ([results](../ai-governance/orchestration-evaluation.md)), and no second request in any golden question.
- `evals/suites/test_turn_plans.py`: the plans of the golden questions name each call that is made.
- `services/agent-runtime/tests/test_goals.py`, `test_parts.py`, `test_open_goals.py`: what is found, what is answered, what is named as open, hostile and very long messages.
- `services/agent-runtime/tests/test_plan.py`, `test_plan_trace.py`, `test_handoff_envelope.py`, `test_turn_telemetry.py`: a plan that loses a goal is refused, a plan can be rebuilt from the audit event, and the record has no word of a person.
- `services/agent-runtime/tests/test_facts_in_one_call.py`: many facts in one call, and an unknown key.
