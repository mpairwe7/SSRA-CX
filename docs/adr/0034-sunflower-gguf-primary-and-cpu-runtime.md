# ADR-034: Sunflower Q4_K_M GGUF Primary Model & Lean CPU Runtime

- **Status:** Accepted as the repository model baseline; R&D Space details amended by [ADR-035](./0035-sunflower-gguf-rd-space-serving.md); not production authorization
- **Amended by:** [ADR-047](./0047-truthful-replies-and-a-readable-audit-log.md) (2026-12-31): the R&D Space sets `SSRA_LLM_COMPOSE_MODE=off`, so the model does not word its answers.
- **Date:** 2026-12-15
- **Deciders:** SSRA Assist engineering maintainers
- **Reversal Cost:** Medium
- **Supersedes:** The default-model selection in [ADR-031](./0031-sunflower-bnb-4bit-default-ttt-and-container-modernization.md); the governed route and CPU-only image work in [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md) remain in force.
- **Related:** [ADR-015](./0015-supply-chain-hardening-and-sovereign-gitops.md), [ADR-031](./0031-sunflower-bnb-4bit-default-ttt-and-container-modernization.md), [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md), `OQ-018`, `OQ-020`

## Context and Problem Statement

The existing CPU TTT path uses Transformers, Torch, bitsandbytes, and multimodal processor dependencies. The project owner supplied `Sunflower-Qwen3.5-9B-Q4_K_M.gguf` and requested it as the primary text model. The file is 5.3 GB, larger than the existing Hugging Face Space's 1 GB repository storage cap. It was uploaded at the owner's direction to the public model repository `landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m`, commit `d35ef9911900abbdd8890598148cc4bc8638ddc8`.

The supplied file's local SHA-256 is `ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`. The project owner attests that they converted the upstream `Sunbird/Sunflower-Qwen3.5-9B` model in Google Colab to Q4_K_M for CPU inference. Its [upstream model card](https://huggingface.co/Sunbird/Sunflower-Qwen3.5-9B) declares Apache-2.0. The exact source revision and Colab notebook/tool version were not retained, so independent artifact provenance remains open under `OQ-018`. `OQ-020` is closed for license and redistribution based on the owner's attestation and upstream model-card license declaration.

## Options Considered

| Option | Benefits | Costs and risks | Decision |
| --- | --- | --- | --- |
| Keep the bnb-4bit model on Transformers | Existing path and prompt wiring | Retains Torch, Transformers, bitsandbytes, and processor dependency surface in CPU images | Rejected as the repository's new primary reference artifact |
| Serve the supplied Q4_K_M GGUF using llama.cpp | Native CPU runtime; the text model image no longer needs Torch/CUDA/Transformers/bitsandbytes/vision dependencies; file can be pinned by immutable Hub commit and SHA-256 | Exact source revision and conversion recipe are not reproducible; no evaluation evidence exists for this exact file; production use remains blocked by OQ-018 | **Selected as the default TTT model and for bounded R&D use** |
| Load the model from Hugging Face at runtime | Smaller initial image | Requires model-service egress, runtime credentials/network behavior, and mutable download handling | Rejected; image targets embed or require a separately supplied local file |

## Decision Outcome

1. **Primary route identity.** `llm_primary` and `llm_fast_router` point to the uploaded GGUF repository commit and record the file name, `Q4_K_M`, SHA-256, CPU device, and stable served alias `ssra-sovereign/sunflower-qwen3.5-9b`. All LLM calls continue through agentgateway; the server exposes no tools and is not a new egress path.
2. **Native CPU serving.** Use llama.cpp b12464 from the upstream CPU release. Its source commit is `d3c3e242c16b8cbf51400fad410cd69b22d64f35`, with upstream attestation created 2026-11-17. Pin the server image manifest to `sha256:5b43086e3ba7ea5794d72904654f6cd41224a9b1c6ac0398f4940ee380d30f23` and verify the release archive against its upstream SLSA SHA-256. The version is older than the seven-day dependency cooldown as of this ADR date.
3. **Slim CPU model image.** Multi-stage builds retain only `llama-server`, its CPU shared libraries, and the OpenMP runtime. The model server no longer installs Python model wheels, Torch, CUDA/cuDNN/NCCL, Triton, Transformers, bitsandbytes, torchvision, or Pillow. The Space's unrelated ASR and application dependencies remain separate.
4. **Artifact delivery.** BuildKit fetches the model from the immutable Hub commit with `ADD --checksum`. The dedicated `space-rd` target embeds it and retains the Apache-2.0 license text in the image; the production `default` target excludes both the GGUF and llama.cpp runtime and sets `SSRA_SUNFLOWER_ENABLED=0`.
5. **R&D Space.** The public Space deploys only the separately signed `ssra-cx-rd` digest. It runs `SSRA_RUNTIME_MODE=reference`, enables the model behind agentgateway, sets `SSRA_LLM_COMPOSE_MODE=rephrase`, exports no model-bearing registry cache, and identifies itself as an R&D reference demo. Do not enter real taxpayer or confidential data.
6. **Production gate.** The production Compose profile and standard `ssra-cx` image do not start or contain `sunflower-llm`. Do not promote the R&D image or enable this model in production until SSRA resolves `OQ-018` and the exact artifact passes the model evaluation slice.
7. **Integrity and evaluation.** CycloneDX ML-BOM records Apache-2.0 and the model SHA-256. The digest does not attest source provenance or signing identity. The exact GGUF has not passed the project's evaluation slice, so quality, latency, and locale behavior remain unverified; do not represent existing parent-model claims as validation of this file.

## Security and Threat-Model Delta

- Removing the Python/Transformers model stack reduces the CPU inference image's package and native-library surface. A native GGUF parser and llama.cpp HTTP server become part of the trusted computing base.
- The model file is verified at image build by immutable commit and SHA-256 and at local-volume use only when the operator separately verifies it. Runtime model network access is not required for embedded images. The runtime remains non-root, read-only, resource-limited, and reachable only behind the governed gateway.
- SHA-256 detects byte changes but does not establish a trusted publisher, complete source chain, or signing identity. A malicious but correctly pinned GGUF and parser vulnerabilities remain relevant risks. OQ-020's Apache-2.0 basis comes from the project owner's conversion attestation and the upstream model card. Production remains gated under `OQ-018`; the default production image excludes the model server and artifact.
- No taxpayer data, credentials, or secret values are added to the model repository or image.

## Consequences

- Local reference profiles and the public R&D Space use the new artifact as the primary TTT model and do not carry a CUDA/Torch/Transformers dependency stack in the TTT image.
- The production Space/default target and production Compose profile remain weightless and do not start the model while OQ-018 and exact-file evaluation remain open.
- The previous bnb decision remains historical in ADR-031. OQ-020 was separately closed for this GGUF on 2026-12-15 based on owner attestation and the upstream Apache-2.0 model card.
- Production enablement still requires an SSRA-approved registry, signing/trust roots, verification point, complete artifact provenance, exact-file evaluation, and the relevant production gate approval.

## Amendment 2026-12-15 — Publisher Gate and Artifact Revocation

PR 217 removed the prior public embedded publisher target. Cleanup run `49594316195` removed the exact leaked image tags, associated cosign signature reference, and `buildcache-embedded` tag after matching their recorded digests, then verified the three manifests no longer resolve. OQ-020 is now closed for this artifact by the owner attestation recorded in the [OQ-020 record](../open-questions.md#oq-020--default-text-model-licence--redistribution-closed-2026-12-15). The separate R&D deployment exception and its production boundary are specified in [ADR-035](./0035-sunflower-gguf-rd-space-serving.md).
