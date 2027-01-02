import { createServer, type ServerResponse } from "node:http";
import { crc32 } from "node:zlib";
import { expect, type APIRequestContext, type Locator, type Page, test } from "@playwright/test";
import { browserTestPorts } from "./ports";

// A core API for the tests of attached files, and what these tests share. Every name, number and paper is made up.
export const runtimeUrl = `http://127.0.0.1:${browserTestPorts.runtime}`;
export const STORE_KEY = "ssra-chat-store-v2";
export const SSRA_REPLY = "Synthetic browser verification response.";
export const NAME = "Synthetic-Person receipt.pdf";
export const ACCOUNT = "TSA 77 66 55";
export const PERSON = "Synthetic Payer Ltd";
export const SECRETS = ["Synthetic-Person", PERSON, ACCOUNT, "1,5OO", "1,500"];
export const PDF = { buffer: Buffer.from("%PDF-1.7 synthetic receipt"), mimeType: "application/pdf", name: NAME };
export const SECOND_PDF = { ...PDF, buffer: Buffer.from("%PDF-1.7 synthetic notice"), name: "notice.pdf" };
/** A ZIP file with unpacked parts, which is what a file of Word or Excel is. */
export function zipOf(parts: Record<string, string>): Buffer {
  const files: Buffer[] = [];
  const list: Buffer[] = [];
  let at = 0;
  for (const [path, text] of Object.entries(parts)) {
    const name = Buffer.from(path);
    const body = Buffer.from(text);
    const sizes = Buffer.alloc(12);
    sizes.writeUInt32LE(crc32(body), 0);
    sizes.writeUInt32LE(body.length, 4);
    sizes.writeUInt32LE(body.length, 8);
    const lengths = Buffer.alloc(4);
    lengths.writeUInt16LE(name.length, 0);
    const offset = Buffer.alloc(4);
    offset.writeUInt32LE(at, 0);
    const start = Buffer.from([20, 0, 0, 0, 0, 0, 0, 0, 33, 0]);
    const file = Buffer.concat([Buffer.from("PK\x03\x04"), start, sizes, lengths, name, body]);
    list.push(
      Buffer.concat([Buffer.from("PK\x01\x02"), Buffer.from([20, 0]), start, sizes, lengths, Buffer.alloc(10), offset, name]),
    );
    files.push(file);
    at += file.length;
  }
  const names = Buffer.concat(list);
  const end = Buffer.alloc(22);
  end.write("PK\x05\x06", "latin1");
  end.writeUInt16LE(list.length, 8);
  end.writeUInt16LE(list.length, 10);
  end.writeUInt32LE(names.length, 12);
  end.writeUInt32LE(at, 16);
  return Buffer.concat([...files, names, end]);
}

export const OFFICE = "application/vnd.openxmlformats-officedocument";
export const WORD_FILE = {
  buffer: zipOf({ "[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>" }),
  mimeType: `${OFFICE}.wordprocessingml.document`,
  name: "Draft plan for the synthetic working group on returns second edition.docx",
};
export const SPREADSHEET = {
  buffer: zipOf({ "[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<workbook/>" }),
  mimeType: `${OFFICE}.spreadsheetml.sheet`,
  name: "table.xlsx",
};

export const CAPABILITY = {
  available: true,
  closed_because: null,
  languages: ["ar", "en", "pga"],
  malware_scan: "not_performed",
  max_bytes: 10 * 1024 * 1024,
  max_pages: 5,
  media_types: ["application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp", WORD_FILE.mimeType, "text/plain"],
};
export const READING = {
  advice: [] as string[],
  document_sha256: "ab".repeat(32),
  fields: [],
  kept: false,
  kind: "pdf",
  legibility: "legible",
  malware_scan: "not_performed",
  page_count: 2,
  pages_read: 2,
  reader_version: "1.0.0",
  reading_id: `rdg_${"0".repeat(32)}`,
};
export const AMOUNT = {
  doubts: ["lookalike_letters", "second_reading_differs"],
  name: "amount",
  status: "review_required",
  suggestion: "SSP 1,500",
  value: "SSP 1,5OO",
};
export const PAYER_ROW = { file: 0, is_doubted: false, page: 1, text: `Received from ${PERSON}`, values: [] };
export const AMOUNT_ROW = { file: 0, is_doubted: true, page: 2, text: "Total SSP 1,5OO", values: [AMOUNT] };
export const ACCOUNT_ROW = {
  file: 0,
  is_doubted: true,
  page: 2,
  text: `Pay to account ${ACCOUNT}`,
  values: [{ doubts: ["identity_value"], name: "account_number", status: "review_required", suggestion: null, value: ACCOUNT }],
};
export const ANSWER = {
  about: "paper",
  kind: "found",
  looks_like: [] as object[],
  more: false,
  quotes: [PAYER_ROW, AMOUNT_ROW] as object[],
  warnings: [] as string[],
};

interface Question {
  files: (string | null)[];
  just_attached: boolean;
  language: string;
  question: string;
}
type Reply = (res: ServerResponse) => unknown;
export const json =
  (body: object, status = 200, headers: Record<string, string> = {}): Reply =>
  (res) =>
    res.writeHead(status, { "Content-Type": "application/json", ...headers }).end(JSON.stringify(body));
export const refusal = (status: number, reason: string, headers = {}): Reply => json({ reason }, status, headers);

/** The core API of this test. Each list of replies is used up first, then the standing reply counts. */
export const api = {
  capability: CAPABILITY as object,
  checked: [] as { body: string; isLeft: boolean; type: string }[],
  checks: [] as Reply[],
  questions: [] as Question[],
  answers: [] as Reply[],
  /** Replies to a question whose files could not be read, before the usual one. */
  answersWithoutFiles: [] as Reply[],
  standingAnswer: json(ANSWER),
};
const server = createServer(async (req, res) => {
  const chunks: Buffer[] = [];
  for await (const chunk of req) chunks.push(chunk as Buffer);
  const body = Buffer.concat(chunks).toString();
  if (req.url === "/v1/documents/capability") return json(api.capability)(res);
  if (req.url?.startsWith("/v1/documents/check")) {
    const call = { body, isLeft: false, type: req.headers["content-type"] ?? "" };
    res.on("close", () => {
      call.isLeft = !res.writableFinished;
    });
    api.checked.push(call);
    const sealed_text = `sealed-${api.checked.length}`;
    return (api.checks.shift() ?? json({ ...READING, sealed_text }))(res);
  }
  if (req.url === "/v1/documents/ask") {
    const asked = JSON.parse(body) as Question;
    api.questions.push(asked);
    if (asked.files.every((file) => file === null)) {
      const about = /\b(file|notes|document)\b|\bit\b/i.test(asked.question) ? "paper" : "ssra";
      return (api.answersWithoutFiles.shift() ?? json({ ...ANSWER, about, kind: "not_found", quotes: [] }))(res);
    }
    return (api.answers.shift() ?? api.standingAnswer)(res);
  }
  return json({}, 404)(res);
});

/** Starts the core API for the tests of a file, and sets it back before each of them. */
export function serveDocuments(): void {
  // A forwarded address is not known to the web server, so the limit of three documents a minute for
  // one visitor does not count here. It has tests of its own.
  test.use({ extraHTTPHeaders: { "X-Forwarded-For": "192.0.2.1" } });
  test.beforeAll(async () => {
    await new Promise<void>((resolve) => server.listen(browserTestPorts.api, "127.0.0.1", resolve));
  });
  test.afterAll(() => {
    server.closeAllConnections();
    server.close();
  });
  test.beforeEach(async ({ request }) => {
    Object.assign(api, {
      answers: [],
      answersWithoutFiles: [],
      capability: CAPABILITY,
      checked: [],
      checks: [],
      questions: [],
      standingAnswer: json(ANSWER),
    });
    await request.delete(`${runtimeUrl}/test/requests`);
  });
}

export const composerOf = (page: Page): Locator => page.locator("#ssra-chat-input");
export const answersOf = (page: Page): Locator => page.locator("article.message-row-assistant:not([aria-busy])");
export const pendingOf = (page: Page): Locator => page.locator('article.message-row-assistant[aria-busy="true"]');
export const messagesOf = (page: Page): Locator => page.locator("article.message-row-user");
export const chipsOf = (page: Page): Locator => page.getByTestId("attachment-chip");
export const noteOf = (page: Page): Locator => page.locator("#composer-attachment-privacy");

export async function attach(page: Page, ...files: (typeof PDF)[]): Promise<void> {
  const answered = page.waitForResponse("**/api/documents/capability");
  await page.locator("#composer-file-input").setInputFiles(files);
  await answered;
  await expect(chipsOf(page).first()).toBeVisible();
}

export async function send(page: Page, question: string): Promise<Locator> {
  const before = await answersOf(page).count();
  await composerOf(page).fill(question);
  await composerOf(page).press("Enter");
  await expect(answersOf(page)).toHaveCount(before + 1, { timeout: 15_000 });
  return answersOf(page).last();
}

/** What the runtime was asked: the words of each chat turn. */
export async function chatTurns(request: APIRequestContext): Promise<string[]> {
  const calls = (await (await request.get(`${runtimeUrl}/test/requests`)).json()) as {
    body?: { message: string };
  }[];
  return calls.flatMap(({ body }) => (body ? [body.message] : []));
}
