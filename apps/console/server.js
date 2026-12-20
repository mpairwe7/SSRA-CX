/**
 * Non-operational prototype preview server for the SSRA Assist Staff Console (`apps/console/server.js`).
 *
 * Serves the preview shell with security headers. Staff data and action routes are denied until
 * server-verified identity, role mapping, and audited API authorization are implemented.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";
import { loadEvalSummaryFromRepo } from "../../packages/ui/eval-summary.js";
import { renderOpsDashboardHtml } from "../../packages/ui/ops-console.js";
import {
  createRegisteredUsersStore,
  renderSessionHandoffHtml,
} from "../../packages/ui/server-auth.js";

const CONSOLE_STAFF_ALLOWED_ROUTES = new Set([
  "/agent",
  "/admin/tickets",
  "/calls",
  "/admin/discrepancies",
  "/admin/connectors",
]);
const CONSOLE_ALL_ROUTES = new Set([
  "/admin",
  "/agent",
  "/admin/tickets",
  "/calls",
  "/admin/quality",
  "/admin/audit",
  "/admin/replay",
  "/admin/flags",
  "/admin/discrepancies",
  "/admin/overrides",
  "/admin/outbox",
  "/admin/connectors",
  "/analytics",
  "/analytics/evaluation",
]);
const CONSOLE_ROUTE_ALIASES = Object.freeze({
  "/auditor": "/admin/audit",
  "/queue": "/agent",
  "/ops": "/admin",
});

function sanitizeConsoleNext(raw) {
  const trimmed = String(raw ?? "").trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || !/^[A-Za-z0-9/_-]*$/.test(trimmed)) {
    return "";
  }
  const seg = trimmed.split("/")[1] || "";
  if (["signin", "signup", "api", "v1", "realms"].includes(seg)) return "";
  return CONSOLE_ROUTE_ALIASES[trimmed] || trimmed;
}

function resolveConsoleTargetForRole(role, requestedNext, fallbackLanding) {
  const defaultLanding = fallbackLanding || "/admin";
  if (!requestedNext) return defaultLanding;
  if (role === "ssra_admin" || role === "ssra_auditor") {
    return CONSOLE_ALL_ROUTES.has(requestedNext) ? requestedNext : defaultLanding;
  }
  if (role === "ssra_staff") {
    return CONSOLE_STAFF_ALLOWED_ROUTES.has(requestedNext) ? requestedNext : "/agent";
  }
  return defaultLanding;
}

const CONSOLE_USERS_STORE = createRegisteredUsersStore(process.env.SSRA_CONSOLE_USERS_FILE || "");

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FONTS_DIR = path.resolve(__dirname, "../../packages/ui/fonts");
const ALLOWED_FONT_FILES = new Set([
  "IBMPlexSans-Regular.woff2",
  "IBMPlexSans-Medium.woff2",
  "IBMPlexSans-SemiBold.woff2",
  "IBMPlexMono-Regular.woff2",
]);
const FONT_CACHE = new Map();
function getFontAsset(fontName) {
  if (!ALLOWED_FONT_FILES.has(fontName)) return null;
  const fontPath = path.join(FONTS_DIR, fontName);
  try {
    const stat = fs.statSync(fontPath);
    const cached = FONT_CACHE.get(fontName);
    if (cached && cached.mtimeMs === stat.mtimeMs) {
      return cached;
    }
    const buffer = fs.readFileSync(fontPath);
    const etag = `"${crypto.createHash("sha256").update(buffer).digest("hex").slice(0, 32)}"`;
    const entry = {
      buffer,
      etag,
      byteLength: String(buffer.byteLength),
      mtimeMs: stat.mtimeMs,
    };
    FONT_CACHE.set(fontName, entry);
    return entry;
  } catch {
    return FONT_CACHE.get(fontName) ?? null;
  }
}
for (const fontName of ALLOWED_FONT_FILES) {
  getFontAsset(fontName);
}

const PORT = Number.parseInt(process.env.PORT ?? "3001", 10);
const HOSTNAME = process.env.HOSTNAME ?? "0.0.0.0";
const VALID_HOST_RE = /^[A-Za-z0-9.[\]:-]+$/;
const ALLOWED_METHODS = new Set(["GET", "HEAD", "POST", "OPTIONS"]);
const CONSUMED_LOGOUT_JTIS = new Map();
const MAX_LOGOUT_JTIS = 4096;

function consumeLogoutJti(jti, nowSec, expSec) {
  for (const [key, expiry] of CONSUMED_LOGOUT_JTIS) {
    if (expiry <= nowSec) CONSUMED_LOGOUT_JTIS.delete(key);
  }
  if (CONSUMED_LOGOUT_JTIS.has(jti) || CONSUMED_LOGOUT_JTIS.size >= MAX_LOGOUT_JTIS) {
    return false;
  }
  CONSUMED_LOGOUT_JTIS.set(jti, Math.max(expSec, nowSec + 120));
  return true;
}
function denyStaffApi(res, secHeaders) {
  res.writeHead(403, {
    "Content-Type": "application/json",
    "Cache-Control": "no-store",
    ...secHeaders,
  });
  res.end(JSON.stringify({ error: "AUTHENTICATED_STAFF_SESSION_REQUIRED" }));
}

async function readConsoleBody(req) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > 262_144) {
      throw new Error("PAYLOAD_TOO_LARGE");
    }
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf-8");
}

function buildConsoleHeaders(nonce) {
  return {
    "Content-Security-Policy": `default-src 'self'; script-src 'nonce-${nonce}' 'strict-dynamic'; style-src 'self' 'nonce-${nonce}'; font-src 'self' data:; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; require-trusted-types-for 'script'; trusted-types ssra-ops-html`,
    "X-Nonce": nonce,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), payment=(), usb=()",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains; preload",
    "Cache-Control": "private, no-cache, no-store, must-revalidate",
  };
}

function acceptsEncoding(acceptEncHeader, targetCoding) {
  let explicitQ = null;
  let wildcardQ = null;
  for (const part of String(acceptEncHeader ?? "").split(",")) {
    const [rawName, ...params] = part.trim().split(";");
    const name = rawName.trim().toLowerCase();
    if (!name) continue;
    let q = 1;
    for (const p of params) {
      const [k, v] = p.split("=");
      if (k && k.trim().toLowerCase() === "q" && v !== undefined) {
        const parsed = Number.parseFloat(v.trim());
        q = Number.isFinite(parsed) ? parsed : 0;
      }
    }
    if (name === targetCoding) {
      explicitQ = q;
    } else if (name === "*") {
      wildcardQ = q;
    }
  }
  if (explicitQ !== null) return explicitQ > 0;
  if (wildcardQ !== null) return wildcardQ > 0;
  return false;
}

function sendBodyWithCompression(req, res, statusCode, headers, bodyStr) {
  const isHead = String(req.method ?? "GET").toUpperCase() === "HEAD";
  const acceptEnc = String(req.headers["accept-encoding"] ?? "");
  const buf = Buffer.from(bodyStr, "utf-8");
  if (buf.length > 512 && acceptsEncoding(acceptEnc, "br")) {
    const compressed = zlib.brotliCompressSync(buf, {
      // Quality 5 measured smaller than quality 4 (which was larger than gzip level 6) for about 0.5 ms more CPU.
      params: {
        [zlib.constants.BROTLI_PARAM_QUALITY]: 5,
        [zlib.constants.BROTLI_PARAM_SIZE_HINT]: buf.length,
      },
    });
    res.writeHead(statusCode, {
      ...headers,
      "Content-Encoding": "br",
      "Content-Length": String(compressed.byteLength),
      Vary: "Accept-Encoding",
    });
    res.end(isHead ? undefined : compressed);
    return;
  }
  if (buf.length > 512 && acceptsEncoding(acceptEnc, "gzip")) {
    const compressed = zlib.gzipSync(buf, { level: 6 });
    res.writeHead(statusCode, {
      ...headers,
      "Content-Encoding": "gzip",
      "Content-Length": String(compressed.byteLength),
      Vary: "Accept-Encoding",
    });
    res.end(isHead ? undefined : compressed);
    return;
  }
  res.writeHead(statusCode, {
    ...headers,
    "Content-Length": String(buf.byteLength),
  });
  res.end(isHead ? undefined : buf);
}

const server = http.createServer(async (req, res) => {
  const nonce = crypto.randomBytes(16).toString("base64");
  const secHeaders = buildConsoleHeaders(nonce);
  const method = String(req.method ?? "GET").toUpperCase();
  if (!ALLOWED_METHODS.has(method)) {
    res.writeHead(405, {
      "Content-Type": "application/json",
      Allow: "GET, HEAD, POST, OPTIONS",
      ...secHeaders,
    });
    res.end(JSON.stringify({ error: "METHOD_NOT_ALLOWED" }));
    return;
  }

  const hostHeader = String(req.headers.host ?? "localhost");
  if (!VALID_HOST_RE.test(hostHeader)) {
    res.writeHead(400, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: "INVALID_HOST_HEADER" }));
    return;
  }

  let pathname = "/";
  try {
    const rawTarget = req.url ?? "/";
    if (!rawTarget.startsWith("/")) {
      throw new Error("INVALID_TARGET");
    }
    pathname = new URL(rawTarget, "http://127.0.0.1").pathname;
  } catch {
    res.writeHead(400, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: "INVALID_REQUEST_TARGET" }));
    return;
  }

  const isGetOrHead = method === "GET" || method === "HEAD";
  if (isGetOrHead && pathname === "/robots.txt") {
    res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8", ...secHeaders });
    res.end("User-agent: *\nAllow: /\nDisallow: /api/\nDisallow: /v1/\n");
    return;
  }

  if (isGetOrHead && pathname.startsWith("/fonts/")) {
    const fontName = pathname.slice("/fonts/".length);
    const cached = getFontAsset(fontName);
    if (cached) {
      const fontHeaders = {
        ...secHeaders,
        "Content-Type": "font/woff2",
        "Cache-Control": "public, max-age=31536000, immutable",
        ETag: cached.etag,
      };
      if (req.headers["if-none-match"] === cached.etag) {
        res.writeHead(304, fontHeaders);
        res.end();
        return;
      }
      res.writeHead(200, {
        ...fontHeaders,
        "Content-Length": cached.byteLength,
      });
      res.end(method === "HEAD" ? undefined : cached.buffer);
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json", ...secHeaders });
    res.end(method === "HEAD" ? undefined : JSON.stringify({ error: "FONT_NOT_FOUND" }));
    return;
  }

  if (isGetOrHead && (pathname === "/healthz" || pathname === "/health")) {
    res.writeHead(200, { "Content-Type": "application/json", ...secHeaders });
    res.end(
      JSON.stringify({
        status: "ok",
        service: "ssra-console-preview",
      }),
    );
    return;
  }

  if (
    pathname !== "/api/auth/backchannel-logout" &&
    (pathname.startsWith("/api/") || pathname.startsWith("/v1/"))
  ) {
    denyStaffApi(res, secHeaders);
    return;
  }

  if (method === "POST" && pathname === "/api/auth/backchannel-logout") {
    try {
      const rawBody = await readConsoleBody(req);
      const tokenParam = rawBody.startsWith("{")
        ? String(JSON.parse(rawBody).logout_token ?? "")
        : String(new URLSearchParams(rawBody).get("logout_token") ?? "");
      const parts = tokenParam.trim().split(".");
      if (parts.length !== 3 || !parts[0] || !parts[1] || !parts[2]) {
        res.writeHead(400, {
          "Content-Type": "application/json",
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end(JSON.stringify({ error: "UNSIGNED_OR_MALFORMED_LOGOUT_JWT" }));
        return;
      }
      const hdr = JSON.parse(Buffer.from(parts[0], "base64url").toString("utf-8"));
      const pld = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf-8"));
      const signingInput = Buffer.from(`${parts[0]}.${parts[1]}`, "utf-8");
      const actualSig = Buffer.from(parts[2], "base64url");
      const publicKeyPem = process.env.KEYCLOAK_LOGOUT_PUBLIC_KEY ?? "";
      const verifyKey = process.env.KEYCLOAK_LOGOUT_VERIFY_KEY ?? "";
      let sigOk = false;
      if (publicKeyPem && ["ES256", "RS256", "PS256", "EdDSA"].includes(hdr?.alg)) {
        if (hdr.alg === "EdDSA") {
          sigOk = crypto.verify(null, signingInput, publicKeyPem, actualSig);
        } else if (hdr.alg === "ES256") {
          sigOk = crypto.verify(
            "sha256",
            signingInput,
            { key: publicKeyPem, dsaEncoding: "ieee-p1363" },
            actualSig,
          );
        } else if (hdr.alg === "PS256") {
          sigOk = crypto.verify(
            "sha256",
            signingInput,
            {
              key: publicKeyPem,
              padding: crypto.constants.RSA_PKCS1_PSS_PADDING,
              saltLength: crypto.constants.RSA_PSS_SALTLEN_DIGEST,
            },
            actualSig,
          );
        } else {
          sigOk = crypto.verify("sha256", signingInput, publicKeyPem, actualSig);
        }
      } else if (verifyKey && ["ES256", "RS256", "PS256", "EdDSA"].includes(hdr?.alg)) {
        const expectedSig = crypto.createHmac("sha256", verifyKey).update(signingInput).digest();
        sigOk =
          expectedSig.length === actualSig.length && crypto.timingSafeEqual(expectedSig, actualSig);
      }
      const nowSec = Math.floor(Date.now() / 1000);
      const claimsOk =
        sigOk &&
        hdr?.typ === "logout+jwt" &&
        pld?.iss === "https://sso.ssra.gov.ss/realms/ssra" &&
        pld?.aud === "ssra-staff-console" &&
        pld?.nonce === undefined &&
        typeof pld?.jti === "string" &&
        typeof pld?.iat === "number" &&
        typeof pld?.exp === "number" &&
        nowSec < pld.exp &&
        Math.abs(nowSec - pld.iat) <= 120 &&
        Boolean(pld?.events?.["http://schemas.openid.net/event/backchannel-logout"]) &&
        Boolean(pld?.sid || pld?.sub);
      if (!claimsOk || !consumeLogoutJti(pld.jti, nowSec, pld.exp)) {
        res.writeHead(400, {
          "Content-Type": "application/json",
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end(JSON.stringify({ error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" }));
        return;
      }
      res.writeHead(200, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        "Clear-Site-Data": '"cache", "cookies", "storage"',
        ...secHeaders,
      });
      res.end(JSON.stringify({ status: "logged_out", client_id: "ssra-staff-console" }));
    } catch {
      res.writeHead(400, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        ...secHeaders,
      });
      res.end(JSON.stringify({ error: "INVALID_BACKCHANNEL_LOGOUT_REQUEST" }));
    }
    return;
  }

  if (method === "POST" && (pathname === "/signin" || pathname === "/signup")) {
    const protoHdr = String(req.headers["x-forwarded-proto"] ?? "")
      .split(",")[0]
      ?.trim()
      .toLowerCase();
    const expectedOrigin = `${protoHdr === "https" ? "https" : "http"}://${hostHeader}`;
    const secFetchSite = String(req.headers["sec-fetch-site"] ?? "").toLowerCase();
    const rawOrigin = req.headers.origin;
    let originOk = true;
    if (
      secFetchSite &&
      secFetchSite !== "same-origin" &&
      secFetchSite !== "same-site" &&
      secFetchSite !== "none"
    ) {
      originOk = false;
    } else if (rawOrigin !== undefined) {
      const cleanOrigin = String(rawOrigin).trim();
      if (cleanOrigin.toLowerCase() === "null") {
        originOk = secFetchSite === "same-origin";
      } else {
        try {
          originOk = new URL(cleanOrigin).origin.toLowerCase() === expectedOrigin.toLowerCase();
        } catch {
          originOk = false;
        }
      }
    }
    if (!originOk) {
      res.writeHead(403, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        ...secHeaders,
      });
      res.end(JSON.stringify({ error: "CROSS_SITE_AUTH_FORBIDDEN" }));
      return;
    }
    try {
      const rawBody = await readConsoleBody(req);
      const form = new URLSearchParams(rawBody);
      if (pathname === "/signup") {
        // Standalone console only serves staff preview; taxpayer registration must establish its
        // session on the public web origin (WHATWG storage origin isolation).
        sendBodyWithCompression(
          req,
          res,
          403,
          { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
          renderOpsDashboardHtml("/signup", nonce, undefined, {
            authError:
              "Taxpayer account registration is served on the public SSRA Assist web portal, not the staff console origin.",
          }),
        );
        return;
      }

      const requestedNext = sanitizeConsoleNext(form.get("next"));
      const account = CONSOLE_USERS_STORE.verifyCredentials(
        form.get("username") || form.get("email") || "",
        form.get("password") || "",
      );
      if (!account) {
        sendBodyWithCompression(
          req,
          res,
          401,
          { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
          renderOpsDashboardHtml("/signin", nonce, undefined, {
            nextPath: requestedNext,
            authError:
              "Invalid email/username or password. Please verify your SSRA account credentials.",
          }),
        );
        return;
      }
      if (account.role === "verified_taxpayer") {
        sendBodyWithCompression(
          req,
          res,
          403,
          { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
          renderOpsDashboardHtml("/signin", nonce, undefined, {
            authError:
              "Taxpayer accounts must sign in on the public SSRA Assist web portal (staff console is restricted to SSRA personnel).",
          }),
        );
        return;
      }
      const targetPath = resolveConsoleTargetForRole(
        account.role,
        requestedNext,
        account.landingPath || "/admin",
      );
      sendBodyWithCompression(
        req,
        res,
        200,
        { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
        renderSessionHandoffHtml({
          nonce,
          account,
          targetPath,
        }),
      );
    } catch {
      res.writeHead(400, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ error: "INVALID_AUTH_REQUEST" }));
    }
    return;
  }

  sendBodyWithCompression(
    req,
    res,
    200,
    { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
    renderOpsDashboardHtml(pathname, nonce, undefined, {
      evalSummary: loadEvalSummaryFromRepo(),
    }),
  );
});

server.headersTimeout = 15_000;
server.requestTimeout = 35_000;
server.keepAliveTimeout = 5_000;

function shutdownConsoleGracefully() {
  server.closeIdleConnections?.();
  const forceTimer = setTimeout(() => process.exit(0), 2_000);
  forceTimer.unref?.();
  server.close(() => process.exit(0));
}
process.on("SIGTERM", shutdownConsoleGracefully);
process.on("SIGINT", shutdownConsoleGracefully);

server.listen(PORT, HOSTNAME, () => {
  process.stdout.write(`ssra-console listening on http://${HOSTNAME}:${PORT}\n`);
});
