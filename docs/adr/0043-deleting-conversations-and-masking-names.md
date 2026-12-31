# ADR-043: Deleting a Conversation Everywhere, and Masking Names in Logs

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked on 2026-12-31 to close the gaps left by ADR-041), SSRA Assist engineering
- **Reversal Cost:** Low. One runtime endpoint, one web route and one module.
- **Linked Open Questions:** `OQ-004`, `OQ-008`, `OQ-026`
- **References:** [ADR-041](./0041-tax-topic-ontology-and-typed-evidence-decisions.md), [ADR-042](./0042-unclear-questions-scam-signs-and-officer-requests.md)

---

## 1. Problem Statement

1. Deleting a chat removed it from the browser only. The runtime kept the state that it needs to continue and replay the conversation, until newer conversations pushed it out.
2. TINs, phone numbers, emails and passports were masked in replay records, audit records and model prompts. Names were not.

## 2. Options Considered

**Deleting**

1. Shorten the time that the server keeps a conversation. Not chosen: a person who deletes something expects it to be gone, and a follow-up question needs the state while the chat is open.
2. **An endpoint that deletes the state of named conversations.** Chosen.

**Names**

1. A trained name detector (NER). Not chosen now: published tests report that open models miss many Arabic names, none of the tests we read covers South Sudanese names or Juba Arabic, and it would add a model to every message.
2. Mask every capitalised word. Rejected: Arabic has no capitals, and section titles and tax names would be lost.
3. **Read the words that introduce a name, with a list of common first names in support.** Chosen.

**Where names are masked**

1. In `redact_pii`, and so everywhere. Tried first and dropped. The masked text is also what an officer reads, and "an officer called Deng asked me for cash" loses the point of the complaint.
2. **Only in logs and in what goes to a model.** Chosen.

## 3. Decision

### 3.1 Deleting a conversation

- `POST /v1/conversations/forget` takes 1 to 50 thread ids. The browser calls it through `POST /api/conversations/forget`.
- It deletes the graph checkpoint, the conversation state, the open workflow, an unanswered confirmation, and the replay records.
- The answer is the same for a conversation that does not exist, and a repeated call changes nothing.
- A question can arrive, and an answer can end, after its conversation was deleted. So the runtime remembers the last 10,000 deleted ids and deletes again after every turn on one of them. Until such a turn ends, the replay endpoint returns nothing for its conversation.
- A conversation that is tied to a taxpayer is refused with 403, and nothing in the request is deleted. The thread id alone is not proof of who asks.
- The runtime keeps the ties of 2,048 conversations and drops the one that was quiet longest. What it holds for that conversation goes with the tie. Otherwise a stranger with the thread id could find a taxpayer's unanswered confirmation.
- Signing out on any page of the site, and clearing the browser's data, empty the browser's storage. An open chat page then sends the ids of the chats that it had saved there.
- The browser may name only threads that the chat makes (`thr_web_…`). The same rule now holds for `/api/turns` and `/api/chat/stream`, because the thread id of a messaging channel is made from the sender's number. The channel gateway starts its ids with `thr_in_`. If a caller leaves the id out, the web server makes one, so that the conversation can be continued and deleted.
- If the call fails or gets no reply within 20 seconds, the page says so and tries again every 30 seconds, and when the connection returns, while it stays open. It does not store the ids for later, because an id opens its conversation.

What stays is the audit log, which holds ids, routes and decisions but no message text.

### 3.2 Masking names

`libs/ssra_security/src/ssra_security/names.py` masks a name

1. after a clear introduction ("my name is", "اسمي", "isim tayi", "Mr"),
2. after a weaker cue such as "I am", "this is", "call me", "ملف", "أنا" or "ana", if the next word is a known first name or starts with a capital,
3. where a known first name is followed by another name.

`redact_for_logs_and_models` applies `redact_pii` and then this. It is used for replay records, tool arguments in the audit log, episodic memory, the prompt of the text model, and questions to the decision model. Cases, call notes and the outbox to other systems keep names.

## 4. Consequences

- Many names stay readable. A name that nothing introduces is not found. No page may say that a log or a prompt is free of names.
- A place or company after an introduction is sometimes masked, as in "registered in the name of …". This affects logs and the model's wording, not the choice of the answer: the router and the search see the text as before.
- The text model can repeat the mask in an answer, as it can with a masked TIN.
- The deletion covers one runtime process. State is process-local today, so a deployment with several replicas or a durable checkpointer must send the call to each store.
- A request for an officer is not stored anywhere yet, because SSRA has not defined its queues (OQ-010). It exists only in the reply, so deleting the conversation removes its last trace on the server.
- Closing the page without deleting leaves the server's copy until newer conversations push it out. So does signing out on another page while no chat page is open.

## 5. Confirmation

- `services/agent-runtime/tests/test_forget_conversations.py`: deletion, an answer in flight, a late question, the audit log, a conversation tied to a taxpayer, what a stranger finds after the tie was dropped, malformed requests.
- `tests/browser/public-chat-session.spec.ts`: the browser's call, the message and the new attempt after a failure, signing out with chats from two tabs and from another page, and the refusal of other thread ids.
- `libs/ssra_security/tests/test_names.py`: names masked in logs and kept for an officer, and the time for the longest message.
- `evals/suites/test_name_masking.py` with `evals/datasets/introduced-names-dec2026.json` (240 synthetic messages):

| Split | All names of a message masked | Something masked in a message without a name |
|---|---|---|
| dev (used to write the rules) | 83 of 90 | 1 of 90 |
| test (counted only while the rules were written) | 15 of 30 | 3 of 30 |

The second row is the honest estimate: about half. Some of its messages were seen after the first version of the rules was final. The later changes came from a code review, and they did not change the counts. The messages were written by a model, and no native speaker has checked them (OQ-008).
