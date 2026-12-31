/**
 * Shared Server-Side Reference Identity, Ed25519 (EdDSA) JWKS & Scrypt Authentication Module
 * (`packages/ui/server-auth.js`).
 *
 * Security Invariants (December 2026 — RFC 10017 / RFC 9700 / OWASP ASVS 5.0 / NIST SP 800-63-4):
 * - NEVER imported into browser bundles; zero password hashes are ever embedded in HTML/JS.
 * - Password verification uses server-side async `crypto.scrypt` + constant-time `crypto.timingSafeEqual`
 *   with per-account random salts for newly registered accounts and timing-padded misses.
 * - The seeded accounts and self-registration are synthetic: callers serve them only when
 *   `isReferenceMode()` is true (AGENTS.md section 1.11).
 * - Mints asymmetric Ed25519 (`EdDSA`) JWTs whose `kid` and public key match `/certs` (`jwks_uri`)
 *   1-for-1 (eliminating the RFC 8037 test-vector / HS256 mismatch).
 * - Truthfully emits `acr: "urn:ssra:acr:pwd-reference"` for password-authenticated sessions and
 *   `email_verified: false` for unverified self-registered accounts.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { promisify } from "node:util";

export const KEYCLOAK_CANONICAL_ISSUER = "https://sso.ssra.gov.ss/realms/ssra";
const MAX_REGISTERED_USERS = 1024;
const MAX_NAME_CHARS = 100;
const MAX_EMAIL_CHARS = 254; // RFC 5321 path limit
const MAX_PASSWORD_CHARS = 256;
// libuv's default pool has 4 threads and also resolves DNS for the upstream proxy, so sign-in
// may hold at most half of it.
const SCRYPT_MAX_RUNNING = 2;
const SCRYPT_MAX_WAITING = 16;

/** Missing, blank or unknown values mean production, as in `ssra_core.deployment`. */
export function isReferenceMode(env = process.env) {
  return (
    String(env.SSRA_RUNTIME_MODE ?? "")
      .trim()
      .toLowerCase() === "reference"
  );
}

export const SEEDED_REFERENCE_ACCOUNTS = Object.freeze([
  Object.freeze({
    role: "ssra_admin",
    email: "admin@nra.gov.ss",
    username: "ssra_admin",
    aliases: Object.freeze([
      "admin@nra.gov.ss",
      "admin@ssra.gov.ss",
      "ssra_admin",
      "admin",
      "officer.admin",
      "officer.admin@nra.gov.ss",
      "stf_admin_grace_01",
    ]),
    displayName: "Grace A.",
    roleLabel: "Administrator",
    staffId: "stf_admin_grace_01",
    officeCode: "JUBA_HQ",
    initials: "GA",
    landingPath: "/admin",
    emailVerified: true,
    scryptHex: "fac50661299dd8730f57d99548c1b2022565757704508216dd2b10828d843e49",
  }),
  Object.freeze({
    role: "ssra_staff",
    email: "staff@nra.gov.ss",
    username: "ssra_staff",
    aliases: Object.freeze([
      "staff@nra.gov.ss",
      "staff@ssra.gov.ss",
      "ssra_staff",
      "staff",
      "agent",
      "agent@nra.gov.ss",
      "agent@ssra.gov.ss",
      "officer.staff",
      "officer.staff@nra.gov.ss",
      "stf_agent_deng_02",
    ]),
    displayName: "Deng M.",
    roleLabel: "Tax Agent",
    staffId: "stf_agent_deng_02",
    officeCode: "JUBA_HQ",
    initials: "DM",
    landingPath: "/agent",
    emailVerified: true,
    scryptHex: "ead5171cfb0f9d32215c12cb05e210c1df2fbea3bfd2f95e992fd6c907f8d5df",
  }),
  Object.freeze({
    role: "ssra_auditor",
    email: "auditor@nra.gov.ss",
    username: "ssra_auditor",
    aliases: Object.freeze([
      "auditor@nra.gov.ss",
      "auditor@ssra.gov.ss",
      "ssra_auditor",
      "auditor",
      "officer.auditor",
      "officer.auditor@nra.gov.ss",
      "stf_auditor_nyabol_03",
    ]),
    displayName: "Nyabol K.",
    roleLabel: "Forensic Auditor (Read-Only)",
    staffId: "stf_auditor_nyabol_03",
    officeCode: "JUBA_HQ",
    initials: "NK",
    landingPath: "/analytics",
    emailVerified: true,
    scryptHex: "2eed2c0d224685bb68d25ffe86edb19fe217a55c190ecc0ba283a1c06b086e54",
  }),
  Object.freeze({
    role: "verified_taxpayer",
    email: "taxpayer@etax.nra.gov.ss",
    username: "verified_taxpayer",
    aliases: Object.freeze([
      "taxpayer@etax.nra.gov.ss",
      "taxpayer@nra.gov.ss",
      "taxpayer@ssra.gov.ss",
      "verified_taxpayer",
      "taxpayer",
      "amina@etax.nra.gov.ss",
      "sub_taxpayer_amina_01",
    ]),
    displayName: "Amina M. (TIN ••••1234)",
    roleLabel: "Verified Taxpayer",
    staffId: "sub_taxpayer_amina_01",
    officeCode: "JUBA_HQ",
    initials: "AM",
    landingPath: "/en",
    emailVerified: true,
    scryptHex: "f5f3586c44ca76d5decccc778dc0a1ab6897c8b5a9284a5d7cd9d5875ae9c141",
  }),
]);

const scryptAsync = promisify(crypto.scrypt);
let scryptRunning = 0;
const scryptWaiters = [];

/** Resolves to the hex digest, or `null` when the bounded queue is full. */
async function computeAccountScryptDigest(role, credentialInput, perAccountSalt = "") {
  if (scryptRunning < SCRYPT_MAX_RUNNING) {
    scryptRunning += 1;
  } else {
    if (scryptWaiters.length >= SCRYPT_MAX_WAITING) return null;
    await new Promise((resolve) => scryptWaiters.push(resolve));
  }
  try {
    const salt = perAccountSalt ? `ssra-kc-salt-v2:${perAccountSalt}` : `ssra-kc-salt-v1:${role}`;
    return (await scryptAsync(credentialInput, salt, 32)).toString("hex");
  } finally {
    const next = scryptWaiters.shift();
    if (next) next();
    else scryptRunning -= 1;
  }
}

function authBusyResult() {
  return {
    ok: false,
    status: 429,
    retryAfterSeconds: 1,
    error: "Too many people are signing in right now. Wait a few seconds and try again.",
  };
}

/** Response header for a busy sign-in or sign-up result; empty for every other result. */
export function retryAfterHeader(result) {
  return result.retryAfterSeconds ? { "Retry-After": String(result.retryAfterSeconds) } : {};
}

export function timingSafeStringEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const bufA = Buffer.from(a, "utf8");
  const bufB = Buffer.from(b, "utf8");
  return bufA.length === bufB.length && crypto.timingSafeEqual(bufA, bufB);
}

function serializeForHtmlScript(value) {
  return JSON.stringify(value)
    .replace(/</g, "\\u003c")
    .replace(/>/g, "\\u003e")
    .replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
}

export function createRegisteredUsersStore(storePath) {
  const registeredUsers = new Map();
  const hasPersistentStore = Boolean(storePath && String(storePath).trim());

  function load() {
    if (!hasPersistentStore) return;
    try {
      if (!fs.existsSync(storePath)) return;
      const raw = fs.readFileSync(storePath, "utf8");
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return;
      registeredUsers.clear();
      for (const item of parsed.slice(-MAX_REGISTERED_USERS)) {
        if (
          item &&
          typeof item.email === "string" &&
          typeof item.role === "string" &&
          typeof item.scryptHex === "string" &&
          Array.isArray(item.aliases)
        ) {
          registeredUsers.set(item.email.toLowerCase(), item);
        }
      }
    } catch {}
  }

  function persistSnapshot(entries) {
    if (!hasPersistentStore) return true;
    const tmpPath = `${storePath}.tmp.${process.pid}.${crypto.randomBytes(4).toString("hex")}`;
    let fd = null;
    try {
      fs.mkdirSync(path.dirname(storePath), { recursive: true });
      const payload = JSON.stringify(entries);
      fd = fs.openSync(tmpPath, "w", 0o600);
      fs.writeSync(fd, payload, 0, "utf8");
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      fd = null;
      fs.renameSync(tmpPath, storePath);
      return true;
    } catch {
      if (fd !== null) {
        try {
          fs.closeSync(fd);
        } catch {}
      }
      try {
        if (fs.existsSync(tmpPath)) fs.unlinkSync(tmpPath);
      } catch {}
      return false;
    }
  }

  function findByIdentifier(rawIdentifier) {
    const id = String(rawIdentifier ?? "")
      .trim()
      .toLowerCase();
    if (!id) return null;
    for (const seeded of SEEDED_REFERENCE_ACCOUNTS) {
      if (seeded.aliases.includes(id)) return seeded;
    }
    load();
    for (const reg of registeredUsers.values()) {
      if (Array.isArray(reg.aliases) && reg.aliases.includes(id)) return reg;
    }
    return null;
  }

  /** Resolves to `{ ok: true, status, account }` or `{ ok: false, status, error, retryAfterSeconds? }`. */
  async function registerTaxpayer({ name, email, password }) {
    if (!hasPersistentStore) {
      return {
        ok: false,
        status: 503,
        error:
          "Account registration requires a persistent user store and is unavailable on this standalone preview.",
      };
    }
    const nameVal = String(name ?? "").trim();
    const emailVal = String(email ?? "")
      .trim()
      .toLowerCase();
    const pwVal = String(password ?? "").trim();
    if (!nameVal || !emailVal.includes("@") || pwVal.length < 8) {
      return {
        ok: false,
        status: 400,
        error:
          "Enter your full name, a valid email address, and a password of at least 8 characters.",
      };
    }
    if (
      nameVal.length > MAX_NAME_CHARS ||
      emailVal.length > MAX_EMAIL_CHARS ||
      pwVal.length > MAX_PASSWORD_CHARS
    ) {
      return {
        ok: false,
        status: 400,
        error: `Use at most ${MAX_NAME_CHARS} characters for the name, ${MAX_EMAIL_CHARS} for the email address, and ${MAX_PASSWORD_CHARS} for the password.`,
      };
    }
    const duplicateResult = {
      ok: false,
      status: 409,
      error: "An account already exists for this email address. Sign in instead.",
    };
    if (findByIdentifier(emailVal)) return duplicateResult;
    const scryptSalt = crypto.randomBytes(16).toString("hex");
    const scryptHex = await computeAccountScryptDigest("verified_taxpayer", pwVal, scryptSalt);
    if (scryptHex === null) return authBusyResult();
    // Another sign-up may have finished during the await, so read the store again.
    if (findByIdentifier(emailVal)) return duplicateResult;
    const account = {
      role: "verified_taxpayer",
      email: emailVal,
      username: emailVal,
      aliases: [emailVal],
      displayName: nameVal,
      roleLabel: "Verified Taxpayer",
      staffId: `sub_taxpayer_${crypto.randomBytes(4).toString("hex")}`,
      officeCode: "JUBA_HQ",
      initials: nameVal.slice(0, 2).toUpperCase(),
      landingPath: "/en",
      emailVerified: false,
      scryptSalt,
      scryptHex,
    };
    // Oldest first: a full demo store drops its oldest account instead of refusing every sign-up.
    const nextEntries = [...registeredUsers.values(), account].slice(-MAX_REGISTERED_USERS);
    if (!persistSnapshot(nextEntries)) {
      return {
        ok: false,
        status: 503,
        error: "Could not persist the new account. Please try again shortly.",
      };
    }
    return { ok: true, status: 200, account };
  }

  /** Resolves to `{ ok: true, status, account }` or `{ ok: false, status, error, retryAfterSeconds? }`. */
  async function verifyCredentials(rawIdentifier, rawPassword) {
    const identifier = String(rawIdentifier ?? "").trim();
    const cleanPw = String(rawPassword ?? "").trim();
    if (identifier.length > MAX_EMAIL_CHARS || cleanPw.length > MAX_PASSWORD_CHARS) {
      return {
        ok: false,
        status: 400,
        error: `Use at most ${MAX_EMAIL_CHARS} characters for the email or username and ${MAX_PASSWORD_CHARS} for the password.`,
      };
    }
    const candidate = cleanPw ? findByIdentifier(identifier) : null;
    // Mitigate user enumeration timing delta by still running scrypt on misses.
    const computed = candidate
      ? await computeAccountScryptDigest(
          candidate.role,
          cleanPw,
          typeof candidate.scryptSalt === "string" ? candidate.scryptSalt : "",
        )
      : await computeAccountScryptDigest("verified_taxpayer", cleanPw || "dummy_timing_pad");
    if (computed === null) return authBusyResult();
    if (!candidate || !timingSafeStringEqual(computed, candidate.scryptHex)) {
      return {
        ok: false,
        status: 401,
        error: "Invalid email/username or password. Please verify your SSRA account credentials.",
      };
    }
    return { ok: true, status: 200, account: candidate };
  }

  load();
  return { hasPersistentStore, findByIdentifier, registerTaxpayer, verifyCredentials };
}

/**
 * Create a real Ed25519 (OKP / EdDSA) OIDC signing keypair and matching RFC 7517 / RFC 7638 JWKS.
 * Optionally loads a persistent Ed25519 PKCS#8 PEM private key from `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM`.
 * Fails closed if a non-empty configured key is invalid or not Ed25519.
 */
export function createEd25519OidcKeyMaterial(privateKeyPem = "") {
  const trimmedPem = String(privateKeyPem ?? "").trim();
  let privateKey;
  let publicKey;
  if (trimmedPem) {
    privateKey = crypto.createPrivateKey(trimmedPem);
    if (privateKey.asymmetricKeyType !== "ed25519") {
      throw new Error(
        `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM must be an Ed25519 key (got ${privateKey.asymmetricKeyType})`,
      );
    }
    publicKey = crypto.createPublicKey(privateKey);
  } else {
    const generated = crypto.generateKeyPairSync("ed25519");
    privateKey = generated.privateKey;
    publicKey = generated.publicKey;
  }
  const pubJwkRaw = publicKey.export({ format: "jwk" });
  if (pubJwkRaw.kty !== "OKP" || pubJwkRaw.crv !== "Ed25519" || typeof pubJwkRaw.x !== "string") {
    throw new Error("Failed to export Ed25519 public JWK");
  }
  // RFC 7638 canonical JWK thumbprint for OKP keys (sorted members: crv, kty, x)
  const thumbprintInput = JSON.stringify({
    crv: pubJwkRaw.crv,
    kty: pubJwkRaw.kty,
    x: pubJwkRaw.x,
  });
  const kid = `ssra-ed25519-${crypto.createHash("sha256").update(thumbprintInput, "utf8").digest("base64url").slice(0, 16)}`;
  const publicJwk = Object.freeze({
    kid,
    kty: "OKP",
    crv: "Ed25519",
    alg: "EdDSA",
    use: "sig",
    x: pubJwkRaw.x,
  });

  function signJwt(payload, typ = "JWT") {
    const headerB64 = Buffer.from(JSON.stringify({ alg: "EdDSA", typ, kid })).toString("base64url");
    const payloadB64 = Buffer.from(JSON.stringify(payload)).toString("base64url");
    const signingInput = Buffer.from(`${headerB64}.${payloadB64}`, "utf8");
    const sigB64 = crypto.sign(null, signingInput, privateKey).toString("base64url");
    return `${headerB64}.${payloadB64}.${sigB64}`;
  }

  function verifyJwt(
    token,
    { expectedIssuer = KEYCLOAK_CANONICAL_ISSUER, allowExpired = false } = {},
  ) {
    const parts = String(token ?? "")
      .trim()
      .split(".");
    if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) return null;
    try {
      const hdr = JSON.parse(Buffer.from(parts[0], "base64url").toString("utf8"));
      if (hdr?.alg !== "EdDSA" || hdr?.kid !== kid) return null;
      const signingInput = Buffer.from(`${parts[0]}.${parts[1]}`, "utf8");
      const actualSig = Buffer.from(parts[2], "base64url");
      if (!crypto.verify(null, signingInput, publicKey, actualSig)) {
        return null;
      }
      const pld = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
      if (expectedIssuer && pld?.iss !== expectedIssuer) return null;
      const nowSec = Math.floor(Date.now() / 1000);
      if (!allowExpired && (typeof pld?.exp !== "number" || nowSec >= pld.exp)) return null;
      return pld;
    } catch {
      return null;
    }
  }

  return Object.freeze({
    kid,
    publicJwk,
    jwksDocument: Object.freeze({ keys: Object.freeze([publicJwk]) }),
    signJwt,
    verifyJwt,
  });
}

/**
 * Verify an OIDC Back-Channel Logout 1.0 (`logout+jwt`) strictly with an asymmetric public key
 * whose key type (and EC curve) matches `header.alg` (RFC 8725 §3.1). Zero symmetric HMAC fallback.
 */
export function verifyBackchannelLogoutJwt(
  rawJwt,
  {
    publicKeyPem,
    expectedAudience,
    expectedIssuer = KEYCLOAK_CANONICAL_ISSUER,
    maxClockSkewSeconds = 120,
    nowSec = Math.floor(Date.now() / 1000),
  },
) {
  const parts = String(rawJwt ?? "")
    .trim()
    .split(".");
  if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) {
    return { ok: false, error: "UNSIGNED_OR_MALFORMED_LOGOUT_JWT" };
  }
  const pem = String(publicKeyPem ?? "").trim();
  if (!pem) {
    return { ok: false, error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" };
  }
  try {
    const hdr = JSON.parse(Buffer.from(parts[0], "base64url").toString("utf-8"));
    const pld = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf-8"));
    const alg = hdr?.alg;
    if (!["ES256", "RS256", "PS256", "EdDSA"].includes(alg) || hdr?.typ !== "logout+jwt") {
      return { ok: false, error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" };
    }
    const keyObj = crypto.createPublicKey(pem);
    const keyType = keyObj.asymmetricKeyType;
    const curve = keyObj.asymmetricKeyDetails?.namedCurve;
    const algMatchesKey =
      (alg === "EdDSA" && keyType === "ed25519") ||
      (alg === "ES256" && keyType === "ec" && curve === "prime256v1") ||
      (alg === "RS256" && keyType === "rsa") ||
      (alg === "PS256" && (keyType === "rsa" || keyType === "rsa-pss"));
    if (!algMatchesKey) {
      return { ok: false, error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" };
    }
    const signingInput = Buffer.from(`${parts[0]}.${parts[1]}`, "utf-8");
    const actualSig = Buffer.from(parts[2], "base64url");
    let sigOk = false;
    if (alg === "EdDSA") {
      sigOk = crypto.verify(null, signingInput, keyObj, actualSig);
    } else if (alg === "ES256") {
      sigOk = crypto.verify(
        "sha256",
        signingInput,
        { key: keyObj, dsaEncoding: "ieee-p1363" },
        actualSig,
      );
    } else if (alg === "PS256") {
      sigOk = crypto.verify(
        "sha256",
        signingInput,
        {
          key: keyObj,
          padding: crypto.constants.RSA_PKCS1_PSS_PADDING,
          saltLength: crypto.constants.RSA_PSS_SALTLEN_DIGEST,
        },
        actualSig,
      );
    } else {
      sigOk = crypto.verify("sha256", signingInput, keyObj, actualSig);
    }
    const claimsOk =
      sigOk &&
      pld?.iss === expectedIssuer &&
      pld?.aud === expectedAudience &&
      pld?.nonce === undefined &&
      typeof pld?.jti === "string" &&
      pld.jti.length >= 4 &&
      typeof pld?.iat === "number" &&
      typeof pld?.exp === "number" &&
      nowSec < pld.exp &&
      Math.abs(nowSec - pld.iat) <= maxClockSkewSeconds &&
      Boolean(pld?.events?.["http://schemas.openid.net/event/backchannel-logout"]) &&
      Boolean(pld?.sid || pld?.sub);
    if (!claimsOk) {
      return { ok: false, error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" };
    }
    return { ok: true, claims: pld };
  } catch {
    return { ok: false, error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" };
  }
}

export function createDurableRevocationStore(storePath, { maxEntries = 4096 } = {}) {
  const entries = new Map();
  const hasFile = Boolean(storePath && String(storePath).trim());
  const lockPath = hasFile ? `${storePath}.lock` : "";
  const sleepView = new Int32Array(new SharedArrayBuffer(4));

  function purgeExpired(nowMs) {
    for (const [k, expMs] of entries.entries()) {
      if (nowMs >= expMs) entries.delete(k);
    }
  }

  function syncDirectory(dirPath) {
    let dirFd = null;
    try {
      dirFd = fs.openSync(dirPath, "r");
      fs.fsyncSync(dirFd);
    } catch {
      // Directory fsync may be unsupported on some virtual filesystems.
    } finally {
      if (dirFd !== null) {
        try {
          fs.closeSync(dirFd);
        } catch {}
      }
    }
  }

  function ensureParentDir(dirPath) {
    if (fs.existsSync(dirPath)) return;
    fs.mkdirSync(dirPath, { recursive: true });
    syncDirectory(path.dirname(dirPath));
    syncDirectory(dirPath);
  }

  function withFileLock(fn) {
    if (!hasFile) return fn();
    const dirPath = path.dirname(storePath);
    try {
      ensureParentDir(dirPath);
    } catch {
      return false;
    }
    const deadline = Date.now() + 2000;
    let lockFd = null;
    while (lockFd === null) {
      try {
        lockFd = fs.openSync(lockPath, "wx", 0o600);
      } catch (err) {
        if (err?.code !== "EEXIST") return false;
        try {
          const st = fs.statSync(lockPath);
          if (Date.now() - st.mtimeMs > 10_000) {
            try {
              fs.unlinkSync(lockPath);
            } catch {}
            continue;
          }
        } catch {}
        if (Date.now() >= deadline) return false;
        Atomics.wait(sleepView, 0, 0, 5);
      }
    }
    try {
      fs.closeSync(lockFd);
      lockFd = null;
      return fn();
    } finally {
      if (lockFd !== null) {
        try {
          fs.closeSync(lockFd);
        } catch {}
      }
      try {
        fs.unlinkSync(lockPath);
      } catch {}
    }
  }

  function load(nowMs) {
    if (!hasFile) return { ok: true };
    try {
      const raw = fs.readFileSync(storePath, "utf8");
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return { ok: false };
      }
      entries.clear();
      for (const [k, expMs] of Object.entries(parsed)) {
        if (typeof k === "string" && typeof expMs === "number" && expMs > nowMs) {
          entries.set(k, expMs);
        }
      }
      return { ok: true };
    } catch (err) {
      if (err?.code === "ENOENT") {
        entries.clear();
        return { ok: true };
      }
      return { ok: false };
    }
  }

  function persist() {
    if (!hasFile) return true;
    const dirPath = path.dirname(storePath);
    const tmpPath = `${storePath}.tmp.${process.pid}.${crypto.randomBytes(4).toString("hex")}`;
    let fd = null;
    try {
      ensureParentDir(dirPath);
      const buf = Buffer.from(JSON.stringify(Object.fromEntries(entries.entries())), "utf8");
      fd = fs.openSync(tmpPath, "w", 0o600);
      let written = 0;
      while (written < buf.length) {
        const chunkWritten = fs.writeSync(fd, buf, written, buf.length - written);
        if (chunkWritten <= 0) {
          throw new Error("SHORT_WRITE");
        }
        written += chunkWritten;
      }
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      fd = null;
      fs.renameSync(tmpPath, storePath);
      syncDirectory(dirPath);
      return true;
    } catch {
      if (fd !== null) {
        try {
          fs.closeSync(fd);
        } catch {}
      }
      try {
        fs.unlinkSync(tmpPath);
      } catch {}
      return false;
    }
  }

  load(Date.now());
  return {
    consumeOnce(key, ttlSeconds = 3600, nowMs = Date.now()) {
      const cleaned = String(key ?? "").trim();
      if (!cleaned) return false;
      return withFileLock(() => {
        if (!load(nowMs).ok) return false;
        purgeExpired(nowMs);
        if (entries.has(cleaned) || entries.size >= maxEntries) return false;
        entries.set(cleaned, nowMs + Math.max(1, Number(ttlSeconds) || 1) * 1000);
        if (!persist()) {
          entries.delete(cleaned);
          return false;
        }
        return true;
      });
    },
    revoke(key, ttlSeconds = 3600, nowMs = Date.now()) {
      const cleaned = String(key ?? "").trim();
      if (!cleaned) return false;
      return withFileLock(() => {
        if (!load(nowMs).ok) return false;
        purgeExpired(nowMs);
        if (!entries.has(cleaned) && entries.size >= maxEntries) return false;
        const prev = entries.get(cleaned);
        entries.set(cleaned, nowMs + Math.max(1, Number(ttlSeconds) || 1) * 1000);
        if (!persist()) {
          if (prev === undefined) entries.delete(cleaned);
          else entries.set(cleaned, prev);
          return false;
        }
        return true;
      });
    },
    isRevoked(key, nowMs = Date.now()) {
      const cleaned = String(key ?? "").trim();
      if (!cleaned) return false;
      if (!load(nowMs).ok) return true;
      purgeExpired(nowMs);
      const expMs = entries.get(cleaned);
      return typeof expMs === "number" && nowMs < expMs;
    },
    size() {
      purgeExpired(Date.now());
      return entries.size;
    },
  };
}

export function renderSessionHandoffHtml({ nonce, account, targetPath }) {
  const sessionObj = {
    role: account.role,
    email: account.email,
    username: account.username,
    displayName: account.displayName,
    roleLabel: account.roleLabel,
    staffId: account.staffId,
    officeCode: account.officeCode,
    initials: account.initials,
    landingPath: account.landingPath,
    signedInAt: new Date().toISOString(),
  };
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Completing SSRA Sign-In…</title>
</head>
<body>
  <p id="kc-exchange-status" role="status">Completing authenticated session handoff…</p>
  <script nonce="${nonce}">
    (() => {
      const sessionObj = ${serializeForHtmlScript(sessionObj)};
      const targetPath = ${serializeForHtmlScript(targetPath || account.landingPath || "/en")};
      try {
        localStorage.setItem("ssra-authenticated-session-v1", JSON.stringify(sessionObj));
        if (sessionObj.role !== "verified_taxpayer") {
          localStorage.setItem("ssra-ops-preview-persona", sessionObj.role);
        }
      } catch {}
      window.location.replace(targetPath);
    })();
  </script>
</body>
</html>`;
}
