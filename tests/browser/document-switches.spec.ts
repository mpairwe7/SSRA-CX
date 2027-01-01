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
