import { expect, test, type Page } from "@playwright/test";
import { FakeVoice, voiceRows } from "./fake-voice";
import { browserTestPorts } from "./ports";

// What the page may do with a voice (ADR-0068). The microphone, the speech server and the replies are
// made up.
const REPLY = "Synthetic browser verification response";
const BUSY = { json: { status: "busy", text: "", engine: { tier: "none" } } };

const statusLine = (page: Page) => page.locator("#call-voice-status");
const typedQuestion = (page: Page) => page.locator("#call-text-input");
const messageBox = (page: Page) => page.getByRole("textbox", { name: "Ask SSRA Assist" });
const answers = (page: Page) => page.locator("article.message-row-assistant:not([aria-busy])");

async function startCall(page: Page, path = "/en"): Promise<void> {
  await page.goto(path);
  await page.locator("#open-call-btn").click();
  await page.locator("#call-listen-btn").click();
}

async function expectTyping(page: Page, voice: FakeVoice): Promise<void> {
  await expect(typedQuestion(page)).toBeFocused();
  await expect(page.locator("#call-listen-btn")).toHaveAttribute("aria-pressed", "false");
  expect(await voice.live()).toBe(0);
  expect(await voice.hasUsedBrowserRecogniser()).toBe(false);
}

/** The channel of each question that reached the runtime, and whether it was spoken. */
async function askedQuestions(page: Page): Promise<[string, boolean][]> {
  const url = `http://127.0.0.1:${browserTestPorts.runtime}/test/requests`;
  const calls = (await (await page.request.get(url)).json()) as { body?: { channel: string; is_spoken: boolean } }[];
  return calls.flatMap(({ body }) => (body ? [[body.channel, body.is_spoken] as [string, boolean]] : []));
}

const show = (page: Page, state: "hidden" | "visible") =>
  page.evaluate((to) => {
    Object.defineProperty(document, "visibilityState", { configurable: true, value: to });
    Object.defineProperty(document, "hidden", { configurable: true, value: to === "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  }, state);

async function switchPauseOff(page: Page): Promise<void> {
  await page.locator("#open-settings-btn").click();
  await page.getByRole("tab", { name: "Voice" }).click();
  await page.locator('[data-voice-pause="0"]').click();
  await page.keyboard.press("Escape");
}

const outsideQuestion = (page: Page) => page.locator("#confirm-modal-backdrop");
const DEGRADED = { json: { status: "degraded", text: "", backend: "unavailable", engine: {} } };

test.beforeEach(async ({ request }) => {
  await request.delete(`http://127.0.0.1:${browserTestPorts.runtime}/test/requests`);
});

for (const [reason, words] of [
  ["stopped", "SSRA has switched voice off for now."],
  ["language_not_supported", "Voice does not work in this language yet."],
  ["language_not_approved", "Voice does not work in this language yet."],
  ["no_engine", "Speech recognition is not available right now."],
] as const) {
  test(`voice refused as ${reason}: the page opens no microphone and offers typing`, async ({ page }) => {
    const voice = await FakeVoice.install(page);
    voice.status = voiceRows(reason, { listens: false, reason });
    await startCall(page);
    await expect(statusLine(page)).toContainText(words);
    await expect(statusLine(page)).toContainText("Type your question instead.");
    await expectTyping(page, voice);
    expect(await voice.opened()).toBe(0);
  });
}

test("without an answer about voice the page does not guess", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await page.route("**/api/voice/status", (route) => route.fulfill({ status: 502, json: {} }));
  await startCall(page);
  await expect(statusLine(page)).toContainText("Speech recognition is not available right now.");
  await expectTyping(page, voice);
  expect(await voice.opened()).toBe(0);
});

test("refused voice mode leaves the message box ready and does not read answers aloud", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  voice.status = voiceRows("stopped", { listens: false, reason: "stopped" });
  await page.goto("/en");
  await page.locator("#composer-voicemode-btn").click();
  await expect(page.locator("#composer-hint")).toContainText("SSRA has switched voice off for now.");
  await expect(page.getByRole("textbox", { name: "Ask SSRA Assist" })).toBeFocused();
  await expect(page.locator("#voice-mode-dock")).toBeHidden();
  await page.locator("#open-settings-btn").click();
  await page.getByRole("tab", { name: "Voice" }).click();
  await expect(page.getByRole("switch", { name: "Auto-narrate replies" })).toHaveAttribute("aria-checked", "false");
});

test("a new language in the call is checked before the next recording", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await expect.poll(() => voice.live()).toBe(1);
  await page.locator("#call-lang-chip").click();
  await page.locator('.call-lang-option[data-call-lang="ar"]').click();
  await expect(statusLine(page)).toContainText("Voice does not work in this language yet.");
  await expectTyping(page, voice);
  expect(voice.sent).toHaveLength(0);
});

test("staff stop voice during a call: the page says so and offers typing", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await expect.poll(() => voice.live()).toBe(1);
  voice.status = voiceRows("stopped", { listens: false, reason: "stopped" });
  await voice.say({ status: 503, json: { title: "The voice channel is stopped" } });
  await expect(statusLine(page)).toContainText("SSRA has switched voice off for now.");
  await expectTyping(page, voice);
});

test("a failed recognition leads to typing, not to the recogniser of the browser", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say(DEGRADED);
  await expect(statusLine(page)).toContainText("Your words were not understood.");
  await expectTyping(page, voice);
});

test("SSRA's recogniser dies during a call: the page asks about the outside service at once", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await expect.poll(() => voice.live()).toBe(1);
  voice.status = voiceRows("outside_not_agreed", { listens: false, place: "outside", reason: "outside_not_agreed" });
  await voice.say(DEGRADED);
  await expect(outsideQuestion(page)).toHaveClass(/open/);
  expect(await voice.opened()).toBe(1);
  await outsideQuestion(page).locator("#confirm-modal-ok").click();
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  expect(voice.sent.map((body) => body.outside_agreed)).toEqual([false, true]);

  // The outside service fails too: that is no reason to ask the same question again.
  await voice.say(DEGRADED);
  await expect(statusLine(page)).toContainText("Your words were not understood.");
  await expectTyping(page, voice);
  await expect(outsideQuestion(page)).not.toHaveClass(/open/);
});

test("SSRA's recogniser dies and there is no other one: the page offers typing", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await expect.poll(() => voice.live()).toBe(1);
  voice.status = voiceRows("language_not_supported", { listens: false, reason: "no_engine" });
  await voice.say(DEGRADED);
  await expect(statusLine(page)).toContainText("Speech recognition is not available right now.");
  await expectTyping(page, voice);
});

test("a busy recogniser gets the same recording again after a short wait", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say(BUSY, "Where can I find filing guidance?");
  await expect(statusLine(page)).toContainText("busy");
  await expect(answers(page)).toHaveCount(1);
  expect(voice.sent).toHaveLength(2);
  expect(voice.sent[1]).toEqual(voice.sent[0]);
  expect(await voice.hasUsedBrowserRecogniser()).toBe(false);
});

test("a recogniser that stays busy leads to typing", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say(BUSY, BUSY, BUSY);
  await expect(typedQuestion(page)).toBeFocused({ timeout: 15_000 });
  await expect(statusLine(page)).toContainText("busy");
  await expectTyping(page, voice);
  expect(voice.sent).toHaveLength(3);
});

test("a voice leaves SSRA only after a question and a yes", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  voice.status = voiceRows("outside_not_agreed");
  await startCall(page, "/ar");
  const question = page.locator("#confirm-modal-backdrop");
  await expect(question).toHaveClass(/open/);
  await expect(question).toContainText("Cloudflare");
  await expect(question).toContainText("Google");
  await expect(question.locator("#confirm-modal-form")).toHaveAttribute("lang", "ar");
  expect(await voice.opened()).toBe(0);

  // No: nothing is recorded, and the next press asks again.
  await question.locator("#confirm-modal-cancel").click();
  await expectTyping(page, voice);
  expect(await voice.opened()).toBe(0);
  await page.locator("#call-listen-btn").click();
  await expect(question).toHaveClass(/open/);

  // Yes: the request says so, and this page does not ask again.
  await question.locator("#confirm-modal-ok").click();
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  await expect.poll(() => voice.live(), { timeout: 10_000 }).toBe(1);
  await expect(question).not.toHaveClass(/open/);
  expect(voice.sent.map((body) => body.outside_agreed)).toEqual([true]);
  await expect(statusLine(page)).toContainText("Cloudflare");
});

test("a yes holds for one language in one conversation", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  voice.status = voiceRows("outside_not_agreed", { listens: false, place: "outside", reason: "outside_not_agreed" });
  const question = outsideQuestion(page);
  const chooseLanguage = async (language: string) => {
    await page.locator("#call-lang-chip").click();
    await page.locator(`.call-lang-option[data-call-lang="${language}"]`).click();
  };
  const dictate = async (text: string) => {
    await page.locator("#voice-dictate-btn").click();
    await voice.say(text);
    await expect(page.locator("#composer-hint")).toContainText("Voice text added.");
    await page.locator("#ssra-chat-input").fill("");
  };
  const expectQuestion = async () => {
    await page.locator("#voice-dictate-btn").click();
    await expect(question).toHaveClass(/open/);
    await question.locator("#confirm-modal-ok").click();
    await expect.poll(() => voice.live()).toBe(1);
    await voice.say("");
    await expect(page.locator("#composer-hint")).toContainText("No speech detected.");
  };
  await startCall(page);
  await question.locator("#confirm-modal-ok").click();
  // The first question starts the conversation, and the yes goes with it.
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  await expect.poll(() => voice.live(), { timeout: 10_000 }).toBe(1);
  await expect(question).not.toHaveClass(/open/);

  // Another language is another yes, and the one that was given still holds.
  await chooseLanguage("ar");
  await expect(question).toHaveClass(/open/);
  expect(await voice.live()).toBe(0);
  await question.locator("#confirm-modal-ok").click();
  await expect.poll(() => voice.live()).toBe(1);
  await chooseLanguage("en");
  await expect.poll(() => voice.live()).toBe(1);
  await expect(question).not.toHaveClass(/open/);
  await page.keyboard.press("Escape");
  await expect(page.locator("#call-modal-backdrop")).not.toHaveClass(/open/);
  await dictate("the same conversation");

  // A new conversation, before and after its first question, and the way back to the old one.
  await page.locator("#new-chat-btn").click();
  await expectQuestion();
  await dictate("the same new conversation");
  await page.locator("#new-chat-btn").click();
  await expectQuestion();
  await page.locator("[data-conv-id]").first().click();
  await expectQuestion();

  // Another conversation is opened while somebody speaks: that recording stays here.
  await page.locator("#voice-dictate-btn").click();
  await expect.poll(() => voice.live()).toBe(1);
  const before = voice.sent.length;
  await page.locator("#new-chat-btn").click();
  await page.evaluate(() => (window as unknown as { __voice: { finish: () => boolean } }).__voice.finish());
  await expect(question).toHaveClass(/open/);
  expect(voice.sent).toHaveLength(before);
  await question.locator("#confirm-modal-cancel").click();
  expect(await voice.live()).toBe(0);
  expect(voice.sent.every((body) => body.outside_agreed)).toBe(true);
});

test("SSRA's own recogniser needs no question and gets no yes", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  expect(voice.sent.map((body) => body.outside_agreed)).toEqual([false]);
});

test("every question comes from the page, and a spoken one says so", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  await expect.poll(() => voice.live(), { timeout: 10_000 }).toBe(1);
  await voice.say("Tell me more");
  await expect(answers(page)).toHaveCount(2);
  await page.locator("#call-type-toggle-btn").click();
  await typedQuestion(page).fill("Where can I find customs guidance?");
  await typedQuestion(page).press("Enter");
  await expect(answers(page)).toHaveCount(3);
  expect(await askedQuestions(page)).toEqual([
    ["web", true],
    ["web", true],
    ["web", false],
  ]);
  await expect(page.locator("article.message-row-user .msg-spoken-tag")).toHaveCount(2);
});

test("a spoken question that is tried again is still a spoken one", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say("synthetic-scenario:unavailable");
  await expect(answers(page)).toHaveCount(1);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect.poll(async () => (await askedQuestions(page)).length).toBe(2);
  expect(await askedQuestions(page)).toEqual([
    ["web", true],
    ["web", true],
  ]);
  await expect(page.locator("article.message-row-user .msg-spoken-tag")).toHaveCount(1);
});

test("dictated words make a spoken question, until they are sent or the box is empty", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await page.goto("/en");
  const box = messageBox(page);
  const dictate = async (text: string) => {
    await page.locator("#voice-dictate-btn").click();
    await voice.say(text);
    await expect(page.locator("#composer-hint")).toContainText("Voice text added.");
  };
  const tags = page.locator("article.message-row-user .msg-spoken-tag");

  // Edited after dictation. It fails, so it can be sent again from the box and with the button.
  await dictate("synthetic-scenario:unavailab");
  await box.press("End");
  await box.pressSequentially("le");
  await box.press("Enter");
  await expect(answers(page)).toHaveCount(1);
  await expect(tags).toHaveCount(1);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect.poll(async () => (await askedQuestions(page)).length).toBe(2);
  await expect(box).toHaveValue("synthetic-scenario:unavailable");
  await box.press("Enter");
  await expect(answers(page)).toHaveCount(2);
  await expect(tags).toHaveCount(2);

  // An emptied box has no spoken words, and neither has the next draft after Send.
  await box.fill("");
  await box.fill("Where can I find filing guidance?");
  await box.press("Enter");
  await expect(answers(page)).toHaveCount(3);

  // One dictated word is enough, and the words keep their mark when they go to a new conversation.
  await box.fill("Where can I find");
  await dictate("customs guidance?");
  await page.locator("#new-chat-btn").click();
  await expect(box).toHaveValue("Where can I find customs guidance?");
  await box.press("Enter");
  await expect(answers(page)).toHaveCount(1);
  await page.locator("#new-chat-btn").click();
  await box.fill("Where can I find filing guidance?");
  await box.press("Enter");
  await expect(answers(page)).toHaveCount(1);
  await expect(tags).toHaveCount(0);

  // The browser brings a draft back with its mark.
  await dictate("Where can I find customs guidance?");
  await page.goto("/ar");
  await page.goBack();
  await expect(box).toHaveValue("Where can I find customs guidance?");
  await box.press("Enter");
  await expect(tags).toHaveCount(1);
  await expect(answers(page)).toHaveCount(1);
  expect((await askedQuestions(page)).map(([, isSpoken]) => isSpoken)).toEqual([
    true, true, true, false, true, false, true,
  ]);
});

test('with the pause setting "Off", only the person ends a recording and sends it', async ({ page }) => {
  await page.clock.install();
  const voice = await FakeVoice.install(page);
  await page.goto("/en");
  await switchPauseOff(page);
  await page.locator("#composer-voicemode-btn").click();
  await expect.poll(() => voice.live()).toBe(1);
  await page.clock.runFor(14_000);
  expect(await voice.live()).toBe(1);
  voice.willHear("Where can I find filing guidance?");
  await page.getByRole("button", { name: "Send now" }).click();
  await expect(answers(page)).toHaveCount(1);
  expect(await askedQuestions(page)).toEqual([["web", true]]);
});

for (const [place, button] of [
  ["voice mode", "#composer-voicemode-btn"],
  ["the call window", "#call-listen-btn"],
] as const) {
  test(`the longest recording ends in ${place}: its words wait in the message box`, async ({ page }) => {
    await page.clock.install();
    const voice = await FakeVoice.install(page);
    await page.goto("/en");
    await switchPauseOff(page);
    if (button === "#call-listen-btn") await page.locator("#open-call-btn").click();
    await page.locator(button).click();
    await expect.poll(() => voice.live()).toBe(1);
    voice.willHear("Where can I find");
    await page.clock.runFor(15_000);
    await expect(messageBox(page)).toHaveValue("Where can I find");
    await expect(messageBox(page)).toBeFocused();
    await expect(page.locator("#composer-hint")).toContainText("The recording ended by itself");
    await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
    expect(await voice.live()).toBe(0);
    expect(await askedQuestions(page)).toEqual([]);

    await page.locator("#voice-dictate-btn").click();
    await expect.poll(() => voice.live()).toBe(1);
    await page.clock.runFor(1_000);
    voice.willHear("filing guidance?");
    await page.getByRole("button", { name: "Stop and insert voice text" }).click();
    await expect(messageBox(page)).toHaveValue("Where can I find filing guidance?");
    await page.getByRole("button", { name: "Send message" }).click();
    await expect(answers(page)).toHaveCount(1);
    await expect(page.locator("article.message-row-user")).toContainText("Where can I find filing guidance?");
    expect(await askedQuestions(page)).toEqual([["web", true]]);
  });
}

test("after an ignored echo the microphone opens again", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say("Where can I find filing guidance?");
  await expect(answers(page)).toHaveCount(1);
  await expect.poll(() => voice.opened(), { timeout: 10_000 }).toBe(2);
  await voice.say(REPLY);
  await expect(statusLine(page)).toContainText("sounded like the answer");
  await expect.poll(() => voice.opened(), { timeout: 10_000 }).toBe(3);
  expect(await voice.live()).toBe(1);
  await expect(answers(page)).toHaveCount(1);
});

for (const [ms, isEcho] of [
  [3_000, true],
  [3_001, false],
] as const) {
  test(`${ms} ms after the answer its words are ${isEcho ? "still an echo" : "a question"}`, async ({ page }) => {
    // The clock stands still, except when this test moves it.
    const start = Date.now();
    await page.clock.setFixedTime(start);
    const voice = await FakeVoice.install(page);
    await page.goto("/en");
    await page.locator("#composer-voicemode-btn").click();
    await voice.say("Where can I find filing guidance?");
    await expect(answers(page)).toHaveCount(1);
    await expect.poll(() => voice.live(), { timeout: 10_000 }).toBe(1);
    await page.locator("#voice-dock-mic-off").click();
    await page.clock.setFixedTime(start + ms);
    await page.getByRole("button", { name: "Start talking" }).click();
    await voice.say(REPLY);
    if (isEcho) await expect(page.locator("#composer-hint")).toContainText("sounded like the answer");
    await expect(answers(page)).toHaveCount(isEcho ? 1 : 2);
    expect(await askedQuestions(page)).toHaveLength(isEcho ? 1 : 2);
  });
}

test("after Interrupt everything that the person says is sent", async ({ page }) => {
  const voice = await FakeVoice.install(page, { answerMs: 20_000 });
  await startCall(page);
  for (const [count, words] of [
    [1, "Where can I find filing guidance?"],
    // One word of the answer, and then the whole answer.
    [2, "verification"],
    [3, REPLY],
  ] as const) {
    if (count > 1) await page.locator("#call-interrupt-btn").click();
    await voice.say(words);
    await expect(answers(page)).toHaveCount(count);
    await expect(page.locator("#call-orb")).toHaveAttribute("data-mode", "speaking");
  }
});

test("a short reply right after the answer is sent", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await voice.say("Where can I find filing guidance?");
  for (const [count, words] of [
    [1, "verification"],
    [2, "synthetic-browser verification response"],
  ] as const) {
    await expect(answers(page)).toHaveCount(count);
    await expect.poll(() => statusLine(page).textContent(), { intervals: [20] }).toContain("Answer finished");
    // The microphone opens sooner than by itself, as when the person presses the button.
    await voice.later(-300);
    await voice.say(words);
  }
  await expect(answers(page)).toHaveCount(3);
});

test("voice mode leaves the person's own Auto-narrate setting alone", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await page.goto("/en");
  const narrate = page.getByRole("switch", { name: "Auto-narrate replies" });
  const openVoiceSettings = async () => {
    await page.locator("#open-settings-btn").click();
    await page.getByRole("tab", { name: "Voice" }).click();
  };
  const saved = () =>
    page.evaluate(() => JSON.parse(localStorage.getItem("ssra-chat-store-v2") ?? "{}").autoNarrate);
  await openVoiceSettings();
  for (const own of [true, false]) {
    await narrate.click();
    await expect(narrate).toHaveAttribute("aria-checked", String(own));
    await page.keyboard.press("Escape");
    for (const leave of [
      () => page.locator("#voice-dock-end").click(),
      () => page.keyboard.press("Escape"),
      async () => {
        await show(page, "hidden");
        await show(page, "visible");
      },
      () => voice.say({ status: 503, json: {} }),
    ]) {
      await page.locator("#composer-voicemode-btn").click();
      await expect.poll(() => voice.live()).toBe(1);
      expect(await saved()).toBe(own);
      await leave();
      await expect(page.locator("#voice-mode-dock")).toBeHidden();
      expect(await voice.live()).toBe(0);
      expect(await saved()).toBe(own);
    }
    await openVoiceSettings();
    await expect(narrate).toHaveAttribute("aria-checked", String(own));
  }
});

test("a page that is hidden while it asks for the status opens no microphone", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  let answer = () => {};
  const isAnswered = new Promise<void>((resolve) => {
    answer = resolve;
  });
  await page.route("**/api/voice/status", async (route) => {
    await isAnswered;
    await route.fulfill({ json: voice.status });
  });
  await startCall(page);
  await show(page, "hidden");
  await show(page, "visible");
  const isLoaded = page.waitForResponse("**/api/voice/status");
  answer();
  await isLoaded;
  await page.waitForTimeout(500);
  expect(await voice.opened()).toBe(0);
  await expect(statusLine(page)).toContainText("The microphone is off");
  await page.locator("#call-listen-btn").click();
  await expect.poll(() => voice.live()).toBe(1);
});

test("a hidden page closes the microphone and does not open it again by itself", async ({ page }) => {
  const voice = await FakeVoice.install(page);
  await startCall(page);
  await expect.poll(() => voice.live()).toBe(1);
  await show(page, "hidden");
  await expect.poll(() => voice.live(), { timeout: 500 }).toBe(0);
  await show(page, "visible");
  await page.waitForTimeout(1_500);
  expect(await voice.opened()).toBe(1);
  expect(voice.sent).toHaveLength(0);
  await expect(statusLine(page)).toContainText("The microphone is off");
  await expect(page.locator("#call-listen-btn")).toHaveAttribute("aria-pressed", "false");
  await page.locator("#call-listen-btn").click();
  await expect.poll(() => voice.live()).toBe(1);

  // Hidden while the answer loads: the answer comes, and the microphone stays closed.
  await voice.say("synthetic-scenario:slow");
  await expect(page.locator("#call-orb")).toHaveAttribute("data-mode", "thinking");
  await show(page, "hidden");
  await expect(answers(page)).toHaveCount(1, { timeout: 10_000 });
  await page.waitForTimeout(1_000);
  expect(await voice.opened()).toBe(2);
});
