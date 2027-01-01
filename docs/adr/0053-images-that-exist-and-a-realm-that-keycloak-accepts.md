# ADR-053: Images That Exist, and a Realm That Keycloak Accepts

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** Project owner, SSRA Assist engineering
- **Reversal Cost:** Low. No stack has run with the earlier images, so there is no data to move.
- **Linked Open Questions:** `OQ-005`, `OQ-014`
- **References:** [ADR-012](./0012-bff-authentication-keycloak-passkeys-and-sessions.md), [ADR-015](./0015-supply-chain-hardening-and-sovereign-gitops.md)

---

## 1. Problem Statement

The Compose files pinned PostgreSQL, Valkey, NATS and Keycloak by digest, but no registry had an image with these digests. The tag of Keycloak, 26.4.11, did not exist either. So the base stack and the production stack could not start. No check noticed it, because every check only looked at the form of a digest.

With images that exist, three more faults showed:

- PostgreSQL and Valkey stopped at once. They started as root without the privileges that root needs to hand the data to another user.
- Keycloak refused both realm files, because a scope mapping had fields that Keycloak does not know.
- Keycloak also refused the national identity provider. It should check signatures, but the file did not say where the keys are.

## 2. Options Considered

No other option is on record.

## 3. Decision

**Images**

| Image | Released | Before |
|---|---|---|
| `pgvector/pgvector:0.8.7-pg18` | 2026-11-12 | `pg18` |
| `valkey/valkey:8.1.13-alpine` | 2026-12-09 | `8.1-alpine` |
| `nats:2.14.11-alpine` | 2026-12-15 | `2.11-alpine` |
| `quay.io/keycloak/keycloak:26.8.4` | 2026-12-21 | `26.4.11` |

- Each one is older than seven days. The digests come from the registries (checked on 2027-01-01). The releases of Valkey and Keycloak contain security fixes.
- PostgreSQL starts as user 999:999 and Valkey as 999:1000, the users that their images bring. Both keep the rule that all privileges are dropped.
- `tools/verify_image_pins.py` asks the registries whether every pinned image exists. CI runs it, and `task images:check` runs it by hand. If a registry does not answer after three tries, the check fails.

**Realm**

- The national identity provider is switched off. Its addresses end in `.invalid`, a name that is reserved for this purpose. SSRA has to name the real provider (`OQ-005`, `OQ-014`).
- `validate_keycloak_realm_export` refuses a scope mapping with unknown fields, a provider without an address for its keys, and a provider that is switched on with a `.invalid` address.

## 4. Consequences

- CI needs the registries. When one of them is down, the check fails and has to run again.
- The check says that an image exists. It does not say that the image is good: the seven days, the release notes and the scanners stay.
- The sign-in page of the reference mode no longer names a version of Keycloak, because no Keycloak runs there.
- The four services of the base stack start. The production overlay with its certificates and secrets has not been started yet.

## 5. Confirmation

- `tools/verify_image_pins.py` in the job `trivy-security`.
- `libs/ssra_security/tests/test_image_pins.py`: how names lead to registries, when an image counts as missing, the users of the data services, and the realm files that Keycloak refuses.
- By hand on 2027-01-01 with Podman 5.4.2: PostgreSQL, Valkey, NATS and Keycloak of `infra/compose/docker-compose.yml` became healthy with their restrictions, and Keycloak imported both realm files with all clients, scopes and roles.
