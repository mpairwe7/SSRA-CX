# ADR-059: Documents Are Read in the R&D Demo, and the Dashboard Has Real Switches

- **Status:** Accepted for the public R&D demo only. Production stays closed (`OQ-012`, `OQ-017`, `OQ-018`). The switch for reading also covers questions about a file since [ADR-061](./0061-questions-about-attached-files.md).
- **Date:** 2027-01-01
- **Deciders:** Product owner (reading on in the demo, switches on the admin dashboard); SSRA Assist engineering (how)
- **Reversal Cost:** Low. `SSRA_DOCUMENT_READING=off` in the settings of the Space closes it.
- **Linked Open Questions:** `OQ-008`, `OQ-012`, `OQ-014`, `OQ-017`, `OQ-018`, `OQ-029`
- **References:** [ADR-035](./0035-sunflower-gguf-rd-space-serving.md), [ADR-055](./0055-stop-switches-shared-limits-and-caller-watch.md), [ADR-058](./0058-documents-read-on-our-own-computers.md), [runbook](../runbooks/document-reading.md)

---

## 1. Problem Statement

[ADR-058](./0058-documents-read-on-our-own-computers.md) built the reading of documents and left it off everywhere. So nobody could try it. The system is still in research and development, and the product owner asked for two things on 2027-01-01:

- Switch the analysis and processing of documents on, for evaluation.
- Put a switch on the admin dashboard that turns attachments, document reading and what belongs to them on and off.

The demo runs all services in one container, next to keys for hosted services. In production each service has a container of its own, and the reader has no way out of its network. A program that opens files of strangers needs another fence in the demo.

The flags that the dashboard had are samples. They change nothing outside the browser.

## 2. Options Considered

**Where it is on**

- *Production too.* The open questions above belong to SSRA. Not chosen.
- **Chosen:** the image `space-rd`, which already runs in reference mode with a visible notice (ADR-035).

**How a file is kept away from the keys**

- *Limits for memory and time only, as before.* A file that takes over a parser could read the settings of the other services. Not chosen.
- **Chosen:** the process that opens a file gives up everything else before it looks at the file.

**Who keeps the switches**

- *The stop switches of ADR-055.* They need Valkey, and the demo has none.
- *A route of the core API.* It needs a staff sign-in that SSRA has approved (`OQ-014`).
- **Chosen:** the web server. It already has the sign-in of the demo and is the only way to the document route.

**What a switch may do**

- *Open the reading, whatever the settings say.* Then a stolen session could open what an operator has closed. Not chosen.
- **Chosen:** a switch only takes away.

## 3. Decision

**The demo**

- `space-rd` has the reader, its packages and the five models. The files and digests are those of `models.lock.json`. No other image has them.
- `infra/space/start.sh` makes two keys at each start: one for the core API to the gateway, one for the gateway to the reader. The reader starts without the settings of the container. If it fails, it is started again up to five times, and the rest of the demo goes on.
- The image reads two pages of a document, because the demo has two processors. Whoever runs the Space can change that with `SSRA_DOCUMENT_MAX_PAGES`, up to 20.
- There is no malware scanner, and the answer says so. The page tells visitors not to attach confidential records.

**The fence (`services/document-reader/reader/lock.py`)**

- It holds wherever the reader runs, also in production. Before the process looks at a file, it loads its parsers and then keeps 46 system calls on a list (44 on ARM): compute, and read and write what is already open. Everything else fails: opening a file, connecting, starting a program, looking into another process or sending it a signal. `fcntl` is not on the list, because with it a process can have the system send a signal.
- The reader does not trust what this process says about the size of a page.
- The list exists for x86-64 and 64-bit ARM. On another computer, or if the system refuses the list, the reader does not start.

**The switches (`apps/web/document-switches.js`, `/api/admin/document-switches`)**

| Switch | Off means |
|---|---|
| Attachments | The chat has no button for files and photos and takes none by dropping or pasting. Nothing is read either. |
| Document reading | `/api/documents/check` refuses each file before it is sent on, also one that was on its way already. Files can still be attached and checked in the browser. |

- Only `ssra_admin` changes a switch. `ssra_auditor` sees them. The server checks the session and the role each time, takes only JSON from its own page, and writes who changed what and when into its log.
- Until now the page of the staff console made no call at all, and `task lint` enforced that. It now allows this one route and no other, and no other way to send.
- The panel stands on `/admin` and `/admin/flags`. It shows what the server says and when, and why reading is closed if the settings close it. It does not know whether the reader itself is running, and says so.
- Both are on after a start. They live in the memory of the web server, so a restart turns them on again, and the panel says so. A decision that has to last belongs into the settings.
- Outside reference mode the route answers 403, because there is no staff sign-in yet (`OQ-014`). Production has the stop switch `document-reader` (ADR-055).

## 4. Consequences

- The models of Baidu run in a public demo, before SSRA has answered `OQ-012`. The product owner decided this for the evaluation, knowing where they come from. It says nothing about production.
- While a document is read, a chat answer may take longer. The reader has a lower priority than the chat.
- A document that is already being read when a switch is turned off is finished.
- A page that is already open asks when a file is added next, so its visitor sees only then that attachments are off or on again.
- `closed_because` has the new word `switched_off`.
- Fonts that are not inside a PDF are never taken from the computer. The containers have none anyway.

## 5. Confirmation

- `services/document-reader/tests/test_pages.py`: thirteen attempts of a parser that was taken over, each refused. Four of them are repeated without the lock and then succeed. On 2027-01-01 pages 1, 2, 4 and 5 of all 40 official PDFs came out of the locked process with the same bytes as before.
- `libs/ssra_security/tests/test_demo_image_and_audit_path.py`: only `space-rd` reads documents, with exactly the files of `models.lock.json`.
- `libs/ssra_security/tests/test_space_entrypoint.py`: which service gets which key, a reader that fails or is killed, and the lasting off.
- `tools/verify_frontend_budgets_and_a11y.py`: the page of the staff console calls this one route only.
- `apps/web/tests/document-switches.test.mjs`: roles, foreign pages, what each switch refuses, and that none opens what the settings close. `tests/browser/document-switches.spec.ts`: the panel and the open chat.
