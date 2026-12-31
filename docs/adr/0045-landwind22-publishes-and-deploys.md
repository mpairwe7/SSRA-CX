# ADR-045: `landwind22` Publishes and Deploys

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (added the publishing secrets to `landwind22/SSRA-CX` and asked for the deployment on 2026-12-31), SSRA Assist engineering
- **Reversal Cost:** Low. One repository name in the workflow, and one more signing identity for older images.
- **Linked Open Questions:** `OQ-018`
- **References:** [ADR-035](./0035-sunflower-gguf-rd-space-serving.md), [ADR-044](./0044-dependency-update-flow-and-branch-rules.md)

---

## 1. Problem Statement

Changes are tested on `landwind22/SSRA-CX` first, and `main` is then the same in both repositories. The images were still built, signed and deployed only from `mpairwe7/SSRA-CX`. A change could pass every check and be merged without reaching the public demo.

## 2. Options Considered

1. Publish from both repositories. Not chosen: each push to `main` would build twice, and two workflows could deploy to the Space at the same time.
2. Upload the source with `hf upload` and let the Space build it. Not chosen: nothing would scan or sign that image, and ADR-035 allows the model image only when CI has signed it.
3. **Publish only from `landwind22`.** Chosen.

## 3. Decision

- The jobs that build for publishing, sign, clean up and deploy run only in `landwind22/SSRA-CX`.
- The scan, the signature, the check of the signature before deployment, and the limit to `main` stay as they were.
- A new image must carry the identity of the `landwind22` workflow. A rollback image may also carry the identity of the `mpairwe7` workflow, because the images from before this change do.

## 4. Consequences

- Somebody who checks a signature by hand needs the new identity. The [pipeline runbook](../runbooks/devsecops-sast-dast-cicd-pipeline.md) has the command.
- `mpairwe7/SSRA-CX` can no longer deploy, even with its secrets. They can be removed there.
- An SSRA-approved registry and signing identity still have to replace this (OQ-018).

## 5. Confirmation

- `tools/verify_supply_chain_and_signatures.py` fails if a publishing job names another repository. `test_only_one_repository_may_publish` proves it.
- The first deployment from `landwind22` is confirmed by the workflow's own checks after the deployment.
