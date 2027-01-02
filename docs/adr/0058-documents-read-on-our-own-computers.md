# ADR-058: Documents Are Read on Our Own Computers, and Every Number Is Doubted First

- **Status:** Accepted. The reading is switched off until SSRA approves it (`OQ-017`). Since [ADR-059](./0059-documents-read-in-the-rd-demo-and-switches-for-staff.md) it is on in the public R&D demo, for evaluation. Since [ADR-061](./0061-questions-about-attached-files.md) visitors can also ask about a document, still without a language model. Since [ADR-063](./0063-word-and-text-files-are-read.md) Word and text files are read too, without a model.
- **Date:** 2027-01-01
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Medium. The contract of a reading is stored with each knowledge draft.
- **Linked Open Questions:** `OQ-008`, `OQ-012`, `OQ-014`, `OQ-017`, `OQ-018`, `OQ-028`, `OQ-029`, `OQ-030`, `OQ-031`
- **References:** [ADR-019](./0019-fail-closed-reference-runtime-mode.md), [ADR-029](./0029-document-intake-preflight-and-truthful-inspection-ux.md), [ADR-055](./0055-stop-switches-shared-limits-and-caller-watch.md), [ADR-057](./0057-entrance-and-network-tiers.md), [runbook](../runbooks/document-reading.md), [measurements](../ai-governance/document-reading-evaluation.md), [future concerns](../ai-governance/document-reading-future-concerns.md)

---

## 1. Problem Statement

Two flows need the words of a document, and neither had them:

- **Visitors** ask whether a letter or a receipt is good enough to hand in. The chat page checked the format of a file in the browser and could not read it.
- **The knowledge base** rests on 35 passages that people typed. The 40 official PDFs are 37 different files with 1,871 pages. Sixteen of them, the Financial Act 2024/2025 included, consist of pictures only, so no search finds a word in them.

A reader of pictures makes mistakes, and they do not look like mistakes. In our first trials a wrong letter or digit often had a confidence above 0.95. A tax rate or an account number that is wrong in one digit is worse than none.

## 2. Options Considered

**What reads the pages**

- *PaddleOCR with its own framework, and PP-StructureV3 for tables.* This is what the request for this work named. It brings a second machine-learning framework into the stack. Not chosen: the same models exist as ONNX files, which the ONNX Runtime that we already use can read.
- *PaddleOCR-VL, a model that writes the text of a page.* Such a model can write words that are not on the page, and one cannot point to the place of a digit. Not chosen and not tried.
- *Docling.* The master prompt names it. Not tried.
- *`paddleocr-mcp`.* One setting of it sends files to a service of the vendor. Not chosen.
- **Chosen:** five pinned ONNX files of PaddleOCR, 52 MB, on the processor, with a small program of our own for lines, tables and the order of reading.

**Where it stands**

- *A tool for the model (MCP).* A tool needs a risk tier, and only SSRA gives one. The model would also decide when a document is read. Not chosen now, see `OQ-030`.
- **Chosen:** a service that only `agentgateway` can reach, and a route of the gateway that only the core API can use. No model calls it, and no model sees its text.

**What makes a number trustworthy**

- *A limit for the confidence.* It misses the mistakes that matter.
- **Chosen:** rules that do not ask the recogniser. A second model with other training data reads every line with a number again. A number is doubted when the two differ, when it has letters such as `O` or `l` in it, when its groups of digits are unusual, or when the two models disagree about much of the page.

**What is kept**

- *Store the document for later questions.* Nobody has decided for how long and on which legal basis.
- **Chosen:** read and forget. Nothing is written to a disk, to a log or to a conversation.

**The malware scan**

- *Pack ClamAV into our images.* Its licence is the GPL, which `OQ-012` leaves open.
- **Chosen:** our program only speaks the protocol of a `clamd` that the operator runs.

## 3. Decision

```mermaid
flowchart LR
  V[Chat page] -->|file, after a clear yes| W[Web server]
  W --> A[Core API]
  A -->|1. scan| C[clamd of the operator]
  A -->|2. own token, T0| G[agentgateway]
  G -->|own token| R[document-reader]
  R -.->|no way out| X((network))
  P[Official PDF] --> B[read_file.py] --> D[Draft with marks] --> H[Person compares] --> K[Approved snapshot]
```

**The reader (`services/document-reader`)**

- A separate child process opens the file, with limits for memory, time and open files. The time limit of a document also holds inside a page, and a strip more than ten times as long as wide is refused, because the models would blow it up until the memory is full. The process with the models sees only pixels and text.
- Each page is judged by itself. Text that the PDF states is used where the page shows the same: the same numbers in the same order, with sign and separators, and the same words apart from one misread letter of a longer word. Elsewhere what the page shows counts, and the difference is a doubt. A stated word that stands somewhere else on the page gives none. So an added "not" or two swapped rates never pass as the text of the page.
- Text under a picture that fills the page is the guess of another machine: in the signed Taxation Amendment Act 2012 it says `l0%` where the page shows 10%. It does not count, and neither does the text of a turned page.
- What somebody typed into a PDF form is drawn before the page is read, because the file keeps it apart from the page.
- Text that the file states and the page does not show is counted and not passed on, and the result says that it was there. There are two exceptions. On a turned page, or under a picture that fills the page, the stated text is not looked at, so it is not counted. Where a line shows nearly the same, the stated text is its second reading. Words of one or two letters are counted only where a line states nothing longer, such as "no" where the page shows "go".
- The models are files that an operator puts in place. Each must have the SHA-256 in `libs/ssra_documents/src/ssra_documents/models.lock.json`, or the reader does not start. The image has no weights (`OQ-018`).
- ONNX Runtime reports its use to Microsoft by default. It is switched off in the program and in every image that has it, and `task lint` checks the images.

**The contract (`libs/ssra_documents`)**

- A reading names the digest of the document, the version of the reader, and the name and digest of each model. Each line has its box, its confidence, its source and the second reading. If the text of the file and the second model both contradict the numbers of a line, the second reading is empty: it confirms nothing, and the line counts when the readings of a page differ too often.
- On a page with Arabic text the second model does not count, and in the whole document each number that was read from a picture has a doubt, because both models for Latin print take the digit `٥` (5) for a 0.
- A minus counts as part of its number, also before the currency or with a space, and so do brackets around an amount such as (5,000). A value has a doubt when a dash or such brackets stand outside it, as in `Refund - 5,000 SSP`, and when its currency stands between two numbers.
- A value also gets a doubt when the number on the page goes on beside it, when the calendar lacks the date, or when the second reading has other letters, such as `USD` for `SSP`.
- A page that cannot be read in full is refused. An answer with more values than it shows says so.
- A field is never `auto_use`. A taxpayer number and an account number are always `review_required`. Every other field is at best `use_with_warning`.
- A correction such as `1,250,000` for `1,25O,000` is a suggestion next to the value. It never replaces the value.
- Only English, Arabic and Juba Arabic are supported. In the other languages the models misread every letter such as `ɛ`, `ɔ`, `ɣ` and `ŋ`, with high confidence (`OQ-028`).

**The gateway (`POST /v1/document-readings`)**

- It has a token of its own, which opens no model and no tool. Outside reference mode each token has at least 32 characters, and the reader never gets one that opens the gateway. It takes only `T0`, one document of at most 10 MiB and 20 pages.
- The address of the reader must be local or private in every mode. No setting allows a hosted service.
- It limits the pages of a day for all visitors together, and obeys the stop switch `document-reader` (ADR-055).
- It checks the reply: the digest of the document, the approved models and the number of pages.
- Outside reference mode it reaches the reader only over TLS 1.3, with a certificate of the internal authority on both sides (ADR-051). The reader loads its certificate for each connection, because it is replaced every day. Without one it does not start. The file `infra/compose/docker-compose.documents.prod.yml` sets this up.

**The core API (`/v1/documents/capability` and `/v1/documents/check`)**

- Off by default. Outside reference mode it also needs the reference of SSRA's approval (a word such as `pending` is none), a scanner, TLS and a certificate for the gateway. A wrong value closes it.
- The scan comes first. A scanner that is silent, that has an old list of malware or that gives an unknown answer closes the check.
- The answer has the values that were found with their doubts, and no other text of the document.
- In reference mode without a scanner the answer says that the file was not scanned.

**People**

- A visitor sees what was read, what is doubted and why, and that it is no decision of SSRA.
- A decision of an officer about a field keeps what the machine had read, who decided and when. The viewer for officers still has no page, because staff cannot sign in yet (`OQ-014`).
- `tools/draft_from_readings.py` makes a draft for the knowledge base. Every doubted number has a mark, and so has a line in which the two readings have other words. No part of the system reads a draft. Only text that a person has compared with the page goes into a snapshot.

## 4. Consequences

- ADR-029 stays in force for the checks in the browser. Its sentence that the server never reads a document now holds only while the reading is off.
- The two older routes under `/v1/identity-link/` stay closed and name the new one.
- A page takes several seconds. One reader reads one document at a time.
- Right numbers are doubted too, mostly on bad photos. That costs a person time, and it is the price for few silent mistakes.
- A new model file changes the lock file. It needs a new measurement first.
- Words of a document never reach a language model. If that is wanted later, it needs a decision of its own, because a document can carry instructions (ASI01).

## 5. Confirmation

- `libs/ssra_documents/tests/test_fields_property.py` makes lines at random and changes one value in one of the two readings. Each change must have a doubt, no value may be made up, and none may be lost.
- `services/document-reader/measure.py` with `evals/datasets/document-reading-key.json`. Its limits stop a worse model: on clean pages at most 0.5 % of the numbers may be wrong without a doubt, on bad photos at most 1 %. The results are in the [measurements](../ai-governance/document-reading-evaluation.md).
- `services/document-reader/tests`, `libs/ssra_documents/tests`, `services/agent-runtime/tests/test_document_route.py`, `services/api/tests/test_documents.py`, `apps/web/tests/documents.test.mjs`.
- `libs/ssra_security/tests/test_supply_chain_policy.py`: an image with ONNX Runtime must switch its reports off.
- `tools/drill_documents.py` (CI job `document-reader`) starts reader, gateway and core API with the production files. Only the gateway reaches the reader, and only with a certificate, the reader reaches nothing, malware is refused, nothing is read without the scanner, and no log has a word of the page.
- The image was started on 2027-01-01 with Podman 5.4.2, read-only, without rights and on a network without a way out. It read a PDF and a photo and refused a picture that is made to fill the memory.
