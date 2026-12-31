# ADR-048: Limits for Visitors and Verified Callers

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner, SSRA Assist engineering
- **Reversal Cost:** Low. The limits are kept in memory, and the numbers of the web server are settings.
- **Linked Open Questions:** `OQ-004`, `OQ-027`
- **References:** [ADR-033](./0033-sunbird-faster-whisper-primary-cpu-asr.md), [ADR-038](./0038-mcp-dec2026-elicitation-durable-tasks-tool-hash-lock-and-fde-tools.md), [Reference-mode runbook](../runbooks/reference-mode-readiness.md)

---

## 1. Problem Statement

The public demo takes chat and speech requests from people who are not signed in. Speech, model calls and open calls share a small amount of processor time, memory and cloud budget. One visitor must not use it all. Methods that act for a verified person must be served only to a caller with a verified token.

## 2. Options Considered

1. A second client identity in the runtime, sent by the web server. Not taken (owner's decision). The limit on voice requests per client in the web server is the protection.
2. Taking the client address from the left end of `X-Forwarded-For`. Not taken. The sender can write that end.
3. One shared key from the environment, made by `start.sh` or Compose for the reference stacks. Not taken. No two processes there share a key.

## 3. Decision

**Web server**

- Each client has a token bucket for each route group: turns, voice, sign-in and forget. Feedback on answers shares the bucket of forget.
- Turns and voice have at most 32 open calls to the runtime in total and 8 for each client. The total is below the runtime's 40 worker threads.
- Deletions and feedback have a total limit of 8 open calls of their own. Over it the answer is `429 BFF_BUSY`.
- A stream that its reader leaves before the runtime has answered keeps its place until the runtime answers or the wait ends.
- At most 10,000 buckets are kept. The one unused for longest is dropped.
- Over a limit the answer is `429` with `Retry-After`. The chat page shows it in `en`, `pga` and `ar`. A sign-in form gets a readable page, and a program gets JSON.
- `SSRA_TRUSTED_PROXY_HOPS` says who the client is. While it is unset, a forwarded request meets only the total limits, because its address cannot be trusted. Sign-in has no limit on open calls, so all such visitors share one sign-in bucket of five times the size. No address is logged.
- Turn, stream, forget, feedback and voice posts accept only JSON (`415`). They refuse a cross-site browser request (`403`) before it takes a token, and all sign-in routes refuse a request from another origin.

**Speech**

- The runtime keeps 512 calls. A full store drops the oldest call in which nobody has spoken. If there is none, it drops the call that has had no turn for the longest time, when that is more than 5 minutes. Otherwise it refuses the new call. A call without a caller turn ends 2 minutes after it was opened.
- The local server refuses a recording longer than 20 s, and what it refuses does not go on to a cloud service. When that server is busy or down, the runtime applies the limit itself. It measures a WAV by its samples.
- The speech server has a time limit of 18 s, or the caller's remaining time when that is shorter. It checks the limit before the model starts and after each segment. A segment that has begun is finished.
- A cloud speech request takes 5 units for each started 5 s of audio or each started 100 characters. The units are SSRA's own and state no price (`OQ-004`).
- The public voice status carries only engine availability and the health of the local engines.

**Verified callers and keys**

- `elicitation/create` and every `tasks/*` method need a verified token. The tool gateway and tool servers check the JSON-RPC envelope. A form has at most 64 fields and no `pattern`.
- In reference mode, a key that is not configured is random for each process. A token lives at most 60 s, needs an issue time, and is refused if that time is more than 120 s in the future.

**Entrances**

- Every published port of the three Compose files listens on `127.0.0.1`.
- The edge limits turns, stream and forget together. Only the `ssra` realm is public. Under `/v1/` it passes only `POST` and `OPTIONS /v1/analytics/feedback`, to the web server, and the two channel routes.

## 4. Consequences

- Several people behind one address share its limits. IPv6 clients are counted per `/64` network.
- Each web process counts for itself, and a restart starts the counts again.
- Set `SSRA_TRUSTED_PROXY_HOPS` only when the number of proxies is known. The [runbook](../runbooks/reference-mode-readiness.md#client-addresses-behind-proxies) says how to count them. For a Hugging Face Space it is 1, as measured on 2026-12-31 (`OQ-027`), and the Space images set it.
- The numbers of the web limits are changed with `SSRA_LIMIT_*`.
- Processes that must verify each other's tokens need the same configured secret.

## 5. Confirmation

- Web limits: `apps/web/tests/request-limits.test.mjs`, `apps/web/tests/bff-limits.test.mjs`
- Speech: `services/agent-runtime/tests/test_voice_limits.py`, `services/voice/tests/test_speech_limits.py`
- Tool gateway and tool servers: `libs/ssra_mcp/tests/test_mcp_protocol_dec2026.py`, `services/agent-runtime/tests/test_gateway_mcp.py`
- Keys, ports and the edge: `libs/ssra_security/tests/test_runtime_keys.py`, `libs/ssra_security/tests/test_compose_secrets.py`, `libs/ssra_security/tests/test_supply_chain_policy.py`
