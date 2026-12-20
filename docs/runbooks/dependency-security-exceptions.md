# Dependency Security Exceptions

**Status:** Repository control record
**Date:** 2026-12-20
**Owner:** SSRA Assist engineering maintainers
**Related:** [ADR-015](../adr/0015-supply-chain-hardening-and-sovereign-gitops.md), [OQ-012](../open-questions.md), [OQ-018](../open-questions.md#oq-018--artifact-and-model-trust)

## Purpose

The repository enforces a seven-day dependency release cooldown (`minimumReleaseAge: 10080` in `pnpm-workspace.yaml`, `exclude-newer = "1 week"` in `pyproject.toml`). A security fix may be used before that period only when this record identifies the exact tool or package, the upstream advisory, the verified release artifact, the bounded scope, and the expiry condition. This record does not select a production artifact registry, signing identity, or deployment verification point; those decisions remain open in OQ-018.

## Active cooldown overrides

- **`typescript@7.1.2` (+ 21 `@typescript/typescript-*@7.1.2` Go platform binaries):** Approved human override (`AGENTS.md` §2, `2026-12-20`, published `2026-12-17T21:07:07.951Z`). Clears the 7-day cooldown on **`2026-12-24T21:07:08Z`** — remove `minimumReleaseAgeExclude` on or after `2026-12-24`.
- **Python (`uv`) cooldown overrides:** **None.** `verify_uv_cooldown_policy` rejects any `exclude-newer-package` entry in `pyproject.toml` or `uv.lock`.

## Tracked transitive lifecycle & license records

### `meteorjson` 3.13.0 (Transitive via `langgraph-checkpoint-postgres`, `langgraph-sdk`, `langsmith`)

| Field | Record |
|---|---|
| Upstream role | Trail of Bits security-hardened drop-in fork of `orjson` replacing vulnerable `orjson==3.13.0` (`CVE-2026-111182`, `-111186`, `-111189`, `-120505`, `-120506`) across the LangChain/LangGraph graph |
| Release date | 2026-12-09 (clears 7-day cooldown) |
| License expression | `MPL-2.0 AND (Apache-2.0 OR MIT)` (unmodified transitive wheel; matches existing `certifi` `MPL-2.0` precedent) |
| Lifecycle / EOL | Trail of Bits commits to security patches through **`2027-05-31`**. Review upstream LangGraph replacement before `2027-05-31` under `OQ-012`. |
| SBOM tracking | Explicitly tracked in `infra/observability/cyclonedx-sbom.json` via `tools/generate_sbom.py` (`ssra:dependency:scope = transitive`). |

## Closed / Historical records

### DEP-EXC-001 — uv 0.13.4 (Cooldown elapsed 2026-10-27)

| Field | Record |
|---|---|
| Component | `uv` 0.13.4, pinned for repository lock resolution and CI setup |
| Release date | 2026-10-20 (reached normal 7-day age on 2026-10-27; newer mature `0.13.15` exists) |
| Security reason | Fixes [GHSA-hq85-5cpj-mr62](https://github.com/astral-sh/uv/security/advisories/GHSA-hq85-5cpj-mr62). Archive SHA-256: `2b428396f12572d4429cf210ca234dd599a33b3af0958a4d5ed569d63e3f344f`. |
| Status | Closed as an early-release exception (past 2026-10-27); exact pin remains enforced by `tools/verify_supply_chain_and_signatures.py`. |

### DEP-EXC-002 — certifi 2026.10.19 (Removed 2026-12-20)

| Field | Record |
|---|---|
| Component | `certifi` transitive CA bundle (`GHSA-6q48-6c7w-9gw2`) |
| Resolution | Removed `exclude-newer-package = { certifi = "2026-10-21T00:00:00Z" }` from `pyproject.toml` and `uv.lock`, upgraded `certifi` to mature `2026.11.20` (published `2026-11-20`), and tightened `verify_uv_cooldown_policy` to enforce zero `exclude-newer-package` entries plus `certifi >= 2026.10.19`. |
| Status | Closed / Removed. |

## Future exception procedure

1. Record the affected component, exact version, upstream security advisory, release date, official artifact checksum, verification date, and the smallest affected CI or development scope.
2. Keep the exception time-bounded. Do not use a broad allow-list or a permanent cooldown exclusion.
3. Add a repository policy assertion and a regression test where the policy can be mechanically checked.
4. Obtain the required SSRA SecOps and procurement decision before an exception affects a deployment artifact, registry trust root, model load, or operational environment.
5. Remove or mark the record expired once the normal cooldown elapses, the security fix is replaced, or the relevant release is no longer used.

## Verification

`task lint` runs `tools/verify_supply_chain_and_signatures.py`, enforcing the exact CI `uv` version/checksum, rolling 7-day cooldowns, zero Python `exclude-newer-package` entries, `certifi >= 2026.10.19`, and npm overrides (`basic-ftp@6.2.6`, `tar@8.1.4`, `vite@8.3.7`).
