# ADR-041: Tax Topic Ontology and Typed Evidence Decisions (Jev) in Retrieval

- **Status:** Accepted for the ontology. The decision model is built and switched off; production use waits for OQ-004. [ADR-042](./0042-unclear-questions-scam-signs-and-officer-requests.md) refines the off-topic rule.
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked for both on 2026-12-30), SSRA Assist engineering
- **Reversal Cost:** Low. The ontology is one data file and one module. The decision model is one setting.
- **Linked Open Questions:** `OQ-004`, `OQ-008`, `OQ-009`, `OQ-012`, `OQ-026`
- **References:** [ADR-004](./0004-mcp-2026-07-28-and-agentgateway-egress.md), [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md), [ADR-036](./0036-december-2026-rag-hybrid-crag-security-hardening.md), [runbook](../runbooks/tax-ontology-and-evidence-decisions.md)

---

## 1. Problem Statement

The retriever scored 89% on the golden question sets but had been tuned to their wording. On 86 answerable everyday questions, written by someone who had not seen the retriever, the right section came first for 35 to 44% of them. "How do I register for a TIN with NRA or SSRA?" did not return the TIN registration section at all.

Two causes were found:

1. Topic knowledge sat in a 340-line Python function of keyword lists and exclusions. It covered the words of the golden questions and could not be reviewed by a tax officer.
2. Nothing recorded which known topics the approved corpus does **not** cover. "What is the sales tax rate?" was answered with the e-Invoice section, which mentions sales tax once.

## 2. Options Considered

**Topic knowledge**

1. Extend the keyword function. Rejected: more code of the same kind, no review path.
2. **A small SKOS ontology as data.** Chosen.
3. A full OWL legal ontology with an RDF store and reasoner. Rejected: a new service and dependency, and no question in the test set needs inference beyond "narrower than" and "requires".
4. Dense embeddings. Still planned under ADR-006, and blocked on model trust (OQ-018).

**Evidence check**

1. **A typed decision model behind agentgateway, off by default.** Chosen. The owner asked for Jev (TypeSafe AI).
2. The Sunflower text model as a judge. Rejected: free text, several seconds per call on CPU.
3. No model check. This is what runs until option 1 is approved and measured.

## 3. Decision

### 3.1 Ontology

- `knowledge/ontology/tax-topics.jsonld` is a JSON-LD 1.1 SKOS concept scheme. Each topic has an official name (`prefLabel`, `altLabel`), everyday search phrases (`hiddenLabel`, never shown to a user), `broader`, `requires`, and `evidencedBy`, the corpus sections that answer questions about it.
- Local-language names come from the glossary by id (`glossaryTerm`), so OQ-008 has one place to review.
- The file states no rate, deadline or rule. The loader refuses a label with any digit in it (the form names `17A` and `B2B` are the exceptions), a label shared by two topics, a label that fits any tax question, an unknown parent, a cycle, and an unknown glossary term. A refused file stops the knowledge server.
- Linking is deterministic. An official name counts when its words stand together and in order: "tax number", not "pay tax to a mobile number". A name without a generic word, such as "import duty", also counts as an everyday phrase when its words are spread out. An official name beats an everyday phrase, a longer match beats a shorter one, a narrower topic replaces its parent, and a topic replaces what it only requires (a certificate question that mentions a TIN is about the certificate).
- An everyday phrase counts only when the question is about tax: it names a topic officially, or it contains a word from the file's `questionContext` list, such as "tax", "duty" or "SSRA". Without this rule "What is the penalty for murder?" reached the tax penalty section. "Customs", "assessment" and "percent" are not on the list, because marriage has customs and schools make assessments. Phrases that belong to tax by themselves are listed as `specificLabel` and always count.
- Beside an official name, an everyday phrase counts when it extends that name or shares no word with it. "I have a TIN, what is the excise on beer?" is therefore about both topics.
- A linked topic adds its name to the word search and a rank bonus to its sections. One of its sections qualifies with a single shared word, and that word may come from the topic's name. A section of any other topic needs more. The topic is therefore part of the evidence test, and this is why the tax-word rule exists.
- The TIN and certificate guides search with their own fixed words only when the question names no other topic. "My TIN is ready, what is the profit tax rate?" is searched as the person wrote it.
- A topic with an empty `evidencedBy` is known and unsourced. A question that names only such topics abstains and offers an officer.
- The snapshot manifest records the SHA-256 of the ontology, the corpus, the source list and the glossary. Outside reference mode the knowledge server does not start when a file differs.

### 3.2 Decision model

- `POST /v1/evidence-decisions` on agentgateway takes one question and up to five retrieved sections and returns three probabilities per section: relevant, answers the question, contains instructions. Only `ssra_runtime/decision_route.py` knows the vendor format, so another server with the same interface can replace it by configuration.
- The verdict can remove a section or move an answering one forward, from anywhere in the retrieved list. It cannot add a section, supply a number, or change a risk tier. Every deterministic filter runs first, and the sufficiency grade is computed after it.
- Thresholds are the vendor's documented starting points, 0.7 for yes and 0.3 for no. Anything between changes nothing.
- If the model is off, slow, down, misconfigured, or answers with another version, the deterministic result stands.
- `SSRA_DECISION_MODE` is `off`, `shadow` or `enforce`. Shadow runs beside the turn with its own workers, writes what would change to the log, and changes nothing. When its two workers are busy, the comparison is skipped.
- Only anonymous (T0) questions are sent, in English unless `SSRA_DECISION_LOCALES` says otherwise. A conversation that was ever tied to a taxpayer stays out, also after its binding is evicted from memory: a fixed-size Bloom filter remembers the thread id until the process restarts. It can keep a new thread out by mistake, about 1 in 100 after 400,000 bound threads, and never lets a bound one through. A question with a readable number of six or more digits is not sent at all; the runtime and the gateway both check. A phone, passport or account number that redaction has already masked goes out in its masked form. **Names are not detected**, so an anonymous question can still name a person. OQ-026 must settle this before production use.
- The model id is pinned to `jev-1.16.0`. The vendor's aliases move without notice.
- A local or private upstream is allowed. The vendor's hosted API leaves the country, so the gateway refuses it unless the process is in reference mode, is not in sovereign mode, and `SSRA_DECISION_ALLOW_HOSTED=1` is set.

## 4. Consequences

| Set (answerable questions) | Right section first | In the top 3 | Unanswerable questions refused |
|---|---|---|---|
| Held-out test, before (keyword function) | 44% (19 of 43) | 56% | 9 of 12 |
| Held-out test, ontology | **70% (30 of 43)** | 77% | 9 of 12 |
| Golden sets, before | 89.3% (525) | 89.7% | |
| Golden sets, ontology | 90.1% (525) | 90.1% | |

| Off-topic questions in everyday words, whole turns | Answered before | Answered now |
|---|---|---|
| 101 questions used to choose the tax-word rule | 16 | 16 |
| 50 questions written before the rule and only counted | 12 | 9 |

- With and without the ontology in the new code, on the same 43 test questions, the exact McNemar test gives p = 0.0005. The sample is small: read the gain as large, and its exact size as uncertain.
- The `dev` half (93%) was used to improve labels, so it is not evidence. A second round of about 400 more everyday phrases did not improve the test half. More labels are not the way to the remaining third.
- The test half was counted many times, for successive versions of the ontology and by an independent reviewer. Its questions were not used to choose labels, but the final figure is slightly optimistic for that reason.
- One of the 50 off-topic questions, about company tax in Kenya, exposed a fault in a late change and led to its fix. That count is no longer fully independent.
- The first table measures the retrieval step. A second independent review compared whole turns and found that the TIN guide replaced the question a person asked. The step's score did not show it. Whole-turn tests now cover it.
- The first version had no tax-word rule and answered 80 of the 101 off-topic questions at the retrieval step. An independent review found this. The rule cost one right section and one correct refusal on the test half.
- Refusing every question without a tax word was measured and rejected: it would refuse 16 of the 86 genuine everyday questions.
- Nine of 50 off-topic questions still get a tax section as an answer. The retriever matches words, not meaning.
- About one everyday question in four still does not surface the right section. The assistant then answers from another section or abstains.
- The questions were written by a model, not collected from taxpayers. Replace them with real, consented, redacted questions when the pilot provides them.
- Jev has **not** been measured here. No key was available and no question was sent to the vendor. Published results are mixed: a pointwise Jev reranker beat BM25 on one benchmark and had no consistent advantage on TREC DL and BEIR, and multilingual ranking was not evaluated ([JevRerank, arXiv 2612.33328](https://arxiv.org/html/2612.33328)).
- `enforce` adds up to 2.5 seconds to a knowledge answer. `shadow` adds none.
- The hosted API is a vendor service with no published licence for self-hosting found on 2026-12-31. Open servers with a compatible interface exist and need their own review under OQ-012 and OQ-018.

## 5. Confirmation

- `evals/suites/test_tax_ontology_retrieval.py`: linking, file validation, abstention on unsourced topics, a gate on the test half (first ≥ 65%, top 3 ≥ 72%, refused ≥ 9 of 12, and better than without the ontology), a gate on the 50 off-topic questions (at most 12 answered), and the manifest check.
- `services/agent-runtime/tests/test_evidence_decisions.py`: egress rules through whole turns (signed-in, Arabic, long numbers, redirects), vendor format, and that answers are unchanged in shadow mode, with a wrong setting, and when the model fails.
- `SSRA_RUNTIME_MODE=reference uv run python tools/eval_retrieval.py` prints the counts with and without the ontology in the current code. The "before" rows were measured on commit `afbedbc`.

Sources checked 2026-12-31: [Jev models and pinning](https://docs.typesafe.ai/models), [System One API](https://docs.typesafe.ai/api/system-one.md), [Spring AI modular RAG with Jev](https://spring.io/blog/2026/10/02/spring-ai-modular-rag-typesafe-jev/), [SKOS Reference (W3C, 2009)](https://www.w3.org/TR/skos-reference/).
