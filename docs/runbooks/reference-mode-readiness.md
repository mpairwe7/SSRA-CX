# Reference Mode and Production Readiness

## Purpose

Keep process-local stores, synthetic fixtures, and incomplete providers from being mistaken for operational SSRA services.

## Runtime mode behavior

- `SSRA_RUNTIME_MODE` defaults to `production`. Missing or unrecognized values fail closed.
- The general and GPU local Compose profiles explicitly set `SSRA_RUNTIME_MODE=reference`. Reference responses include `X-SSRA-Runtime-Mode: reference`.
- The production/DR Compose overlay explicitly sets `SSRA_RUNTIME_MODE=production`.
- In production mode, Core API and agent-runtime requests, including `/healthz`, return RFC 9457 `503 UPSTREAM_UNAVAILABLE` until the durable-state and approved-provider work is complete.
- `services/api/tests/test_route_matrix.py` derives safe synthetic requests for every documented Core API operation. It verifies that every operation returns RFC 9457 `503` outside explicit reference mode and uses an independent, per-operation policy to check the `reference`-mode `200`, `403`, or `503` outcome. OpenAPI declarations are checked for alignment but do not provide the expected runtime result. This is source/reference evidence only.
- Identity verification, document scanning/analysis, appointment inventory, and analytics endpoints return 503 in every mode until their specific providers are approved and configured.
- The attachment inspection view reports analysis unavailable; it must not display scan/OCR results, guessed portal links or steps, identity verification, or statutory calculations without approved provenance.
- The staff console and Core API staff/admin/knowledge-release routes return 403 for staff data/actions until OQ-014 is closed. Caller-supplied IDs and passkey booleans do not authorize actions.

- In any mode other than `reference`, agentgateway answers `/mcp` with 503 until approved providers exist.
- `POST /v1/field-officer/assist` answers 403 even in reference mode, until OQ-014 is closed. It takes no authorization level from the caller.

## Start-up secrets

Outside reference mode, `agentgateway` and `agent-runtime` do not start without these. A symmetric secret needs at least 32 characters and must not be a published default. Give each one as a value or, better, as a file.

| Setting (add `_FILE` for the file form) | Used for |
|---|---|
| `SSRA_CONFIRM_HMAC_SECRET` | Signing confirmation tokens for actions |
| `SSRA_FLAG_HMAC_SECRET` | Signing feature-flag overrides; an unsigned or altered override is ignored |
| `SSRA_TOKEN_EXCHANGE_SECRET` | Signing exchanged tokens |
| `SSRA_CHANNEL_WEBHOOK_SECRET` | Checking channel webhooks; `channel-gateway` needs it as well |
| `SSRA_METRICS_TOKEN` | Reading `/metrics` |
| `SSRA_GATEWAY_INTERNAL_TOKEN` | Calls from the runtime to agentgateway |
| `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM` | Signing OIDC client assertions; an unencrypted PEM private key |
| `SSRA_OPENBAO_TRANSIT_KEY`, or `OPENBAO_ADDR` instead | Encrypting fields |

The production Compose overlay reads them from `/run/ssra-secrets/`, where the OpenBao agent writes them ([restore runbook](./dr-restore-drill.md)).

Tools in `tools/` import the synthetic apps. `task` sets `SSRA_RUNTIME_MODE=reference` for them. Set it yourself when you run one by hand.

## Limits a client can meet

| Answer | Cause | What to do |
|---|---|---|
| 413 | A message longer than 4,096 characters | Shorten it |
| 409 | The same idempotency key is still being processed | Wait, then send the same request again |
| 429 on sign-in | Too many password checks at the same time | Try again after the time in `Retry-After` |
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
- OQ-017: malware scanning, OCR provenance, and approved document guidance.

No production readiness claim should be made from a successful reference-mode test or a healthy local Compose container.
