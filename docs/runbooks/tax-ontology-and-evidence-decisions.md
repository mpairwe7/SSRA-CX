# Runbook: Tax Ontology and Evidence Decisions

**Decisions:** [ADR-041](../adr/0041-tax-topic-ontology-and-typed-evidence-decisions.md), [ADR-042](../adr/0042-unclear-questions-scam-signs-and-officer-requests.md)

## Change a topic or a label

1. Edit `knowledge/ontology/tax-topics.jsonld`.
   - Official names go in `prefLabel` or `altLabel`. They match when their words stand together and in order. Words people type go in `hiddenLabel`. They count only in a question that also has a word from `questionContext`, or an official name.
   - Copy a phrase to `specificLabel` only if it cannot mean anything but this tax topic. "Penalty" has other meanings; "withhold tax" does not. Pair a word with two meanings with one that settles it: "customs goods", not "customs".
   - Never write a rate, a deadline or a rule in a label.
   - Do not add Arabic or Juba Arabic display names. They belong in `ai/termbase/glossary.yaml` after review (OQ-008).
   - For a topic with no approved source, set `evidencedBy` to `[]`.
2. When a new corpus section is published, add its `section_anchor` to a topic. A test fails until every section has one. When a section gets a new name or an end date, look for it in `services/agent-runtime/src/ssra_runtime/legal_sections.py` too: fixed answers cite it from there, and `test_cited_sections.py` fails until it fits ([ADR-065](../adr/0065-fraud-questions-and-sections-that-open.md)).
3. Measure: `SSRA_RUNTIME_MODE=reference uv run python tools/eval_retrieval.py`. Look at misses in the `dev` half only. Do not read the `test` questions, or they stop measuring anything.
4. Raise `version` in the file and run `task gen` to sign the new manifest.
5. Run `uv run pytest evals/suites/test_tax_ontology_retrieval.py`. It fails when the manifest is older than the file.

If the knowledge server does not start and the error names an ontology topic, the file was refused. The message says which rule it broke. Restore the last good file.

If the error says that knowledge files differ from the published manifest, someone changed the ontology, the corpus, the source list or the glossary without `task gen`. Compare the four files with the released commit before you sign them again. Reference mode does not make this check.

## A genuine question is refused as unclear

The reply says "I am not sure that your question is about tax or customs". The answer card has the reason `SUBJECT_UNCLEAR`, and `retrieval_diagnostics.subject_unclear` is true.

1. If the question uses a word that belongs to tax, add the word to `questionContext` in its language. If it uses a phrase that can only mean this tax topic, add the phrase to `specificLabel`. A phrase in `hiddenLabel` does not help here: it counts only beside a tax word. If the phrase has other meanings, such as "late return", leave the question as it is. The assistant should ask what is meant.
2. Do not lower the two score limits in `adapters.py` for one question. They were measured on 101 questions.
3. Run `uv run pytest evals/suites/test_tax_ontology_retrieval.py evals/suites/test_message_recognition.py`.

## Turn on evidence decisions

The check is off. Turn it on in this order.

1. **Approval.** For production, OQ-004 and OQ-026 must be closed. Without that, only reference mode with synthetic or public questions is allowed. Tell users of a public demo that questions go to an outside service before you turn it on there.
2. **Gateway.** Set `SSRA_DECISION_UPSTREAM_URL` to a self-hosted server with the System One interface, for example `http://decision-model:8020/v1`. For the vendor's hosted API in reference mode, set `https://api.typesafe.ai/v1`, `SSRA_DECISION_ALLOW_HOSTED=1`, and the key in the file named by `SSRA_DECISION_UPSTREAM_API_KEY_FILE`.
3. **Runtime.** Set `SSRA_DECISION_GATEWAY_URL=http://agentgateway:8090/v1` and `SSRA_DECISION_MODE=shadow`.
4. **Try it on the labelled questions.** In a shell with the settings of step 3, run `SSRA_RUNTIME_MODE=reference uv run python tools/eval_retrieval.py --decisions`. It asks the English synthetic questions of the held-out and off-topic sets, once without and once with the decisions, and ends each half with one of these results:
   - `BETTER`: more questions are handled correctly, and chance is an unlikely reason (paired p below 0.05).
   - `NOT BETTER`: keep the check off.
   - `INCOMPLETE`: some calls got no decision. Correct the cause and run it again.

   The command enforces the decisions in its own process only. It does not measure how well the model finds instructions hidden in a section.
5. **Compare on real wording.** Read the runtime log lines that start with `evidence_decision_shadow`. `irrelevant_ids`, `injected_ids` and `answering_ids` show what would have changed. The line holds no question text. Label a sample by hand.
6. **Enforce** only when steps 4 and 5 are both better than the current ranking: `SSRA_DECISION_MODE=enforce`.

To stop at once, set `SSRA_DECISION_MODE=off` and restart the runtime.

## Settings

| Setting | Where | Default | Meaning |
|---|---|---|---|
| `SSRA_DECISION_MODE` | runtime | `off` | `off`, `shadow` or `enforce`; any other value is `off` |
| `SSRA_DECISION_GATEWAY_URL` | runtime | unset | agentgateway base URL; must be local or private |
| `SSRA_DECISION_TIMEOUT_SECONDS` | runtime | `2.5` | Whole-call limit, at most 4 |
| `SSRA_DECISION_LOCALES` | runtime | `en` | Comma-separated languages that may be sent |
| `SSRA_DECISION_UPSTREAM_URL` | gateway | unset | Decision server base URL |
| `SSRA_DECISION_MODEL` | gateway | `jev-1.16.0` | Exact model version; an answer from another version is refused |
| `SSRA_DECISION_UPSTREAM_API_KEY`, `SSRA_DECISION_UPSTREAM_API_KEY_FILE` | gateway | unset | Upstream key; use the file form. With a key, an upstream that is not `https` is refused with 403 |
| `SSRA_DECISION_ALLOW_HOSTED` | gateway | unset | `1` allows the vendor's hosted API, in reference mode only |

The hosted API counts toward the gateway's daily spend cap. A request whose reply is late, refused or unreadable counts as one token per byte sent. This is a cautious estimate, not the vendor's bill.

Compose passes every setting except the upstream key. Its network has no way out, so a hosted upstream also needs an override file of your own that adds an outbound network and mounts the key file.

## Symptoms

| Symptom | Meaning | Action |
|---|---|---|
| Gateway answers 403 "not approved outside reference mode" | Hosted API in production or sovereign mode | Use a self-hosted server, or close OQ-004 |
| Gateway answers 502, log `decision_upstream_error` | Timeout, bad reply, or another model version | Answers continue without the check. Verify `SSRA_DECISION_MODEL` and the server |
| Gateway answers 422 "A question with a long number is not sent" | The question may hold an account, phone or identity number | None. The runtime refuses the same questions before it calls |
| Runtime log `evidence_decision_misconfigured` | A decision setting is not usable, for example a public gateway address | Answers continue without the check. Correct `SSRA_DECISION_GATEWAY_URL` |
| Runtime log `evidence_decision_unavailable` | The gateway call failed or the breaker is open | None for users. Check the gateway log |
