import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { browserTestPorts } from "./ports";

const mockRuntimeUrl = `http://127.0.0.1:${browserTestPorts.runtime}`;

// Privacy of the device store, several open tabs, sign-out, and questions asked while an answer loads.
// Replies come from the synthetic runtime; names, numbers and addresses are made up.
const STORE_KEY = "ssra-chat-store-v2";
const REPLY = "Synthetic browser verification response.";

const composerOf = (page: Page): Locator => page.getByRole("textbox", { name: "Ask SSRA Assist" });
const repliesOf = (page: Page): Locator =>
  page.locator("article.message-row-assistant:not([aria-busy])").filter({ visible: true });
const pendingOf = (page: Page): Locator => page.locator('article.message-row-assistant[aria-busy="true"]');
const hintOf = (page: Page): Locator => page.locator("#composer-hint");
const railOf = (page: Page): Locator => page.getByRole("navigation", { name: "Saved conversations" });

async function ask(page: Page, message: string): Promise<void> {
  const before = await repliesOf(page).count();
  await composerOf(page).fill(message);
  await composerOf(page).press("Enter");
  await expect(repliesOf(page)).toHaveCount(before + 1, { timeout: 20_000 });
}

async function stored(page: Page): Promise<{ raw: string; saveHistory?: boolean; titles: string[] }> {
  return page.evaluate((key) => {
    const raw = localStorage.getItem(key) ?? "{}";
    const store = JSON.parse(raw) as { saveHistory?: boolean; conversations?: { title: string }[] };
    return { raw, saveHistory: store.saveHistory, titles: (store.conversations ?? []).map((c) => c.title) };
  }, STORE_KEY);
}

async function forgottenIds(request: APIRequestContext): Promise<Set<string>> {
  const calls = (await (await request.get(`${mockRuntimeUrl}/test/requests`)).json()) as { forgotten?: string[] }[];
  return new Set(calls.flatMap((call) => call.forgotten ?? []));
}

async function nextTheme(page: Page): Promise<void> {
  await page.locator("#header-kebab-btn").click();
  await page.locator("#header-menu-theme-btn").click();
  await page.keyboard.press("Escape");
}

async function openPrivacySettings(page: Page): Promise<void> {
  await page.locator("#open-settings-btn").click();
  await page.getByRole("tab", { name: "Privacy" }).click();
}

async function registerAndOpenChat(page: Page): Promise<void> {
  await page.goto("/signup");
  await page.getByTestId("signup-name-input").fill("Synthetic Person");
  await page.getByTestId("signup-email-input").fill(`person-${Date.now()}@example.invalid`);
  await page.getByTestId("signup-password-input").fill(["Synthetic", "Pass", "1"].join("-"));
  await page.getByTestId("console-signup-submit-btn").click();
  await page.waitForFunction(() => localStorage.getItem("ssra-authenticated-session-v1") !== null);
  await page.goto("/en");
  await expect(page.getByRole("button", { name: /sign out/i })).toBeVisible();
}

// A microphone that stays on until something stops it.
async function useFakeMicrophone(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const live = new Set<object>();
    class FakeRecognition {
      onresult: ((ev: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      start() {
        live.add(this);
      }
      stop() {
        live.delete(this);
        this.onend?.();
      }
      abort() {
        this.stop();
      }
    }
    Object.defineProperty(window, "SpeechRecognition", { configurable: true, value: FakeRecognition });
    Object.defineProperty(window, "MediaRecorder", { configurable: true, value: undefined });
    Object.defineProperty(window, "__liveMicrophones", { value: () => live.size });
  });
}
const liveMicrophones = (page: Page): Promise<number> =>
  page.evaluate(() => (window as unknown as { __liveMicrophones: () => number }).__liveMicrophones());
const savedAutoNarrate = (page: Page): Promise<boolean> =>
  page.evaluate((key) => JSON.parse(localStorage.getItem(key) ?? "{}").autoNarrate, STORE_KEY);

test("a question that failed never leaves private identifiers on the device", async ({ page, context }) => {
  await page.goto("/en");
  await context.setOffline(true);
  await ask(
    page,
    "TIN 123 456 789 or 123-456-789, ID r1234567 and P12345678, call 0912345678, mail jane@example.invalid. I paid 250 000 000 SSP and SSP 123 456 789.",
  );
  await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
  const { raw, titles } = await stored(page);
  for (const secret of ["TIN 123 456 789", "123-456-789", "r1234567", "P12345678", "0912345678", "jane@example.invalid"]) {
    expect(raw).not.toContain(secret);
  }
  expect(raw).toContain("250 000 000 SSP");
  expect(raw).toContain("SSP 123 456 789");
  expect(titles[0]).toMatch(/^TIN \[REDACTED_TIN\]/);
});

test("a store written by an earlier version is cleaned when the page opens", async ({ page }) => {
  await page.goto("/en");
  await page.evaluate((key) => {
    const question = "My number is 123456789";
    localStorage.setItem(
      key,
      JSON.stringify({
        conversations: [
          {
            id: `thr_web_${"a".repeat(32)}`,
            title: "Earlier question",
            isAuthenticated: false,
            updatedAtMs: Date.now(),
            turns: [
              { role: "user", content: question },
              { role: "assistant", content: "Not answered", meta: { tier: "T0", kind: "failure", retry_text: question } },
              { role: "user", content: "a".repeat(50_000) },
            ],
          },
        ],
      }),
    );
  }, STORE_KEY);
  await page.reload();
  // Cleaning is linear: one long word must not freeze the page.
  await expect(railOf(page)).toContainText("Earlier question", { timeout: 4_000 });
  const { raw } = await stored(page);
  expect(raw).not.toContain("retry_text");
  expect(raw).not.toContain("123456789");
});

test("two open tabs keep each other's conversations, deletions and saving choice", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "First question");
  const other = await context.newPage();
  await other.goto("/en");
  await expect(railOf(other)).toContainText("First question");

  await page.locator("#new-chat-btn").click();
  await ask(page, "Second question");
  await expect(railOf(other)).toContainText("Second question");
  await nextTheme(other);
  expect((await stored(page)).titles).toEqual(["Second question", "First question"]);

  await openPrivacySettings(other);
  await other.locator("#purge-local-btn").click();
  await other.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await expect(railOf(page)).not.toContainText("question");
  await expect(repliesOf(page)).toHaveCount(0);
  await nextTheme(page);
  expect((await stored(page)).titles).toEqual([]);

  await openPrivacySettings(other);
  await other.locator("#toggle-history-btn").click();
  await expect.poll(async () => (await stored(page)).saveHistory).toBe(false);
  await nextTheme(page);
  expect((await stored(page)).saveHistory).toBe(false);
});

test("a tab with an answer in flight keeps it when another tab saves", async ({ page, context }) => {
  await page.goto("/en");
  const other = await context.newPage();
  await other.goto("/en");
  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  await ask(other, "Question from the other tab");
  await expect(repliesOf(page)).toHaveCount(1, { timeout: 10_000 });
  await expect(railOf(page)).toContainText("Question from the other tab");
  expect((await stored(page)).titles).toEqual(["synthetic-scenario:slow", "Question from the other tab"]);
});

test("deleting a conversation deletes the server's copy, also after a failed attempt", async ({ page, request }) => {
  await page.clock.install();
  await page.goto("/en");
  await ask(page, "Question to delete");
  const [threadId] = (await stored(page)).raw.match(/thr_web_[0-9a-f]{32}/) ?? [];
  await page.route("**/api/conversations/forget", (route) => route.abort(), { times: 1 });
  const failed = page.waitForEvent("requestfailed");
  await openPrivacySettings(page);
  await page.locator("#purge-local-btn").click();
  await page.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await failed;
  await expect(hintOf(page)).toContainText("not deleted yet");

  const retried = page.waitForResponse("**/api/conversations/forget");
  await page.clock.fastForward(31_000);
  const response = await retried;
  expect(response.status()).toBe(200);
  expect(response.request().postDataJSON()).toEqual({ thread_ids: [threadId] });
  await expect(hintOf(page)).toContainText("is now deleted");
  expect(await forgottenIds(request)).toContain(threadId);
});

test("a delete call that gets no reply is reported", async ({ page }) => {
  await page.addInitScript(() => {
    const timeout = AbortSignal.timeout.bind(AbortSignal);
    AbortSignal.timeout = (ms) => timeout(ms === 20_000 ? 300 : ms);
  });
  await page.goto("/en");
  await ask(page, "Question to delete");
  await page.route("**/api/conversations/forget", () => {});
  await openPrivacySettings(page);
  await page.locator("#purge-local-btn").click();
  await page.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await expect(hintOf(page)).toContainText("not deleted yet");
});

test("the delete route refuses anything but a short list of thread ids", async ({ request }) => {
  const phoneThread = "thr_whatsapp__211900000000";
  const malformed = [[], ["../x"], [phoneThread], ["thr_web_a", phoneThread], Array(51).fill("thr_web_a")];
  for (const data of [{}, ...malformed.map((thread_ids) => ({ thread_ids }))]) {
    expect((await request.post("/api/conversations/forget", { data })).status()).toBe(400);
  }
});

test("a conversation deleted in one tab stays deleted when another tab's answer arrives", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "Question to delete");
  const other = await context.newPage();
  await other.goto("/en");
  await expect(railOf(other)).toContainText("Question to delete");
  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  const answered = page.waitForResponse("**/api/turns");
  const threadIds = (await stored(page)).raw.match(/thr_web_[0-9a-f]{32}/g) ?? [];
  expect(threadIds).not.toEqual([]);

  await openPrivacySettings(other);
  await other.locator("#purge-local-btn").click();
  await other.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await expect(railOf(other)).not.toContainText("Question to delete");
  await expect(pendingOf(page)).toHaveCount(0);

  await answered;
  await nextTheme(page);
  await nextTheme(other);
  await expect(railOf(other)).not.toContainText("Question to delete");
  const { raw, titles } = await stored(page);
  expect(titles).toEqual([]);
  // A thread id opens the conversation on the server, so none may stay on a shared device.
  for (const id of threadIds) expect(raw).not.toContain(id);
  expect(raw).not.toMatch(/thr_web_[0-9a-f]{13}/);
});

test("an answer to a conversation deleted in another tab is not read aloud", async ({ page, context }) => {
  await page.addInitScript(() => {
    const spoken: string[] = [];
    Object.defineProperty(window, "__spoken", { value: spoken });
    window.speechSynthesis.speak = (utterance: SpeechSynthesisUtterance) => {
      spoken.push(utterance.text);
    };
  });
  const spoken = (): Promise<string[]> =>
    page.evaluate(() => (window as unknown as { __spoken: string[] }).__spoken);
  await page.goto("/en");
  await page.evaluate((key) => {
    localStorage.setItem(key, JSON.stringify({ autoNarrate: true, conversations: [], saveHistory: true }));
  }, STORE_KEY);
  await page.reload();
  await ask(page, "Question to delete");
  await expect.poll(async () => (await spoken()).length).toBeGreaterThan(0);
  const before = (await spoken()).length;

  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  const answered = page.waitForResponse("**/api/turns");
  const other = await context.newPage();
  await other.goto("/en");
  await openPrivacySettings(other);
  await other.locator("#purge-local-btn").click();
  await other.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await expect(pendingOf(page)).toHaveCount(0);
  await answered;
  await nextTheme(page);
  expect((await spoken()).length).toBe(before);
});

test("an answer to a conversation deleted in another tab does not change the page language", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "Question to delete");
  let answer = (): void => {};
  const deleted = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.route("**/api/turns", async (route) => {
    await deleted;
    await route.fulfill({
      json: { answer: { segments: [{ text: "Synthetic answer" }] }, locale: "ar", locale_source: "explicit_request" },
    });
  });
  await composerOf(page).fill("Question in flight");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  const other = await context.newPage();
  await other.goto("/en");
  await openPrivacySettings(other);
  await other.locator("#purge-local-btn").click();
  await other.locator("#confirm-modal-backdrop").getByRole("button", { name: /delete/i }).click();
  await expect(pendingOf(page)).toHaveCount(0);
  const answered = page.waitForResponse("**/api/turns");
  answer();
  await answered;
  await nextTheme(page);
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(repliesOf(page)).toHaveCount(0);
});

for (const clock of ["running", "stopped"]) test(`two tabs asking in the same conversation keep both answers, clock ${clock}`, async ({ page, context }) => {
  // With a stopped clock, every answer has the same time.
  if (clock === "stopped") await context.clock.setFixedTime(new Date());
  await page.goto("/en");
  await ask(page, "Shared question");
  const other = await context.newPage();
  await other.goto("/en");
  await railOf(other).getByText("Shared question").click();
  await expect(repliesOf(other)).toHaveCount(1);

  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  // Saving while the answer loads must not make the other tab send the question back.
  await nextTheme(page);
  await ask(other, "Quick question from the other tab");
  await expect(pendingOf(page)).toBeVisible();

  await expect(repliesOf(page)).toHaveCount(3, { timeout: 10_000 });
  await expect(repliesOf(other)).toHaveCount(3);
  const questions = ["Shared question", "Quick question from the other tab", "synthetic-scenario:slow"];
  for (const tab of [page, other]) {
    const asked = tab.locator("article.message-row-user").filter({ visible: true });
    await expect(asked).toHaveCount(questions.length);
    for (const [i, question] of questions.entries()) await expect(asked.nth(i)).toContainText(question);
  }
  expect(await savedQuestions(page)).toEqual(questions);
});

const savedTurns = (page: Page, role: "user" | "assistant"): Promise<string[]> =>
  page.evaluate(
    ([key, wanted]) => {
      const store = JSON.parse(localStorage.getItem(key!) ?? "{}") as {
        conversations?: { turns: { role: string; content: string }[] }[];
      };
      return (store.conversations ?? []).flatMap((c) => c.turns.filter((t) => t.role === wanted).map((t) => t.content));
    },
    [STORE_KEY, role],
  );
const savedQuestions = (page: Page): Promise<string[]> => savedTurns(page, "user");
const savedReplies = (page: Page): Promise<string[]> => savedTurns(page, "assistant");

test("an answer that a simultaneous save in another tab wrote over is saved again", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "Shared question");
  const other = await context.newPage();
  await other.goto("/en");
  await railOf(other).getByText("Shared question").click();
  const third = await context.newPage();
  await third.goto("/privacy");

  const { raw: older } = await stored(page);
  await ask(page, "Question that is written over");
  await expect(repliesOf(other)).toHaveCount(2);
  // Another tab that had read the older store saves at the same moment.
  await third.evaluate(([key, raw]) => localStorage.setItem(key!, raw!), [STORE_KEY, older]);
  await expect.poll(() => savedQuestions(third)).toEqual(["Shared question", "Question that is written over"]);
  expect(await savedReplies(third)).toEqual([REPLY, REPLY]);
  await expect(repliesOf(page)).toHaveCount(2);
  await expect(repliesOf(other)).toHaveCount(2);
});

test("a question tried again appears once in every tab", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "Shared question");
  await page.route("**/api/turns", (route) => route.abort(), { times: 1 });
  await ask(page, "Question that fails first");
  const other = await context.newPage();
  await other.goto("/en");
  await railOf(other).getByText("Shared question").click();
  await expect(repliesOf(other)).toHaveCount(2);

  await page.locator("[data-retry-turn]").click();
  await expect(page.locator("[data-retry-turn]")).toHaveCount(0);
  await expect(repliesOf(page)).toHaveCount(2);
  await expect(repliesOf(other).last()).toContainText(REPLY);
  await nextTheme(other);
  await expect(repliesOf(other)).toHaveCount(2);
  expect(await savedQuestions(page)).toEqual(["Shared question", "Question that fails first"]);
});

test("a failure that a retry turned into an officer handoff disappears in every tab", async ({ page, context }) => {
  await page.goto("/en");
  await page.route("**/api/turns", (route) => route.abort(), { times: 1 });
  await ask(page, "Please refund my tax");
  const other = await context.newPage();
  await other.goto("/en");
  await railOf(other).getByText("Please refund my tax").click();
  await expect(repliesOf(other)).toHaveCount(1);

  const handoff = { answer: { segments: [{ text: "An SSRA officer has to handle this." }] }, tier: "T4" };
  await page.route("**/api/turns", (route) => route.fulfill({ json: handoff }), { times: 1 });
  await page.locator("[data-retry-turn]").click();
  await expect(repliesOf(page)).toContainText("An SSRA officer has to handle this.");
  // The handoff is about one person's case, so only the question is stored.
  await expect(repliesOf(other)).toHaveCount(0);
  await nextTheme(other);
  expect(await savedQuestions(page)).toEqual(["Please refund my tax"]);
  expect(await savedReplies(page)).toEqual([]);
  await expect(repliesOf(page)).toHaveCount(1);
});

test("clearing the browser's data empties the open chat", async ({ page, context }) => {
  await page.goto("/en");
  await ask(page, "Question to forget");
  const other = await context.newPage();
  await other.goto("/privacy");
  await other.evaluate(() => localStorage.clear());
  await expect(repliesOf(page)).toHaveCount(0);
  await nextTheme(page);
  expect(await savedQuestions(page)).toEqual([]);
});

test("signing out clears the chat, the draft, the files and the answer in flight", async ({ page }) => {
  await registerAndOpenChat(page);
  await ask(page, "Private question one");
  await page.locator("#composer-file-input").setInputFiles({
    buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    mimeType: "image/png",
    name: "private.png",
  });
  await expect(page.getByTestId("attachment-chip")).toBeVisible();
  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  await composerOf(page).fill("Private draft");
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(hintOf(page)).toContainText("Signed out cleanly.");
  await expect(page.locator("article.message-row")).toHaveCount(0);
  await expect(page.getByTestId("attachment-chip")).toHaveCount(0);
  await expect(composerOf(page)).toHaveValue("");
  await nextTheme(page);
  const { raw, titles } = await stored(page);
  expect(titles).toEqual([]);
  expect(raw).not.toContain("Private");
  // The stopped answer must not put the last person's question back.
  await expect(composerOf(page)).toHaveValue("");
});

test("a file that is still being checked at the sign-out is not added afterwards", async ({ page }) => {
  await page.addInitScript(() => {
    const read = File.prototype.arrayBuffer;
    const waiting = new Promise<void>((resolve) => {
      (window as unknown as { goOn: () => void }).goOn = resolve;
    });
    File.prototype.arrayBuffer = async function () {
      const bytes = await read.call(this);
      await waiting;
      return bytes;
    };
  });
  await registerAndOpenChat(page);
  const file = {
    buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    mimeType: "image/png",
    name: "private.png",
  };
  await page.locator("#composer-file-input").setInputFiles(file);
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(hintOf(page)).toContainText("Signed out cleanly.");
  await page.evaluate(() => (window as unknown as { goOn: () => void }).goOn());
  // The same way for a file of the next person, which is the sign that the first one is done.
  await page.locator("#composer-file-input").setInputFiles({ ...file, name: "next.png" });
  await expect(page.getByTestId("attachment-chip")).toHaveCount(1);
  await expect(page.getByTestId("attachment-chip")).toContainText("next.png");
});

test("signing out deletes the server's copy of every saved chat", async ({ page, context, request }) => {
  await registerAndOpenChat(page);
  await ask(page, "Private question one");
  const other = await context.newPage();
  await other.goto("/en");
  await ask(other, "Private question two");
  const { raw, titles } = await stored(other);
  expect(titles).toHaveLength(2);
  const ids = [...new Set(raw.match(/thr_web_[0-9a-f]{32}/g))];
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(hintOf(page)).toContainText("Signed out cleanly.");
  await expect.poll(async () => [...(await forgottenIds(request))]).toEqual(expect.arrayContaining(ids));
});

test("signing out on another page deletes the server's copy of the chats in an open tab", async ({
  page,
  context,
  request,
}) => {
  await registerAndOpenChat(page);
  await ask(page, "Private question one");
  const [threadId] = (await stored(page)).raw.match(/thr_web_[0-9a-f]{32}/) ?? [];
  const other = await context.newPage();
  await other.goto("/signin");
  const status = await other.evaluate(async () => {
    const headers = { "X-SSRA-Logout": "1" };
    return (await fetch("/realms/ssra/protocol/openid-connect/logout", { method: "POST", headers })).status;
  });
  expect(status).toBe(200);
  await expect.poll(async () => [...(await forgottenIds(request))]).toContain(threadId);
  await expect(page.locator("article.message-row")).toHaveCount(0);
});

test("signing out in one tab clears the chat in the other signed-in tab", async ({ page, context }) => {
  await registerAndOpenChat(page);
  const other = await context.newPage();
  await other.goto("/en");
  await ask(other, "Private question two");
  await composerOf(other).fill("Private draft");
  await other.locator("#open-call-btn").click();
  await other.getByTestId("call-type-toggle-btn").click();
  await other.getByTestId("call-text-input").fill("Private call draft");
  await page.getByRole("button", { name: /sign out/i }).click();
  await expect(other.locator("article.message-row")).toHaveCount(0);
  await expect(composerOf(other)).toHaveValue("");
  await expect(other.getByTestId("call-text-input")).toHaveValue("");
  await other.keyboard.press("Escape");
  await nextTheme(other);
  expect((await stored(other)).titles).toEqual([]);
});

test("a follow-up typed while an answer loads is kept, and only Stop cancels", async ({ page }) => {
  await page.goto("/en");
  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(pendingOf(page)).toBeVisible();
  await composerOf(page).fill("My follow-up");
  await composerOf(page).press("Enter");
  await expect(hintOf(page)).toContainText("An answer is still loading.");
  await expect(repliesOf(page)).toHaveCount(1, { timeout: 10_000 });
  await expect(repliesOf(page)).toContainText(REPLY);
  await expect(composerOf(page)).toHaveValue("My follow-up");
  await expect(hintOf(page)).toContainText("The answer arrived.");
  await composerOf(page).press("Enter");
  await expect(repliesOf(page)).toHaveCount(2);

  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await page.getByRole("button", { name: "Stop generating" }).click();
  await expect(repliesOf(page).last()).toContainText("You stopped this answer before it arrived.");
});

test("a failed question comes back whole, ready to send", async ({ page, context }) => {
  await page.setViewportSize({ height: 640, width: 360 });
  await page.goto("/en");
  await context.setOffline(true);
  await ask(page, "One line\nTwo lines\nThree lines\nFour lines");
  await expect(composerOf(page)).toHaveValue(/Four lines$/);
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
  expect(await composerOf(page).evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(2);
  await context.setOffline(false);
  await ask(page, "synthetic-scenario:unavailable");
  await expect(hintOf(page)).toContainText("Not answered.");
  await composerOf(page).fill("synthetic-scenario:slow");
  await composerOf(page).press("Enter");
  await expect(hintOf(page)).toHaveText("");
});

test("the call dialog keeps a question or an officer request made while an answer loads", async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 });
  await page.goto("/en");
  await page.locator("#open-call-btn").click();
  const typeToggle = page.getByTestId("call-type-toggle-btn");
  const typed = page.getByTestId("call-text-input");
  const status = page.locator("#call-voice-status");
  await typeToggle.click();
  await typed.fill("synthetic-scenario:slow");
  await typed.press("Enter");
  await expect(typeToggle).toBeFocused();

  await typeToggle.click();
  await typed.fill("Second typed question");
  await typed.press("Enter");
  await expect(status).toContainText("An answer is still loading.");
  await expect(typed).toHaveValue("Second typed question");
  await page.locator("#call-officer-btn").click();
  await expect(page.locator("#call-status-label")).not.toContainText("How to contact SSRA");
  await expect(status).toContainText("Ask how to contact SSRA when it arrives.");

  await expect(status).toContainText("The answer arrived.", { timeout: 10_000 });
  await typed.press("Enter");
  await expect(page.locator("#call-thread")).toContainText("Second typed question");
});

test("Escape on the call dialog turns the microphone off", async ({ page }) => {
  await useFakeMicrophone(page);
  await page.goto("/en");
  await page.locator("#open-call-btn").click();
  await page.locator("#call-listen-btn").click();
  await expect.poll(() => liveMicrophones(page)).toBe(1);
  await page.keyboard.press("Escape");
  await expect(page.locator("#call-modal-backdrop")).not.toHaveClass(/open/);
  expect(await liveMicrophones(page)).toBe(0);
  await expect(page.locator("#composer-recording-bar")).toBeHidden();
});

test("cancelling voice mode also stops reading later answers aloud", async ({ page }) => {
  await useFakeMicrophone(page);
  await page.goto("/en");
  for (const cancel of [
    () => page.keyboard.press("Escape"),
    // The dock covers this button in voice mode, but a screen reader or a switch can still press it.
    () => page.locator("#composer-rec-cancel").dispatchEvent("click"),
  ]) {
    await page.locator("#composer-voicemode-btn").click();
    await expect.poll(() => liveMicrophones(page)).toBe(1);
    expect(await savedAutoNarrate(page)).toBe(true);
    await cancel();
    await expect.poll(() => liveMicrophones(page)).toBe(0);
    expect(await savedAutoNarrate(page)).toBe(false);
  }
});

for (const viewport of [
  { height: 640, width: 360 },
  { height: 844, width: 390 },
]) {
  for (const [locale, added] of [
    ["en", "quarterly_return_screenshot_october.png attached. ledger.xlsm: This kind of file cannot be read. Save it as a PDF, or take a photo of it."],
    ["ar", "أُرفق الملف quarterly_return_screenshot_october.png. ledger.xlsm: لا يمكن قراءة هذا النوع من الملفات. احفظه بصيغة PDF أو التقط صورة له."],
  ] as const) {
    test(`call dialog and attachments fit ${viewport.width}x${viewport.height} in ${locale}`, async ({ browser }) => {
      const context = await browser.newContext({ hasTouch: true, isMobile: true, viewport });
      const page = await context.newPage();
      try {
        await page.goto(`/${locale}`);
        await page.locator("#open-call-btn").click();
        const spill = await page
          .locator("#call-transcript-live, #call-voice-status")
          .evaluateAll((els) => els.map((el) => el.scrollHeight - el.clientHeight));
        expect(Math.max(...spill)).toBeLessThanOrEqual(1);
        await page.keyboard.press("Escape");

        await page.locator("#composer-file-input").setInputFiles([
          {
            buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
            mimeType: "image/png",
            name: "quarterly_return_screenshot_october.png",
          },
          { buffer: Buffer.from("synthetic"), mimeType: "application/octet-stream", name: "ledger.xlsm" },
        ]);
        await expect(page.locator("#chat-announcer")).toHaveText(added);
        const chips = page.getByTestId("attachment-chip");
        await expect(chips).toHaveCount(2);
        for (const chip of await chips.all()) {
          const type = chip.locator(".attachment-name > span").last();
          await expect(type).toHaveText(/^\.(png|xlsm)$/);
          expect(await type.evaluate((el) => el.scrollWidth <= el.parentElement!.clientWidth)).toBe(true);
          expect((await chip.locator(".attachment-stem").boundingBox())?.width).toBeGreaterThan(30);
          const spilled = await chip.locator(".attachment-meta").evaluate((el) => {
            const chipBox = el.parentElement?.getBoundingClientRect();
            const box = el.getBoundingClientRect();
            return !chipBox || box.left < chipBox.left || box.right > chipBox.right || el.scrollWidth > el.clientWidth;
          });
          expect(spilled).toBe(false);
          const remove = await chip.locator("[data-remove-att]").boundingBox();
          expect(remove?.x).toBeGreaterThanOrEqual(0);
          expect((remove?.x ?? 0) + (remove?.width ?? 0)).toBeLessThanOrEqual(viewport.width);
          await chip.locator("[data-remove-att]").click({ trial: true });
        }
      } finally {
        await context.close();
      }
    });
  }
}

test("English fallback text on the Arabic page is marked as English, left to right", async ({ page, context }) => {
  await page.goto("/ar");
  const composer = page.locator("#ssra-chat-input");
  await context.setOffline(true);
  await composer.fill("synthetic");
  await composer.press("Enter");
  const failure = repliesOf(page).locator(".turn-content-text");
  await expect(failure).toContainText("You’re offline");
  await page.locator("#open-call-btn").click();
  for (const el of [
    failure,
    page.locator(".composer-disclosure"),
    page.locator("#call-modal-title"),
    page.locator("#call-transcript-live"),
    page.locator("#call-voice-status"),
    page.locator("#call-thread .call-system-note").first(),
  ]) {
    expect(await el.evaluate((n) => [n.closest("[lang]")?.getAttribute("lang"), getComputedStyle(n).direction])).toEqual([
      "en",
      "ltr",
    ]);
  }
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
});

test("conversation search exposes the active result, and copy and feedback results are announced", async ({ page }) => {
  await page.goto("/en");
  await ask(page, "Synthetic alpha");
  await page.locator("#new-chat-btn").click();
  await ask(page, "Synthetic beta");
  const announcer = page.locator("#chat-announcer");

  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async () => {} } });
  });
  await page.locator("[data-copy]").click();
  await expect(announcer).toHaveText("Answer copied.");
  await page.route("**/v1/analytics/feedback", (route) => route.fulfill({ body: "{}", status: 500 }));
  await page.locator("[data-csat]").first().click();
  await expect(announcer).toHaveText("Feedback was not sent. Try again.");

  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", { name: "Search saved conversations" });
  await expect(search).toBeFocused();
  const active = page.getByRole("listbox", { name: "Search results" }).getByRole("option", { selected: true });
  await expect(active).toContainText("Synthetic beta");
  await search.press("ArrowDown");
  await expect(active).toContainText("Synthetic alpha");
  await expect(search).toHaveAttribute("aria-activedescendant", (await active.getAttribute("id")) ?? "missing");
  await search.fill("no such conversation");
  await expect(search).toHaveAttribute("aria-expanded", "false");
  await expect(search).not.toHaveAttribute("aria-activedescendant", /.+/);
});

test("Sign in and Register stay readable at 200% text", async ({ browser }) => {
  const context = await browser.newContext({ bypassCSP: true, viewport: { height: 768, width: 1366 } });
  const page = await context.newPage();
  try {
    await page.goto("/en");
    await page.evaluate(() => {
      document.documentElement.style.fontSize = "200%";
    });
    for (const name of ["Sign in", "Register"]) {
      const button = page.getByRole("button", { exact: true, name });
      expect(await button.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
    }
  } finally {
    await context.close();
  }
});
