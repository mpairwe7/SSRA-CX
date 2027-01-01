# Document Reading: What Can Go Wrong Later, and What to Do

**Written:** 2027-01-01. **Look at it again:** every quarter, and after each event in the column "When it becomes real".
**Decision:** [ADR-058](../adr/0058-documents-read-on-our-own-computers.md) · **Operation:** [runbook](../runbooks/document-reading.md)

Each concern has a sign that somebody can see, a strategy, and an owner who decides. "Today" says what already protects us.

## Mistakes in reading

| Concern | When it becomes real | Today | Strategy | Owner |
|---|---|---|---|---|
| **A wrong number that nobody doubts.** On 24 unseen pages of official PDFs there was none in 2,332 numbers, clean and as bad photos. On the 20 pages that the rules were made with there were two in 2,595. Nobody has measured real papers. | An officer corrects a value that had no doubt | A second model reads each line of Latin print in which the first one found a digit, rules for letters, signs and groups, no value is ever `auto_use` | Keep each such page, without personal data, as a test. Two in a quarter: stop `use_with_warning` for that kind of field until a rule finds it. | SSRA Domestic Tax |
| **People stop checking**, because the reading is mostly right | Officers confirm nearly everything within seconds | Each value has its own doubts in words. The record keeps what the machine had read. | Mix in pages with a known mistake, and measure how many are noticed. Show a value only after the officer has typed it, for amounts above a limit that SSRA sets. | SSRA Operations |
| **Visitors send worse papers than we tested:** stamps, folds, handwriting | More than a third of the checks say `partly_legible` or `not_legible` | The page says what to do better in the next photo | Get 200 real papers with names removed ([OQ-029](../open-questions.md#oq-029--real-documents-to-measure-with)), measure, and only then widen the use | SSRA Domestic Tax |
| **Arabic digits.** Both models for Latin print take `٥` (5) for a 0 and are sure of it. | SSRA publishes tables with Arabic digits, or visitors send them | In a document with Arabic text, each number that was read from the picture has a doubt. A number that the PDF states does not get this doubt when the picture shows the same. | Train or choose a second model that knows these digits, and measure it on 30 pages before this doubt is dropped | Engineering |
| **A wrong row as an answer.** The rules find words, not meaning. Of 84 test questions 76 were answered fully right, and the author of the rules also wrote the questions. | Visitors say that the answer does not fit, or `not_found` is more than a third of `ssra_document_questions_total` | The answer shows the printed row with its page and says when nothing fits. It never answers in its own words | Collect questions of real visitors, with their consent and without the papers (`OQ-009`), and measure the rules with them before they are changed | Engineering |
| **Languages that the models cannot read** | SSRA publishes forms in Dinka, Nuer, Bari, Shilluk or Zande | The reader cannot tell in which language a paper is. Only who uses the page in one of these languages is told that it is not supported. Numbers are still read twice and doubted by the same rules. | Collect printed pages with typed text, train the recogniser, measure it with the same limits ([OQ-028](../open-questions.md#oq-028--languages-that-the-reader-cannot-read)) | SSRA Communications |
| **Tables over two pages, merged cells, footnotes** | A draft of an act has a rate in the wrong row | A table with an irregular form is doubted as a whole. A person compares each draft. | Compare PP-StructureV3 and Docling with our own tables on 30 pages. Change only if silent mistakes fall. | Engineering |

## Attacks

| Concern | When it becomes real | Today | Strategy | Owner |
|---|---|---|---|---|
| **Instructions inside a document** ("ignore your rules") | A language model is to read the text of documents | No language model sees this text. Text that the page does not show is counted and not passed on, apart from a second reading for a person where a line differs a little. On a turned page or under a picture that fills the page, stated text is ignored without a count. | Keep it so. If it must change: a new decision record, text marked as data, no tools in that turn, and the red-team set first. | AI Governance |
| **Forged papers** that look right | Somebody hands in a printout of a check as proof | The page says that SSRA has not verified the document and that the reading decides nothing | Never use a reading as proof. Compare the number with SSRA's own record ([OQ-024](../open-questions.md#oq-024--boss--commercial-bank-tsa-block-account-receipt-reconciliation-api)). | SSRA Finance |
| **Letters with a wrong bank account** | Reports of payments to unknown accounts | An account number always goes to a person, with a warning not to pay because a paper names it | Compare the number with the official list of channels, and offer a scam report ([OQ-011](../open-questions.md#oq-011--anti-impersonation-official-channel-registry)) | SSRA SecOps |
| **A file that breaks a parser** | A security notice for PDFium, Pillow or ONNX Runtime | Scan first, a child process that can open no file and no connection (ADR-059), a container without rights and without a way out. The R&D demo has neither a scanner nor a container of its own for the reader, so there the child process is the fence | Follow the notices. A fix may skip the seven days ([exceptions](../runbooks/dependency-security-exceptions.md)). Until then stop the reader. | SSRA SecOps |
| **New malware that the scanner does not know** | The scanner finds nothing for months, or a file is found later | A list that is too old closes the check. The limit is three days, and `SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS` can raise it to at most 30. The answer never says that a file is harmless. | Add a second scanner of another maker. Send the EICAR test file each week. | SSRA SecOps |
| **Slow senders fill the entrance.** 16 uploads may be on their way at once, and nginx has no limit for the time of a whole upload. | Status 429 for `/api/documents/check` in the log of the entrance while the reader is idle | One upload for each address or IPv6 network, 16 together, more than the two that the web server works on. An upload that pauses for 15 seconds is ended. | Count these answers in an alert once the logs are collected centrally. If it happens: let the page ask for a short-lived ticket before the upload. | SSRA SecOps |
| **One sender uses up the pages of a day** | The alert `SsraDocumentPagesUsedUp` | Limits for each visitor at the entrance and in the web server. A refused photo costs one page. | Give each visitor a share of the day. This needs a count for each address, so ask Legal first ([OQ-009](../open-questions.md#oq-009--legal-retention-taxpayer-secrecy--fiscal-calendar-confirmation)). | SSRA SecOps |

## Suppliers and rules

| Concern | When it becomes real | Today | Strategy | Owner |
|---|---|---|---|---|
| **The maker of the models is Baidu**, which the United States put on its list under Section 1260H on 2026-06-08 | A donor or a partner asks where components come from | The files are pinned, run without a network and send nothing. The [bill of materials](../../infra/observability/cyclonedx-sbom.json) names them. | SSRA decides ([OQ-012](../open-questions.md#oq-012--procurement-open-source-licensing--sanctionsexport-compliance)). The contract of a reading knows no maker, so another engine can take the place. Measure a second engine before it is needed. | SSRA Procurement and Legal |
| **Files vanish or change at the publisher** | `fetch_document_models.py` fails | Digest and size are pinned | Keep a copy in SSRA's own registry ([OQ-018](../open-questions.md#oq-018--artifact-and-model-trust)) | SSRA ICT |
| **Parts that report home.** ONNX Runtime does so by default since version 1.29. | An update changes the switch | Switched off in code and images, checked by `task lint`, and the network has no way out | At each update read the privacy page of the part, and look at the connections of a running container | Engineering |
| **ClamAV has the licence GPL-2.0** | SSRA wants it inside our images | We only speak its protocol | Keep it a service of its own | SSRA Legal |
| **Somebody wants to keep documents**, for cases or for training | A case needs the paper as evidence | Nothing is kept | First decide the purpose, the time, the encryption and who may look ([OQ-031](../open-questions.md#oq-031--keeping-documents)). Never use them for training without a written approval. | SSRA Legal |
| **The assistant is to read documents by itself**, or to explain them in its own words | A wish for a summary, a translation or advice about a paper | Visitors can ask about a file, and rules answer with its printed rows ([ADR-061](../adr/0061-questions-about-attached-files.md)). No language model and no tool sees it | SSRA gives the tool a risk tier first ([OQ-030](../open-questions.md#oq-030--document-reading-as-a-tool-of-the-assistant)). A sketch is below. | AI Governance |

## Operation

| Concern | When it becomes real | Today | Strategy | Owner |
|---|---|---|---|---|
| **Too slow at the end of a tax period** | `busy` in more than one of ten answers | One document at a time for each reader, a clear message, a limit for the day | Start more readers (`--scale document-reader=2`, not tried yet). Each used 1.2 GB of memory in a test, and has two processor cores. A graphics card is not needed for it. | SSRA ICT |
| **Long documents.** A visitor's document may take 90 seconds, which is enough for about ten pages. | `time_limit_exceeded` in more than one of twenty answers | Five pages by default, and the page asks for fewer pages | Take the document, answer at once with a ticket, and read it in a queue. This keeps the document for minutes, so `OQ-031` comes first. | SSRA ICT |
| **The certificate between gateway and reader runs out.** It lives 24 hours. | `failure=certificate`, `ConnectError` or `ReadError` in the log of the gateway while the reader runs, and the alert `SsraDocumentReaderFailing` | The OpenBao agent replaces it every day, and the reader loads it for each connection. Without a valid one nothing is read, and nothing travels in the open. | Watch the age of every file in `SSRA_PKI_DIR` and warn after 12 hours, for all services together | SSRA ICT |
| **A newer model gives other results** | Somebody asks why two readings of one paper differ | Each reading has the version and the digests. The gateway refuses other models. | Measure before each change. Keep the old files as long as decisions that rest on them can be challenged. | Engineering |
| **Nobody can rebuild a reading later** | A taxpayer objects | The reading names the digest of the document, the models and each doubt. With the same paper it can be made again. | When officers work with readings, store the reading and their decision in the audit log, without the paper (`OQ-014`, `OQ-031`) | SSRA Internal Audit |

## A sketch for a tool, if SSRA wants one

This is not built. It shows what would have to be agreed.

- **Name:** `documents.read_attached`. **Argument:** the opaque reference of a file that this visitor attached in this conversation. Never a path, an address or the content.
- **Answer:** the fields with status, doubts, page and place, and the digest and versions. No free text.
- **Tier:** SSRA gives it. Reading a visitor's own paper without an account could be `T0`. Linking it to a taxpayer could not.
- **Rule for answers:** a number from a document is never a source for a tax rate or a deadline. The answer names it as "your document says" and asks the person to compare.
- **Before it opens:** tests with instructions inside documents, in every supported language.
