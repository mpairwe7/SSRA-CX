/**
 * BFF AG-UI SSE Stream Proxy (`apps/web/src/app/api/chat/stream/route.ts` — Section 9.1, 9.4, 16).
 *
 * Ensures OAuth 2.1 tokens and internal runtime URLs never reach browser JavaScript.
 */

import type { LocaleCode } from "@ssra/contracts";
import { ROADMAP_LOCALES } from "@ssra/i18n";

const MAX_BFF_MESSAGE_CHARS = 4000;
// The same rule as in `server.js`: a browser may name only the threads that the chat makes.
const WEB_THREAD_ID_RE = /^thr_web_[A-Za-z0-9_-]{1,96}$/;

export interface BffStreamProxyInput {
  readonly message: string;
  readonly locale: LocaleCode;
  readonly threadId?: string;
  readonly lowDataMode?: boolean;
  readonly lastEventId?: string;
  readonly traceparent?: string;
  readonly confirmationToken?: string;
  readonly idempotencyKey?: string;
  readonly runtimeBaseUrl?: string;
}

/**
 * Build the upstream `/v1/agui/stream` request descriptor with `Last-Event-ID`, `traceparent`, and confirmation tokens.
 */
export function buildRuntimeStreamRequest(input: BffStreamProxyInput): {
  readonly url: string;
  readonly method: "POST";
  readonly headers: Record<string, string>;
  readonly body: string;
} {
  const base = (input.runtimeBaseUrl ?? "http://localhost:8001").replace(/\/$/, "");
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  if (input.lastEventId) {
    headers["Last-Event-ID"] = input.lastEventId.trim();
  }
  if (input.traceparent) {
    headers.traceparent = input.traceparent.trim();
  }
  return {
    url: `${base}/v1/agui/stream`,
    method: "POST",
    headers,
    body: JSON.stringify({
      message: input.message,
      locale: input.locale,
      channel: "web",
      thread_id: input.threadId ?? `thr_web_${crypto.randomUUID().replaceAll("-", "")}`,
      low_data_mode: input.lowDataMode ?? false,
      confirmation_token: input.confirmationToken ?? null,
      idempotency_key: input.idempotencyKey ?? null,
    }),
  };
}

/**
 * Next.js App Router POST handler validating incoming BFF chat stream requests and forwarding to agent-runtime.
 */
export async function POST(
  request: Request,
  fetcher: typeof fetch = globalThis.fetch,
): Promise<Response> {
  const raw = (await request.json()) as Record<string, unknown>;
  const message = typeof raw.message === "string" ? raw.message.trim() : "";
  if (!message) {
    return new Response(JSON.stringify({ error: "MESSAGE_REQUIRED" }), {
      status: 400,
      headers: { "Content-Type": "application/json" },
    });
  }
  if (message.length > MAX_BFF_MESSAGE_CHARS) {
    return new Response(JSON.stringify({ error: "MESSAGE_TOO_LONG" }), {
      status: 413,
      headers: { "Content-Type": "application/json" },
    });
  }
  const threadId = typeof raw.threadId === "string" ? raw.threadId : undefined;
  if (threadId !== undefined && !WEB_THREAD_ID_RE.test(threadId)) {
    return new Response(JSON.stringify({ error: "INVALID_THREAD_ID" }), {
      status: 400,
      headers: { "Content-Type": "application/json" },
    });
  }
  const rawLocale = typeof raw.locale === "string" ? raw.locale.trim().toLowerCase() : "en";
  const locale = (
    (ROADMAP_LOCALES as readonly string[]).includes(rawLocale) ? rawLocale : "en"
  ) as LocaleCode;
  const lastEventId =
    request.headers.get("Last-Event-ID") ??
    (typeof raw.lastEventId === "string" ? raw.lastEventId : undefined);
  const traceparent =
    request.headers.get("traceparent") ??
    (typeof raw.traceparent === "string" ? raw.traceparent : undefined);

  const built = buildRuntimeStreamRequest({
    message,
    locale,
    ...(threadId === undefined ? {} : { threadId }),
    ...(typeof raw.lowDataMode === "boolean" ? { lowDataMode: raw.lowDataMode } : {}),
    ...(lastEventId ? { lastEventId } : {}),
    ...(traceparent ? { traceparent } : {}),
    ...(typeof raw.confirmationToken === "string"
      ? { confirmationToken: raw.confirmationToken }
      : {}),
    ...(typeof raw.idempotencyKey === "string" ? { idempotencyKey: raw.idempotencyKey } : {}),
  });
  return fetcher(built.url, {
    method: built.method,
    headers: built.headers,
    body: built.body,
  });
}
