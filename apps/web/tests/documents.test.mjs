import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";
import { startWeb, until } from "./web-server.mjs";

const PDF = Buffer.from("%PDF-1.7\nsynthetic \xff\x00 bytes", "latin1");
const MAX_BYTES = 10 * 1024 * 1024;
const DIGEST = "ab".repeat(32);
const READING = {
  reading_id: `rdg_${"0".repeat(32)}`,
  document_sha256: DIGEST,
  kind: "pdf",
  malware_scan: "clamd",
  legibility: "partly_legible",
  advice: ["blurred"],
  page_count: 7,
  pages_read: 5,
  fields: [
    {
      id: "p1-f1",
      name: "amount",
      value: "SSP 1,5OO",
      confidence: 0.98,
      source: "ocr_inset",
      status: "review_required",
      page: 1,
      bbox: { x1: 1, y1: 2, x2: 3, y2: 4 },
      doubts: ["lookalike_letters"],
      suggestion: "SSP 1,500",
    },
  ],
  reader_version: "1.0.0",
  models: { latin: { name: "synthetic-model", sha256: DIGEST } },
  sealed_text: "c2VhbGVk-_",
  kept: false,
};
const SHOWN_READING = {
  reading_id: READING.reading_id,
  document_sha256: DIGEST,
  kind: "pdf",
  malware_scan: "clamd",
  legibility: "partly_legible",
  advice: ["blurred"],
  page_count: 7,
  pages_read: 5,
  fields: [
    {
      name: "amount",
      value: "SSP 1,5OO",
      status: "review_required",
      page: 1,
      doubts: ["lookalike_letters"],
      suggestion: "SSP 1,500",
    },
  ],
  reader_version: "1.0.0",
  sealed_text: "c2VhbGVk-_",
  kept: false,
};

function answer(res, status, body, headers = {}) {
  res.writeHead(status, { "Content-Type": "application/json", ...headers });
  res.end(typeof body === "string" ? body : JSON.stringify(body));
  return true;
}

function check(base, { body = PDF, headers = {}, language = "ar", ...rest } = {}) {
  return fetch(`${base}/api/documents/check?language=${language}`, {
    method: "POST",
    headers: { "Content-Type": "application/pdf", ...headers },
    body,
    ...rest,
  });
}

test("the page learns what the service says about itself, and nothing else", async (t) => {
  let reply = [
    200,
    {
      available: true,
      closed_because: null,
      malware_scan: "not_performed",
      max_bytes: MAX_BYTES,
      max_pages: 5,
      media_types: ["application/pdf", "text/plain", "image/heic"],
      languages: ["ar", "en", "pga"],
      internal_host: "reader.internal",
    },
  ];
  const { base, calls } = await startWeb(t, { onCall: (_req, res) => answer(res, ...reply) });
  const ask = async () => {
    const resp = await fetch(`${base}/api/documents/capability`);
    assert.equal(resp.headers.get("cache-control"), "no-store");
    return [resp.status, await resp.json()];
  };
  assert.deepEqual(await ask(), [
    200,
    {
      available: true,
      closed_because: null,
      malware_scan: "not_performed",
      max_bytes: MAX_BYTES,
      max_pages: 5,
      media_types: ["application/pdf", "text/plain"],
      languages: ["ar", "en", "pga"],
      attachments: true,
    },
  ]);
  assert.deepEqual(calls, ["/v1/documents/capability"]);

  reply = [200, { available: false, closed_because: "not_approved", malware_scan: null }];
  const [status, closed] = await ask();
  assert.equal(status, 200);
  assert.equal(closed.available, false);
  assert.equal(closed.closed_because, "not_approved");

  for (const broken of [
    [500, { available: true }],
    [200, "<html>"],
    [200, { available: "yes" }],
    [200, { available: true, max_bytes: MAX_BYTES, max_pages: 5 }],
  ]) {
    reply = broken;
    const [, body] = await ask();
    assert.equal(body.available, false, JSON.stringify(broken));
  }
});

test("a document reaches the service unchanged, and only known fields come back", async (t) => {
  const seen = [];
  const { base } = await startWeb(t, {
    onCall: (req, res, body) => {
      seen.push([req.method, req.url, req.headers["content-type"], body]);
      return answer(res, 200, { ...READING, text: "the whole page", trace: "internal" });
    },
  });
  const resp = await check(base, { headers: { "Content-Type": "application/pdf; x=1" } });
  assert.equal(resp.status, 200);
  assert.equal(resp.headers.get("cache-control"), "no-store");
  assert.deepEqual(await resp.json(), SHOWN_READING);
  assert.deepEqual(seen, [["POST", "/v1/documents/check?language=ar", "application/pdf", PDF]]);

  await check(base, { language: "xx%26a=b" });
  assert.equal(seen[1][1], "/v1/documents/check?language=en");
});

test("a Word file and a text go through, but not from a page of another site", async (t) => {
  const { base, calls } = await startWeb(t, { onCall: (_req, res) => answer(res, 200, READING) });
  const word = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  for (const type of [word, "text/plain"]) {
    const own = await check(base, { headers: { "Content-Type": type, Origin: base } });
    assert.equal(own.status, 200, type);
    // A browser sends plain text to another site without asking that site first.
    const foreign = { "Content-Type": type, Origin: "https://example.invalid" };
    const refused = await check(base, { headers: foreign });
    assert.equal(refused.status, 403, type);
    assert.deepEqual(await refused.json(), { error: "ORIGIN_MISMATCH_BFF_DOCUMENT_FORBIDDEN" });
  }
  assert.equal(calls.length, 2);
});

test("each answer names the version of the page that the server has now", async (t) => {
  const { base } = await startWeb(t, { onCall: (_req, res) => answer(res, 200, READING) });
  const page = await fetch(`${base}/en`);
  const version = page.headers.get("x-ssra-page-version");
  assert.match(version, /^[0-9a-f]{12}$/);
  assert.ok((await page.text()).includes(`const PAGE_VERSION = "${version}";`));
  const probe = await fetch(`${base}/sw.js`, { method: "HEAD" });
  assert.equal(probe.headers.get("x-ssra-page-version"), version);
  assert.equal((await check(base)).headers.get("x-ssra-page-version"), version);
});

test("a document that may not be sent is refused here and takes no token", async (t) => {
  const { base, calls } = await startWeb(t, {
    env: { SSRA_LIMIT_DOCUMENTS_BURST: "1", SSRA_LIMIT_DOCUMENTS_PER_MINUTE: "1" },
    onCall: (_req, res) => answer(res, 200, READING),
  });
  for (const type of ["text/html", "image/svg+xml", "application/json", "application/pdfx", ""]) {
    const resp = await check(base, { headers: { "Content-Type": type } });
    assert.equal(resp.status, 415, type);
    assert.deepEqual(await resp.json(), { error: "BFF_DOCUMENT_UNSUPPORTED_MEDIA_TYPE" });
  }
  const foreign = await check(base, { headers: { "Sec-Fetch-Site": "cross-site" } });
  assert.equal(foreign.status, 403);
  assert.deepEqual(await foreign.json(), { error: "BFF_DOCUMENT_CROSS_SITE_FORBIDDEN" });

  const tooLarge = await check(base, { body: Buffer.alloc(MAX_BYTES + 1) });
  assert.equal(tooLarge.status, 413);
  assert.deepEqual(await tooLarge.json(), {
    error: "BFF_DOCUMENT_NOT_READ",
    reason: "too_large",
  });
  assert.deepEqual(calls, []);

  const largest = await check(base, { body: Buffer.alloc(MAX_BYTES) });
  assert.equal(largest.status, 200, "the limit itself is allowed");
  for (const [route, method] of [
    ["capability", "POST"],
    ["check", "GET"],
  ]) {
    const resp = await fetch(`${base}/api/documents/${route}`, { method });
    assert.equal(resp.status, 405, route);
  }
});

test("the size is counted while a body without a stated length arrives", async (t) => {
  const { base, calls } = await startWeb(t, { onCall: (_req, res) => answer(res, 200, READING) });
  let sent = 0;
  const megabytes = (most) =>
    new ReadableStream({
      pull(controller) {
        if (sent >= most) return controller.close();
        sent += 1;
        controller.enqueue(new Uint8Array(1024 * 1024));
      },
    });
  const upload = (most) => {
    sent = 0;
    return check(base, {
      body: megabytes(most),
      duplex: "half",
      signal: AbortSignal.timeout(10_000),
    });
  };
  assert.equal((await upload(2)).status, 200, "a small body without a stated length is taken");
  assert.equal(calls.length, 1);

  // The server answers and closes while the client still sends, so the client may see only the end.
  const status = await upload(Number.POSITIVE_INFINITY).then(
    (resp) => resp.status,
    (error) => error.cause?.code ?? error.name,
  );
  assert.ok([413, "ECONNRESET", "EPIPE", "UND_ERR_SOCKET"].includes(status), String(status));
  assert.ok(sent > MAX_BYTES / 1024 / 1024 && sent < 40, `${sent} megabytes were taken`);
  assert.equal(calls.length, 1);
  assert.equal((await upload(2)).status, 200, "the server still works");
});

test("an error passes on a known word and never the text of the service", async (t) => {
  let reply;
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_DOCUMENTS_BURST: "100" },
    onCall: (_req, res) => answer(res, ...reply),
  });
  const detail = "Traceback in /srv/reader";
  for (const [given, status, body] of [
    [[422, { reason: "malware_found", detail }], 422, { reason: "malware_found" }],
    [[413, { reason: "too_large", detail }], 413, { reason: "too_large" }],
    [[504, { reason: "time_limit_exceeded" }], 504, { reason: "time_limit_exceeded" }],
    [[503, { reason: "not_approved", detail }], 503, {}],
    [[422, { reason: "<script>", detail }], 422, {}],
    [[422, { reason: ["malware_found"] }], 422, {}],
    [[422, "not json"], 422, {}],
    [[500, { reason: "malware_found", detail }], 502, {}],
    [[401, { detail }], 502, {}],
    [[200, { ...READING, kept: true }], 502, {}],
    [[200, { ...READING, fields: "none" }], 502, {}],
    [[200, { ...READING, legibility: ["legible"] }], 502, {}],
    [[200, { ...READING, fields: [{ ...READING.fields[0], value: null }] }], 502, {}],
    [[200, "<html>"], 502, {}],
  ]) {
    reply = given;
    const resp = await check(base);
    assert.equal(resp.status, status, JSON.stringify(given));
    assert.equal(resp.headers.get("cache-control"), "no-store");
    assert.deepEqual(await resp.json(), { error: "BFF_DOCUMENT_NOT_READ", ...body });
  }
  reply = [503, { reason: "busy" }, { "Retry-After": "10" }];
  const busy = await check(base);
  assert.equal(busy.headers.get("retry-after"), "10");
  assert.equal((await busy.json()).reason, "busy");
});

test("a word that is new or malformed never hides a value", async (t) => {
  const field = {
    ...READING.fields[0],
    name: "New Name",
    status: "NEW",
    doubts: ["brand_new", "<b>", 7],
  };
  const { base } = await startWeb(t, {
    onCall: (_req, res) => answer(res, 200, { ...READING, advice: ["No!"], fields: [field] }),
  });
  const shown = await (await check(base)).json();
  assert.deepEqual(shown.advice, ["other"]);
  assert.deepEqual(shown.fields, [
    {
      ...SHOWN_READING.fields[0],
      name: "other",
      status: "other",
      doubts: ["brand_new", "other", "other"],
    },
  ]);
});

test("a sealed text that is missing or malformed leaves the reading without one", async (t) => {
  let sealed_text;
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_DOCUMENTS_BURST: "100" },
    onCall: (_req, res) => answer(res, 200, { ...READING, sealed_text }),
  });
  for (sealed_text of [undefined, null, "", "<b>", "a b", 7, ["YQ"], "a".repeat(300_001)]) {
    const reading = await (await check(base)).json();
    assert.equal(reading.sealed_text, null, String(sealed_text).slice(0, 20));
    assert.equal(reading.fields.length, 1);
  }
  sealed_text = "a".repeat(300_000);
  assert.equal((await (await check(base)).json()).sealed_text, sealed_text);
});

/** The fixed words of an enum in the Python code, which the service sends and the page explains. */
function wordsOf(file, name) {
  const source = readFileSync(new URL(`../../../${file}`, import.meta.url), "utf8");
  const [, body] = source.split(new RegExp(`^class ${name}\\(StrEnum\\):$`, "m"));
  const words = [...body.split(/^\S/m)[0].matchAll(/^ {4}[A-Z_]+ = "([a-z_]+)"$/gm)];
  assert.ok(words.length > 2, `${name} in ${file}`);
  return words.map(([, word]) => word);
}

test("the page has a text in each language for every word of the service", async (t) => {
  const { base } = await startWeb(t);
  const html = await (await fetch(`${base}/en`)).text();
  const [, literal] = /const LOCALE_UI_STRINGS = (\{[\s\S]*?\n\});\nconst /.exec(html) ?? [];
  const languages = vm.runInNewContext(`(${literal})`);
  const library = "libs/ssra_documents/src/ssra_documents";
  // The page sends no such key, and it names the type that it has found in the file itself.
  const neverShown = new Set(["idempotency_key_not_supported", "kind_differs_from_content_type"]);
  const domain = "services/api/src/ssra_api/documents/domain/__init__.py";
  const refusals = wordsOf(domain, "Refusal").filter((word) => !neverShown.has(word));
  const expected = {
    doubts: wordsOf(`${library}/numbers.py`, "Doubt"),
    advice: wordsOf(`${library}/legibility.py`, "Advice"),
    legibility: wordsOf(`${library}/legibility.py`, "Legibility"),
    names: wordsOf(`${library}/fields.py`, "FieldName"),
    problems: refusals,
  };
  const shape = (texts) =>
    Object.entries(texts).flatMap(([key, text]) =>
      typeof text === "string" ? [key] : Object.keys(text).map((word) => `${key}.${word}`),
    );
  assert.deepEqual(Object.keys(languages), ["en", "pga", "ar"]);
  for (const [language, { docRead }] of Object.entries(languages)) {
    for (const [group, words] of Object.entries(expected)) {
      const missing = words.filter((word) => !docRead[group][word]);
      assert.deepEqual(missing, [], `${language} ${group}`);
    }
    assert.deepEqual(shape(docRead), shape(languages.en.docRead), language);
  }
  // The web server lets each of these words through.
  let reason;
  const api = await startWeb(t, {
    env: { SSRA_LIMIT_DOCUMENTS_BURST: "100" },
    onCall: (_req, res) => answer(res, 503, { reason }),
  });
  for (reason of refusals) assert.equal((await (await check(api.base)).json()).reason, reason);
});

test("documents have a limit for each client and a limit for all", async (t) => {
  const held = [];
  const { base } = await startWeb(t, {
    onCall: (_req, res) => {
      held.push(res);
      return true;
    },
  });
  const open = [check(base), check(base)];
  await until(() => held.length === 2);
  const busy = await check(base);
  assert.equal(busy.status, 429);
  assert.deepEqual(await busy.json(), { error: "BFF_BUSY" });
  assert.match(busy.headers.get("retry-after") ?? "", /^[1-9]\d*$/);

  for (const res of held.splice(0)) answer(res, 200, READING);
  for (const resp of await Promise.all(open)) assert.equal(resp.status, 200);
  const third = check(base);
  await until(() => held.length === 1);
  answer(held[0], 200, READING);
  assert.equal((await third).status, 200, "to be told to wait takes no token");
  const limited = await check(base);
  assert.equal(limited.status, 429);
  assert.deepEqual(await limited.json(), { error: "BFF_RATE_LIMITED" });
  assert.ok(Number(limited.headers.get("retry-after")) > 1);
});

test("a visitor who leaves stops the reading and frees the place", async (t) => {
  const held = [];
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_DOCUMENTS_BURST: "100" },
    onCall: (_req, res) => {
      held.push(res);
      return true;
    },
  });
  for (let round = 1; round <= 3; round += 1) {
    const visitor = new AbortController();
    const left = assert.rejects(check(base, { signal: visitor.signal }));
    await until(() => held.length === round);
    visitor.abort();
    await left;
    await until(() => held.at(-1).destroyed);
  }
});
