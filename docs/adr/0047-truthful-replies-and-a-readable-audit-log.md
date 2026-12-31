# ADR-047: Truthful Replies and a Readable Audit Log

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (the compose mode and the audit log), SSRA Assist engineering
- **Reversal Cost:** Medium. The mode and the texts are easy to change back. An audit file with payloads needs this version of the code, or a later one, to read it.
- **Linked Open Questions:** `OQ-004`, `OQ-008`, `OQ-010`, `OQ-018`
- **References:** [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md), [ADR-034](./0034-sunflower-gguf-primary-and-cpu-runtime.md), [ADR-035](./0035-sunflower-gguf-rd-space-serving.md), [ADR-042](./0042-unclear-questions-scam-signs-and-officer-requests.md), [ADR-043](./0043-deleting-conversations-and-masking-names.md), [ADR-049](./0049-one-catalogue-for-all-settings.md)

---

## 1. Problem Statement

1. A model can change the meaning of a source when it words it again. A check of words cannot prove that the meaning is kept.
2. The audit log has to tell a person what happened, and it must not hold the text of a message.
3. No queue for officers exists (OQ-010). A reply must not promise what the service cannot do.

## 2. Options Considered

**Wording of answers**

1. Build a rule for the scope of a negation. Not chosen: it is one more check of words.
2. Keep the checks and the mode on. Not chosen.
3. **Switch the mode off.** Chosen.

**Audit log**

1. Keep the digest only. Not chosen: a digest shows that a record did not change, not what it said.
2. Store the full message. Not chosen: the audit events stay after a person deletes a conversation (ADR-043).
3. **Store a redacted payload.** Chosen.

**Officers**

1. Keep the wording. Not chosen.
2. Build a queue now. Not chosen: SSRA has not defined its queues or hours.
3. **Say what is true.** Chosen.

## 3. Decision

### 3.1 Wording of answers

- `SSRA_LLM_COMPOSE_MODE` is `off` in every image, template and Compose default. This includes the `space-rd` image. The public demo shows passages from the cited sources word for word.
- Everything else in that image stays. It loads and serves the Sunflower GGUF model, and it runs the speech models.
- `tools/verify_supply_chain_and_signatures.py` fails when an image target sets another value.
- An operator can still switch the mode on. `nodes/llm_compose.py` then checks the wording of a model. In English and Arabic it now also rejects a reply that drops a negation of the source (`DROPPED_NEGATION`), opens with a yes or no that the source does not give (`UNSUPPORTED_ANSWER_WORD`), or has no content words (`NO_CONTENT_WORDS`). It rejects a web address without `http` that is neither in the source nor on an official host (`UNTRACED_URL`). When a reply opens with "No,", that word counts as the answer to a question and not as the negation of its sentence. A reply that leaves out the "No," of the source is still rejected as a dropped negation.
- These are checks of words. They do not replace the decision to keep the mode off.

### 3.2 Audit log

- An event stores its payload, redacted. The digest covers exactly the stored payload. `verify_integrity` checks both, and it notices a removed payload.
- A value under a key for free text, a name or a secret is stored as `[OMITTED]`. TINs, phone numbers, emails, tokens and introduced names in other values are masked. Not every name is recognised (ADR-043), so callers pass ids and codes, not sentences.
- The thread id of a message by SMS or WhatsApp holds a keyed hash of the sender, not the number. A plain hash would not do, because somebody can try all numbers. A TIN or a phone number inside another id is masked in the event.
- `conversation.turn.egress` also holds the guard that stopped the turn, the codes of the safety flags and the names of the tools used. The log line `audit_event_recorded` carries the same payload as `audit_payload`.
- New events: `conversation.turn.refused`, `conversation.thread.forgotten`, `conversation.thread.forget_refused`, `tool.write.intent` before a `T2` or `T3` tool writes, and `tool.write.outcome` after it. The outcome holds the status of the call and the status that the tool gave. If the intent cannot be stored, the tool does not run and the caller gets 503.
- `SSRA_AUDIT_LOG_PATH` names the file. The Compose stacks keep it in `/var/lib/ssra-audit` on a named volume. In production, the runtime and `agentgateway` each have their own volume, because two processes must never append to one hash chain. Production start-up refuses to run without the path.
- The demo Space keeps its log in memory, and the log ends with the process.
- The image targets set `LOG_FORMAT=json`. The base Compose stack defaults to `json`.

### 3.3 Access to a conversation

- A conversation that is tied to a taxpayer opens only for a request that names that taxpayer. A request with no subject or another subject gets 403 before anything is read. This also holds when only the replay records still hold the tie.
- The caller is checked again before each write. When a taxpayer ties a conversation while an anonymous turn of it runs, that turn changes nothing and ends with 403.
- The refusal is recorded without either subject, also when the route refuses the request because its header names another subject. A conversation that was never tied works as before.

### 3.4 Officers

- The replies, the menus, the calls and the public page promise no transfer, no callback and no office hours. They say that an officer has to decide, that this assistant cannot pass the request on yet, and that SSRA can be reached through https://etax.nra.gov.ss/.
- The rules for raising a handoff ticket did not change.
- An appointment and a case say that they exist in this assistant only. A scam report says that it was not saved. All three say that SSRA has not received them, and the request to confirm says so first, so that an SMS never cuts that off.
- `STOP` says that this chat sends no notifications. It says nothing about storage, because the channel gateway stores the wish of a sender by SMS or WhatsApp. A reply by SMS that speaks of an officer always keeps the contact sentence. "How to contact SSRA", which the page and the call button send, is answered with that sentence. USSD option 0 says how to contact SSRA. Option 9 shows the link and says that SMS is not available yet. A call says "To hear how to reach an SSRA officer, press 0." After that notice the caller can ask on, because nobody takes the call over. A spoken answer never cuts off the contact.
- New Arabic and Juba Arabic wording waits for a native speaker (OQ-008). Dinka, Nuer, Bari, Zande and Shilluk show the English sentence instead of an unreviewed promise.

### 3.5 Phone numbers

A phone number written with dots is masked like all others, and the output guard stops an answer that holds one.

## 4. Consequences

- A knowledge answer in the demo reads like its source, not like a conversation.
- Deleting a conversation still removes its text, state and replay records, also for a question that arrives later (ADR-043). Its audit events stay. That is why they hold no text.
- A file written before this change has no payloads. It still loads and verifies. An earlier version of the code cannot read a file with payloads.
- The audit volumes are part of backup and restore ([DR runbook](../runbooks/dr-restore-drill.md)).
- A person who needs an officer has to contact SSRA. SSRA has to define its queues and hours before a text may promise more (OQ-010).

## 5. Confirmation

- `libs/ssra_security/tests/test_audit_payload.py`, `test_audit_volume_owner.py`, `test_demo_image_and_audit_path.py`: the stored payload and its verification, the owner of the volume, the demo image and the audit path.
- `services/agent-runtime/tests/test_llm_wording_checks.py`: the new reasons for rejecting a reply.
- `services/agent-runtime/tests/test_audit_egress_payload.py`, `test_audit_coverage.py`: what the events hold and when they are written. `services/channel-gateway/tests/test_channel_gateway.py`: the thread id without the number.
- `services/agent-runtime/tests/test_thread_access.py`: access to a tied conversation, also while another turn runs, and the event of a request that the route refuses.
- `services/agent-runtime/tests/test_true_words.py`: the texts about officers, and a call that goes on after the notice.
