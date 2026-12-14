# ADR-032: Governed Sunflower LLM Route for Knowledge Answers & CPU-Only Model Images

- **Status:** Accepted as a repository baseline; not production authorization
- **Date:** 2026-12-14
- **Deciders:** SSRA Assist engineering maintainers
- **Reversal Cost:** Low
- **Related:** [ADR-031](./0031-sunflower-bnb-4bit-default-ttt-and-container-modernization.md), [ADR-004](./0004-mcp-2026-07-28-and-agentgateway-egress.md), `OQ-018`, `OQ-020` (closed)

## Context and Problem Statement

ADR-031 made `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit` the default text model and runs it on CPU, but no runtime code called it: every answer was the extractive text of the top retrieved chunk or a deterministic tool template. The project asked to connect the app to the model and to remove the GPU libraries from the model images. Invariants 4, 5 and 7 still apply: answers stay grounded, numbers come only from evidence or tools, and every LLM call goes through agentgateway.

## Options Considered

| Option | Pros | Cons | Decision |
| --- | --- | --- | --- |
| A. Model writes every answer, guards check afterwards | Most fluent | Tool and calculator answers would leave deterministic templates; more tokens on a ~1 token/s CPU | Rejected |
| B. Model rephrases only the cited knowledge chunk, with pre-acceptance checks and extractive fallback | Grounding unchanged (same citation); numbers can only be copied; safe on timeout | Tool/calculator answers stay templated | **Selected** |
| C. Runtime calls the model server directly | Simpler | Breaks Invariant 7 (single governed egress) | Rejected |

## Decision Outcome

1. **Scope.** In the knowledge Q&A branch of `compose`, the runtime asks the model to answer the user's (PII-redacted) question from the single cited chunk, in the user's language, using prompt `compose_knowledge_v1` (registry `2026.12.1`). Guided journeys, calculators, ledger/customs/TCC answers and confirmations stay deterministic.
2. **Acceptance checks** (`ssra_runtime/nodes/llm_compose.py`) before a reply replaces the extractive text: non-empty plain text, not `ABSTAIN`; every number occurs in the evidence; every URL is a complete address found in the evidence or is on an official SSRA portal host (`etax.nra.gov.ss`, `customs.eservices.gov.ss`, any path); claim support: an English reply adds no negation the evidence lacks and at least 80% of its content words occur in the evidence, while replies in other locales cannot be checked lexically and are kept only for locales listed in `SSRA_LLM_UNVERIFIED_LOCALES` (empty by default); neutrality/no-promises and PII guards pass. The citation stays the retrieved chunk, and the Stage 11 output guard still validates the final answer. On any failure, timeout, open breaker, a turn with less than 1 s left before its 13 s deadline, regeneration, ladder level ≥ 4, `T4` tier, or a locale not declared for the model (`llm_primary.locales`: `en`, `din`, `bfa`), the extractive answer is used. Each turn records an audit-safe `generation` trace (outcome, prompt version, latency, model route; no prompt or reply text) in the audit ledger, and replay records the real model route.
3. **Governed route.** `GovernedLlmClient` (`ssra_runtime/tools/llm_client.py`) posts to `SSRA_LLM_GATEWAY_URL` (must be a sovereign host) with `X-SSRA-Risk-Tier` and `traceparent`, a timeout, and a circuit breaker. The reference agentgateway (`gateway_server.py`) adds `/v1/chat/completions`, which requires the tier header (refuses `T4`), allows only one system and one user plain-text message, no tools or streaming, strips special tokens, forces `SSRA_LLM_MODEL`, caps `max_tokens`, forwards only to a sovereign `SSRA_LLM_UPSTREAM_URL`, and never echoes upstream error text. The rules live in `ssra_llm.egress`, shared by both ends. `infra/gateway/routes.yaml` records the same contract.
4. **Where it runs.** The Hugging Face Space starts the reference gateway on `127.0.0.1:8090` next to the model on `127.0.0.1:8002` (`SSRA_SUNFLOWER_ENABLED=0` disables both and keeps answers retrieval-only). The GPU stack adds an `ssra-agentgateway` service in front of `ssra-sunflower-llm` (or the FP8 vLLM server when `VLLM_BASE_URL` points there). The base Compose stack leaves `SSRA_LLM_GATEWAY_URL` empty by default.
5. **CPU-only images.** `services/llm-sunflower/requirements.txt` pins `torch 2.15.0+cpu` from `download.pytorch.org/whl/cpu` by URL and sha256 and drops every `nvidia-*`, `cuda-*` and `triton` wheel (19 packages, about 4 GB). The entrypoint always serves on CPU and preloads the weights in the background so the first question does not wait for the load. The GPU overlay `docker-compose.sunflower-gpu.yml` is removed; GPU hosts use the `vllm-fp8` profile.
6. **Licence and publishing.** The project owner confirmed the model is Apache-2.0, matching the parent `Sunbird/Sunflower-Qwen3.5-9B` card; `OQ-020` is closed. The Docker Hub private-repository gate from ADR-031 is removed, so `ssra-cx` and `ssra-sunflower-llm` publish to public repositories during development (the workflow also sets each repository public through the Hub API). Production pulls still wait on `OQ-018`.
7. **Space deployment through CI/CD.** After a push to `main` publishes `ssra-cx`, the `deploy-space` job commits a one-line `Dockerfile` (`FROM docker.io/<user>/ssra-cx@sha256:…`) and the Space README to the Hugging Face Space through the Hub commit API (using the `HF_TOKEN` secret), removes the old source files there, and waits until the Space is `RUNNING` and `/healthz` answers. The Space therefore runs the exact image CI built and published instead of rebuilding from source.

## Consequences

- CPU latency is the main limit: on the Space's 2 vCPUs a 160-token answer can take minutes, but the web BFF aborts a turn after 15 s. The model call is therefore bounded by the turn deadline (13 s from turn start, minus a 2 s reserve) and by `SSRA_LLM_TIMEOUT_SECONDS` (default 9, capped at 10); the gateway's upstream timeout is 10 s. On the CPU Space most replies will not finish in time, so answers stay extractive until the model runs faster (GPU/FP8 profile) or the UI streams; on timeout the user gets the extractive answer and the breaker skips the model for 60 seconds after two failures. T0 anonymous answers are cached by the existing semantic cache, so repeated questions are fast.
- The CPU torch hash was resolved by a temporary CI job because the authoring sandbox cannot reach `download.pytorch.org`; the lock is x86_64 only, like the rest of it.
- Threat-model delta: a new egress path (runtime → gateway → model) on loopback/private hosts only. Prompt injection inside a retrieved chunk can at worst change wording; it cannot add figures or links other than official SSRA portal addresses, cannot add a negation the source lacks, and the citation does not change. The lexical claim-support check is not an entailment check; a reworded contradiction without a new negation can still pass, which is why non-English replies stay off by default.
- The model never sees tool artifacts, balances, or subject identifiers on this path.
