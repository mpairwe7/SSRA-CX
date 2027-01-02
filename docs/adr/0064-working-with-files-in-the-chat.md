# ADR-064: A File in the Chat Shows at Once What Can Be Done With It

- **Status:** Accepted for the public R&D demo, where documents are read (ADR-059). The notice about a newer page works everywhere.
- **Date:** 2027-01-02
- **Deciders:** Product owner (better work with uploaded files, a seamless page, and regression tests for it); SSRA Assist engineering (how)
- **Reversal Cost:** Low. It is the page and two checks of the web server.
- **Linked Open Questions:** `OQ-008`
- **References:** [ADR-058](./0058-documents-read-on-our-own-computers.md), [ADR-061](./0061-questions-about-attached-files.md), [ADR-063](./0063-word-and-text-files-are-read.md)

---

## 1. Problem Statement

On 2027-01-02 the product owner attached a Word file to the demo and asked "summarise the document". The answer was "I am not sure that your question is about tax or customs", and a card below repeated half of it. The file could not be read, and the page said so in small print only. Then it sent the question to SSRA without the file.

The same picture showed more: a button over the text of the answer, a file name cut in the middle, two notes about one file, and a page that was older than the release of that day, because the tab had stayed open.

## 2. Options Considered

**A question when no attached file can be read**

- *SSRA answers it without the file* (ADR-061). That is right for "when is PAYE due?" and wrong for "summarise it". Not chosen for every question.
- *The page decides by words of its own.* The lists of words for three languages would then exist twice. Not chosen.
- **Chosen:** the page asks the service that answers questions about files whom the question is for, with `null` in the place of each file.

**A tab that is older than the release**

- *Reload it automatically.* Attached files and a half-written question are only in the page, so they would be gone. Not chosen.
- **Chosen:** a line that says so, with a button. The visitor picks the moment.

## 3. Decision

**Adding a file**

- A file can be chosen, photographed, pasted or dropped anywhere on the page. While a dialog is open, a pasted or dropped file is ignored. If a copied text comes with a file and is more than the name or place of that file, the text is pasted and not the file. The browser never opens it in place of the page.
- The file picker offers the kinds that the service reads, and no others. The page learns them from `media_types` in `GET /api/documents/capability`.
- The file shows its name with the type at the end, its state in words, and a small picture if it is a photo. The picture is made on the device. A press on the name opens the details, where the receipt can be downloaded.
- One line says what happens to the file. That a file was added is said to screen readers only, because others see it.
- Three questions stand ready for one press: what is in the file, its amounts, its dates. The general suggestions of the start page step back as long as a file is there.

**Asking**

- If no attached file can be read and the question is about the file, the answer says why the file cannot be read and what to do. SSRA is not asked. If the question is about tax, SSRA answers as before, and the answer says that it is without the file. If the service does not say within four seconds whom the question is for, SSRA is asked too.
- A file that the page itself refuses, because of a password, a program inside or more than 40 MB, counts as one that cannot be read. Before, it blocked every question until it was removed. It is never sent.
- In a call the reason is said too, without the name of the file.

**Reading the answer**

- Rows of one page stand together under one page number. Headings look like headings. A Word file and a text have no page numbers, because they have no pages until somebody prints them.
- Each doubt and each warning of ADR-058 and ADR-061 stays at its row.
- The button to the latest answer is round and stands beside the text on a wide screen.
- The card "How to contact SSRA" is left out if the answer already ends with the same words.

**Newer page**

- Each answer of the web server names the version of the page in `X-SSRA-Page-Version`: the first 12 characters of the SHA-256 of `apps/web/server.js`. The page compares it with its own in the answers about questions and files. It also asks when somebody comes back to the tab, at most every ten minutes.
- The notice names what a reload ends: the attached files, words in the message box, and a conversation that is not saved.

**Checks**

- `POST /api/documents/check` now refuses a request of another origin, as `/api/documents/ask` does. A browser asks another site before it sends a PDF there, but not before it sends plain text, which the service now reads.
- The page looks for `..` and for macros in the names of the parts of a Word or Excel file. Before, it looked for `../` in the packed bytes, where the three characters also occur by chance, about once in 64 files of 256 KB or more. It saw macros only if their name stood in the first 256 KB.

## 4. Consequences

- On a narrow phone there is no room beside the text, so the round button covers the end of a line until the visitor scrolls down.
- Two web servers with different releases behind one entrance would show the notice although the page is current. The demo has one.
- An Excel file still cannot be read. The page says so at once, and names PDF and a photo as the way.
- The new words in Arabic and Juba Arabic wait for a speaker, as the others do (`OQ-008`).

## 5. Confirmation

- `tests/browser/file-experience.spec.ts` works with files as a visitor does: adding, dropping, pasting, asking by one press and by keyboard, a Word file from start to end, a file that nobody can read or that the page refuses, a file that leaves while its question runs, a service that hangs, the place of the focus and of the round button, and the newer page. Each of 16 faults that were put into copies of the page on purpose makes one of these tests fail.
- `tests/browser/document-questions.spec.ts`: three languages on a phone, and axe in three colour schemes before and after the question.
- `apps/web/tests/documents.test.mjs`, `document-questions.test.mjs`: the origin check, the new fields, and a question without any readable file.
