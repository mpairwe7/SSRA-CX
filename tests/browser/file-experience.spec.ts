import { readFile } from "node:fs/promises";
import { devices, expect, type Locator, type Page, test } from "@playwright/test";
import {
  AMOUNT,
  AMOUNT_ROW,
  ANSWER,
  answersOf,
  api,
  attach,
  chatTurns,
  chipsOf,
  composerOf,
  json,
  messagesOf,
  NAME,
  noteOf,
  PAYER_ROW,
  PDF,
  pendingOf,
  READING,
  SECOND_PDF,
  send,
  serveDocuments,
  SPREADSHEET,
  SSRA_REPLY,
  WORD_FILE,
  zipOf,
} from "./document-api";

// What it is like to work with a file in the chat (ADR-064): adding it, asking about it and reading the answer.
serveDocuments();

const offeredOf = (page: Page): Locator => page.locator("#composer-file-questions").getByRole("button");
const hintOf = (page: Page): Locator => page.locator("#composer-hint");
const SUMMARY = {
  ...ANSWER,
  kind: "overview",
  quotes: [
    { ...PAYER_ROW, is_heading: true, text: "Draft plan for returns" },
    { ...PAYER_ROW, is_heading: true, text: "1. Dates that change" },
    { ...PAYER_ROW, text: "Returns move to the 20th" },
    AMOUNT_ROW,
  ],
};

test("an added file shows its whole type, offers questions and says one thing about itself", async ({ page }) => {
  await page.goto("/en");
  await expect(page.locator(".landing-prompts")).toBeVisible();
  await attach(page, WORD_FILE);
  const name = chipsOf(page).locator(".attachment-name");
  await expect(name).toHaveText(WORD_FILE.name);
  const chip = await chipsOf(page).boundingBox();
  const type = await name.locator("span").last().boundingBox();
  expect(type?.width).toBeGreaterThan(20);
  expect((type?.x ?? 0) + (type?.width ?? 0)).toBeLessThan((chip?.x ?? 0) + (chip?.width ?? 0));

  await expect(offeredOf(page)).toHaveText([
    "What is in this file?",
    "Which amounts are in this file?",
    "Which dates are in this file?",
  ]);
  await expect(composerOf(page)).toHaveAttribute("placeholder", "Ask about your file");
  await expect(page.locator(".landing-prompts")).toBeHidden();
  await expect(noteOf(page)).toBeVisible();
  await expect(hintOf(page)).toBeHidden();
  await expect(page.locator("#chat-announcer")).toHaveText(`${WORD_FILE.name} attached.`);
  expect(api.checked, "nothing is sent yet").toHaveLength(0);

  await page.getByRole("button", { name: `Remove ${WORD_FILE.name}` }).click();
  await expect(page.getByTestId("composer-add-btn")).toBeFocused();
  await expect(offeredOf(page)).toHaveCount(0);
  await expect(page.locator(".landing-prompts")).toBeVisible();
  await expect(composerOf(page)).toHaveAttribute("placeholder", "Ask anything you need about taxes");
});

test("one press asks the file, by keyboard too, and the questions leave when they are used", async ({ page, request }) => {
  let finish = () => {};
  api.checks.push((res) => {
    finish = () => json({ ...READING, sealed_text: "sealed-1" })(res);
  });
  await page.goto("/en");
  await attach(page, PDF);
  await composerOf(page).focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Shift+Tab");
  await expect(offeredOf(page).last()).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(messagesOf(page)).toContainText("Which dates are in this file?");
  await expect(pendingOf(page)).toBeVisible();
  await expect(composerOf(page)).toBeFocused();
  await expect(offeredOf(page)).toHaveCount(0);
  await expect(chipsOf(page)).toHaveAttribute("data-state", "reading");
  await expect.poll(() => api.checked.length).toBe(1);
  finish();
  await expect(answersOf(page)).toContainText("Total SSP 1,5OO");
  await expect(chipsOf(page)).toHaveAttribute("data-state", "ready");
  await expect(offeredOf(page)).toHaveCount(0);
  expect(await chatTurns(request)).toEqual([]);
});

test("a Word file is summarised by its own lines, without pages, and SSRA is not asked", async ({ page, request }) => {
  api.checks.push(json({ ...READING, kind: "docx", page_count: 1, pages_read: 1, sealed_text: "sealed-word" }));
  api.standingAnswer = json(SUMMARY);
  await page.goto("/en");
  await attach(page, WORD_FILE);
  const answer = await send(page, "summarise the document");
  expect(api.checked).toEqual([{ body: WORD_FILE.buffer.toString(), isLeft: false, type: WORD_FILE.mimeType }]);
  expect(api.questions).toMatchObject([{ files: ["sealed-word"], question: "summarise the document" }]);
  expect(await chatTurns(request)).toEqual([]);

  const lines = answer.locator(".file-quotes").getByRole("listitem");
  await expect(lines).toHaveCount(4);
  const weights = await lines.locator(".doc-read-value").evaluateAll((els) => els.map((el) => getComputedStyle(el).fontWeight));
  expect(weights).toEqual(["600", "600", "400", "400"]);
  await expect(answer).not.toContainText("Page 1");
  await expect(answer).toContainText("These are lines of the file, word for word.");
  await expect(chipsOf(page).locator(".attachment-meta")).toHaveText("Read");

  await page.locator("[data-inspect-att]").click();
  await expect(page.locator("#doc-read-section")).toContainText("The document was read.");
  await expect(page.locator("#doc-read-section")).not.toContainText("Pages read");
});

test("a plain text and a table of text are sent as they are", async ({ page }) => {
  await page.goto("/en");
  const words = Buffer.from("Total,SSP 1500\n");
  await attach(
    page,
    { buffer: words, mimeType: "text/csv", name: "totals.csv" },
    { buffer: words, mimeType: "text/plain", name: "totals.txt" },
  );
  await send(page, "What is the total?");
  expect(api.checked.map(({ body, type }) => [body, type])).toEqual([
    [words.toString(), "text/plain"],
    [words.toString(), "text/plain"],
  ]);
});

test("lines of one page stand together under one page number", async ({ page }) => {
  api.standingAnswer = json(SUMMARY);
  await page.goto("/en");
  await attach(page, PDF);
  const answer = await send(page, "What is in this file?");
  await expect(answer.locator(".file-quote-page")).toHaveText(["Page 1", "Page 2"]);
  await expect(answer.locator(".file-quotes")).toHaveCount(1);
});

test("a question about a file that nobody can read is not sent to SSRA, and a tax question is", async ({ page, request }) => {
  await page.goto("/en");
  await attach(page, SPREADSHEET);
  await expect(chipsOf(page)).toHaveAttribute("data-state", "problem");
  await expect(noteOf(page)).toHaveText("This kind of file cannot be read. Save it as a PDF, or take a photo of it.");
  await expect(offeredOf(page)).toHaveCount(0);
  for (let time = 1; time <= 2; time += 1) {
    const answer = await send(page, "summarise the document");
    await expect(answer).toContainText("table.xlsx: This kind of file cannot be read.");
    await expect(answer).toContainText("Your question was not answered.");
  }
  expect(await chatTurns(request)).toEqual([]);

  await expect(await send(page, "When is PAYE due?")).toContainText(SSRA_REPLY);
  expect(await chatTurns(request)).toEqual(["When is PAYE due?"]);
});

test("a file with macros says what to do, and a fourth file is not taken", async ({ page }) => {
  const macros = { buffer: Buffer.from("synthetic"), mimeType: "application/octet-stream", name: "ledger.xlsm" };
  await page.goto("/en");
  await attach(page, macros, PDF, SECOND_PDF, WORD_FILE);
  await expect(chipsOf(page)).toHaveCount(3);
  await expect(chipsOf(page).first()).toContainText("Cannot be read");
  await expect(chipsOf(page).nth(1).locator(".attachment-meta")).toHaveText("26 B");
  await expect(noteOf(page)).toContainText("ledger.xlsm\u2069: This kind of file cannot be read. Save it as a PDF, or take a photo of it.");
  await expect(hintOf(page)).toHaveText("A conversation takes up to 3 files. Remove one to add another.");
  await page.getByRole("button", { name: `Remove ${NAME}` }).click();
  await expect(hintOf(page)).toBeHidden();
  await expect(page.locator("#chat-announcer")).toHaveText("File removed.");
});

test("a file that this page refuses holds up no question, and the answer says why it was not used", async ({ page, request }) => {
  const locked = { ...SECOND_PDF, buffer: Buffer.from("%PDF-1.7 trailer << /Encrypt 5 0 R >>"), name: "locked.pdf" };
  const active = { ...SECOND_PDF, buffer: Buffer.from("%PDF-1.7 << /JavaScript 5 0 R >>"), name: "active.pdf" };
  await page.goto("/en");
  await attach(page, PDF, locked, active);
  const answer = await send(page, "What is the total?");
  await expect(answer).toContainText("Total SSP 1,5OO");
  await expect(answer).toContainText("locked.pdf: This PDF has a password or is damaged.");
  await expect(answer).toContainText("active.pdf: This PDF has a program or other files inside");
  expect(api.questions).toMatchObject([{ files: ["sealed-1", null, null], just_attached: true }]);
  expect(api.checked.map(({ body }) => body)).toEqual([PDF.buffer.toString()]);

  await page.getByRole("button", { name: `Remove ${NAME}` }).click();
  await expect(await send(page, "summarise the document")).toContainText("locked.pdf: This PDF has a password");
  await expect(await send(page, "When is PAYE due?")).toContainText(SSRA_REPLY);
  expect(await chatTurns(request)).toEqual(["When is PAYE due?"]);
});

test("the service is told whether a file that nobody can read is new", async ({ page }) => {
  await page.goto("/en");
  await attach(page, SPREADSHEET);
  await send(page, "When is PAYE due?");
  await send(page, "And VAT?");
  expect(api.questions.map(({ files, just_attached }) => [files, just_attached])).toEqual([
    [[null], true],
    [[null], false],
  ]);
});

test("a file that leaves while its question runs does not come back into the page", async ({ page }) => {
  let finish = () => {};
  const wait = (about: string) => {
    api.answersWithoutFiles.push((res) => {
      finish = () => json({ ...ANSWER, about, kind: "not_found", quotes: [] })(res);
    });
  };
  await page.goto("/en");
  const ask = async (question: string) => {
    const asked = api.questions.length;
    await composerOf(page).fill(question);
    await composerOf(page).press("Enter");
    await expect.poll(() => api.questions.length).toBe(asked + 1);
  };
  await attach(page, SPREADSHEET);
  wait("ssra");
  await ask("When is PAYE due?");
  await page.getByRole("button", { name: `Remove ${SPREADSHEET.name}` }).click();
  finish();
  await expect(answersOf(page)).toHaveCount(1);
  await expect(answersOf(page)).toContainText(SSRA_REPLY);
  await expect(page.locator("body")).not.toContainText(SPREADSHEET.name);

  await attach(page, SPREADSHEET);
  wait("paper");
  await ask("summarise the document");
  await page.getByRole("button", { name: `Remove ${SPREADSHEET.name}` }).click();
  finish();
  await expect(answersOf(page)).toHaveCount(2);
  await expect(answersOf(page).last()).toContainText("Your question was not answered.");
  await expect(answersOf(page).last().getByRole("button", { name: "Try again" })).toBeVisible();

  await attach(page, SPREADSHEET);
  wait("ssra");
  await ask("And VAT?");
  await page.route("**/api/documents/capability", (route) =>
    route.fulfill({ json: { attachments: false, available: false, closed_because: "switched_off" } }),
  );
  await page.locator("#composer-file-input").setInputFiles(SECOND_PDF);
  await expect(chipsOf(page)).toHaveCount(0);
  finish();
  await expect(answersOf(page)).toHaveCount(3);
  await expect(answersOf(page).last()).toContainText(SSRA_REPLY);
  expect(await page.locator("body").textContent()).not.toContain(SPREADSHEET.name);
});

test("a tax question does not wait long for a service that hangs", async ({ page }) => {
  api.answersWithoutFiles.push(() => {});
  await page.goto("/en");
  await attach(page, SPREADSHEET);
  const begun = Date.now();
  await expect(await send(page, "When is PAYE due?")).toContainText(SSRA_REPLY);
  expect(Date.now() - begun).toBeLessThan(8_000);
});

test("by voice the reason is said too, without the name of the file", async ({ page }) => {
  await page.goto("/en");
  await attach(page, SPREADSHEET);
  await page.locator("#open-call-btn").click();
  await page.getByTestId("call-type-toggle-btn").click();
  await page.locator("#call-text-input").fill("summarise the document");
  await page.locator("#call-text-input").press("Enter");
  const said = page.locator(".call-turn").last();
  await expect(said).toContainText("Your question was not answered. This kind of file cannot be read.");
  await expect(said).not.toContainText(SPREADSHEET.name);
});

test("a long name keeps its type, and a name without a type stays in one line", async ({ page }) => {
  await page.goto("/en");
  await attach(page, { ...WORD_FILE, name: `${"Long synthetic name ".repeat(7)}.docx` }, { ...PDF, name: "Version 1. of a synthetic letter to nobody at all" });
  await expect(chipsOf(page).first()).toHaveAttribute("data-state", "ready");
  const names = await chipsOf(page).locator(".attachment-name").allTextContents();
  expect(names[0]).toMatch(/\.docx$/);
  expect(names[0]?.length).toBeLessThanOrEqual(120);
  const heights = await chipsOf(page).locator(".attachment-name").evaluateAll((els) => els.map((el) => el.clientHeight));
  expect(heights[1]).toBe(heights[0]);
});

test("the receipt of a file without pages names no page", async ({ page }) => {
  const fields = [{ ...AMOUNT, page: 1 }];
  api.checks.push(json({ ...READING, fields, kind: "docx", page_count: 1, pages_read: 1, sealed_text: "s1" }));
  api.checks.push(json({ ...READING, fields, sealed_text: "s2" }));
  await page.goto("/en");
  await attach(page, WORD_FILE, SECOND_PDF);
  await send(page, "What is the total?");
  const receipts = [];
  for (const nth of [0, 1]) {
    await page.locator("[data-inspect-att]").nth(nth).click();
    const download = page.waitForEvent("download");
    await page.locator("#doc-modal-report-btn").click();
    receipts.push(await readFile(await (await download).path(), "utf8"));
    await page.keyboard.press("Escape");
  }
  expect(receipts[0]).toContain("1. Amount: SSP 1,5OO");
  expect(receipts[1]).toContain("1. Amount (Page 1): SSP 1,5OO");
});

test("without an answer of the service, the question goes to SSRA as before", async ({ page, request }) => {
  await page.route("**/api/documents/ask", (route) => route.fulfill({ status: 502, json: {} }));
  await page.goto("/en");
  await attach(page, SPREADSHEET);
  await expect(await send(page, "summarise the document")).toContainText("SSRA Assist answered your question without this file.");
  expect(await chatTurns(request)).toEqual(["summarise the document"]);
});

for (const [path, width] of [["/en", 1353], ["/en", 768], ["/ar", 900]] as const) {
  test(`the button to the latest answer stands beside the words (${path}, ${width})`, async ({ page }) => {
    await page.setViewportSize({ height: 620, width });
    api.standingAnswer = json({ ...SUMMARY, quotes: Array.from({ length: 12 }, () => ({ ...AMOUNT_ROW, text: "Total SSP 1,500 ".repeat(20) })) });
    await page.goto(path);
    await attach(page, PDF);
    await send(page, "What is in this file? ".repeat(12));
    const list = page.locator("#ssra-chat-messages");
    await list.evaluate((el) => el.scrollTo(0, 0));
    const button = page.locator("#scroll-to-latest-btn");
    await expect(button).toBeVisible();
    const box = (await button.boundingBox()) ?? { height: 0, width: 0, x: 0 };
    expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(44);
    for (const bubble of [answersOf(page).locator(".bubble"), messagesOf(page).locator(".bubble")]) {
      const words = (await bubble.boundingBox()) ?? { width: 0, x: 0 };
      if (path === "/ar") expect(box.x + box.width).toBeLessThanOrEqual(words.x);
      else expect(box.x).toBeGreaterThanOrEqual(words.x + words.width);
    }
    await button.click();
    await expect(button).toBeHidden();
    await expect.poll(() => list.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(72);
  });
}

/** Files as the computer hands them over when somebody drops or pastes them. */
const handOver = (page: Page, name: string, type: string) =>
  page.evaluateHandle(
    ([fileName, fileType]) => {
      const files = new DataTransfer();
      files.items.add(new File(["%PDF-1.7 synthetic"], fileName ?? "", { type: fileType ?? "" }));
      return files;
    },
    [name, type],
  );

test("a file can be dropped anywhere on the page, but not behind a dialog", async ({ page }) => {
  await page.goto("/en");
  const dataTransfer = await handOver(page, "dropped.pdf", "application/pdf");
  const place = page.locator("#composer-drop-overlay");
  const heading = page.locator("#landing-headline");
  await heading.dispatchEvent("dragenter", { dataTransfer });
  await expect(place).toBeVisible();
  await expect(place).toHaveText("Drop your files here");
  // The pointer goes on to another element, and the first one is left after that.
  const other = page.locator("#ssra-chat-form");
  await other.dispatchEvent("dragenter", { dataTransfer });
  await heading.dispatchEvent("dragleave", { dataTransfer });
  await expect(place).toBeVisible();
  // An element that is replaced under the pointer never says that it was left.
  await heading.dispatchEvent("dragenter", { dataTransfer });
  await heading.dispatchEvent("dragleave", { dataTransfer });
  await expect(place).toBeHidden();
  const isHeld = await heading.evaluate((el, files) => {
    const over = new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: files });
    return !el.dispatchEvent(over);
  }, dataTransfer);
  expect(isHeld, "without this the browser refuses the drop").toBe(true);

  await heading.dispatchEvent("dragenter", { dataTransfer });
  await heading.dispatchEvent("drop", { dataTransfer });
  await expect(place).toBeHidden();
  await expect(chipsOf(page)).toContainText("dropped.pdf");

  await page.locator("[data-inspect-att]").click();
  await page.locator("#doc-modal-title").dispatchEvent("dragenter", { dataTransfer });
  await expect(place).toBeHidden();
  const isStopped = await page.locator("#doc-modal-title").evaluate((el, files) => {
    const drop = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: files });
    return !el.dispatchEvent(drop);
  }, dataTransfer);
  expect(isStopped, "the browser does not open the file in place of the page").toBe(true);
  await expect(chipsOf(page)).toHaveCount(1);
});

test("a file can be pasted without a click into the message box, but not behind a dialog", async ({ page }) => {
  await page.goto("/en");
  const paste = async (name: string, text = "") => {
    const files = await handOver(page, name, "application/pdf");
    await page.evaluate(
      ([clipboardData, words]) => {
        if (words) clipboardData.setData("text/plain", words);
        document.body.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData }));
      },
      [files, text] as const,
    );
  };
  await paste("pasted.pdf");
  await expect(chipsOf(page)).toContainText("pasted.pdf");
  await paste("picture-of-cells.pdf", "Total 1500");
  await paste("from-a-folder.pdf", "from-a-folder.pdf");
  await expect(chipsOf(page)).toHaveCount(2);
  await expect(chipsOf(page).last()).toContainText("from-a-folder.pdf");
  // Words with the name of the file in them are what the visitor copied.
  await paste("report.pdf", "Please explain report.pdf and keep this question.");
  await paste("report.pdf", "Please explain reports/report.pdf");
  await expect(chipsOf(page)).toHaveCount(2);
  await paste("with-its-place.pdf", "file:///tmp/made up/with-its-place.pdf\r\n");
  await expect(chipsOf(page)).toHaveCount(3);
  await page.getByRole("button", { name: "Remove with-its-place.pdf" }).click();

  await page.locator("[data-inspect-att]").first().click();
  await paste("behind.pdf");
  await page.keyboard.press("Escape");
  await expect(page.locator("#doc-inspect-modal-backdrop")).not.toHaveClass(/open/);
  await expect(chipsOf(page)).toHaveCount(2);
});

test("a photo shows a small picture of itself, and a broken one keeps the icon", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (line) => line.type() === "error" && errors.push(line.text()));
  await page.goto("/en");
  const photo = await page.evaluate(() => {
    const canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 480;
    canvas.getContext("2d")?.fillRect(0, 0, 640, 480);
    return canvas.toDataURL("image/png").split(",")[1] ?? "";
  });
  await attach(
    page,
    { buffer: Buffer.from(photo, "base64"), mimeType: "image/png", name: "photo.png" },
    { buffer: Buffer.from("\x89PNG\r\n\x1a\n broken", "latin1"), mimeType: "image/png", name: "broken.png" },
  );
  const picture = chipsOf(page).first().locator("img");
  await expect(picture).toHaveAttribute("src", /^data:image\/jpeg/);
  await expect.poll(() => picture.evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  await expect(chipsOf(page).last().locator("svg").first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("the picker offers what the service reads, and nothing else", async ({ page }) => {
  await page.goto("/en");
  await attach(page, PDF);
  const picker = page.locator("#composer-file-input");
  await expect(picker).toHaveAttribute("accept", ".pdf,.docx,.txt,.csv,image/jpeg,image/png,image/tiff,image/webp");
  await page.getByTestId("composer-add-btn").click();
  await expect(page.locator("#addmenu-upload-desc")).toHaveText("PDF, Word (DOCX), TXT, CSV, photo (max 3 files, 10.0 MB each)");
});

test("a Word file is refused for the names of its parts, and not for letters that stand in it by chance", async ({ page }) => {
  const word = (name: string, parts: Record<string, string>) => ({ ...WORD_FILE, buffer: zipOf(parts), name });
  await page.goto("/en");
  await attach(
    page,
    word("fine.docx", { "word/document.xml": "packed bytes with ../ in them" }),
    word("outside.docx", { "word/../../outside.xml": "x" }),
    word("macros.docx", { "word/document.xml": "x".repeat(300_000), "word/vbaProject.bin": "x" }),
  );
  const reason = "This Word file has a password or a program inside, or it is damaged. Save it as a PDF and add that.";
  await expect(chipsOf(page).nth(0)).toHaveAttribute("data-state", "ready");
  await expect(chipsOf(page).nth(1)).toHaveAttribute("data-state", "problem");
  await expect(chipsOf(page).nth(2)).toHaveAttribute("data-state", "problem");
  await expect(page.locator("#chat-announcer")).toHaveText(`fine.docx attached. outside.docx: ${reason} macros.docx: ${reason}`);
  await expect(noteOf(page)).toContainText(reason);
  await expect(hintOf(page)).toBeHidden();

  // The start of a Word file without the list of its parts at the end.
  await page.reload();
  await attach(page, { ...WORD_FILE, buffer: WORD_FILE.buffer.subarray(0, 60) });
  await expect(chipsOf(page)).toHaveAttribute("data-state", "problem");
});

test("an open page says that there is a newer one, and waits for the visitor", async ({ page }) => {
  await page.goto("/en");
  const notice = page.locator("#update-notice");
  await attach(page, PDF);
  await page.getByRole("button", { name: `Remove ${NAME}` }).click();
  await send(page, "When is PAYE due?");
  await expect(notice).toBeHidden();

  await page.route("**/api/turns", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ headers: { ...response.headers(), "x-ssra-page-version": "0123456789ab" }, response });
  });
  await attach(page, SECOND_PDF);
  await page.evaluate(() => Object.assign(window, { isSamePage: true }));
  api.answers.push(json({ ...ANSWER, about: "ssra", quotes: [] }));
  await expect(await send(page, "And VAT?")).toContainText(SSRA_REPLY);
  await expect(notice).toBeVisible();
  await expect(notice.getByRole("status")).toHaveText("There is a newer version of this page. Add your files again after that.");
  expect(await page.evaluate(() => "isSamePage" in window), "it does not reload by itself").toBe(true);
  await expect(chipsOf(page)).toHaveCount(1);

  // It keeps up with what would be lost, and with the language.
  await page.getByRole("button", { name: "Remove notice.pdf" }).click();
  await expect(notice.getByRole("status")).toHaveText("There is a newer version of this page.");
  await composerOf(page).fill("half a question");
  await expect(notice.getByRole("status")).toHaveText("There is a newer version of this page. What you have written here is not kept.");
  await composerOf(page).fill("");
  await attach(page, SECOND_PDF);
  await expect(notice.getByRole("status")).toHaveText("There is a newer version of this page. Add your files again after that.");

  // The file of the other conversation would be lost too.
  await page.locator("#new-chat-btn").click();
  await expect(chipsOf(page)).toHaveCount(0);
  await composerOf(page).fill("half a question");
  await expect(notice.getByRole("status")).toHaveText(
    "There is a newer version of this page. What you have written here is not kept. Add your files again after that.",
  );

  await notice.getByRole("button", { name: "Reload" }).click();
  await expect.poll(() => page.evaluate(() => "isSamePage" in window)).toBe(false);
  await expect(notice).toBeHidden();
});

test("a tab that somebody comes back to asks for the version, and not more often than needed", async ({ browser }) => {
  const context = await browser.newContext({ serviceWorkers: "block" });
  const page = await context.newPage();
  try {
    await page.clock.install();
    let asked = 0;
    await page.route("**/sw.js", (route) => {
      asked += 1;
      return route.fulfill({ headers: { "x-ssra-page-version": "0123456789ab" }, status: 200 });
    });
    await page.goto("/ar");
    const comeBack = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await comeBack();
    await page.clock.runFor(9 * 60_000);
    await comeBack();
    expect(asked).toBe(0);
    await page.clock.runFor(2 * 60_000);
    await comeBack();
    await expect(page.locator("#update-notice-text")).toHaveText("توجد نسخة أحدث من هذه الصفحة.");
    await comeBack();
    expect(asked).toBe(1);
  } finally {
    await context.close();
  }
});

for (const path of ["capability", "ask"]) {
  test(`the ${path} of the service is enough to learn of a newer page`, async ({ page }) => {
    await page.goto("/en");
    await page.route(`**/api/documents/${path}`, async (route) => {
      const response = await route.fetch();
      await route.fulfill({ headers: { ...response.headers(), "x-ssra-page-version": "0123456789ab" }, response });
    });
    await attach(page, PDF);
    if (path === "ask") {
      await expect(page.locator("#update-notice")).toBeHidden();
      await send(page, "What is the total?");
    }
    await expect(page.locator("#update-notice")).toBeVisible();
  });
}

test("the words around a file follow the language of the page", async ({ page }) => {
  await page.goto("/en");
  await attach(page, PDF);
  await expect(offeredOf(page).first()).toHaveText("What is in this file?");
  await page.locator("#langsel-btn").click();
  await page.locator('[data-lang-opt="ar"]').click();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(offeredOf(page).first()).toHaveText(/الملف/);
  await expect(page.locator("#composer-file-questions")).toHaveAttribute("lang", "ar");
  await expect(chipsOf(page).locator(".attachment-meta")).toHaveText("\u206626 B\u2069");
  await page.locator("#composer-file-input").setInputFiles([SECOND_PDF, WORD_FILE, SPREADSHEET]);
  await expect(hintOf(page)).toHaveText(/ثلاثة ملفات/);
});

for (const device of ["a phone", "a computer"]) {
  test(`a press on ${device} leaves the focus in a place that helps`, async ({ browser }) => {
    const context = await browser.newContext(device === "a phone" ? devices["Pixel 5"] : {});
    const page = await context.newPage();
    try {
      await page.goto("/en");
      await attach(page, PDF);
      await (device === "a phone" ? offeredOf(page).first().tap() : offeredOf(page).first().click());
      await expect(messagesOf(page)).toHaveCount(1);
      await expect(device === "a phone" ? page.locator("[data-inspect-att]") : composerOf(page)).toBeFocused();
    } finally {
      await context.close();
    }
  });
}

test("how to contact SSRA is said once, in Arabic too", async ({ page }) => {
  const contact = "Please contact SSRA yourself through https://etax.nra.gov.ss/.";
  const reply = (text: string) => ({
    answer: {
      abstained: true,
      citations: [],
      segments: [{ text }],
      ui_component: { name: "HandoffCard", props: { reason: "synthetic" } },
    },
    policy_decision: "ALLOW",
    tier: "T1",
  });
  let text = `Synthetic words. ${contact}`;
  await page.route("**/api/turns", (route) => route.fulfill({ json: reply(text) }));
  await page.goto("/en");
  const said = await send(page, "synthetic one");
  await expect(said).toContainText(contact);
  await expect(said).not.toContainText("How to contact SSRA");
  text = "Synthetic words.";
  await expect(await send(page, "synthetic two")).toContainText("How to contact SSRA");
  const arabic = "تواصل مع الهيئة بنفسك عبر https://etax.nra.gov.ss/.";
  text = `كلمات. ${arabic}`;
  const inArabic = await send(page, "synthetic three");
  await expect(inArabic).toContainText(arabic);
  await expect(inArabic).not.toContainText("How to contact SSRA");
});

test("on a small phone the questions of a file make the page no wider", async ({ page }) => {
  await page.setViewportSize({ height: 640, width: 360 });
  await page.goto("/en");
  await attach(page, WORD_FILE);
  await expect(offeredOf(page).first()).toBeInViewport();
  const spill = () =>
    page.locator("html, #ssra-chat-form, [data-testid=attachment-chip]").evaluateAll((els) => els.map((el) => el.scrollWidth - el.clientWidth));
  expect(Math.max(...(await spill()))).toBeLessThanOrEqual(1);
  await offeredOf(page).last().focus();
  await expect(offeredOf(page).last()).toBeInViewport();
});
