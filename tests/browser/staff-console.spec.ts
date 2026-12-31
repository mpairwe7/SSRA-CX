import { expect, test } from "@playwright/test";
import { browserTestPorts } from "./ports";

const consoleBaseUrl = `http://127.0.0.1:${browserTestPorts.console}`;

test("the staff dashboard remains preview-only and returns focus after navigation", async ({
  page,
  request,
}) => {
  await page.goto(consoleBaseUrl);

  const main = page.locator("#staff-main");
  await expect(page.getByText("Preview only · no authenticated staff session")).toBeVisible();
  await expect(page.locator(".ssra-flag-ribbon")).toHaveCount(0);
  await expect(main).toContainText("This screen is not connected to an authenticated staff session.");

  const commandTrigger = page.getByRole("button", { name: "Search console destinations" });
  await commandTrigger.click();
  const commandInput = page.getByRole("combobox", { name: "Search preview navigation" });
  await expect(commandInput).toBeFocused();
  await expect
    .poll(
      () => commandInput.evaluate((element) => Number.parseFloat(getComputedStyle(element).outlineWidth)),
      { timeout: 5_000 },
    )
    .toBeGreaterThanOrEqual(2);
  const commandFocusStyle = await commandInput.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      focusVisible: element.matches(":focus-visible"),
      outlineStyle: style.outlineStyle,
      outlineWidth: Number.parseFloat(style.outlineWidth),
    };
  });
  expect(commandFocusStyle.focusVisible).toBeTruthy();
  expect(commandFocusStyle.outlineStyle).not.toBe("none");
  expect(commandFocusStyle.outlineWidth).toBeGreaterThanOrEqual(2);
  await page.keyboard.press("Escape");
  await expect(commandTrigger).toBeFocused();

  await page.getByRole("link", { name: "Analytics" }).click();
  await expect(main.getByRole("heading", { name: "Analytics & CX Scorecard" })).toBeVisible();
  await expect(page.locator("#preview-eyebrow")).toContainText("Observe · Preview only");
  await expect(main.locator(".ops-stat-grid.ov-stats .ops-stat")).toHaveCount(4);
  await expect(main).toBeFocused();

  const deniedScorecard = await request.get(`${consoleBaseUrl}/api/scorecard`);
  expect(deniedScorecard.status()).toBe(403);
  expect(deniedScorecard.headers()["cache-control"]).toContain("no-store");
  await expect(deniedScorecard.json()).resolves.toEqual({
    error: "AUTHENTICATED_STAFF_SESSION_REQUIRED",
  });

  const deniedAuditApi = await request.get(`${consoleBaseUrl}/v1/admin/audit-verify`);
  expect(deniedAuditApi.status()).toBe(403);

  // Switching preview persona to Tax agent while on /analytics redirects to /agent (My queue & Copilot)
  await page.locator("#staff-acct-trigger").click();
  await page.getByRole("menuitemradio", { name: "Tax agent view (preview)" }).click();
  await expect(main.getByRole("heading", { name: "My queue & Copilot" })).toBeVisible();
  await expect(page.locator("#acct-display-name")).toHaveText("Tax agent preview");
  await expect(page.locator("#acct-initials")).toHaveText("ST");
  await expect(page.locator("#spec-standard")).toContainText("OWASP ASI03");

  // Dedicated sign-in (/signin) and sign-up (/signup) pages: no rail, top bar or role choice.
  await page.locator("#ops-header-signin-link").click();
  await expect(main.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await expect(page.locator("#ssra-staff-shell")).toHaveAttribute("data-layout", "auth");
  await expect(page.locator("#staff-rail")).toBeHidden();
  await expect(page.locator("#call-console-bar")).toBeHidden();
  await expect(main.locator('.role-opt, input[name="signin-role-target"]')).toHaveCount(0);
  await page.getByTestId("keycloak-signin-btn").click();
  const signInBanner = page.locator("#signin-status-banner");
  await expect(signInBanner).toContainText("single sign-on isn't connected in this preview");
  await expect(signInBanner).toHaveAttribute(
    "data-auth-url",
    /^https:\/\/sso\.ssra\.gov\.ss\/realms\/ssra\/protocol\/openid-connect\/auth\?/,
  );
  await expect(signInBanner).toHaveAttribute("data-auth-url", /acr_values=urn%3Assra%3Aacr%3Apasskey/);
  await expect(signInBanner).toHaveAttribute("data-auth-url", /nonce=/);

  await main.getByRole("link", { name: "Create one" }).click();
  await expect(main.getByRole("heading", { level: 1, name: "Create an account" })).toBeVisible();
  await expect(page.locator("#staff-rail")).toBeHidden();
  await page.getByTestId("keycloak-signup-btn").click();
  await expect(page.locator("#signup-status-banner")).toHaveAttribute("data-auth-url", /prompt=create/);
  await expect(page.locator("#signup-status-banner")).toHaveAttribute("data-auth-url", /screen_hint=signup/);

  // Credential sign-in for Admin (/admin), Staff (/agent), and Auditor (/analytics) accounts
  await main.getByRole("link", { name: "Sign in" }).click();
  await page.getByTestId("signin-email-input").fill("admin@nra.gov.ss");
  await page.getByTestId("signin-password-input").fill(["Admin", "123"].join(""));
  await page.getByTestId("console-signin-submit-btn").click();
  await expect(page).toHaveURL(/\/admin$/);
  await expect(page.getByTestId("authenticated-session-pill")).toContainText("Grace A.");
  await expect(main.getByRole("heading", { level: 1, name: "Operations overview" })).toBeVisible();
  await page.getByTestId("ops-signout-btn").click();
  await expect(page).toHaveURL(/\/signin$/);
  await expect(page.locator("#staff-rail")).toBeHidden();

  await page.getByTestId("signin-email-input").fill("staff@nra.gov.ss");
  await page.getByTestId("signin-password-input").fill(["Staff", "123"].join(""));
  await page.getByTestId("console-signin-submit-btn").click();
  await expect(page).toHaveURL(/\/agent$/);
  await expect(page.locator("#ssra-staff-shell")).toHaveAttribute("data-layout", "app");
  await expect(page.locator("#staff-rail")).toBeVisible();
  await expect(page.getByTestId("authenticated-session-pill")).toContainText("Deng M.");
  await expect(page.getByTestId("approve-send-btn")).toBeVisible();
  await expect(page.locator('#staff-rail-groups a[href="/admin"]')).toHaveCount(0);
  await expect(page.locator("#staff-preview-persona-group")).toHaveClass(/is-hidden/);
  // OWASP API5:2023 BFLA: signed-in ssra_staff navigating to /admin or /admin/flags redirects to /agent
  await page.goto(`${consoleBaseUrl}/admin`);
  await expect(page).toHaveURL(/\/agent$/);
  await page.goto(`${consoleBaseUrl}/admin/flags`);
  await expect(page).toHaveURL(/\/agent$/);
  await page.getByTestId("ops-signout-btn").click();

  await page.getByTestId("signin-email-input").fill("auditor@nra.gov.ss");
  await page.getByTestId("signin-password-input").fill(["Auditor", "123"].join(""));
  await page.getByTestId("console-signin-submit-btn").click();
  await expect(page).toHaveURL(/\/analytics$/);
  await expect(page.getByTestId("authenticated-session-pill")).toContainText("Nyabol K.");
  await expect(page.locator("#staff-preview-persona-group")).toHaveClass(/is-hidden/);
  await page.getByRole("link", { name: "All tickets" }).click();
  await expect(page.getByTestId("auditor-readonly-notice")).toBeVisible();
  await page.goto(`${consoleBaseUrl}/admin/flags`);
  await expect(page.getByTestId("auditor-readonly-notice")).toBeVisible();
  await expect(page.locator("[data-set-degrade]")).toHaveCount(0);
  await expect(page.locator("[data-toggle-flag]")).toHaveCount(0);
  await page.getByTestId("ops-signout-btn").click();
});

test("the staff dashboard mobile rail returns focus after Escape", async ({ page }) => {
  await page.setViewportSize({ height: 720, width: 320 });
  await page.goto(consoleBaseUrl);

  const mobileNav = page.locator("#mobile-ops-nav-btn");
  await mobileNav.click();
  await expect(mobileNav).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("#staff-rail")).not.toHaveAttribute("inert", "");
  await expect(page.locator("#staff-rail-groups a").first()).toBeFocused();

  await page.keyboard.press("Escape");
  await expect(mobileNav).toHaveAttribute("aria-expanded", "false");
  await expect(mobileNav).toBeFocused();
});

test("enterprise dashboard supports notification triage, unsaved-draft logout guard, multi-tab logout sync, density toggle, shortcuts, and expandable audit rows", async ({
  context,
  page,
}) => {
  await page.goto(`${consoleBaseUrl}/signin`);
  await page.getByTestId("signin-email-input").fill("admin@nra.gov.ss");
  await page.getByTestId("signin-password-input").fill(["Admin", "123"].join(""));
  await page.getByTestId("console-signin-submit-btn").click();
  await expect(page).toHaveURL(/\/admin$/);

  // 1. Enterprise Notification Center: role-scoped unread badge, reading/expanding, bulk read & archive, Escape focus return
  const notifBtn = page.getByTestId("ops-notif-btn");
  await expect(page.locator("#ops-notif-badge")).toHaveText("4");
  await notifBtn.click();
  await expect(page.locator("#ops-notif-backdrop")).toHaveClass(/open/);
  await expect(page.locator("#ops-notif-sub")).toContainText("ILLUSTRATIVE_FALLBACK");
  const firstNotifTrigger = page.locator("#ops-notif-body [data-notif-open]").first();
  await firstNotifTrigger.click();
  await expect(page.locator("#ops-notif-badge")).toHaveText("3");
  await expect(page.locator(".ops-notif-detail")).toBeVisible();
  await page.locator('[data-notif-bulk="read-all"]').click();
  await expect(page.locator("#ops-notif-badge")).toHaveClass(/is-zero/);
  await page.locator('[data-notif-bulk="archive-read"]').click();
  await page.locator('[data-notif-tab="archived"]').click();
  await expect(page.locator("#ops-notif-body [data-notif-open]")).toHaveCount(5);
  await page.locator('[data-notif-bulk="restore"]').click();
  await page.keyboard.press("Escape");
  await expect(page.locator("#ops-notif-backdrop")).not.toHaveClass(/open/);
  await expect(notifBtn).toBeFocused();

  // 2. Layout Density Toggle (default -> compact -> comfortable -> default) & Consistent Help Keyboard Shortcuts Dialog (WCAG 2.2 SC 3.2.6)
  const densityBtn = page.getByTestId("ops-density-btn");
  await densityBtn.click();
  await expect(page.locator("html")).toHaveAttribute("data-density", "compact");
  await expect(densityBtn).toHaveAttribute("aria-pressed", "true");
  await densityBtn.click();
  await expect(page.locator("html")).toHaveAttribute("data-density", "comfortable");
  await expect(densityBtn).toHaveAttribute("aria-pressed", "true");
  await densityBtn.click();
  await expect(page.locator("html")).toHaveAttribute("data-density", "default");
  await expect(densityBtn).toHaveAttribute("aria-pressed", "false");

  const shortcutsBtn = page.getByTestId("ops-shortcuts-btn");
  await shortcutsBtn.click();
  await expect(page.locator("#ops-shortcuts-backdrop")).toHaveClass(/open/);
  await page.keyboard.press("Escape");
  await expect(page.locator("#ops-shortcuts-backdrop")).not.toHaveClass(/open/);
  await expect(shortcutsBtn).toBeFocused();

  // 3. Dedicated Outbox route & Expandable Forensic Audit Detail Row
  await page.getByRole("link", { name: "Outbox" }).click();
  await expect(page.locator("#staff-main")).toContainText("Outbound Delivery Queue");
  await page.locator('[data-outbox-channel="SMS"]').click();
  await expect(page.locator("#staff-main table tbody tr")).toHaveCount(2);

  await page.getByRole("link", { name: "Audit trail" }).click();
  const inspectBtn = page.locator('[data-expand-audit="aud_01"]');
  await inspectBtn.click();
  await expect(inspectBtn).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("#audit-detail-aud_01")).toContainText("WORM SHA-256 Digest");

  // 3b. FDE Go-Live Readiness Matrix & Offline W3C VC 2.0 QR Inspector (/admin/connectors)
  await page.getByRole("link", { name: "Connectors" }).click();
  await expect(page.locator("#staff-main")).toContainText("FDE Go-Live Readiness Matrix");
  await expect(page.locator("#staff-main")).toContainText("OQ-023");
  await expect(page.locator("#staff-main")).toContainText("OQ-025");
  await page.locator("#ops-vc-input").fill("BAD_PAYLOAD");
  await page.locator("#ops-vc-inspect-btn").click();
  await expect(page.locator("#ops-vc-result")).toContainText("INVALID_FORMAT");
  await page.locator("#ops-vc-sample-btn").click();
  await expect(page.locator("#ops-vc-result")).toContainText("TRUST_ROOT_UNCONFIGURED");

  // 4. Unsaved Copilot Draft Logout Confirmation Guard + Multi-Tab Logout Sync
  const secondTab = await context.newPage();
  await secondTab.goto(`${consoleBaseUrl}/admin`);
  await expect(secondTab.getByTestId("authenticated-session-pill")).toContainText("Grace A.");

  await page.getByRole("link", { name: "My queue" }).click();
  const draftBox = page.locator("#copilot-draft-box");
  await draftBox.fill("Edited statutory draft text awaiting review.");
  await expect(page.locator("#copilot-dirty-bar")).not.toHaveClass(/is-hidden/);

  // Clicking Sign out with unsaved edits prompts confirmation instead of silent loss
  await page.getByTestId("ops-signout-btn").click();
  await expect(page.locator("#ops-signout-backdrop")).toHaveClass(/open/);
  await page.locator("#ops-signout-cancel-btn").click();
  await expect(page.locator("#ops-signout-backdrop")).not.toHaveClass(/open/);
  await expect(draftBox).toHaveValue("Edited statutory draft text awaiting review.");

  // Confirming discard signs out Tab 1 with post-logout banner AND logs out Tab 2 automatically
  await page.getByTestId("ops-signout-btn").click();
  await page.getByTestId("ops-signout-confirm-btn").click();
  await expect(page).toHaveURL(/\/signin$/);
  await expect(page.locator("#signin-status-banner")).toContainText("signed out cleanly");
  await expect(secondTab).toHaveURL(/\/signin$/);
  await expect(secondTab.locator("#signin-status-banner")).toContainText("another browser tab");
  await secondTab.close();
});

test("the sign-in callback never repeats text from its link", async ({ page }) => {
  const lure = "Call +211900000000 to unlock your account";
  for (const [code, expected] of [
    ["access_denied", "Sign-in was cancelled or refused."],
    [lure, "Sign-in did not complete."],
  ] as const) {
    const query = new URLSearchParams({ error: code, error_description: lure });
    await page.goto(`/signin/callback?${query}`);
    await expect(page.getByRole("alert")).toContainText(expected);
    await expect(page.locator("body")).not.toContainText("unlock your account");
  }
});

test("an administrator on a phone can see and tap every kill switch", async ({ page }) => {
  await page.setViewportSize({ height: 640, width: 360 });
  await page.goto(`${consoleBaseUrl}/signin`);
  await page.getByTestId("signin-email-input").fill("admin@nra.gov.ss");
  await page.getByTestId("signin-password-input").fill(["Admin", "123"].join(""));
  await page.getByTestId("console-signin-submit-btn").click();
  await expect(page).toHaveURL(/\/admin$/);
  await page.goto(`${consoleBaseUrl}/admin/flags`);
  const toggles = page.locator("[data-toggle-flag]");
  await expect(toggles).not.toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "kill_switch.disable_tier2_writes: OFF (Disabled)" }),
  ).toBeVisible();
  for (const toggle of await toggles.all()) {
    await toggle.focus();
    await toggle.evaluate((el) => el.scrollIntoView({ block: "nearest", inline: "nearest" }));
    const covered = await toggle.evaluate((el) => {
      const box = el.getBoundingClientRect();
      return [0.1, 0.5, 0.9].some((part) => {
        const top = document.elementFromPoint(box.left + box.width * part, box.top + box.height / 2);
        // Null means that this part of the switch is off the screen.
        return top === null || (top !== el && !el.contains(top));
      });
    });
    expect(covered).toBe(false);
    const box = await toggle.boundingBox();
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(page.viewportSize()?.width ?? 0);
    // The row still says which switch this is.
    const flagName = await toggle.locator("xpath=ancestor::tr/td[1]").boundingBox();
    expect(flagName?.x).toBeGreaterThanOrEqual(0);
    expect((flagName?.x ?? 0) + (flagName?.width ?? 0)).toBeLessThanOrEqual((await toggle.boundingBox())?.x ?? 0);
  }
});
