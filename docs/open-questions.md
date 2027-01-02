# SSRA Assist — Open Questions Register (`docs/open-questions.md`)

**Last Updated:** 2027-01-01
**Governance Rule:** Never invent South Sudan tax law, rates, deadlines, penalties, fees, exchange rates, endpoints, or data formats. Whenever an upstream capability, legal rule, or operational parameter is unconfirmed by SSRA, log it here as `OQ-###`, define a clean port interface, build a synthetic mock adapter, and enforce the safest runtime fallback (abstain and offer human handoff).

---

## Summary Table

| ID | Question | Blocks | Owner (SSRA) | Status | Safe Fallback Until Answered |
|---|---|---|---|---|---|
| **OQ-001** | **e-Tax APIs:** endpoints, auth model, rate limits, sandbox, data dictionary, TIN format | Phase 2 | SSRA ICT & Domestic Tax | 🔴 Open | Define `ETaxPort` in `libs/ssra_adapters`; use deterministic mock adapter with synthetic data (`TIN ••••1234`); disable live T1/T3 e-Tax calls. |
| **OQ-002** | **e-Customs platform and APIs:** declaration status, tariff data, HS code schedule | Phase 2 | SSRA Customs & ICT | 🔴 Open | Define `ECustomsPort`; mock adapter returns synthetic test declarations; public assistant answers only published general customs procedures (T0) and hands off specific declaration/tariff queries. |
| **OQ-003** | **Hosting:** NCA data-centre capacity (CPU, GPU, storage, network), DR site, any approved regional cloud | Phase 0 (Sign-off) | SSRA ICT & NCA | 🔴 Open | Standardize operational runbooks and deployments on hardened Docker Compose (`infra/compose/docker-compose.yml` + `infra/compose/docker-compose.prod.yml` with `read_only`, `cap_drop: ["ALL"]`, `no-new-privileges:true`, and the networks of ADR-057) sized for modular CPU + single/dual GPU profiles; Kubernetes deployment is decommissioned in operational runbooks. |
| **OQ-004** | **AI providers:** approved external models, data classes allowed to leave the country, zero-retention contracts | Phase 1 | SSRA Management, Legal & SecOps | 🔴 Open | Default all model routing in `ai/routing/` to in-country self-hosted open-weight models (`vLLM`/`SGLang`); keep external provider plug-ins disabled by default behind `agentgateway`. Cloud speech budget units are internal; state no price. |
| **OQ-005** | **Identity:** civil-registry or national-ID/passport format (`[RP]\d{7,8}`), OTP delivery partners & verification adapter, SIM-swap signals, staff identity provider | Phase 2 | SSRA ICT, SecOps & Telcos | 🔴 Open | `/v1/identity-link/verify-otp` returns 503 until approved providers and durable subject binding exist. No local helper may bind a TIN to a taxpayer identity. |
| **OQ-006** | **Payments:** who may generate payment references, bank and mobile-money partners, Bank of South Sudan integration | Phase 2 | SSRA Finance, BoSS & ICT | 🔴 Open | Provide static, cited instructions for official e-Tax bank remittance only; keep `generate_payment_reference` feature-flagged off (`*` in catalog); never compute FX rates. |
| **OQ-007** | **Channels:** WhatsApp number and verification, SMS sender ID, USSD short code, toll-free voice line, operator agreements | Phase 1 | SSRA Communications & ICT | 🔴 Open | Build against `ChannelPort` with local webhook/SMPP/USSD simulators in `infra/compose/`; populate placeholder sender IDs clearly marked `UNVERIFIED_DEV_ONLY`. |
| **OQ-008** | **Languages:** priority order, translation and review capacity, termbase ownership | Phase 1 | SSRA Communications & Legal | 🔴 Open | Scaffold ICU message catalogs and `ai/termbase/` for `en`, `pga`, and `ar` (RTL) for Phase 1, plus `din`, `nus`, `bfa`, `zne`, `shk` placeholders; require human review sign-off before publishing Tier B/C translations. |
| **OQ-009** | **Legal:** retention schedule, recording consent, taxpayer-secrecy provisions, data-protection bill status, fiscal year confirmation (1 July – 30 June) | Phase 1 | SSRA Legal | 🔴 Open | Enforce GDPR-grade / AU Malabo Convention defaults, strict PII redaction (Presidio), explicit opt-in consent, short default checkpoint TTLs, and require SSRA Legal approval on every `KnowledgeSnapshot` and `TaxFact`. |
| **OQ-010** | **Operations:** contact-centre size and hours, escalation matrix, SLAs, console roles | Phase 1 | SSRA Contact Centre & Operations | 🔴 Open | Configure parameterised office hours (`Africa/Juba`), queues, RBAC roles, and SLA timers in `services/api` and Temporal with conservative defaults. No text promises an officer until SSRA has defined queues and hours. |
| **OQ-011** | **Official-channel registry and branding** for anti-scam verification | Phase 1 | SSRA Communications & SecOps | 🔴 Open | Seed `official-channels` MCP server with verified domain `etax.nra.gov.ss` and March 2026 cash-free bank-only directive; mark phone/short-code/bank account entries as pending SSRA sign-off. |
| **OQ-012** | **Procurement:** open-source policy, licensing, export-control and sanctions screening of vendors | Phase 0 (Sign-off) | SSRA Procurement & Legal | 🔴 Open | Restrict Phase 0 stack strictly to permissive/open OSI-approved self-hostable software (Apache-2.0, MIT, BSD, PostgreSQL); generate CycloneDX SBOMs for license audit. The document reader, whose models are made by Baidu, stays off in production until SSRA has decided (ADR-058). For the evaluation in the public R&D demo the product owner has allowed it ([ADR-059](./adr/0059-documents-read-in-the-rd-demo-and-switches-for-staff.md)). |
| **OQ-013** | **Production Analytics Warehouse & Workforce Telemetry Aggregation:** ClickHouse / Langfuse warehouse schema & staff AHT baseline for live `AgenticCxScorecard` aggregation | Phase 4 | SSRA Operations & ICT | 🔴 Open | Analytics summary, insight, drift, and scorecard APIs return 503; the staff console remains 403 preview-only until a governed warehouse, freshness rules, and metric provenance are approved. |
| **OQ-014** | **Staff Console Identity, Role Mapping & Session Authorization:** approved IdP, server-side session validation, role claims, step-up requirements and audit attribution | Phase 2 | SSRA ICT, SecOps & Operations | 🔴 Open | Keep the console in non-operational preview mode; deny staff API reads and writes until sessions are server-verified and roles are mapped to approved policy. Never authorize from local storage or `X-SSRA-Staff-Id`. |
| **OQ-015** | **Durable API and conversation state:** authoritative stores, RLS/session context, encryption/retention, checkpoint recovery, and transactional event delivery | Phase 0–3 | SSRA ICT, SecOps & Operations | 🔴 Open | Production mode returns 503 from the API and agent runtime. Use process-local repositories, `InMemorySaver`, and the event buffer only in explicit reference mode; never claim cross-replica continuity or durable delivery. |
| **OQ-016** | **Appointment inventory and booking authority:** office calendars, slot reservation, cancellation, timezone, and conflict/idempotency rules | Phase 2 | SSRA Operations & ICT | 🔴 Open | `GET /v1/appointments/slots` returns 503 until an approved live inventory and booking provider is configured. Do not return fixed sample slots as availability. |
| **OQ-017** | **Document scanning, OCR, and evidence guidance:** approved malware scanner, OCR provenance, retention, source citations, and legal review for any document-derived numeric guidance | Phase 2 | SSRA ICT, SecOps & Legal | 🔴 Open | The reading of documents is built and off in production ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)). The public R&D demo has it on for evaluation, without a scanner ([ADR-059](./adr/0059-documents-read-in-the-rd-demo-and-switches-for-staff.md)). Outside reference mode it opens only with the reference of SSRA's approval and a scanner. The older precheck and analysis APIs return 503. Do not report a clean scan, OCR result, statutory rate, deadline, or portal instruction without the corresponding approved provider and source snapshot. |
| **OQ-018** | **Artifact and model trust:** approved registry, signing identity, certificate or Sigstore trust roots, provenance policy, and verification point for images and model artifacts | R1 residual risk and R4 | SSRA ICT, SecOps & Procurement | 🔴 Open | Production remains weightless and must not load GGUF/ONNX weights until trust roots, provenance, signing, verification, and exact-file evaluation are approved. ADR-035 and ADR-039 permit a bounded public R&D demo using the SHA-pinned Sunflower GGUF, Orpheus-3B Q4_K_M GGUF, and MIT SNAC 24 kHz ONNX decoder in reference mode; this is not production approval. |
| **OQ-019** | **Offline statutory snapshot lifecycle:** publication authority, signed format, legal effective dates, expiry, emergency revocation, and user-facing unavailable state | R2 | SSRA Legal, Domestic Tax, Communications & SecOps | 🔴 Open | Do not ship or expose existing or new browser-side statutory values or official-channel claims until an SSRA-approved signed, versioned, expiring snapshot exists. When current cited evidence is unavailable, direct the user to reconnect or request human assistance. |
| **OQ-020** | **Default text model licence and redistribution:** establish the source, license, and redistribution rights of the supplied `Sunflower-Qwen3.5-9B-Q4_K_M.gguf` artifact (ADR-034) | R4 | SSRA Procurement, Legal & AI Governance | ✅ Closed (2026-12-15; owner attestation) | Closed for this artifact based on owner attestation and the upstream Apache-2.0 model card. OQ-018 remains open for production trust and independent provenance. |
| **OQ-021** | **Production agentgateway engine selection:** `docker-compose.yml`, `docker-compose.prod.yml`, `docker-compose.gpu.yml`, and `infra/space/start.sh` are now unified on the tested `ssra_runtime.gateway_server` on port `8090` (aligned with `infra/gateway/routes.yaml`). Will NCA production retain this hardened Python/FastAPI gateway or adopt standalone Rust `agentgateway` 1.x with a native configuration schema? | Gate 2 (prod LLM/MCP egress) | SSRA ICT & SecOps | 🔴 Open | All Compose profiles and the Space now run the unified `ssra_runtime.gateway_server` (`:8090`) enforcing MCP `2026-07-28`, RFC 9728/8707/8693, spend caps, and governed LLM routes; `SSRA_LLM_GATEWAY_URL` stays empty in prod Compose while `OQ-018` is open. |
| **OQ-022** | **Speech-to-text coverage for SSRA locales:** `Sunbird/faster-whisper-51-african-languages` (ADR-033) lists 51 languages including English, but not Dinka, Bari, Nuer, Zande, Shilluk or Juba Arabic. Which ASR models are approved for those locales, and what WER do they reach on SSRA audio? | Voice go-live | SSRA Communications, AI Governance & ICT | 🔴 Open | Use the model only for locales present in its `language_map.json` (English confirmed); other locales fall back to the existing chain. Keep the WER gate (`VoiceWerEvidence`) blocking unapproved voice languages. Latency on the Space is also unmeasured: `SSRA_ASR_CPU_THREADS` (default `auto` = `min(4, vCPUs)`) and `SSRA_ASR_BEAM_SIZE` (default 5) are the tuning knobs once WER and latency are measured together. |
| **OQ-023** | **Border E-Permit & MoFP Exemption / Letter of No Objection Inter-Agency APIs:** live endpoints, mutual auth, certificate schemas, and real-time sync between `eservices.gov.ss` (MoFP) and SSRA Customs for Nimule/border E-Permits and 3-month Letters of No Objection (ADR-037) | Phase 2 / Border Go-Live | SSRA Customs, MoFP & ICT | 🔴 Open | Define `EBorderAndExemptionPort` in `libs/ssra_adapters/fde_ports.py` with `UpstreamCircuitBreaker` and synthetic reference fixtures (`MockEBorderAndExemptionAdapter`); return HTTP `503` in production mode and guide taxpayers via USSD option `6` and `https://eservices.gov.ss/`. |
| **OQ-024** | **BoSS / Commercial Bank TSA Block-Account Receipt Reconciliation API:** live bank settlement webhook/API schema, receipt identifier format, and automated escalation routing for prohibited manual-cash receipts under Presidential Order No. 35/2025 (ADR-037) | Phase 2 / Finance Go-Live | SSRA Finance, BoSS & SecOps | 🔴 Open | Define `BankPaymentReconciliationPort` in `libs/ssra_adapters/fde_ports.py` with synthetic reference fixtures (`MockBankPaymentReconciliationAdapter`) rejecting manual cash receipts; return HTTP `503` in production mode and route roadblock/cash demands via USSD option `7` and `report_scam`. |
| **OQ-025** | **Tax Administration 3.0 B2B e-Invoice CTC & Electronic Tax-Audit Module APIs:** live structured invoice clearance schema, Peppol/regional interoperability profile, and authenticated e-Audit case API (ADR-037) | Phase 3 / Tax Admin 3.0 | SSRA Domestic Tax, Audit & ICT | 🔴 Open | Define `TaxAdmin30InteroperabilityPort` in `libs/ssra_adapters/fde_ports.py` providing deterministic `Decimal` syntax/arithmetic/exemption pre-validation locally; keep `get_eaudit_case_status` fail-closed (`503`) in production mode until live e-Audit APIs are approved. |
| **OQ-026** | **Decision model for retrieved evidence:** may anonymous questions go to TypeSafe AI's hosted Jev API, or must a self-hosted server with the same interface be used (ADR-041)? | Turning on `SSRA_DECISION_MODE` in production | SSRA Management, Legal, SecOps & AI Governance | 🔴 Open | Off by default. The gateway refuses the hosted API outside reference mode. Retrieval works without it. |
| **OQ-027** | **Proxies in front of a Hugging Face Space:** how many proxies stand in front of a Space, does each add one entry to `X-Forwarded-For`, and is that number stable? | The value of `SSRA_TRUSTED_PROXY_HOPS` on the Space | SSRA ICT & SecOps | 🔴 Open: is it stable? Counted on 2026-12-31: one proxy, one entry | The Space images set `SSRA_TRUSTED_PROXY_HOPS=1`. Count again when many visitors get the answer 429. |
| **OQ-028** | **Languages that the reader cannot read:** printed Dinka, Nuer, Bari, Shilluk and Zande (ADR-058) | Reading documents in these languages | SSRA Communications | 🔴 Open | The reader supports English, Arabic and Juba Arabic. It cannot tell in which language a paper is. When the request names another language, the answer says that it is not supported, and each value goes to a person. |
| **OQ-029** | **Real documents to measure with:** papers that visitors and officers really bring, with the names removed (ADR-058) | Opening the reading in production | SSRA Domestic Tax & Legal | 🔴 Open | The measurements use SSRA's own published PDFs and made-up bad photos. Nobody may use real taxpayer papers without an approval. |
| **OQ-030** | **Document reading as a tool of the assistant:** may a model ask for it, and in which risk tier (ADR-058)? | A tool `documents.*` | SSRA AI Governance & SecOps | 🔴 Open | There is no such tool. Only the core API can ask the gateway for a reading. |
| **OQ-031** | **Keeping documents:** may a document or its reading be kept, for what, how long and who may look (ADR-058)? | Work of officers with readings (with OQ-014) | SSRA Legal, SecOps & Internal Audit | 🔴 Open | A document is read and forgotten. Nothing of it is stored or logged. |
| **OQ-032** | **Limits for one person:** how many personal records may one person read, and how many actions may they ask for, in ten minutes (ADR-067)? | Opening personal tools in production | SSRA SecOps & Domestic Tax | 🔴 Open | The gateway allows 40 personal reads and 5 writes in ten minutes, for a person and for a conversation. Both are starting values. Two settings change them. |

---

## Detailed Question Records

### OQ-018 — Artifact and Model Trust
- **Blocks:** production artifact/model release readiness and R4 production deployment; it remains a residual control under the conditional Gate R1 approval.
- **Context:** R0 found partial image pinning, no verified per-image SBOM/signature workflow, no approved deployment verification point, and no evidence that model artifacts are signed before load. R1-A now records a bounded repository security-fix procedure in [`docs/runbooks/dependency-security-exceptions.md`](./runbooks/dependency-security-exceptions.md), but it neither selects an SSRA approval authority nor establishes trust for production artifacts. Selecting trust roots and registry ownership has security and operational reversal cost.
- **Current model delta (2026-12-19):** `landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m` at commit `d35ef9911900abbdd8890598148cc4bc8638ddc8` is pinned by file SHA-256 `ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc`. The project owner attests that they converted the upstream `Sunbird/Sunflower-Qwen3.5-9B` checkpoint in Google Colab to Q4_K_M for CPU inference. The upstream [Sunbird model card](https://huggingface.co/Sunbird/Sunflower-Qwen3.5-9B) declares Apache-2.0. The exact source revision and Colab notebook/tool version were not retained, so this attestation is not independently reproducible; that provenance and artifact-trust gap remains under OQ-018. Under [ADR-039](./adr/0039-orpheus-3b-multilingual-gguf-primary-cpu-tts.md), the bounded R&D Space and local/reference profile also embed SHA-256-pinned `mradermacher/orpheus-3b-tts-multilingual-GGUF` (`orpheus-3b-tts-multilingual.Q4_K_M.gguf` @ `c3f6b05d876c51cc9e2321d705e9a856b26304cc`, SHA-256 `e72b7bbabfab1fe19772b54e805aab902d92e080d7dc3a4a46c7161eb95d7037`, Apache-2.0 static quant of `Sunbird/orpheus-3b-tts-multilingual`) and `onnx-community/snac_24khz-ONNX` (`onnx/decoder_model.onnx` @ `f317cdff7efb7b2a63148c9e68bbb0320fe629a1`, SHA-256 `9e2991fce96c3b49c508304e656052f4f6b860fe8432164fcd976eee195fd4f0`, MIT). Both third-party quantized/exported artifacts remain outside production authorization until SSRA closes OQ-018. The public R&D Space uses the pinned `space-rd` image only in reference mode under ADR-035/ADR-039; default `runtime`, `space-rd-weightless`, and production Compose remain weightless.
- **Specific Questions for SSRA ICT, SecOps & Procurement:**
  1. Which in-country registry or approved mirror owns container, model, and SBOM distribution for SSRA Assist?
  2. Which identities may sign images, provenance, and models; which certificate or Sigstore roots, expiry rules, and revocation process must consumers trust?
  3. Where must verification occur before an image pull, Compose start, or model load, and what is the approved response to an unsigned, re-tagged, expired, or revoked artifact?
  4. Which security-fix exception process may temporarily override the dependency cooldown, and who approves, records, and expires it?
- **Interim control (2026-12-15, issue #211):** `docker-publish` signs every pushed image digest keylessly with cosign `v2.6.6` (GitHub OIDC identity of `docker-publish.yml`, Sigstore public-good Fulcio/Rekor) and verifies it; `deploy-space` refuses an `ssra-cx` digest whose signature does not verify for `docker-publish.yml@refs/heads/main`. This is a development trust root chosen by the project and recorded as the one exception in [ADR-015 Section 7](./adr/0015-supply-chain-hardening-and-sovereign-gitops.md#7-amendment-2026-12-15-issue-211-development-only-image-signing), not an SSRA answer to questions 1–3; model weights are still not signed.

### OQ-020 — Default Text Model Licence & Redistribution (Closed 2026-12-15)
- **Blocks:** Resolved for the supplied GGUF. Production use remains blocked separately by OQ-018.
- **Resolution basis (2026-12-15):** The project owner personally attests that they converted `Sunbird/Sunflower-Qwen3.5-9B` in Google Colab to Q4_K_M for CPU inference and requested use in their repository. The upstream [Sunbird model card](https://huggingface.co/Sunbird/Sunflower-Qwen3.5-9B) declares Apache-2.0. On that owner attestation and upstream license declaration, the project accepts Apache-2.0 as the GGUF's license basis and closes OQ-020. The exact source revision, Colab notebook, and quantizer version were not retained; the artifact-to-source record is therefore not independently reproducible and remains an OQ-018 trust/provenance gap. The public R&D Space uses the artifact only under ADR-035; this closure does not approve production use.
- **Earlier publication incident and cleanup (2026-12-15):** GitHub run `49520599107` published the embedded image tags `latest-embedded` and `sha-33b06ed7ebf68c3610d32ef44277b04b9462bc07-embedded` at `sha256:16db00feeaed86242787fd54a7d082294aebb41d03086709a1094cee15ded09b`, its cosign signature tag `sha256-16db00feeaed86242787fd54a7d082294aebb41d03086709a1094cee15ded09b.sig`, and cache tag `buildcache-embedded` at `sha256:d8a5801b088e65e8ff495a18b76b84bbcec37405407886252f111232c0000dbf`. Cleanup run `49594316195` removed those exact tags and confirmed the signature, image, and cache manifests no longer resolve; independent Docker Hub tag reads returned HTTP 404. Registry blob garbage collection may continue asynchronously. The model-bearing cache remains disabled; the separate R&D image exception is governed by ADR-035 and does not clear OQ-018.
- **Specific Questions for SSRA Procurement, Legal & AI Governance:**
  1. Which exact upstream checkpoint and conversion process produced the GGUF, and can the build recipe and source revision be reproduced?
  2. Which license and notices govern the converted file, and do they permit embedding and public redistribution in the Space and container images?
  3. What source, conversion, and license evidence must be retained in the model datasheet before the prior license closure can be restored?
- **Historical resolution:** On 2026-12-14, the project owner confirmed Apache-2.0 for the bnb checkpoint via its parent repository. That evidence remains historical and does not resolve this GGUF's source or redistribution rights.

### OQ-019 — Offline Statutory Snapshot Lifecycle
- **Blocks:** R2 offline statutory experience
- **Context:** The reference chat UI package contains statutory and official-channel values intended for low-connectivity use. R0 found no SSRA-approved publication, signing, expiry, or emergency revocation model for this browser-side data. Existing values must remain excluded from shipped browser experiences, or resolve to a safe unavailable/reconnect or handoff state, until an approved snapshot exists.
- **Specific Questions for SSRA Legal, Domestic Tax, Communications & SecOps:**
  1. Which team approves the exact tax facts, office details, and official-channel entries eligible for an offline snapshot, and what citation/effective-date fields must accompany each record?
  2. What maximum offline validity period, renewal behavior, and emergency revocation mechanism apply when law, official channels, or public guidance change?
  3. Which signature format and trust root may browsers verify without exposing a private key, and how should an invalid or expired snapshot communicate safe next steps in each supported language?
  4. Which accessibility and low-bandwidth requirements apply to the unavailable and reconnect/handoff flow?

### OQ-014 — Staff Console Identity, Role Mapping & Session Authorization
- **Blocks:** Phase 2 (Operational Staff Console)
- **Context:** The current server-rendered console has no verified staff session. A browser-selected role or caller-supplied staff ID cannot prove identity or permission. Staff screens remain a navigation preview and staff API routes fail closed until this decision is approved.
- **Current deployment wiring:** Production Compose keeps frontend and console revocation records in separate persistent volumes and selects each file with `SSRA_REVOCATION_STORE_PATH`. Durable revocation storage does not answer the identity-provider, role-mapping, or step-up approval questions below.
- **Specific Questions for SSRA ICT, SecOps & Operations:**
  1. Which staff identity provider is authoritative, and how will the console validate its issuer, audience, signature, expiry, session revocation and step-up state server-side?
  2. Which approved role claims map to read, reply, audit, feature-flag, kill-switch, and knowledge-release permissions, and which approval/publish/rollback actions require maker-checker separation?
  3. Which audit fields, retention periods and incident procedures are required for each staff read and state-changing action?

### OQ-015 — Durable API and Conversation State
- **Blocks:** Production API and agent-runtime operation
- **Context:** Several API repositories, consent/preferences, knowledge snapshots, feedback, and event staging are process-local. No identity OTP flow is active. LangGraph currently uses `InMemorySaver`; migration and ORM declarations do not establish runtime persistence, RLS provisioning, checkpoint recovery, or NATS delivery. Production mode therefore returns 503 until these paths have approved implementations.
- **Specific Questions for SSRA ICT, SecOps & Operations:**
  1. Which database and schema own each mutable context, and what RLS/session variables bind every query to its verified subject, office, and role?
  2. What encryption, retention, deletion, backup, restore, and audit controls apply to each state class?
  3. Which checkpoint store and recovery semantics are approved, and what tests prove restart-safe single-thread and multi-replica continuation?
  4. Which transactional outbox/broker topology, retry policy, idempotency key, and dead-letter process are approved for domain events?

### OQ-016 — Appointment Inventory and Booking Authority
- **Blocks:** Phase 2 appointment self-service
- **Context:** The API previously returned fixed, expired sample slots and has no live office calendar or reservation provider. Listing or booking appointments must not imply a confirmed SSRA reservation without a source-of-truth response.
- **Specific Questions for SSRA Operations & ICT:**
  1. Which approved system owns office schedules, closures, slot capacity, and booking identifiers?
  2. What are the reservation expiry, cancellation, duplicate request, timezone, and conflict-resolution rules?
  3. What confirmation artifact may be shown to the taxpayer, and what is the staff escalation path when the provider is unavailable?

### OQ-017 — Document Scanning, OCR, and Evidence Guidance
- **Blocks:** Phase 2 document precheck and analysis
- **Context:** The prior deterministic document helpers and generated UI guidance have been removed because they could imply malware scanning, OCR, statutory calculations, or legal instructions without approved sources. HTTP handlers and the attachment inspection view fail closed until the relevant providers and provenance rules exist.
- **Specific Questions for SSRA ICT, SecOps & Legal:**
  1. Which malware scanning and OCR services are approved, and what evidence demonstrates coverage, versioning, and fail-safe behavior?
  2. What upload retention, deletion, encryption, size, and access-audit requirements apply?
  3. Which official knowledge snapshots and numeric tools may support document-derived statutory explanations, and who approves portal troubleshooting guidance?
- **Built on 2027-01-01 ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)):** a reader on our own computers, a client for a ClamAV server, and the rules for doubted numbers. It is off in production. To open it there, SSRA answers question 1 with a written approval, whose reference goes into `SSRA_DOCUMENT_READING_APPROVAL`. The [runbook](./runbooks/document-reading.md#before-production) lists what else is needed, and the [measurements](./ai-governance/document-reading-evaluation.md) are evidence for question 1. Question 2 is open apart from the size (10 MiB, 20 pages) and the storage (none), which are our proposal. Question 3 is open.

### OQ-001 — e-Tax APIs, Schemas, Authentication & TIN Format
- **Blocks:** Phase 2 (Authenticated Self-Service)
- **Context:** SSRA's National e-Tax System (`etax.nra.gov.ss`) handles TIN registration, filing, payment, and Tax Compliance Certificates (TCC).
- **Specific Questions for SSRA ICT:**
  1. What are the exact REST/SOAP/GraphQL specifications for `verify_tin`, `get_registration_status`, `get_profile`, `get_filing_status`, `list_assessments`, `get_balance`, `list_payments`, and `get_tcc_status`?
  2. What is the canonical regex/checksum format for individual, business, and NGO TINs (including legacy NRA TINs)?
  3. How does e-Tax authenticate service-to-service calls (mTLS, OAuth2 client credentials, HMAC) and what rate limits apply?
  4. Is a non-production sandbox environment with synthetic taxpayers available?

### OQ-002 — e-Customs Platform & APIs
- **Blocks:** Phase 2
- **Context:** SSRA administers customs under the Customs Service Act 2013 and annual Financial Acts, converting foreign-currency values at the official Bank of South Sudan (BoSS) rate.
- **Specific Questions for SSRA Customs & ICT:**
  1. Which customs management system (e.g., ASYCUDA World or bespoke e-Customs portal) is currently deployed at NCA?
  2. Are APIs available for declaration status (`get_declaration_status`), tariff lookup (`lookup_tariff`), and official BoSS exchange rate feeds?

### OQ-003 — NCA Data-Centre Hosting Capacity & DR Topology
- **Blocks:** Phase 0 Gate Sign-off
- **Context:** All e-Tax, e-Customs, and SSRA Assist data and workloads are hosted in-country with the National Communication Authority (NCA).
- **Specific Questions for SSRA ICT & NCA:**
  1. What CPU, RAM, NVMe storage, and GPU models/VRAM are available in the primary NCA cluster for `vLLM`/`SGLang` and embedding/reranking servers?
  2. Is a secondary site/zone available in-country for Disaster Recovery (RPO ≤ 5 min, RTO ≤ 1 h)?
  3. What Linux host OS, NVIDIA Container Toolkit version, and S3-compatible storage endpoints (Ceph/MinIO) are standard in NCA's Docker Compose host environment?

### OQ-004 — Approved External AI Providers & Cross-Border Data Policy
- **Blocks:** Phase 1
- **Context:** Principle 7 requires full in-country execution on open-weight models by default, with external frontier providers optional behind `agentgateway`.
- **Specific Questions for SSRA Management & Legal:**
  1. Are any external frontier LLM providers (Anthropic, OpenAI, Google) approved for anonymous `T0` queries under Zero-Data-Retention (ZDR) agreements?
  2. What are each provider's availability and contractual terms for a South Sudan government authority?
  3. What does each cloud speech provider charge for each length of audio and of text, and from which dated source? Default until answered: the units are internal; state no price.
- **Status note (2026-12-31, [ADR-048](./adr/0048-limits-for-visitors-and-verified-callers.md)):** cloud speech takes budget units by length: 5 units for each started 5 seconds of audio and each started 100 characters of text. The units are SSRA's own measure for sharing the daily budget. The repository records no provider price.
- **Status note (2027-01-02, [ADR-068](./adr/0068-one-check-for-voice-and-a-yes-before-sound-leaves.md)):** where cloud speech is on, a recording goes there only if the speaker has said yes to it on the page, which names both companies. This yes does not replace the approval of SSRA.
- **Status note (2026-12-15, issue #211):** cloud speech (Cloudflare Workers AI, Gemini) is off in production unless `SSRA_OQ004_CLOUD_SPEECH_APPROVED` is set; when a cloud engine does answer, the response carries a caller-facing disclosure. The public Space still sets the approval variable, which is a project-owner setting, not an SSRA approval. See [`issue-211-traceability.md`](./ai-governance/issue-211-traceability.md).

### OQ-005 — Taxpayer & Staff Identity Proofing
- **Blocks:** Phase 2
- **Context:** `T1`–`T3` tools require verified identity (phone OTP bound to TIN, plus step-up OTP for `T3`). Staff require SSO + WebAuthn passkeys. The identity HTTP endpoint returns 503; test-only helpers cannot establish a production identity. Voice keypad step-up (`ssra_voice.verify_voice_dtmf_step_up`) needs an `OtpVerifier` from the approved provider and otherwise marks the call as needing an officer and says how to contact SSRA ([ADR-024](./adr/0024-voice-identity-step-up-and-carryover-fail-closed.md)). The runtime checks a signed identity token from any provider that can issue the claims of [ADR-051](./adr/0051-signed-identity-for-taxpayer-requests.md). Until SSRA has chosen one, it knows no taxpayer in production.
- **Specific Questions for SSRA SecOps & ICT:**
  1. Which mobile network operators (Zain South Sudan, MTN South Sudan, Digitel) or aggregators provide OTP delivery and SIM-swap recency signals?
  2. Does SSRA operate an existing Active Directory / Entra ID / LDAP or Keycloak IdP for staff federation? Until SSRA names the addresses of the national identity provider, it is switched off in both realm files (ADR-053). Keycloak needs a way out to it then, and one to the web servers for the end of a session (ADR-057).
  3. What secondary knowledge factors from e-Tax are required when binding a phone number to a TIN for the first time?

### OQ-006 — Payment Channels, References & Bank of South Sudan Integration
- **Blocks:** Phase 2
- **Context:** A March 2026 directive routes all government revenue exclusively through the National e-Tax System into banks (cash-free collection).
- **Specific Questions for SSRA Finance & ICT:**
  1. Does e-Tax expose an API to generate a payment assessment/reference number (`generate_payment_reference`) and should SSRA Assist expose it at Tier `T3`?
  2. Which commercial banks and mobile-money operators are currently integrated with e-Tax and the Treasury Single Account (TSA)?
  3. How is the official Bank of South Sudan (BoSS) exchange rate published and consumed electronically?

### OQ-007 — Official Telecom Channels & Aggregator Agreements
- **Blocks:** Phase 1
- **Context:** Phase 1 launches on Web PWA, WhatsApp Business Platform, and SMS FAQ; Phase 4 adds USSD and Voice/IVR.
- **Specific Questions for SSRA Communications & ICT:**
  1. What is SSRA's verified Meta WhatsApp Business Account (WABA) phone number and BSP/direct integration status?
  2. What are the registered SMS Sender IDs, USSD short codes, and toll-free IVR numbers across MNOs?
  3. What SMS segment budget should each language have? As of 2026-10-24 (AUD-041), the voice SMS follow-up keeps a 160-character budget: one GSM-7 segment for English, but up to three UCS-2 segments for Arabic. The follow-up reports its real encoding and segment count.
  4. Does each provider sign the time of a message together with its text? As of 2027-01-01, the channel gateway accepts a signed message only if it was sent within the last 5 minutes, and the signature has to cover `X-Hub-Timestamp`. For a provider that signs the text alone, the connector has to check that signature and take the time from the signed text.

### OQ-008 — Language Priorities, Termbase Ownership & Review Capacity
- **Blocks:** Phase 1
- **Context:** Phase 1 supports English (`en`), Juba Arabic (`pga`, often written in Latin script), and Arabic (`ar`, RTL); Phase 4 targets Dinka (`din`), Nuer (`nus`), Bari (`bfa`), Zande (`zne`), and Shilluk (`shk`).
- **Specific Questions for SSRA Communications & Legal:**
  1. Who in SSRA Legal/Communications owns final approval of the multilingual tax termbase (`ai/termbase/`) and the 600+ Phase 1 golden eval items (300 `en`, 150 `ar`, 150 `pga`)?
  2. What orthographic convention should be used as primary for Juba Arabic (`pga`) in text channels (Latin script vs. Arabic script variants)?
  3. Who reviews the public web interface strings? As of 2026-10-23 (AUD-020), the web shell shows interface text only for `en`, `pga`, and `ar`; the five Phase 4 locales show English with a notice. The current Latin-script `pga` landing subtitle contains one Arabic-script word (`الموظفين`); a qualified reviewer should correct it rather than an engineer. As of 2026-12-16, `.composer-disclosure` (EU AI Act Art. 50), HTTP error messages, offline abstentions, and turn-action labels remain English in `pga` and `ar` pending SSRA bilingual linguistic sign-off.
  4. Who approves voice launch evidence? As of 2026-10-24 (AUD-037), `ssra_voice.APPROVED_VOICE_WER_EVIDENCE` is empty, so no language runs on voice and callers are told that an officer has to handle the request and how to contact SSRA. Each entry needs a measured WER on a named SSRA test set, its date, and its utterance count.
  5. Who reviews the fixed safety replies? As of 2026-12-31 (ADR-042), the scam warnings, the referral to an officer and the "no answer" texts in `services/agent-runtime/src/ssra_runtime/safety_replies.py` exist in Arabic without a native speaker's review. In Juba Arabic only two of them exist, each in a full and a short form and also without a review: the warning about an unconfirmed sender ([ADR-065](./adr/0065-fraud-questions-and-sections-that-open.md)) and the note about a web address that SSRA does not publish ([ADR-069](./adr/0069-a-note-about-a-web-address-that-ssra-does-not-publish.md)). For the other replies those readers get English. The Arabic and Juba Arabic messages in `evals/datasets/contact-scams-and-officer-requests-dec2026.json` and `evals/datasets/lookalike-addresses-jan2027.json` need the same review.
  6. Who fills in the review sheet? `SSRA_RUNTIME_MODE=reference uv run python tools/build_language_review_sheet.py OUT.csv` writes these texts with their place in the code, their English where it exists, and a column for a better wording. It covers the safety replies, the sentences in the runtime, the two text tables of `apps/web/server.js`, the tax terms and the test messages. Texts elsewhere in the web page, in `packages/chat-ui`, in `packages/i18n` and in the voice service are not in it.
  7. Who reviews the new wording about officers ([ADR-047](./adr/0047-truthful-replies-and-a-readable-audit-log.md))? These texts wait for a native speaker. Arabic: the officer notice, the contact sentence and two short sentences in `safety_replies.py`, the same notice in `services/voice/src/ssra_voice/__init__.py`, `assistantDisclosure` and `handoffButton` in `packages/i18n/src/index.ts`, and a shortened subtitle in `packages/chat-ui/src/chat-workbench.ts`. Juba Arabic: the USSD screens in `services/channel-gateway/src/ssra_channel_gateway/ussd.py` and "Kalim SSRA" in `packages/i18n`. Dinka, Nuer, Bari, Zande and Shilluk show the English sentence. The review sheet holds the texts of `safety_replies.py`, but not those of the voice service, USSD, `packages/i18n` or `packages/chat-ui`.
  8. Who reviews the words for questions about files ([ADR-061](./adr/0061-questions-about-attached-files.md))? The Arabic and Juba Arabic texts are in `docRead.chat` of `apps/web/server.js`, with the notice about a newer page in `newVersion`, `newVersionFiles`, `newVersionLost` and `reload` ([ADR-064](./adr/0064-working-with-files-in-the-chat.md)), the words that the rules know in `libs/ssra_documents/src/ssra_documents/words.py` and `asking.py`, and the questions in `evals/datasets/document-questions-jan2027.json`.
  9. Who reviews the sentences about what was not done ([ADR-060](./adr/0060-an-answer-says-what-was-not-done.md))? No native speaker has reviewed the Arabic and Juba Arabic sentences in `services/agent-runtime/src/ssra_runtime/nodes/open_goals.py`, the short officer notice in Arabic in `safety_replies.py`, the words by which `nodes/person_requests.py` and `nodes/goals.py` know a request, or the messages in `evals/datasets/orchestration-jan2027.json`. The review sheet holds the sentences. The sentence for too many requests in a short time ([ADR-067](./adr/0067-policy-decides-what-a-skill-may-use.md)) is one of them.
  10. Which version answers if a translation says less than the English original? Today the better match answers, so some questions in Arabic and Juba Arabic get the English text. The translations of the sections about the tax certificate and about customs are much shorter than the originals in `knowledge/corpus/seed-documents.json`. Longer, approved translations would close this.
  11. Who reviews the question before a recording goes to an outside service ([ADR-068](./adr/0068-one-check-for-voice-and-a-yes-before-sound-leaves.md))? The Arabic and Juba Arabic texts are in `outsideSpeech` of `apps/web/server.js`. The short replies of a call about speed and about the end of the call exist in English only.

### OQ-009 — Legal Retention, Taxpayer Secrecy & Fiscal Calendar Confirmation
- **Blocks:** Phase 1
- **Context:** Constitution Article 22, NRA Act 2016 (as amended 2023), Taxation Act 2009, Cybercrimes Provisional Order 2021, and the planned 2026 Data Protection Bill govern privacy and secrecy.
- **Specific Questions for SSRA Legal:**
  1. Confirm the statutory retention periods for conversation logs, voice recordings, case attachments, and `AuditEvent` WORM archives. Until then, `ssra_voice.VoiceRetentionPolicy` has no periods (keep nothing after the call) and refuses to store raw audio (AUD-039).
  2. Confirm the exact statutory wording required for AI transparency disclosure and voice recording consent, including the purpose of recording. Until then, calls open with interim English wording (AUD-042): "You are speaking with SSRA Assist, an automated AI assistant. It can make mistakes. To hear how to reach an SSRA officer, press 0." followed, when recording is offered, by "SSRA would like to record this call. Press 1 to allow recording, or press 2 to continue without recording." The public web composer shows interim English wording (AUD-021): "SSRA Assist is an automated AI assistant and can make mistakes. Check answers against the cited sources. Don’t enter your TIN, phone number, or passwords in this public chat."
  3. Confirm the fiscal year dates (1 July to 30 June) and statutory filing/payment deadlines per tax type for the initial `TaxFact` seed registry.
  4. Confirm these points in the published corpus, found in the 2026-12-31 review. The assistant repeats the approved text until SSRA answers: (a) the fiscal year is given as 1 July to 30 June, but quarterly advance BPT dates and the 1 April annual return follow the calendar year; (b) the customs section names tariff "Chapters" 99 to 102, and the Harmonized System has no chapter above 99.
  5. Which system holds the record of who agreed to get messages, for each channel and purpose, and who may change it? Until then, `notifications.send_template_message` answers 503 outside reference mode ([ADR-052](./adr/0052-confirmations-that-show-everything.md)).

### OQ-010 — Contact-Centre Operations, Queues, Hours & SLAs
- **Blocks:** Phase 1
- **Context:** Principle 6 guarantees one-step human escalation during office hours and callback booking outside office hours.
- **Specific Questions for SSRA Contact Centre:**
  1. What are the official contact-centre operating hours in `Africa/Juba` (`UTC+02:00`) and public holiday calendar?
  2. What specialist queues (e.g., Domestic Tax, Large Taxpayers, SME/PAYE, Customs, Technical e-Tax Support, Scam/Compliance) and SLA targets apply to `Handoff` and `Case` entities?
- **Until then:** The texts say that an officer has to decide, that this assistant cannot pass the request on yet, and that SSRA can be reached through https://etax.nra.gov.ss/. They promise no transfer, callback or office hours. An appointment and a case say that they exist in this assistant only, a scam report says that it was not saved, and all three say that SSRA has not received them ([ADR-047](./adr/0047-truthful-replies-and-a-readable-audit-log.md)).

### OQ-011 — Anti-Impersonation Official-Channel Registry
- **Blocks:** Phase 1
- **Context:** Fake collectors and impersonation scams are active risks; `official-channels` tools allow taxpayers to verify any account, phone number, sender ID, or link.
- **Specific Questions for SSRA Communications & SecOps:**
  1. Provide the authoritative list of official SSRA domains, social media handles, phone numbers, SMS sender IDs, WhatsApp numbers, and designated bank collection paths to publish in the signed registry.
  2. Where should `report_scam` (`T2`) route alerts inside SSRA Compliance/SecOps?

### OQ-012 — Procurement, Open-Source Licensing & Sanctions/Export Compliance
- **Blocks:** Phase 0 Gate Sign-off
- **Context:** Section 1 requires stopping before adding any dependency with licensing or export-control implications.
- **Specific Questions for SSRA Procurement & Legal:**
  1. Confirm SSRA's open-source software policy (e.g., acceptance of Apache-2.0, MIT, BSD-3-Clause, MPL-2.0, and whether AGPLv3/SSPL components are permitted or prohibited for self-hosted internal tooling).
  2. Confirm vendor screening and export-control compliance requirements for NCA-hosted software and container base images.
  3. May the document reader use models that Baidu made ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md))? They have the licence Apache-2.0 and run without a network. On 2026-06-08 the United States Department of War put Baidu on its list under Section 1260H. According to a [law firm's summary](https://www.hklaw.com/en/insights/publications/2026/07/department-of-war-updates-section-1260h) (read 2027-01-01), the list limits contracts of that department and of its contractors, and is a warning sign under the export rules. The summary says nothing about open-source models. Partners and donors of SSRA may have rules of their own.
  4. May SSRA run ClamAV (GPL-2.0) as a service of its own? Our images do not contain it.

### OQ-023 — Border E-Permit & MoFP Exemption / Letter of No Objection Inter-Agency APIs
- **Blocks:** Phase 2 / Border Customs Go-Live
- **Context:** Mandatory E-Permits at Nimule and the Ministry of Finance and Planning (`eservices.gov.ss`) exemption -> SSRA 3-month Letter of No Objection verification flow are top 2025–2026 border bottlenecks (ADR-037). `EBorderAndExemptionPort` and `MockEBorderAndExemptionAdapter` model the boundary while failing closed (`503`) in production.
- **Specific Questions for SSRA Customs, MoFP & ICT:**
  1. Provide the authoritative REST/mTLS endpoint, authentication model, and response schema for real-time E-Permit status lookup and MoFP exemption certificate cross-verification.
  2. Confirm the exact revocation and 3-month expiry grace rules (if any) for humanitarian and diplomatic shipments delayed in transit.

### OQ-024 — BoSS / Commercial Bank TSA Block-Account Receipt Reconciliation API
- **Blocks:** Phase 2 / Finance & Anti-Leakage Go-Live
- **Context:** Presidential Order No. 35/2025 and the March 2026 cash-free directive prohibit manual cash collections, while clearing agents report reconciliation delays between bank remittances and customs/domestic tax release (ADR-037). `BankPaymentReconciliationPort` models deterministic reconciliation and manual-cash rejection while failing closed (`503`) in production.
- **Specific Questions for SSRA Finance, BoSS & SecOps:**
  1. Which Bank of South Sudan (BoSS) or commercial-bank TSA settlement API/webhook provides authoritative payment receipt reconciliation status and timestamps?
  2. What evidence fields and escalation SLA apply when an officer or taxpayer reports a manual cash demand or unauthorized roadblock via `RECONCILE_BANK_RECEIPT` or USSD option `7`?
  3. Which field of the bank record says who paid, and how does it lead to the opaque reference of the taxpayer? A receipt without it is shown to nobody ([ADR-052](./adr/0052-confirmations-that-show-everything.md)).

### OQ-025 — Tax Administration 3.0 B2B e-Invoice CTC & Electronic Tax-Audit Module APIs
- **Blocks:** Phase 3 / Tax Administration 3.0 Interoperability
- **Context:** OECD *Tax Administration 2026* highlights structured e-invoicing and upstream verification as the foundation of Tax Administration 3.0, and SSRA operates B2B e-Invoicing alongside a late-2026 electronic tax-audit module (ADR-037). `TaxAdmin30InteroperabilityPort` provides deterministic arithmetic/syntax/exemption pre-validation locally and fails closed (`503`) on live e-Audit lookups in production.
- **Specific Questions for SSRA Domestic Tax, Audit & ICT:**
  1. Confirm the canonical B2B e-Invoice XML/JSON schema (e.g., UBL/Peppol PINT alignment vs. e-Tax proprietary schema) and whether continuous transaction control (CTC) clearance occurs pre-issuance or asynchronously.
  2. Confirm the `subject_ref`-bound API contract and legal notice disclosure rules for SSRA's electronic tax-audit module.

### OQ-026 — Decision Model for Retrieved Evidence
- **Blocks:** `SSRA_DECISION_MODE` other than `off` in production (ADR-041).
- **Context:** Jev answers typed yes/no questions about each retrieved section. The vendor's documents say it does not train on requests and offers zero retention to enterprise customers. They state no retention period, no language list, and no region other than the United States that a customer can choose (checked 2026-12-31).
- **Specific Questions for SSRA Management, Legal, SecOps & AI Governance:**
  1. Is a hosted processor outside South Sudan acceptable for anonymous tax questions, and under which contract (OQ-004)? Questions with long numbers are held back. Names are masked only where the message introduces them, which finds about half (ADR-043).
  2. If not, which self-hosted model with this interface may be used, with which licence and trust evidence (OQ-012, OQ-018)?
  3. Who labels the shadow-mode sample that decides whether to enforce the check? The trial on synthetic questions needs no labels (`tools/eval_retrieval.py --decisions`). Nobody has run it against a real decision server yet.

### OQ-027 — Proxies in Front of a Hugging Face Space
- **Blocks:** the value of `SSRA_TRUSTED_PROXY_HOPS` on a Hugging Face Space ([ADR-048](./adr/0048-limits-for-visitors-and-verified-callers.md)).
- **Context:** The web server takes the client address from `X-Forwarded-For` only when `SSRA_TRUSTED_PROXY_HOPS` states how many proxies to trust. The [reference-mode runbook](./runbooks/reference-mode-readiness.md#client-addresses-behind-proxies) describes how to count the entries.
- **Counted on 2026-12-31:** A public Space that shows request headers received one entry, the address of the visitor. When the request brought one or two entries of its own, the address of the visitor came last. So the number is 1.
- **Specific Questions for SSRA ICT & SecOps:**
  1. Answered by the count above: how many proxies stand in front of a Hugging Face Space, and does each add one entry to `X-Forwarded-For`?
  2. Is that number stable enough to configure?

### OQ-028 — Languages That the Reader Cannot Read
- **Blocks:** reading documents in Dinka, Nuer, Bari, Shilluk and Zande ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)).
- **Context:** The models have no `ɛ`, `ɔ`, `ɣ` and `ŋ`. In a test on 2027-01-01 with printed sentences they wrote other letters instead, with a confidence of 0.95 and more.
- **Specific Questions for SSRA Communications:**
  1. Does SSRA publish or accept papers in these languages? Which ones first (OQ-008)?
  2. Who can type the text of about 300 printed lines for each language, so that a model can be trained and measured?

### OQ-029 — Real Documents to Measure With
- **Blocks:** opening the reading in production ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)).
- **Context:** The [measurements](./ai-governance/document-reading-evaluation.md) use published PDFs and made-up bad photos. Stamps, folds, handwriting and receipts of banks were not tested.
- **Specific Questions for SSRA Domestic Tax & Legal:**
  1. Which five kinds of papers do visitors bring most often?
  2. Can SSRA give about 200 of them with names and numbers replaced, and on which legal basis?
  3. How many silent mistakes are acceptable? We propose at most 0.5 % of the numbers on clean pages and 1 % on bad photos.

### OQ-030 — Document Reading as a Tool of the Assistant
- **Blocks:** any tool `documents.*` ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)).
- **Context:** A tool needs a risk tier in `ai/policies/risk-tiers.yaml`, which only SSRA gives. A model would then see values from a document that a stranger wrote.
- **Specific Questions for SSRA AI Governance & SecOps:**
  1. Is such a tool wanted? The [sketch](./ai-governance/document-reading-future-concerns.md#a-sketch-for-a-tool-if-ssra-wants-one) shows what it would do.
  2. In which tier, without and with a link to a taxpayer?

### OQ-031 — Keeping Documents
- **Blocks:** officers who work with readings, together with OQ-014 ([ADR-058](./adr/0058-documents-read-on-our-own-computers.md)).
- **Context:** Today a document is read and forgotten. A decision of an officer that rests on a document may have to be explained later.
- **Specific Questions for SSRA Legal, SecOps & Internal Audit:**
  1. May SSRA keep the reading (values, doubts, versions, digest) with a case, and for how long (OQ-009)?
  2. May it keep the document itself, and who may look at it?

### OQ-032 — Limits for One Person
- **Blocks:** personal tools in production, together with the connectors of SSRA ([ADR-067](./adr/0067-policy-decides-what-a-skill-may-use.md)).
- **Context:** The gateway counts the personal reads and the actions of one person in the last ten minutes. Nobody has measured yet how many a real taxpayer or an agent of several companies needs.
- **Specific Questions for SSRA SecOps & Domestic Tax:**
  1. Are 40 personal reads and 5 actions in ten minutes right for one person?
  2. Does a tax agent need other limits than a taxpayer?
