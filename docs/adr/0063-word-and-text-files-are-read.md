# ADR-063: Word and Text Files Are Read Too, and a Summary Is the Outline of the File

- **Status:** Accepted for the public R&D demo, where documents are read (ADR-059). Production stays closed (`OQ-012`, `OQ-017`, `OQ-018`).
- **Date:** 2027-01-02
- **Deciders:** SSRA Assist engineering
- **Reversal Cost:** Low. Nothing is stored. Without the two kinds, such a file is refused again.
- **Linked Open Questions:** `OQ-008`, `OQ-017`, `OQ-029`, `OQ-030`
- **References:** [ADR-058](./0058-documents-read-on-our-own-computers.md), [ADR-059](./0059-documents-read-in-the-rd-demo-and-switches-for-staff.md), [ADR-061](./0061-questions-about-attached-files.md), [runbook](../runbooks/document-reading.md), [future concerns](../ai-governance/document-reading-future-concerns.md)

---

## 1. Problem Statement

A visitor of the demo attached a Word file of 16 KB and wrote "summarise the document". The reader knew only PDF and pictures, so the page ignored the file. Other chat products read such a file.

Three things are different from a PDF:

- Nobody draws the page. So no model can compare what the file states with what a person sees.
- A Word file is a zip file with XML in it. Both have well-known ways to fill a memory or to reach out of the file.
- It can hide text in more ways: hidden letters, white letters, tracked changes, comments, the code of fields.

## 2. Options Considered

**How a Word file is opened**

- *LibreOffice makes a PDF of it, and the PDF is read as before.* Then the page is the one that a person sees. But LibreOffice is a large program that hostile files attack, it starts other processes, and it cannot run behind the lock of ADR-059. Not chosen.
- *A package such as `python-docx`.* It leaves out text boxes, footnotes and tracked changes without a word. It is also one more part to watch. Not chosen.
- **Chosen:** our own reader for the text, with `zipfile` and `expat` from the standard library, in the locked process.

**What a summary is**

- *A language model writes it.* No word of a file may reach one (ADR-058, `OQ-030`). Not chosen.
- **Chosen:** the title and the headings of the file in order, with its most important amounts and dates and the first words of its parts, all unchanged.

## 3. Decision

**Kinds**

- `docx` (`application/vnd.openxmlformats-officedocument.wordprocessingml.document`) and `text` (`text/plain`) are read. The bytes decide, as before. A CSV file is text, so it has to be sent as `text/plain`.
- Text is valid UTF-8, or UTF-16 with its mark at the start, without control characters other than tab and line ends.
- HTML, RTF, SVG, XML and programs are text too. They are shown as the letters that they are, and nothing in them is followed. A list of first letters to refuse would be easy to get round, and it would promise a protection that is not there. Sent under their own type, such as `text/html`, they are refused.
- Refused with a fixed word: other zip files and the old `.doc` (`unsupported_kind`), which is also what a Word file with a password looks like. Files with macros, templates, encrypted parts, two parts of one name, and damaged files (`unreadable_word_file`).

**Opening a Word file**

- It happens in the process that can open no file, no connection and no program (ADR-059). The parsers are loaded before the lock.
- At most 2,000 entries, 16 MiB for a part, 32 MiB for all parts that are read, 500,000 elements, 100 elements inside each other, 3,000 rows and 200,000 letters. The bytes are counted while they are unpacked, because the file can lie about its sizes. A file beyond a limit is refused (`too_large_to_open`), and never cut.
- A part with a DOCTYPE is refused, so there are no entities. A relation that leads out of the file is never followed. The name of a part is only looked up in the file, and never used as a path.

**What is read**

- In the order of a reader: the headers of the first page, the text with its tables, what stands in text boxes (once, though the file has it twice), the footnotes, and then the footers and the headers of later pages.
- Tracked changes count as accepted: inserted text is read, and deleted text is not.
- What Word does not show is counted in `hidden_words` and not passed on: hidden letters, letters in the colour of their background, print of 2 points or less, deleted text, headers that no page uses, and a second version of a text box that says something else. Then every number of the file has the doubt `hidden_text_on_page`.
- Macros, comments, the code of fields and embedded files are never read.
- Pictures are not read, and neither are charts, formulas and watermarks. If there is one, the check says `pictures_not_read`.
- Numbers that Word makes itself, such as "1.2" before a heading or the marks of a list, are not in the file. They are left out and not invented.
- A paragraph with more than 400 letters is split where a sentence ends, or else between two words, and never inside a number.

**Tables and columns**

- Between two cells, and between two numbers with a tab or a wide gap between them, stands ` | `. Nobody sees the lines of the table, and `100 200 300` would look like one number.
- A text file is a table if all its rows have the same number of cells, at least two rows with two cells, with a tab, `;`, `|` or `,` between them. Otherwise its rows stay as they were typed.

**Trust**

- Each line has the source `file_only`: the file states it, and nobody compared it with a page. There is no second reading, because nothing can be misread. `models` is empty, and the gateway accepts this for these two kinds only. The other doubts stay, and no value is ever `auto_use`.
- Letters that turn the direction of writing make the numbers of a line doubtful, because such a number looks different from what it is.
- Such a file counts as one page, for the limit and for the pages of a day.

**Questions**

- "Summarise the document", "main points", "what is this about" and the same in Arabic and Juba Arabic get `overview`. If the file has at least three headings and is no known kind of paper, the answer is its outline, in up to 12 rows: the title, the headings, the most important amounts and dates, and the first words below each heading if there is room. `is_heading` marks the headings. Receipts, notices and other known papers answer as before.
- Headings are the paragraphs with a heading style or an outline level, whatever the language of Word. If a file has none of these, a short line counts that is larger than the text, or that is bold and stands right above a text that is not. Many people write headings this way. In scans and PDFs the headings are the rows in large print.
- A question for a rule of a tax, such as "When is PAYE due?", goes to SSRA alone if no file names that tax. This holds from the second question on. With a new file the answer has both parts, as before, because nobody has seen yet what the file says.
- `POST /v1/documents/ask` also takes only `null`s, when no file could be read. The answer is `not_found` without rows, and `about` says whom the question was for: `paper` if it names the file or asks for its content or a summary, and otherwise `ssra`.

## 4. Consequences

- A Word file is read in less than a second, without a model.
- What a person sees in Word can still differ from what is read: a font in the file that draws other letters, letters with a drawing effect or moved off the page, a background colour of the page, and the first or last row of a table in a style of its own. In the last case letters are taken as seen. An officer compares the values with the document, as with a PDF.
- Most unused headers and tracked changes are harmless, and still give the doubt about hidden text. This is on purpose.
- A file without headings gets no outline, but its first rows and main values. A bold line that is no heading, such as a name above a title, can be marked as one. Its words stay the same.
- The printed rows of a question have new fields, so texts that were sealed before an update cannot be opened after it. This is so after every restart.
- A malware scanner matters more than before, because Word files can carry macros. These are refused here, but the scanner comes first (`OQ-017`).

## 5. Confirmation

- `services/document-reader/tests/test_word.py`, `test_plain.py`: order, tables, hidden text, both versions of a text box, numbers over several runs, hostile files, 1,500 damaged files, and 40 random documents whose visible words come out once and in order.
- `services/document-reader/tests/test_pages.py`, `test_server.py`: both kinds through the real locked process and the real service.
- `libs/ssra_documents/tests`, `evals/suites/test_document_questions.py`: kinds, doubts, outlines, and 27 more questions ([results](../ai-governance/document-reading-evaluation.md#questions-about-a-file)).
- `services/agent-runtime/tests/test_document_route.py`, `services/api/tests/test_document*.py`: what the gateway accepts, one page each, and a question without a readable file.
- `tools/drill_documents.py`: both kinds through scanner, gateway and reader with the production files.
- On 2027-01-02 two files that LibreOffice had written were read in the locked process. Headings, a table, a footnote, a text box, a hidden digit and a picture came out as they should. No file that Word itself had written was tested (`OQ-029`).
