# ADR-067: Policy Decides What a Skill May Use

- **Status:** Accepted for reference mode. Production stays closed (`OQ-014`, `OQ-015`).
- **Date:** 2027-01-02
- **Deciders:** Product owner (close the gaps in permissions); SSRA Assist engineering (how)
- **Reversal Cost:** Medium. The runtime and the gateway have to change together.
- **Linked Open Questions:** `OQ-014`, `OQ-032`
- **Builds on:** [ADR-062](./0062-each-tool-call-belongs-to-a-step-of-the-plan.md), whose grant gets a second version here, and [ADR-055](./0055-stop-switches-shared-limits-and-caller-watch.md) for the shared counters
- **References:** [ADR-008](./0008-risk-tiered-autonomy-subject-binding-and-opa.md), [ADR-038](./0038-mcp-dec2026-elicitation-durable-tasks-tool-hash-lock-and-fde-tools.md), [ADR-051](./0051-signed-identity-for-taxpayer-requests.md), [threat model](../security/threat-model.md)

---

## 1. Problem Statement

Since ADR-062 each tool call belongs to a step of a plan. Which tool serves which request stood in the code of the planner only, so the gateway could not check it:

- A call was good if the plan named it. The gateway did not know which request the plan served, or where an argument came from.
- 41 tools are registered, and the assistant uses 15 of them. The other 26 could be called too.
- The gateway counted the calls of a plan. Somebody who made a new plan for each call was never stopped: 200 of 200 personal reads passed.
- The two existing policies said "not rate-limited". In Rego that also holds when nobody says anything about the limits.
- CI compared the policies with a small reader of our own, and not with the real engine.

## 2. Options

Where the rule about skills stands:

- **A. In the code of the planner, as before.** The gateway would have to import the planner, and a reviewer of the policy would have to read code.
- **B. In a data file with its own policy, asked in the runtime and again at the gateway.** One file shows what each skill may do.

Who evaluates the policy while the service runs:

- **C. The engine `opa` as a process beside each service.** One more process that can fail, and one more hop for each call.
- **D. A Python twin, which CI compares with the real engine.** ADR-062 already works this way.

## 3. Decision

**Skills are data (option B, `ai/policies/capabilities.yaml`)**

- A skill names its intents, its tools, how often one step may call each tool, and the flows: which result of a tool may become an argument of another one. There is one flow today, from the search to the list of tax facts.
- Under `closed` stands every other registered tool. To open one, move it into a skill, with a decision record of its own.
- A service does not start with a file that breaks a rule: each intent has exactly one skill, each registered tool stands in exactly one place, a skill that changes something has one tool, and the file does not speak of tiers. Tiers stay in `risk-tiers.yaml` only. None of them changed.
- A key that stands twice is refused in both files, when a service starts and in CI. YAML keeps the last value, and a reviewer may see only the first.

**One more policy for each call (`ai/policies/capability.rego`, twin `skill_policy.py`)**

- It and `plan_step.rego` must both allow. The runtime asks before each planned call, and the gateway asks again.
- It lists what must hold, and refuses a call for which one point does not hold. So a missing or broken input is a refusal. The points are: one skill, a tool of that skill, calls left, a caller that the skill serves, a tier that is not higher than the one of the request, one origin for each argument, an origin that is allowed, and a class of data that the tool may see.
- A write takes values from the person and from fixed code only, and never from a tool, a file or a model. A confirmation does not replace this, because people confirm what they do not read.
- No skill serves staff. A member of staff who gives the reference of a taxpayer gets no record and no action. Staff need skills of their own, with a case and a purpose (`OQ-014`). The officer view asks three public tools, under the intent of a visitor.

**The grant says more (version 2, `step_grants.py`)**

- It also names the intent, and for each argument its name, origin and class of data. The code that builds a call has to state the origin with the value (`arguments.py`), so nothing is guessed later. A value that code fills in because the message names none, such as the next free morning, has the origin `code` and not `person`.
- The gateway takes the names of the arguments from the call itself, and compares them with the grant.
- A grant is good for one call, also for a read. The gateway tries a failed read once more itself, and the runtime then does not.
- The modes of ADR-062 stay: `observe` counts and logs in reference mode, and everywhere else the gateway refuses. A closed tool is refused in both modes. Where the tools run inside the runtime, as in the demo, the tool client of the runtime refuses it.

**Totals for a person (`personal_totals.py`)**

- The gateway counts personal reads and writes in the shared store, for the account and for the conversation: at most 40 reads and 5 writes in any ten minutes. Public questions are not counted.
- Only a call that both policies allow is counted. It also counts if the tool then fails. The store looks and counts in one step (`count_within`), so two calls at the same time cannot both be the last one, and a refused call counts nowhere. It also looks at the next piece of time, for a call that arrives late and for gateways whose clocks differ.
- A card that is pressed again counts once for the same person and conversation, because the action is done only once.
- A person over the total reads that there were too many requests in a short time, and that they can try again in about fifteen minutes. They are not sent to an officer, and public questions go on.
- 40 and 5 are starting values. The security team sets them with `SSRA_GATEWAY_PERSONAL_READS_IN_TEN_MINUTES` and `SSRA_GATEWAY_WRITES_IN_TEN_MINUTES` (`OQ-032`). The gateway does not start with 0: nobody gets further by waiting then, and a stop switch closes a tool (ADR-055).
- If the store does not answer, personal reads and writes are refused, as in ADR-055.
- `rate_limited` has to be given in `policy_gate.rego` and `plan_step.rego`. Without it, nothing passes.

**The gateway offers what the skills use**

- `tools/list` shows only open tools that the proven level of the caller may use.
- `tasks/*` and `elicitation/create` get a typed refusal (400), because no skill uses them. `server/discover` does not offer them. The servers still support them, for a skill that needs them later (ADR-038).

**The real engine runs in CI (option D, `tools/verify_opa_policy_parity.py`)**

- OPA 1.23.3 (released 2026-12-16, Apache-2.0) is installed by exact version and SHA-256. It is a tool of CI. No service runs it.
- It decides all cases of the three policies in one process: every complete input of the first two, and for the skill policy each request with each tool and each level. Each allowed input is also tried with every field missing and wrong. Some rules refuse nothing in our files, such as the one against a flow into a write, so the tool also compares both with files that would need them. In CI a missing engine is a failure. On another computer the tool says what it did not check.
- The same tool compares `min_auth_level`, `requires_step_up`, `requires_confirmation`, `requires_auth` and `human_only` of each tier with what both policies decide.

**The version of the policy** in a plan and in a confirmation covers every file that decides: the tiers, the skills, the three Rego files and the lock of the tools.

## 4. Consequences

- **Update the gateway and the runtime together.** A grant of version 1 is not genuine for a gateway with version 2.
- A new intent or a new tool needs a line in `capabilities.yaml`, or no service starts. That is on purpose.
- A card that was shown before the update has to be asked for again, because the version of the policy changed. A card is good for 5 minutes.
- A plan can still hold 16 calls, but one step may make only as many as its skill says.
- The comparison found one difference between our reader and the real engine: for `not input.x in {...}` without `x`, the engine drops the rule. The reader now does the same. Both refused such a call.

## 5. Confirmation

- `ai/policies/capability_test.rego`: the rules in the language of the policy. `test_opa_parity.py` changes each rule in a copy, and a test of this file must then fail.
- `services/agent-runtime/tests/test_skill_policy.py`: a file that breaks a rule, each refusal in the runtime and at the gateway, closed tools in every mode and inside the runtime, the origin of values that nobody named, staff, totals over two gateways with one store, what a refused call and a second press count, a silent store, `tools/list` for each level, and refused methods.
- `services/agent-runtime/tests/test_step_gate.py`: a grant that is used twice, and what a person over the total reads.
- `services/agent-runtime/tests/test_opa_parity.py`: a policy without a word about the limits, a changed copy of the tiers, and a changed skill policy are found.
- `evals/suites/test_skills_allow_what_people_ask.py`: no step that is planned for the questions of the open split `dev` is refused, and each open tool is needed by at least one question.
- `libs/ssra_security/tests/test_step_grants.py`: a grant without an intent or origins is not genuine.
- Alert `SsraToolCallWithoutPlan`, with its [runbook](../runbooks/README.md#a-tool-call-without-a-plan).
