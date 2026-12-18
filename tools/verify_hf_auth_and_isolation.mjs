// Live Auth & Dashboard Isolation Regression Suite (`tools/verify_hf_auth_and_isolation.mjs`).
// Verifies RFC 10017 / RFC 9700 / RFC 9207 OAuth 2.1 + PKCE S256 SSO, OWASP ASVS 5.0 V3.3/V7.4/V10.6.2
// session lifecycle & logout controls, and OWASP API5:2023 BFLA dashboard isolation across all 4 roles
// using credentials loaded strictly from `.env` or environment variables (never printed or hardcoded).
//
// Usage:
//   node tools/verify_hf_auth_and_isolation.mjs --url https://landwind22-ssra-assist.hf.space --env .env
//   LIVE_WEB_URL=http://127.0.0.1:39130 SSRA_ENV_FILE=/path/to/.env node tools/verify_hf_auth_and_isolation.mjs

import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import { createRequire } from "node:module";
import path from "node:path";

if (!process.env.TMPDIR || process.env.TMPDIR.startsWith("/mnt/")) {
  process.env.TMPDIR = "/tmp";
}

const require = createRequire(new URL("../package.json", import.meta.url));
const { chromium, request: pwRequest } = require("@playwright/test");

function parseArgs(argv) {
  const opts = {
    url: process.env.LIVE_WEB_URL || process.env.HF_SPACE_URL || "https://landwind22-ssra-assist.hf.space",
    envFile: process.env.SSRA_ENV_FILE || ".env",
  };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--url" && argv[i + 1]) {
      opts.url = argv[i + 1];
      i += 1;
    } else if (argv[i] === "--env" && argv[i + 1]) {
      opts.envFile = argv[i + 1];
      i += 1;
    }
  }
  opts.url = opts.url.replace(/\/$/, "");
  return opts;
}

function loadDotEnv(filePath) {
  const out = {};
  if (!filePath || !fs.existsSync(filePath)) return out;
  for (const line of fs.readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const idx = trimmed.indexOf("=");
    if (idx <= 0) continue;
    const key = trimmed.slice(0, idx).trim();
    let val = trimmed.slice(idx + 1).trim();
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1);
    }
    out[key] = val;
  }
  return out;
}

const { url: TARGET_URL, envFile } = parseArgs(process.argv.slice(2));
const dotEnv = loadDotEnv(path.resolve(envFile));
const readEnv = (k) => process.env[k] || dotEnv[k] || "";

const ACCOUNTS = [
  {
    key: "admin",
    role: readEnv("SSRA_ADMIN_ROLE") || "ssra_admin",
    email: readEnv("SSRA_ADMIN_EMAIL"),
    username: readEnv("SSRA_ADMIN_USERNAME"),
    password: readEnv("SSRA_ADMIN_PASSWORD"),
    staffId: readEnv("SSRA_ADMIN_STAFF_ID"),
    landingPath: readEnv("SSRA_ADMIN_LANDING_PATH") || "/admin",
    displayHint: "Grace A.",
  },
  {
    key: "staff",
    role: readEnv("SSRA_STAFF_ROLE") || "ssra_staff",
    email: readEnv("SSRA_STAFF_EMAIL"),
    username: readEnv("SSRA_STAFF_USERNAME"),
    password: readEnv("SSRA_STAFF_PASSWORD"),
    staffId: readEnv("SSRA_STAFF_STAFF_ID"),
    landingPath: readEnv("SSRA_STAFF_LANDING_PATH") || "/agent",
    displayHint: "Deng M.",
  },
  {
    key: "auditor",
    role: readEnv("SSRA_AUDITOR_ROLE") || "ssra_auditor",
    email: readEnv("SSRA_AUDITOR_EMAIL"),
    username: readEnv("SSRA_AUDITOR_USERNAME"),
    password: readEnv("SSRA_AUDITOR_PASSWORD"),
    staffId: readEnv("SSRA_AUDITOR_STAFF_ID"),
    landingPath: readEnv("SSRA_AUDITOR_LANDING_PATH") || "/analytics",
    displayHint: "Nyabol K.",
  },
  {
    key: "taxpayer",
    role: readEnv("SSRA_TAXPAYER_ROLE") || "verified_taxpayer",
    email: readEnv("SSRA_TAXPAYER_EMAIL"),
    username: readEnv("SSRA_TAXPAYER_USERNAME"),
    password: readEnv("SSRA_TAXPAYER_PASSWORD"),
    staffId: readEnv("SSRA_TAXPAYER_SUBJECT_ID"),
    landingPath: readEnv("SSRA_TAXPAYER_LANDING_PATH") || "/en",
    displayHint: "Amina M.",
  },
];

for (const acc of ACCOUNTS) {
  if (!acc.email || !acc.password) {
    throw new Error(`Missing credentials in ${envFile} / environment for role ${acc.key}`);
  }
}

const TARGET_ORIGIN = new URL(TARGET_URL).origin;
const isHttpsTarget = TARGET_URL.startsWith("https://");
const expectedSessionCookieName = isHttpsTarget ? "__Host-ssra_kc_session" : "ssra_kc_session";

function isTrustedAuthPageUrl(rawUrl) {
  try {
    const u = new URL(rawUrl);
    return u.origin === TARGET_ORIGIN && u.pathname === "/realms/ssra/protocol/openid-connect/auth";
  } catch {
    return false;
  }
}

async function safeUserinfoProbe(reqCtx, bearerToken) {
  try {
    const res = await reqCtx.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/userinfo`, {
      headers: { Authorization: `Bearer ${bearerToken}` },
      timeout: 10_000,
    });
    const json = res.ok() ? await res.json().catch(() => ({})) : {};
    return { status: res.status(), json, transportError: null };
  } catch {
    return { status: 0, json: {}, transportError: "USERINFO_TRANSPORT_ERROR" };
  }
}

const results = [];
const failures = [];
function check(id, ok, detail = "") {
  const entry = { id, ok: Boolean(ok), detail: String(detail).slice(0, 260) };
  results.push(entry);
  if (!entry.ok) failures.push(entry);
}

function makePkce() {
  const verifier = crypto.randomBytes(32).toString("hex");
  const challenge = crypto.createHash("sha256").update(verifier, "utf8").digest("base64url");
  const state = crypto.randomBytes(32).toString("hex");
  const nonce = crypto.randomBytes(16).toString("hex");
  return { verifier, challenge, state, nonce };
}

// =========================================================================
// PART 1: HTTP / OAuth 2.1 / RFC 10017 / RFC 9700 / RFC 9207 / ASVS 5.0
// =========================================================================
const api = await pwRequest.newContext();

const health = await api.get(`${TARGET_URL}/healthz`);
check("http.healthz", health.status() === 200, `${health.status()}`);

const oidcRes = await api.get(`${TARGET_URL}/realms/ssra/.well-known/openid-configuration`);
const oidc = oidcRes.ok() ? await oidcRes.json() : {};
check(
  "oidc.discovery",
  oidcRes.status() === 200 &&
    oidc.issuer === "https://sso.ssra.gov.ss/realms/ssra" &&
    oidc.authorization_response_iss_parameter_supported === true &&
    Array.isArray(oidc.code_challenge_methods_supported) &&
    oidc.code_challenge_methods_supported.includes("S256"),
  `status=${oidcRes.status()} issuer=${oidc.issuer}`,
);

const jwksRes = await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/certs`);
const jwks = jwksRes.ok() ? await jwksRes.json() : {};
const activeJwk = Array.isArray(jwks.keys) ? jwks.keys[0] : null;
let liveEd25519PubKey = null;
let jwkImportError = "";
if (activeJwk && activeJwk.kty === "OKP" && activeJwk.crv === "Ed25519") {
  try {
    liveEd25519PubKey = crypto.createPublicKey({ key: activeJwk, format: "jwk" });
  } catch {
    liveEd25519PubKey = null;
    jwkImportError = "INVALID_ED25519_JWK";
  }
}
check(
  "oidc.jwks",
  jwksRes.status() === 200 &&
    Boolean(activeJwk) &&
    activeJwk.alg === "EdDSA" &&
    activeJwk.crv === "Ed25519" &&
    activeJwk.x !== "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo" &&
    Boolean(liveEd25519PubKey),
  jwkImportError || `status=${jwksRes.status()} kid=${activeJwk?.kid} alg=${activeJwk?.alg}`,
);

function verifyJwtAgainstLiveJwks(jwtStr) {
  if (!liveEd25519PubKey || typeof jwtStr !== "string") return { ok: false, claims: null };
  const parts = jwtStr.split(".");
  if (parts.length !== 3) return { ok: false, claims: null };
  try {
    const hdr = JSON.parse(Buffer.from(parts[0], "base64url").toString("utf8"));
    if (hdr.alg !== "EdDSA" || hdr.kid !== activeJwk.kid) return { ok: false, claims: null };
    const sigOk = crypto.verify(
      null,
      Buffer.from(`${parts[0]}.${parts[1]}`, "utf8"),
      liveEd25519PubKey,
      Buffer.from(parts[2], "base64url"),
    );
    if (!sigOk) return { ok: false, claims: null };
    const claims = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8"));
    return { ok: true, claims };
  } catch {
    return { ok: false, claims: null };
  }
}

// AUD-C02: /signin HTML must NEVER expose client-side password hashes or ACCOUNT_DIRECTORY
{
  const signinHtml = await (await api.get(`${TARGET_URL}/signin`)).text();
  check(
    "security.signin_no_client_hashes",
    !signinHtml.includes("digestSha256") &&
      !signinHtml.includes("ACCOUNT_DIRECTORY") &&
      signinHtml.includes('method="POST" action="/signin"'),
    `hasDigest=${signinHtml.includes("digestSha256")} hasPostForm=${signinHtml.includes('method="POST" action="/signin"')}`,
  );
}

// AUD-C01: unauthenticated mode=passkey role bypass must be absent from HTML and rejected (400) on POST
{
  const pkce = makePkce();
  const qs = new URLSearchParams({
    response_type: "code",
    client_id: "ssra-staff-console",
    redirect_uri: `${TARGET_URL}/signin/callback`,
    scope: "openid profile email",
    code_challenge: pkce.challenge,
    code_challenge_method: "S256",
    state: pkce.state,
  }).toString();
  const authHtml = await (
    await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth?${qs}`)
  ).text();
  check(
    "security.sso_no_passkey_shortcut_buttons",
    !authHtml.includes("kc-passkey-admin") && !authHtml.includes("kc-passkey-grid"),
    `hasPasskeyBtn=${authHtml.includes("kc-passkey-admin")}`,
  );
  const pkPost = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth`, {
    form: {
      mode: "passkey",
      passkey_role: "ssra_admin",
      client_id: "ssra-staff-console",
      redirect_uri: `${TARGET_URL}/signin/callback`,
      code_challenge: pkce.challenge,
      code_challenge_method: "S256",
      state: pkce.state,
    },
    maxRedirects: 0,
  });
  check("security.passkey_bypass_post_400", pkPost.status() === 400, `status=${pkPost.status()}`);
}

function rawGetStatus(baseUrl, rawPath) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (status) => {
      if (!settled) {
        settled = true;
        resolve(status);
      }
    };
    const parsed = new URL(baseUrl);
    const mod = parsed.protocol === "https:" ? https : http;
    const req = mod.request(
      {
        hostname: parsed.hostname,
        port: parsed.port || (parsed.protocol === "https:" ? 443 : 80),
        path: rawPath,
        method: "GET",
      },
      (res) => {
        res.on("error", () => done(0));
        res.resume();
        res.on("end", () => done(res.statusCode || 0));
      },
    );
    req.setTimeout(10_000, () => {
      req.destroy();
      done(0);
    });
    req.on("error", () => done(0));
    req.end();
  });
}

// Path-traversal still blocked (raw pathname only, sent unnormalized on the wire)
for (const [label, badPath] of [
  ["security.traversal_dotdot", "/%2e%2e/etc/passwd"],
  ["security.traversal_encoded_slash", "/admin%2fflags"],
  ["security.traversal_nul", "/en%00"],
  ["security.traversal_query_nul", "/en?q=%00"],
]) {
  const status = await rawGetStatus(TARGET_URL, badPath);
  check(label, status === 400, `status=${status}`);
}

// Missing PKCE rejected, unregistered redirect_uri rejected, valid URL-encoded redirect_uri accepted
const badAuthGet = await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth`);
check("oidc.auth_requires_pkce", badAuthGet.status() === 400, `status=${badAuthGet.status()}`);

{
  const pkce = makePkce();
  const badRedirectQs = new URLSearchParams({
    response_type: "code",
    client_id: "ssra-staff-console",
    redirect_uri: "https://evil.example/signin/callback",
    scope: "openid profile email",
    code_challenge: pkce.challenge,
    code_challenge_method: "S256",
    state: pkce.state,
  }).toString();
  const rBad = await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth?${badRedirectQs}`);
  check("oidc.unregistered_redirect_uri_400", rBad.status() === 400, `status=${rBad.status()}`);

  const validQs = new URLSearchParams({
    response_type: "code",
    client_id: "ssra-staff-console",
    redirect_uri: `${TARGET_URL}/signin/callback`,
    scope: "openid profile email",
    code_challenge: pkce.challenge,
    code_challenge_method: "S256",
    state: pkce.state,
    nonce: pkce.nonce,
    acr_values: "urn:ssra:acr:passkey",
  }).toString();
  const rOk = await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth?${validQs}`);
  check("oidc.auth_get_with_redirect_uri_200", rOk.status() === 200, `status=${rOk.status()}`);
}

// Invalid credentials rejected (401)
{
  const pkce = makePkce();
  const badLogin = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth`, {
    form: {
      mode: "signin",
      client_id: "ssra-staff-console",
      redirect_uri: `${TARGET_URL}/signin/callback`,
      code_challenge: pkce.challenge,
      code_challenge_method: "S256",
      state: pkce.state,
      nonce: pkce.nonce,
      username: ACCOUNTS[0].email,
      password: "WrongPassword999!",
    },
    maxRedirects: 0,
  });
  check("oidc.invalid_password_401", badLogin.status() === 401, `status=${badLogin.status()}`);
}

// Per-account Authorization Code + PKCE S256 + Callback GET + Token + Replay + UserInfo
for (const acc of ACCOUNTS) {
  const pkce = makePkce();
  const authPost = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth`, {
    form: {
      mode: "signin",
      client_id: "ssra-staff-console",
      redirect_uri: `${TARGET_URL}/signin/callback`,
      code_challenge: pkce.challenge,
      code_challenge_method: "S256",
      state: pkce.state,
      nonce: pkce.nonce,
      username: acc.email,
      password: acc.password,
    },
    maxRedirects: 0,
  });
  const loc = authPost.headers()["location"] || "";
  const locUrl = loc ? new URL(loc, TARGET_URL) : null;
  const code = locUrl?.searchParams.get("code") || "";
  const retState = locUrl?.searchParams.get("state") || "";
  const retIss = locUrl?.searchParams.get("iss") || "";
  check(
    `oidc.${acc.key}.authorize_303`,
    authPost.status() === 303 &&
      locUrl?.pathname === "/signin/callback" &&
      Boolean(code) &&
      retState === pkce.state &&
      retIss === "https://sso.ssra.gov.ss/realms/ssra",
    `status=${authPost.status()} loc_path=${locUrl?.pathname} iss=${retIss}`,
  );

  const cbGet = loc ? await api.get(`${TARGET_URL}${loc}`) : null;
  check(`oidc.${acc.key}.callback_get_200`, cbGet?.status() === 200, `status=${cbGet?.status()}`);

  const tokRes = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/token`, {
    form: {
      code,
      code_verifier: pkce.verifier,
      client_id: "ssra-staff-console",
      redirect_uri: `${TARGET_URL}/signin/callback`,
    },
  });
  const tokJson = tokRes.ok() ? await tokRes.json() : {};
  const accessCheck = verifyJwtAgainstLiveJwks(tokJson.access_token);
  const idCheck = verifyJwtAgainstLiveJwks(tokJson.id_token);
  check(
    `oidc.${acc.key}.token_exchange`,
    tokRes.status() === 200 &&
      accessCheck.ok &&
      idCheck.ok &&
      accessCheck.claims?.acr === "urn:ssra:acr:pwd-reference" &&
      tokJson.account?.role === acc.role &&
      tokJson.account?.email === acc.email &&
      (!acc.staffId || tokJson.account?.staffId === acc.staffId) &&
      tokJson.account?.landingPath === acc.landingPath,
    `status=${tokRes.status()} eddsaAccess=${accessCheck.ok} eddsaId=${idCheck.ok} acr=${accessCheck.claims?.acr} role=${tokJson.account?.role}`,
  );

  const replayRes = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/token`, {
    form: {
      code,
      code_verifier: pkce.verifier,
      client_id: "ssra-staff-console",
      redirect_uri: `${TARGET_URL}/signin/callback`,
    },
  });
  check(`oidc.${acc.key}.code_replay_blocked`, replayRes.status() === 400, `status=${replayRes.status()}`);

  const uiProbe = await safeUserinfoProbe(api, tokJson.access_token || "");
  check(
    `oidc.${acc.key}.userinfo`,
    !uiProbe.transportError &&
      uiProbe.status === 200 &&
      uiProbe.json.email === acc.email &&
      Array.isArray(uiProbe.json.realm_access?.roles) &&
      uiProbe.json.realm_access.roles.includes(acc.role),
    uiProbe.transportError || `status=${uiProbe.status} roles=${JSON.stringify(uiProbe.json.realm_access?.roles)}`,
  );
}

// RFC 6749 §4.1.3 / RFC 9700: independent client_id and redirect_uri binding checks on fresh codes
{
  const acc = ACCOUNTS[0];
  for (const [label, overrideForm] of [
    [
      "oidc.token_client_binding_400",
      { client_id: "ssra-web-bff", redirect_uri: `${TARGET_URL}/signin/callback` },
    ],
    [
      "oidc.token_redirect_uri_binding_400",
      { client_id: "ssra-staff-console", redirect_uri: "/signin/callback" },
    ],
    [
      "oidc.token_missing_redirect_uri_400",
      { client_id: "ssra-staff-console" },
    ],
  ]) {
    const pkce = makePkce();
    const authResp = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/auth`, {
      form: {
        mode: "signin",
        client_id: "ssra-staff-console",
        redirect_uri: `${TARGET_URL}/signin/callback`,
        code_challenge: pkce.challenge,
        code_challenge_method: "S256",
        state: pkce.state,
        nonce: pkce.nonce,
        username: acc.email,
        password: acc.password,
      },
      maxRedirects: 0,
    });
    const freshCode = new URL(authResp.headers()["location"] || "/x", TARGET_URL).searchParams.get("code") || "";
    const badTok = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/token`, {
      form: {
        code: freshCode,
        code_verifier: pkce.verifier,
        ...overrideForm,
      },
    });
    check(label, badTok.status() === 400, `status=${badTok.status()}`);
  }
}

// Cross-site session-exchange & logout protections (RFC 10017 / ASVS 5.0 V10.6.2)
const csExch = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/session-exchange`, {
  headers: { "Sec-Fetch-Site": "cross-site" },
  form: { code: "x", code_verifier: "x", state: "x" },
});
check("oidc.session_exchange_cross_site_403", csExch.status() === 403, `status=${csExch.status()}`);

const csPostLogout = await api.post(`${TARGET_URL}/realms/ssra/protocol/openid-connect/logout`, {
  headers: { "Sec-Fetch-Site": "cross-site" },
});
check("oidc.post_logout_cross_site_403", csPostLogout.status() === 403, `status=${csPostLogout.status()}`);

const csGetLogout = await api.get(`${TARGET_URL}/realms/ssra/protocol/openid-connect/logout`, {
  headers: { "Sec-Fetch-Site": "cross-site" },
  maxRedirects: 0,
});
check("oidc.get_logout_forced_blocked_403", csGetLogout.status() === 403, `status=${csGetLogout.status()}`);

const logoutOpenRedir = await api.get(
  `${TARGET_URL}/realms/ssra/protocol/openid-connect/logout?post_logout_redirect_uri=https://evil.example/steal`,
  { maxRedirects: 0 },
);
check(
  "oidc.logout_no_open_redirect",
  logoutOpenRedir.status() === 303 &&
    logoutOpenRedir.headers()["location"] === "/signin" &&
    (logoutOpenRedir.headers()["clear-site-data"] || "").includes('"cookies"'),
  `status=${logoutOpenRedir.status()} loc=${logoutOpenRedir.headers()["location"]}`,
);

// Fail-closed API checks
for (const [label, routePath, expected] of [
  ["api.scorecard_403", "/api/scorecard", 403],
  ["api.flags_403", "/api/flags", 403],
  ["api.kill_switches_403", "/api/kill-switches", 403],
  ["api.v1_audit_403", "/v1/admin/audit-verify", 403],
  ["api.v1_turns_403", "/v1/turns", 403],
  ["api.admin_json_404", "/admin", 404],
  ["api.agent_json_404", "/agent", 404],
  ["api.analytics_json_404", "/analytics", 404],
]) {
  const r = await api.get(`${TARGET_URL}${routePath}`, { headers: { Accept: "application/json" } });
  check(label, r.status() === expected, `status=${r.status()}`);
}

await api.dispose();

// =========================================================================
// PART 2: LIVE BROWSER (PLAYWRIGHT CHROMIUM) SSO + DASHBOARD ISOLATION
// =========================================================================
const executablePath = fs.existsSync("/usr/bin/google-chrome") ? "/usr/bin/google-chrome" : undefined;
const browser = await chromium.launch({ executablePath });

try {
  // Full Keycloak SSO OIDC + PKCE S256 E2E + Dashboard Isolation + Server-Side Revocation per role
  for (const acc of ACCOUNTS) {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    try {
      await page.goto(`${TARGET_URL}/signin`, { waitUntil: "domcontentloaded" });
      await page.getByTestId("keycloak-signin-btn").click();
      await page.waitForURL((u) => isTrustedAuthPageUrl(u), { timeout: 15_000 });
      await page.getByTestId("kc-login-username").waitFor({ state: "visible", timeout: 10_000 });
      await page.getByTestId("kc-login-username").fill(acc.email);
      await page.getByTestId("kc-login-password").fill(acc.password);
      await page.getByTestId("kc-login-submit-btn").click();
      await page.waitForURL((u) => new URL(u).pathname === acc.landingPath, { timeout: 20_000 });

      const cookies = await ctx.cookies();
      const sessCookie = cookies.find((c) => c.name === expectedSessionCookieName);
      check(
        `browser.sso_pkce.${acc.key}.landing_and_cookie`,
        new URL(page.url()).pathname === acc.landingPath &&
          Boolean(sessCookie) &&
          sessCookie.httpOnly === true &&
          (!isHttpsTarget || sessCookie.secure === true),
        `landed=${new URL(page.url()).pathname} cookie=${sessCookie?.name} httpOnly=${sessCookie?.httpOnly} secure=${sessCookie?.secure}`,
      );

      if (acc.role === "ssra_admin") {
        const pill = await page.getByTestId("authenticated-session-pill").innerText();
        check("isolation.admin.session_pill", pill.includes(acc.displayHint), pill);
        const personaHidden = await page
          .locator("#staff-preview-persona-group")
          .evaluate((el) => el.classList.contains("is-hidden"));
        check("isolation.admin.persona_switcher_hidden", personaHidden, `hidden=${personaHidden}`);
        const railHrefs = await page
          .locator("#staff-rail-groups a")
          .evaluateAll((els) => els.map((e) => e.getAttribute("href")));
        check(
          "isolation.admin.rail_destinations",
          railHrefs.includes("/admin") &&
            railHrefs.includes("/admin/flags") &&
            railHrefs.includes("/admin/audit") &&
            railHrefs.includes("/analytics"),
          `count=${railHrefs.length}`,
        );
        await page.goto(`${TARGET_URL}/admin/flags`, { waitUntil: "domcontentloaded" });
        check(
          "isolation.admin.flags_controls_visible",
          new URL(page.url()).pathname === "/admin/flags" &&
            (await page.locator("[data-set-degrade]").count()) === 5,
          `path=${new URL(page.url()).pathname}`,
        );
        const apiStatus = await page.evaluate(async () => (await fetch("/api/scorecard")).status);
        check("isolation.admin.api_still_fail_closed_403", apiStatus === 403, `status=${apiStatus}`);
      }

      if (acc.role === "ssra_staff") {
        const pill = await page.getByTestId("authenticated-session-pill").innerText();
        check("isolation.staff.session_pill", pill.includes(acc.displayHint), pill);
        const personaHidden = await page
          .locator("#staff-preview-persona-group")
          .evaluate((el) => el.classList.contains("is-hidden"));
        check("isolation.staff.persona_switcher_hidden", personaHidden, `hidden=${personaHidden}`);
        const railHrefs = await page
          .locator("#staff-rail-groups a")
          .evaluateAll((els) => els.map((e) => e.getAttribute("href")));
        check(
          "isolation.staff.rail_excludes_admin_audit_analytics",
          !railHrefs.includes("/admin") &&
            !railHrefs.includes("/admin/flags") &&
            !railHrefs.includes("/admin/audit") &&
            !railHrefs.includes("/admin/replay") &&
            !railHrefs.includes("/admin/quality") &&
            !railHrefs.includes("/admin/overrides") &&
            !railHrefs.includes("/admin/outbox") &&
            !railHrefs.includes("/analytics") &&
            !railHrefs.includes("/analytics/evaluation"),
          `railHrefs=${railHrefs.join(",")}`,
        );

        for (const restricted of [
          "/admin",
          "/admin/flags",
          "/admin/audit",
          "/admin/replay",
          "/admin/quality",
          "/admin/overrides",
          "/admin/outbox",
          "/analytics",
          "/analytics/evaluation",
        ]) {
          await page.goto(`${TARGET_URL}${restricted}`, { waitUntil: "domcontentloaded" });
          const finalPath = new URL(page.url()).pathname;
          check(
            `isolation.staff.blocked_from_${restricted.replace(/\//g, "_")}`,
            finalPath === "/agent",
            `tried=${restricted} final=${finalPath}`,
          );
        }
      }

      if (acc.role === "ssra_auditor") {
        const pill = await page.getByTestId("authenticated-session-pill").innerText();
        check("isolation.auditor.session_pill", pill.includes(acc.displayHint), pill);
        const personaHidden = await page
          .locator("#staff-preview-persona-group")
          .evaluate((el) => el.classList.contains("is-hidden"));
        check("isolation.auditor.persona_switcher_hidden", personaHidden, `hidden=${personaHidden}`);

        await page.goto(`${TARGET_URL}/agent`, { waitUntil: "domcontentloaded" });
        check(
          "isolation.auditor.agent_readonly",
          (await page.getByTestId("auditor-readonly-notice").count()) > 0 &&
            (await page.locator("#approve-send-btn").count()) === 0 &&
            (await page.locator("#maker-checker-btn").count()) === 0,
          `notice=${await page.getByTestId("auditor-readonly-notice").count()}`,
        );

        await page.goto(`${TARGET_URL}/calls`, { waitUntil: "domcontentloaded" });
        check(
          "isolation.auditor.calls_readonly",
          (await page.getByTestId("auditor-readonly-notice").count()) > 0 &&
            (await page.locator("#takeover-call-btn").count()) === 0,
          `notice=${await page.getByTestId("auditor-readonly-notice").count()}`,
        );

        await page.goto(`${TARGET_URL}/admin/flags`, { waitUntil: "domcontentloaded" });
        check(
          "isolation.auditor.flags_readonly",
          (await page.getByTestId("auditor-readonly-notice").count()) > 0 &&
            (await page.locator("[data-set-degrade]").count()) === 0 &&
            (await page.locator("[data-toggle-flag]").count()) === 0,
          `notice=${await page.getByTestId("auditor-readonly-notice").count()}`,
        );
      }

      if (acc.role === "verified_taxpayer") {
        const railSignInText = await page.locator("#rail-signin-btn").innerText();
        check(
          "isolation.taxpayer.web_session_shown",
          railSignInText.includes("Amina") || railSignInText.includes("My Account"),
          `railBtn=${railSignInText}`,
        );
        for (const staffPath of ["/admin", "/agent", "/analytics", "/admin/flags", "/admin/audit"]) {
          await page.goto(`${TARGET_URL}${staffPath}`, { waitUntil: "domcontentloaded" });
          const finalPath = new URL(page.url()).pathname;
          check(
            `isolation.taxpayer.redirected_from_${staffPath.replace(/\//g, "_")}`,
            finalPath === "/en",
            `tried=${staffPath} final=${finalPath}`,
          );
        }
      }

      // Verify sign-out clears BOTH localStorage AND the HttpOnly session cookie AND revokes token server-side
      const tokenBeforeLogout = sessCookie?.value || "";
      const uiBeforeLogout = tokenBeforeLogout
        ? await safeUserinfoProbe(ctx.request, tokenBeforeLogout)
        : { status: 0, json: {}, transportError: "MISSING_TOKEN" };
      check(
        `browser.signout.${acc.key}.token_active_before_logout`,
        !uiBeforeLogout.transportError &&
          uiBeforeLogout.status === 200 &&
          uiBeforeLogout.json.email === acc.email,
        uiBeforeLogout.transportError || `status=${uiBeforeLogout.status}`,
      );
      if (acc.role !== "verified_taxpayer") {
        await page.getByTestId("ops-signout-btn").click();
        await page.waitForURL((u) => new URL(u).pathname === "/signin", { timeout: 15_000 });
      } else {
        await page.goto(`${TARGET_URL}/en`, { waitUntil: "domcontentloaded" });
        const logoutRespPromise = page.waitForResponse(
          (r) => r.url().includes("/realms/ssra/protocol/openid-connect/logout"),
          { timeout: 10_000 },
        );
        await page.locator("#rail-register-btn").click();
        await logoutRespPromise.catch(() => null);
        await page.waitForFunction(
          () => localStorage.getItem("ssra-authenticated-session-v1") === null,
          null,
          { timeout: 5_000 },
        );
      }
      const afterCookies = await ctx.cookies();
      const cookieAfter = afterCookies.find((c) => c.name === expectedSessionCookieName);
      const storageAfter = await page.evaluate(() =>
        localStorage.getItem("ssra-authenticated-session-v1"),
      );
      const uiAfterLogout = tokenBeforeLogout
        ? await safeUserinfoProbe(ctx.request, tokenBeforeLogout)
        : { status: 0, json: {}, transportError: "MISSING_TOKEN" };
      check(
        `browser.signout.${acc.key}.revokes_cookie_and_token`,
        !cookieAfter &&
          storageAfter === null &&
          !uiAfterLogout.transportError &&
          uiAfterLogout.status === 401,
        uiAfterLogout.transportError ||
          `cookieGone=${!cookieAfter} storageNull=${storageAfter === null} userinfoAfter=${uiAfterLogout.status}`,
      );
    } catch (err) {
      check(`browser.sso_pkce.${acc.key}.error`, false, String(err.message).slice(0, 220));
    } finally {
      await ctx.close();
    }
  }

  // Test ?next=/admin/flags clamping via Keycloak SSO for staff & taxpayer (verifying first post-exchange doc request)
  for (const accKey of ["staff", "taxpayer"]) {
    const acc = ACCOUNTS.find((a) => a.key === accKey);
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    try {
      let seenSessionExchange = false;
      let firstPostExchangeDocPath = "";
      page.on("request", (req) => {
        const u = new URL(req.url());
        if (req.method() === "POST" && u.pathname === "/realms/ssra/protocol/openid-connect/session-exchange") {
          seenSessionExchange = true;
          return;
        }
        if (seenSessionExchange && !firstPostExchangeDocPath && req.resourceType() === "document") {
          firstPostExchangeDocPath = u.pathname;
        }
      });
      await page.goto(`${TARGET_URL}/signin?next=/admin/flags`, { waitUntil: "domcontentloaded" });
      await page.getByTestId("keycloak-signin-btn").click();
      await page.waitForURL((u) => isTrustedAuthPageUrl(u), { timeout: 15_000 });
      await page.getByTestId("kc-login-username").fill(acc.email);
      await page.getByTestId("kc-login-password").fill(acc.password);
      await page.getByTestId("kc-login-submit-btn").click();
      await page.waitForURL((u) => new URL(u).pathname === acc.landingPath, { timeout: 20_000 });
      check(
        `isolation.${accKey}.next_param_clamped_to_landing`,
        firstPostExchangeDocPath === acc.landingPath && new URL(page.url()).pathname === acc.landingPath,
        `firstDoc=${firstPostExchangeDocPath} landed=${new URL(page.url()).pathname} expected=${acc.landingPath}`,
      );
    } catch (err) {
      check(`isolation.${accKey}.next_param_clamped_to_landing`, false, String(err.message).slice(0, 200));
    } finally {
      await ctx.close();
    }
  }

  // Verify Keycloak SSO registration button on /signup renders registration form (HTTP 200)
  {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    try {
      await page.goto(`${TARGET_URL}/signup`, { waitUntil: "domcontentloaded" });
      await page.getByTestId("keycloak-signup-btn").click();
      await page.waitForURL((u) => isTrustedAuthPageUrl(u), { timeout: 15_000 });
      await page.getByTestId("kc-reg-email").waitFor({ state: "visible", timeout: 10_000 });
      check("browser.sso_pkce.signup_renders_register_form", true, "kc-reg-email visible");
    } catch (err) {
      check("browser.sso_pkce.signup_renders_register_form", false, String(err.message).slice(0, 200));
    } finally {
      await ctx.close();
    }
  }

  // Direct server-side POST /signin verification (including staff alias "agent") sets HttpOnly cookie & enforces isolation
  {
    const staffAcc = ACCOUNTS.find((a) => a.key === "staff");
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    try {
      await page.goto(`${TARGET_URL}/signin`, { waitUntil: "domcontentloaded" });
      await page.getByTestId("signin-email-input").fill("agent");
      await page.getByTestId("signin-password-input").fill(staffAcc.password);
      await page.getByTestId("console-signin-submit-btn").click();
      await page.waitForURL((u) => new URL(u).pathname === "/agent", { timeout: 15_000 });
      const cookies = await ctx.cookies();
      const directCookie = cookies.find((c) => c.name === expectedSessionCookieName);
      await page.goto(`${TARGET_URL}/admin`, { waitUntil: "domcontentloaded" });
      check(
        "browser.direct_post_signin.staff_alias_agent_cookie_and_isolation",
        Boolean(directCookie) &&
          directCookie.httpOnly === true &&
          (!isHttpsTarget || directCookie.secure === true) &&
          new URL(page.url()).pathname === "/agent",
        `cookie=${directCookie?.name} httpOnly=${directCookie?.httpOnly} afterAdmin=${new URL(page.url()).pathname}`,
      );
    } catch (err) {
      check(
        "browser.direct_post_signin.staff_alias_agent_cookie_and_isolation",
        false,
        String(err.message).slice(0, 200),
      );
    } finally {
      await ctx.close();
    }
  }

  // Verify forged callback with URL-encoded iss is rejected & query string scrubbed
  {
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    try {
      await page.goto(
        `${TARGET_URL}/signin/callback?code=fake_code&state=forged_state&iss=https%3A%2F%2Fevil.example`,
        { waitUntil: "domcontentloaded" },
      );
      const banner = await page.locator("#callback-status-banner").innerText();
      check(
        "security.forged_callback_rejected_and_scrubbed",
        /mismatch|not start/i.test(banner) && !page.url().includes("code="),
        `banner=${banner} url=${page.url()}`,
      );
    } catch (err) {
      check("security.forged_callback_rejected_and_scrubbed", false, String(err.message).slice(0, 200));
    } finally {
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}

const passed = results.filter((r) => r.ok).length;
const failed = results.filter((r) => !r.ok).length;
console.log(
  JSON.stringify(
    {
      target: TARGET_URL,
      summary: { total: results.length, passed, failed },
      failures,
      results,
    },
    null,
    2,
  ),
);
process.exitCode = failed > 0 ? 1 : 0;
