import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { createDurableRevocationStore, verifyBackchannelLogoutJwt } from "../server-auth.js";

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
