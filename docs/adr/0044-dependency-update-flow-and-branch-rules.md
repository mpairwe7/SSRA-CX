# ADR-044: Dependency Update Flow and Branch Rules

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked on 2026-12-31 to close the open operations gaps), SSRA Assist engineering
- **Reversal Cost:** Low. One configuration file and two repository rules.
- **Linked Open Questions:** `OQ-012`
- **References:** [ADR-015](./0015-supply-chain-hardening-and-sovereign-gitops.md), [dependency exceptions](../runbooks/dependency-security-exceptions.md)

---

## 1. Problem Statement

1. Dependabot opened one pull request per folder. A new Python image alone made 17, and more than 60 were open.
2. An update of a CI action could not pass alone. The supply-chain check pins the same commit hashes, so both have to change together.
3. The CI actions ran on Node.js 20, which GitHub has deprecated. Its runners forced them onto Node.js 24.
4. Nothing stopped a force push to `main` or its deletion.

## 2. Options Considered

**Pull requests for base images**

1. Close them by hand each week. Not chosen: they return with the next version.
2. **Group by dependency name across the folders, and leave out new Python minors and Node majors.** Chosen.

**CI actions**

1. Stay on the old majors. Not chosen: they target a retired Node.js version.
2. **Move all five to the current major in one change.** Chosen.

No other option is on record.

## 3. Decision

- Dependabot groups base images by name and CI actions into one pull request.
- It does not propose a new Python minor (`3.15`) or a new Node major (`26`). `package.json` limits Node to 24. The move to either is a change of its own, with the images built and every wheel checked. Patches of 3.14 and 24 still arrive.
- Whoever updates a CI action also updates the hash in `tools/verify_supply_chain_and_signatures.py`, `infra/security/cicd-pipeline-model.yaml` and `libs/ssra_security/tests/test_supply_chain_policy.py`.
- `main` of both repositories refuses force pushes and deletion. `mpairwe7/SSRA-CX` also takes changes only through a pull request. The rule is named `protect-main`.

| Action | From | To | Released |
|---|---|---|---|
| `actions/checkout` | 4.2.2 | 7.0.1 | 2026-07-20 |
| `actions/setup-node` | 4.4.0 | 7.2.0 | 2026-12-02 |
| `actions/upload-artifact` | 4.6.2 | 7.0.2 | 2026-10-07 |
| `astral-sh/setup-uv` | 6.0.1 | 10.4.2 | 2026-12-03 |
| `pnpm/action-setup` | 4.1.0 | 6.1.1 | 2026-11-03 |

The release notes of each major version were read on 2026-12-31. The changes that matter here: they need a runner of version 2.327.1 or later, which GitHub's own runners have. `setup-node` can cache packages by itself, so the workflow sets `package-manager-cache: false`, because a shared cache can be poisoned. The cache of `setup-uv` was off already.

## 4. Consequences

- Nobody is reminded of Python 3.15 or Node 26. Check them when 3.14 or 24 nears its end of support.
- Service images in `infra/compose` (Keycloak, Prometheus, Tempo, NATS, Qdrant, vLLM, PostgreSQL, Redis) keep their versions for now. CI does not start the Compose stack, so an update needs `task up` on a computer with a container engine.
- `docker-publish.yml` uses the new `actions/checkout` too. That workflow runs only after a merge, so CI on a pull request does not prove it.

## 5. Confirmation

- `tools/verify_supply_chain_and_signatures.py` and `libs/ssra_security/tests/test_supply_chain_policy.py` fail when a workflow uses another hash.
- CI runs all five actions on every pull request.
- `gh api repos/<owner>/SSRA-CX/rules/branches/main` lists the active branch rules.
