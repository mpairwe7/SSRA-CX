# How Well Documents Are Read

**Measured:** 2027-01-01, reader 1.0.0, models of `libs/ssra_documents/src/ssra_documents/models.lock.json`
**Results in full:** [`evals/reports/document-reading-2027-01-01.json`](../../evals/reports/document-reading-2027-01-01.json)
**Decision:** [ADR-058](../adr/0058-documents-read-on-our-own-computers.md)

## The number that matters

A reader that is wrong and says so costs a person a minute. A reader that is wrong and says nothing can change a tax amount. So the limit is for **silent mistakes**: numbers that were read wrongly and that no rule doubts.

## Results

| Pages | Words found | Numbers read | Silent mistakes | Limit | Right numbers that were doubted |
|---|---|---|---|---|---|
| 20 known, clean | 99.6 % | 1,280 | 1 (0.08 %) | 0.5 % | none |
| 20 known, bad photo | 96.9 % | 1,312 | 1 (0.08 %) | 1 % | 194 |
| **24 unseen, clean** | **99.1 %** | **1,223** | **2 (0.16 %)** | 0.5 % | 21 |
| **24 unseen, bad photo** | **98.5 %** | **1,212** | **0** | 1 % | 230 |

- The **unseen** rows are the ones to trust. The rules were made while looking at the known pages.
- The four silent mistakes are a `0`, two single `1`s and `5.9` for `S.9`. None is an amount or a rate.
- The tax table on page 40 of the Financial Act 2024/2025, a real scan: 23 of 23 rows are right.
- On a laptop a page took 4 to 13 seconds with two threads.

## How it is measured

- The pages come from SSRA's official PDFs. The PDF states their text, and that text is the key. The reader gets only a picture of the page.
- A bad photo is made from the same picture: smaller, slanted, blurred, pale, noisy and strongly compressed.
- The unseen pages were chosen by the SHA-256 of their name, at most three from a file, after the rules were finished.
- The key for the scanned table was typed from the picture by the coding agent. Nobody at SSRA has checked it.

## What this does not show

- **Real documents of visitors.** Receipts, stamps, creases, shadows and handwriting were not tested (`OQ-029`).
- **Arabic numbers.** A test page showed that both models for Latin print take the Arabic digit `٥` (5) for a 0, with a confidence of 1.0. So every number on a page with Arabic text goes to a person. How many of them are right was not measured.
- **Dinka, Nuer, Bari, Shilluk and Zande.** The models do not know `ɛ`, `ɔ`, `ɣ` and `ŋ`, and misread them with a confidence of 0.95 and more. These languages are not supported (`OQ-028`).
- **How often a field is missed.** A value that the rules do not find is not shown. Its share was not measured.

## Measure again

Before each new model and each change of a rule:

```bash
uv run --no-project --with-requirements services/document-reader/requirements.txt --with ./libs/ssra_documents \
  python services/document-reader/measure.py --models DIR --pages native --part 0/4 --out part0.json
# the same for 1/4, 2/4 and 3/4, then:
#   ... measure.py --merge part0.json part1.json part2.json part3.json --out all.json
```

The last command ends with an error when a limit is passed. After a change of a rule, choose new pages for `unseen`, because the old ones are then known.
