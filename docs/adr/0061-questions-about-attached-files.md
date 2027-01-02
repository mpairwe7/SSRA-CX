# ADR-061: Visitors Ask About Their Files in the Chat, and the File Answers in Its Own Words

- **Status:** Accepted for the public R&D demo, where documents are read (ADR-059). Production stays closed (`OQ-012`, `OQ-017`, `OQ-018`). Since [ADR-063](./0063-word-and-text-files-are-read.md) a text file is read too, and a question for a summary gets the outline of the file. Since [ADR-064](./0064-working-with-files-in-the-chat.md) the service also says whom a question is for when no file can be read, and the page shows rows of one page together.
- **Date:** 2027-01-01
- **Deciders:** Product owner (visitors talk about attached files as in other chat products); SSRA Assist engineering (how)
- **Reversal Cost:** Low. Nothing is stored, and no other service uses the route.
- **Linked Open Questions:** `OQ-008`, `OQ-012`, `OQ-017`, `OQ-018`
- **References:** [ADR-029](./0029-document-intake-preflight-and-truthful-inspection-ux.md), [ADR-058](./0058-documents-read-on-our-own-computers.md), [ADR-059](./0059-documents-read-in-the-rd-demo-and-switches-for-staff.md), [runbook](../runbooks/document-reading.md)

---

## 1. Problem Statement

A visitor could attach a file and have it read, and then the file was gone. The chat knew nothing about it: "when do I have to pay this?" got an answer about tax in general. In other chat products people attach a file, ask about it, ask again, and compare two files. The product owner asked for the same on 2027-01-01.

Three rules make this harder than elsewhere:

- No word of a document reaches a language model (ADR-058).
- The server keeps nothing of a document.
- A number on a paper is not a fact. A forged letter says "pay 500,000 SSP to this account" as clearly as a real one. If the assistant repeats it in its own voice, it vouches for the forger.

## 2. Options Considered

**Who answers**

- *A language model that gets the text of the file.* It could explain and sum up freely. It also follows instructions that somebody wrote into the file, and it can change a digit. ADR-058 asks for a decision of its own for this, and nobody has made one. Not chosen.
- **Chosen:** rules that find the rows which answer the question, and show them unchanged.

**Where the words are between two questions**

- *On the server, for some minutes.* Then there is a store of tax papers to protect, to delete and to explain. Not chosen.
- *In the page, as plain text that it sends back.* Then a page could send any text and have the server call it the content of a file. Not chosen.
- **Chosen:** in the page, sealed by the server. Only the server that read the file can open it.

**What the conversation knows**

- *The file becomes part of the conversation of the runtime.* Then its words are in the memory, the audit trail and the planner, and text from a stranger could steer the assistant. Not chosen.
- **Chosen:** the file and SSRA answer side by side, each under its own heading.

## 3. Decision

**For the visitor**

- A question that is sent with a file is the consent to read it. Without a question, the page asks "What is in this file?".
- "From your file" shows the printed rows with file and page. "From SSRA" shows the answer of the assistant, with its sources. A question about the file only, or about SSRA only, gets one of the two. A question that names a tax, such as "when is PAYE due?" or "what is the VAT rate?", gets both, because a forged letter must not be the only one that answers it. Two kinds of question are for the file alone: "how much PAYE was taken?", and one that points at the file, such as "what is the VAT rate on this invoice?". If such a question also asks what is allowed or required, it gets both.
- "The second file" is the second of the attached files, also if the first one could not be read. A question about a file that could not be read gets no answer from another one, and the page says why it was not read.
- The file stays with its conversation for further questions, up to three files at a time. Closing or reloading the page ends this.
- Every doubt of ADR-058 stays visible: an amount, date or number that the reader is not sure of is marked, here too. Each answer says if pages were left out.
- "Is this letter real?", "did SSRA send this?" and "should I pay?" never get a yes or a no. The answer shows what can be checked and tells the visitor to ask SSRA.
- A row that says where money should go, or whom to call, comes with a warning. This also holds without the word "account", as in "Bank details: 0112233445566".
- A demand for cash in a file is the first thing that the answer says, whatever was asked. If the question names another file, the first answer also shows the rows that ask for cash. Later questions show the warning when they are about that file. A button asks SSRA whether tax is paid in cash.
- Who asks for an explanation or a translation gets the main rows, and the sentence that the assistant can do neither.
- If only the file has an answer, one sentence says that SSRA Assist has none. What only an officer may decide keeps its full text.
- A value goes into the chat only if the visitor presses a button that says so, for example to ask whether an account is official. It is then the visitor's own message.
- Rows of a file are read aloud only with a voice of the device. Some browsers send text to a service on the internet to speak it. In a call only the answer of SSRA is spoken.

**Sealed text**

- `POST /v1/documents/check` also returns `sealed_text`: the rows, values and doubts, compressed, then encrypted and authenticated with AES-256-GCM. The key is random, belongs to one process, and ends with it. A sealed text is valid for 60 minutes.
- `POST /v1/documents/ask` takes a question and one to three sealed texts, with `null` in the place of a file that could not be read. It logs neither. If it cannot open one, it answers 409 `sealed_text_unknown`, and the page reads the file again and asks once more.
- The web server passes both on at `/api/documents/check` and `/api/documents/ask`, under the same rules for origin, size and rate as before. One visitor may ask two questions at once, and all together eight. The dashboard switch for reading closes both.

**What stays out**

- No word of a file enters the runtime. It gets only what the visitor typed, and only when the question is also for SSRA, or when no attached file can be read, for example a text file or a PDF with a password. The answer then says that it is without the file. If the visitor typed nothing, the question "What is in this file?" stays without an answer.
- The stored history of the page holds a fixed sentence and the number of files, not their names, words or answers.

## 4. Consequences

- The assistant finds and quotes. It does not explain a paper in its own words, translate it or sum it up. That needs a language model, and so a decision of its own.
- If the core API runs in several processes, a question can reach one that cannot open the text. The page then reads the file again and asks once more. If that question too reaches another process, it stays without an answer from the file. So several processes need an entrance that sends one visitor to the same process. The demo has one process.
- The rules know the words of English, Arabic and Juba Arabic. No speaker has reviewed the last two (`OQ-008`).
- An answer from a file is there only as long as the page is open. The question itself is stored like any other message of the chat, unless the visitor has switched the history off.

## 5. Confirmation

- `evals/suites/test_document_questions.py` with `evals/datasets/document-questions-jan2027.json`: 165 questions about 16 made-up papers in three languages ([results](../ai-governance/document-reading-evaluation.md#questions-about-a-file)). Four things may never happen: a row that the file does not have, a row of another file, a misread number without its doubt, and a yes or no to "is this real?".
- `libs/ssra_documents/tests/test_questions.py`, `test_text.py`: the rules, the warnings, the words on the buttons of the page, hostile and very long files.
- `libs/ssra_security/tests/test_sealing.py`: an altered, foreign or old text is refused.
- `services/api/tests/test_document_ask.py`: the route, its limits, and that neither log nor metric gets a word of a file or a question.
- `apps/web/tests/document-questions.test.mjs`, `tests/browser/document-questions.spec.ts`: the page on phone and desktop, in three languages, by keyboard, with axe in three colour schemes, and that nothing of a file is in the stored chats, in a turn for the runtime, or in the page after a sign-out.
- An independent review tried to break this on 2027-01-01 and reported 15 points. Each is fixed, and has a test where a test can show it.
- On 2027-01-01 the start script of the demo ran on one computer with the real reader. Three made-up papers were read and asked about in a browser, and the logs of all services had none of their words.
