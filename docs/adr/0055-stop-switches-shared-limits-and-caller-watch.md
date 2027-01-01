# ADR-055: Stop Switches, Shared Limits and a Watch on Callers

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Medium. The operator command, the keys in Valkey and the alerts depend on it.
- **Linked Open Questions:** `OQ-010`, `OQ-014`
- **References:** [ADR-048](./0048-limits-for-visitors-and-verified-callers.md), [ADR-051](./0051-signed-identity-for-taxpayer-requests.md), [runbook](../runbooks/README.md#2-emergency-kill-switches-model-tool-channel)

---

## 1. Problem Statement

Three controls existed in name only.

- **Stop:** the switches for tools, channels and models changed one Python object in one process. To stop something in a running stack, somebody had to restart it, and the conversations were lost.
- **Limits:** the cost of model calls was counted in each process alone and began at 0 after a restart. A missing price counted as 0, so the limit never stopped anything. The limits for the tokens and the time of a turn were written down, but no code read them.
- **Patience:** each message was judged alone. 30 questions for the data of other taxpayers were refused one by one, and nobody noticed the series.

## 2. Options Considered

1. A route in the Core API for the switches. Not chosen now: it needs a verified staff sign-in, which waits for SSRA (`OQ-014`).
2. Feature flags from a file. Not chosen: a file reaches one machine only, and it does not say who changed it.
3. **One record in Valkey, and a command for the operator.** Chosen. Valkey is there already, because production needs it for single use (ADR-051).
4. To block a patient caller completely. Not chosen: a person who was misunderstood would lose the public answers too.

## 3. Decision

### Stop switches

- One record holds every stop: a tool, a server (`ledger.*`), all writes, a channel, a model, or the service level from 1 to 5. Each stop says who set it, when and why.
- Every process reads it at most every 2 seconds. The runtime and the gateway both obey, so a stop also holds for a caller that reaches the gateway directly.
- If Valkey does not answer, the last known stops hold for 60 seconds. After that nobody knows what is stopped. Then only public answers without a model go on.
- Outside reference mode, a list of stops counts only after an operator has confirmed it with `confirm`. A store that is new or has lost its data has no confirmation. Earlier stops stay in force until then, and of two service levels the lower service counts.
- A stop that cannot be read still stops. One that cannot be written to the audit log stops too, and the log entry is tried again every 2 seconds.
- `task switches` is the only way to change them. It refuses a tool or a channel that does not exist. The names of the models are settings of a stack, so it cannot check them. It says so, and `'*'` stops every model.
- In production, Valkey lets only the account `operator` change a stop. The services can read it. The operator keeps the password of that account. OpenBao has only its hash, because the services hold a token that may read there.

### Limits

- Before a model call, the gateway adds the highest possible cost to the sum of the day, and refuses the call if a limit would be passed. The highest cost counts one token for each byte that the model reads, with the marks of its chat template. Afterwards the gateway corrects the sum to what the reply states. If the reply states nothing, the highest cost stays.
- There are two limits: the cost of all calls in a day (`SSRA_GATEWAY_DAILY_USD_CAP`, 150 USD), and the tokens of one conversation in a day (`SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION`, 100,000). The day is the one in Juba. All gateway processes share the sums.
- Outside reference mode, a missing price is an error. A model that costs nothing per token needs the price `0`. A price that is no number is an error everywhere.
- If Valkey does not answer, the gateway calls no model. Answers then quote the sources word for word.
- No tool call begins after the time of a turn (13 s) is over, and no second attempt of one. The runtime tells the gateway how many milliseconds are left (`X-SSRA-Time-Left-Ms`), so this holds behind the gateway too. The gateway counts from the arrival of the request, so the milliseconds on the way come on top. A time of day would count them, but only with clocks that agree.

### Watch on callers

- Each account and each conversation has a score. A blocked message adds 2 points, and a refused look-up adds 1, because a person mistypes a number now and then. At 10 points, personal data is closed for that caller. That is after 5 blocked messages, 10 refused look-ups or a mixture. An hour without any refusal clears the score. Public answers go on.
- One score for both kinds means that mixing them does not win time. Accounts and conversations are counted apart, so nobody can use up the score of an account by giving a conversation its name.
- If Valkey does not answer, a request for personal data fails like any other outage. The caller is not told about refusals that nobody counted.
- So slow attempts add up too, unless they are more than an hour apart.
- The counters hold a hash of the account, and no message text. The one that reaches a limit leaves the audit event `conversation.caller.limited`.
- Prometheus and Alertmanager start with the production stack, without a profile of their own.
- The alerts `SsraPromptInjectionSpike`, `SsraCallerLimited`, `SsraStopSwitchesUnknown` and `SsraStopSwitchActive` tell the operator.

## 4. Consequences

- Without Valkey, a stack outside reference mode gives public answers only. That is intended: a stop that nobody can read must not be lifted by an outage.
- After an installation, somebody has to run `confirm` once.
- A request for personal data asks Valkey a few times more. Each question takes less than a millisecond in the same network.
- Several people who share one account also share its limit.
- A person who attacks anonymously and begins a new conversation for each message is not limited, but sees no personal data either. The limits for each visitor (ADR-048) and the alert cover that case.
- In reference mode without `SSRA_VALKEY_URL`, as in the public demo, each process counts alone, and the command has nothing to write to. Pausing the Space stops the demo.
- The gateway has no approval by two people for a stop. The command records the name that somebody types, and the account for Valkey decides who may use it. Personal staff accounts wait for `OQ-014`.

## 5. Confirmation

- `libs/ssra_security/tests/test_stop_switches.py`, `test_operate_switches.py` and `test_shared_state.py`. The last one also runs against a real Valkey if `SSRA_TEST_VALKEY_URL` is set.
- `tools/drill_production_data.py` (ADR-054): in the production Valkey, a service cannot stop anything, and the operator cannot read what belongs to the services.
- `services/agent-runtime/tests/test_operator_stops.py`: what an operator stops, both services refuse.
- `services/agent-runtime/tests/test_spending.py`: two processes share one limit, and 64 calls at the same time cannot pass it.
- `services/agent-runtime/tests/test_patient_attacker.py`: an attacker who changes the wording, the conversation and the pace is noticed.
