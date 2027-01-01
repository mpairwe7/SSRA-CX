import assert from "node:assert/strict";
import crypto from "node:crypto";
import { once } from "node:events";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { startWeb } from "./web-server.mjs";

// Synthetic accounts of this test. The password exists only while the test runs.
const PASSWORD = crypto.randomBytes(12).toString("hex");
const ROLES = ["ssra_admin", "ssra_auditor", "ssra_staff", "verified_taxpayer"];
const OPEN = {
  available: true,
  closed_because: null,
  malware_scan: "not_performed",
  max_bytes: 9,
  max_pages: 5,
  media_types: ["application/pdf"],
  languages: ["en"],
};

function accountsFile(t) {
  const folder = mkdtempSync(path.join(tmpdir(), "ssra-switches-"));
  t.after(() => rmSync(folder, { recursive: true }));
  const accounts = ROLES.map((role) => {
    const scryptSalt = crypto.randomBytes(8).toString("hex");
    const email = `${role}@test.invalid`;
    return {
      role,
      email,
      username: email,
      aliases: [email],
      displayName: `Test ${role}`,
      roleLabel: role,
      staffId: `test_${role}`,
      officeCode: "TEST",
      initials: "T",
      landingPath: "/admin",
      emailVerified: true,
      scryptSalt,
      scryptHex: crypto.scryptSync(PASSWORD, `ssra-kc-salt-v2:${scryptSalt}`, 32).toString("hex"),
    };
  });
  const file = path.join(folder, "accounts.json");
  writeFileSync(file, JSON.stringify(accounts));
  return file;
}

async function start(t, { capability = OPEN, env = {} } = {}) {
  const web = await startWeb(t, {
    env: {
      SSRA_RUNTIME_MODE: "reference",
      SSRA_KEYCLOAK_USERS_FILE: accountsFile(t),
      ...env,
    },
    onCall: (req, res) => {
      if (!req.url.startsWith("/v1/documents/capability")) return false;
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify(capability));
      return true;
    },
  });
  const signIn = async (role) => {
    const resp = await fetch(`${web.base}/signin`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ username: `${role}@test.invalid`, password: PASSWORD }),
    });
    assert.equal(resp.status, 200, role);
    return resp.headers
      .getSetCookie()
      .map((cookie) => cookie.split(";")[0])
      .join("; ");
  };
  const ask = (cookie, change, headers = {}) =>
    fetch(`${web.base}/api/admin/document-switches`, {
      method: change === undefined ? "GET" : "POST",
      headers: {
        ...(cookie ? { Cookie: cookie } : {}),
        ...(change === undefined ? {} : { "Content-Type": "application/json" }),
        ...headers,
      },
      body: change === undefined ? undefined : JSON.stringify(change),
    });
  const capabilityNow = async () => (await fetch(`${web.base}/api/documents/capability`)).json();
  const check = () =>
    fetch(`${web.base}/api/documents/check?language=en`, {
      method: "POST",
      headers: { "Content-Type": "application/pdf" },
      body: "%PDF-1.7 synthetic",
    });
  const askFile = () =>
    fetch(`${web.base}/api/documents/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: "What is in this file?", language: "en", files: ["YQ"] }),
    });
  return { ...web, signIn, ask, capabilityNow, check, askFile };
}

test("an admin switches reading off and on, and the server obeys at once", async (t) => {
  const { signIn, ask, capabilityNow, check, askFile, calls, log } = await start(t);
  const admin = await signIn("ssra_admin");
  const first = await (await ask(admin)).json();
  assert.deepEqual(
    first.switches.map(({ name, on, changed_at }) => [name, on, changed_at]),
    [
      ["attachments", true, null],
      ["reading", true, null],
    ],
  );
  assert.equal(first.can_change, true);
  assert.equal(first.deployment.available, true);
  assert.ok(Math.abs(Date.parse(first.observed_at) - Date.now()) < 10_000);

  const off = await ask(admin, { name: "reading", on: false });
  assert.equal(off.headers.get("cache-control"), "no-store");
  const [, reading] = (await off.json()).switches;
  assert.equal(reading.on, false);
  assert.equal(reading.changed_by, "Test ssra_admin");
  assert.deepEqual(await capabilityNow(), {
    available: false,
    closed_because: "switched_off",
    attachments: true,
  });
  for (const refused of [await check(), await askFile()]) {
    assert.equal(refused.status, 503);
    assert.equal((await refused.json()).reason, "reading_unavailable");
  }
  assert.ok(!calls.some((url) => /^\/v1\/documents\/(check|ask)/.test(url)));
  const [line] = log.join("").match(/\{.*document_switch_changed.*\}/);
  const { at, ...entry } = JSON.parse(line);
  assert.deepEqual(entry, {
    event: "document_switch_changed",
    switch: "reading",
    on: false,
    staff_id: "test_ssra_admin",
  });
  assert.ok(Date.parse(at));

  await ask(admin, { name: "reading", on: true });
  assert.equal((await capabilityNow()).available, true);
  await check();
  await askFile();
  assert.ok(calls.some((url) => url.startsWith("/v1/documents/check")));
  assert.ok(calls.includes("/v1/documents/ask"));
});

test("a document that is still on its way when reading is switched off is not passed on", async (t) => {
  const { base, signIn, ask, calls } = await start(t);
  const admin = await signIn("ssra_admin");
  const upload = http.request(`${base}/api/documents/check`, {
    method: "POST",
    headers: { "Content-Type": "application/pdf", "Content-Length": 1000 },
  });
  const answered = once(upload, "response");
  upload.write(Buffer.alloc(500));
  await sleep(200);
  await ask(admin, { name: "reading", on: false });
  upload.end(Buffer.alloc(500));
  const [resp] = await answered;
  resp.resume();
  assert.equal(resp.statusCode, 503);
  assert.ok(!calls.some((url) => url.startsWith("/v1/documents/check")));
});

test("without attachments nothing can be added and nothing is read", async (t) => {
  const { base, signIn, ask, capabilityNow, check } = await start(t);
  const addButton = async () => {
    const html = await (await fetch(`${base}/en`)).text();
    const [button] = html.match(/<button[^>]*id="composer-add-btn"[^>]*>/);
    return [/data-attachments="(\w+)"/.exec(html)[1], button.includes("is-hidden")];
  };
  assert.deepEqual(await addButton(), ["on", false]);
  await ask(await signIn("ssra_admin"), { name: "attachments", on: false });
  assert.deepEqual(await addButton(), ["off", true]);
  assert.deepEqual(await capabilityNow(), {
    available: false,
    closed_because: "switched_off",
    attachments: false,
  });
  assert.equal((await check()).status, 503);
});

test("only an admin changes a switch, and only an auditor may look besides", async (t) => {
  const { base, signIn, ask, capabilityNow } = await start(t);
  const off = { name: "reading", on: false };
  const answer = async (...args) => {
    const resp = await ask(...args);
    return [resp.status, (await resp.json()).error];
  };
  assert.deepEqual(await answer(""), [401, "STAFF_SESSION_REQUIRED"]);
  assert.deepEqual(await answer("ssra_kc_session=forged", off), [401, "STAFF_SESSION_REQUIRED"]);
  const auditor = await signIn("ssra_auditor");
  const seen = await (await ask(auditor)).json();
  assert.equal(seen.can_change, false);
  assert.deepEqual(await answer(auditor, off), [403, "ADMIN_ROLE_REQUIRED"]);
  for (const role of ["ssra_staff", "verified_taxpayer"]) {
    const cookie = await signIn(role);
    assert.deepEqual(await answer(cookie), [403, "ADMIN_ROLE_REQUIRED"]);
    assert.deepEqual(await answer(cookie, off), [403, "ADMIN_ROLE_REQUIRED"]);
  }
  const admin = await signIn("ssra_admin");
  for (const wrong of [null, [], {}, { name: "all", on: false }, { name: "reading", on: "off" }]) {
    assert.deepEqual(await answer(admin, wrong), [400, "INVALID_SWITCH"]);
  }
  const foreign = { Origin: "https://evil.example", "Sec-Fetch-Site": "cross-site" };
  assert.deepEqual(await answer(admin, off, foreign), [403, "BFF_SWITCH_CROSS_SITE_FORBIDDEN"]);
  // A page of a neighbouring address counts as foreign too.
  const neighbour = { Origin: "https://evil.example", "Sec-Fetch-Site": "same-site" };
  assert.equal((await answer(admin, off, neighbour))[0], 403);
  const form = { "Content-Type": "application/x-www-form-urlencoded" };
  assert.deepEqual(await answer(admin, off, form), [415, "BFF_SWITCH_UNSUPPORTED_MEDIA_TYPE"]);
  assert.equal(
    (await fetch(`${base}/api/admin/document-switches`, { method: "DELETE" })).status,
    405,
  );
  assert.equal((await capabilityNow()).available, true);
});

test("a switch never opens what the settings keep closed", async (t) => {
  const closed = { available: false, closed_because: "not_approved" };
  const { signIn, ask, capabilityNow } = await start(t, { capability: closed });
  const admin = await signIn("ssra_admin");
  await ask(admin, { name: "reading", on: false });
  const view = await (await ask(admin, { name: "reading", on: true })).json();
  assert.equal(view.switches[1].on, true);
  assert.deepEqual(view.deployment, closed);
  assert.deepEqual(await capabilityNow(), { ...closed, attachments: true });
});

test("the dashboard explains every reason for which reading is closed", () => {
  const read = (file) => readFileSync(new URL(`../../../${file}`, import.meta.url), "utf8");
  const [, words] = /class ClosedBecause\(StrEnum\):\n([\s\S]*?)\n\n\n/.exec(
    read("services/api/src/ssra_api/documents/domain/__init__.py"),
  );
  const reasons = [...words.matchAll(/^ {4}\w+ = "(\w+)"/gm)].map(([, word]) => word);
  assert.ok(reasons.length >= 4);
  const [, texts] = /const DOCUMENT_CLOSED_TEXTS = \{([\s\S]*?)\n {6}\};/.exec(
    read("packages/ui/ops-console.js"),
  );
  for (const reason of [...reasons, "unreachable"])
    assert.match(texts, new RegExp(`\\b${reason}: "`));
});

test("outside reference mode there is no staff sign-in here, so no switch", async (t) => {
  const { base, capabilityNow } = await startWebInProduction(t);
  for (const method of ["GET", "POST"]) {
    const resp = await fetch(`${base}/api/admin/document-switches`, {
      method,
      headers: { "Content-Type": "application/json" },
      body: method === "POST" ? '{"name":"reading","on":false}' : undefined,
    });
    assert.equal(resp.status, 403);
    assert.equal((await resp.json()).error, "STAFF_CONSOLE_REQUIRED");
  }
  assert.equal((await capabilityNow()).available, true);
});

function startWebInProduction(t) {
  return start(t, { env: { SSRA_RUNTIME_MODE: "production" } });
}
