# ADR-035: Sunflower GGUF in the Public R&D Reference Space

- **Status:** Accepted for R&D demo use only; not production authorization
- **Amended by:** [ADR-047](./0047-truthful-replies-and-a-readable-audit-log.md) (2026-12-31): the R&D Space sets `SSRA_LLM_COMPOSE_MODE=off`, so the model does not word its answers.
- **Date:** 2026-12-15
- **Deciders:** Project owner and SSRA Assist engineering maintainers
- **Reversal Cost:** Medium
- **Related:** [ADR-019](./0019-fail-closed-reference-runtime-mode.md), [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md), [ADR-034](./0034-sunflower-gguf-primary-and-cpu-runtime.md), `OQ-018`, `OQ-020`

## Context

The project owner requested the SHA-pinned `Sunflower-Qwen3.5-9B-Q4_K_M.gguf` as the default text-to-text (TTT) model and stated that they personally converted the upstream `Sunbird/Sunflower-Qwen3.5-9B` checkpoint in Google Colab to support CPU inference. The [upstream model card](https://huggingface.co/Sunbird/Sunflower-Qwen3.5-9B) declares Apache-2.0. The exact source revision, Colab notebook, and quantizer version were not retained; OQ-018 remains open for independent artifact provenance, signing, trust roots, and production verification.

The public Hugging Face Space is identified in the repository as an R&D reference demo. It is not an SSRA service, does not have durable conversation state, and is not hosted in an approved in-country production environment. The user explicitly directed that the GGUF be enabled for this R&D stage and replaced before production if needed. The exact file has not passed its model-specific quality, locale, or latency evaluation.

## Decision

1. **Default R&D TTT route.** Keep `llm_primary` and `llm_fast_router` pinned to the GGUF repository revision and SHA-256 in `ai/routing/model-routing.yaml`. The R&D Space runs CPU llama.cpp b12464 and reaches it only through the governed agentgateway route. The model has no tools.
2. **Bounded R&D target.** Build the public Space from the dedicated `space-rd` target and publish it as `ssra-cx-rd`. This target explicitly sets `SSRA_RUNTIME_MODE=reference`, `SSRA_DEPLOYMENT_STAGE=r-and-d`, `SSRA_SUNFLOWER_ENABLED=1`, and `SSRA_LLM_COMPOSE_MODE=rephrase`. The model remains behind the existing grounding, numeric-provenance, PII, neutrality, and lexical-support checks; rejected or late output falls back to extractive text.
3. **Public disclosure.** The Space title, description, README, and app page identify it as an R&D reference demo. They tell users not to enter real taxpayer or confidential data and state that the Space is not an official SSRA service. The demo uses process-local state and must not be used for taxpayer transactions.
4. **License record.** OQ-020 is closed on the project owner's conversion attestation and the upstream model card's Apache-2.0 declaration. The model-specific license text is copied into the R&D image and the ML-BOM records Apache-2.0. The missing source revision and conversion recipe remain an OQ-018 provenance gap.
5. **Build and deploy integrity.** CI publishes the standard weightless images, the separate `ssra-cx-rd` model image, and a prebuilt `ssra-cx-rd-weightless` rollback image. It signs each image digest independently, so an R&D build or signing failure does not block the weightless rollback image. The model-bearing registry cache is not exported, and the Space deploys the exact signed digest.
6. **Production boundary.** The standard `ssra-cx` image and production Compose profile stay weightless. Do not promote `ssra-cx-rd`, its `reference` runtime, or the current GGUF into production until SSRA resolves OQ-018 and the exact artifact passes its evaluation slice. Production may select a different model.

## Security and Threat-Model Delta

- The public demo now loads the model, so the model parser and outputs are active in a public R&D service. The image is pinned to the artifact SHA-256 and signed by CI; the model-bearing build cache is disabled.
- The Space uses reference-mode process-local state and displays a no-real-data disclosure. This does not prevent users from typing sensitive data; the demo remains unsuitable for real taxpayer or confidential information.
- The governed LLM route, no-tools contract, grounding checks, numeric provenance validator, PII and neutrality guards, and extractive fallback remain in force. Model-specific answer quality and latency are unmeasured.
- OQ-018 remains open for production registry approval, artifact trust roots, source/conversion provenance, model signing and verification, and pre-load enforcement.

## Consequences

- The public R&D Space now uses the Q4_K_M GGUF as its primary TTT model on CPU.
- R&D responses are experimental and may be slower or lower quality than the parent checkpoint. The user interface and Space README identify this environment as a demo.
- Production deployments retain the prior weightless behavior. A release to production requires a separate approved artifact and readiness decision; this ADR does not advance a production phase gate.
- A manual `space_image=weightless` dispatch takes an existing `sha256:` digest from a successful main-branch build of `ssra-cx-rd-weightless`, verifies its main-branch CI signature, and deploys it without building or signing a new image. The image keeps reference mode and the R&D disclosure while disabling Sunflower inference; it retains the CPU speech model and ASR service.
- This rollback is temporary and does not withdraw the public `ssra-cx-rd` image or its registry artifacts. The next normal main-branch deployment restores the model image; artifact withdrawal is not automated by this workflow.
