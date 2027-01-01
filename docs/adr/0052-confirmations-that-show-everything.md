# ADR-052: Confirmations That Show Everything, and Records With an Owner

- **Status:** Accepted
- **Date:** 2027-01-01
- **Deciders:** Project owner, SSRA Assist engineering
- **Reversal Cost:** Low. No stored data depends on it.
- **Linked Open Questions:** `OQ-005`, `OQ-009`, `OQ-024`
- **References:** [ADR-038](./0038-mcp-dec2026-elicitation-durable-tasks-tool-hash-lock-and-fde-tools.md), [ADR-047](./0047-truthful-replies-and-a-readable-audit-log.md), [ADR-051](./0051-signed-identity-for-taxpayer-requests.md)

---

## 1. Problem Statement

A person confirms a write before a tool runs it. The text on the card was written by hand for each action, so it could leave out something that the tool then received. The tool also did not know in which conversation the person had confirmed.

Two tools took an answer from the wrong place. The notification tool asked the caller whether the taxpayer had agreed to get messages. The receipt tool did not check who had paid. The consent routes of the Core API believed the name in the request.

## 2. Options Considered

No other option is on record.

## 3. Decision

**Confirmations**

- One function writes the card from the arguments of the tool (`nodes/action_summary.py`). It names every argument with its value. An argument without a label shows its own name, so a new one cannot stay hidden.
- A masked number in the person's own words is stored and shown as "[number ending in 6789]". The output guard stops an answer that holds a number in the form of a masked TIN, because it could belong to another taxpayer. The guard stays as strict as before.
- The output guard judges the whole card, also the words that only repeat the person. It does not let the assistant write "pay cash to an officer", because a picture of such a card could be used to deceive others. If the person wrote something like that, the card says "37 characters from your message that I may not repeat here", and the tool gets the words as the person wrote them. The guard did not change.
- Characters that nobody sees, such as control characters and marks that change the writing direction, are removed before the tool gets the words. Line breaks become spaces.
- The person's own words come last. When an SMS is too short, the card uses fewer words, and then the end is cut and marked with "...". So the person's words are cut first. A reported contact is cut only if the SMS has no room for it. The action, the office and the time are never cut. If they do not fit, there is no question, and the answer says that nothing was done.
- "Check my balance and open a case" is answered first, and the card for the case follows. Before, the case was prepared without a card. If the message has no room for the card, the case is not prepared, and the answer says so. Beside an answer, words of the person that hold a figure are described and not quoted, because the figure would look like one of SSRA. The card of the web chat still shows them.
- A confirmation exists only together with its card. If a check stops the card, the confirmation is taken back.
- The token for a tool names the conversation. The tool refuses a confirmation that was given in another one, and a token that names no conversation. A repeated call gets its first result only in the same conversation. The runtime checked this before, and still does.
- Outside reference mode, the gateway takes the conversation from the identity token, not from the runtime.

**Records with an owner**

- `notifications.send_template_message` no longer has the argument `consent_verified`. It takes a template and a channel, and looks the consent up for the taxpayer in the token (`NotificationConsentPort`). Each template has one purpose. The tool accepts only the templates in its list.
- SSRA has not decided where the record of consents lies (`OQ-009`). Until then the tool answers 503 outside reference mode.
- `payments-info.reconcile_payment_receipt` shows a receipt only to the taxpayer who paid. Everybody else gets the same answer as for a number that does not exist. A bank record that does not say who paid is shown to nobody (`OQ-024`).
- `POST /v1/consent` and the `PUT` and `DELETE` routes of the preferences need an identity token for the audience `ssra-core-api`, and it must name the taxpayer whose record changes. No token gives 401, and another taxpayer gives 403. Both leave an audit event. A repeated request with the same `Idempotency-Key` gets the first answer only while the token is still good. Afterwards it gets 401 and does not run a second time. Reference mode without a key file works as before.

**Tool lock**

- The lock file of the tools also holds the data class and the hints of each tool, such as "read only". `combined_sha256` covers them. The gateway does not start when one of them differs. This adds to ADR-038.

## 4. Consequences

- The text of a card is plainer, for example "Office: JUBA_HQ. Time: 2027-01-04 09:00."
- A client that sends messages has to send `channel` and leave `consent_verified` out.
- The Core API still answers 503 outside reference mode, and the production stack gives it no key file. Before it opens, it needs one, and an audit log on a volume of its own. Until then its audit events are in memory.
- After a change to a tool, `tools/generate_mcp_tool_lock.py` has to run, also when only a hint changed.

## 5. Confirmation

- `services/agent-runtime/tests/test_honest_confirmation.py`: what the card shows is what the tool gets, for every action that a conversation can prepare, also as the second part of a request. No confirmation without its card, and the tool refuses a confirmation of another conversation.
- `services/agent-runtime/tests/test_tools_through_the_gateway.py`: the same through the gateway, with the conversation of the identity token.
- `mcp-servers/ledger/tests/test_consent_and_receipt_owner.py`: consent by taxpayer and channel, and the two equal answers for receipts.
- `services/api/tests/test_consent_needs_the_taxpayer.py`: each route with no token, a wrong one and the right one.
- `mcp-servers/ledger/tests/test_mcp_fde_tools_dec2026.py`: a changed hint or data class stops the gateway.
