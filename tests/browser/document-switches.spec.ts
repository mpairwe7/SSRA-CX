import { expect, type Page, test } from "@playwright/test";
import { browserTestPorts } from "./ports";

// The server's side of the switches has its own tests (apps/web/tests/document-switches.test.mjs).
// Here the page gets synthetic answers.
const consoleBaseUrl = `http://127.0.0.1:${browserTestPorts.console}`;

async function openConsole(page: Page, role: "ssra_admin" | "ssra_auditor") {
  const isOn: Record<string, boolean> = { attachments: true, reading: true };
  const server = { status: 200, changes: [] as unknown[] };
  await page.route("**/api/admin/document-switches", async (route) => {
    if (route.request().method() === "POST" && server.status === 200) {
      const change = route.request().postDataJSON() as { name: string; on: boolean };
      server.changes.push(change);
      isOn[change.name] = change.on;
    }
    await route.fulfill({
      status: server.status,
      json: {
        switches: ["attachments", "reading"].map((name) => ({
          name,
          on: isOn[name],
          changed_at: isOn[name] ? null : "2027-01-01T10:00:00.000Z",
          changed_by: isOn[name] ? null : "Synthetic <b>Admin</b>",
        })),
        deployment: { available: true, closed_because: null },
        can_change: role === "ssra_admin",
        observed_at: "2027-01-01T10:00:00.000Z",
      },
    });
  });
  await page.addInitScript((signedInAs) => {
    const session = { role: signedInAs, email: "synthetic@test.invalid", displayName: "Synthetic" };
    localStorage.setItem("ssra-authenticated-session-v1", JSON.stringify(session));
  }, role);
  await page.goto(`${consoleBaseUrl}/admin`);
  return server;
}

test("an admin switches document reading off with the keyboard", async ({ page }) => {
  const server = await openConsole(page, "ssra_admin");
  const reading = page.getByRole("switch", { name: "Document reading" });
  await expect(reading).toBeChecked();
  await reading.focus();
  await page.keyboard.press("Space");
  await expect(reading).not.toBeChecked();
  await expect(reading).toBeFocused();
  expect(server.changes).toEqual([{ name: "reading", on: false }]);
  const panel = page.getByRole("region", { name: "Documents", exact: true });
  await expect(panel).toContainText("Documents are not read now");
  await expect(panel).toContainText("Switched off on 1 Jan, 12:00:00 by Synthetic <b>Admin</b>.");
  await expect(page.locator("#ops-live-announcer")).toHaveText("Document reading is switched off.");

  server.status = 401;
  await page.getByRole("switch", { name: "Attachments" }).click();
  await expect(panel.getByRole("alert")).toContainText("Your session has ended");
  await expect(panel.getByRole("switch")).toHaveCount(0);
  await expect(panel.getByRole("link", { name: "Sign in again" })).toBeVisible();
});

test("an auditor sees the switches and cannot change them", async ({ page }) => {
  await openConsole(page, "ssra_auditor");
  await page.goto(`${consoleBaseUrl}/admin/flags`);
  const panel = page.getByRole("region", { name: "Documents", exact: true });
  await expect(panel.getByText("On (Read-Only)")).toHaveCount(2);
  await expect(panel.getByRole("switch")).toHaveCount(0);
});

test("the open chat takes no more files when staff switch attachments off", async ({ page }) => {
  let attachments = false;
  await page.route("**/api/documents/capability", (route) =>
    route.fulfill({
      json: { available: false, closed_because: attachments ? "off" : "switched_off", attachments },
    }),
  );
  await page.goto("/en");
  const add = page.getByTestId("composer-add-btn");
  await expect(add).toBeVisible();
  const file = { name: "notice.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  await page.locator("#composer-file-input").setInputFiles(file);
  await expect(add).toBeHidden();
  await expect(page.locator("#composer-attachments")).toBeEmpty();
  await expect(page.getByText("Files and photos cannot be added at the moment.")).toBeVisible();

  attachments = true;
  await page.locator("#composer-file-input").setInputFiles(file);
  await expect(add).toBeVisible();
  await expect(page.locator("#composer-attachments")).toContainText("notice.pdf");
  await expect(page.getByText("Files and photos cannot be added at the moment.")).toBeHidden();
});

test("the button for files comes back when the person returns to the page", async ({ page }) => {
  let attachments = false;
  let asked = 0;
  await page.route("**/api/documents/capability", (route) => {
    asked += 1;
    return route.fulfill({ json: { available: false, closed_because: "off", attachments } });
  });
  await page.goto("/en");
  const add = page.getByTestId("composer-add-btn");
  const returnToPage = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await returnToPage();
  expect(asked).toBe(0);
  const file = { name: "notice.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  await page.locator("#composer-file-input").setInputFiles(file);
  await expect(add).toBeHidden();

  // While it is still off, coming back must not move the focus of a person who works elsewhere.
  const language = page.getByRole("button", { name: /language/i }).first();
  await language.focus();
  await Promise.all([page.waitForResponse("**/api/documents/capability"), returnToPage()]);
  await expect(language).toBeFocused();
  await expect(add).toBeHidden();

  attachments = true;
  await returnToPage();
  await expect(add).toBeVisible();
  await expect(page.getByText("Files and photos cannot be added at the moment.")).toBeHidden();
});

test("a file is not added for the next person when the session ends during the question", async ({
  page,
  context,
}) => {
  await page.addInitScript(() => {
    const session = { role: "ssra_admin", email: "synthetic@test.invalid", displayName: "Synthetic" };
    localStorage.setItem("ssra-authenticated-session-v1", JSON.stringify(session));
  });
  const off = { available: false, closed_because: "switched_off", attachments: false };
  await page.route("**/api/documents/capability", (route) => route.fulfill({ json: off }));
  await page.goto("/en");
  const input = page.locator("#composer-file-input");
  const file = { name: "private.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  await input.setInputFiles(file);
  await expect(page.getByTestId("composer-add-btn")).toBeHidden();

  let answer = () => {};
  const signedOut = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.unroute("**/api/documents/capability");
  await page.route("**/api/documents/capability", async (route) => {
    await signedOut;
    await route.fulfill({ json: { ...off, closed_because: "off", attachments: true } });
  });
  const question = page.waitForRequest("**/api/documents/capability");
  await input.setInputFiles({ ...file, name: "private-2.pdf" });
  await question;
  const other = await context.newPage();
  await other.goto("/en");
  await other.evaluate(() => localStorage.removeItem("ssra-authenticated-session-v1"));
  await expect(page.getByText("Your session ended in another browser tab.").first()).toBeAttached();
  answer();
  await expect(page.getByTestId("composer-add-btn")).toBeVisible();
  // The file of the next person goes through the same steps later, so the first one had its time.
  await input.setInputFiles({ ...file, name: "next-person.pdf" });
  const attached = page.locator("#composer-attachments");
  await expect(attached).toContainText("next-person.pdf");
  await expect(attached).not.toContainText("private-2.pdf");
});

test("the chat asks one question at a time, so that no older answer comes late", async ({ page }) => {
  let attachments = false;
  let hold = Promise.resolve();
  await page.route("**/api/documents/capability", async (route) => {
    const json = { available: false, closed_because: "off", attachments };
    await hold;
    await route.fulfill({ json });
  });
  // Counted in the page, because a second question may reach the route only after the first ended.
  await page.addInitScript(() => {
    const count = { now: 0, most: 0 };
    Object.assign(window, { questions: count });
    const realFetch = window.fetch;
    window.fetch = async (...args) => {
      if (!String(args[0]).endsWith("/api/documents/capability")) return realFetch(...args);
      count.now += 1;
      count.most = Math.max(count.most, count.now);
      try {
        return await realFetch(...args);
      } finally {
        count.now -= 1;
      }
    };
  });
  await page.goto("/en");
  const add = page.getByTestId("composer-add-btn");
  const input = page.locator("#composer-file-input");
  const file = { name: "notice.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  await input.setInputFiles(file);
  await expect(add).toBeHidden();

  let release = () => {};
  hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  const returnToPage = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
  const asked = page.waitForRequest("**/api/documents/capability");
  await returnToPage();
  await asked;
  attachments = true; // Staff switch it on after the server has answered "off".
  await returnToPage();
  const answered = page.waitForResponse("**/api/documents/capability");
  release();
  await answered;
  await expect(async () => {
    await returnToPage();
    await expect(add).toBeVisible({ timeout: 500 });
  }).toPass();
  await input.setInputFiles(file);
  await expect(page.locator("#composer-attachments")).toContainText("notice.pdf");
  const most = await page.evaluate(
    () => (window as unknown as { questions: { most: number } }).questions.most,
  );
  expect(most).toBe(1);
});

test("a question that gets no answer does not hold up the next one for ever", async ({ page }) => {
  await page.clock.install();
  const answers = [{ attachments: false }, null, { attachments: true }];
  await page.route("**/api/documents/capability", async (route) => {
    const answer = answers.shift();
    if (answer) await route.fulfill({ json: { available: false, closed_because: "off", ...answer } });
  });
  await page.goto("/en");
  const add = page.getByTestId("composer-add-btn");
  const file = { name: "notice.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") };
  await page.locator("#composer-file-input").setInputFiles(file);
  await expect(add).toBeHidden();

  const returnToPage = () => page.evaluate(() => window.dispatchEvent(new Event("focus")));
  const gaveUp = page.waitForEvent("requestfailed");
  await returnToPage();
  await page.clock.fastForward(15_000);
  expect((await gaveUp).url()).toContain("/api/documents/capability");
  await returnToPage();
  await expect(add).toBeVisible();
});
