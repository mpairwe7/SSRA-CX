import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import crypto from "node:crypto";
import { once } from "node:events";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  createDurableRevocationStore,
  createRegisteredUsersStore,
  isReferenceMode,
  verifyBackchannelLogoutJwt,
} from "../server-auth.js";

const REPO_ROOT = fileURLToPath(new URL("../../..", import.meta.url));

async function freePort() {
  const probe = net.createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const { port } = probe.address();
  probe.close();
  await once(probe, "close");
  return port;
}

/** Start a real server on a free port; resolves once it listens. */
async function startServer(t, script, env = {}) {
  const port = await freePort();
  const { SSRA_RUNTIME_MODE: _mode, SPACE_ID: _space, ...cleanEnv } = process.env;
  const child = spawn(process.execPath, [path.join(REPO_ROOT, script)], {
    env: { ...cleanEnv, HOSTNAME: "127.0.0.1", PORT: String(port), ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  t.after(() => child.kill("SIGKILL"));
  await once(child.stdout, "data");
  return { child, base: `http://127.0.0.1:${port}` };
}

function postForm(url, fields) {
  return fetch(url, { method: "POST", body: new URLSearchParams(fields), redirect: "manual" });
}

function tempDir(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ssra-auth-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("verifyBackchannelLogoutJwt rejects RFC 8725 alg-confusion and key-type mismatch (PT-04)", () => {
  const nowSec = 1_700_000_010;
  const { publicKey: edPub, privateKey: edPriv } = crypto.generateKeyPairSync("ed25519");
  const edPubPem = edPub.export({ type: "spki", format: "pem" }).toString();
  const { publicKey: ecPub, privateKey: ecPriv } = crypto.generateKeyPairSync("ec", {
    namedCurve: "prime256v1",
  });
  const ecPubPem = ecPub.export({ type: "spki", format: "pem" }).toString();
  const pldB64 = Buffer.from(
    JSON.stringify({
      jti: "jti_pt04_01",
      iss: "https://sso.ssra.gov.ss/realms/ssra",
      aud: "ssra-web-bff",
      sid: "sid_pt04_01",
      iat: nowSec,
      exp: nowSec + 300,
      events: { "http://schemas.openid.net/event/backchannel-logout": {} },
    }),
  ).toString("base64url");

  const edHdrB64 = Buffer.from(JSON.stringify({ alg: "EdDSA", typ: "logout+jwt" })).toString(
    "base64url",
  );
  const edSig = crypto
    .sign(null, Buffer.from(`${edHdrB64}.${pldB64}`, "utf8"), edPriv)
    .toString("base64url");
  assert.equal(
    verifyBackchannelLogoutJwt(`${edHdrB64}.${pldB64}.${edSig}`, {
      publicKeyPem: edPubPem,
      expectedAudience: "ssra-web-bff",
      nowSec,
    }).ok,
    true,
  );

  const esHdrB64 = Buffer.from(JSON.stringify({ alg: "ES256", typ: "logout+jwt" })).toString(
    "base64url",
  );
  const esSig = crypto
    .sign("sha256", Buffer.from(`${esHdrB64}.${pldB64}`, "utf8"), {
      key: ecPriv,
      dsaEncoding: "ieee-p1363",
    })
    .toString("base64url");
  assert.equal(
    verifyBackchannelLogoutJwt(`${esHdrB64}.${pldB64}.${esSig}`, {
      publicKeyPem: ecPubPem,
      expectedAudience: "ssra-web-bff",
      nowSec,
    }).ok,
    true,
  );

  const hmacForged = crypto
    .createHmac("sha256", ecPubPem)
    .update(`${esHdrB64}.${pldB64}`)
    .digest("base64url");
  assert.equal(
    verifyBackchannelLogoutJwt(`${esHdrB64}.${pldB64}.${hmacForged}`, {
      publicKeyPem: ecPubPem,
      expectedAudience: "ssra-web-bff",
      nowSec,
    }).ok,
    false,
  );

  assert.equal(
    verifyBackchannelLogoutJwt(`${esHdrB64}.${pldB64}.${edSig}`, {
      publicKeyPem: edPubPem,
      expectedAudience: "ssra-web-bff",
      nowSec,
    }).ok,
    false,
  );

  assert.equal(
    verifyBackchannelLogoutJwt(`${edHdrB64}.${pldB64}.${edSig}`, {
      publicKeyPem: "",
      expectedAudience: "ssra-web-bff",
      nowSec,
    }).ok,
    false,
  );
});

test("createDurableRevocationStore persists logout revocations and fails closed across replicas (PT-10)", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ssra-rev-"));
  const storePath = path.join(dir, "revocations.json");
  try {
    const replicaA = createDurableRevocationStore(storePath, { maxEntries: 2 });
    const replicaB = createDurableRevocationStore(storePath, { maxEntries: 2 });
    const nowMs = Date.now();
    assert.equal(replicaA.revoke("sid_logout_01", 120, nowMs), true);
    assert.equal(replicaB.isRevoked("sid_logout_01", nowMs + 1000), true);
    assert.equal(replicaB.isRevoked("sid_logout_01", nowMs + 121_000), false);
    assert.equal(replicaA.revoke("", 60, nowMs), false);
    assert.equal(replicaA.isRevoked("", nowMs), false);

    // consumeOnce is single-use across replicas and fails closed at capacity (no FIFO eviction)
    assert.equal(replicaA.consumeOnce("jti_01", 120, nowMs + 122_000), true);
    assert.equal(replicaB.consumeOnce("jti_01", 120, nowMs + 122_500), false);
    assert.equal(replicaB.consumeOnce("jti_02", 120, nowMs + 122_500), true);
    assert.equal(replicaA.consumeOnce("jti_03", 120, nowMs + 122_500), false);
    assert.equal(replicaB.isRevoked("jti_01", nowMs + 123_000), true);
    assert.equal(replicaA.consumeOnce("", 60, nowMs + 123_000), false);
    assert.equal(replicaA.size() >= 0, true);

    // Corrupt store file fails closed: isRevoked returns true, mutations return false
    fs.writeFileSync(storePath, "{corrupt-json", "utf8");
    assert.equal(replicaB.isRevoked("any_sid", nowMs + 123_000), true);
    assert.equal(replicaB.revoke("new_sid", 120, nowMs + 123_000), false);
    assert.equal(replicaB.consumeOnce("new_jti", 120, nowMs + 123_000), false);

    // EACCES directory error fails closed instead of treating missing search permission as ENOENT
    if (typeof process.getuid === "function" && process.getuid() !== 0) {
      const lockedDir = path.join(dir, "locked");
      fs.mkdirSync(lockedDir, { mode: 0o700 });
      const lockedPath = path.join(lockedDir, "rev.json");
      const lockedStore = createDurableRevocationStore(lockedPath, { maxEntries: 4 });
      assert.equal(lockedStore.revoke("sid_before_lock", 120, nowMs), true);
      fs.chmodSync(lockedDir, 0o000);
      try {
        assert.equal(lockedStore.isRevoked("any_sid", nowMs + 1000), true);
        assert.equal(lockedStore.consumeOnce("jti_locked", 120, nowMs + 1000), false);
      } finally {
        fs.chmodSync(lockedDir, 0o700);
      }
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("only SSRA_RUNTIME_MODE=reference enables the synthetic identity provider", () => {
  for (const value of ["reference", " Reference "]) {
    assert.equal(isReferenceMode({ SSRA_RUNTIME_MODE: value }), true, value);
  }
  for (const value of [undefined, "", "production", "ref", "reference-mode"]) {
    assert.equal(isReferenceMode({ SSRA_RUNTIME_MODE: value }), false, String(value));
  }
});

for (const [name, script] of [
  ["web", "apps/web/server.js"],
  ["console", "apps/console/server.js"],
]) {
  test(`${name}: production mode refuses credentials and offers no sign-in form`, async (t) => {
    const { base } = await startServer(t, script);
    const realmPaths =
      name === "web"
        ? ["auth", "token", "session-exchange", "logout"].map(
            (leaf) => `/realms/ssra/protocol/openid-connect/${leaf}`,
          )
        : [];
    for (const target of ["/signin", "/signup", ...realmPaths]) {
      const resp = await postForm(base + target, {
        username: "admin",
        password: "not-the-seeded-password",
      });
      assert.equal(resp.status, 503, target);
      assert.match(resp.headers.get("content-type") ?? "", /^application\/json/);
      assert.match(resp.headers.get("cache-control") ?? "", /no-store/);
      assert.deepEqual(await resp.json(), { error: "SIGN_IN_UNAVAILABLE" });
    }
    if (name === "web") {
      const discovery = await fetch(`${base}/realms/ssra/.well-known/openid-configuration`);
      assert.equal(discovery.status, 503);
      assert.equal((await fetch(`${base}/en`)).status, 200);
    }
    for (const [target, heading] of [
      ["/signin", "Sign-in is not available"],
      ["/signup", "Registration is not available"],
    ]) {
      const html = await (await fetch(base + target)).text();
      assert.ok(html.includes(heading), target);
      assert.ok(!html.includes('type="password"'), target);
      assert.ok(!html.includes('signin-email-input" data-testid'), target);
    }
  });
}

test("web: a burst of bad sign-ins is bounded and leaves the event loop responsive", async (t) => {
  const { base } = await startServer(t, "apps/web/server.js", {
    SSRA_RUNTIME_MODE: "reference",
    SSRA_KEYCLOAK_USERS_FILE: path.join(tempDir(t), "users.json"),
  });
  const burst = Array.from({ length: 60 }, () =>
    postForm(`${base}/signin`, { username: "nobody@example.com", password: "wrong-password" }),
  );
  await new Promise((resolve) => setTimeout(resolve, 100));
  const startedAt = performance.now();
  assert.equal((await fetch(`${base}/healthz`)).status, 200);
  const healthMs = performance.now() - startedAt;
  const responses = await Promise.all(burst);
  const refused = responses.filter((resp) => resp.status === 401);
  const busy = responses.filter((resp) => resp.status === 429);
  assert.equal(refused.length + busy.length, 60);
  assert.ok(refused.length >= 18, `only ${refused.length} sign-ins were checked`);
  assert.ok(busy.length > 0, "nothing was turned away");
  for (const resp of busy) assert.equal(resp.headers.get("retry-after"), "1");
  assert.ok(healthMs < 1_000, `/healthz took ${Math.round(healthMs)} ms during the burst`);
});

test("sign-up rejects over-long fields and keeps one account per email", async (t) => {
  const store = createRegisteredUsersStore(path.join(tempDir(t), "users.json"));
  const valid = { name: "Juba Traders", email: "owner@example.com", password: "long-enough-pw" };
  for (const tooLong of [
    { name: "n".repeat(101) },
    { email: `${"e".repeat(250)}@x.co` },
    { password: "p".repeat(257) },
  ]) {
    const result = await store.registerTaxpayer({ ...valid, ...tooLong });
    assert.equal(result.status, 400, Object.keys(tooLong)[0]);
  }
  const twins = await Promise.all([store.registerTaxpayer(valid), store.registerTaxpayer(valid)]);
  assert.deepEqual(twins.map((result) => result.status).sort(), [200, 409]);
  assert.equal((await store.verifyCredentials(valid.email, valid.password)).ok, true);
  assert.equal((await store.verifyCredentials(valid.email, "p".repeat(257))).status, 400);
  assert.equal((await store.verifyCredentials(valid.email, "wrong-password")).status, 401);
});

test("a full reference store drops its oldest account and accepts the new one", async (t) => {
  const storePath = path.join(tempDir(t), "users.json");
  const seeded = Array.from({ length: 1024 }, (_, i) => ({
    role: "verified_taxpayer",
    email: `user${i}@example.com`,
    aliases: [`user${i}@example.com`],
    scryptHex: "00",
  }));
  fs.writeFileSync(storePath, JSON.stringify(seeded));
  const store = createRegisteredUsersStore(storePath);
  const result = await store.registerTaxpayer({
    name: "New Trader",
    email: "new@example.com",
    password: "long-enough-pw",
  });
  assert.equal(result.status, 200);
  assert.equal(store.findByIdentifier("user0@example.com"), null);
  assert.equal(store.findByIdentifier("user1@example.com")?.email, "user1@example.com");
  assert.equal((await store.verifyCredentials("new@example.com", "long-enough-pw")).ok, true);
  assert.equal(JSON.parse(fs.readFileSync(storePath, "utf8")).length, 1024);
});

test("web: SIGTERM lets an answer in flight finish", async (t) => {
  const upstream = http.createServer((_req, res) => {
    setTimeout(() => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ answer: { segments: [{ text: "late answer" }] } }));
    }, 3_500);
  });
  upstream.listen(0, "127.0.0.1");
  await once(upstream, "listening");
  t.after(() => upstream.close());
  const { child, base } = await startServer(t, "apps/web/server.js", {
    INTERNAL_RUNTIME_URL: `http://127.0.0.1:${upstream.address().port}`,
  });
  const answer = fetch(`${base}/api/turns`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: "synthetic question", locale: "en" }),
  });
  await once(upstream, "request");
  child.kill("SIGTERM");
  const resp = await answer;
  assert.equal(resp.status, 200);
  assert.match(await resp.text(), /late answer/);
});
