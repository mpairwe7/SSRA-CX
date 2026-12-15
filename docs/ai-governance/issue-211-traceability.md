# Issue #211 Traceability — December 2026 High-State Gaps

**Source:** [issue #211](https://github.com/mpairwe7/SSRA-CX/issues/211) (review of 15 December 2026 against `https://landwind22-ssra-assist.hf.space` and the open-question register).
**Last Updated:** 2026-12-15
**Rule:** each gap is closed by shipped code, or stays open with the owner who must answer it. Nothing here is closed by a mock, a sample, or a switch to reference mode (AGENTS.md §1.11).

| # | Gap (issue #211) | Status | Shipped in | Still needs | Open question |
|---|---|---|---|---|---|
| 1 | Public endpoint is a free Space, not a sovereign service | Partly closed | PR 212 (README calls the Space a reference demo) | NCA host and durable state; a week of scheduled green keep-alive runs as proof the schedule fires | `OQ-003`, `OQ-015` |
| 2 | Speech is not a service a taxpayer can trust | Partly closed | PR 214 (phase 1): every ASR/TTS response names its engine tier; a cloud engine carries a caller-facing disclosure; `/v1/voice/status` reports `speech_engines.{stt,tts}.available`; the receptionist turn returns `tts.status = "unavailable"` instead of attempting a synthesis that can only time out | A local speech synthesiser (no permissively licensed CPU voice for SSRA locales is approved: `facebook/mms-tts-*` is CC-BY-NC-4.0, which AGENTS.md §2 routes to a human); measured WER per locale | `OQ-022`, `OQ-008` |
| 3 | Audio leaves the country while `OQ-004` is open | Code closed; Space setting open | Code: cloud speech is off unless `SSRA_OQ004_CLOUD_SPEECH_APPROVED` is set or the mode is `reference`. Phase 1 also closes a hole where an explicit environment mapping with `SSRA_RUNTIME_MODE=production` fell back to the process mode | Project owner removes `SSRA_OQ004_CLOUD_SPEECH_APPROVED` / `FLAG_CLOUDFLARE_FALLBACK` from the Space settings until SSRA names an approved processor | `OQ-004` |
| 4 | Default text model does not stay up | Closed | PR 212 (Pillow + CPU torchvision; build-time `AutoProcessor` load), PR 213 (GPU libraries removed, build fails on any) | — | — |
| 5 | Statutory numbers are not an SSRA-signed snapshot | Open (SSRA) | — | Publication authority, signature, effective date, expiry, emergency revocation; behaviour changes only after that pack | `OQ-019` |
| 6 | Human handoff has no contact centre behind it | Open (SSRA) | — | Approved hours, queues, response targets; the queue a transfer lands in | `OQ-010` |
| 7 | Disclosure and retention are interim | Open (SSRA Legal) | Phase 1 adds an English engine disclosure only | The statutory sentence in English, Juba Arabic and Arabic; audit retention period | `OQ-009` |
| 8 | Production Compose does not run the governed gateway | Open | — | A tested agentgateway configuration for the vendored image (needs a container runtime to verify) | `OQ-021` |
| 9 | Images and model weights have no SSRA trust root | Interim in place | Phase 2: every pushed digest is signed keylessly with cosign (GitHub OIDC, Sigstore public-good) and verified; `deploy-space` refuses an unverified `ssra-cx` digest | An SSRA-approved registry and signing identity; signed model weights; verification on the host | `OQ-018` |
| 10 | Authenticated features stay closed ports | Held by design | — | Do not build more mock journeys until the questions close | `OQ-001`, `OQ-002`, `OQ-005`, `OQ-006`, `OQ-014`, `OQ-016`, `OQ-017` |
| 11 | Language review and low-bandwidth client unfinished | Open | — | Named termbase / Juba Arabic owner; ADR-011 stays Deferred | `OQ-008` |

## Out of scope (from the issue)

- No emotion classification, no WhatsApp/SMS/USSD while `OQ-007` is open, no extra taxpayer data collection.

## Phase log

- **2026-12-15 — PR 212:** Sunflower server dependencies and build-time processor check; README reference-demo notice; open-questions date.
- **2026-12-15 — PR 213:** CPU-only images: bitsandbytes GPU kernels removed; `infra/docker/assert-cpu-only.sh` build guard.
- **2026-12-15 — PR 214 (phase 1):** speech engine disclosure and availability (`describe_speech_engine`, `speech_engine_availability`, `CLOUD_SPEECH_DISCLOSURE` in `ssra_voice`; `/v1/voice/{status,tts,asr,receptionist/turn}`); regression tool asserts a disclosure whenever a cloud engine answered.
- **2026-12-15 — Phase 2:** `docker-publish` signs and verifies every pushed image digest with cosign; `deploy-space` verifies the `ssra-cx` signature before deploying.
