# ADR-039: Orpheus-3B Multilingual Q4_K_M GGUF + SNAC 24 kHz ONNX as Primary/Default CPU TTS

- **Status:** Accepted for local/reference and R&D Space use; not production authorization (`OQ-018` remains open)
- **Date:** 2026-12-19
- **Deciders:** SSRA Assist engineering maintainers (requested by the project owner)
- **Reversal Cost:** Low
- **Related:** [ADR-033](./0033-sunbird-faster-whisper-primary-cpu-asr.md), [ADR-034](./0034-sunflower-gguf-primary-and-cpu-runtime.md), [ADR-035](./0035-sunflower-gguf-rd-space-serving.md), `OQ-004`, `OQ-008`, `OQ-018`, `OQ-022`

## Context and Problem Statement

On the Hugging Face R&D Space and CPU-only reference deployments, `/v1/voice/tts` and the Call Receptionist had no local Tier-1 text-to-speech server wired into `create_runtime_app(...)`. Every synthesis request therefore skipped directly to the flag-gated external cloud fallback chain (Cloudflare Workers AI `@cf/deepgram/aura-2-en` / `@cf/myshell-ai/melotts`, then Gemini TTS), causing cloud egress dependency and total TTS unavailability whenever external API credentials timed out or errored.

The project owner requested making [`mradermacher/orpheus-3b-tts-multilingual-GGUF`](https://huggingface.co/mradermacher/orpheus-3b-tts-multilingual-GGUF) (`Q4_K_M`, Apache-2.0) the primary/default TTS model.

## Options Considered

1. **Keep external cloud TTS only (`@cf/deepgram/aura-2-en` → Gemini TTS).** Rejected: violates the local-first sovereign voice architecture, depends on external cloud uptime/tokens, and fails whenever free-tier cloud egress times out.
2. **Run full-precision `Sunbird/orpheus-3b-tts-multilingual` via PyTorch / `vllm` + `snac` Python wheels.** Rejected: pulls multi-GB PyTorch/CUDA wheels prohibited by `infra/docker/assert-cpu-only.sh` (ADR-032/034) and exceeds CPU-only container memory and build budgets.
3. **Run SHA-256-pinned `mradermacher/orpheus-3b-tts-multilingual-GGUF` (`Q4_K_M`) via the existing pinned CPU `llama.cpp b12464` server paired with SHA-256-pinned `onnx-community/snac_24khz-ONNX` (`MIT`) in the existing CPU `/opt/asr-venv` (`onnxruntime==1.32.0`, `numpy==2.5.5`), scoped to `space-rd` and local/reference Compose profiles while keeping `runtime`/`space-rd-weightless`/production weightless.** Selected.

## Decision Outcome

1. **Pinned Artifacts (Zero New Python/Node Dependencies).**
   - **Primary TTS LM (GGUF):** `mradermacher/orpheus-3b-tts-multilingual-GGUF` @ commit `c3f6b05d876c51cc9e2321d705e9a856b26304cc`, file `orpheus-3b-tts-multilingual.Q4_K_M.gguf` (`2,092,566,208` bytes), SHA-256 `e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037`, license `Apache-2.0` (published `2026-05-06`, satisfying the 7-day cooldown).
   - **CPU Audio Vocoder (ONNX):** `onnx-community/snac_24khz-ONNX` @ commit `f317cdff7efb7b2a63148c9e68bbb0320fe629a1`, file `onnx/decoder_model.onnx` (`52,600,822` bytes), SHA-256 `9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0`, license `MIT` (published `2025-03-21`).
   - Both artifacts are fetched via `ADD --checksum=sha256:...` in `Dockerfile` and `services/tts-orpheus/Dockerfile`, pinned in `ai/routing/model-routing.yaml`, emitted into `infra/observability/cyclonedx-sbom.json` + `slsa-provenance-v1.json`, and enforced by `tools/verify_supply_chain_and_signatures.py`.
2. **Process & Runtime Isolation (`services/tts-orpheus/`).**
   - `services/tts-orpheus/entrypoint.sh` runs the already-pinned CPU-only `/opt/llama-cpp/llama-server` (`llama.cpp b12464`) on `127.0.0.1:8005` (`--ctx-size 2048 --cache-ram 64 --cache-type-k q8_0 --cache-type-v q8_0 --parallel 1 --poll 0 --no-webui`, `OMP_WAIT_POLICY=PASSIVE`, `GOMP_SPINCOUNT=0`).
   - `services/tts-orpheus/server.py` runs in the isolated CPU `/opt/asr-venv` (reusing hash-locked `onnxruntime==1.32.0` and `numpy==2.5.5`, zero PyTorch/CUDA) on `127.0.0.1:8004`, with no access log (never logs taxpayer text/audio), loopback-only `llama-server` SSRF guard, bounded body (`64 KB`) and text (`480` chars) caps, lone-surrogate sanitization, and a single-flight synthesis lock returning `503 busy` to concurrent callers.
   - Prompt assembly follows the exact `Sunbird/orpheus-3b-tts-multilingual` training contract (`[128259, 128000, *tokenize(f"{speaker_id}: {text}"), 128009, 128260]`), extracts 7-token SNAC audio frames (`128266..156937`) after the final `START_OF_SPEECH` (`128257`) up to `END_OF_SPEECH` (`128258`) / `END_OF_AI` (`128262`), de-interleaves them into the 3 hierarchical SNAC codebook tensors (`audio_codes.0..2`), and decodes 24 kHz mono 16-bit PCM WAV bytes via `CPUExecutionProvider`.
   - Verified checkpoint speakers (`salt_eng_0001..0003`, `salt_ach_0001`, `waxal_swa_0006`, etc.) are allowlisted; SSRA voice aliases `ssra_eng_0001..0003` map cleanly to `salt_eng_0001..0003`. Locales absent from the checkpoint (`ar`, `pga`, `din`, `nus`, `bfa`, `zne`, `shk`) return HTTP `422` so the runtime falls through cleanly to the next TTS tier.
3. **Runtime Wiring & Fallback Chain (`services/voice`, `services/agent-runtime`).**
   - `LocalOrpheusTtsClient` (`LOCAL_ORPHEUS_TTS_BACKEND = "local_orpheus_gguf_q4_k_m"`) enforces `is_allowed_sovereign_host(...)` and validates returned audio magic bytes and size (`<= MAX_COMPRESSED_AUDIO_BYTES`), with a 25 s default/capped timeout inside the 45 s BFF voice deadline.
   - `services/agent-runtime/src/ssra_runtime/main.py` wires `local_tts_synthesizer=get_local_tts_synthesizer()` (reading `SSRA_LOCAL_TTS_URL` or `ORPHEUS_TTS_URL`).
   - `describe_speech_engine("local_orpheus_gguf_q4_k_m", "tts")` classifies responses as `tier="local"`, `fallback_used=False`, `disclosure=None`. Any HTTP error, `422` unmapped locale, `503` loading/busy, or timeout falls through cleanly to Cloudflare Workers AI / Gemini fallback (carrying the caller-facing cloud disclosure per issue #211).
4. **R&D vs Production Boundary (`OQ-018`).**
   - Because `mradermacher/orpheus-3b-tts-multilingual-GGUF` is a third-party static GGUF conversion, `OQ-018` remains open for production artifact trust.
   - Default `runtime`/`ssra-cx`, `space-rd-weightless`, and `docker-compose.prod.yml` stay **weightless** (`SSRA_LOCAL_TTS_ENABLED=0`, zero `llama-server` / GGUF weights).
   - `space-with-sunflower` packages the SHA-256-verified GGUF, SNAC ONNX decoder, and Apache-2.0 + MIT licenses (`/usr/share/licenses/orpheus-tts/LICENSE`, `/usr/share/licenses/snac-24khz/LICENSE`) with `SSRA_LOCAL_TTS_ENABLED=0`.
   - Only `space-rd` (explicit R&D Hugging Face Space target) enables `SSRA_LOCAL_TTS_ENABLED=1` and `SSRA_LOCAL_TTS_URL="http://127.0.0.1:8004"`. `infra/compose/docker-compose.gpu.yml` builds the standalone CPU-only `services/tts-orpheus/Dockerfile` (`embedded` target) for local/reference development.

## Consequences

- **Sovereignty & Availability:** English (and Acholi/Swahili) voice responses synthesize entirely inside the container on CPU without external cloud egress, eliminating hard failures when external Cloudflare/Gemini keys are rate-limited or unreachable.
- **Memory & CPU Budget:** Q4_K_M weights (~2.09 GB) plus SNAC ONNX (~53 MB) add ~2.4 GB RSS alongside Sunflower Q4_K_M and int8 faster-whisper, remaining within the 16 GB Space RAM envelope. `SSRA_TTS_MAX_TOKENS=auto` caps generation to `700` audio tokens on `<=2` vCPUs (`1200` on `>2` vCPUs) to bound CPU latency inside the 25 s local budget.
- **Rollback & Observability:** Rolling back to `ssra-cx-rd-weightless` disables both Sunflower GGUF and Orpheus GGUF while retaining CPU ASR. `tools/run_call_receptionist_hf_regression.py` verifies `local_orpheus_gguf_q4_k_m` by default (with `--allow-tts-fallback` for weightless/fallback verification).
- **Threat-Model Delta:** Adds two loopback-only inference processes (`:8004`, `:8005`) and expands the R&D TCB to include the SHA-pinned Orpheus GGUF and SNAC ONNX parsers; speech text never leaves the host on the Tier-1 path. Production remains weightless until `OQ-018` closes.

## Amendment — December 2026 CPU Inference Optimization, Caching & Resilience (2026-12-19)

Following live telemetry from `landwind22/ssra-assist` (`cpu-basic`, 2 vCPUs), the speech pipeline was hardened across both local Compose and Hugging Face Space deployments with zero new dependencies:

1. **Native CPU SIMD Auto-Discovery (`GGML_BACKEND_PATH` Fix):** Removed directory-valued `GGML_BACKEND_PATH="/opt/llama-cpp"` across `Dockerfile`, `services/llm-sunflower/`, and `services/tts-orpheus/` (clearing directory values in both entrypoints) so `llama-server` auto-discovers the host's highest CPU SIMD backend (`AVX2` / `AVX-512`) instead of failing backend directory load.
2. **Orpheus `llama-server` & SNAC ONNX Acceleration (`services/tts-orpheus/`):** Enabled `--cache-prompt`, `--cont-batching`, `--slot-prompt-similarity 0.1`, compact batch buffers (`128`/`64`), persistent loopback HTTP/1.1 keep-alive pooling (with isolated `/healthz` probes), speaker-prefix KV reuse (`cache_prompt: true`), `min_p: 0.05`, and `repeat_last_n: 64`. Configured ONNX Runtime SNAC with `ORT_SEQUENTIAL`, `session.intra_op.allow_spinning=0`, `session.inter_op.allow_spinning=0`, and a 1-frame startup warm-up (`_warm_up_snac`) eliminating cold-start JIT latency. Added adaptive punctuation/word-boundary chunking (`SSRA_TTS_CHUNK_MAX_CHARS=auto`: 110 chars when `ORPHEUS_MAX_TOKENS_CAP <= 700` on 2-vCPU Spaces, 180 chars otherwise), shared per-request chunk deadlines reserving 1.5 s for SNAC decode, DC offset removal, 8 ms raised-cosine cross-fades, and 5 ms boundary fades.
3. **Faster-Whisper CPU int8 & Staggered Startup (`services/asr-whisper/`, `infra/space/start.sh`):** Added `num_workers=1`, `best_of=1`, `SSRA_ASR_MAX_NEW_TOKENS=224`, aligned Whisper hallucination thresholds, fast deterministic warm-up (`temperature=0.0`, `without_timestamps=True`, `max_new_tokens=4`), and `< 5 ms` pre-decode digital-silence bypass (`_is_near_digital_silence`). Staggered heavy Sunflower GGUF loading behind Orpheus (`:8005`) in `start.sh` to eliminate 3-way boot I/O and CPU thrashing, and disabled ONNX Runtime telemetry warnings (`ORT_DISABLE_ALL_TELEMETRY=1`).
4. **Runtime Caching, Circuit Breakers & Shared Deadlines (`services/voice/`, `services/agent-runtime/`, `infra/compose/docker-compose.gpu.yml`):** Added thread-safe generation-fenced `LocalSpeechCircuitBreaker` (half-open after 2 transient failures / 15 s cooldown; HTTP `422` and single-slot `503 busy` release only the matching probe slot without clearing failure state), HTTP/1.1 connection pooling, and TTL-cached, synchronous-on-refresh `/healthz` telemetry (`local_health`) on both `LocalOrpheusTtsClient` and `LocalWhisperAsrClient`. Wired thread-safe `TtsPhraseCache` (restricted strictly to non-personal `fixed_voice_prompts()` and non-cloud local backends so cold-boot cloud fallback audio is never pinned) into `/v1/voice/tts` and `/v1/voice/receptionist/turn`, preserved Issue #211 cloud disclosure across `+cache` backend suffixes in `describe_speech_engine()`, calibrated local timeouts (`18 s` ASR, `32 s` llama / `34 s` local TTS) from live 2-vCPU HF Space telemetry under shared 40 s chain deadlines inside the 45 s BFF cap, and added CIS `read_only: true` / `cap_drop: [ALL]` / `deploy.resources` hardening to `ssra-orpheus-tts` in `docker-compose.gpu.yml`.

## Reversal Cost

**Low.** Unsetting `SSRA_LOCAL_TTS_ENABLED=0` / `SSRA_LOCAL_TTS_URL` or deploying `space-rd-weightless` immediately disables local Orpheus GGUF TTS and routes synthesis back through the fallback chain with zero API schema changes.
