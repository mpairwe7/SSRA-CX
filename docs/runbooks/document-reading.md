# Runbook: Reading Documents

**Checked:** 2027-01-02
**Why it is built this way:** [ADR-058](../adr/0058-documents-read-on-our-own-computers.md), for Word and text files [ADR-063](../adr/0063-word-and-text-files-are-read.md)

Use this runbook to switch the reading of documents on, to keep it healthy, to stop it, and to make drafts for the knowledge base from scanned acts.

Visitors can have a document checked only while this is on. By default it is off. The chat page then says that the document is not read. In the public R&D demo it is on, for evaluation ([ADR-059](../adr/0059-documents-read-in-the-rd-demo-and-switches-for-staff.md)).

## Try it in the R&D demo

1. Open [the demo](https://landwind22-ssra-assist.hf.space), choose `+` beside the question, and add a PDF, a photo, a Word file (`.docx`) or a text file. Use SSRA's published PDFs or a made-up paper. Never use a real paper of a taxpayer: the demo is public and has no malware scanner.
2. Type a question about the file and send it, for example "What is in this file?", "How much is it?" or "Should I pay?". Ask again, or attach up to three files and compare them. To see all fields of one file, open it in the list and choose **Read this document**. Up to two pages are read, unless `SSRA_DOCUMENT_MAX_PAGES` in the settings of the Space says otherwise. A page takes some seconds, and a dense scan much longer.
3. Compare each value and each doubt with the paper. What was read is not kept, so write down what was wrong, and how the paper looked.

**Switch it off and on:** sign in as an admin and open `/admin` or `/admin/flags`. The panel **Documents** has two switches:

- **Attachments** off: nobody can add a file or a photo, and nothing is read.
- **Document reading** off: files can be added, but none is sent or read.

The server obeys at once, for all visitors. A chat page that is already open notices that attachments are off when a file is added next, and that they are on again when the person comes back to the page. The sign-in of the demo lasts five minutes, and the panel says when it has ended. An auditor sees the switches and cannot change them. The log of the Space has a line `document_switch_changed` with the staff number, the switch and the time.

After a restart of the Space both are on again. To keep the reading off, set the variable `SSRA_DOCUMENT_READING` to `off` in the settings of the Space. The panel then says so, and its switch cannot open it. Production has no such panel yet, because staff cannot sign in there (`OQ-014`). Use [Stop it](#stop-it).

## Before production

| Needed | Who | Open question |
|---|---|---|
| Written approval with a reference number | SSRA ICT, SecOps and Legal | [OQ-017](../open-questions.md#oq-017--document-scanning-ocr-and-evidence-guidance) |
| A ClamAV server (`clamd`) in the internal network | SSRA SecOps | OQ-017. ClamAV has the licence GPL-2.0. |
| A decision about models made by Baidu | SSRA Procurement and Legal | [OQ-012](../open-questions.md#oq-012--procurement-open-source-licensing--sanctionsexport-compliance) |
| Trust in the model files | SSRA SecOps | [OQ-018](../open-questions.md#oq-018--artifact-and-model-trust) |
| A test with documents that visitors really bring | SSRA Domestic Tax | [OQ-029](../open-questions.md#oq-029--real-documents-to-measure-with) |

Do not use reference mode to get around one of them.

In production no visitor gets to it yet. The web server and the entrance wait until the core API and the runtime are healthy, and both answer 503 until `OQ-015` is settled. Only `/v1/documents/` of the core API works before that.

To see the whole path with the production files, without real data, run `task documents:drill -- FOLDER_OF_THE_MODELS`. It starts reader, gateway, core API and Valkey with synthetic certificates, checks them and removes everything.

## Switch it on

### 1. Get the models

```bash
uv run python tools/fetch_document_models.py /srv/ssra/document-models
```

It downloads five files (52 MB), each from a pinned revision, and checks each digest. For a computer without internet, run it elsewhere and carry the folder over. `--check-only` checks a folder and downloads nothing. The user 10001 must be able to read the folder.

### 2. Make two secrets

Both need at least 32 random characters, and they must differ from each other and from `gateway_internal_token`.

| File in `/run/ssra-secrets` | Who shows it to whom |
|---|---|
| `document_gateway_token` | The core API to the gateway. It opens the document route and nothing else. |
| `document_reader_token` | The gateway to the document reader |

With OpenBao, put both values into `secret/data/ssra/prod/documents` and add these blocks to `infra/openbao/openbao-agent.hcl`. They are not in the file, because the agent stops when a secret is missing.

```hcl
template {
  destination          = "/run/ssra-secrets/document_gateway_token"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/documents\" }}{{ .Data.data.gateway_token }}{{ end }}"
}

template {
  destination          = "/run/ssra-secrets/document_reader_token"
  perms                = "0440"
  error_on_missing_key = true
  contents             = "{{ with secret \"secret/data/ssra/prod/documents\" }}{{ .Data.data.reader_token }}{{ end }}"
}
```

Without OpenBao, for the local stack:

```bash
secrets="$HOME/.config/ssra-cx/secrets"   # never inside the repository
install -d -m 0700 "$secrets"
for name in document_gateway_token document_reader_token; do
  openssl rand -hex 32 > "$secrets/$name" && chmod 0444 "$secrets/$name"
done
export SSRA_DOCUMENT_GATEWAY_TOKEN_FILE="$secrets/document_gateway_token"
export SSRA_DOCUMENT_READER_TOKEN_FILE="$secrets/document_reader_token"
```

In production the reader also needs its own certificate, in the folder `document-reader` of `SSRA_PKI_DIR`. The OpenBao agent writes `ca.crt`, `client.crt` and `client.key` there and replaces them every day, as for the other services.

### 3. Prepare the scanner (production)

- Put `clamd` on the network `documents_net`, or on a computer that only the core API can reach.
- Keep `EnableVersionCommand` on. The core API asks for the date of the malware list and refuses one that is older than `SSRA_DOCUMENT_SCANNER_MAX_AGE_DAYS`.
- Set `StreamMaxLength` to 10 MiB or more. Otherwise large documents end with `scan_unavailable`.
- Set `AlertExceedsMax yes`. Otherwise `clamd` may call a file clean that it did not scan to the end.
- Add the port to `infra/security/listeners.yaml` and to `infra/edge/nftables-sovereign.conf`. `task lint` names what is missing.

### 4. Set the values

All settings are in the [settings runbook](./configuration.md#reading-of-documents-adr-058). Production needs these:

```bash
SSRA_DOCUMENT_READING=on
SSRA_DOCUMENT_READING_APPROVAL=<reference of the written approval, such as SSRA/ICT/2027/014>
SSRA_DOCUMENT_SCANNER_ADDRESS=clamd:3310
SSRA_DOCUMENT_GATEWAY_URL=https://agentgateway:8090
SSRA_DOCUMENT_GATEWAY_TOKEN_FILE=/run/ssra-secrets/document_gateway_token
SSRA_DOCUMENT_READER_TOKEN_FILE=/run/ssra-secrets/document_reader_token
SSRA_DOCUMENT_MODELS_HOST_DIR=/srv/ssra/document-models
```

`task settings:check -- --target production --env-file .env.production` names what is missing or cannot be read.

### 5. Start

```bash
# local: the folder of step 1, and the reading switched on
export SSRA_DOCUMENT_READING=on SSRA_DOCUMENT_MODELS_HOST_DIR=/srv/ssra/document-models
docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.documents.yml up -d --build --wait
# production
docker compose --env-file .env.production -f infra/compose/docker-compose.yml \
  -f infra/compose/docker-compose.prod.yml -f infra/compose/docker-compose.documents.yml \
  -f infra/compose/docker-compose.documents.prod.yml --profile prod up -d --wait
```

The last file makes the gateway and the reader talk over TLS. Without it the gateway refuses the reader.

In production this command ends with an error while `OQ-015` is open, because the core API never becomes healthy. The reading works all the same. Check it as follows.

### 6. Check

1. Ask the core API: `GET /v1/documents/capability`. It must say `"available": true` and, in production, `"malware_scan": "clamd"`.
2. Send the harmless EICAR test file inside a PDF. The answer must be 422 with `malware_found`, and the reader must not have seen it.
3. Send a page without personal data and compare each value with the paper.

If it says `"available": false`, `closed_because` has the reason:

| Word | Meaning |
|---|---|
| `off` | `SSRA_DOCUMENT_READING` is not `on` |
| `not_approved` | The reference of the approval is missing, or it is no reference: it needs at least six characters with a digit |
| `scanner_missing` | The address of the scanner is missing |
| `misconfigured` | A value is wrong, a token is missing or too short, or the gateway has no `https://` address or no certificate |

The web server adds two words of its own in `GET /api/documents/capability`: `switched_off` (an admin switched it off on the dashboard) and `unreachable` (the core API did not answer). Its field `attachments` says whether visitors can add files.

The panel uses `/api/admin/document-switches` of the web server. `GET` shows the switches, and `POST` with `{"name": "attachments" or "reading", "on": true or false}` changes one. It refuses with `STAFF_SESSION_REQUIRED` (401, the session has ended), `ADMIN_ROLE_REQUIRED` (403, another role), `STAFF_CONSOLE_REQUIRED` (403, outside reference mode) or `INVALID_SWITCH` (400).

## Stop it

```bash
# local
task switches -- off model document-reader --by NAME --reason TEXT
# production, where only the operator's account can stop something
docker compose --env-file .env.production -f infra/compose/docker-compose.yml \
  -f infra/compose/docker-compose.prod.yml --profile operator run --rm switches \
  off model document-reader --by NAME --reason TEXT
```

Each gateway obeys within about 2 seconds. To open it again, use the same command with `on model document-reader`. To remove it for longer, set `SSRA_DOCUMENT_READING=off` and start the core API again. Nothing has to be deleted, because no document was kept.

## When something is wrong

| What you see | What it means | What to do |
|---|---|---|
| `closed_because` is `switched_off` | An admin has switched attachments or reading off on the dashboard | Look at the panel **Documents**, or for `document_switch_changed` in the log of the web server |
| `The reader of documents exited (status …); starts left: …` in the log of the Space | The demo starts a reader that ended again, five times at most. Status 137 means that it was killed, mostly because the memory was full | Look for the error above this line. After the last start, restart the Space |
| The reader does not start: `The process that opens documents cannot be locked` | The computer is neither x86-64 nor 64-bit ARM, or its container rules forbid `seccomp` | Use another computer, or allow a process to restrict itself. Do not remove the lock |
| `scan_unavailable` | The scanner is silent, its list is too old, or it gave an unknown answer | Look at `document_scan_failed cause=` in the log of the core API |
| `reading_unavailable` | The gateway gave no usable reading | Look at `document_reader_failed failure=` in the log of the gateway. After a new installation, or when Valkey has lost its data, the reading is stopped until the operator confirms the list of stops. First stop again everything that has to stay stopped, also other models, tools and channels, because after that only the list in Valkey counts ([general steps](./README.md)). Then run the command of [Stop it](#stop-it) with `confirm --by NAME` |
| `document_token_refused cause=` in the log of the gateway | `too_short`: the token needs 32 characters. `same_as_internal_token`: each token must be its own. `unreadable_file`: the file is missing or not readable | Make a new secret and start the gateway and the core API again |
| `failure=certificate`, or `failure=ConnectError` or `ReadError` although the reader runs | The certificate of the gateway or of the reader is missing or has run out, or they are of different authorities | Look for `connection_failed error=` and `certificate_not_loaded` in the log of the reader, and at the dates of both `client.crt` files. New files count at once |
| `failure=address_without_tls` | `SSRA_DOCUMENT_READER_URL` begins with `http://` outside reference mode | Add `docker-compose.documents.prod.yml` to the command, or correct the address |
| The reader does not start and names `SSRA_DOCUMENT_READER_PKI_DIR` or the certificates | The folder `document-reader` of `SSRA_PKI_DIR` is missing or incomplete, or the file `docker-compose.documents.prod.yml` was left out | See steps 2 and 5 |
| `failure=other_models` or `other_kind` | The reader has other model files than this version expects, or calls the file another kind. A gateway and a reader of different versions do this too | Compare the versions of both images |
| The reader does not start: `ModelRefusedError` | A model file is missing or has another digest | Run `uv run python tools/fetch_document_models.py DIR --check-only` |
| `busy`, or status 429 from the entrance | Another document is being read, or 16 documents are on their way in | Normal. If it stays so, add `--scale document-reader=2` to the start command (not tried yet), or let `SSRA_DOCUMENT_READER_URL` name a faster computer |
| `daily_limit_reached` | Fewer pages are left of `SSRA_DOCUMENT_PAGES_PER_DAY` than the document may need. A shorter one may still pass | Find out why before you raise it |
| `document_malware_found` in the security events | A document had malware. It was not read | Follow the [incident runbook](./security-incident-and-cra-reporting.md) if it repeats |

The counter `ssra_document_readings_total` of the gateway has the results `ok`, `refused`, `busy`, `failed`, `stopped` and `over_budget`. Two alerts use it: `SsraDocumentReaderFailing` and `SsraDocumentPagesUsedUp`. The gateway also measures the time of each reading in `ssra_document_reading_seconds`. The counter `ssra_document_checks_total` of the core API has the result `ok` or one of the reasons [below](#words-in-an-answer). `ssra_document_questions_total` counts answered questions by `kind` and `about`. No log line has text of a document.

The image of the reader sets four values itself: `SSRA_DOCUMENT_MODELS_DIR` and `SSRA_DOCUMENT_MODELS_LOCK` (the models and the list of their digests), `SSRA_DOCUMENT_READER_HOST` and `SSRA_DOCUMENT_READER_PORT`. The Compose file for production sets `SSRA_DOCUMENT_READER_PKI_DIR`. Change them only to run the reader without its container.

## Words in an answer

`GET /v1/documents/capability` says whether documents are read. `POST /v1/documents/check?language=en` takes the file itself as the body, with its `Content-Type`, and answers with the values or with a reason. `POST /v1/documents/ask` takes a question with the `sealed_text` of one to three checked files as JSON, and answers with rows of the files. A file that could not be read has `null` in its place, so the numbers of the others stay the same. If all are `null`, the answer is `not_found`, and only `about` counts.

The answer of a check has the `kind` of the file: `pdf`, `jpeg`, `png`, `webp`, `tiff`, `docx` or `text`. The last two have no pages. They count as page 1, `models` is empty, and ` | ` stands between two cells of a table.

**Why a file was refused (`reason`):**

| Word | Status | Meaning |
|---|---|---|
| `too_large` | 413 | A file of more than 10 MiB, or a question whose whole body, with the sealed texts, is more than 1 MiB. The words of a question may have 4,096 characters. More than that is a 422 without `reason` |
| `unsupported_kind`, `kind_differs_from_content_type` | 415 | Not PDF, JPEG, PNG, WebP, TIFF, Word (`.docx`) or plain text, or not what the header says. A CSV file is plain text and has to be sent as `text/plain`. The old `.doc` and a Word file with a password are `unsupported_kind` |
| `malware_found` | 422 | The scanner found malware |
| `encrypted_or_damaged_pdf`, `no_pages`, `empty_page`, `unreadable_image`, `image_too_large`, `unreadable_word_file`, `too_large_to_open`, `unreadable_document` | 422 | The reader could not open it safely, or could not read a page in full. A picture that is more than ten times as long as wide is `image_too_large`. A Word file that is damaged, or has macros or encrypted parts, is `unreadable_word_file`. A Word or text file with more than 200,000 letters, 3,000 rows or 10,000 cells is `too_large_to_open` |
| `time_limit_exceeded` | 504 | It took longer than `SSRA_DOCUMENT_TIMEOUT_SECONDS`, which is at most 90. The core API adds 30 seconds for the scan and 20 for the way, the web server waits 150 and the entrance 160 |
| `busy`, `daily_limit_reached`, `scan_unavailable`, `reading_unavailable` | 503 | See the table above |
| `idempotency_key_not_supported` | 400 | No answer is kept, so none can be repeated |
| `sealed_text_unknown` | 409 | Only for a question: the sealed text is older than 60 minutes, was altered, or was made by another process, for example before a restart. The document has to be read again |

**What a question gets (`kind`):**

| Word | Meaning |
|---|---|
| `found` | The rows that answer it |
| `overview` | The most important rows, for "what is this?" and "summarise it". For a file with at least three headings, other than a short paper of a known kind, these are its headings in order, with amounts, dates and the first words of each part. `is_heading` marks the headings |
| `compared` | The rows of two or three files side by side |
| `genuine` | For "is this real?" and "should I pay?": the rows that a person can check. It never says yes or no |
| `not_found` | No row answers it. The rules know English, Arabic and Juba Arabic only |

`about` says who should answer: `paper`, `ssra` or `both`. `warnings` can have `do_not_pay` (a row that is shown says where money should go: an account, or a long number with a bank or a transfer), `asks_for_cash` (cash, mobile money or a transfer to a person) and `names_a_phone` (a mobile number of South Sudan or a neighbour, a number with `+`, or one that is called a phone). The rules compare words and can miss one. `sealed_text` is `null` if a file has no readable text, more than 200,000 letters, 3,000 values or 3,000 rows. Then no question about it is possible.

**Why a value is doubted (`doubts`):**

| Word | Meaning |
|---|---|
| `lookalike_letters` | It has a letter such as `O` or `l` among its digits |
| `unusual_grouping` | The groups of digits do not fit a number |
| `part_of_longer_number` | The number seems to go on beside the value, as in `SSP 1 250 000`, or a minus may stand outside it, as in `- 5,000 SSP` and `(SSP 5,000)`, or its currency stands between two numbers, as in `500 SSP 2024` |
| `no_such_date` | The calendar does not have this date |
| `second_reading_differs` | The second model read something else, or the text of the file states something else, or a typed row such as `Rent,100,200` can mean one number or two |
| `no_second_reading` | No second model can confirm it. This is so for every number of a document with Arabic text |
| `numbers_of_page_unreliable` | The two models disagree about many numbers of the page |
| `low_confidence` | The model itself was unsure |
| `identity_value` | It points to a person, a business or an account |
| `irregular_table` | Its table has rows with different numbers of cells |
| `hidden_text_on_page` | The page holds text that it does not show. In a Word file this can be deleted text of tracked changes, or a header that no page uses |
| `language_not_supported` | The reader was not tested in this language |

**Whether the page is clear (`legibility`, `advice`):** `legible`, `partly_legible` or `not_legible`, and what to do better: `no_text_found`, `blurred`, `faint_or_dark`, `small_print`, `language_not_supported`, `hidden_text`, `more_pages_than_read`, `pictures_not_read` (a Word file has pictures, charts or formulas, and nobody looked for words in them), `more_values_than_shown` (an answer has at most 60 values).

## Make a draft from a scanned act

Only for documents that SSRA has published. The result is a draft. No part of the system reads it.

```bash
# which pages are pictures?
python3 -c 'import json; [print(f["filename"], f["pages_to_read"]) for f in json.load(open("knowledge/corpus/pdfs/pdf-manifest.json"))["files"] if f["pages_to_read"]]'

PYTHONPATH=libs/ssra_documents/src uv run --no-project --with pydantic==2.14.4 \
  --with-requirements services/document-reader/requirements.txt \
  python services/document-reader/read_file.py knowledge/corpus/pdfs/Financial_Act_2024_2025_464925c180.pdf \
  --models /srv/ssra/document-models --pages 39-41 --out act.json
uv run python tools/draft_from_readings.py act.json --title "Financial Act 2024/2025" --out act
```

- `act.draft.md` is for the person who compares it with the pages. Each doubted number has the mark `(!)`.
- `act.draft.json` has the place, the doubts and the model versions of each passage.
- Compare every number with the page, also those without a mark.
- Put the checked text into the knowledge base by the [release workflow](./README.md#3-reference-knowledge-release-state-machine). A rate or a deadline also needs its own approval before a tool may state it (`OQ-009`, `OQ-014`).

## Change a model

1. Put the new revision, size and digest into `libs/ssra_documents/src/ssra_documents/models.lock.json`.
2. Measure: `services/document-reader/measure.py` ([how](../ai-governance/document-reading-evaluation.md#measure-again)). It fails when a limit is passed.
3. Raise `READER_VERSION` in `services/document-reader/server.py`.
4. Put the new files into a folder of their own, such as `/srv/ssra/document-models-2`, and name it in `SSRA_DOCUMENT_MODELS_HOST_DIR`. Keep the old folder.
5. Build both images and start them together. The gateway refuses a reader with other models.

To go back, start the images of the version before and name the old folder again. The reader refuses files that are not its own. Old readings keep the name of the models that made them.
