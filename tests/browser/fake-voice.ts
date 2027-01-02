import type { Page } from "@playwright/test";

/** What the speech server answers to one recording: a recognised text, or a whole reply. */
type Reply = string | { status?: number; headers?: Record<string, string>; json: object };
type Row = { locale: string; listens: boolean; place: "ssra" | "outside"; reason: string };

/** Status rows: SSRA's own recogniser knows English, and the other languages have this reason. */
export function voiceRows(
  others = "language_not_supported",
  own: Partial<Row> = {},
): { speech_engines: object; voice: Row[] } {
  const place = others === "outside_not_agreed" ? "outside" : "ssra";
  return {
    speech_engines: { stt: { available: true }, tts: { available: true } },
    voice: [
      { locale: "en", listens: true, place: "ssra", reason: "ok", ...own },
      ...["ar", "pga", "din"].map((locale) => ({ locale, listens: false, place, reason: others }) as Row),
    ],
  };
}

interface InPage {
  finish: () => boolean;
  later: (ms: number) => void;
  live: () => number;
  opened: () => number;
  hasUsedBrowserRecogniser: () => boolean;
}
type VoiceWindow = { __voice: InPage };

/** A microphone, a recorder, a device voice and a speech server, all made up. */
export class FakeVoice {
  /** The bodies of the recordings that left the page. */
  readonly sent: Record<string, unknown>[] = [];
  /** What `/api/voice/status` answers. */
  status: object = voiceRows();
  readonly #replies: Reply[] = [];

  private constructor(readonly page: Page) {}

  /** The device voice reads each answer for `answerMs`. */
  static async install(page: Page, { answerMs = 20 } = {}): Promise<FakeVoice> {
    const voice = new FakeVoice(page);
    await page.addInitScript((speakingMs) => {
      let current: FakeRecorder | null = null;
      let live = 0;
      let opened = 0;
      let hasUsedBrowserRecogniser = false;
      let shift = 0;
      const now = Date.now.bind(Date);
      Date.now = () => now() + shift;
      class FakeRecorder {
        static isTypeSupported = () => true;
        state = "inactive";
        mimeType = "audio/webm";
        ondataavailable: ((ev: { data: Blob }) => void) | null = null;
        onstop: (() => void) | null = null;
        start() {
          this.state = "recording";
          current = this;
        }
        stop() {
          this.state = "inactive";
          if (current === this) current = null;
          this.ondataavailable?.({ data: new Blob([new Uint8Array(8)], { type: this.mimeType }) });
          this.onstop?.();
        }
      }
      class BrowserRecogniser {
        start() {
          hasUsedBrowserRecogniser = true;
        }
        stop() {}
      }
      const define = (target: object, name: string, value: unknown) =>
        Object.defineProperty(target, name, { configurable: true, value });
      define(window, "MediaRecorder", FakeRecorder);
      define(window, "SpeechRecognition", BrowserRecogniser);
      define(window, "webkitSpeechRecognition", BrowserRecogniser);
      define(navigator, "mediaDevices", {
        getUserMedia: async () => {
          live += 1;
          opened += 1;
          let isOn = true;
          const stop = () => {
            if (isOn) live -= 1;
            isOn = false;
          };
          return { getTracks: () => [{ stop }] };
        },
      });
      window.speechSynthesis.speak = (utterance) => {
        utterance.onstart?.(new Event("start") as SpeechSynthesisEvent);
        setTimeout(() => utterance.onend?.(new Event("end") as SpeechSynthesisEvent), speakingMs);
      };
      define(window, "__voice", {
        finish: () => {
          const recorder = current;
          recorder?.stop();
          return Boolean(recorder);
        },
        hasUsedBrowserRecogniser: () => hasUsedBrowserRecogniser,
        later: (ms: number) => {
          shift += ms;
        },
        live: () => live,
        opened: () => opened,
      } satisfies InPage);
    }, answerMs);
    await page.route("**/api/voice/status", (route) => route.fulfill({ json: voice.status }));
    await page.route("**/api/voice/asr", (route) => {
      voice.sent.push(route.request().postDataJSON() as Record<string, unknown>);
      const reply = voice.#replies.shift() ?? "";
      if (typeof reply !== "string") return route.fulfill(reply);
      return route.fulfill({
        json: { status: "ok", text: reply, silence_detected: !reply, engine: { tier: "local" } },
      });
    });
    return voice;
  }

  /** The speech server gives these replies, one for each recording. */
  willHear(...replies: Reply[]): void {
    this.#replies.push(...replies);
  }

  /** Waits for the microphone, says something and lets the server give these replies in turn. */
  async say(...replies: Reply[]): Promise<void> {
    this.willHear(...replies);
    await this.page.waitForFunction(() => (window as unknown as VoiceWindow).__voice.finish());
  }

  /** Time goes by on the clock of the page. */
  later(ms: number): Promise<void> {
    return this.page.evaluate((by) => (window as unknown as VoiceWindow).__voice.later(by), ms);
  }

  /** How many microphones are open now. */
  live(): Promise<number> {
    return this.page.evaluate(() => (window as unknown as VoiceWindow).__voice.live());
  }

  /** How often the page has opened the microphone. */
  opened(): Promise<number> {
    return this.page.evaluate(() => (window as unknown as VoiceWindow).__voice.opened());
  }

  hasUsedBrowserRecogniser(): Promise<boolean> {
    return this.page.evaluate(() => (window as unknown as VoiceWindow).__voice.hasUsedBrowserRecogniser());
  }
}
