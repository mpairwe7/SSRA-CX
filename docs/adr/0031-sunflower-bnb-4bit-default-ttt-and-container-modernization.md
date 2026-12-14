# ADR-031: Sunflower-Qwen3.5-9B bnb-4bit as Default Text Model, December 2026 Container Baseline & Docker Hub Publishing

- **Status:** Accepted as a repository baseline; not production authorization
- **Date:** 2026-12-14
- **Deciders:** SSRA Assist engineering maintainers
- **Reversal Cost:** Low–Medium
- **Related:** [ADR-015](./0015-supply-chain-hardening-and-sovereign-gitops.md), [ADR-016](./0016-docker-compose-2026-and-sunflower-qwen35-9b.md), [ADR-022](./0022-sast-dast-trivy-trufflehog-cicd-modelling-pipeline.md), `OQ-012`, `OQ-018`, `OQ-020`

## Context and Problem Statement

The default text-to-text (TTT) model was full-precision `Sunbird/Sunflower-Qwen3.5-9B` served by vLLM with on-the-fly FP8. The project wants `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit` as the default, shipped with the containers. The containers themselves had drifted: an unpinned `python:3.14-slim` base in every MCP server, Debian 12 (bookworm) bases, no BuildKit cache mounts, a vLLM image (`v0.17.1`) older than the `vllm_serving.min_version` (`0.26.0`) recorded in `ai/routing/model-routing.yaml`, and no workflow that publishes images.

Facts checked on 2026-12-14:

- `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit` exists, is public and not gated, at revision `37246b26caf4e8ed8f883fbff1e51dbf00815104` (last modified 2026-07-20). It is bitsandbytes NF4 with double quantization and bf16 compute, about 7.9 GB, three safetensors shards. Its card declares no licence.
- The model card states that vLLM cannot load bitsandbytes checkpoints for the `qwen3_5` architecture and that the checkpoint is for Transformers only.
- Transformers 5.26.0 ships `transformers serve`, an OpenAI-compatible server (`/v1/chat/completions`, `/v1/models`, `/health`) with continuous batching and a pinned `repo@revision` positional model that never unloads.

## Decision

1. **Default TTT model.** `hf_cache.models.llm_primary` and `llm_fast_router` move to `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit@37246b26…` with engine `transformers-serve`. The previous full-precision vLLM model is kept as `llm_primary_fp8` and as an opt-in Compose profile (`vllm-fp8`).
2. **New image `services/llm-sunflower`.** Multi-stage, hash-locked (`pip install --require-hashes --no-deps`, compiled with a 7-day `--exclude-newer` cutoff), non-root `10001:10001`, `/health` healthcheck, offline at runtime (`HF_HUB_OFFLINE=1`). Two targets:
   - `runtime` (default): no weights (~6 GB). A one-shot `ssra-sunflower-model-init` Compose service downloads the pinned revision into the `ssra_sunflower_models` volume, then the server mounts it read-only. Later runs skip the download.
   - `embedded`: the same weights baked in (~14 GB), used by `docker-compose.prod.yml` so the sovereign host needs no Hugging Face egress.
3. **Bake vs. volume.** Both are kept because they serve different hosts. A volume keeps the routinely rebuilt image small and fast to pull, and the weights change far less often than the code. Air-gapped NCA hosts cannot download at start, so production uses the embedded target. In that target the weights are copied with `COPY --link` before the virtualenv, so a dependency or code change does not invalidate the 7.9 GB layer, and Docker Hub stores it once across tags.
4. **December 2026 container baseline.** Every Dockerfile declares a digest-pinned BuildKit frontend (`docker/dockerfile:1.29.0`). Python images move to `python:3.14.10-slim-trixie` (Debian 13) and Node images to `node:24.23.0` (`trixie-slim` / `alpine3.24`), all digest-pinned and past the 7-day cooldown. Pip installs use a BuildKit cache mount. vLLM moves to `v0.33.0` (digest-pinned), and the removed `--guided-decoding-backend` flag is dropped (xgrammar is the default backend). Dependabot now tracks the `docker` and `docker-compose` ecosystems with the 7-day cooldown.
5. **Compose.** The GPU stack publishes the model port on loopback only, keeps the old `ssra-vllm-sunflower` DNS name as a network alias, and gates the runtime on the model server's health (`required: false`). Only the init service joins a separate egress network. A Hugging Face token, if any, is a Compose secret (default `/dev/null`), never an environment value or build argument.
6. **Publishing.** `.github/workflows/docker-publish.yml` builds `ssra-cx` (the Space image), `ssra-sunflower-llm` and `ssra-sunflower-llm:*-embedded` for `linux/amd64`, logs in with the `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` repository secrets, and pushes with SLSA provenance (`mode=max`) and SBOM attestations plus a registry build cache. Pull requests build without logging in or pushing. The embedded image is built on `main`, on tags, and on opted-in manual runs.

The CPU Space image (`Dockerfile`) names the default model in `LLM_MODEL` but does not embed it: bitsandbytes 4-bit inference needs CUDA.

## Consequences

- The model server needs an NVIDIA GPU and a driver that supports CUDA 13 (`torch==2.15.0` wheels), with roughly 8 GB of VRAM for weights plus KV cache.
- `transformers serve` is documented upstream for moderate load. Throughput is lower than vLLM; the `vllm-fp8` profile remains for high-concurrency hosts.
- The bnb-4bit repo declares no licence; `OQ-020` records this for the `OQ-012` licensing review before production use.
- Docker Hub is a distribution and development registry. It is not an approved SSRA registry, so production hosts must not pull from it until `OQ-018` names an approved registry and signing identity; the pushed provenance and SBOM attestations are inputs to that decision, not a substitute for it.
- `tools/verify_supply_chain_and_signatures.py` now checks that the production overlay builds `sunflower-llm` from the `embedded` target and that the image pins the `llm_primary` repo and revision with hash-locked requirements.
- Images were not built in the authoring environment (no Docker daemon); the first CI run of `docker-publish.yml` is the build evidence.
