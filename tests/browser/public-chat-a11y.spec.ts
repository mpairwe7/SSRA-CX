import { readFile } from "node:fs/promises";
import { expect, test, type Locator, type Page, type Request, type Route } from "@playwright/test";

// Replies come from the synthetic runtime; these tests check interaction semantics only.
async function ask(page: Page, message: string): Promise<void> {
  const replies = page.locator("article.message-row-assistant:not([aria-busy])");
  const before = await replies.count();
  const composer = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  await composer.fill(message);
  await composer.press("Enter");
  await expect(replies).toHaveCount(before + 1, { timeout: 20_000 });
}

function relativeLuminance(rgb: readonly number[]): number {
  const [r = 0, g = 0, b = 0] = rgb.map((v) => {
    const c = v / 255;
    return c <= 0.040_45 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

test("replies are announced through a status region, not the transcript", async ({ page }) => {
  await page.goto("/en");
  const log = page.locator("#ssra-chat-messages");
  await expect(log).not.toHaveAttribute("aria-live", /.+/);
  await expect(log).not.toHaveAttribute("role", "log");
  await ask(page, "Synthetic public guidance question");
  await expect(page.locator("#chat-announcer")).toHaveText(/^Answer received\. Synthetic browser verification response\./);
  await ask(page, "synthetic-scenario:unavailable");
  await expect(page.locator("#chat-announcer")).toHaveText(/^Not answered\. SSRA Assist isn’t available right now/);
});

test("the composer status stays visible on a phone", async ({ page }) => {
  await page.setViewportSize({ height: 740, width: 360 });
  await page.goto("/en");
  await ask(page, "synthetic-scenario:unavailable");
  await expect(page.locator("#composer-hint")).toBeVisible();
  await expect(page.locator("#composer-hint")).toHaveText("Not answered. Your message is back in the box.");
});

test("Sign in and Register navigate to /signin and /signup and link back to the assistant", async ({ page }) => {
  await page.goto("/en");
  await expect(page.locator('[role="menu"], [role="menuitem"]')).toHaveCount(0);
  const footer = page.getByRole("group", { name: "Your e-Tax account" });
  await footer.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/signin$/);
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await expect(page.getByTestId("signin-email-input")).toBeVisible();
  await expect(page.getByTestId("signin-password-input")).toBeVisible();
  await expect(page.locator("#staff-rail")).toBeHidden();

  await page.goto("/en");
  await footer.getByRole("button", { name: "Register" }).click();
  await expect(page).toHaveURL(/\/signup$/);
  await expect(page.getByRole("heading", { level: 1, name: "Create an account" })).toBeVisible();
  await expect(page.locator("#staff-rail")).toBeHidden();
});

test("the dedicated sign-in page follows the shared dark theme", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("ssra-theme", "dark"));
  await page.goto("/signin");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.locator(".signin-card")).toHaveCSS("background-color", "rgb(30, 31, 32)");
  await expect(page.locator("#staff-rail")).toBeHidden();
});

test("settings tabs follow the APG keyboard model", async ({ page }) => {
  await page.goto("/en");
  await page.getByRole("button", { name: "Settings & Privacy" }).click();
  const general = page.getByRole("tab", { name: "General & Theme" });
  await expect(general).toBeFocused();
  await expect(page.locator("#ssra-app-shell")).toHaveAttribute("inert", "");

  await page.keyboard.press("ArrowDown");
  const voice = page.getByRole("tab", { name: "Voice & Speech" });
  await expect(voice).toBeFocused();
  await expect(voice).toHaveAttribute("aria-selected", "true");
  await expect(voice).toHaveAttribute("tabindex", "0");
  await expect(general).toHaveAttribute("tabindex", "-1");
  await expect(page.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", "settings-tab-voice");

  await page.keyboard.press("End");
  await expect(page.getByRole("tab", { name: "Privacy & Erasure" })).toBeFocused();
  await page.keyboard.press("Home");
  await expect(general).toBeFocused();

  await page.keyboard.press("Escape");
  await expect(page.locator("#ssra-app-shell")).not.toHaveAttribute("inert", "");
  await expect(page.locator("#open-settings-btn")).toBeFocused();
});

test("settings uses switches and a theme picker, keeps its size, and animates between tabs", async ({ page }) => {
  await page.goto("/en");
  const gear = page.getByRole("button", { name: "Settings & Privacy" });
  await gear.click();
  const dialog = page.getByRole("dialog", { name: "Settings" });
  const panel = page.getByRole("tabpanel");
  const modal = page.locator(".settings-modal");
  const indicator = page.locator("#settings-tab-indicator");
  // offsetHeight ignores the open animation's transform, so this compares layout size only.
  const modalHeight = () => modal.evaluate((el) => (el as HTMLElement).offsetHeight);
  const generalHeight = await modalHeight();

  // The selection pill sits on the selected tab and glides to the next one.
  const boxesMatch = async (tabName: string) => {
    const tab = await page.getByRole("tab", { name: tabName }).boundingBox();
    const pill = await indicator.boundingBox();
    return Math.abs((tab?.y ?? 0) - (pill?.y ?? -99)) < 1.5 && Math.abs((tab?.height ?? 0) - (pill?.height ?? -99)) < 1.5;
  };
  await expect.poll(() => boxesMatch("General & Theme")).toBe(true);
  await page.keyboard.press("ArrowDown");
  await expect(panel).toHaveAttribute("data-enter", "down");
  await expect.poll(() => boxesMatch("Voice & Speech")).toBe(true);
  await page.keyboard.press("ArrowUp");
  await expect(panel).toHaveAttribute("data-enter", "up");
  await page.keyboard.press("End");
  await expect(page.getByRole("switch", { name: "Save conversations on this device" })).toBeVisible();
  expect(await modalHeight()).toBe(generalHeight);
  await page.keyboard.press("Home");

  // Theme picker and low-data switch.
  const highContrast = dialog.getByRole("radio", { name: "High contrast" });
  await highContrast.click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "high-contrast");
  await expect(dialog.getByRole("radio", { name: "High contrast" })).toHaveAttribute("aria-checked", "true");
  await expect(dialog.getByRole("radio", { name: "High contrast" })).toBeFocused();
  await dialog.getByRole("radio", { name: "Light" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  const lowData = dialog.getByRole("switch", { name: "2G low-data mode" });
  await expect(lowData).toHaveAttribute("aria-checked", "false");
  await lowData.click();
  await expect(lowData).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("html")).toHaveAttribute("data-low-data", "true");

  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(gear).toBeFocused();
});

test("rename, delete, and clear use in-page dialogs with a safe default", async ({ page }) => {
  let nativeDialogs = 0;
  page.on("dialog", (dialog) => {
    nativeDialogs += 1;
    void dialog.dismiss();
  });
  await page.goto("/en");
  await ask(page, "Synthetic public guidance question");

  const row = page.locator(".rail-row").first();
  await row.hover();
  await row.getByRole("button", { name: /Rename conversation/ }).click();
  const dialog = page.getByRole("dialog", { name: "Rename conversation" });
  await expect(dialog).toBeVisible();
  const nameField = dialog.getByRole("textbox", { name: "Conversation name" });
  await expect(nameField).toBeFocused();
  await nameField.fill("Synthetic renamed conversation");
  await dialog.getByRole("button", { name: "Save name" }).click();
  await expect(page.locator(".rail-item").first()).toContainText("Synthetic renamed conversation");

  await row.hover();
  await row.getByRole("button", { name: /Delete conversation/ }).click();
  const confirm = page.getByRole("dialog", { name: "Delete this conversation?" });
  await expect(confirm.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator(".rail-row")).toHaveCount(1);

  await page.getByRole("button", { name: "Settings & Privacy" }).click();
  await page.getByRole("tab", { name: "Privacy & Erasure" }).click();
  await page.getByRole("button", { name: /Clear saved conversations on this device/ }).click();
  const clearAll = page.getByRole("dialog", { name: "Delete all saved conversations?" });
  await expect(clearAll).toBeVisible();
  await clearAll.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("button", { name: /Clear saved conversations on this device/ })).toBeFocused();
  await page.getByRole("button", { name: /Clear saved conversations on this device/ }).click();
  await clearAll.getByRole("button", { name: "Delete all" }).click();
  await expect(page.locator(".rail-row")).toHaveCount(0);

  expect(nativeDialogs).toBe(0);
});

test("the page advertises only shortcuts that work", async ({ page }) => {
  await page.goto("/en");
  await expect(page.locator("body")).not.toContainText(/Ctrl\+N|Ctrl\+,/);
  await ask(page, "Synthetic public guidance question");
  await page.getByRole("button", { name: /New Conversation/ }).click();
  await expect(page.locator("#landing-view")).toBeVisible();
  await expect(page.locator("#header-rail-btn")).toBeHidden();
  await page.keyboard.press("Control+b");
  await expect(page.locator("#ssra-app-shell")).toHaveAttribute("data-sidebar", "collapsed");
  await expect(page.locator("#header-rail-btn")).toBeVisible();
  await page.keyboard.press("Control+b");
  await expect(page.locator("#ssra-app-shell")).toHaveAttribute("data-sidebar", "open");
  await expect(page.locator("#header-rail-btn")).toBeHidden();
  await page.keyboard.press("Control+k");
  const searchInput = page.getByRole("combobox", { name: "Search saved conversations" });
  await expect(searchInput).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#chat-view")).toBeVisible();
});

test("the landing centres the composer between the headline and three suggestions", async ({ page }) => {
  await page.goto("/en");
  const main = page.locator("#main-content");
  await expect(main).toHaveAttribute("data-view", "landing");
  const chips = page.getByRole("group", { name: "Suggested tax questions" }).getByRole("button");
  await expect(chips).toHaveCount(3);
  await expect(chips.first()).toHaveText("How do I register for a TIN step by step?");
  const [headline, composer, prompts] = await Promise.all(
    ["#landing-headline", "#ssra-chat-form", "#landing-prompts"].map((selector) => page.locator(selector).boundingBox()),
  );
  expect((headline?.y ?? 0) + (headline?.height ?? 0)).toBeLessThanOrEqual(composer?.y ?? 0);
  expect((composer?.y ?? 0) + (composer?.height ?? 0)).toBeLessThanOrEqual(prompts?.y ?? 0);
  // Gemini-sized pill: about 660 x 64, with suggestion text starting where the placeholder text starts.
  expect(composer?.width ?? 0).toBeLessThanOrEqual(662);
  expect(composer?.height ?? 0).toBeGreaterThanOrEqual(62);
  expect(composer?.height ?? 0).toBeLessThanOrEqual(66);
  const textStarts = await page.evaluate(() =>
    ["#composer-placeholder-text", ".landing-chip-text"].map((selector) => {
      const range = document.createRange();
      range.selectNodeContents(document.querySelector(selector) as Element);
      return range.getClientRects()[0]?.left ?? 0;
    }),
  );
  expect(Math.abs(textStarts[0] - textStarts[1])).toBeLessThanOrEqual(2);
  // Keyboard order follows the visual order: add, input, dictate, voice mode, then the suggestions.
  await page.locator("#composer-add-btn").focus();
  for (const next of ["#ssra-chat-input", "#voice-dictate-btn", "#composer-voicemode-btn"]) {
    await page.keyboard.press("Tab");
    await expect(page.locator(next)).toBeFocused();
  }
  await page.keyboard.press("Tab");
  await expect(chips.first()).toBeFocused();
  await ask(page, "Synthetic public guidance question");
  await expect(main).toHaveAttribute("data-view", "chat");
  await expect(page.locator("#landing-prompts")).toBeHidden();
  // The docked composer keeps the slim height in the conversation view.
  const docked = await page.locator("#ssra-chat-form").boundingBox();
  expect(docked?.height ?? 0).toBeLessThanOrEqual(66);
});

test("Ctrl+Shift+O starts a new conversation and the rail fades only where content scrolls under", async ({ page }) => {
  await page.setViewportSize({ height: 640, width: 1280 });
  await page.goto("/en");
  await page.evaluate(() => {
    const now = Date.now();
    const conversations = Array.from({ length: 30 }, (_, i) => ({
      id: `thr_web_${String(i).padStart(32, "a")}`,
      isAuthenticated: false,
      title: `Synthetic saved conversation ${i}`,
      turns: [
        { content: `Synthetic question ${i}`, role: "user" },
        { content: "Synthetic answer.", meta: { citations: [], kind: "answer", tier: "T0" }, role: "assistant" },
      ],
      updatedAtMs: now - i * 60_000,
    }));
    localStorage.setItem("ssra-chat-store-v2", JSON.stringify({ conversations }));
  });
  await page.reload();
  const list = page.locator("#rail-conv-list");
  await expect(list).not.toHaveAttribute("data-fade-top");
  await expect(list).toHaveAttribute("data-fade-bottom", "");
  await list.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
  });
  await expect(list).toHaveAttribute("data-fade-top", "");
  await expect(list).not.toHaveAttribute("data-fade-bottom");

  const main = page.locator("#main-content");
  const newChat = page.getByRole("button", { name: "New Conversation" });
  await expect(newChat).toHaveAttribute("aria-keyshortcuts", "Control+Shift+O");
  await page.locator("#rail-conv-list .rail-item").first().click();
  await expect(main).toHaveAttribute("data-view", "chat");
  await expect(newChat).not.toHaveClass(/is-current/);
  await page.keyboard.press("Control+Shift+O");
  await expect(main).toHaveAttribute("data-view", "landing");
  await expect(newChat).toHaveClass(/is-current/);
});

test("the header is lean and hovers stay neutral", async ({ page }) => {
  await page.goto("/en");
  await expect(page.locator("#theme-toggle-btn")).toHaveCount(0);
  await expect(page.locator(".ssra-flag-ribbon")).toHaveCount(0);
  const kebab = page.locator("#header-kebab-btn");
  await kebab.hover();
  await expect.poll(() => kebab.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe("rgba(15, 23, 42, 0.08)");

  // New Conversation is the current page on the landing; hovering it still lifts the pill (Gemini pattern).
  const newChat = page.getByRole("button", { name: "New Conversation" });
  await expect(newChat).toHaveClass(/is-current/);
  const resting = await newChat.evaluate((el) => getComputedStyle(el).backgroundColor);
  await newChat.hover();
  await expect.poll(() => newChat.evaluate((el) => getComputedStyle(el).backgroundColor)).not.toBe(resting);
  await expect.poll(() => newChat.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe("rgba(255, 255, 255, 0.12)");
});

test("the composer placeholder rotates only while idle", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.clock.install();
  await page.goto("/en");
  const input = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  const phrase = page.locator("#composer-placeholder-text");
  await expect(input).toHaveAttribute("placeholder", "Ask anything you need about taxes");
  await expect(phrase).toHaveText("Ask anything you need about taxes");
  await page.clock.runFor(5_500);
  await expect(phrase).toHaveText("Drag and drop a screenshot for guidance");
  await input.focus();
  await page.clock.runFor(11_000);
  await expect(phrase).toHaveText("Drag and drop a screenshot for guidance");
  await input.fill("Synthetic draft");
  await expect(phrase).toBeHidden();
});

test("the composer grows with wrapped text up to five lines", async ({ page }) => {
  await page.goto("/en");
  const input = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  const form = page.locator("#ssra-chat-form");
  const emptyHeight = (await form.boundingBox())?.height ?? 0;
  const fits = () => input.evaluate((el) => el.scrollHeight <= el.clientHeight + 1);

  // One long line with no Enter presses still grows the box, so no wrapped line is hidden.
  await input.fill("How do I register for a TIN, file my first PAYE return and pay withholding tax on a contract invoice?");
  await expect(input).toHaveAttribute("rows", "2");
  expect(await fits()).toBeTruthy();
  expect((await form.boundingBox())?.height ?? 0).toBeGreaterThan(emptyHeight);

  // Narrowing the window re-wraps the draft and grows the box again.
  await page.setViewportSize({ height: 800, width: 390 });
  await expect.poll(() => input.getAttribute("rows")).not.toBe("2");
  expect(await fits()).toBeTruthy();

  // Past five lines the box stops growing and the draft scrolls inside it.
  await input.fill("PAYE and withholding tax question. ".repeat(20));
  await expect(input).toHaveAttribute("rows", "5");
  await input.fill("");
  await expect(input).toHaveAttribute("rows", "1");
  await page.setViewportSize({ height: 720, width: 1280 });
  await expect.poll(async () => (await form.boundingBox())?.height ?? 0).toBeLessThanOrEqual(emptyHeight + 1);
});

test("reduced motion keeps a static one-line composer placeholder on phones", async ({ page }) => {
  await page.clock.install();
  await page.setViewportSize({ height: 740, width: 360 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/en");
  const form = page.locator("#ssra-chat-form");
  const input = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  const phrase = page.locator("#composer-placeholder-text");
  await expect(form).not.toHaveClass(/has-rotating-placeholder/);
  await expect(form).toHaveClass(/has-placeholder-overlay/);
  await expect(input).toHaveAttribute("placeholder", "Ask anything you need about taxes");
  await expect(phrase).toBeVisible();
  await page.clock.runFor(11_000);
  await expect(phrase).toHaveText("Ask anything you need about taxes");
  // One line with an ellipsis: the textarea's own placeholder would wrap and be clipped at this width.
  const fit = await phrase.evaluate((el) => {
    const style = getComputedStyle(el);
    return { lineHeight: Number.parseFloat(style.lineHeight), height: el.getBoundingClientRect().height, textOverflow: style.textOverflow };
  });
  expect(fit.height).toBeLessThanOrEqual(fit.lineHeight + 1);
  expect(fit.textOverflow).toBe("ellipsis");
  expect(await input.evaluate((el) => getComputedStyle(el, "::placeholder").color)).toBe("rgba(0, 0, 0, 0)");
  await input.fill("Synthetic draft");
  await expect(phrase).toBeHidden();
});

test("the offline status meets 4.5:1 contrast in the light theme", async ({ browser }) => {
  const context = await browser.newContext({ colorScheme: "light" });
  const page = await context.newPage();
  try {
    await page.goto("/en");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    await context.setOffline(true);
    const badge = page.locator("#net-status-badge");
    await expect(badge).toHaveAttribute("data-connection", "offline");
    const colors = await badge.evaluate((el) => {
      const parse = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
      const hex = getComputedStyle(document.documentElement).getPropertyValue("--bg-0").trim();
      const page = [1, 3, 5].map((i) => Number.parseInt(hex.slice(i, i + 2), 16));
      return { bg: parse(getComputedStyle(el).backgroundColor), fg: parse(getComputedStyle(el).color), page };
    });
    const alpha = colors.bg[3] ?? 1;
    const effectiveBg = [0, 1, 2].map((i) => (colors.bg[i] ?? 0) * alpha + (colors.page[i] ?? 255) * (1 - alpha));
    const [light, dark] = [relativeLuminance(colors.fg), relativeLuminance(effectiveBg)].sort((a, b) => b - a);
    expect(((light ?? 0) + 0.05) / ((dark ?? 0) + 0.05)).toBeGreaterThanOrEqual(4.5);
    await expect(page.locator("#chat-announcer")).toContainText("Offline");
    await context.setOffline(false);
    await expect(badge).toBeHidden();
    await expect(page.locator("#chat-announcer")).toHaveText("Online");
  } finally {
    await context.setOffline(false);
    await context.close();
  }
});

test("Listen speaks in the interface language", async ({ page }) => {
  await page.addInitScript(() => {
    const spoken: string[] = [];
    Object.defineProperty(window, "__spokenLangs", { value: spoken });
    window.speechSynthesis.speak = (utterance: SpeechSynthesisUtterance) => {
      spoken.push(utterance.lang);
    };
  });
  await page.goto("/ar");
  await ask(page, "Synthetic public guidance question");
  await page.locator("article.message-row-assistant").last().getByRole("button", { name: /Listen/ }).click();
  expect(await page.evaluate(() => (window as unknown as { __spokenLangs: string[] }).__spokenLangs)).toEqual(["ar"]);
});

test("the theme follows the system until the user chooses one", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.goto("/en");
  const html = page.locator("html");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.reload();
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(html).toHaveAttribute("data-theme", "dark");

  await page.locator("#header-kebab-btn").click();
  await page.locator("#header-menu-theme-btn").click();
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.emulateMedia({ colorScheme: "dark" });
  await page.reload();
  await expect(html).toHaveAttribute("data-theme", "light");
});

test("one theme choice applies to the chat and the staff console", async ({ page }) => {
  await page.goto("/en");
  await page.getByRole("button", { name: "Settings & Privacy" }).click();
  await page.getByRole("dialog", { name: "Settings" }).getByRole("radio", { name: "Dark" }).click();
  const html = page.locator("html");
  await expect(html).toHaveAttribute("data-theme", "dark");
  // Dark: Gemini's #1F1F1F sidebar beside a #0A0A0A canvas carrying the light theme's top glow in indigo.
  await expect(page.locator(".rail-wrap")).toHaveCSS("background-color", "rgb(31, 31, 31)");
  await expect(page.locator(".app-main-col")).toHaveCSS("background-color", "rgb(10, 10, 10)");
  await expect(page.locator(".ssra-main-gradient")).toHaveCSS(
    "background-image",
    /^radial-gradient\(125% 125% at 50% -50%, rgba\(99, 102, 241, 0\.2\d*\) 40%/,
  );

  await page.goto("/admin");
  await expect(html).toHaveAttribute("data-theme", "dark");
  await expect(page.locator("#staff-rail")).toHaveCSS("background-color", "rgb(31, 31, 31)");

  // "System" in the console's Appearance menu hands control back to the device on every page.
  await page.emulateMedia({ colorScheme: "light" });
  await page.locator("#staff-acct-trigger").click();
  await page.getByRole("menuitemradio", { name: "System" }).click();
  await expect(html).toHaveAttribute("data-theme", "light");
  await page.goto("/en");
  await expect(html).toHaveAttribute("data-theme", "light");
});

test("the theme is applied before the page body renders", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await page.addInitScript(() => {
    new MutationObserver((_records, observer) => {
      if (!document.body) return;
      (window as unknown as { themeAtBody?: string | null }).themeAtBody = document.documentElement.getAttribute("data-theme");
      observer.disconnect();
    }).observe(document, { childList: true, subtree: true });
  });
  for (const path of ["/en", "/admin"]) {
    await page.goto(path);
    expect(await page.evaluate(() => (window as unknown as { themeAtBody?: string | null }).themeAtBody)).toBe("dark");
  }
});

test("continuous voice conversation auto-advances across turns and filters speaker echo", async ({ page }) => {
  await page.addInitScript(() => {
    const startCalls: string[] = [];
    let currentRec: {
      lang: string;
      onresult: ((ev: unknown) => void) | null;
      onend: (() => void) | null;
      stop: () => void;
    } | null = null;

    class MockSpeechRecognition {
      lang = "en-US";
      continuous = false;
      interimResults = false;
      onresult: ((ev: unknown) => void) | null = null;
      onerror: (() => void) | null = null;
      onend: (() => void) | null = null;
      start() {
        startCalls.push(this.lang);
        currentRec = this;
      }
      stop() {
        if (currentRec === this) currentRec = null;
      }
    }

    Object.defineProperty(window, "SpeechRecognition", {
      value: MockSpeechRecognition,
      configurable: true,
    });
    Object.defineProperty(window, "__voiceTest", {
      value: {
        getStartCalls: () => startCalls.slice(),
        emitTranscript: (text: string) => {
          const rec = currentRec;
          rec?.onresult?.({ results: [[{ transcript: text }]] });
          rec?.onend?.();
          if (currentRec === rec) currentRec = null;
        },
        emitInterimTranscript: (text: string) => {
          const rec = currentRec;
          const item = Object.assign([{ transcript: text }], { isFinal: false });
          rec?.onresult?.({ results: [item] });
        },
      },
    });
    window.speechSynthesis.speak = (utterance: SpeechSynthesisUtterance) => {
      utterance.onstart?.(new Event("start") as SpeechSynthesisEvent);
      window.setTimeout(() => {
        utterance.onend?.(new Event("end") as SpeechSynthesisEvent);
      }, 20);
    };
  });

  await page.goto("/en");
  await page.locator("#open-call-btn").click();
  await expect(page.locator("#call-lang-chip-text")).toHaveText("English · auto");
  await page.locator("#call-lang-chip").click();
  await page.locator('.call-lang-option[data-call-lang="en"]').click();
  await expect(page.locator("#call-lang-chip-text")).toHaveText("English · chosen");

  const listenBtn = page.locator("#call-listen-btn");
  await listenBtn.click();
  await expect(listenBtn).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("#call-orb")).toHaveAttribute("data-mode", "listening");
  await expect(page.locator("#composer-recording-bar")).toBeVisible();

  // Turn 1: spoken question is sent automatically, spoken back, and recognition re-arms after cooldown.
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitTranscript: (t: string) => void } }).__voiceTest.emitTranscript(
      "Where can I find general e-Tax filing guidance?",
    );
  });
  await expect(page.locator("article.message-row-assistant:not([aria-busy])")).toHaveCount(1);
  await expect(page.locator("#call-thread .call-turn--caller")).toHaveCount(1);
  await expect(page.locator("#call-thread .call-turn--agent")).toHaveCount(1);
  await expect
    .poll(
      () =>
        page.evaluate(
          () => (window as unknown as { __voiceTest: { getStartCalls: () => string[] } }).__voiceTest.getStartCalls().length,
        ),
      { timeout: 5_000 },
    )
    .toBeGreaterThanOrEqual(2);

  // Speaker echo matching the assistant's reply is ignored and does not create a second turn.
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitTranscript: (t: string) => void } }).__voiceTest.emitTranscript(
      "Synthetic browser verification response",
    );
  });
  await expect(page.locator("#call-voice-status")).toContainText("Ignored speaker echo");
  await expect(page.locator("article.message-row-assistant:not([aria-busy])")).toHaveCount(1);

  await expect
    .poll(
      () =>
        page.evaluate(
          () => (window as unknown as { __voiceTest: { getStartCalls: () => string[] } }).__voiceTest.getStartCalls().length,
        ),
      { timeout: 5_000 },
    )
    .toBeGreaterThanOrEqual(3);

  // Turn 2: a genuine follow-up question succeeds without re-clicking the microphone button.
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitTranscript: (t: string) => void } }).__voiceTest.emitTranscript(
      "What is the PAYE filing deadline each month?",
    );
  });
  await expect(page.locator("article.message-row-assistant:not([aria-busy])")).toHaveCount(2);

  // In-Call Receptionist Controls Strip (CallScreen.tsx lines 393-498): Repeat last, Slower pace, and Type a question.
  await expect(page.locator("#call-repeat-btn")).toBeVisible();
  const paceBtn = page.locator("#call-pace-btn");
  await paceBtn.click();
  await expect(paceBtn).toHaveAttribute("aria-pressed", "true");
  await expect(paceBtn).toHaveText("Normal pace");
  // Wait for recognition to re-arm after Turn 2's 450ms post-TTS cooldown, then test spoken pace control
  await expect
    .poll(
      () =>
        page.evaluate(
          () => (window as unknown as { __voiceTest: { getStartCalls: () => string[] } }).__voiceTest.getStartCalls().length,
        ),
      { timeout: 5_000 },
    )
    .toBeGreaterThanOrEqual(4);
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitTranscript: (t: string) => void } }).__voiceTest.emitTranscript(
      "Speak at normal speed",
    );
  });
  await expect(paceBtn).toHaveAttribute("aria-pressed", "false");
  await expect(paceBtn).toHaveText("Slower pace");

  const typeToggleBtn = page.locator("#call-type-toggle-btn");
  await typeToggleBtn.click();
  await expect(page.locator("#call-text-form")).toBeVisible();
  await page.locator("#call-text-input").press("Escape");
  await expect(page.locator("#call-text-form")).toBeHidden();
  await expect(page.locator("#call-modal-backdrop")).toHaveClass(/open/);

  // How to contact SSRA -> End call and show how to contact SSRA (call dock button).
  const officerBtn = page.locator("#call-officer-btn");
  await expect(officerBtn).toHaveAttribute("aria-label", "How to contact SSRA");
  await officerBtn.click();
  await expect(page.locator("#call-status-pill")).toHaveAttribute("data-status", "transferring");
  await expect(officerBtn).toHaveAttribute("aria-label", "End call and show how to contact SSRA");
  await officerBtn.click();
  await expect(page.locator("#call-status-pill")).toHaveAttribute("data-status", "ended");
  await expect(officerBtn).toHaveAttribute("aria-label", "How to contact SSRA");
  await expect(page.locator("#call-listen-btn")).toHaveAttribute("aria-pressed", "false");

  await page.locator("#call-hangup-btn").click();
  await expect(page.locator("#call-status-pill")).toHaveAttribute("data-status", "ended");
  await expect(page.locator("article.message-row-assistant:not([aria-busy])")).toHaveCount(3);
  await expect(page.locator("article.message-row-user .msg-spoken-tag").first()).toContainText("Spoken");
  await page.locator("#close-call-btn").click();
  await expect(page.locator("#open-call-btn")).toHaveAttribute("title", "Call receptionist");

  // Header 3-dot Kebab menu (#header-kebab-btn -> #header-options-menu) opens and Escape closes & returns focus.
  const kebabBtn = page.locator("#header-kebab-btn");
  await kebabBtn.click();
  await expect(kebabBtn).toHaveAttribute("aria-expanded", "true");
  await expect(page.locator("#header-options-menu")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(kebabBtn).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator("#header-options-menu")).toBeHidden();
  await expect(kebabBtn).toBeFocused();

  // The header is part of the main canvas (no separate bar); the sidebar keeps its institutional blue with white text.
  const headerStyles = await page.locator(".chat-header").evaluate((el) => {
    const s = getComputedStyle(el);
    return { bg: s.backgroundColor, color: s.color };
  });
  expect(headerStyles).toEqual({ bg: "rgba(0, 0, 0, 0)", color: "rgb(11, 25, 44)" });
  const railStyles = await page.locator(".rail-wrap").evaluate((el) => {
    const s = getComputedStyle(el);
    return { bg: s.backgroundColor, color: s.color };
  });
  expect(railStyles).toEqual({ bg: "rgb(30, 64, 175)", color: "rgb(255, 255, 255)" });
  const mainBg = await page.locator(".app-content").evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(mainBg).toBe("rgba(0, 0, 0, 0)");
  const canvas = await page.locator(".ssra-main-gradient").evaluate((el) => getComputedStyle(el).backgroundImage);
  expect(canvas).toContain("radial-gradient");

  const langselBtn = page.locator("#langsel-btn");
  await expect(langselBtn).toHaveAttribute("aria-expanded", "false");
  await langselBtn.click();
  await expect(langselBtn).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("dialog", { name: "Response language" })).toBeVisible();
  await expect(page.getByRole("radio", { name: /^English/ })).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("ArrowUp");
  await expect(page.getByRole("radio", { name: /Auto-detect/ })).toBeFocused();
  await page.getByRole("radio", { name: /Auto-detect/ }).click();
  await expect(langselBtn).toHaveAttribute("aria-expanded", "false");
  await expect(langselBtn).toBeFocused();
  await expect(page.locator("#lang-auto-badge")).toBeVisible();

  // Main chat composer voice mode button couples with auto-narrate, replaces #ssra-chat-form with VoiceModeDock (page.tsx {voiceDock ?? <ChatInput />}), never opens Call Receptionist, and Escape exits.
  const voiceModeBtn = page.locator("#composer-voicemode-btn");
  await voiceModeBtn.click();
  await expect(page.locator("#voice-mode-dock")).toBeVisible();
  await expect(page.locator("#ssra-chat-form")).toBeHidden();
  await expect(page.locator("#call-modal-backdrop")).not.toHaveClass(/open/);
  await expect(page.locator("#voice-mode-dock")).toHaveAttribute("data-phase", "listening");
  await expect(page.locator("#voice-mode-dock")).toHaveAttribute("data-floor", "listening");
  await expect(page.locator("#voice-dock-primary")).toHaveAttribute("data-action", "send");
  await page.keyboard.press("Escape");
  await expect(page.locator("#voice-mode-dock")).toBeHidden();
  await expect(page.locator("#ssra-chat-form")).toBeVisible();
  await expect(voiceModeBtn).toHaveAttribute("aria-pressed", "false");

  // Single primary circle slot transition: empty composer shows Auto Voice (#composer-voicemode-btn); typing transitions to Send (#ssra-chat-submit).
  const dictateBtn = page.locator('.composer-tools-right [data-testid="composer-mic"]');
  await expect(dictateBtn).toBeVisible();
  await expect(dictateBtn).toHaveAttribute("data-tip", "Dictate");
  await expect(voiceModeBtn).toBeVisible();
  await expect(page.locator("#ssra-chat-submit")).toBeHidden();
  const composerBox = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  await composerBox.fill("Calculate PAYE on");
  await expect(voiceModeBtn).toBeHidden();
  await expect(page.locator("#ssra-chat-submit")).toBeVisible();
  await composerBox.fill("");
  await expect(voiceModeBtn).toBeVisible();
  await expect(page.locator("#ssra-chat-submit")).toBeHidden();
  await voiceModeBtn.click(); // enters voice mode (autoNarrate=true)
  await page.locator("#voice-dock-end").click(); // exits voice mode & sets autoNarrate=false
  await composerBox.fill("Calculate PAYE on");
  await dictateBtn.click();
  await expect(dictateBtn).toHaveClass(/btn-recording/);
  await expect(page.locator("#composer-rec-confirm")).toHaveAttribute("aria-label", "Stop and insert voice text");
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitTranscript: (t: string) => void } }).__voiceTest.emitTranscript(
      "250,000 SSP",
    );
  });
  await expect(composerBox).toHaveValue("Calculate PAYE on 250,000 SSP");
  await expect(page.locator("#composer-hint")).toContainText("Voice text added. Check it before you send.");
  await expect(page.locator("#ssra-chat-submit")).toBeVisible();
  await composerBox.fill("");

  // Interim speech preview & manual Confirm checkmark (#composer-rec-confirm) insertion
  await dictateBtn.click();
  await expect(page.locator("#composer-recording-bar")).toBeVisible();
  await page.evaluate(() => {
    (window as unknown as { __voiceTest: { emitInterimTranscript: (t: string) => void } }).__voiceTest.emitInterimTranscript(
      "What is the WHT rate on technical fees?",
    );
  });
  await expect(page.locator("#composer-rec-text")).toContainText("What is the WHT rate on technical fees?");
  await page.locator("#composer-rec-confirm").click();
  await expect(composerBox).toHaveValue("What is the WHT rate on technical fees?");
  await expect(page.locator("#composer-recording-bar")).toBeHidden();
  await expect(page.locator("#ssra-chat-submit")).toBeVisible();
  await composerBox.fill("");

  // Composer '+' attachment menu -> file attachment -> DocumentInspectionModal (OQ-017 truthful state) -> suggested prompt -> remove.
  await page.locator("#composer-add-btn").click();
  await expect(page.locator("#addmenu-modal-backdrop")).toHaveClass(/open/);
  await page.keyboard.press("Escape");
  await page.locator("#composer-file-input").setInputFiles({
    name: "etax_portal_screenshot.png",
    mimeType: "image/png",
    buffer: Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
  });
  const chip = page.locator('[data-testid="attachment-chip"]');
  await expect(chip).toBeVisible();
  await expect(chip.locator(".attachment-meta")).toHaveText("8 B");

  await chip.locator("[data-inspect-att]").click();
  await expect(page.locator("#doc-inspect-modal-backdrop")).toHaveClass(/open/);
  await expect(page.locator("#doc-modal-title")).toHaveText("etax_portal_screenshot.png");
  await expect(page.locator("#doc-modal-oq017-note")).toContainText("OQ-017");
  await expect(page.locator("#doc-modal-copilot-steps li")).toHaveCount(2);
  await page.locator("#doc-modal-report-btn").click();
  await expect(page.locator("#composer-hint")).toContainText("Inspection receipt downloaded");
  await page.locator("#doc-modal-prompts [data-doc-prompt]").first().click();
  await expect(page.locator("#doc-inspect-modal-backdrop")).not.toHaveClass(/open/);
  await expect(page.locator("article.message-row-assistant:not([aria-busy])")).toHaveCount(4);

  // Conversation report export from the 3-dot menu (pdf_export.py parity)
  await page.locator("#header-kebab-btn").click();
  await page.locator("#export-conv-report-btn").click();
  await expect(page.locator("#composer-hint")).toContainText("Conversation report downloaded.");

  await chip.locator("[data-remove-att]").click();
  await expect(chip).toHaveCount(0);
});

test("sovereign MediaRecorder dictation posts audio to /api/voice/asr without browser SpeechRecognition", async ({
  page,
}) => {
  let asrPayload: Record<string, unknown> | null = null;
  await page.route("**/api/voice/status", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        speech_engines: {
          stt: { available: true, local: true },
          tts: { available: true, local: true },
        },
      }),
    }),
  );
  await page.route("**/api/voice/asr", async (route) => {
    asrPayload = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        status: "ok",
        text: "When is monthly PAYE due?",
        silence_detected: false,
        backend: "local_faster_whisper_cpu_int8",
        engine: { tier: "local", fallback_used: false },
      }),
    });
  });

  await page.addInitScript(() => {
    let browserSrUsed = false;
    class TrapSpeechRecognition {
      start() {
        browserSrUsed = true;
      }
      stop() {}
    }
    class MockMediaRecorder {
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((ev: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      onerror: (() => void) | null = null;
      static isTypeSupported() {
        return true;
      }
      start() {
        this.state = "recording";
      }
      stop() {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob([new Uint8Array([82, 73, 70, 70, 1, 2, 3, 4])], { type: "audio/webm" }) });
        this.onstop?.();
      }
    }
    Object.defineProperty(window, "SpeechRecognition", {
      value: TrapSpeechRecognition,
      configurable: true,
    });
    Object.defineProperty(window, "MediaRecorder", {
      value: MockMediaRecorder,
      configurable: true,
    });
    Object.defineProperty(navigator, "mediaDevices", {
      value: {
        getUserMedia: async () => ({
          getTracks: () => [{ stop: () => {} }],
        }),
      },
      configurable: true,
    });
    Object.defineProperty(window, "__sovereignVoiceCheck", {
      value: { wasBrowserSrUsed: () => browserSrUsed },
    });
  });

  await page.goto("/en");
  const dictateBtn = page.locator("#voice-dictate-btn");
  await dictateBtn.click();
  await expect(page.locator("#composer-recording-bar")).toBeVisible();
  await page.locator("#composer-rec-confirm").click();

  const composerBox = page.getByRole("textbox", { name: "Ask SSRA Assist" });
  await expect(composerBox).toHaveValue("When is monthly PAYE due?");
  expect(asrPayload).not.toBeNull();
  expect(asrPayload?.locale).toBe("en");
  expect(typeof asrPayload?.audio_base64).toBe("string");

  // Over the limit, the page asks the person to wait and keeps the recording off the browser's service.
  await page.route("**/api/voice/asr", (route) =>
    route.fulfill({ status: 429, headers: { "Retry-After": "7" }, json: { error: "BFF_RATE_LIMITED" } }),
  );
  await dictateBtn.click();
  await expect(page.locator("#composer-recording-bar")).toBeVisible();
  await page.locator("#composer-rec-confirm").click();
  await expect(page.locator("#composer-hint")).toHaveText(
    "Too many questions were sent in a short time, so this one wasn’t answered. Wait 7 seconds, then try again.",
  );
  expect(
    await page.evaluate(
      () => (window as unknown as { __sovereignVoiceCheck: { wasBrowserSrUsed: () => boolean } }).__sovereignVoiceCheck.wasBrowserSrUsed(),
    ),
  ).toBe(false);
});


// Document reading. Both API routes are answered here, so the values are synthetic.
const PDF_FILE = {
  buffer: Buffer.from("%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj"),
  mimeType: "application/pdf",
  name: "bank_receipt.pdf",
};
const DOCUMENT_TYPES = ["application/pdf", "image/jpeg", "image/png", "image/webp", "image/tiff"];
const OPEN_READER = {
  available: true,
  closed_because: null,
  languages: ["ar", "en", "pga"],
  malware_scan: "not_performed",
  max_bytes: 10 * 1024 * 1024,
  max_pages: 5,
  media_types: DOCUMENT_TYPES,
};
const HOSTILE_VALUE = `<img src=x onerror="document.title='run'">`;
const READING = {
  advice: ["faint_or_dark", "small_print", "more_pages_than_read", "more_values_than_shown"],
  document_sha256: "ab".repeat(32),
  fields: [
    { doubts: [], name: "amount", page: 1, status: "use_with_warning", suggestion: null, value: "SSP 1,500" },
    {
      doubts: ["lookalike_letters", "second_reading_differs"],
      name: "date",
      page: 2,
      status: "review_required",
      suggestion: "12/10/2025",
      value: "12/1O/2025",
    },
    { doubts: ["identity_value"], name: "tin", page: 2, status: "review_required", suggestion: null, value: HOSTILE_VALUE },
    { doubts: ["numbers_of_page_unreliable", "part_of_longer_number"], name: "rate", page: 3, status: "review_required", suggestion: null, value: "18%" },
    // Words of a later version of the service.
    { doubts: ["a_new_doubt"], name: "a_new_name", page: 3, status: "use_with_warning", suggestion: null, value: "77" },
    { doubts: [], name: "document_reference", page: 2, status: "auto_use", suggestion: null, value: "AB\u202E12\u2069 https://example.invalid" },
    { doubts: ["identity_value"], name: "account_number", page: 2, status: "review_required", suggestion: null, value: "0099887766" },
  ],
  kept: false,
  legibility: "partly_legible",
  malware_scan: "not_performed",
  page_count: 7,
  pages_read: 5,
  reader_version: "1.0.0",
  reading_id: `rdg_${"0".repeat(32)}`,
};

/** Answers the two routes and returns the documents that the page has sent. */
async function stubDocuments(
  page: Page,
  { capability = OPEN_READER, reply }: { capability?: object; reply?: (route: Route) => Promise<void> } = {},
): Promise<Request[]> {
  const sent: Request[] = [];
  await page.route("**/api/documents/capability", (route) => route.fulfill({ json: capability }));
  await page.route("**/api/documents/check?**", async (route) => {
    sent.push(route.request());
    await (reply?.(route) ?? route.fulfill({ json: READING }));
  });
  return sent;
}

async function openDocument(page: Page, file = PDF_FILE): Promise<Locator> {
  const answered = page.waitForResponse("**/api/documents/capability");
  await page.locator("#composer-file-input").setInputFiles(file);
  await answered;
  await page.locator("[data-inspect-att]").last().click();
  const dialog = page.locator("#doc-inspect-modal-backdrop");
  await expect(dialog).toHaveClass(/open/);
  return dialog;
}

async function receiptOf(page: Page): Promise<string> {
  const download = page.waitForEvent("download");
  await page.locator("#doc-modal-report-btn").click();
  return readFile(await (await download).path(), "utf8");
}

test("a closed document service shows no button and the receipt says that reading is off", async ({ page }) => {
  const sent = await stubDocuments(page, { capability: { available: false, closed_because: "not_approved" } });
  await page.goto("/en");
  const dialog = await openDocument(page);
  await expect(dialog.getByRole("button", { name: "Read this document" })).toHaveCount(0);
  await expect(dialog.locator("#doc-read-section")).toBeHidden();
  await expect(dialog.locator("#doc-modal-oq017-note")).toContainText("are unavailable until SSRA approves OQ-017");
  expect(await receiptOf(page)).toContain("are disabled until SSRA approves OQ-017 providers.");
  expect(sent).toHaveLength(0);
});

test("a document is sent only after the press, and what was read is shown as plain text", async ({ page }) => {
  let finish = () => {};
  const isFinished = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const sent = await stubDocuments(page, {
    reply: async (route) => {
      await isFinished;
      await route.fulfill({ json: READING });
    },
  });
  await page.goto("/en");
  const dialog = await openDocument(page);
  const section = dialog.locator("#doc-read-section");
  await expect(section).toContainText("this file is sent to the SSRA Assist service");
  await expect(section).toContainText("The service does NOT check it for malware.");
  await expect(section).toContainText("The file is not kept.");
  await expect(section).not.toContainText("This is a demo.");
  await expect(page.locator("#doc-modal-oq017-note")).toContainText("does not compare tax figures");
  expect(await receiptOf(page)).toContain("The file was not sent to the SSRA Assist service.");
  expect(sent).toHaveLength(0);

  const readButton = section.getByRole("button", { name: "Read this document" });
  await readButton.focus();
  await page.keyboard.press("Enter");
  await expect(section.getByRole("button", { name: "Cancel" })).toBeFocused();
  await expect(section.getByRole("status")).toContainText("Sending and reading the document.");
  await expect(readButton).toBeHidden();
  finish();

  await expect(section.getByRole("heading", { name: "What was read" })).toBeFocused();
  expect(sent).toHaveLength(1);
  expect(new URL(sent[0]?.url() ?? "").searchParams.get("language")).toBe("en");
  expect(sent[0]?.headers()["content-type"]).toBe("application/pdf");
  expect(sent[0]?.postDataBuffer()?.equals(PDF_FILE.buffer)).toBe(true);

  await expect(section).toContainText("SSRA has not verified this document. This reading decides nothing, and a value can be missing from the list.");
  await expect(section).toContainText("Only part of the text is clear enough to read.");
  await expect(section).toContainText("Take the photo again in daylight");
  await expect(section).toContainText("Take the photo closer, one part of the page at a time.");
  await expect(section).toContainText("Look for the others in the document.");
  await expect(section).toContainText("Pages read: 5 of 7.");
  await expect(section).toContainText("The file was NOT checked for malware.");
  const values = section.getByRole("list", { name: "What was read" }).getByRole("listitem");
  await expect(values).toHaveCount(READING.fields.length);
  await expect(values.nth(0)).toContainText("Amount · Page 1");
  await expect(values.nth(0)).toContainText("SSP 1,500");
  await expect(values.nth(0)).toContainText("Check this against the paper");
  await expect(values.nth(1)).toContainText("Must be checked by a person");
  await expect(values.nth(1)).toContainText("It has letters that look like digits, such as O and 0.");
  await expect(values.nth(1)).toContainText("Two readings gave different results.");
  await expect(values.nth(1)).toContainText("Probably: 12/10/2025");
  await expect(values.nth(3)).toContainText("Trust no number on it without a look at the paper.");
  await expect(values.nth(3)).toContainText("It may be only a piece of the number, or a minus may be missing.");
  // A word that the page does not know hides nothing. It means that a person must look.
  await expect(values.nth(4)).toHaveText("Value · Page 377Must be checked by a person");
  // The service never decides that a value needs no check, whatever word it sends.
  await expect(values.nth(5)).toContainText("Must be checked by a person");
  await expect(values.nth(6)).toContainText("Do not pay into an account because a paper names it.");
  await expect(section).not.toContainText("confiden");

  await expect(values.nth(2).locator("bdi")).toHaveText(HOSTILE_VALUE);
  await expect(values.nth(5).locator("bdi")).toHaveText("AB[U+202E]12[U+2069] https://example.invalid");
  await expect(values.locator("bdi[dir=auto]")).toHaveCount(READING.fields.length + 1);
  await expect(section.locator("img, a, script")).toHaveCount(0);
  await expect(page).not.toHaveTitle("run");

  const receipt = await receiptOf(page);
  for (const line of [
    `Reading ID        : ${READING.reading_id}`,
    "Reader Version    : 1.0.0",
    `SHA-256 As Sent   : ${READING.document_sha256}`,
    "The file was NOT checked for malware.",
    "1. Amount (Page 1): SSP 1,500",
    "   Check this against the paper",
    "2. Date (Page 2): 12/1O/2025",
    "   Must be checked by a person. It has letters that look like digits",
    `3. Taxpayer number, TIN (Page 2): ${HOSTILE_VALUE}`,
    "AB[U+202E]12[U+2069] https://example.invalid",
    "SSRA has not verified this document. This reading decides nothing, and a value can be missing from the list.",
  ]) {
    expect(receipt).toContain(line);
  }
  expect(receipt).not.toContain("disabled until SSRA approves");

  await page.keyboard.press("Escape");
  // The next person at a shared phone finds no value in the closed dialog.
  await expect(page.locator("#doc-read-result")).toBeEmpty();
  await expect(page.getByRole("textbox", { name: "Ask SSRA Assist" })).toHaveValue("");
  await expect(page.locator("article.message-row")).toHaveCount(0);
  await page.locator("[data-inspect-att]").click();
  await expect(values).toHaveCount(READING.fields.length);
  expect(sent).toHaveLength(1);
});

test("the R&D demo asks for no real papers, and a scan is named only when there is one", async ({ page }) => {
  await stubDocuments(page, {
    capability: { ...OPEN_READER, malware_scan: "clamd" },
    reply: (route) => route.fulfill({ json: { ...READING, fields: [], malware_scan: "clamd" } }),
  });
  await page.goto("/en");
  // The label that the server writes into the page of the R&D demo.
  await page.evaluate(() => {
    const label = document.createElement("p");
    label.id = "rnd-disclosure";
    document.querySelector("#main-content")?.prepend(label);
  });
  const section = (await openDocument(page)).locator("#doc-read-section");
  await expect(section).toContainText("This is a demo. Do not send real taxpayer papers.");
  await expect(section).toContainText("The service checks it for malware first.");
  await section.getByRole("button", { name: "Read this document" }).click();
  await expect(section).toContainText("The malware scan found nothing. That does not prove that the file is harmless.");
  await expect(section).toContainText("No amounts, dates or numbers were found.");
});

test("a reading can be cancelled, and closing the dialog stops it too", async ({ page }) => {
  const sent = await stubDocuments(page, { reply: () => new Promise(() => {}) });
  await page.goto("/en");
  const section = (await openDocument(page)).locator("#doc-read-section");
  const readButton = section.getByRole("button", { name: "Read this document" });
  for (const stop of [
    () => section.getByRole("button", { name: "Cancel" }).click(),
    () => page.keyboard.press("Escape"),
  ]) {
    const before = sent.length;
    await readButton.click();
    await expect.poll(() => sent.length).toBe(before + 1);
    const failed = page.waitForEvent("requestfailed");
    await stop();
    expect((await failed).url()).toContain("/api/documents/check");
    if (!(await section.isVisible())) await page.locator("[data-inspect-att]").click();
    await expect(section.getByRole("status")).toHaveText(
      "You stopped the reading, so there is no result. The service may have read the file.",
    );
    await expect(readButton).toBeVisible();
  }
  await readButton.click();
  await section.getByRole("button", { name: "Cancel" }).click();
  await expect(readButton).toBeFocused();
  expect(await receiptOf(page)).toContain("no result came back. The service may have read the file.");
});

test("the receipt keeps an upload in mind when the next try stops before it", async ({ page }) => {
  await stubDocuments(page, { reply: (route) => route.fulfill({ status: 502, json: {} }) });
  await page.goto("/en");
  const photo = { buffer: Buffer.from("\x89PNG\r\n\x1a\n", "latin1"), mimeType: "image/png", name: "photo.png" };
  const section = (await openDocument(page, photo)).locator("#doc-read-section");
  const readButton = section.getByRole("button", { name: "Read this document" });
  await readButton.click();
  await expect(section.getByRole("status")).toContainText("there is no result");
  // The photo is still being made smaller when the visitor cancels.
  await page.evaluate(() => {
    window.createImageBitmap = () =>
      new Promise((_, reject) => window.addEventListener("photo-is-over", reject, { once: true }));
  });
  await readButton.click();
  await section.getByRole("button", { name: "Cancel" }).click();
  await page.evaluate(() => window.dispatchEvent(new Event("photo-is-over")));
  await expect(section.getByRole("status")).toContainText("You stopped the reading");
  expect(await receiptOf(page)).toContain("The service may have read the file.");
});

test("every problem gets a sentence that says what to do next", async ({ page }) => {
  let answer: { json?: object; status: number; headers?: Record<string, string> } = { status: 500 };
  await stubDocuments(page, { reply: (route) => route.fulfill(answer) });
  await page.goto("/en");
  const section = (await openDocument(page)).locator("#doc-read-section");
  const status = section.getByRole("status");
  const readButton = section.getByRole("button", { name: "Read this document" });
  for (const [code, reason, text] of [
    [422, "encrypted_or_damaged_pdf", "Save a copy without a password"],
    [422, "no_pages", "Choose another file."],
    [422, "empty_page", "Choose another file"],
    [422, "image_too_large", "Choose a smaller picture"],
    [422, "unreadable_image", "Take the photo again, or save it as JPEG."],
    [422, "too_large_to_open", "Send fewer pages at a time."],
    [422, "unreadable_document", "Take a clear photo of the page"],
    [413, "too_large", "This file is larger than 10.0 MB. Send fewer pages"],
    [415, undefined, "This kind of file cannot be read. Save it as a PDF, or take a photo of it."],
    [504, "time_limit_exceeded", "Try again with fewer pages. The service may have read the file."],
    [503, "scan_unavailable", "The malware scan is not working at the moment"],
    [503, undefined, "Documents cannot be read at the moment."],
    [429, undefined, "Too many documents are being read at the moment. Wait 20 seconds, then try again."],
    [422, undefined, "Something went wrong, and there is no result."],
    [422, "constructor", "Something went wrong, and there is no result."],
    [502, undefined, "Something went wrong, and there is no result."],
    [422, "malware_found", "Do not open it and do not send it to anyone."],
  ] as const) {
    answer = { headers: { "Retry-After": "20" }, json: { error: "BFF_DOCUMENT_NOT_READ", reason }, status: code };
    await readButton.click();
    await expect(status, `${code} ${reason}`).toContainText(text);
  }
  await expect(readButton).toBeHidden();
  await expect(status).toBeFocused();
});

test("a lost connection is named, and a file of another kind has no button", async ({ page }) => {
  await stubDocuments(page, { reply: (route) => route.abort("connectionreset") });
  await page.goto("/en");
  const section = (await openDocument(page)).locator("#doc-read-section");
  await section.getByRole("button", { name: "Read this document" }).click();
  await expect(section.getByRole("status")).toContainText("Check your connection and try again.");
  await page.keyboard.press("Escape");

  await page.locator("#composer-file-input").setInputFiles({
    buffer: Buffer.from("Subtotal: SSP 10"),
    mimeType: "text/plain",
    name: "notes.txt",
  });
  await expect(page.getByTestId("attachment-chip")).toHaveCount(2);
  await page.locator("[data-inspect-att]").last().click();
  await expect(section).toContainText("This kind of file cannot be read. Save it as a PDF, or take a photo of it.");
  await expect(section.getByRole("button")).toHaveCount(0);
});

test("a large photo is made smaller before it is sent, and a small file is not touched", async ({ page }) => {
  const sent = await stubDocuments(page);
  await page.goto("/en");
  const makePhoto = (width: number, height: number, type: string) =>
    page.evaluate(
      async ([w, h, t]) => {
        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const paint = canvas.getContext("2d");
        for (let i = 0; paint && i < 400; i += 1) {
          paint.fillStyle = `hsl(${i * 37} 80% 50%)`;
          paint.fillRect((i * 97) % w, (i * 61) % h, 120, 90);
        }
        return canvas.toDataURL(t, 1).split(",")[1] ?? "";
      },
      [width, height, type] as const,
    );
  const photo = Buffer.from(await makePhoto(3600, 1800, "image/jpeg"), "base64");
  const section = (await openDocument(page, { buffer: photo, mimeType: "image/jpeg", name: "photo.jpg" })).locator(
    "#doc-read-section",
  );
  await section.getByRole("button", { name: "Read this document" }).click();
  await expect(section).toContainText("The photo was made smaller before it was sent.");
  const body = sent[0]?.postDataBuffer() ?? Buffer.alloc(0);
  expect(body.length).toBeLessThan(photo.length);
  const size = await page.evaluate(async (data) => {
    const bytes = Uint8Array.from(atob(data), (character) => character.charCodeAt(0));
    const picture = await createImageBitmap(new Blob([bytes], { type: "image/jpeg" }));
    return [picture.width, picture.height];
  }, body.toString("base64"));
  expect(size).toEqual([2400, 1200]);
  expect(await receiptOf(page)).toContain("The photo was made smaller before it was sent.");
  await page.keyboard.press("Escape");

  const dot = Buffer.from(await makePhoto(2, 2, "image/png"), "base64");
  await page.locator("#composer-file-input").setInputFiles({ buffer: dot, mimeType: "image/png", name: "dot.png" });
  await expect(page.getByTestId("attachment-chip")).toHaveCount(2);
  await page.locator("[data-inspect-att]").last().click();
  await section.getByRole("button", { name: "Read this document" }).click();
  await expect(section.getByRole("heading", { name: "What was read" })).toBeVisible();
  await expect(section).not.toContainText("The photo was made smaller");
  expect(sent[1]?.headers()["content-type"]).toBe("image/png");
  expect(sent[1]?.postDataBuffer()?.equals(dot)).toBe(true);
});

test("the page checks the whole PDF for active content, also when its name is escaped", async ({ page }) => {
  const sent = await stubDocuments(page);
  await page.goto("/en");
  const filler = Buffer.alloc(3 * 1024 * 1024, 0x20);
  for (const [name, tail] of [
    ["late.pdf", "<< /S /Launch >>"],
    ["escaped.pdf", "<< /J#61vaScript (1) >>"],
  ]) {
    await page.locator("#composer-file-input").setInputFiles({
      buffer: Buffer.concat([PDF_FILE.buffer, filler, Buffer.from(tail ?? "")]),
      mimeType: "application/pdf",
      name: name ?? "",
    });
    const chip = page.getByTestId("attachment-chip").filter({ hasText: name });
    await expect(chip).toContainText("Cannot be read");
    await expect(page.locator("#composer-attachment-privacy")).toContainText(
      "This PDF has a program or other files inside, so it is not opened.",
    );
    await chip.locator("[data-inspect-att]").click();
    await expect(page.locator("#doc-modal-preflight-note")).toContainText("PDF contains active or embedded content");
    await expect(page.locator("#doc-read-section")).toBeHidden();
    await page.keyboard.press("Escape");
  }
  expect(sent).toHaveLength(0);
});

for (const [locale, button, status, heading] of [
  ["ar", "اقرأ هذا المستند", "يجب أن يراجعها شخص", "ما تمت قراءته"],
  ["pga", "Agra waraga de", "Lazim zol yashuf de", "Al-haja al-gara"],
  ["din", "Read this document", "Must be checked by a person", "What was read"],
] as const) {
  test(`the reading speaks ${locale} and fits a phone of 320 px`, async ({ browser }) => {
    const context = await browser.newContext({
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
      viewport: { height: 640, width: 320 },
    });
    const page = await context.newPage();
    try {
      await stubDocuments(page);
      await page.goto(`/${locale}`);
      const section = (await openDocument(page)).locator("#doc-read-section");
      const box = await section.getByRole("button", { name: button }).boundingBox();
      expect(box?.height).toBeGreaterThanOrEqual(44);
      await section.getByRole("button", { name: button }).click();
      await expect(section.getByRole("heading", { name: heading })).toBeVisible();
      await expect(section.getByRole("list", { name: heading }).getByRole("listitem").nth(1)).toContainText(status);
      expect(await section.evaluate((el) => getComputedStyle(el).direction)).toBe(locale === "ar" ? "rtl" : "ltr");
      // The values keep their own direction on the Arabic page.
      const amount = section.locator("bdi").first();
      expect(await amount.evaluate((el) => getComputedStyle(el).direction)).toBe("ltr");
      const spill = await page
        .locator("#doc-inspect-modal-backdrop, .doc-modal, #doc-read-section")
        .evaluateAll((els) => els.map((el) => el.scrollWidth - el.clientWidth));
      expect(Math.max(...spill)).toBeLessThanOrEqual(0);
      if (locale === "ar") await expect(section).not.toContainText(/Probably|paper|Page /);
    } finally {
      await context.close();
    }
  });
}

// axe-core is no dependency of this repository. SSRA_AXE_CORE names a copy of its axe.min.js.
const axePath = process.env.SSRA_AXE_CORE;
for (const locale of ["en", "ar"]) {
  for (const theme of ["light", "dark", "high-contrast"]) {
    test(`axe finds no problem in the reading, ${locale}, ${theme}`, async ({ page }) => {
      test.skip(!axePath, "SSRA_AXE_CORE names no copy of axe.min.js");
      let isBroken = true;
      await stubDocuments(page, {
        reply: (route) => route.fulfill(isBroken ? { json: {}, status: 502 } : { json: READING }),
      });
      await page.addInitScript((name) => localStorage.setItem("ssra-theme", name), theme);
      await page.goto(`/${locale}`);
      const section = (await openDocument(page)).locator("#doc-read-section");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await page.evaluate(await readFile(axePath ?? "", "utf8"));
      const violations = () =>
        page.evaluate(async () => {
          const { axe } = window as unknown as {
            axe: { run: (where: string) => Promise<{ violations: { id: string; nodes: { html: string }[] }[] }> };
          };
          const found = await axe.run("#doc-inspect-modal-backdrop");
          return found.violations.map(({ id, nodes }) => [id, ...nodes.map(({ html }) => html)]);
        });
      expect(await violations()).toEqual([]);
      await section.getByRole("button").first().click();
      await expect(section.getByRole("status")).not.toBeEmpty();
      await expect(section.getByRole("button").first()).toBeFocused();
      expect(await violations()).toEqual([]);
      isBroken = false;
      await section.getByRole("button").first().click();
      await expect(section.locator("bdi").last()).toBeVisible();
      expect(await violations()).toEqual([]);
    });
  }
}
