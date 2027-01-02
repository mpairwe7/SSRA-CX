# ADR-069: A Message That Names a Web Address of Somebody Else Gets a Note, and the Answer Stays as It Is

- **Status:** Accepted
- **Date:** 2027-01-02
- **Deciders:** Product owner (a person must learn when an address is not SSRA's); SSRA Assist engineering (how)
- **Reversal Cost:** Low. One note after the answer, and one field in the audit log.
- **Linked Open Questions:** `OQ-008`
- **References:** [ADR-042](./0042-unclear-questions-scam-signs-and-officer-requests.md), [ADR-065](./0065-fraud-questions-and-sections-that-open.md), [ADR-068](./0068-one-check-for-voice-and-a-yes-before-sound-leaves.md)

---

## 1. Problem Statement

"How do I register for a TIN on etax-nra-ss.com?" got the steps to register, and no word about the address. A person who copies an address from a message of a fraudster should learn that it is not SSRA's, whatever else the question is about.

Three designs read from the sentence whether the person asks about the contact, and then answered that instead. Each of them lost something else: in the comparison of the last one, 39 warnings, 42 estimates and 93 requests for an officer were missing from the answers.

## 2. Options Considered

- *Read what the person means, and check the contact in the registry.* The same words can ask about an address, mention it, or give one's own. Each rule for one case takes an answer away in another. Not chosen.
- *Ask a model whether the address is a fraud.* The warning would differ from turn to turn, and a model does not decide what is official. Not chosen.
- *Read each address as a browser reads it, to learn where it leads.* A browser, a phone and a chat program read the same odd text in different ways. A comma, a quote mark or a second address behind the official one got past this rule, 21 of 29 such addresses in a test. Not chosen.
- **Chosen:** the answer is made as if nobody had looked at the address. Then one fixed sentence is added to it if the message names a web address that is not under `.gov.ss`.

## 3. Decision

**Which address (`services/agent-runtime/src/ssra_runtime/nodes/web_addresses.py`)**

- No address is taken apart. Each name with a dot in it is looked at, wherever it stands: between "https://" and the path, in a path, before or after an "@". So `https://etax.nra.gov.ss,login.example.com/` names a foreign address. Unseen characters are taken out first, wide letters are read as usual ones (but a wide "/" ends no host, because it ends none in a browser), and "etax-nra[.]com" and "etax-nra dot com" are addresses too.
- A name is SSRA's or the government's only if it is `gov.ss` or ends in `.gov.ss`. Every other one counts as somebody else's, also the shop of the person.
- After "https://", any host counts. Without it, the ending has to be in the list of IANA (`web_endings.txt`). One of 41 common endings is enough, and so is one of two letters that is no word. Most of the list can also be a word behind a full stop, as in "my taxes.in juba" or "my shop.open today", so there more is needed: a path, "www", a name of SSRA, or a name that is made up for an address, such as "southsudantax.me". What stands behind a dot and is no ending is the next sentence: "I use etax.nra.gov.ss.please help".
- File names, amounts and email addresses are no addresses.
- The sentence around the address is not read.

**What is added (`address_note.py`, `safety_replies.py`)**

- One note, however many addresses there are: a web address in the message is not one that SSRA publishes, and paying, signing in and sending documents happen only on the official portal. It does not repeat the address. Beside an answer with sources it cites the section that the fraud warning cites. An answer without a source, such as a refusal, stays one, because the page counts the sources above the answer.
- It is the first paragraph if the host holds `ssra`, `nra`, `tax`, `gov`, `custom` or `revenue`, also in letters that look like these. Else it is the last one.
- An answer that already warns of a fraud or of an unconfirmed contact gets no note. An answer that calls one address official gets it if the message names another one.

**Where (`SSRAConversationRuntime._end_turn`)**

- Every turn of the assistant ends there: answers, refusals, abstentions, cards, answers in safe mode and answers from the cache. The cache, the memory and the plan never hold the note. The record of the turn does, because it says what the person read.
- The audit event of a turn has the field `names_foreign_address`. It does not hold the address. The answer of the service has the field `has_address_note`.
- Nothing else of the turn changes: not the plan, the tools, the handover or the card, and no word of the answer unless a short message needs the room.
- If an attached file answers the question and SSRA has no answer, the page replaces SSRA's reply with one sentence. With a note it shows the whole reply.

**Short messages and calls**

- SMS, USSD and calls get a short form of at most 70 characters, and it is never cut. If the note and the answer are too long together, the address decides. For one that sounds like the office, the answer ends earlier. If it says that no officer has the request, that sentence stays. For any other address, the answer stays whole and the note is left out.
- A call says the note before the answer, and then as many sentences of the answer as without it. Only what nobody would have heard is cut for it.
- A question to confirm an action is never shortened for the note. If both do not fit, the question stands alone, because nobody can agree to what they cannot read.

## 4. Consequences

- Somebody who names their own shop or a well-known company reads the note too. It is true there as well, and it stands last.
- An SMS has 160 characters, and the note takes up to 70 of them. Beside an address that sounds like the office, the end of a long answer is missing, and that can be the figure of an estimate. Beside any other address, a long answer comes without the note.
- The score that says how well an answer is grounded leaves the note out.

**Known limits**

- Telephone numbers and accounts are treated as before. Nobody can tell the person's own number from a stranger's without reading the sentence, and that is what failed three times.
- The note says that SSRA does not publish the address. It does not say that the address is a fraud, and no note does not mean that an address is safe.
- Not seen as an address: one without "https://" and without a path whose ending is none of the common ones ("my-shop.help", "juba-honey.loan"), a number such as 41.79.200.10 without "https://", an ending in an Indian script without "https://", white space inside an address other than before an "@", and an ending that is newer than the list. Somebody has to read the list again once a year.
- A note can come without an address in the message. Typing without a space after a full stop can look like one ("my shop.online is closed", "I use etax.nra.gov.ss.my TIN is lost"), because "etax.nra.gov.ss.my" can belong to a fraudster. So can the official address when a recogniser writes its end down wrongly.
- A card to confirm an action repeats what the person wrote, and so it can repeat the address.
- A question that is only about an attached file is answered with lines of the file, without the assistant, and has no note. The fixed replies of a call, such as the one after the key 0, have none either.
- When an answer of more than 1,800 characters is read aloud, its end is not spoken. A note that stands last is then only on the page.
- The Arabic and Juba Arabic wording waits for a speaker (`OQ-008`).

## 5. Confirmation

- `services/agent-runtime/tests/test_address_notes.py`: each message of the dataset with an address runs with and without the note, signed in and not, and everything else is the same, also in the audit log. Each kind of answer, the cache, safe mode, the three routes, a call, SMS, USSD and the shortest message that the contract allows. Addresses that hide behind the official one, each common ending, each kind of unseen character, sentences without a space after the full stop, and the time of reading 4,000 characters for texts that are hard to read.
- `evals/suites/test_address_notes_dataset.py`: the 136 messages of `evals/datasets/lookalike-addresses-jan2027.json` get one note or none as written there, and no other question of the open sets gets one unless it names an address.
- `tests/browser/document-questions.spec.ts`: the page keeps the note beside the answer of a file.
- On 2027-01-02, before the finder got its present rule, 8,358 turns were run with and without the note: the 1,638 open questions of the datasets, and made-up messages with contacts, some of them in two turns. All of them were the same apart from the note. None of the open questions got a note. The three that name an address get the warning of the registry.
