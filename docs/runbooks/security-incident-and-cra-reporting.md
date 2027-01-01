# Runbook: Security Incident Response, CRA Art. 14 Reporting & Telephony Policy

**Owner:** SSRA SecOps & Platform Engineering  
**Last Reviewed:** 2026-12-20  
**Standards:** EU Cyber Resilience Act (CRA) Art. 14 (active 2026-09-11), NIS2 Directive, EU AI Act Art. 50 (active 2026-08-02), ISO/IEC 42001, NIST SP 800-63-4, OWASP ASVS 5.0

## 1. Actively Exploited Vulnerability / Severe Incident Timeline (24h / 72h)
1. **T+0 (Detection):** Alert fires from SIEM/OTel/WORM ledger integrity check, CSP `report-to`, or external disclosure (`/.well-known/security.txt` → `security@ssra.gov.ss`).
2. **T+1h (Containment):** Stop the affected tool, channel or model with `task switches` ([runbook](./README.md#2-emergency-kill-switches-model-tool-channel)), revoke affected tokens (`jti`/`sid`/`sub`), and rotate OpenBao Transit/KV secrets.
3. **T+24h (Early Warning):** Submit early warning to national CSIRT / ENISA Single Reporting Platform (benchmark) noting whether exploitation is suspected or cross-border impact exists.
4. **T+72h (Detailed Notification):** Deliver severity assessment, affected component versions (from `infra/observability/cyclonedx-sbom.json`), root cause, and mitigation/patch digest.
5. **T+14d (Final Report):** Publish verified fix digest (Cosign-signed), updated `docs/security/threat-model.md`, and regression test preventing recurrence.

## 2. AI Transparency & Synthetic Media (EU AI Act Art. 50 Benchmark)
- Every public chat, console preview, and synthetic TTS voice response must clearly identify AI assistance and reference-demo status (`SSRA_RUNTIME_MODE=reference`) where applicable.
- Keep `live_stochastic_llm_pass_at_5_status` truthful (`PENDING_LIVE_GATEWAY_MODEL` until a live gateway model is evaluated).

## 3. Future PSTN / SIP Voice Hardening Policy (`PT-19`)
- Treat Caller ID / ANI strictly as **untrusted input**; international and OTT VoIP trunks frequently lack `STIR/SHAKEN` Level-A attestation.
- Never issue OTP resets, TIN bindings, or `T1`–`T3` authorizations based solely on voice recognition or Caller ID; require out-of-band device/passkey verification.
- Evaluate acoustic deepfake/audio-prompt-injection pre-filters before connecting any live PSTN trunk to `services/voice`.

## 4. OpenBao Dynamic Secrets & Migration Checklist
- Use `HttpOpenBaoTransitAdapter` (`OPENBAO_ADDR`, `OPENBAO_TOKEN_FILE`) with `sslmode=verify-full` and private PKI certificates in production.
- Rotate pre-upgrade SHA-256 `vault:vN:` envelopes lazily via `rewrap_ciphertext` into HKDF-SHA256 envelopes.
- Before enabling `SSRA_RUNTIME_MODE=production` on multi-replica hosts, back `jti`, `confirmation_token`, `par_uri`, logout revocation, and WebAuthn `signCount` with atomic Valkey `SET NX PX` / Lua or PostgreSQL 18 `ON CONFLICT DO NOTHING`.
