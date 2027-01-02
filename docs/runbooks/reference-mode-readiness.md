# Reference Mode and Production Readiness

## Purpose

Keep process-local stores, synthetic fixtures, and incomplete providers from being mistaken for operational SSRA services.

## Runtime mode behavior

- `SSRA_RUNTIME_MODE` defaults to `production`. Missing or unrecognized values fail closed.
- The general and GPU local Compose profiles explicitly set `SSRA_RUNTIME_MODE=reference`. Reference responses include `X-SSRA-Runtime-Mode: reference`.
- The production/DR Compose overlay explicitly sets `SSRA_RUNTIME_MODE=production`.
- In production mode, Core API and agent-runtime requests, including `/healthz`, return RFC 9457 `503 UPSTREAM_UNAVAILABLE` until the durable-state and approved-provider work is complete.
- `services/api/tests/test_route_matrix.py` derives safe synthetic requests for every documented Core API operation. It verifies that every operation returns RFC 9457 `503` outside explicit reference mode and uses an independent, per-operation policy to check the `reference`-mode `200`, `403`, or `503` outcome. OpenAPI declarations are checked for alignment but do not provide the expected runtime result. This is source/reference evidence only.
- Identity verification, the older document routes under `/v1/identity-link/`, appointment inventory, and analytics endpoints return 503 in every mode until their specific providers are approved and configured.
- The attachment inspection view says that reading is unavailable, unless an operator has switched the [document reading](./document-reading.md) on. It then shows what was read, each doubt, and that SSRA has not verified the paper. It must never show guessed portal links or steps, an identity verification or a statutory calculation.
- The public R&D demo reads documents for evaluation, without a malware scan ([ADR-059](../adr/0059-documents-read-in-the-rd-demo-and-switches-for-staff.md)). Visitors can ask about a file in the chat ([ADR-061](../adr/0061-questions-about-attached-files.md)). An admin can switch attachments and reading off on its dashboard.
- The staff console and Core API staff/admin/knowledge-release routes return 403 for staff data/actions until OQ-014 is closed. Caller-supplied IDs and passkey booleans do not authorize actions.

- In any mode other than `reference`, agentgateway answers `/mcp` with 503 until approved providers exist.
- `POST /v1/field-officer/assist` answers 403 even in reference mode, until OQ-014 is closed. It takes no authorization level from the caller.

## Start-up secrets

Outside reference mode, `agentgateway` and `agent-runtime` do not start without these. A symmetric secret needs at least 32 characters and must not be a published default. Give each one as a value or, better, as a file.

| Setting (add `_FILE` for the file form) | Used for |
|---|---|
| `SSRA_CONFIRM_HMAC_SECRET` | Signing confirmation tokens for actions, and the proof of the words that may be read aloud |
| `SSRA_FLAG_HMAC_SECRET` | Signing feature-flag overrides; an unsigned or altered override is ignored |
| `SSRA_TOKEN_EXCHANGE_SECRET` | Signing the tokens for tools; only `agentgateway` needs it |
| `SSRA_CHANNEL_WEBHOOK_SECRET` | Checking channel webhooks; `channel-gateway` needs it as well |
| `SSRA_METRICS_TOKEN` | Reading `/metrics` |
| `SSRA_GATEWAY_INTERNAL_TOKEN` | Calls from the runtime to agentgateway |
| `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM` | Signing OIDC client assertions; an unencrypted PEM private key |
| `SSRA_OPENBAO_TRANSIT_KEY`, or `OPENBAO_ADDR` instead | Encrypting fields |

`SSRA_VALKEY_URL` and `SSRA_AUDIT_LOG_PATH` are needed too. They are no secrets, and the production Compose overlay sets both. `agent-runtime` also needs `SSRA_MCP_TRANSPORT=http`, an `SSRA_AGENTGATEWAY_URL` with `https://`, and `SSRA_GATEWAY_PKI_DIR`. The overlay sets these three as well.

The production Compose overlay reads them from `/run/ssra-secrets/`, where the OpenBao agent writes them ([restore runbook](./dr-restore-drill.md)).

Tools in `tools/` import the synthetic apps. `task` sets `SSRA_RUNTIME_MODE=reference` for them. Set it yourself when you run one by hand.

## Proof of identity

A request acts for a taxpayer only with a signed identity token ([ADR-051](../adr/0051-signed-identity-for-taxpayer-requests.md) lists its claims). Nobody issues one yet (OQ-005, OQ-014). When SSRA has chosen a provider:

1. Set `SSRA_IDENTITY_ISSUER` to the exact `iss` of its tokens.
2. Write its public keys as a JWKS file. In the production stack, the file is `identity-jwks.json` in the folders `agent-runtime` and `agentgateway` of `SSRA_PKI_DIR`, because both check the token. In another stack, name it in `SSRA_IDENTITY_JWKS_FILE`.
3. Create the containers of the gateway and the runtime again with the command that starts the production stack ([configuration](./configuration.md)). It has to name the settings file with `--env-file .env.production`. `docker compose restart` keeps the old settings. Neither service starts with only one of the two settings, or with a file that holds a private key.

To replace a key, write a new file and move it over the old one, in both folders. It counts from the next request on. A key that is no longer in the file stops working at once.

With these settings, reference mode asks for a token as well. Leave them out for the demo, the tests and the evaluations.

A refused request has the event `conversation.turn.refused` or `identity.access.refused` in the audit log. The gateway writes `identity.access.refused` with the stage `token_exchange` into its own log. `reason_code` says why:

| `reason_code` | Meaning |
|---|---|
| `NO_TOKEN` | The request names a taxpayer and has no token |
| `NO_VERIFIER` | The request has a token, and no key file is set |
| `SCHEME`, `MALFORMED`, `CLAIMS` | The header or the token has another form |
| `UNKNOWN_KEY`, `ALGORITHM`, `SIGNATURE` | No key of the file signed this token |
| `KEYS_UNAVAILABLE` | The key file is missing or damaged, holds a private key, or has no Ed25519 or P-256 key for signatures. Every token is refused until it is repaired |
| `ISSUER`, `AUDIENCE` | The token is from another provider or for another service |
| `EXPIRED`, `LIFETIME`, `ISSUED_LATER` | The token is too old, lives too long, or comes from a clock that is ahead |
| `THREAD` | The token is for another conversation |
| `CLAIM_MISMATCH`, `SUBJECT` | The request names another taxpayer or level than the token |
| `UNKNOWN_SERVICE` | At the gateway: the caller does not know `SSRA_GATEWAY_INTERNAL_TOKEN` |

## Certificates between the gateway and its callers

In production, `agentgateway` answers only over TLS 1.3 to a client with a certificate of the internal authority. The OpenBao agent writes `ca.crt`, `client.crt` and `client.key` into the folders `agentgateway`, `agent-runtime` and `prometheus` of `SSRA_PKI_DIR`, and renews them every day. Where documents are read, the document reader has such a folder too, and answers only the gateway ([ADR-058](../adr/0058-documents-read-on-our-own-computers.md)). A renewed certificate, or a new authority, counts after one or two new connections. If the new files do not fit together, the old certificate stays in use for tool calls until they do. A text model gets no request in that time, and answers show the cited passages.

If an authority was replaced because its key leaked, restart both services. Until then they also trust the old one.

To see whether the gateway answers, run its health check:

```bash
docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml \
  exec agentgateway python -m ssra_runtime.gateway_tls health; echo $?
```

`0` means that it answers. For any other number, look at the dates of the certificate in the folder `agentgateway`, and check that `ca.crt` is the same in all three folders.

## Keys in reference mode

Without a configured secret, the token-exchange key, the confirmation key and the webhook key are random for each process. The reference stacks need no secret for the first two, because the runtime calls the tool servers inside its own process.

When separate processes must verify each other's tokens, configure `SSRA_TOKEN_EXCHANGE_SECRET` and `SSRA_CONFIRM_HMAC_SECRET` (or the `_FILE` form) with the same value at both ends. To send signed webhooks from another process, configure `SSRA_CHANNEL_WEBHOOK_SECRET` at both ends. A signed message needs `X-Hub-Timestamp` (seconds since 1970, at most 5 minutes from now) and `X-Hub-Signature-256` over `<timestamp>.<body>`. `signed_webhook_headers` in `ssra_channel_gateway.main` makes both.

## Client addresses behind proxies

The web server limits requests for each client. `SSRA_TRUSTED_PROXY_HOPS` (0 to 10) tells it how to find the client address:

| Value | Client address |
|---|---|
| 1 to 10 | The entry that many places from the right of `X-Forwarded-For` |
| 0 | The socket address (no proxy) |
| Not set | The socket address. A request with `X-Forwarded-For` meets the total limits only, and all such visitors share one larger limit for sign-in |

The production stack always sets the number to 1, because its nginx sends one address. There, name the proxies in front of nginx instead ([how](./configuration.md#let-visitors-in)).

To find the number elsewhere:

1. Read in the configuration of the deployment which proxies stand in front of the web server.
2. Leave the variable unset and restart the web server at a time when nobody else uses it. Only the first forwarded request of a process is logged, so any other visitor can be the one that is counted.
3. Ask one question through the public address, without adding an `X-Forwarded-For` header of your own.
4. Read the log line `ssra-web: X-Forwarded-For has N entries and SSRA_TRUSTED_PROXY_HOPS is not set`. It is written once for each process and holds no address.
5. If N fits the proxies of step 1, set `SSRA_TRUSTED_PROXY_HOPS` to the number of trusted proxies, which is N when each of them adds one entry. Restart the web server.

No such line means that the request carried no `X-Forwarded-For` header.

On the Hugging Face R&D Space the number is 1, and both Space images set it. On 2026-12-31 its proxy added one entry on the right, the address of the visitor, also when the request brought entries of its own. If Hugging Face adds a proxy, all visitors share the limits of one, and many get the answer 429. Then count again (OQ-027). Because the image sets the number, a removed variable does not count as unset there: for step 2, set `SSRA_TRUSTED_PROXY_HOPS` to `unset` in the settings of the Space. Any text that is no number works. For step 5, set the new number there. Then change it in both Space targets of the `Dockerfile`, as the `space` value in `infra/config/settings.yaml`, and in `test_demo_image_and_audit_path.py`, and run `task gen`.

## Limits a client can meet

| Answer | Cause | What to do |
|---|---|---|
| 413 | A message longer than 4,096 characters | Shorten it |
| 409 | The same idempotency key is still being processed | Wait, then send the same request again |
| 429 on sign-in | Too many password checks at the same time | Try again after the time in `Retry-After` |
| 429 on a sign-in or sign-up form | Too many sign-in requests from one client (`SSRA_LIMIT_SIGN_IN_BURST`, `SSRA_LIMIT_SIGN_IN_PER_MINUTE`). A form gets a readable page; a program gets `BFF_RATE_LIMITED` as JSON | Try again after the time in `Retry-After` |
| 429 `BFF_RATE_LIMITED` on feedback | Feedback on answers shares the limit for deleting conversations (`SSRA_LIMIT_FORGET_BURST`, `SSRA_LIMIT_FORGET_PER_MINUTE`) | Try again after the time in `Retry-After` |
| 429 on a new voice call | All 512 places hold calls in which a caller has spoken or pressed a key at least once, and each had a turn in the last five minutes | Try again when a call has ended |
| 429 `BFF_RATE_LIMITED` | Too many requests from one client in a short time (`SSRA_LIMIT_*_BURST`, `SSRA_LIMIT_*_PER_MINUTE`) | Try again after the time in `Retry-After` |
| 429 `BFF_BUSY` | No free slot for a call to the runtime (`SSRA_LIMIT_CONCURRENT_CALLS`, `SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT`). Deletions and feedback have a total limit of 8 open calls of their own. A stream left before the runtime has answered keeps its place until the answer or the end of the wait | Try again after the time in `Retry-After` |
| 415 or 403 on a turn, stream, forget, feedback, voice or sign-in post | The post is not `application/json` (415, not for sign-in), or it is a cross-site browser request (403) | Send JSON from the same site |
| 503 on demo sign-in | Demo accounts exist only in reference mode | Use the approved identity provider (OQ-014) |

## Responding to 503 readiness failures

1. Check `SSRA_RUNTIME_MODE` without printing the environment or any credential values. Production must remain `production`.
2. Use the response `code` and the relevant OQ in `docs/open-questions.md` to identify the missing approval or implementation.
3. Keep the endpoint unavailable until the provider, persistence, authorization, and required verification are implemented and reviewed.
4. Do not change a production deployment to `reference` to restore service. Reference mode is for local fixtures and tests only.
5. Use the independently approved SSRA operational process for taxpayer or staff service while the application is unavailable.

## Current blockers

- OQ-005: identity, OTP, and SIM-swap providers plus durable identity binding.
- OQ-013 and OQ-014: analytics provenance and verified staff sessions.
- OQ-015: durable API state, RLS, checkpoint recovery, and transactional event delivery.
- OQ-016: authoritative appointment inventory and reservation provider.
- OQ-017: malware scanning, the reading of documents (built and off in production, ADR-058; on in the R&D demo, ADR-059), and approved document guidance. OQ-029 asks for real papers to measure with.

No production readiness claim should be made from a successful reference-mode test or a healthy local Compose container.
