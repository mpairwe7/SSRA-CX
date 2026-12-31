# ADR-051: Signed Identity for Taxpayer Requests

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** Project owner, SSRA Assist engineering
- **Reversal Cost:** Medium. The runtime takes the caller from one place, but an identity provider has to issue the claims that this record names.
- **Linked Open Questions:** `OQ-005`, `OQ-014`, `OQ-015`, `OQ-021`
- **References:** [ADR-012](./0012-bff-authentication-keycloak-passkeys-and-sessions.md), [ADR-047](./0047-truthful-replies-and-a-readable-audit-log.md), [ADR-048](./0048-limits-for-visitors-and-verified-callers.md), [Reference-mode runbook](../runbooks/reference-mode-readiness.md#proof-of-identity)

---

## 1. Problem Statement

The runtime took the level of a caller and the taxpayer from the request itself. That is enough for synthetic data. Before production can open, a request that names a taxpayer needs a proof that the runtime can check by itself. SSRA has not chosen an identity provider yet (`OQ-005`), so the runtime needs a check that works with any provider that signs tokens.

The runtime also signed the tokens that open a tool, and ran the tools inside its own process. It reads what visitors write and what a model answers. A process like that should not hold a key with which it can name any taxpayer.

## 2. Options Considered

No other option is on record.

## 3. Decision

**The proof**

- A request acts for a taxpayer only with an identity token in `Authorization: Bearer`. The token is a JWT, signed with ES256 or EdDSA.
- It has these claims, and the runtime refuses it when one is missing or wrong:

| Claim | Content |
|---|---|
| `iss` | The provider, exactly as in `SSRA_IDENTITY_ISSUER` |
| `aud` | `ssra-agent-runtime` alone, not a list |
| `sub` | The opaque reference of the taxpayer |
| `acr` | `T1_TIN_BOUND` or `T3_STEP_UP` |
| `auth_time` | When the taxpayer signed in |
| `thread_id` | The one conversation for which the token counts |
| `iat`, `exp` | At most 5 minutes apart |
| `jti` | An id of the token |

- The public keys come from a file (`SSRA_IDENTITY_JWKS_FILE`). The `kid` of the token selects the key, and the key decides the algorithm. A key or an address inside the token is not used. The file may also list keys for other uses, which a provider often does, but no private key. A changed file counts from the next request on. While the file cannot be used, every token is refused.
- A token can be used more than once until it expires, because one conversation has several requests.

**The request**

- With a token, the taxpayer and the level come from the token. A body or a header that says something else is refused.
- Without a token, a request that claims nothing is anonymous, and a request that claims a taxpayer gets 401. A token that does not hold gets 401 too. It never turns into an anonymous question.
- The memory routes and the record of a conversation follow the same rule. The memory belongs to the taxpayer and not to one conversation, so a token of any conversation of that taxpayer opens it.
- The voice route and the route that deletes conversations never act for a taxpayer. They do not read these headers.
- The answer says "Sign in again to continue." and never which check failed. The audit event and the log have a code.
- Reference mode trusts the request as before, but only while no key file is set and `SSRA_ENV` names no other environment than development.
- No service issues such a token. Who does is `OQ-005` and `OQ-014`. The tests have a synthetic issuer that no service can import.

**The tools**

- Outside reference mode, only the gateway signs tokens for tools. The runtime does not start with tools in its own process, and it does not get the signing secret.
- For each tool call, the runtime shows the gateway two proofs: the internal token, which says that the runtime calls, and the identity token of the taxpayer in `X-SSRA-Identity-Token`. The gateway checks the identity token again with its own copy of the public keys. Then it signs a token for this one tool (RFC 8693). The token names the taxpayer in `sub` and the runtime in `act`.
- The gateway refuses a call that states a level or a taxpayer in a header. Without an identity token the call is anonymous.
- A call without the internal token gets 401, also for a public tool and also when the gateway itself has no internal token set.
- In production, the gateway answers only over TLS 1.3 and only to a client with a certificate of the internal authority. The runtime, Prometheus and the health check have one. The certificates last 24 hours. The runtime uses a replaced certificate for its next new connection. The gateway notices it at a new connection and shows it from the one after. A replaced authority is taken over in the same way, without a restart.
- The gateway still runs the tool servers itself. Which gateway product SSRA uses is `OQ-021`.
- Reference mode without a key file still runs the tools inside the runtime.

**Step-up**

- The time of a step-up is `auth_time` of the identity token. A `T3` tool refuses a call without it, one that is older than 300 s, and one that lies more than 120 s in the future, which is the difference between clocks that all these checks allow. Before, the token for the tool said "now".

**Single use**

- Production does not start without `SSRA_VALKEY_URL`. Without that store, each process would accept a confirmation once.

## 4. Consequences

- Production still answers 503 until SSRA approves the start (`OQ-015`). This record makes that step safe. It does not take it.
- Without `SSRA_IDENTITY_ISSUER`, production serves anonymous questions only.
- The identity provider has to put `thread_id` into the token. A provider that cannot do that needs a small service in front of it that exchanges its token.
- A token stays valid for up to 5 minutes after a sign-out.
- The public keys lie in two folders, one for the runtime and one for the gateway. Both need the new file when a key changes.
- The runtime and the gateway check different settings before they start. Only the gateway needs `SSRA_TOKEN_EXCHANGE_SECRET`.
- An address of the gateway that starts with `http://` stops the start of the runtime in production.
- An authority that was replaced is trusted next to the new one until the gateway and the runtime restart.
- A caller of the runtime's Python interface must pass `step_up_verified_at` for a `T3` action.

## 5. Confirmation

- `libs/ssra_security/tests/test_identity_token.py`: each claim, time, key and algorithm, and a key file that changes.
- `services/agent-runtime/tests/test_caller_identity.py`: each route, the audit codes, and the age of a step-up.
- `services/agent-runtime/tests/test_tools_through_the_gateway.py`: the runtime cannot sign a tool token or name a taxpayer, and each wrong proof has its audit code.
- `services/agent-runtime/tests/test_gateway_tls.py`: real connections with the right certificate, none, one of another authority, an older TLS version, a replaced one and a replaced authority.
- `libs/ssra_security/tests/test_compose_secrets.py`: the production stack gives each service what its start-up check demands, and the signing secret to the gateway only.
- `libs/ssra_security/tests/test_demo_image_and_audit_path.py`: no production start without the shared store.
