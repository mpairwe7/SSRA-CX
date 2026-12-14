# ADR-033: Sunbird faster-whisper as the Primary CPU Speech-to-Text on the Hugging Face Space

- **Status:** Accepted as a repository baseline; not production authorization
- **Date:** 2026-12-14
- **Deciders:** SSRA Assist engineering maintainers (requested by the project owner)
- **Reversal Cost:** Low
- **Related:** [ADR-031](./0031-sunflower-bnb-4bit-default-ttt-and-container-modernization.md), [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md), `OQ-022`

## Context and Problem Statement

On the Hugging Face Space the `/v1/voice/asr` endpoint had no local tier-1 transcriber, so every request went straight to the flag-gated Cloudflare Workers AI Whisper fallback (then Gemini). The project owner asked to make `Sunbird/faster-whisper-51-african-languages` the primary speech-to-text model on the Space, running on CPU as `WhisperModel(..., device="cpu", compute_type="int8", cpu_threads=4)`, and to keep the existing providers as fallbacks.

## Decision Outcome

1. **Model.** `Sunbird/faster-whisper-51-african-languages` @ `fcb165d5fa98b771e745ffcb0b8c886771038da9` (CTranslate2 float16 conversion of `Sunbird/SunflowerASR-51-african-languages`, Whisper large-v3 fine-tune, Apache-2.0, ~3.1 GB). Loaded on CPU with `compute_type="int8"` (quantized on load) and `cpu_threads=4`.
2. **Process isolation.** `services/asr-whisper/server.py` runs in its own hash-locked virtualenv (`/opt/asr-venv`; `faster-whisper 1.2.1`, `ctranslate2 4.9.2`, `onnxruntime 1.32.0`, `av 19.0.2`; no torch or CUDA) on `127.0.0.1:8003`, like the Sunflower text model. It reads weights from the embedded HF cache only (`HF_HUB_OFFLINE=1`) and keeps no access log.
3. **Wiring.** `infra/space/start.sh` starts it unless `SSRA_ASR_ENABLED=0`. The runtime builds `LocalWhisperAsrClient` from `SSRA_LOCAL_ASR_URL` (loopback/private hosts only) and passes it as `local_asr_transcriber`, so `transcribe_with_cloudflare_fallback` tries it first. The client applies the existing Whisper hallucination guard (`assess_whisper_segment`) to the server's segment signals. Any error, timeout (`SSRA_LOCAL_ASR_TIMEOUT_SECONDS`, default 20), unsupported language, or a model that is still loading falls through to Cloudflare Workers AI (`@cf/openai/whisper-large-v3-turbo` → `@cf/openai/whisper`) and then Gemini, unchanged. `/v1/voice/status` reports the new tier 1.
4. **Languages.** The fine-tune reuses Whisper language-token slots, so the server translates the caller's locale through the model's own `language_map.json` and never auto-detects (the model card advises against it). A locale missing from that map returns 422 and the caller falls back. The model card's 51 languages include English but do not list Dinka, Bari, Nuer, Zande, Shilluk or Juba Arabic, so for those locales tier 1 will normally refuse and the fallback chain answers (`OQ-022`).
5. **Build.** The repository is gated. The Space image downloads it with the `HF_TOKEN` build secret (the token's account must have accepted the model's terms); pull-request builds have no token and build without the weights, and the runtime then simply falls back.

## Consequences

- Memory: int8 Whisper large-v3 needs roughly 1.5–2 GB RAM on top of the Sunflower text model (~10 GB of the Space's 16 GB). `SSRA_ASR_ENABLED=0` disables it.
- Latency: CPU large-v3 int8 with 4 threads is slower than real time on the Space's vCPUs for long clips; the 20 s client timeout bounds a request, after which the fallback answers.
- The card notes faster-whisper skips the source pipeline's feature normalization; WER on SSRA locales is not yet measured (`OQ-022`).
- Threat-model delta: one more loopback-only process; audio never leaves the container on the tier-1 path.
