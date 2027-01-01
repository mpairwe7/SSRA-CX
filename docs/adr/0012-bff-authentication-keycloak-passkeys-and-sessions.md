# ADR-012: BFF Authentication with Keycloak OIDC, WebAuthn Passkeys, and Server-Side Sessions

- **Status:** Proposed
- **Date:** 2026-10-16
- **Deciders:** Founding Principal Architect / Staff Engineer, SSRA SecOps
- **Reversal Cost:** Medium
- **Linked Open Questions:** `OQ-005`
- **References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 8.2, 9.4, 12.1, 12.3, Appendix A

---

## 1. Problem Statement

How do we authenticate both taxpayers (progressive OTP + TIN proofing) and SSRA staff (SSO + WebAuthn passkeys) across `apps/web` and `apps/console` while ensuring OAuth 2.1 access and refresh tokens never reach browser JavaScript?

## 2. Context

Storing JWTs in `localStorage` or JS-accessible cookies exposes taxpayers and staff to token theft if any client-side script vulnerability occurs. Both OWASP ASVS 5.0 (Level 2 for `apps/web`, Level 3 for `apps/console`) and Section 9.4 mandate the Backend-for-Frontend (BFF) pattern: server-side sessions in Valkey/PostgreSQL backed by `httpOnly`, `Secure`, `SameSite=Lax` cookies, with Keycloak serving as the central OAuth 2.1 / OIDC identity provider and WebAuthn passkey authority.

In September 2025, Auth.js joined Better Auth, leaving two viable standards-based options for the Next.js 16 BFF: `openid-client` (`6.8.8`) directly or `better-auth` (`1.7.7`) with its generic OIDC plugin.

## 3. Options Considered

1. **Client-Side OIDC SPA Flow (Tokens in Browser Memory/Storage):** Violates Section 9.4 (*"tokens never reach browser JavaScript"*) and complicates RFC 8693 token exchange. Rejected.
2. **Direct `openid-client` (`6.8.8`) in Next.js 16 Route Handlers + Valkey Server-Side Session Store (Selected as Core BFF Primitive, with `better-auth` `1.7.7` compatible wrapper):** Gives explicit, minimal-surface control over PKCE (`S256`), Keycloak WebAuthn ACR (`acr_values`), step-up authentication (`max_age=0` for `T3`), and Valkey session storage without hidden magic.

## 4. Decision

We adopt the **Next.js 16 BFF Session Pattern** using `openid-client@6.8.8` (with `better-auth@1.7.7` session conventions) backed by **Keycloak** and **Valkey**:

1. **Zero Tokens in Browser JS:**
   - The browser receives only an opaque, cryptographically signed session ID in a `__Host-ssra_session` cookie (`httpOnly`, `Secure`, `SameSite=Lax`, `Path=/`).
   - OAuth 2.1 access tokens, refresh tokens, and verified `subject_ref` claims live exclusively in Valkey (encrypted at rest and scoped with short TTLs: 15 min idle for `apps/console`, 30 min idle for authenticated `apps/web`).
2. **Staff Console (`apps/console`) — ASVS L3 & Passkeys:**
   - Enforces Keycloak OIDC login (version: [ADR-053](./0053-images-that-exist-and-a-realm-that-keycloak-accepts.md)) with mandatory WebAuthn Level 3 passkey authentication (`phr` / FIDO2 resident keys, `ES256`/`EdDSA`, `user_verified=True` `uv` flag, and monotonic `signCount` clone detection in `KeycloakOidcSecurityService.verify_webauthn_sign_count`), `acr.loa.map` step-up levels (`urn:ssra:acr:otp-t1` -> 1, `urn:ssra:acr:t3-step-up` -> 3, `urn:ssra:acr:passkey` -> 3), and RBAC role claims (`agent`, `supervisor`, `qa`, `legal_approver`, `secops`, `admin`, `auditor`, `ssra_staff`, `ssra_admin`, `ssra_auditor`).
   - Deploys via a `@sha256:`-pinned multi-stage Quarkus pre-built image (`infra/keycloak/Dockerfile`: `kc.sh build --db=postgres --transaction-xa-enabled=false --health-enabled=true --metrics-enabled=true --cache=ispn --features=passkeys,token-exchange-standard:v2,dpop` + pre-created `/opt/keycloak/data/tmp` + `start --optimized --import-realm` as non-root `USER 10001:10001`) with dedicated management health/metrics probes on port `9000` (`KC_HTTP_MANAGEMENT_PORT=9000`, `/health/ready`), `KC_HTTP_MAX_QUEUED_REQUESTS=256`, `KC_DB_POOL_MAX_SIZE=30`, `-Djava.net.preferIPv4Stack=true`, `KC_PROXY_HEADERS=xforwarded`, `CVE-2026-93999` disabled-audience-client rejection (`enabled_client_ids`), `CVE-2026-96446` / `#50135` single-use realm-bound PAR `request_uri` consumption (`consume_par_request_uri`), `#52691` / `CVE-2026-97846` token-exchange delegation validation (`validate_token_exchange_delegation`), OIDC Back-Channel Logout 1.0 (`validate_backchannel_logout_token`, `verifyOidcBackchannelLogoutJwt`, `POST /api/auth/backchannel-logout`, `backchannel.logout.revoke.offline.tokens=true` per `CVE-2026-107623`, `validateSignature=true` per `CVE-2026-18569`), and Standard Token Exchange V2 (`token.exchange.standard.enabled=true`, `implicitFlowEnabled=false` per `CVE-2026-7571`) + RFC 9449 DPoP (`oauth2.dpop.bound.access.tokens=true`, `verify_dpop_proof` checking `htm`, `htu`, `iat`, `ath`, `cnf_jkt`, and `jti`) across `ssra-web-bff`, `ssra-staff-console`, `ssra-api`, `ssra-agentgateway`, and all 11 `mcp-*` resource clients (`infra/keycloak/ssra-realm.json`).
3. **Taxpayer Web (`apps/web`) — Progressive Identity Proofing:**
   - Starts anonymous (`T0`).
   - Elevates to `T1`/`T2` via deterministic OTP + TIN verification (`identity_link` service + Keycloak custom authenticator), binding an opaque `subject_ref` to the BFF session.
   - Elevates to `T3` via fresh step-up OTP (`step_up_verified_at` required and within `MAX_STEP_UP_AGE_SECONDS = 300`). Single-use token `jti` values are tracked with a `300s` TTL and `MAX_CONSUMED_JTIS = 4096` capacity, purging only expired entries and failing closed (`429 RATE_LIMITED`) if saturated with unexpired tokens.
4. **CSRF & Bot Defence:**
   - Constant-time double-submit / `Origin` + custom header CSRF validation (`timingSafeTokenMatch`) on all state-changing BFF routes, plus self-hosted **ALTCHA** proof-of-work verification (`createAltchaChallenge`, `verifyAltchaSolution`, `consumeAltchaSolution`) with `CVE-2025-68113` (`GHSA-6gvq-jcmp-8959`) salt-delimiter binding, challenge expiration (`expiresAt`), and single-use replay rejection.

## 5. Consequences

- **Positive:** Eliminates XSS token exfiltration, enables instant server-side session revocation in Valkey, and cleanly feeds `agentgateway` RFC 8693 token exchange.
- **Negative / Trade-offs:** Every BFF request performs a sub-millisecond Valkey session lookup.

## 6. Reversal Cost & Migration Path

- **Reversal Cost:** Medium. Session handling is isolated inside `apps/web/src/lib/auth/`, `apps/console/src/oidc-keycloak.ts`, and `libs/ssra_security/src/ssra_security/keycloak.py`.

## 7. Update (2026-10-25): FAPI 2.0 / RFC 9207 OAuth Mix-Up Defense, `CWE-208` Constant-Time Callback Checks & Realm Export Validation

1. **Keycloak Realm Export Hardening (`infra/keycloak/ssra-realm.json` & `libs/ssra_security/src/ssra_security/keycloak.py`):**
   - `ssra-staff-console` and `ssra-web-bff` explicitly configure `redirectUris` (`/signin/callback` without wildcards or open redirects), `webOrigins`, `attributes["post.logout.redirect.uris"]`, `fullScopeAllowed: false` with explicit `scopeMappings` (`ssra_staff`, `ssra_admin`, `ssra_auditor`), and OIDC protocol mappers (`ssra-console-audience-mapper`, `ssra-realm-roles-mapper`, `ssra-office-code-mapper`, `ssra-web-audience-mapper`).
   - `validate_keycloak_realm_export` uses `_is_valid_bff_uri` (`urllib.parse.urlsplit`) to reject wildcards (`*`), RFC 3986 `@` userinfo credentials, fragments (`#`), query parameters (`?`), path traversal (`..`), and cleartext HTTP on non-loopback hosts, while enforcing `"exclude.session.state.from.auth.response": "true"` (RFC 9700 / FAPI 2.0) and validating every `##`-delimited URI in `post.logout.redirect.uris`.
2. **Sign-In (`/signin`), Sign-Up (`/signup`, OIDC `prompt=create`) & Callback (`/signin/callback`) Hardening (`apps/console/src/oidc-keycloak.ts` & `packages/ui/ops-console.js`):**
   - Enforces RFC 7636 PKCE `S256` character-set grammar (`code_challenge` `^[A-Za-z0-9_-]{43,128}$` and `code_verifier` `^[A-Za-z0-9._~-]{43,128}$`), printable ASCII `state`/`nonce` bounds (`32..256` chars), and open-redirect sanitization (`sanitizeReturnTo` blocking `//`, `http:`, `javascript:`, `\\`, and auth-loop routes).
   - Implements `timingSafeEqualStrings` (`GHSA-xpv3-w29h-x7cv` / `CWE-208` mitigation) for constant-time comparison of OAuth `state` and RFC 9207 `iss` (`Authorization Server Issuer Identification`) on `/signin/callback`, and scrubs single-use authorization codes from the browser URL bar via `window.history.replaceState({}, "", "/signin/callback")` immediately upon consumption.
3. **In-Process `/realms/ssra` OIDC + PKCE `S256` Sign-In & Registration on Unified Web Runtime (`apps/web/server.js`, `packages/ui/ops-console.js`, `infra/keycloak/ssra-realm.json`):**
   - Registers `https://landwind22-ssra-assist.hf.space` in `redirectUris`, `webOrigins`, and `post.logout.redirect.uris` for both `ssra-web-bff` and `ssra-staff-console` in `infra/keycloak/ssra-realm.json`.
   - `apps/web/server.js` implements the `/realms/ssra` OIDC 1.0 + PKCE `S256` endpoints (`/.well-known/openid-configuration`, `/protocol/openid-connect/{certs,auth,registrations,token,session-exchange,userinfo,logout}`) in-process, enforcing `CVE-2026-16089` PKCE `S256` challenge binding, `CVE-2026-1035` single-use authorization code consumption, `CWE-208` constant-time digest/challenge comparison, and persistent taxpayer account registration across both `/signup` and `/realms/ssra/protocol/openid-connect/auth?prompt=create&screen_hint=signup`.

## 8. Update (2026-12-18): RFC 10017 (BCP 212), RFC 9700, RFC 9207 & OWASP ASVS 5.0 Session/Logout Hardening

1. **Path-vs-Query Traversal Separation (`apps/web/server.js`):**
   - Scopes encoded path-separator and traversal rejection (`..`, `\\`, `%2e`, `%2f`, `%5c`) strictly to the raw pathname segment before `?` (with NUL-byte rejection across the entire target, including query values) so RFC 9207 `iss=https%3A%2F%2F...` and OAuth 2.1 `redirect_uri=https%3A%2F%2F...` query parameters succeed without HTTP `400 INVALID_REQUEST_TARGET` regressions while path traversal remains blocked.
2. **RFC 9700 §2 / RFC 6749 §4.1.3 / RFC 10017 Exact `redirect_uri` & `client_id` Binding (`apps/web/server.js`, `packages/ui/ops-console.js`):**
   - Enforces exact per-client absolute `redirect_uri` allowlisting (`${scheme}://${hostHeader}/signin/callback`, rejecting relative paths, queries, fragments, and third-party origins) and `client_id` allowlisting (`ssra-staff-console`, `ssra-web-bff`) on `GET`/`POST /auth` and `/registrations`.
   - Requires nonempty trimmed `client_id` and `redirect_uri` matching the issued authorization code on BOTH `POST /token` and `POST /session-exchange` (with `packages/ui/ops-console.js` propagating the original absolute `redirect_uri` through `sessionStorage` into the callback exchange form).
3. **OWASP ASVS 5.0 V3.3 (`__Host-`), V7.4.1 (Server-Side Revocation), V10.5.5 (`logout+jwt`) & V10.6.2 (Forced-Logout Protection):**
   - Sets `__Host-ssra_kc_session` and `__Host-ssra_kc_flow_state` (`Secure; HttpOnly; SameSite=Lax; Path=/`, no `Domain`) on requests classified as HTTPS (`x-forwarded-proto: https` or `IS_HF_SPACE_EMBED`), falling back to unprefixed cookies whenever a request is classified as non-HTTPS.
   - Adds `isTrustedSameOriginPost` enforcing W3C Fetch Metadata (`Sec-Fetch-Site`) + complete `Origin` (`scheme + host + port`) comparison against `${scheme}://${hostHeader}` on `POST /session-exchange` and `POST /logout` (permitting `Origin: null` solely when `Sec-Fetch-Site: same-origin` proves a same-origin HTML `<form method="POST">` under `Referrer-Policy: no-referrer`, while rejecting sandboxed/cross-site `Origin: null` per `CVE-2026-27978`; absent `Origin` skips the origin-header comparison while still requiring Fetch Metadata if present).
   - Enforces server-side token revocation (`KEYCLOAK_REVOKED_JTIS`) + `Clear-Site-Data: "cookies", "storage"` on `POST` and `GET` `/logout`, awaits server logout confirmation before updating signed-out UI on `/en`, and blocks cross-site `GET /logout` forced-logout DoS (`403 FORCED_LOGOUT_BLOCKED`) unless backed by a server-signed `id_token_hint` (verified signature, canonical issuer, registered client `aud`, and matching the active browser session's `sub` when a session cookie is present; ASVS 5.0 V10.6.2).
   - Enforces asymmetric `KEYCLOAK_LOGOUT_PUBLIC_KEY` (`EdDSA`, `ES256`, `PS256`, `RS256`, with `KEYCLOAK_LOGOUT_VERIFY_KEY` HMAC fallback only when unconfigured), `typ === "logout+jwt"`, strict `nowSec < exp` boundary parity, single-use `jti` replay protection (`CONSUMED_LOGOUT_JTIS`), and both `sid` and `sub` session invalidation on `POST /api/auth/backchannel-logout` across `apps/web/server.js` and `apps/console/server.js` (ASVS 5.0 V10.5.5).
4. **PWA Service Worker Auth & Console Boundary (`apps/web/public/sw.js`):**
   - Bumps `CACHE_NAME` to `ssra-assist-public-shell-v2026.12.1` and checks both raw and `decodeURIComponent`-decoded pathnames to bypass `/signin*`, `/signup*`, `/realms/*`, and all staff console paths (`/admin*`, `/agent*`, `/calls*`, `/analytics*`, `/queue*`, `/auditor*`, `/ops*`), preventing Service Worker interception of auth navigations and server-side `303` role-isolation redirects.
5. **Commissioner Audit Hardening — Zero Client Hashes, Live Ed25519 JWKS & Removal of Passwordless Passkey Bypass (`packages/ui/server-auth.js`, `packages/ui/ops-console.js`, `apps/web/server.js`, `apps/console/server.js`):**
   - Removes the unauthenticated `mode === "passkey"` one-click role shortcut from `/realms/ssra/protocol/openid-connect/auth` (`400` on POST) and truthfully emits `acr: "urn:ssra:acr:pwd-reference"` for password-authenticated sessions (NIST SP 800-63-4 AAL3 honesty).
   - Eliminates client-side `ACCOUNT_DIRECTORY` / `digestSha256` / `sha256Hex` from browser HTML (`packages/ui/ops-console.js`); routes native HTML `<form method="POST">` `/signin` and `/signup` submissions to server-side `scrypt` verification (`packages/ui/server-auth.js`) on both `apps/web/server.js` and `apps/console/server.js`, unifying server-side `__Host-ssra_kc_session` cookie issuance and role isolation across both direct and OIDC SSO flows.
   - Replaces ephemeral `HS256` signing + RFC 8037 test-vector `/certs` with a real runtime Ed25519 (`EdDSA`) keypair (or `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM`) and matching RFC 7638 thumbprint `kid` / JWK at `/realms/ssra/protocol/openid-connect/certs` so external OIDC verifiers cryptographically validate every minted `access_token` and `id_token`.
   - Adds an embedded-iframe top-level link notice (`#iframe-sso-notice`) on `/signin` and `/signup` when `window.top !== window.self`.
