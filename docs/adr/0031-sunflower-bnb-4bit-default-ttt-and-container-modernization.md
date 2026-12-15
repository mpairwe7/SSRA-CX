# ADR-031: Sunflower-Qwen3.5-9B bnb-4bit as Default Text Model, December 2026 Container Baseline & Docker Hub Publishing

- **Status:** Accepted as a repository baseline; not production authorization
- **Date:** 2026-12-14
- **Deciders:** SSRA Assist engineering maintainers
- **Reversal Cost:** Low–Medium
- **Amended by:** [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md) (2026-12-14) and [ADR-034](./0034-sunflower-gguf-primary-and-cpu-runtime.md) (2026-12-15). ADR-034 supersedes this ADR's bnb model selection, Transformers-based CPU model image, and GGUF license assumptions; this ADR remains historical for the container/publishing work that is not otherwise changed.
- **Related:** [ADR-015](./0015-supply-chain-hardening-and-sovereign-gitops.md), [ADR-016](./0016-docker-compose-2026-and-sunflower-qwen35-9b.md), [ADR-022](./0022-sast-dast-trivy-trufflehog-cicd-modelling-pipeline.md), `OQ-012`, `OQ-018`, `OQ-020`

## Context and Problem Statement

The default text-to-text (TTT) model was full-precision `Sunbird/Sunflower-Qwen3.5-9B` served by vLLM with on-the-fly FP8. The project wants `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit` as the default, shipped with the containers. The containers themselves had drifted: an unpinned `python:3.14-slim` base in every MCP server, Debian 12 (bookworm) bases, no BuildKit cache mounts, a vLLM image (`v0.17.1`) older than the `vllm_serving.min_version` (`0.26.0`) recorded in `ai/routing/model-routing.yaml`, and no workflow that publishes images.

Facts checked on 2026-12-14:

- `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit` exists, is public and not gated, at revision `37246b26caf4e8ed8f883fbff1e51dbf00815104` (last modified 2026-07-20). It is bitsandbytes NF4 with double quantization and bf16 compute, about 7.9 GB, three safetensors shards. Its card declares no licence.
- The model card states that vLLM cannot load bitsandbytes checkpoints for the `qwen3_5` architecture and that the checkpoint is for Transformers only.
- `bitsandbytes` 0.50.2 ships `libbitsandbytes_cpu.so` and registers CPU kernels for `dequantize_4bit` and `gemv_4bit` (NF4, fp32/fp16/bf16), and the Transformers 5.26 bnb-4bit quantizer accepts an all-CPU device map, so the same 4-bit weights run on CPU without a GPU.
- Per the project owner, the model already supports Dinka (`din`) and Bari (`bfa`) text.
- Transformers 5.26.0 ships `transformers serve`, an OpenAI-compatible server (`/v1/chat/completions`, `/v1/models`, `/health`) with continuous batching and a pinned `repo@revision` positional model that never unloads.

## Options Considered

| Option | Benefits | Costs and risks | Outcome |
|---|---|---|---|
| A. bnb-4bit checkpoint on `transformers serve` | The model the project asked for; ~7.9 GB; runs on CPU (bitsandbytes CPU NF4 kernels) and GPU; OpenAI-compatible API, so callers do not change | Lower throughput than vLLM; `transformers serve` is documented for moderate load; licence undeclared (`OQ-020`) | **Selected** as the default |
| B. Full-precision checkpoint on vLLM with on-the-fly FP8 (previous default) | Highest throughput, prefix caching, mature metrics | GPU only; ~18 GB download; not the requested model; vLLM cannot load option A's weights | **Kept** as opt-in `llm_primary_fp8` / `--profile vllm-fp8` |
| C. Weights in a Compose volume (`runtime` target) | ~6 GB image; code rebuilds and pulls stay fast; weights change rarely | Needs Hugging Face egress at first start; an init job to manage | **Selected** for development stacks |
| D. Weights baked into the image (`embedded` target) | No egress at start; one immutable artefact per revision; fits air-gapped hosts and the Hugging Face Space | ~14 GB image; redistribution of weights depends on `OQ-020`; registry must be private | **Selected** for production and the Space |

## Decision

1. **Default TTT model.** `hf_cache.models.llm_primary` and `llm_fast_router` move to `Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit@37246b26…` with engine `transformers-serve`. The previous full-precision vLLM model is kept as `llm_primary_fp8` and as an opt-in Compose profile (`vllm-fp8`).
2. **New image `services/llm-sunflower`.** Multi-stage, hash-locked (`pip install --require-hashes --no-deps`, compiled with a 7-day `--exclude-newer` cutoff), non-root `10001:10001`, `/health` healthcheck, offline at runtime (`HF_HUB_OFFLINE=1`). Two targets:
   - `runtime` (default): no weights (~6 GB). A one-shot `ssra-sunflower-model-init` Compose service downloads the pinned revision into the `ssra_sunflower_models` volume, then the server mounts it read-only. Later runs skip the download.
   - `embedded`: the same weights baked in (~14 GB), used by `docker-compose.prod.yml` so the sovereign host needs no Hugging Face egress.
3. **Bake vs. volume.** Both are kept because they serve different hosts. A volume keeps the routinely rebuilt image small and fast to pull, and the weights change far less often than the code. Air-gapped NCA hosts cannot download at start, so production uses the embedded target. In that target the weights are copied with `COPY --link` before the virtualenv, so a dependency or code change does not invalidate the 7.9 GB layer, and Docker Hub stores it once across tags.
4. **December 2026 container baseline.** Every Dockerfile declares a digest-pinned BuildKit frontend (`docker/dockerfile:1.29.0`). Python images move to `python:3.14.10-slim-trixie` (Debian 13) and Node images to `node:24.23.0` (`trixie-slim` / `alpine3.24`), all digest-pinned and past the 7-day cooldown. Pip installs use a BuildKit cache mount. vLLM moves to `v0.33.0` (digest-pinned), and the removed `--guided-decoding-backend` flag is dropped (xgrammar is the default backend). Dependabot now tracks the `docker` and `docker-compose` ecosystems with the 7-day cooldown.
5. **Compose.** The GPU stack publishes the model port on loopback only, keeps the old `ssra-vllm-sunflower` DNS name as a network alias, and gates the runtime on the model server's health (`required: false`). Only the init service joins a separate egress network. A Hugging Face token, if any, is a Compose secret (default `/dev/null`), never an environment value or build argument.
6. **CPU first, GPU optional.** The server's entrypoint picks `cuda:0` when a GPU is visible and the CPU otherwise (`SUNFLOWER_DEVICE` forces either); continuous batching is enabled on GPU only. The base Compose stack runs the model on CPU behind `--profile llm` (8 CPUs, 16 GB by default) and the production overlay runs the embedded image on CPU; `docker-compose.sunflower-gpu.yml` adds an NVIDIA reservation on GPU hosts. The GPU stack keeps its GPU reservation.
7. **Getting the embedded image to an offline host.** The `embedded` target is built only where Hugging Face is reachable: the `docker-publish` workflow, or an operator workstation with egress. The image is then moved to the air-gapped host through the registry or transfer method that `OQ-018` approves, and the production overlay runs it under its local build tag. Until `OQ-018` names that registry and transfer method, this path stays blocked for production; Docker Hub is a development registry only.
8. **Hugging Face Space (CPU).** The Space image (`Dockerfile`) embeds the pinned weights at build time (an optional `HF_TOKEN` Space secret is used as a build secret) and starts the model on `127.0.0.1:8002` next to the API, runtime and web BFF, tuned for the CPU Basic tier: CPU device, bf16, 4,096-token context, reasoning off, `nice`d below the web BFF, `MALLOC_ARENA_MAX=2`. The model loads in the background and its failure never stops the app; `SSRA_SUNFLOWER_ENABLED=0` skips it. The agent runtime does not yet call this endpoint: wiring it through `agentgateway` with the grounding and numeric-provenance validators is separate work.
9. **Publishing.** `.github/workflows/docker-publish.yml` builds `ssra-cx` (the Space image), `ssra-sunflower-llm` and `ssra-sunflower-llm:*-embedded` for `linux/amd64`, logs in with the `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` repository secrets, and pushes with SLSA provenance (`mode=max`) and SBOM attestations plus a registry build cache. Pull requests build without logging in or pushing and never receive `HF_TOKEN`. Images that contain the weights (`ssra-cx` and `*-embedded`) are pushed only when the Docker Hub repository already exists and is private (`OQ-020`); otherwise the workflow builds them and skips the push with a warning. The embedded image is built on `main`, on tags, and on opted-in manual runs.


## Consequences

- On CPU the model needs roughly 10–12 GB of RAM (the 4-bit linear weights plus bf16 embeddings and LM head). On the Space's 2 vCPUs expect generation in the order of a token per second; it is a functional default, not a latency target. GPU hosts need a driver that supports CUDA 13 (`torch==2.15.0` wheels) and about 8 GB of VRAM.
- The images use the PyPI `torch` wheel, which bundles CUDA libraries (about 4 GB) that the CPU path does not use. Switching the CPU images to PyTorch's CPU-only wheels needs hash-locking from `download.pytorch.org`, which the authoring environment could not reach; it is the main remaining size optimisation.
- `transformers serve` is documented upstream for moderate load. Throughput is lower than vLLM; the `vllm-fp8` profile remains for high-concurrency hosts.
- The bnb-4bit repo declares no licence; `OQ-020` records this for the `OQ-012` licensing review before production use.
- Docker Hub is a distribution and development registry. It is not an approved SSRA registry, so production hosts must not pull from it until `OQ-018` names an approved registry and signing identity; the pushed provenance and SBOM attestations are inputs to that decision, not a substitute for it.
- `tools/verify_supply_chain_and_signatures.py` now checks that the production overlay builds `sunflower-llm` from the `embedded` target and that the image pins the `llm_primary` repo and revision with hash-locked requirements.
- Images were not built in the authoring environment (no Docker daemon); the first CI run of `docker-publish.yml` is the build evidence.
