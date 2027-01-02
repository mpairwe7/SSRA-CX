# How Well Documents Are Read

**Measured:** 2027-01-01, reader 1.0.0, models of `libs/ssra_documents/src/ssra_documents/models.lock.json`
**Results in full:** [`evals/reports/document-reading-2027-01-01.json`](../../evals/reports/document-reading-2027-01-01.json)
**Decision:** [ADR-058](../adr/0058-documents-read-on-our-own-computers.md)

## The number that matters

A reader that is wrong and says so costs a person a minute. A reader that is wrong and says nothing can change a tax amount. So the limit is for **silent mistakes**: numbers that were read wrongly and that no rule doubts.

## Results

| Pages | Words found | Numbers read | Silent mistakes | Right, but doubted | Values read | Silent mistakes | Right, but doubted | Values found |
|---|---|---|---|---|---|---|---|---|
| **24 unseen, clean** | **99.5 %** | **1,165** | **0** | **63** | **399** | **0** | **32** | **385 of 404** |
| **24 unseen, bad photo** | **99.3 %** | **1,167** | **0** | **102** | **399** | **0** | **44** | **386 of 404** |
| 24 older, clean | 99.1 % | 1,223 | 0 | 20 | 85 | 0 | 4 | 85 of 85 |
| 24 older, bad photo | 98.4 % | 1,213 | 0 | 260 | 82 | 0 | 8 | 82 of 85 |
| 20 known, clean | 99.6 % | 1,280 | 1 | 0 | 103 | 0 | 2 | 87 of 91 |
| 20 known, bad photo | 96.8 % | 1,315 | 1 | 192 | 97 | 0 | 2 | 89 of 91 |

A **number** is each number in the text. A **value** is what a visitor sees: an amount, a rate, a date, a TIN or an account number, with its currency or sign. The limit for silent mistakes is 0.5 % on clean pages and 1 % on bad photos, for both.

- The **unseen** rows are the ones to trust. The rules were made while looking at the other pages.
- The two silent mistakes are a single `0` and `5.9` for the section `S.9`. Neither is a value.
- One clean unseen page writes a dash before its amounts, such as `– SSP 213,244,001,162`, and one of the two models missed it in several lines. A dash can be a minus, so all 25 numbers of that page have a doubt.
- No silent mistake in 399 values does not mean that there is none. The values come from 24 chosen pages of official PDFs, so they say nothing about the papers of visitors. A person decides about each value.
- The tax table on page 40 of the Financial Act 2024/2025, a real scan: 23 of 23 rows are right.
- On a laptop a page took 4 to 13 seconds with two threads.

## How it is measured

- The pages come from SSRA's official PDFs. The PDF states their text, and that text is the key. The reader gets only a picture of the page. So this measurement does not cover how the reader compares the picture with text that a PDF states. Only tests check that.
- A bad photo is made from the same picture: smaller, slanted, blurred, pale, noisy and strongly compressed.
- The unseen pages were chosen by the SHA-256 of `file:page` among the pages with five values or more, at most eight from a file. Small rules came after the first measurement: for brackets, for Arabic text, for signs and for numbers that changed places. There was no silent mistake on these pages before them or after them.
- The rules for signs, and for a currency between two numbers, changed once more after the pages were read, so the same readings were scored again. Five unseen pages that were read afresh after that, clean and as bad photos, gave the same counts.
- The older 24 pages were the unseen ones before the security review.
- A number or a value counts as right when the page states it at the same place, so two swapped rates are two mistakes, also on one line where another number is wrong or missing. A piece of a longer number does not count. Four times the tool itself was wrong. It had joined two columns of a table to one number, it had expected an amount before its label because the PDF stores them so, it had cut the key where the reader's box cut a number, and it had left out a minus that stood just before the box. All are corrected, and tests check them.
- The key for the scanned table was typed from the picture by the coding agent. Nobody at SSRA has checked it.

## Questions about a file

`evals/suites/test_document_questions.py` asks 192 questions about 19 made-up papers, in English, Arabic and Juba Arabic ([ADR-061](../adr/0061-questions-about-attached-files.md)). Measured on 2027-01-01, and with Word and text files ([ADR-063](../adr/0063-word-and-text-files-are-read.md)) on 2027-01-02:

| | Questions | Right kind of answer | Right about whom to ask | All wanted rows quoted | All of it |
|---|---|---|---|---|---|
| `dev`, used to write the rules | 81 | 81 | 81 | 69 of 69 | 81 |
| `dev`, questions about Word and text files | 27 | 27 | 27 | 24 of 25 | 26 |
| `test`, where only the counts were looked at | 84 | 78 | 79 | 63 of 70 | 76 |

In no case did an answer quote a row that the file does not have, mix up two files, show a misread number without its doubt, or say yes or no to "is this real?". In 52 test answers, 20 other rows were quoted beside the wanted ones.

These are the numbers after the changes that followed the independent review of 2027-01-01. Before them, 80 test questions were right about whom to ask, and 77 in all. Since then a question that names a tax always goes to SSRA too, and one test question was written for the earlier rule. Its expected answer was left as it was. The rules changed once more after the code review of 2027-01-02, and the numbers stayed the same.

The 27 questions about Word and text files were written after the rules for them, by the same author, and measured once. 17 of them ask for a summary or for what the file is. One is not answered: "what is the rent of a large stall?" finds the heading "Rent of a stall" and not the row "Large | SSP 95,000", because the names of the columns do not help in a table with two columns. These rules changed no number of `test`, which has no Word or text file.

One author wrote the rules, the papers and the questions. So real questions will do worse. The wordings in Arabic and Juba Arabic have not been checked by a speaker (`OQ-008`).

## What this does not show

- **Real documents of visitors.** Receipts, stamps, creases, shadows and handwriting were not tested (`OQ-029`).
- **Files that Word itself wrote.** The tests build Word files by hand, and two came from LibreOffice.
- **Arabic numbers.** A test page showed that both models for Latin print take the Arabic digit `٥` (5) for a 0, with a confidence of 1.0. So each number that is read from the picture of a document with Arabic text has a doubt. How many of them are right was not measured.
- **Dinka, Nuer, Bari, Shilluk and Zande.** The models do not know `ɛ`, `ɔ`, `ɣ` and `ŋ`, and misread them with a confidence of 0.95 and more. These languages are not supported (`OQ-028`).
- **Missed values.** On unseen clean pages, 19 of 404 values were not found as they stand on the page. Six of these are amounts that lost the dash before them. The page says that a value can be missing from the list.

## Measure again

Before each new model and each change of a rule:

```bash
PYTHONPATH=libs/ssra_documents/src uv run --no-project --with pydantic==2.14.4 \
  --with-requirements services/document-reader/requirements.txt \
  python services/document-reader/measure.py --models DIR --pages unseen --part 0/4 --out part0.json
# the same for 1/4, 2/4 and 3/4, then:
#   ... measure.py --merge part0.json part1.json part2.json part3.json --out all.json
```

The last command ends with an error when a limit is passed or a part is missing. If you looked at the mistakes on the `unseen` pages to change a rule, first choose new pages, because the old ones are then known. Then do the same with `--pages second` and `--pages native`, to see whether an old mistake has come back.
