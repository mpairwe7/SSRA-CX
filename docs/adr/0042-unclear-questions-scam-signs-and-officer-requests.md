# ADR-042: Unclear Questions, Scam Signs, and Requests for an Officer

- **Status:** Accepted. [ADR-065](./0065-fraud-questions-and-sections-that-open.md) extends sections 3.2 and 3.4: a message that the input guard stops because of a diverted payment gets the warning too, and the warning exists in Juba Arabic.
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked on 2026-12-31 to close the gaps left by ADR-041), SSRA Assist engineering
- **Reversal Cost:** Low. Two numbers in the retriever and two rule modules in the runtime.
- **Linked Open Questions:** `OQ-002`, `OQ-007`, `OQ-008`
- **References:** [ADR-041](./0041-tax-topic-ontology-and-typed-evidence-decisions.md) (this record refines its off-topic rule), [runbook](../runbooks/tax-ontology-and-evidence-decisions.md)

---

## 1. Problem Statement

1. Nine of 50 off-topic questions got a section of tax law as an answer. "How do I open a bank account?" was answered with the rule on bank accounts for tax.
2. "What is a penalty waiver?" went to an officer, because the router looked for the word only. Many real requests did not: "Lower the penalty please" got a knowledge answer.
3. Scam warnings worked in English only. A person who wrote in Arabic or Juba Arabic that a stranger wanted a code or cash got no warning, and the warning itself was in English.

## 2. Options Considered

**Off-topic questions**

1. Refuse every question without a tax word. Rejected in ADR-041 and again here: it loses 16 of 86 genuine everyday questions.
2. A higher score limit for all questions. Rejected: genuine questions score as low as the off-topic ones.
3. **A score limit only for a question that shows no sign of tax, in two steps.** Chosen.

**Scams and officer requests**

1. Sentence patterns for each language. Tried first and dropped. Patterns that caught all 30 scam messages of the first development file caught 30 of 100 in a second, more varied file, and 8 of 30 in the test file.
2. **Count independent signs.** Chosen.
3. A trained classifier. Not chosen: a tax officer cannot read why it decided, and the only data is synthetic.

## 3. Decision

### 3.1 Questions that do not say they are about tax

A question is *unclear* when it names no topic of the ontology and has no word from `questionContext`. The rule applies to English, Arabic and Juba Arabic, the languages that list has words for.

| Best match | Reply |
|---|---|
| below 5.0 | No answer. The assistant says it is not sure that the question is about tax, asks for the name of the tax, form or document, and offers an officer. |
| 5.0 to 9.0 | The answer, opened with "If your question is about tax or customs in South Sudan:". |
| 9.0 and more | The answer as usual. |

After one clear answer about tax, the conversation counts as being about tax, and a follow-up such as "how much extra each month?" skips the rule. An answer that was given with the condition does not count. The runtime passes this to `search_knowledge` as `subject_is_known`, and the tool returns `subject_unclear`.

### 3.2 Scam signs

`nodes/scam_reports.py` looks for ten signs, each with a weight. Three points give the warning. A stranger who wants money gives it too.

| Weight | Signs |
|---|---|
| 3 | fraud is named; somebody wants a code, password, card number or copy of an identity paper |
| 2 | a lure (prize, refund, debt wiped); a threat; no papers, a personal account, or harm already done |
| 1 | a stranger; a claim to an office; a payment; an unusual channel; doubt |
| −2 | the message asks about a rule or a calculation |

An address in the message may be looked up, but it cannot remove the warning, because a scam can quote the official portal. Two phrases of a person's own need are no sign if nothing else in the message points to a scam: to log in, and to have a copy of their own ID. A question about what the law says, such as "What is the penalty for tax fraud?", is no report either. "I need the OTP" keeps the warning, because a pasted scam message says the same. The reply is the T0 warning. It opens no case and stores nothing. An explicit "report a scam" in English still starts the T2 report.

### 3.3 Requests for an officer

A request goes to an officer (T4) when it names relief, such as a waiver, a refund or a dispute, and shows that it is the person's own case. A message that only asks what the word means or how it works is a knowledge question. No tier in `ai/policies/risk-tiers.yaml` changed.

### 3.4 Fixed replies in Arabic

`safety_replies.py` holds the fixed safety replies. The scam warnings, the referral to an officer and the two "no answer" texts now exist in Arabic. A language without a text gets English. The Arabic waits for a native speaker's review (OQ-008).

### 3.5 Two smaller corrections

- "Section 49" in a source no longer supports "49 years" in a model reply. A number after a word such as section, article or مادة is a reference, and a year is a unit of its own.
- The customs estimate card (`CUSTOMS_DUTY`) is now part of the closed UI registry. A client shows it only together with its warning that the figures are samples (OQ-002).

## 4. Consequences

| 50 off-topic test questions, whole turns | Before | Now |
|---|---|---|
| Plain tax answer | 9 | 1 |
| Answer that opens with the condition | 0 | 3 |

| Synthetic messages, untouched half | Before | Now |
|---|---|---|
| Scam messages that get the warning | 0 of 30 | 22 of 30 |
| Harmless messages that get it | 0 of 30 | 1 of 30 |
| Officer requests that reach an officer | 2 of 20 | 12 of 20 |
| Information questions sent to an officer | 5 of 20 | 5 of 20 |

- Of 920 questions in the project's own evaluation files, 6 are now routed differently.
- About one scam message in four still gets no warning, and two officer requests in five get a knowledge answer. The assistant cannot grant relief, so the second fault costs time and not safety.
- The test half was counted several times while the approach changed, and never read. The figures are slightly optimistic for that reason.
- One model wrote both halves. They show that the rules generalise beyond their own examples, not how taxpayers write. No native speaker has checked the Arabic or the Juba Arabic messages.
- Six of 43 genuine development questions now open with the condition although they are about tax.

## 5. Confirmation

- `evals/suites/test_message_recognition.py` holds the scam and officer figures as gates, on `evals/datasets/contact-scams-and-officer-requests-dec2026.json`.
- `evals/suites/test_tax_ontology_retrieval.py::test_off_topic_questions_rarely_get_a_tax_answer` allows 2 plain answers and 6 in all.
- `services/agent-runtime/tests/test_answer_path.py` covers follow-ups, quoted portals, calculations that mention a person, both kinds of officer question, and section numbers.
- `packages/chat-ui/tests/chat-ui.test.ts` and `tests/browser/public-chat-answers.spec.ts` cover the customs card.

Sources checked 2026-12-31: [domain gate in front of retrieval, ACL 2026](https://aclanthology.org/2026.acl-long.740/), [score-based abstention in tax retrieval, arXiv 2603.14170](https://arxiv.org/pdf/2603.14170), [out-of-scope questions in retrieval, arXiv 2410.14567](https://arxiv.org/html/2410.14567v4).
