import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import http from "node:http";
import net from "node:net";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const SERVER = fileURLToPath(new URL("../server.js", import.meta.url));

async function freePort() {
  const probe = net.createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const { port } = probe.address();
  probe.close();
  await once(probe, "close");
  return port;
}

/** A real web server before a synthetic runtime and core API; `onCall` may answer a call in its own way. */
async function startWeb(t, { env = {}, onCall } = {}) {
  const calls = [];
  const runtime = http.createServer(async (req, res) => {
    for await (const _chunk of req);
    calls.push(req.url);
    if (onCall?.(req, res)) return;
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ status: "ok", answer: { segments: [{ text: "synthetic" }] } }));
  });
  runtime.listen(0, "127.0.0.1");
  await once(runtime, "listening");
  t.after(() => {
    runtime.closeAllConnections();
    runtime.close();
  });
  const port = await freePort();
  const cleanEnv = Object.fromEntries(
    Object.entries(process.env).filter(([name]) => !/^(SSRA_|SPACE_)/.test(name)),
  );
  const child = spawn(process.execPath, [SERVER], {
    env: {
      ...cleanEnv,
      HOSTNAME: "127.0.0.1",
      PORT: String(port),
      INTERNAL_RUNTIME_URL: `http://127.0.0.1:${runtime.address().port}`,
      INTERNAL_API_URL: `http://127.0.0.1:${runtime.address().port}`,
      ...env,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  t.after(() => child.kill("SIGKILL"));
  const log = [];
  child.stderr.on("data", (chunk) => log.push(String(chunk)));
  await once(child.stdout, "data");
  return { base: `http://127.0.0.1:${port}`, calls, log };
}

const QUESTION = { message: "synthetic question" };
const FORGET = { thread_ids: ["thr_web_synthetic"] };
const TURN_ROUTES = [
  ["/api/turns", QUESTION],
  ["/api/chat/stream", QUESTION],
  ["/api/conversations/forget", FORGET],
];

function post(url, { body = QUESTION, headers = {}, signal } = {}) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
    signal,
  });
}

/** Like `post`, but sends `Sec-Fetch-Mode` as given, which Node's fetch does not. */
async function rawPost(url, { headers = {}, body = "" } = {}) {
  const req = http.request(url, { method: "POST", headers, signal: AbortSignal.timeout(5_000) });
  if (body === null) req.flushHeaders();
  else req.end(body);
  const [res] = await once(req, "response");
  let text = "";
  for await (const chunk of res.setEncoding("utf-8")) text += chunk;
  req.destroy();
  return { status: res.statusCode, headers: res.headers, text };
}

/** Tells whether the only slot for turns is taken. */
function slotProbe(base) {
  const isBusy = async () => {
    const resp = await post(`${base}/api/turns`);
    const body = await resp.json();
    if (resp.status !== 429) return false;
    assert.deepEqual(body, { error: "BFF_BUSY" });
    assert.match(resp.headers.get("retry-after") ?? "", /^[1-9]\d*$/);
    return true;
  };
  const expectFreed = async () => {
    for (let i = 0; i < 20 && (await isBusy()); i += 1) await sleep(50);
    assert.equal(await isBusy(), false);
  };
  return { isBusy, expectFreed };
}

async function until(condition) {
  for (let i = 0; i < 100 && !condition(); i += 1) await sleep(50);
  assert.ok(condition(), String(condition));
}

test("400 quick turns from one client: some are answered, most are told when to return", async (t) => {
  const { base, calls } = await startWeb(t);
  const statuses = [];
  for (let batch = 0; batch < 40; batch += 1) {
    const responses = await Promise.all(
      Array.from({ length: 10 }, () => post(`${base}/api/turns`)),
    );
    for (const resp of responses) {
      statuses.push(resp.status);
      const body = await resp.json();
      if (resp.status !== 429) continue;
      assert.match(resp.headers.get("retry-after") ?? "", /^[1-9]\d*$/);
      assert.match(resp.headers.get("content-type") ?? "", /^application\/json/);
      assert.ok(["BFF_RATE_LIMITED", "BFF_BUSY"].includes(body.error), body.error);
    }
  }
  const ok = statuses.filter((status) => status === 200).length;
  const limited = statuses.filter((status) => status === 429).length;
  assert.equal(ok + limited, 400);
  assert.ok(ok >= 20, `only ${ok} were answered`);
  assert.ok(limited > 200, `only ${limited} were turned away`);
  assert.equal(calls.length, ok, "a refused turn never reaches the runtime");
});

test("three tabs that ask every two seconds are never turned away", async (t) => {
  const { base } = await startWeb(t);
  for (let round = 0; round < 4; round += 1) {
    const responses = await Promise.all([1, 2, 3].map(() => post(`${base}/api/turns`)));
    assert.deepEqual(
      responses.map((resp) => resp.status),
      [200, 200, 200],
    );
    if (round < 3) await sleep(2_000);
  }
});

test("turn routes accept only JSON and refuse a cross-site browser request", async (t) => {
  const { base, calls } = await startWeb(t);
  for (const [route, body] of TURN_ROUTES) {
    const plain = await post(base + route, { body, headers: { "Content-Type": "text/plain" } });
    assert.equal(plain.status, 415, route);
    assert.deepEqual(await plain.json(), { error: "BFF_TURN_UNSUPPORTED_MEDIA_TYPE" });
    // Node's fetch sets Sec-Fetch-Mode itself but passes Sec-Fetch-Site on as given.
    const foreign = await post(base + route, { body, headers: { "Sec-Fetch-Site": "cross-site" } });
    assert.equal(foreign.status, 403, route);
    assert.deepEqual(await foreign.json(), { error: "BFF_TURN_CROSS_SITE_FORBIDDEN" });
  }
  assert.deepEqual(calls, []);
  const sameOrigin = {
    "Content-Type": "application/json; charset=utf-8",
    "Sec-Fetch-Site": "same-origin",
  };
  for (const [route, body] of TURN_ROUTES) {
    for (const headers of [{}, { Origin: base }, sameOrigin]) {
      const resp = await post(base + route, { body, headers });
      assert.equal(resp.status, 200, `${route} ${JSON.stringify(headers)}`);
      await resp.text();
    }
  }
});

test("the page's scripts parse and carry the message in every reviewed language", async (t) => {
  const { base } = await startWeb(t);
  const html = await (await fetch(`${base}/en`)).text();
  const scripts = [...html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g)].map(([, js]) => js);
  assert.ok(scripts.length > 0);
  for (const js of scripts) new vm.Script(js);
  assert.equal(html.match(/tooManyQuestions: "/g)?.length, 3);
});

test("voice, sign-in and forget have limits of their own", async (t) => {
  const { base } = await startWeb(t, {
    env: {
      SSRA_RUNTIME_MODE: "reference",
      SSRA_LIMIT_TURNS_BURST: "1",
      SSRA_LIMIT_VOICE_BURST: "3",
      SSRA_LIMIT_VOICE_PER_MINUTE: "1",
      SSRA_LIMIT_SIGN_IN_BURST: "3",
      SSRA_LIMIT_SIGN_IN_PER_MINUTE: "1",
      SSRA_LIMIT_FORGET_BURST: "3",
      SSRA_LIMIT_FORGET_PER_MINUTE: "1",
    },
  });
  const realm = "/realms/ssra/protocol/openid-connect";
  for (const [routes, body] of [
    [["/api/voice/tts", "/api/voice/asr", "/api/voice/receptionist/turn", "/api/voice/tts"], {}],
    [Array(4).fill("/api/conversations/forget"), FORGET],
    [[`${realm}/token`, `${realm}/session-exchange`, "/signin", "/signup"], {}],
  ]) {
    const responses = [];
    for (const route of routes) responses.push(await post(base + route, { body }));
    const statuses = responses.map((resp) => resp.status);
    assert.ok(!statuses.slice(0, 3).includes(429), `${routes[0]}: ${statuses}`);
    assert.equal(statuses[3], 429, routes[0]);
    assert.deepEqual(await responses[3].json(), { error: "BFF_RATE_LIMITED" });
    assert.ok(Number(responses[3].headers.get("retry-after")) > 1);
  }
  const signOut = await post(`${base}${realm}/logout`, { body: {} });
  assert.notEqual(signOut.status, 429, "signing out is never limited");
});

test("feedback and forget draw from one limit, and refused feedback is not read", async (t) => {
  const { base, calls } = await startWeb(t, {
    env: { SSRA_LIMIT_FORGET_BURST: "2", SSRA_LIMIT_FORGET_PER_MINUTE: "1" },
  });
  const feedback = `${base}/v1/analytics/feedback`;
  assert.equal((await post(feedback, { body: {} })).status, 200);
  assert.equal((await post(`${base}/api/conversations/forget`, { body: FORGET })).status, 200);
  assert.deepEqual(calls, ["/v1/analytics/feedback", "/v1/conversations/forget"]);

  // The body is announced but never sent, so an answer proves that the server did not wait for it.
  const refused = await rawPost(feedback, {
    headers: { "Content-Type": "application/json", "Content-Length": "100" },
    body: null,
  });
  assert.equal(refused.status, 429);
  assert.deepEqual(JSON.parse(refused.text), { error: "BFF_RATE_LIMITED" });
  assert.ok(Number(refused.headers["retry-after"]) > 1);
  assert.equal((await post(`${base}/api/conversations/forget`, { body: FORGET })).status, 429);
  assert.equal(calls.length, 2);

  assert.equal((await fetch(feedback, { method: "OPTIONS" })).status, 204);
  assert.equal((await fetch(feedback)).status, 403);
  assert.equal((await post(`${base}/v1/turns`)).status, 403);
});

test("feedback accepts only JSON from this site, and a refusal takes no token", async (t) => {
  const { base, calls } = await startWeb(t, {
    env: { SSRA_LIMIT_FORGET_BURST: "1", SSRA_LIMIT_FORGET_PER_MINUTE: "1" },
  });
  const feedback = `${base}/v1/analytics/feedback`;
  const plain = await post(feedback, { headers: { "Content-Type": "text/plain" } });
  assert.equal(plain.status, 415);
  assert.deepEqual(await plain.json(), { error: "BFF_FEEDBACK_UNSUPPORTED_MEDIA_TYPE" });
  const foreign = await post(feedback, { headers: { "Sec-Fetch-Site": "cross-site" } });
  assert.equal(foreign.status, 403);
  assert.deepEqual(await foreign.json(), { error: "BFF_FEEDBACK_CROSS_SITE_FORBIDDEN" });
  assert.deepEqual(calls, []);
  const own = await post(feedback, { headers: { "Sec-Fetch-Site": "same-origin" } });
  assert.equal(own.status, 200);
});

test("forget and feedback share 8 open calls, apart from those of turns", async (t) => {
  const held = [];
  let holds = (req) => req.url !== "/v1/turns" && held.length < 8;
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_CONCURRENT_CALLS: "1", SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT: "1" },
    onCall: (req, res) => {
      if (!holds(req)) return false;
      held.push(res);
      return true;
    },
  });
  // SSRA_TRUSTED_PROXY_HOPS is not set, so these requests have no bucket.
  const headers = { "X-Forwarded-For": "203.0.113.9" };
  const forget = () => post(`${base}/api/conversations/forget`, { body: FORGET, headers });
  const feedback = () => post(`${base}/v1/analytics/feedback`, { headers });
  const turn = () => post(`${base}/api/turns`, { headers });

  const open = [forget, feedback, forget, feedback, forget, feedback, forget, feedback].map(
    (send) => send(),
  );
  await until(() => held.length === 8);
  for (const send of [forget, feedback]) {
    const refused = await send();
    assert.equal(refused.status, 429);
    assert.deepEqual(await refused.json(), { error: "BFF_BUSY" });
    assert.match(refused.headers.get("retry-after") ?? "", /^[1-9]\d*$/);
  }
  assert.equal((await turn()).status, 200, "full deletions do not block a turn");

  holds = () => false;
  for (const res of held) res.end("{}");
  for (const resp of await Promise.all(open)) assert.equal(resp.status, 200);
  held.length = 0;

  holds = (req) => req.url === "/v1/turns";
  const openTurn = turn();
  await until(() => held.length === 1);
  assert.equal((await turn()).status, 429);
  assert.equal((await forget()).status, 200, "a full chat does not block a deletion");
  assert.equal((await feedback()).status, 200);
  held[0].end("{}");
  assert.equal((await openTurn).status, 200);
});

test("a request that a sign-in route refuses as foreign takes no token", async (t) => {
  const { base } = await startWeb(t, {
    env: {
      SSRA_RUNTIME_MODE: "reference",
      SSRA_LIMIT_SIGN_IN_BURST: "3",
      SSRA_LIMIT_SIGN_IN_PER_MINUTE: "1",
    },
  });
  const realm = "/realms/ssra/protocol/openid-connect";
  const crossSite = { "Sec-Fetch-Site": "cross-site" };
  const otherOrigin = { Origin: "https://other.example" };
  const sisterSite = { "Sec-Fetch-Site": "same-site", ...otherOrigin };
  for (const [route, headers, error] of [
    ["/signin", crossSite, "CROSS_SITE_AUTH_FORBIDDEN"],
    ["/signup", crossSite, "CROSS_SITE_AUTH_FORBIDDEN"],
    ["/signin", otherOrigin, "ORIGIN_MISMATCH_AUTH_FORBIDDEN"],
    [`${realm}/session-exchange`, crossSite, "CROSS_SITE_SESSION_EXCHANGE_FORBIDDEN"],
    [`${realm}/auth`, crossSite, "CROSS_SITE_AUTH_FORBIDDEN"],
    [`${realm}/registrations`, crossSite, "CROSS_SITE_AUTH_FORBIDDEN"],
    [`${realm}/token`, crossSite, "CROSS_SITE_AUTH_FORBIDDEN"],
    // An older browser sends only `Origin`, and a page on a sister domain counts as same-site.
    [`${realm}/auth`, otherOrigin, "ORIGIN_MISMATCH_AUTH_FORBIDDEN"],
    [`${realm}/registrations`, sisterSite, "ORIGIN_MISMATCH_AUTH_FORBIDDEN"],
    [`${realm}/token`, otherOrigin, "ORIGIN_MISMATCH_AUTH_FORBIDDEN"],
    [`${realm}/token`, sisterSite, "ORIGIN_MISMATCH_AUTH_FORBIDDEN"],
  ]) {
    const refused = await post(base + route, { headers });
    assert.equal(refused.status, 403, route);
    assert.deepEqual(await refused.json(), { error });
  }
  // A program sends neither header, and the page itself sends its own origin. Both take a token.
  const ownPage = { "Sec-Fetch-Site": "same-origin", Origin: base };
  for (const [route, headers] of [
    [`${realm}/auth`, ownPage],
    [`${realm}/registrations`, {}],
    [`${realm}/token`, {}],
  ]) {
    assert.equal((await post(base + route, { headers })).status, 400, route);
  }
  for (const route of [`${realm}/auth`, `${realm}/registrations`, `${realm}/token`, "/signin"]) {
    assert.equal((await post(base + route)).status, 429, route);
  }
});

test("a person over the sign-in limit gets a page, a program gets JSON", async (t) => {
  const { base } = await startWeb(t, {
    env: {
      SSRA_RUNTIME_MODE: "reference",
      SSRA_LIMIT_SIGN_IN_BURST: "1",
      SSRA_LIMIT_SIGN_IN_PER_MINUTE: "1",
    },
  });
  const realm = "/realms/ssra/protocol/openid-connect";
  await rawPost(`${base}/signin`);
  const form = { "Content-Type": "application/x-www-form-urlencoded", Accept: "text/html,*/*" };
  for (const [route, headers] of [
    ["/signin?next=synthetic-echo", { "Sec-Fetch-Mode": "navigate" }],
    ["/signup", form],
    [`${realm}/auth`, { ...form, "Sec-Fetch-Mode": "navigate" }],
    [`${realm}/registrations`, form],
  ]) {
    const page = await rawPost(base + route, { headers, body: "username=synthetic-echo" });
    assert.equal(page.status, 429, route);
    assert.equal(page.headers["content-type"], "text/html; charset=utf-8");
    assert.equal(page.headers["cache-control"], "no-store");
    const seconds = page.headers["retry-after"];
    assert.ok(Number(seconds) > 1);
    const nonce = page.headers["x-nonce"];
    assert.ok(page.headers["content-security-policy"].includes(`'nonce-${nonce}'`));
    assert.ok(page.text.includes(`<style nonce="${nonce}">`));
    assert.match(page.text, /<html lang="en"/);
    assert.match(page.text, /<title>[^<]+<\/title>/);
    assert.equal(page.text.match(/<h1>/g)?.length, 1);
    assert.ok(page.text.includes(`Wait ${seconds} seconds`));
    assert.match(page.text, /<a href="\/signin">/);
    assert.doesNotMatch(page.text, /<script|synthetic-echo/);
  }
  for (const [route, headers] of [
    ["/signin", { ...form, "Sec-Fetch-Mode": "cors" }],
    ["/signin", { Accept: "*/*" }],
    [`${realm}/token`, { Accept: "application/json" }],
    [`${realm}/session-exchange`, {}],
  ]) {
    const answer = await rawPost(base + route, { headers });
    assert.equal(answer.status, 429, route);
    assert.equal(answer.headers["content-type"], "application/json");
    assert.deepEqual(JSON.parse(answer.text), { error: "BFF_RATE_LIMITED" });
  }
});

test("a streaming turn holds its slot until it ends or its reader leaves", async (t) => {
  const open = [];
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_CONCURRENT_CALLS: "1" },
    onCall: (req, res) => {
      if (req.url !== "/v1/agui/stream") return false;
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write("event: agui\ndata: {}\n\n");
      open.push(res);
      return true;
    },
  });
  const { isBusy, expectFreed } = slotProbe(base);

  const finished = await post(`${base}/api/chat/stream`);
  assert.equal(await isBusy(), true);
  assert.equal((await post(`${base}/api/voice/tts`, { body: {} })).status, 429);
  open.at(-1).end();
  await finished.text();
  await expectFreed();

  const reader = new AbortController();
  await post(`${base}/api/chat/stream`, { signal: reader.signal });
  assert.equal(await isBusy(), true);
  reader.abort();
  await expectFreed();
});

test("a stream left before the runtime has answered keeps its slot until the answer", async (t) => {
  const waiting = [];
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_CONCURRENT_CALLS: "1" },
    onCall: (req, res) => {
      if (req.url !== "/v1/agui/stream") return false;
      waiting.push(res);
      return true;
    },
  });
  const { isBusy, expectFreed } = slotProbe(base);
  const askAndLeave = async () => {
    const callsBefore = waiting.length;
    const reader = new AbortController();
    const left = assert.rejects(post(`${base}/api/chat/stream`, { signal: reader.signal }));
    await until(() => waiting.length > callsBefore);
    reader.abort();
    await left;
    for (let i = 0; i < 5; i += 1) {
      await sleep(50);
      assert.equal(await isBusy(), true, "the runtime still works on the turn");
    }
    return waiting.at(-1);
  };

  const answered = await askAndLeave();
  answered.writeHead(200, { "Content-Type": "text/event-stream" });
  answered.write("event: agui\ndata: {}\n\n");
  await expectFreed();
  await until(() => answered.destroyed);

  const failed = await askAndLeave();
  failed.destroy();
  await expectFreed();
});

test("a stream left without an answer keeps its slot for 15 s after its body arrived", async (t) => {
  let hasReachedRuntime = false;
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_CONCURRENT_CALLS: "1" },
    onCall: (req) => {
      if (req.url !== "/v1/agui/stream") return false;
      hasReachedRuntime = true;
      return true;
    },
  });
  const { isBusy, expectFreed } = slotProbe(base);
  const body = JSON.stringify(QUESTION);
  const slow = http.request(`${base}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "Content-Length": body.length },
  });
  slow.on("error", () => {});
  slow.write(body.slice(0, 5));
  await sleep(4_000);
  slow.end(body.slice(5));
  await until(() => hasReachedRuntime);
  slow.destroy();
  await sleep(13_000);
  assert.equal(await isBusy(), true, "a slowly sent body does not shorten the wait");
  await sleep(2_500);
  await expectFreed();
});

test("a slot is given back after errors of the runtime and of the request", async (t) => {
  let isBroken = true;
  const { base } = await startWeb(t, {
    env: { SSRA_LIMIT_CONCURRENT_CALLS: "1" },
    onCall: (req) => {
      if (isBroken) req.socket.destroy();
      return isBroken;
    },
  });
  for (const route of ["/api/turns", "/api/chat/stream", "/api/voice/tts"]) {
    isBroken = true;
    assert.equal((await post(base + route)).status, 502, route);
    assert.equal((await post(base + route, { body: "{" })).status, 400, route);
    isBroken = false;
    assert.equal((await post(base + route)).status, 200, route);
  }
});

test("behind one trusted proxy the last forwarded entry is the client", async (t) => {
  const { base, log } = await startWeb(t, {
    env: {
      SSRA_TRUSTED_PROXY_HOPS: "1",
      SSRA_LIMIT_TURNS_BURST: "2",
      SSRA_LIMIT_TURNS_PER_MINUTE: "1",
    },
  });
  const ask = async (forwardedFor) =>
    (await post(`${base}/api/turns`, { headers: { "X-Forwarded-For": forwardedFor } })).status;
  assert.equal(await ask("6.6.6.6, 10.0.0.7"), 200);
  assert.equal(await ask("7.7.7.7, 10.0.0.7"), 200);
  assert.equal(await ask("8.8.8.8, 10.0.0.7"), 429);
  assert.equal(await ask("8.8.8.8, 10.0.0.8"), 200);
  assert.deepEqual(log, []);
});

test("behind an undeclared proxy visitors do not use up each other's turns", async (t) => {
  const { base, log } = await startWeb(t, { env: { SSRA_LIMIT_TURNS_BURST: "1" } });
  const headers = { "X-Forwarded-For": "203.0.113.9, 10.0.0.7" };
  for (let i = 0; i < 5; i += 1) {
    assert.equal((await post(`${base}/api/turns`, { headers })).status, 200);
  }
  await sleep(50);
  assert.equal(log.join("").match(/SSRA_TRUSTED_PROXY_HOPS/g)?.length, 1);
  assert.doesNotMatch(log.join(""), /203\.0\.113|10\.0\.0/);
});
