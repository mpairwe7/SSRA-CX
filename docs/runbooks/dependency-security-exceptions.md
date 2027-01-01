# Dependency Security Exceptions

**Status:** Repository control record
**Date:** 2027-01-01
**Owner:** SSRA Assist engineering maintainers
**Related:** [ADR-015](../adr/0015-supply-chain-hardening-and-sovereign-gitops.md), [OQ-012](../open-questions.md), [OQ-018](../open-questions.md#oq-018--artifact-and-model-trust)

## Purpose

The repository enforces a seven-day dependency release cooldown (`minimumReleaseAge: 10080` in `pnpm-workspace.yaml`, `exclude-newer = "1 week"` in `pyproject.toml`). A security fix may be used before that period only when this record identifies the exact tool or package, the upstream advisory, the verified release artifact, the bounded scope, and the expiry condition. This record does not select a production artifact registry, signing identity, or deployment verification point; those decisions remain open in OQ-018.

## Active cooldown overrides

- **npm (`pnpm`) cooldown overrides:** **None.** The `typescript@7.1.2` override ended on 2026-12-24 and was removed on 2026-12-31 (DEP-EXC-003). The verifier rejects any `minimumReleaseAgeExclude`.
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

### `tar` 8.1.12 (transitive, development only, via `@go-task/cli`)

| Field | Record |
|---|---|
| Fixed on 2026-12-31 | `GHSA-qxp6-2fh7-hvwj` (high), `GHSA-4fq2-59rh-c7cw` (moderate), `GHSA-2h56-6pjq-xv8m` (low). `8.1.4` was affected, so `pnpm audit` had started to fail on `main`. |
| Remaining | `GHSA-q375-c72j-q2hj` (low, Windows drive roots only). It needs `tar >= 8.2.1`, which reaches the 7-day age on 2027-01-01. |
| Action | Raise the `tar` override in `pnpm-workspace.yaml` on or after 2027-01-01. |

### `pillow` 13.0.0 (document reader, [ADR-058](../adr/0058-documents-read-on-our-own-computers.md))

| Field | Record |
|---|---|
| Open notice | `GHSA-rr9w-vmjp-9cg9` / `CVE-2026-137940`: a division in `ImageMath` can stop the program. No fixed version existed on 2027-01-01. |
| Why it does not reach us | The reader never uses `ImageMath`, and a test keeps it so (`services/document-reader/tests/test_pages.py`). Pillow runs in a child process with limits, and a crash there ends one reading only. |
| Action | Raise the pin when a fixed version is out. Dependabot watches `services/document-reader`. |

## Closed / Historical records

### DEP-EXC-001 — uv 0.13.4 (Cooldown elapsed 2026-10-27)

| Field | Record |
|---|---|
| Component | `uv` 0.13.4, pinned for repository lock resolution and CI setup |
| Release date | 2026-10-20 (reached normal 7-day age on 2026-10-27; newer mature `0.13.15` exists) |
| Security reason | Fixes [GHSA-hq85-5cpj-mr62](https://github.com/astral-sh/uv/security/advisories/GHSA-hq85-5cpj-mr62). Archive SHA-256: `2b428396f12572d4429cf210ca234dd599a33b3af0958a4d5ed569d63e3f344f`. |
| Status | Closed as an early-release exception (past 2026-10-27); the pin moved to `0.13.7` on 2026-12-31 and stays enforced by `tools/verify_supply_chain_and_signatures.py`. |

### DEP-EXC-002 — certifi 2026.10.19 (Removed 2026-12-20)

| Field | Record |
|---|---|
| Component | `certifi` transitive CA bundle (`GHSA-6q48-6c7w-9gw2`) |
| Resolution | Removed `exclude-newer-package = { certifi = "2026-10-21T00:00:00Z" }` from `pyproject.toml` and `uv.lock`, upgraded `certifi` to mature `2026.11.20` (published `2026-11-20`), and tightened `verify_uv_cooldown_policy` to enforce zero `exclude-newer-package` entries plus `certifi >= 2026.10.19`. |
| Status | Closed / Removed. |

### DEP-EXC-003 — typescript 7.1.2 (Removed 2026-12-31)

| Field | Record |
|---|---|
| Component | `typescript@7.1.2` and its 21 platform packages, published 2026-12-17 and used early under a human override (`AGENTS.md` §2, 2026-12-20) |
| Resolution | The 7-day age was reached on 2026-12-24. All `minimumReleaseAgeExclude` entries were removed. |
| Status | Closed / Removed. |

## Future exception procedure

1. Record the affected component, exact version, upstream security advisory, release date, official artifact checksum, verification date, and the smallest affected CI or development scope.
2. Keep the exception time-bounded. Do not use a broad allow-list or a permanent cooldown exclusion.
3. Add a repository policy assertion and a regression test where the policy can be mechanically checked.
4. Obtain the required SSRA SecOps and procurement decision before an exception affects a deployment artifact, registry trust root, model load, or operational environment.
5. Remove or mark the record expired once the normal cooldown elapses, the security fix is replaced, or the relevant release is no longer used.

## Verification

`task lint` runs `tools/verify_supply_chain_and_signatures.py`, enforcing the exact CI `uv` version/checksum, rolling 7-day cooldowns, zero Python `exclude-newer-package` entries, `certifi >= 2026.10.19`, and npm overrides (`basic-ftp@6.2.6`, `tar@8.1.12`, `vite@8.3.7`).
