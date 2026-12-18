/**
 * Shared Server-Side Reference Identity, Ed25519 (EdDSA) JWKS & Scrypt Authentication Module
 * (`packages/ui/server-auth.js`).
 *
 * Security Invariants (December 2026 — RFC 10017 / RFC 9700 / OWASP ASVS 5.0 / NIST SP 800-63-4):
 * - NEVER imported into browser bundles; zero password hashes are ever embedded in HTML/JS.
 * - Password verification uses server-side `crypto.scryptSync` + constant-time `crypto.timingSafeEqual`.
 * - Mints asymmetric Ed25519 (`EdDSA`) JWTs whose `kid` and public key match `/certs` (`jwks_uri`)
 *   1-for-1 (eliminating the RFC 8037 test-vector / HS256 mismatch).
 * - Truthfully emits `acr: "urn:ssra:acr:pwd-reference"` for password-authenticated sessions;
 *   never asserts `urn:ssra:acr:passkey` without a verified FIDO2/WebAuthn assertion.
 */

import crypto from "node:crypto";
import fs from "node:fs";

export const KEYCLOAK_CANONICAL_ISSUER = "https://sso.ssra.gov.ss/realms/ssra";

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
    scryptHex: "f5f3586c44ca76d5decccc778dc0a1ab6897c8b5a9284a5d7cd9d5875ae9c141",
  }),
]);

export function computeAccountScryptDigest(role, credentialInput) {
  return crypto
    .scryptSync(String(credentialInput ?? ""), `ssra-kc-salt-v1:${role}`, 32)
    .toString("hex");
}

export function timingSafeStringEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const bufA = Buffer.from(a, "utf8");
  const bufB = Buffer.from(b, "utf8");
  return bufA.length === bufB.length && crypto.timingSafeEqual(bufA, bufB);
}

export function createRegisteredUsersStore(storePath) {
  const registeredUsers = new Map();

  function load() {
    if (!storePath) return;
    try {
      if (!fs.existsSync(storePath)) return;
      const raw = fs.readFileSync(storePath, "utf8");
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return;
      for (const item of parsed.slice(0, 1024)) {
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

  function persist() {
    if (!storePath) return;
    try {
      const tmpPath = `${storePath}.tmp.${process.pid}`;
      const payload = JSON.stringify(Array.from(registeredUsers.values()));
      fs.writeFileSync(tmpPath, payload, { encoding: "utf8", mode: 0o600 });
      fs.renameSync(tmpPath, storePath);
    } catch {}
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

  function registerTaxpayer({ name, email, password }) {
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
    load();
    if (findByIdentifier(emailVal)) {
      return {
        ok: false,
        status: 409,
        error: "An account already exists for this email address. Sign in instead.",
      };
    }
    const usernameVal = emailVal.split("@")[0] || "taxpayer";
    const scryptHex = computeAccountScryptDigest("verified_taxpayer", pwVal);
    const account = {
      role: "verified_taxpayer",
      email: emailVal,
      username: usernameVal,
      aliases: [emailVal, usernameVal],
      displayName: nameVal,
      roleLabel: "Verified Taxpayer",
      staffId: `sub_taxpayer_${crypto.randomBytes(4).toString("hex")}`,
      officeCode: "JUBA_HQ",
      initials: nameVal.slice(0, 2).toUpperCase(),
      landingPath: "/en",
      scryptHex,
    };
    if (registeredUsers.size >= 1024) {
      const oldestKey = registeredUsers.keys().next().value;
      if (oldestKey) registeredUsers.delete(oldestKey);
    }
    registeredUsers.set(emailVal, account);
    persist();
    return { ok: true, status: 200, account };
  }

  function verifyCredentials(rawIdentifier, rawPassword) {
    const cleanPw = String(rawPassword ?? "").trim();
    const candidate = findByIdentifier(rawIdentifier);
    if (!candidate || !cleanPw) {
      // Mitigate user enumeration timing delta by still running scrypt on misses.
      computeAccountScryptDigest("verified_taxpayer", cleanPw || "dummy_timing_pad");
      return null;
    }
    const computed = computeAccountScryptDigest(candidate.role, cleanPw);
    if (!timingSafeStringEqual(computed, candidate.scryptHex)) {
      return null;
    }
    return candidate;
  }

  load();
  return { findByIdentifier, registerTaxpayer, verifyCredentials };
}

/**
 * Create a real Ed25519 (OKP / EdDSA) OIDC signing keypair and matching RFC 7517 / RFC 7638 JWKS.
 * Optionally loads a persistent PKCS#8 PEM private key from `SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM`.
 */
export function createEd25519OidcKeyMaterial(privateKeyPem = "") {
  let privateKey;
  let publicKey;
  if (privateKeyPem?.includes("PRIVATE KEY")) {
    privateKey = crypto.createPrivateKey(privateKeyPem);
    publicKey = crypto.createPublicKey(privateKey);
  } else {
    const generated = crypto.generateKeyPairSync("ed25519");
    privateKey = generated.privateKey;
    publicKey = generated.publicKey;
  }
  const pubJwkRaw = publicKey.export({ format: "jwk" });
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
      const sessionObj = ${JSON.stringify(sessionObj)};
      const targetPath = ${JSON.stringify(targetPath || account.landingPath || "/en")};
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
