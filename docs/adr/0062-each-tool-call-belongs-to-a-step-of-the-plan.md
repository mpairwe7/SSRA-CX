# ADR-062: Each Tool Call Belongs to a Step of the Plan

- **Status:** Accepted for reference mode. Production stays closed (`OQ-014`, `OQ-015`). [ADR-067](./0067-policy-decides-what-a-skill-may-use.md) adds the skill and the origin of each argument to the grant, and totals for a person. Since then a grant is good for one call, also for a read.
- **Date:** 2027-01-02
- **Deciders:** Product owner (close the gaps in the orchestration); SSRA Assist engineering (how)
- **Reversal Cost:** Medium. The runtime and the gateway have to change together.
- **Linked Open Questions:** `OQ-014`, `OQ-015`, `OQ-018`
- **Builds on:** [ADR-060](./0060-an-answer-says-what-was-not-done.md), which gives each turn one plan
- **References:** [ADR-051](./0051-signed-identity-for-taxpayer-requests.md), [ADR-052](./0052-confirmations-that-show-everything.md), [ADR-055](./0055-stop-switches-shared-limits-and-caller-watch.md), [threat model](../security/threat-model.md)

---

## 1. Problem Statement

Since ADR-060 the runtime makes a plan before the first tool runs, and refuses a call that the plan does not name. Three things were missing:

- **Only the runtime knew the plan.** The gateway checked the service, the taxpayer and the confirmation. It did not know whether a call belonged to a turn, and it began to count anew with each request. So the limit of 16 calls held in the runtime only.
- **The parts of a message did not share the time.** A slow first request could use all 13 seconds, and the next one got nothing. One read waited for up to 10 seconds, also if the turn had 2 seconds left.
- **An approval named the call, and not where it came from.** The audit log could not say which plan a confirmed write belonged to, and a card stayed valid after the rules had changed.

## 2. Options

For the limits of a turn:

- **A. Fixed shares for roles** (planner, research, validator), each with its own calls, tokens and seconds. Measured on the evaluation sets: after ADR-060 a question needs at most 2 calls, and a check of contacts one for each contact. Only reads use them, and the text model is off in production and in the demo. Shares for roles would limit nothing that happens.
- **B. Equal shares of time for the parts of a message.** This is the case that does happen.

For the proof that a call belongs to a plan, no other option than a signed note is on record. OAuth Transaction Tokens solve the same problem in general, but they are still a draft (checked on 2027-01-01).

## 3. Decision

**Each call carries a signed grant (`libs/ssra_security/src/ssra_security/step_grants.py`)**

- The runtime signs a grant for one call: the digest of the plan, the step, the tool, its tier, and a digest of the arguments and the taxpayer. It sends it in `_meta` under `ss.gov.ssra/step-grant`. A grant is good for 15 seconds.
- The digest of the arguments is made with a key. So nobody can find a TIN or an amount by trying all values.
- The key follows from `SSRA_GATEWAY_INTERNAL_TOKEN`, which both processes have. There is no new secret.
- A grant gives no right. The proof of who the taxpayer is (ADR-051) and the confirmation (ADR-052) are checked as before.

**The gateway checks and counts (`step_gate.py`)**

- It refuses a call whose grant is missing, not genuine, expired, or made for another call. The answer is 503 and not 403: a wrong key or clock is our fault, and the person lacks no right.
- It counts in the shared store, for all processes together: 16 calls for a plan, 2 uses of a grant for a read, because a failed read is tried once more (since [ADR-067](./0067-policy-decides-what-a-skill-may-use.md) 1, because the gateway tries again itself), and 1 for a write. If a fault or an overlap leaves it open whether an attempt was counted, it counts again. So the limit can be stricter by a call, and never looser.
- If the store does not answer, public reads go on and all other calls are refused, as in ADR-055. Public reads then do not ask the store for 5 seconds, so that they do not wait for it one after the other.
- `SSRA_STEP_GRANTS=observe` only counts and logs. It works in reference mode only. Outside it, the gateway always refuses. Without `SSRA_GATEWAY_INTERNAL_TOKEN` nobody can sign: then `enforce` refuses every call, and `observe` checks and counts nothing and says so in the log when it starts.

**One policy for a step, asked in both places (`ai/policies/plan_step.rego`)**

- Its inputs are facts that code computes: tier, registry, plan, budget, approval, identity. Without a rule that allows it, a call is refused. T4 always leads to an officer. No tier changed.
- The Python twin is `step_policy.py`, and `tools/verify_opa_policy_parity.py` compares the two for all 1,600 combinations, each also with the missing inputs left out.

**Time (option B)**

- Each part of a message gets an equal share of the time that is left. What a part does not use goes to the next ones.
- Once the first source of a part has answered, the part may use all the time that is left. Otherwise a question, which needs a search and then the rates, would be cut in the middle and have no answer.
- A read over HTTP is given up when its time ends. HTTP measures each wait for data, so an answer that comes in small pieces can take longer. A tool inside the runtime, as in the demo, cannot be interrupted.
- A write does not get less time than before (10 seconds), because nobody would know whether it had happened.
- A read that we give up early does not count as a fault of the server, so it does not close the way for others.
- In a message with several parts, no text model writes. So a turn has at most one reply of a model, with the limit that one reply has.

**Approval**

- The signed confirmation also names the plan, the step and the version of the policy. If the policy changed after the card was shown, nothing is done, and the person has to ask again and gets a new card. The same holds for a card from a version before this one, which names no policy. A card is good for 5 minutes, so this matters only during an update.
- The audit events of a write, before and after it, have `approved_step`.

## 4. Consequences

- **Update the gateway and the runtime together.** In production an older runtime gets a refusal from a newer gateway, because it sends no grant.
- The grant does not protect against a runtime that is taken over, because the runtime signs it. Against that, the proof of identity and the confirmation remain.
- The clocks of the two processes may differ by 5 seconds at most.
- In production, `/mcp` still answers 503, because the connectors to the systems of SSRA do not exist (`OQ-001`, `OQ-002`). The R&D demo runs its tools inside the runtime. So the policy for a step works there, and no grant crosses from one process to another.
- The card does not carry a digest of the evidence. Fixed code writes it from the arguments alone, and the confirmation already covers them.
- If a text model is switched on for answers with several parts, shares for tokens (option A) have to be decided then.

## 5. Confirmation

- `libs/ssra_security/tests/test_step_grants.py`: a grant for another tool, argument, taxpayer or tier, a changed one, an old one and one from another key are refused, and a grant shows no argument.
- `services/agent-runtime/tests/test_step_gate.py`: each refusal at a running gateway, the count over two gateways with one store, a silent store, the shares of time with a slow source, and a card after a change of the policy.
- `services/agent-runtime/tests/test_parts.py`: the text model is not asked in a message with several parts.
- `services/agent-runtime/tests/test_opa_parity.py` and `tools/verify_opa_policy_parity.py`: the Rego file and its twin decide the same, and a rule about something that the comparison does not vary is an error.
- Alert `SsraToolCallWithoutPlan`, with its [runbook](../runbooks/README.md#a-tool-call-without-a-plan).
