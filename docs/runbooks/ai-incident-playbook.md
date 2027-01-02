# SSRA Assist — AI Incident Playbook & Severity Matrix (`docs/runbooks/ai-incident-playbook.md`)

**Status:** v2.0 (Docker Compose 2026 Standardization)  
**Date:** 2026-10-17  
**References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 12.3, 12.5, 13, 16

---

## 1. AI & Security Incident Severity Matrix (`SEV-1` to `SEV-4`)

| Severity | Trigger Condition | Target Response / Containment SLA | Mandatory Immediate Action |
|---|---|---|---|
| **SEV-1 (Critical)** | Any cross-taxpayer PII/TIN leakage; any unverified payment account output; `audit_events` hash-chain integrity failure; active supply-chain compromise | **≤ 15 minutes** | 1. Use the separately approved SSRA incident procedure to isolate or stop affected services; the reference runtime's in-process `set_kill_switches(...)` and staff API are not production controls.<br>2. Revoke affected credentials through the approved identity/secret-management procedure.<br>3. Notify SSRA CISO/SecOps, Legal, and Commissioner General. |
| **SEV-2 (High)** | Repeated `numeric_provenance` guardrail triggers; suspected faulty `KnowledgeSnapshot`; upstream e-Tax adapter authentication failure | **≤ 30 minutes** | 1. Keep content publication and rollback on hold; `/v1/knowledge-admin/*` is disabled with 403 until OQ-014/OQ-015 are closed.<br>2. Open an authorized incident ticket and run `task eval` on the reference build. |
| **SEV-3 (Medium)** | Sovereign GPU container degradation (TTFT p95 > 1.5s); analytics drift status unavailable while OQ-013 is open | **≤ 2 hours** | 1. Use approved infrastructure/model telemetry for service health; `/v1/analytics/drift-monitors` is intentionally 503 and is not a live monitor.<br>2. Route low-confidence intents through the SSRA-approved staff process; the console preview is not an operational inbox. |
| **SEV-4 (Low)** | New content gap identified in `out_of_scope` / abstention logs; minor UI layout issue | **Next business day (`Africa/Juba`)** | 1. Log content gap for SSRA Policy/Legal team to author a new `KnowledgeSnapshot` draft. |

---

## 2. Change Advisory Review Checklist (Prompts, Models, Knowledge)

No change to `ai/prompts/`, `ai/policies/`, `ai/routing/`, or `knowledge/` may be promoted to production without:
1. Codeowners sign-off from SSRA Legal (for knowledge/`TaxFact` changes) and SSRA SecOps (for policy/routing changes);
2. Passing `task lint`, `task test`, and the full 600-item `task eval` + `ASI01`–`ASI10` red-team suite;
3. Verified recovery and rollback controls in the SSRA-approved operational system. Local feature-flag and snapshot workflow helpers are reference-only; their HTTP control routes return 403.

---

## 3. Reconstruct an Incident from the Audit Log

The runtime writes its audit log to the file that `SSRA_AUDIT_LOG_PATH` names. The Compose stacks keep it in `/var/lib/ssra-audit` on a named volume ([ADR-047](../adr/0047-truthful-replies-and-a-readable-audit-log.md)). The demo Space keeps its log in memory only. Copy the file, then verify the copy as the [DR runbook](./dr-restore-drill.md) shows. Work on the copy.

Each line is one event, in JSON. `resource` names the conversation (`thread://...`), `at` the time, and `on_behalf_of` the subject, where one is recorded. The log holds no message text.

| Question | Action | Fields of `payload` |
|---|---|---|
| What did a turn do? | `conversation.turn.egress` | `channel`, `locale`, `intent`, `tier`, `policy_decision`, `tools`, `artifact_ids`, `citation_ids`, `abstained`, `is_receipt` (a confirmed action, so `citation_ids` is empty) |
| What did the person ask for, and what stayed open? | each event of a turn | `plan_trace`: `plan` (goals, steps, refusals), `digest`, `steps` (how each ended, its calls and `artifact_ids`), `verdict` (`status`, `open_goals`, `faults`, `is_cut`), `limits` ([ADR-060](../adr/0060-an-answer-says-what-was-not-done.md)). It is `null` after a fixed reply and after a stop by the input guard, and `conversation.turn.safe_mode_egress` does not have it: in these cases there was no plan |
| Which plan did a confirmed write belong to? | the events of the write, before and after it | `approved_step`: `plan_digest` (the same as `plan_trace.digest` of the turn that showed the card), `step_id`, `policy_version` ([ADR-062](../adr/0062-each-tool-call-belongs-to-a-step-of-the-plan.md)) |
| Did a guard stop it, and why? | `conversation.turn.egress` | `stopped_by`, `safety_flags` |
| Which versions answered? | `conversation.turn.egress` | `knowledge_snapshot`, `knowledge_snapshot_checksum`, `prompt_version`, `generation`, `retrieval`, `trace_id`. The checksum is `checksum_sha256` in `knowledge/snapshot-manifest-2026.10.1.json`, so `git log -S` with it finds the files. It is empty if the turn searched nothing, or if the files were not the published ones |
| Was a turn answered in safe mode or from the cache? | `conversation.turn.safe_mode_egress`, `conversation.turn.cache_hit_egress` | `reason` (safe mode), `citation_ids` and `knowledge_snapshot_checksum` (cache) |
| Did the message name a web address that SSRA does not publish? | `conversation.turn.egress`, `conversation.turn.safe_mode_egress`, `conversation.turn.cache_hit_egress` | `names_foreign_address`. The address itself is not in the log. The field says what the finder saw, and it misses some forms and can take a typing mistake for an address. It does not say that the person read the note: an answer that warned already has none, and a long answer, a card or a short message can have no room. Read the text of the recorded answer for that ([ADR-069](../adr/0069-a-note-about-a-web-address-that-ssra-does-not-publish.md)) |
| Was a request refused? | `conversation.turn.refused`, or `identity.access.refused` for memory and records | `error_code`, `status_code`, `stage`, `reason_code` ([meaning of the identity codes](./reference-mode-readiness.md#proof-of-identity)) |
| Was a conversation deleted, or a deletion refused? | `conversation.thread.forgotten`, `conversation.thread.forget_refused` | `replay_record_count`, `reason_code` |
| Was something stopped or started again? | `service.stops.changed` | `stopped` (who, when and why), `service_level`, `is_known` |
| Was a caller limited after repeated refusals? | `conversation.caller.limited` | `reason_code` (`blocked_message` or `refused_lookup`), `quiet_seconds` |
| Did a tool write, and with what result? | `tool.write.intent`, then `tool.write.outcome` | `server`, `tool`, `tier`, `confirmation_ref`, `intent_event_id`, `status` (of the call), `result_status` (of the tool, for example `NOT_SAVED_NOT_FORWARDED`), `record_id` |

- `GOAL_HIJACK_PAYMENT_DIVERSION` as the only reason in `safety_flags` is often a person who reports a fraud. The reply was the official warning ([ADR-065](../adr/0065-fraud-questions-and-sections-that-open.md)).
- The application log line `cited_section_missing` names the section (`section`) that a warning, HELP or a menu cites, and the error (`error`). The text was given without a citation.
  - With `error=SSRAError`, this section is not published today. Look at its source document first, because all sections of a document end with it. Then publish what has ended again. Change a name in `services/agent-runtime/src/ssra_runtime/legal_sections.py` only if the section has a new one.
  - With any other error, change no name. Check that the files of the collection can be read, and that the entry of this section is complete, for example that it has a `url`.
  - In both cases, other sections can be affected too: this line appears only when somebody gets a text that cites the section. To check all of them, run `services/agent-runtime/tests/test_cited_sections.py`.
- An estimate without its section is refused with `NOT_FOUND`. If the message asked for more, the log line `part_without_answer` names the intent, and the other answers were given.
- An intent without an outcome means that the result of the call is not recorded. Check the record with the owner of the tool.
- The application log line `audit_event_recorded` carries the egress payload as `audit_payload`, with `audit_event_id` and `audit_event_hash`.
- Search the application log for `audit_event_not_recorded`. It marks an event that could not be stored.
