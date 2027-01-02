import assert from "node:assert/strict";
import { test } from "node:test";
import { startWeb, until } from "./web-server.mjs";

const SEALED = "c2VhbGVkIHRleHQ_-";
const LONGEST_SEALED = "a".repeat(300_000);
const QUESTION = {
  question: "What is the total?",
  language: "ar",
  just_attached: true,
  files: [SEALED, SEALED],
};
const ROW = "Total SSP 1,5OO";
const VALUE = {
  name: "amount",
  value: "SSP 1,5OO",
  status: "review_required",
  doubts: ["lookalike_letters"],
  suggestion: "SSP 1,500",
};
const QUOTE = {
  file: 1,
  page: 2,
  text: ROW,
  is_doubted: true,
  is_heading: true,
  values: [VALUE],
};
const ANSWER = {
  kind: "found",
  about: "both",
  looks_like: [{ file: 0, document: "receipt", quote: { ...QUOTE, file: 0, values: [] } }],
  quotes: [QUOTE],
  more: true,
  warnings: ["do_not_pay", "asks_for_cash"],
};

function reply(res, status, body, headers = {}) {
  res.writeHead(status, { "Content-Type": "application/json", ...headers });
  res.end(typeof body === "string" ? body : JSON.stringify(body));
  return true;
}

function ask(base, body = QUESTION, { headers = {}, ...rest } = {}) {
  return fetch(`${base}/api/documents/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
    ...rest,
  });
}

test("a question reaches the service, and only known parts of the answer come back", async (t) => {
  const seen = [];
  const { base } = await startWeb(t, {
    onCall: (req, res, body) => {
      seen.push([req.method, req.url, req.headers["content-type"], JSON.parse(body)]);
      const quote = { ...QUOTE, bbox: [1], values: [{ ...VALUE, confidence: 0.99 }] };
      return reply(res, 200, { ...ANSWER, quotes: [quote], trace: "internal", model: "m" });
    },
  });
  const resp = await ask(base, { ...QUESTION, subject_ref: "somebody", tier: "T4" });
  assert.equal(resp.status, 200);
  assert.equal(resp.headers.get("cache-control"), "no-store");
  assert.deepEqual(await resp.json(), ANSWER);
  assert.deepEqual(seen, [["POST", "/v1/documents/ask", "application/json", QUESTION]]);

  // Nobody could read these files. The service still says whom the question was for.
  const nothingRead = { ...QUESTION, files: [null, null] };
  assert.equal((await ask(base, nothingRead)).status, 200);
  assert.deepEqual(seen.pop()[3], nothingRead);

  await ask(base, { question: "x", language: "xx", just_attached: "yes", files: [SEALED] });
  assert.deepEqual(seen[1][3], {
    question: "x",
    language: "en",
    just_attached: false,
    files: [SEALED],
  });
});

test("three of the longest files fit, and more is refused here", async (t) => {
  const { base, calls } = await startWeb(t, { onCall: (_req, res) => reply(res, 200, ANSWER) });
  const files = [LONGEST_SEALED, LONGEST_SEALED, LONGEST_SEALED];
  const largest = await ask(base, { ...QUESTION, question: "\u{1F9FE}".repeat(4_096), files });
  assert.equal(largest.status, 200);
  calls.length = 0;
  const refused = async (body, status, reason) => {
    const resp = await ask(base, body);
    assert.equal(resp.status, status, JSON.stringify(body).slice(0, 60));
    assert.equal(resp.headers.get("cache-control"), "no-store");
    assert.deepEqual(await resp.json(), {
      error: "BFF_DOCUMENT_NOT_READ",
      ...(reason ? { reason } : {}),
    });
  };
  await refused({ ...QUESTION, padding: "a".repeat(1024 * 1024) }, 413, "too_large");
  for (const body of [
    "not json",
    "null",
    "[]",
    { ...QUESTION, question: "" },
    { ...QUESTION, question: "  " },
    { ...QUESTION, question: "a".repeat(4_097) },
    { ...QUESTION, question: ["What?"] },
    { ...QUESTION, files: [] },
    { ...QUESTION, files: SEALED },
    { ...QUESTION, files: [SEALED, SEALED, SEALED, SEALED] },
    { ...QUESTION, files: [null, null, null, null] },
    { ...QUESTION, files: [SEALED, ""] },
    { ...QUESTION, files: ["../../etc"] },
    { ...QUESTION, files: [`${LONGEST_SEALED}a`] },
  ]) {
    await refused(body, 422);
  }
  assert.deepEqual(calls, []);
});

test("letters are counted as the API counts them", async (t) => {
  const text = "🧾".repeat(400);
  const { base } = await startWeb(t, {
    onCall: (_req, res) => reply(res, 200, { ...ANSWER, quotes: [{ ...QUOTE, text }] }),
  });
  const resp = await ask(base);
  assert.equal(resp.status, 200);
  assert.equal((await resp.json()).quotes[0].text, text);
});

test("another site, another type and another method are refused", async (t) => {
  const { base, calls } = await startWeb(t, { onCall: (_req, res) => reply(res, 200, ANSWER) });
  for (const [headers, status, error] of [
    [{ "Sec-Fetch-Site": "cross-site" }, 403, "BFF_DOCUMENT_CROSS_SITE_FORBIDDEN"],
    [{ Origin: "https://example.invalid" }, 403, "ORIGIN_MISMATCH_BFF_DOCUMENT_FORBIDDEN"],
    [{ "Content-Type": "text/plain" }, 415, "BFF_DOCUMENT_UNSUPPORTED_MEDIA_TYPE"],
  ]) {
    const resp = await ask(base, QUESTION, { headers });
    assert.equal(resp.status, status);
    assert.deepEqual(await resp.json(), { error });
  }
  assert.equal((await ask(base, QUESTION, { headers: { Origin: base } })).status, 200);
  assert.equal((await fetch(`${base}/api/documents/ask`)).status, 405);
  assert.equal(calls.length, 1);
});

test("questions count with the chat questions of a visitor", async (t) => {
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_TURNS_BURST: "2", SSRA_LIMIT_TURNS_PER_MINUTE: "1" },
    onCall: (_req, res) => reply(res, 200, ANSWER),
  });
  assert.equal((await ask(base)).status, 200);
  const headers = { "Content-Type": "application/json" };
  await fetch(`${base}/api/turns`, { method: "POST", headers, body: '{"message":"x"}' });
  const limited = await ask(base);
  assert.equal(limited.status, 429);
  assert.match(limited.headers.get("retry-after") ?? "", /^[1-9]\d*$/);
});

test("an expired text is passed on, and an error never brings the words of the service", async (t) => {
  let given;
  const { base, log, printed } = await startWeb(t, { onCall: (_req, res) => reply(res, ...given) });
  const detail = `Traceback near ${ROW}`;
  for (const [answer, status, body] of [
    [[409, { reason: "sealed_text_unknown", detail }], 409, { reason: "sealed_text_unknown" }],
    [[503, { reason: "reading_unavailable" }], 503, { reason: "reading_unavailable" }],
    [[422, { reason: "<b>", detail }], 422, {}],
    [[500, { reason: "sealed_text_unknown", detail }], 502, {}],
    [[200, "<html>"], 502, {}],
    [[200, null], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, file: 2 }] }], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, file: -1 }] }], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, page: 0 }] }], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, text: "a".repeat(401) }] }], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, text: "🧾".repeat(401) }] }], 502, {}],
    [[200, { ...ANSWER, quotes: [{ ...QUOTE, values: "none" }] }], 502, {}],
    [[200, { ...ANSWER, quotes: Array(13).fill(QUOTE) }], 502, {}],
    [[200, { ...ANSWER, looks_like: Array(4).fill(ANSWER.looks_like[0]) }], 502, {}],
  ]) {
    given = answer;
    const resp = await ask(base);
    assert.equal(resp.status, status, JSON.stringify(answer).slice(0, 80));
    assert.deepEqual(await resp.json(), { error: "BFF_DOCUMENT_NOT_READ", ...body });
  }
  given = [200, ANSWER];
  await ask(base);
  const output = [...log, ...printed].join("");
  for (const word of [ROW, "1,5OO", SEALED, QUESTION.question]) {
    assert.ok(!output.includes(word), word);
  }
});

test("a word that is new hides no quote, and the text of a quote is not touched", async (t) => {
  const text = `<img src=x onerror=alert(1)> \u202e 12 \u2069 https://example.invalid`;
  const { base } = await startWeb(t, {
    onCall: (_req, res) =>
      reply(res, 200, {
        kind: "Poem!",
        about: "the moon",
        looks_like: [{ ...ANSWER.looks_like[0], document: "New Kind" }],
        quotes: [
          { ...QUOTE, text, is_doubted: "maybe", values: [{ ...VALUE, name: "N", status: "NEW" }] },
        ],
        more: "yes",
        warnings: ["a_new_warning", "<b>"],
      }),
  });
  const shown = await (await ask(base)).json();
  assert.equal(shown.kind, "other");
  assert.equal(shown.about, "both", "the visitor gets the answer of the chat too");
  assert.equal(shown.looks_like[0].document, "other");
  assert.deepEqual(shown.quotes, [
    { ...QUOTE, text, is_doubted: true, values: [{ ...VALUE, name: "other", status: "other" }] },
  ]);
  assert.equal(shown.more, false);
  assert.deepEqual(shown.warnings, ["a_new_warning", "other"]);
});

test("a visitor who leaves stops the question and frees the place", async (t) => {
  const held = [];
  const { base } = await startWeb(t, {
    onCall: (_req, res) => {
      held.push(res);
      return true;
    },
  });
  const other = new AbortController();
  const last = assert.rejects(ask(base, QUESTION, { signal: other.signal }));
  for (let round = 1; round <= 2; round += 1) {
    const visitor = new AbortController();
    const left = assert.rejects(ask(base, QUESTION, { signal: visitor.signal }));
    await until(() => held.length === round + 1);
    assert.equal((await ask(base)).status, 429);
    visitor.abort();
    await left;
    await until(() => held.at(-1).destroyed);
  }
  other.abort();
  await last;
});
