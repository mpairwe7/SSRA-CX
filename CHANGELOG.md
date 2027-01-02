# Changelog

## 2027-01-02

- Word files (`.docx`) and text files, CSV among them, are read (ADR-063). "Summarise the document" gets the title, the headings, and the most important amounts and dates, word for word. No language model sees the file.
- New values in the document API: the kinds `docx` and `text`, the problem `unreadable_word_file`, the advice `pictures_not_read`, and `is_heading` in a quote. `POST /v1/documents/ask` also takes only `null`s and says whom the question was for.
- A later question about a tax that no attached file names goes to SSRA alone. Before, unrelated rows of the file came first.
- Files in the chat are easier to work with (ADR-064). A file can be dropped or pasted anywhere on the page, shows its whole type and a small picture, and offers three questions for one press. Rows of one page stand together in the answer.
- A question about a file that cannot be read is no longer sent to SSRA. The answer says why the file cannot be read and what to do. Questions about tax are answered as before.
- An open page says when there is a newer one, and waits until the visitor reloads it. Each answer of the web server has `X-SSRA-Page-Version`.
- `POST /api/documents/check` refuses requests of another origin, as `/api/documents/ask` does.
- A message can ask for several things, and each one gets its part of the answer (ADR-060). What was not done is named with the reason. Before, the answer was silent about it.
- "Connect me to an officer", "call me back" and similar sentences are understood in English, Arabic and Juba Arabic. The assistant still cannot pass a request on, and says how to contact SSRA.
- `outcome_verified` in the answer of `POST /v1/turns` can be `null`: when there was nothing to verify, when a card waits for the person, or when an officer has to decide. It is `true` only if everything that was asked is done. `verdict` is new and lists what stayed open.
- The envelope for an officer has version 3.0, with the goals, their state and the evidence. `subject_ref_masked` refuses a value that is not masked. `Plan` left `ssra_core`, and the runtime has its own.
- The audit events of a turn have `plan_trace`. The goal outcome `partly_resolved` is new in spans. Token numbers that nobody counted are left out, where there was an estimate before.
- `tax-facts.list_tax_facts` takes `keys`, up to 25 in one call. Update the tool gateway before the runtime or together with it.
- The tool gateway refuses a call that belongs to no plan of a turn, and counts the calls of a plan for all its processes (ADR-062). **Update the gateway and the runtime together.** In reference mode, `SSRA_STEP_GRANTS=observe` only counts such calls, and this is the default there.
- The parts of a message share its time. A confirmation card that was shown before a change of the policy has to be confirmed again.
- The audit events of a turn have `knowledge_snapshot_checksum` next to the version, and `knowledge.search_knowledge` returns `snapshot_checksum`. Update the tool gateway and the runtime together.
- A question in English is no longer answered with the Juba Arabic version of a section. Questions in Arabic that say "tax number" without "TIN" get the section about registration.

## 2027-01-01

- SSRA Assist can read PDF files and photos on our own computers and show what it read, with a doubt at each number that may be wrong (ADR-058). It is off, except in the public R&D demo (next line). The [runbook](docs/runbooks/document-reading.md) shows how to switch it on, and production also needs SSRA's approval and a ClamAV server.
- The public R&D demo reads documents, for evaluation (ADR-059): two pages of each, without a malware scan. Do not use real papers of taxpayers. `SSRA_DOCUMENT_READING=off` in the settings of the Space closes it.
- Visitors can ask about attached files in the chat, also about several at once (ADR-061). The answer shows printed rows with their page, apart from the answer of SSRA Assist. It does not explain or translate a file. It is open wherever document reading is, and the same switch closes it.
- `POST /v1/documents/ask` is new. `POST /v1/documents/check` also returns `sealed_text`, which only the process that read the file can open, for 60 minutes.
- A long answer on a phone now begins at its first words. Before, the page showed its end.
- A message that scrolled out of view keeps its height. Before, the answer in view could jump up when an older message left the screen.
- The admin dashboard has two real switches, for attachments and for document reading. They work at once for all visitors of the demo and last until the next restart. Production has no staff sign-in yet, so they are closed there.
- The process that opens a document can no longer open files, connect, start programs, or stop other services. The reader needs Linux on x86-64 or 64-bit ARM and does not start elsewhere.
- `GET /v1/documents/capability` and `POST /v1/documents/check` are new. The two document routes under `/v1/identity-link/` are deprecated and still answer 503.
- `infra/compose/docker-compose.documents.yml` adds the reader to a stack. It needs two new secrets and the model files, which `tools/fetch_document_models.py` downloads. In production, `infra/compose/docker-compose.documents.prod.yml` follows it, and the reader needs a certificate.
- The entrance accepts files of up to 11 MiB at `/api/documents/check` only. Its memory for waiting uploads grows from 32 to 256 MB.
- ONNX Runtime no longer reports its use to Microsoft. Version 1.32.0 does so by default, and the images of the demo and of the voice had it. Whoever runs one of them with other settings has to keep `ORT_DISABLE_TELEMETRY=1`.
- `knowledge/corpus/pdfs/pdf-manifest.json` names the pages that are pictures, and files that are the same. `extraction_mode` has the new value `MIXED_OCR_REQUIRED`.
- The second voice of the public demo has a smaller decoder (ADR-056). On a laptop a reply of 340 characters took 12.9 s instead of 19.7 s, and a speech recogniser understood all 90 English test takes, as before. On the demo it took 12.4 to 20.4 s instead of 25 to 33 s (34 requests after two deployments). Where a long sentence is cut, the voice repeated words in about one of six takes. With the fix, none of 126 takes did.
- A signed channel message has to state its time in `X-Hub-Timestamp`, and the signature covers it. Before, a message without a time passed, and a recorded one could be sent again. `verify_webhook_hmac` always needs `timestamp_header`, and `require_timestamp` is gone.
- `task switches` stops a tool, a channel or a model in a running stack, without a restart (ADR-055). After an installation outside reference mode, run its `confirm` once. Until then only public answers work.
- Production needs a new access list for Valkey and certificates in the folder `switches`. The templates of the OpenBao agent have both. The operator makes the file `valkey_operator_password`, and its hash belongs into the field `operator_password_sha256` of `secret/data/ssra/prod/valkey`.
- Prometheus and Alertmanager start with the production stack, also without `--profile observability`.
- Model calls have a daily limit for all gateway processes together, and one for each conversation. Outside reference mode, `SSRA_LLM_INPUT_COST_PER_1K_USD` and `SSRA_LLM_OUTPUT_COST_PER_1K_USD` have to be set when a model is used. `0` is allowed.
- After 5 blocked messages, 10 refused look-ups or a mixture (a blocked message counts twice) without a quiet hour in between, an account gets no personal data until an hour after the last one. General questions still work.
- `SSRA_REDIS_URL` is gone. Use `SSRA_VALKEY_URL`.
- The production entrance speaks TLS 1.3 on port 8443 and does not start without `tls.crt` and `tls.key` in the folder of `SSRA_EDGE_TLS_DIR` (ADR-057). `SSRA_EDGE_TLS_ADDRESS` chooses the address. Its default is this computer only.
- Plain HTTP of the entrance moves from port 8443 to 8088. Change `SSRA_EDGE_PORT` in an existing `.env` file.
- Behind a load balancer, name it in the file of `SSRA_EDGE_TRUSTED_PROXIES_FILE`. Without that, all visitors share the limits of one.
- The base and production stacks have six networks instead of one for all. With Docker, the ports of Keycloak (8080, 9000) and the core API (8000) no longer open on the computer. Use `docker compose exec`. Before the update, take the stack down once, without `-v`. For the local stack that is `task down`, and for production `docker compose --env-file .env.production -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile '*' down`. Later Compose no longer knows the old network, and only `docker network rm ssra-cx_sovereign_internal_net` (or `podman network rm`) removes it. Keycloak has no way out any more. Nothing needs one until people sign in through it.
- A new port or a new connection between services needs a line in `infra/security/listeners.yaml`.
- Outside reference mode, a request acts for a taxpayer only with a signed identity token. Claims in the body or in `X-SSRA-Subject-Ref` alone get 401 (ADR-051).
- In production, tool calls go through the gateway only. It checks the identity token itself and asks each client for a certificate. Prometheus needs one too, in the folder `prometheus` of `SSRA_PKI_DIR`. The secret `SSRA_TOKEN_EXCHANGE_SECRET` belongs to the gateway only.
- An address of the gateway in a production `.env` file has to start with `https://`.
- A step-up action needs a sign-in of the last 5 minutes. Before, the age of the sign-in was not known.
- Production needs `SSRA_VALKEY_URL` and does not start without it.
- The card for a confirmation names everything that will be sent (ADR-052). A confirmation counts only in the conversation in which it was given, also for the tool itself.
- A request with two parts, such as "check my balance and open a case", now shows the card for the second part. Before, it was prepared without a card.
- `notifications.send_template_message` takes `channel` and no longer takes `consent_verified`. It looks the consent up itself and answers 503 in production until SSRA has a record of consents (OQ-009).
- A payment receipt is shown only to the taxpayer who paid. The consent and preference routes of the Core API need an identity token of the same taxpayer when a key file is set.
- The base and production stacks use images of PostgreSQL, Valkey, NATS and Keycloak that exist. Four of the pinned ones did not, so these stacks could not start (ADR-053). `task images:check` asks the registries.
- Keycloak accepts the realm files. The national identity provider is switched off until SSRA names its addresses (OQ-005).
- The data services of the production stack start (ADR-054). PostgreSQL asks every client that comes over the network for a certificate, so the folder `keycloak` of `SSRA_PKI_DIR` needs `client.crt` and `client.key`, with the key in the PKCS #8 form.
- The folder for the secrets has to belong to group 10001 before the OpenBao agent writes into it. The runbook has the command, and `tools/configure.py check --target production` names files that a service cannot read.
- `task stack:drill` starts the production data services with synthetic certificates, checks them and removes them again. CI does the same with Docker.

## 2026-12-31

- The second voice of the public demo is clearer. It no longer says "50th" for "15th" (ADR-050). A reply is also no longer lost when one piece of it does not end.
- The public demo counts its request limits for each visitor (OQ-027).
- The public demo shows passages from the cited sources word for word. The model is still loaded, but it no longer words the answers (ADR-047).
- The assistant no longer offers an officer, a callback or office hours, because SSRA has no queue for them yet (OQ-010). It says that an officer has to decide, that it cannot pass the request on, and how to contact SSRA. A scam report, an appointment and a case say that SSRA has not received them, and a scam report also says that it was not saved. The new Arabic wording still needs a native speaker (OQ-008).
- The audit log keeps what was decided, without message text: the guard that stopped a turn, the tools used, refused turns, deletions, and an event before and after each write. If the event before a write cannot be stored, the write does not happen.
- Production needs `SSRA_AUDIT_LOG_PATH` and does not start without it. The Compose stacks keep the file on a named volume. An earlier version cannot read an audit log that this version wrote.
- A conversation that is tied to a taxpayer opens only for a request that names that taxpayer. Any other request gets 403. An anonymous turn that still runs when a taxpayer ties the conversation gets 403 too and changes nothing.
- After a caller presses 0 or asks for an officer, the call goes on: the next question is answered.
- The channel gateway makes the thread id of a message from a keyed hash of the sender. Conversations by SMS and WhatsApp that began before the update do not continue.
- A phone number written with dots, such as `211.912.345.678`, is masked and stopped like any other.
- `LOG_FORMAT=json` is the default in the images and the base stack. The channel gateway follows it too.
- The web server limits how many questions, voice requests, sign-ins, deletions and feedback one visitor can send in a short time (ADR-048). For questions and voice, the chat page asks in English, Juba Arabic or Arabic to wait. `SSRA_LIMIT_*` changes the numbers.
- `/api/turns`, `/api/chat/stream`, `/api/conversations/forget` and `/v1/analytics/feedback` accept only `application/json` and refuse a browser request from another site. The sign-in routes of the reference realm refuse it too.
- A call in which nobody speaks ends after 2 minutes. The local speech recognition takes recordings of up to 20 seconds (`SSRA_ASR_MAX_AUDIO_SECONDS`).
- `/api/voice/status` returns only `speech_engines` and `local_health`.
- Requests to `/mcp` need `"jsonrpc": "2.0"` and a `method`. `elicitation/create` and `tasks/*` need a verified token, and a form schema may not hold `pattern`.
- In reference mode, keys that are not configured are random for each process. Set the same secret at both ends if separate processes must check each other's tokens or webhooks.
- The GPU stack opens ports 3032 and 8083 on this computer only. An ngrok agent on the same computer still reaches them.
- The edge passes on only the `ssra` realm, and under `/v1/` only feedback and the channel routes.
- All settings are listed in `infra/config/settings.yaml`. `task settings:init` writes a `.env` with random passwords, and `task settings:check` names what is wrong in a settings file before a start (ADR-049).
- The local template leaves the cloud speech off. Set `FLAG_CLOUDFLARE_FALLBACK=true` to use it as before.
- Developers can hand a change with several parts to `/orchestrate-changes` in Claude Code (ADR-046).
- `tools/eval_retrieval.py --decisions` compares the optional decision check with the current ranking on labelled synthetic questions.
- `tools/build_language_review_sheet.py` writes the Arabic and Juba Arabic texts into one sheet for a native speaker.
- Dinka readers get the calming sentence in English. The Dinka version held letters of other scripts and was never reviewed.
- Images are published, signed and deployed from `landwind22/SSRA-CX` (ADR-045). Signatures of new images carry that identity.
- Deleting a conversation, clearing it, clearing all of them, or signing out now also deletes the server's copy. If that fails, the page says so and tries again while it is open (ADR-043).
- Names that a message introduces, such as "my name is …", are masked in logs and in what goes to a model. About half of all names are found. What an officer receives keeps the names.
- `/api/turns` and `/api/chat/stream` accept only thread ids that start with `thr_web_`. Leave `thread_id` out to start a new conversation.
- A question that does not say it is about tax, such as "How do I open a bank account?", no longer gets a plain tax answer. The assistant asks what is meant, or opens with "If your question is about tax or customs in South Sudan" (ADR-042).
- Scam warnings work in Arabic and Juba Arabic, and in many more English wordings. The warning, the referral to an officer and the "no answer" texts now exist in Arabic. A native speaker still has to review them (OQ-008).
- A message that asks if a web address is real, or wants to log in to one, gets that address checked against the official list.
- "What is a penalty waiver?" no longer goes to an officer. The assistant asks if it is about tax, and answers "What does a tax penalty waiver mean?". "Lower the penalty please" goes to an officer.
- The customs duty estimate appears as a card with its warning that the figures are samples.
- "Section 49" in a source no longer supports "49 years" in a model reply.
- Everyday questions find the right section more often. Tax topics are now data in `knowledge/ontology/tax-topics.jsonld` (ADR-041).
- Questions about topics without an approved source, such as the sales tax rate, now abstain and offer an officer.
- Added an optional check of retrieved sections by a typed decision model (Jev). It is off by default and not approved for production (OQ-004, OQ-026).
- Calculators ask for a missing amount. They no longer assume one, and they no longer take a figure from an unrelated message.
- A message or call that claims to come from SSRA is never confirmed as official, because a sender name can be forged. "Verify sender SSRA" still confirms the name. The warning now says that the sender cannot be confirmed, not that the address is unknown.
- "What is the official SSRA phone number?" gets the contact details, not a scam warning.
- After an estimate or a request for an amount, a usual reply such as "it's 800,000 SSP" or "they pay me 800,000 SSP" gives the estimate.
- A bare reply such as "500" answers a request for an amount. A request for PAYE together with withholding tax or customs duty asks for each missing amount in turn and then does every calculation. A salary with cents, such as `1000.25 SSP`, is no longer taken for a tariff code. The same figure given for a month and for a year is asked again.
- `.5 million SSP` is read as 500,000 SSP. An amount of more than 15 digits is asked again.
- Only the exact name `TSA-ETAX-BANK` is confirmed as the official account. A longer name that contains it is not.
- Refund, waiver and dispute requests go to a person. "Refund policy?" and "Refund form?" are answered as questions. Questions about another country's tax are refused as out of scope.
- A conversation deleted in one browser tab stays deleted when an answer arrives in another tab, and that answer is not read aloud and does not change the page language. When two tabs ask in the same conversation, both answers are kept. Signing out also clears a question typed in the call dialog.
- A round amount of 9 to 12 digits beside a currency, such as `100000000 SSP`, is no longer masked as a TIN. Any other number of that length stays masked, and so is one that a TIN or identity label names. After a word such as account, permit or passport, a figure in groups stays readable only when it is round, such as `1 250 000 SSP`. Write a large amount that is not round with commas: `123,456,789 SSP`.
- Text that is not valid Unicode is refused with a 4xx answer.
- Messages longer than 4,096 characters are refused with 413.
- `POST /v1/field-officer/assist` answers 403 until staff sign-in is approved (OQ-014), and `auth_level` was removed from its request.
- The production start-up checks now run unless `SSRA_RUNTIME_MODE=reference`. Before, they ran only when `SSRA_ENV` or `APP_ENV` was `production`. [Required secrets](docs/runbooks/reference-mode-readiness.md#start-up-secrets).
- Developers need `uv` 0.13.7.
- Dependabot opens one pull request per base image and one for all CI actions. `main` refuses force pushes and deletion (ADR-044).

## 2026-12-15

- Closed OQ-020 based on the project owner's Colab conversion attestation and the upstream Apache-2.0 model card. Added an explicitly labeled R&D Space image that serves the GGUF as the default TTT model in reference mode; OQ-018 continues to block production use.
- Set the supplied Sunflower Q4_K_M GGUF as the primary local/reference TTT artifact, pinned to an immutable Hugging Face commit and SHA-256.
- Replaced the CPU Transformers/Torch/bitsandbytes model server with a multi-stage llama.cpp b12464 runtime. The TTT images no longer carry CUDA, cuDNN, NCCL, Triton, Transformers, bitsandbytes, torchvision, or Pillow model dependencies.
- Added an explicit Space image target that can embed the model for local/reference use. The default Space image excludes it and leaves inference disabled; production Compose does not start this model until OQ-018/OQ-020 and evaluation gates are resolved.
- Recorded that the GGUF's source lineage, license, redistribution rights, and model-specific evaluation are unverified. The prior bnb checkpoint's license resolution does not cover this file.
