/**
 * Production Node.js HTTP & BFF Server for the public SSRA Assist Taxpayer Web PWA (`apps/web/server.js`).
 *
 * Implements the October 2026 `chatv2` MainChat + Sidebar (`ConversationRail`, `ConversationSearch`, `AccountRail`, `SettingsDialog`),
 * and OWASP ASVS 5.0 / WCAG 2.2 AA / ADR-011 hardening:
 * - Republic of South Sudan & SSRA/NRA Natural Civic Palette (`#091310` Nile Dusk, `#F6F7F2` Savanna Cotton Paper, `#078930` Equatoria Green,
 *   `#0F47AF` White Nile Azure, `#F4C430` Guiding Star Gold, and `#DA121A` Sovereign Crimson)
 * - Shared-device Zero-PII storage hygiene (`T0`-only persistence in `localStorage`, PII scrubbing, `SSRA_LOGOUT_PURGE` dispatch)
 * - W3C Trusted Types (`setSafeHtml`) + 6-char `escapeHtml` (`&`, `<`, `>`, `"`, `'`, `` ` ``)
 * - Deterministic Offline Statutory Resilience Pack (`Part-IV-Sec-18-PAYE-Filing`, WHT, `etax.nra.gov.ss` verifier, SSRA Office Directory)
 *   + Network Information API 2G `lowDataMode` auto-detection
 * - All 7 Generative UI Card renderers (`BalanceCard`, `FilingStatusTimeline`, `PaymentInstructionsCard`, `CalculatorForm`,
 *   `CitationList`, `ConfirmActionSheet`, `HandoffCard`) + reviewed UI strings for `en`, `pga`, and `ar` (RTL); the other
 *   roadmap locales (`din`, `nus`, `bfa`, `zne`, `shk`) show English with a notice until reviewed (OQ-008)
 */

import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import zlib from "node:zlib";
import { loadEvalSummaryFromRepo } from "../../packages/ui/eval-summary.js";
import { ICONS } from "../../packages/ui/icons.js";
import { renderOpsDashboardHtml } from "../../packages/ui/ops-console.js";
import {
  createDurableRevocationStore,
  createEd25519OidcKeyMaterial,
  createRegisteredUsersStore,
  isReferenceMode,
  KEYCLOAK_CANONICAL_ISSUER,
  renderSessionHandoffHtml,
  retryAfterHeader,
  timingSafeStringEqual,
  verifyBackchannelLogoutJwt,
} from "../../packages/ui/server-auth.js";
import {
  renderThemeBootstrapScript,
  SSRA_PALETTE,
  SSRA_THEME_COLORS,
  SSRA_THEME_STORAGE_KEY,
} from "../../packages/ui/theme.js";
import { createDocumentSwitches, DOCUMENT_SWITCHES } from "./document-switches.js";
import { createRequestLimiter } from "./request-limits.js";

const DARK = SSRA_PALETTE.dark;
const HC = SSRA_PALETTE["high-contrast"];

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
const SW_PATH = path.join(__dirname, "public", "sw.js");
let cachedSwContent = "self.addEventListener('install', () => self.skipWaiting());";
let cachedSwMtimeMs = -1;
function getServiceWorkerContent() {
  try {
    const stat = fs.statSync(SW_PATH);
    if (stat.mtimeMs !== cachedSwMtimeMs) {
      cachedSwContent = fs.readFileSync(SW_PATH, "utf-8");
      cachedSwMtimeMs = stat.mtimeMs;
    }
  } catch {}
  return cachedSwContent;
}
getServiceWorkerContent();
// A tab can stay open for days. The page compares this with what the server says now (ADR-064).
const PAGE_VERSION = crypto
  .createHash("sha256")
  .update(fs.readFileSync(path.join(__dirname, "server.js")))
  .digest("hex")
  .slice(0, 12);
const PORT = Number.parseInt(process.env.PORT ?? "3000", 10);
const HOSTNAME = process.env.HOSTNAME ?? "0.0.0.0";
const INTERNAL_API_URL = (process.env.INTERNAL_API_URL ?? "http://ssra-api:8000").replace(
  /\/$/,
  "",
);
const INTERNAL_RUNTIME_URL = (
  process.env.INTERNAL_RUNTIME_URL ?? "http://ssra-agent-runtime:8001"
).replace(/\/$/, "");

const SUPPORTED_LOCALES = new Set(["en", "pga", "ar", "din", "nus", "bfa", "zne", "shk"]);
// Interface text exists only for the Phase 1 locales. Other locales show English until a
// qualified reviewer approves their strings (OQ-008), so the page language stays accurate.
const REVIEWED_UI_LOCALES = new Set(["en", "pga", "ar"]);
const RND_DISCLOSURES = Object.freeze({
  en: "R&D reference demo. Do not enter real taxpayer or confidential data. This is not an official SSRA service.",
  pga: "R&D demo. No put real taxpayer data or secret info. This no be an official SSRA service.",
  ar: "نسخة تجريبية للبحث والتطوير. لا تُدخل بيانات دافعي ضرائب حقيقية أو معلومات سرية. هذه ليست خدمة رسمية لهيئة الإيرادات في جنوب السودان.",
});
const VALID_HOST_RE = /^[A-Za-z0-9.[\]:-]+$/;
const VALID_OPAQUE_HEADER_RE = /^[\x21-\x7e]{1,128}$/;
const ALLOWED_METHODS = new Set(["GET", "HEAD", "POST", "OPTIONS"]);
const KNOWN_WEB_API_METHODS = Object.freeze({
  "/api/status": "GET, HEAD",
  "/api/voice/status": "GET, HEAD",
  "/api/turns": "POST",
  "/api/conversations/forget": "POST",
  "/api/chat/stream": "POST",
  "/api/voice/tts": "POST",
  "/api/voice/asr": "POST",
  "/api/voice/receptionist/turn": "POST",
  "/api/documents/capability": "GET, HEAD",
  "/api/documents/check": "POST",
  "/api/documents/ask": "POST",
  "/api/admin/document-switches": "GET, HEAD, POST",
  "/api/auth/backchannel-logout": "POST",
});
// Mirrors the runtime's thread-id rule so malformed ids fail here with a 400.
// The ids that this chat makes. A messaging channel builds its thread id from the sender's number, which
// can be guessed, so a browser may not name such a thread.
const WEB_THREAD_ID_RE = /^thr_web_[A-Za-z0-9_-]{1,96}$/;

function createTraceparent(existing) {
  if (typeof existing === "string" && /^00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]$/.test(existing)) {
    return existing;
  }
  const traceId = crypto.randomBytes(16).toString("hex");
  const spanId = crypto.randomBytes(8).toString("hex");
  return `00-${traceId}-${spanId}-01`;
}

function negotiateAcceptLanguage(acceptLanguage) {
  if (!acceptLanguage || typeof acceptLanguage !== "string") return "en";
  const parts = acceptLanguage.split(",");
  let bestLocale = "en";
  let bestQ = -1;
  for (const part of parts) {
    const [tagRaw = "", ...params] = part.trim().toLowerCase().split(";");
    const primary = tagRaw.split("-")[0]?.trim() ?? "";
    if (!SUPPORTED_LOCALES.has(primary)) continue;
    let q = 1.0;
    for (const p of params) {
      const t = p.trim();
      if (t.startsWith("q=")) {
        const parsed = Number(t.slice(2));
        q = Number.isFinite(parsed) ? parsed : 0;
      }
    }
    if (q > 0 && q <= 1 && q > bestQ) {
      bestQ = q;
      bestLocale = primary;
    }
  }
  return bestLocale;
}

const IS_HF_SPACE_EMBED = Boolean(
  process.env.SPACE_ID || process.env.SPACE_HOST || process.env.SSRA_HF_SPACE_EMBED === "1",
);
const IS_RND_DEPLOYMENT = process.env.SSRA_DEPLOYMENT_STAGE === "r-and-d";

function buildSecurityHeaders(nonce, allowHfSpaceEmbed = IS_HF_SPACE_EMBED) {
  const frameAncestors = allowHfSpaceEmbed
    ? "frame-ancestors 'self' https://huggingface.co"
    : "frame-ancestors 'none'";
  const headers = {
    "Content-Security-Policy": `default-src 'self'; script-src 'nonce-${nonce}' 'strict-dynamic'; style-src 'self' 'nonce-${nonce}'; font-src 'self' data:; connect-src 'self'; img-src 'self' data:; worker-src 'self'; manifest-src 'self'; object-src 'none'; ${frameAncestors}; base-uri 'self'; form-action 'self'; require-trusted-types-for 'script'; trusted-types ssra-web-html ssra-web-script-url ssra-ops-html`,
    "X-Nonce": nonce,
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": allowHfSpaceEmbed ? "cross-origin" : "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains; preload",
    "Permissions-Policy": "geolocation=(), microphone=(self), camera=(), payment=(), usb=()",
    "Cache-Control": "private, no-cache, no-store, must-revalidate",
    "X-SSRA-Page-Version": PAGE_VERSION,
  };
  if (!allowHfSpaceEmbed) {
    headers["X-Frame-Options"] = "DENY";
  }
  return headers;
}

function compactHtmlAssetBlocks(html) {
  return html
    .replace(/<style([^>]*)>([\s\S]*?)<\/style>/g, (_, attrs, css) => {
      const minCss = css
        .replace(/\/\*[\s\S]*?\*\//g, "")
        .replace(/\s+/g, " ")
        .replace(/\s*([{}:;,>~])\s*/g, "$1")
        .replace(/;}/g, "}")
        .trim();
      return `<style${attrs}>${minCss}</style>`;
    })
    .replace(/<script([^>]*)>([\s\S]*?)<\/script>/g, (_, attrs, js) => {
      const minJs = js
        .split("\n")
        .map((line) => line.trim())
        .filter((line) => line.length > 0 && !line.startsWith("//"))
        .join("\n");
      return `<script${attrs}>${minJs}</script>`;
    });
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
      // Quality 5 measured 6.8% smaller than quality 4 on this page for about 0.5 ms more CPU;
      // quality 4 was larger than gzip level 6.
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

function renderPwaShellHtml(locale, nonce, { attachmentsOn = true } = {}) {
  const uiLocale = REVIEWED_UI_LOCALES.has(locale) ? locale : "en";
  const dir = uiLocale === "ar" ? "rtl" : "ltr";
  const rawHtml = `<!DOCTYPE html>
<html lang="${uiLocale}" dir="${dir}" data-theme="light">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content" />
  <meta name="theme-color" content="${SSRA_THEME_COLORS.dark}" media="(prefers-color-scheme: dark)" />
  <meta name="theme-color" content="${SSRA_THEME_COLORS.light}" media="(prefers-color-scheme: light)" />
  <script nonce="${nonce}">${renderThemeBootstrapScript()}</script>
  <meta name="description" content="${IS_RND_DEPLOYMENT ? "R&D reference demo for SSRA Assist. Not an official SSRA service; do not enter real taxpayer or confidential data." : "SSRA Assist multilingual reference application."}" />
  <title>${IS_RND_DEPLOYMENT ? "SSRA Assist — R&D Reference Demo" : "SSRA Assist — South Sudan Revenue Authority"}</title>
  <meta name="format-detection" content="telephone=no, date=no, address=no, email=no" />
  <link rel="manifest" href="/manifest.webmanifest" />
  <link rel="preload" href="/fonts/IBMPlexSans-Regular.woff2" as="font" type="font/woff2" crossorigin />
  <link rel="preload" href="/fonts/IBMPlexSans-SemiBold.woff2" as="font" type="font/woff2" crossorigin />
  <style nonce="${nonce}">
    @font-face {
      font-family: "IBM Plex Sans";
      src: url("/fonts/IBMPlexSans-Regular.woff2") format("woff2");
      font-weight: 400;
      font-style: normal;
      font-display: swap;
    }
    @font-face {
      font-family: "IBM Plex Sans";
      src: url("/fonts/IBMPlexSans-Medium.woff2") format("woff2");
      font-weight: 500;
      font-style: normal;
      font-display: swap;
    }
    @font-face {
      font-family: "IBM Plex Sans";
      src: url("/fonts/IBMPlexSans-SemiBold.woff2") format("woff2");
      font-weight: 600;
      font-style: normal;
      font-display: swap;
    }
    @font-face {
      font-family: "IBM Plex Mono";
      src: url("/fonts/IBMPlexMono-Regular.woff2") format("woff2");
      font-weight: 400;
      font-style: normal;
      font-display: swap;
    }
    :root, :root[data-theme="light"] {
      color-scheme: light;
      --tw-bg-opacity: 1;
      --ssra-header-sidebar-bg: rgba(0, 93, 180, var(--tw-bg-opacity));
      --font-geist-sans: "IBM Plex Sans", "Aptos", "Avenir Next", "Trebuchet MS", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, system-ui, sans-serif;
      --font-geist-mono: "IBM Plex Mono", "Cascadia Code", "SFMono-Regular", "Fira Code", monospace;
      --font-sans: var(--font-geist-sans);
      --font-mono: var(--font-geist-mono);
      --bg-0: #FFFFFF;
      --bg-1: #F8FAFC;
      --bg-2: #F1F5F9;
      --surface-1: #F8FBFF;
      --surface-2: #F0F6FC;
      --surface-3: #E2EDF8;
      --surface-4: #D4E4F4;
      --surface-ink: rgba(0, 93, 180, var(--tw-bg-opacity));
      --border-0: rgba(0, 72, 145, 0.10);
      --border-1: rgba(0, 72, 145, 0.18);
      --border-2: rgba(0, 72, 145, 0.28);
      --text-0: #0B192C;
      --text-1: #1E293B;
      --text-2: #334155;
      --text-3: #475569;
      --ssra-green: #056824;
      --ssra-blue: #005DB4;
      --ssra-blue-bright: #004891;
      --ssra-gold: #7A4F00;
      --ssra-red: #B91C1C;
      --ssra-teal: #056824;
      --ssra-teal-light: #056824;
      --grad-primary: linear-gradient(135deg, #005DB4 0%, #056824 100%);
      --grad-gold: linear-gradient(135deg, #F4C430 0%, #D49B0B 100%);
      --grad-user: linear-gradient(135deg, rgba(0, 93, 180, 0.10), rgba(5, 104, 36, 0.08));
      --cv2-rail: 300px;
      --cv2-top-h: calc(60px + env(safe-area-inset-top, 0px));
      --cv2-spring: cubic-bezier(0.34, 1.35, 0.64, 1);
      --cv2-tap: 140ms;
      --cv2-accent: #005DB4;
      --cv2-accent-contrast: #FFFFFF;
      --cv2-accent-hover: #004891;
      --cv2-accent-soft: rgba(0, 93, 180, 0.10);
      --cv2-user-bubble: #EBF4FF;
      --cv2-user-bubble-border: rgba(0, 93, 180, 0.28);
      --cv2-focus: #005DB4;
      --success: #056824;
      --warning: #853A06;
      --danger: #B91C1C;
      --shadow-sm: 0 1px 3px rgba(0, 45, 98, 0.08), 0 2px 6px rgba(15, 23, 42, 0.04);
      --shadow-md: 0 6px 20px rgba(0, 45, 98, 0.08), 0 0 0 1px rgba(0, 72, 145, 0.06);
      --shadow-lg: 0 16px 44px rgba(0, 45, 98, 0.14), 0 0 0 1px rgba(0, 72, 145, 0.08);
      --radius-xs: 6px;
      --radius-sm: 10px;
      --radius-md: 14px;
      --radius-lg: 18px;
      --radius-xl: 24px;
      --radius-2xl: 32px;
      --radius-pill: 999px;
      --ghost-hover: rgba(15, 23, 42, 0.08);
      --ghost-active: rgba(15, 23, 42, 0.12);
      --rail-bg: #1E40AF;
      --rail-text: #FFFFFF;
      --rail-current: rgba(0, 0, 0, 0.18);
      --rail-hover: rgba(255, 255, 255, 0.12);
      --rail-active: rgba(255, 255, 255, 0.18);
      --rail-muted: rgba(255, 255, 255, 0.72);
      --rail-field: rgba(255, 255, 255, 0.12);
      --rail-field-hover: rgba(255, 255, 255, 0.2);
      --rail-cta-bg: #FFFFFF;
      --rail-cta-ink: #1E40AF;
      --rail-cta-hover: #E8EEFF;
      --tooltip-bg: #E8EAED;
      --tooltip-ink: #0B192C;
      --card-bg: #FFFFFF;
      --popover-bg: #FFFFFF;
      --modal-bg: #FFFFFF;
      --canvas-glow: radial-gradient(125% 125% at 50% -50%, #C7D2FE 40%, transparent 100%);
      --composer-border: rgba(11, 25, 44, 0.08);
      --composer-shadow: 0 1px 3px rgba(11, 25, 44, 0.06), 0 8px 28px rgba(11, 25, 44, 0.07);
      --composer-focus-shadow: 0 0 0 1px var(--ssra-blue), 0 8px 28px rgba(0, 45, 98, 0.10);
      --bubble-shadow: 0 4px 16px rgba(0, 45, 98, 0.07);
      --bubble-user-shadow: 0 2px 6px rgba(0, 93, 180, 0.06);
      --card-shadow: 0 2px 8px rgba(0, 45, 98, 0.05);
      --accent: #1E40AF;
      --accent-soft: #EEF2FF;
      --accent-pill: #E0E7FF;
      --btn-primary-bg: #004891;
      --btn-primary-hover: #005DB4;
      --on-primary: #FFFFFF;
      --seg-track: rgba(15, 23, 42, 0.05);
      --seg-active-bg: #FFFFFF;
      --seg-active-shadow: 0 1px 3px rgba(15, 23, 42, 0.16);
      --switch-off: rgba(15, 23, 42, 0.5);
      --switch-on-knob: #FFFFFF;
      --scrim: rgba(15, 23, 42, 0.32);
      --shadow-modal: 0 24px 64px rgba(15, 23, 42, 0.18);
      --focus-ring: #005DB4;
      --focus-ring-rail: #FFD60A;
      --focus-halo: rgba(0, 93, 180, 0.22);
      --status-online: #056824;
      --status-offline: #991B1B;
      --status-lowdata: #853A06;
    }
    /* Dark: #0A0A0A canvas with the light theme's top glow in indigo, Gemini's #1F1F1F sidebar (packages/ui/theme.js). */
    :root[data-theme="dark"] {
      color-scheme: dark;
      --bg-0: ${DARK.canvas};
      --bg-1: ${DARK.card};
      --bg-2: ${DARK.surface2};
      --surface-1: ${DARK.card};
      --surface-2: ${DARK.surface2};
      --surface-3: ${DARK.surface3};
      --surface-4: ${DARK.surface4};
      --border-0: ${DARK.border0};
      --border-1: ${DARK.border1};
      --border-2: ${DARK.border2};
      --text-0: ${DARK.text0};
      --text-1: ${DARK.text1};
      --text-2: ${DARK.text2};
      --text-3: ${DARK.text3};
      --ssra-green: ${DARK.good};
      --ssra-blue: ${DARK.accent};
      --ssra-blue-bright: ${DARK.accent};
      --ssra-gold: ${DARK.warn};
      --ssra-red: ${DARK.bad};
      --ssra-teal: ${DARK.good};
      --ssra-teal-light: ${DARK.good};
      --cv2-user-bubble: ${DARK.surface2};
      --cv2-user-bubble-border: transparent;
      --success: ${DARK.good};
      --warning: ${DARK.warn};
      --danger: ${DARK.bad};
      --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.4);
      --shadow-md: 0 8px 24px rgba(0, 0, 0, 0.42);
      --shadow-lg: 0 16px 44px rgba(0, 0, 0, 0.55), 0 0 0 1px ${DARK.border0};
      --ghost-hover: ${DARK.ghostHover};
      --ghost-active: ${DARK.ghostActive};
      --rail-bg: ${DARK.railBg};
      --rail-text: ${DARK.railText};
      --rail-current: ${DARK.railCurrent};
      --rail-hover: ${DARK.railHover};
      --rail-active: ${DARK.railActive};
      --rail-muted: ${DARK.railMuted};
      --rail-field: ${DARK.railField};
      --rail-field-hover: ${DARK.railFieldHover};
      --rail-cta-bg: ${DARK.primary};
      --rail-cta-ink: ${DARK.primaryInk};
      --rail-cta-hover: ${DARK.primaryHover};
      --tooltip-bg: ${DARK.tooltipBg};
      --tooltip-ink: ${DARK.tooltipInk};
      --card-bg: ${DARK.card};
      --popover-bg: ${DARK.popover};
      --modal-bg: ${DARK.card};
      --canvas-glow: radial-gradient(125% 125% at 50% -50%, ${DARK.glow} 40%, transparent 100%);
      --composer-border: ${DARK.border0};
      --composer-shadow: 0 8px 28px rgba(0, 0, 0, 0.35);
      --composer-focus-shadow: 0 0 0 1px ${DARK.accent}, 0 8px 28px rgba(0, 0, 0, 0.35);
      --bubble-shadow: none;
      --bubble-user-shadow: none;
      --card-shadow: none;
      --accent: ${DARK.accent};
      --accent-soft: ${DARK.accentSoft};
      --accent-pill: ${DARK.accentPill};
      --btn-primary-bg: ${DARK.primary};
      --btn-primary-hover: ${DARK.primaryHover};
      --on-primary: ${DARK.primaryInk};
      --seg-track: rgba(255, 255, 255, 0.06);
      --seg-active-bg: ${DARK.surface4};
      --seg-active-shadow: 0 1px 3px rgba(0, 0, 0, 0.4);
      --switch-off: ${DARK.switchOff};
      --switch-on-knob: ${DARK.switchOnKnob};
      --scrim: ${DARK.scrim};
      --shadow-modal: 0 24px 64px rgba(0, 0, 0, 0.6);
      --focus-ring: ${DARK.focus};
      --focus-ring-rail: ${DARK.focus};
      --focus-halo: rgba(168, 199, 250, 0.25);
      --status-online: ${DARK.good};
      --status-offline: ${DARK.bad};
      --status-lowdata: ${DARK.warn};
    }
    /* High contrast: GitHub "Dark high contrast"-style palette; borders >= 3:1, yellow reserved for focus. */
    :root[data-theme="high-contrast"] {
      color-scheme: dark;
      --bg-0: ${HC.canvas};
      --bg-1: ${HC.canvas};
      --bg-2: ${HC.surface2};
      --surface-1: ${HC.surface2};
      --surface-2: ${HC.surface2};
      --surface-3: ${HC.surface3};
      --surface-4: ${HC.surface4};
      --border-0: ${HC.border0};
      --border-1: ${HC.border1};
      --border-2: ${HC.border2};
      --text-0: ${HC.text0};
      --text-1: ${HC.text1};
      --text-2: ${HC.text2};
      --text-3: ${HC.text3};
      --ssra-green: ${HC.good};
      --ssra-blue: ${HC.accent};
      --ssra-blue-bright: ${HC.accent};
      --ssra-gold: ${HC.warn};
      --ssra-red: ${HC.bad};
      --ssra-teal: ${HC.good};
      --ssra-teal-light: ${HC.good};
      --grad-primary: linear-gradient(135deg, ${HC.primary} 0%, ${HC.primary} 100%);
      --cv2-user-bubble: ${HC.surface2};
      --cv2-user-bubble-border: ${HC.border1};
      --success: ${HC.good};
      --warning: ${HC.warn};
      --danger: ${HC.bad};
      --shadow-sm: none;
      --shadow-md: none;
      --shadow-lg: none;
      --ghost-hover: ${HC.ghostHover};
      --ghost-active: ${HC.ghostActive};
      --rail-bg: ${HC.railBg};
      --rail-text: ${HC.railText};
      --rail-current: ${HC.railCurrent};
      --rail-hover: ${HC.railHover};
      --rail-active: ${HC.railActive};
      --rail-muted: ${HC.railMuted};
      --rail-field: ${HC.railField};
      --rail-field-hover: ${HC.railFieldHover};
      --rail-cta-bg: ${HC.primary};
      --rail-cta-ink: ${HC.primaryInk};
      --rail-cta-hover: ${HC.primaryHover};
      --tooltip-bg: ${HC.tooltipBg};
      --tooltip-ink: ${HC.tooltipInk};
      --card-bg: ${HC.card};
      --popover-bg: ${HC.popover};
      --modal-bg: ${HC.card};
      --canvas-glow: none;
      --composer-border: ${HC.border1};
      --composer-shadow: none;
      --composer-focus-shadow: 0 0 0 1px ${HC.accent};
      --bubble-shadow: none;
      --bubble-user-shadow: none;
      --card-shadow: none;
      --accent: ${HC.accent};
      --accent-soft: ${HC.accentSoft};
      --accent-pill: ${HC.accentPill};
      --btn-primary-bg: ${HC.primary};
      --btn-primary-hover: ${HC.primaryHover};
      --on-primary: ${HC.primaryInk};
      --seg-track: transparent;
      --seg-active-bg: ${HC.accentPill};
      --seg-active-shadow: inset 0 0 0 1px ${HC.accent};
      --switch-off: ${HC.switchOff};
      --switch-on-knob: ${HC.switchOnKnob};
      --scrim: ${HC.scrim};
      --shadow-modal: none;
      --focus-ring: ${HC.focus};
      --focus-ring-rail: ${HC.focus};
      --focus-halo: rgba(255, 214, 10, 0.3);
      --status-online: ${HC.good};
      --status-offline: ${HC.bad};
      --status-lowdata: ${HC.warn};
    }
    *, *::before, *::after { box-sizing: border-box; }
    :root { --keyboard-inset: 0px; }
    html, body {
      margin: 0; padding: 0; height: 100%; min-height: 100dvh;
      font-family: var(--font-sans); font-variant-numeric: tabular-nums lining-nums;
      -webkit-text-size-adjust: 100%; text-size-adjust: 100%;
      background: var(--bg-0); color: var(--text-1); overflow: hidden;
    }
    :root[dir="rtl"] body {
      font-family: "IBM Plex Sans Arabic", "Noto Sans Arabic", "Geeza Pro", "Segoe UI", Tahoma, sans-serif;
      letter-spacing: 0; line-height: 1.65;
    }
    :root[dir="rtl"] * { letter-spacing: 0 !important; }
    code, kbd { font-family: var(--font-mono); font-variant-numeric: tabular-nums lining-nums slashed-zero; }
    body::before {
      content: ""; position: fixed; inset: 0; z-index: -1; pointer-events: none;
      background:
        radial-gradient(ellipse 60% 50% at 18% 12%, rgba(0, 93, 180, 0.045), transparent 62%),
        radial-gradient(ellipse 50% 45% at 82% 28%, rgba(5, 104, 36, 0.035), transparent 56%),
        linear-gradient(180deg, #FFFFFF 0%, #F8FBFF 52%, #FFFFFF 100%);
    }
    :root[data-theme="dark"] body::before, :root[data-theme="high-contrast"] body::before { background: var(--bg-0); }
    .skip-link {
      position: absolute; inset-inline-start: 12px; top: -48px; z-index: 95; padding: 8px 14px;
      background: var(--bg-1); color: var(--text-0); border: 2px solid var(--ssra-gold);
      border-radius: 8px; font-weight: 600; font-size: 0.84rem; text-decoration: none;
    }
    .skip-link:focus { top: 10px; }

    /* App Shell Grid & Hover-Peek (chatv2/shell.css pattern) */
    .app-shell { display: grid; grid-template-columns: var(--cv2-rail, 300px) minmax(0, 1fr); height: 100dvh; width: 100%; }
    .rail-hotzone { display: none; }
    @media (min-width: 961px) {
      /* Fluid collapse: the rail track animates, and the rail hides only after it has slid shut. */
      .app-shell { transition: grid-template-columns 280ms cubic-bezier(0.22, 1, 0.36, 1); }
      .app-shell > .rail-wrap { grid-column: 1; width: 100%; height: 100dvh; overflow: hidden; transition: visibility 0s linear 0s; }
      .app-shell > .app-main-col { grid-column: 2; min-width: 0; }
      .app-shell[data-sidebar="open"] #header-rail-btn { display: none; }
      .app-shell[data-sidebar="collapsed"] { --cv2-rail: 0px; grid-template-columns: 0px minmax(0, 1fr); }
      .app-shell[data-sidebar="collapsed"]:not([data-rail-peek="true"]) .rail-wrap { visibility: hidden; pointer-events: none; transition: visibility 0s linear 280ms; }
      .rail-top, .rail-new-btn, .rail-list, .rail-footer { min-width: 276px; }
    }
    @media (min-width: 961px) and (hover: hover) {
      .app-shell[data-sidebar="collapsed"] .rail-hotzone {
        display: block; position: fixed; inset-block: 0; inset-inline-start: 0; width: 16px; z-index: 54;
      }
      .app-shell[data-sidebar="collapsed"][data-rail-peek="true"] .rail-wrap {
        position: fixed; inset: 0 auto 0 0; width: 300px; z-index: 55; visibility: visible; pointer-events: auto;
        box-shadow: 0 18px 48px rgba(0, 0, 0, 0.32); animation: railPeekIn 0.2s cubic-bezier(0.22, 1, 0.36, 1);
      }
      .app-shell[data-sidebar="collapsed"][data-rail-peek="true"] .rail-brand { display: none; }
      .app-shell[data-sidebar="collapsed"][data-rail-peek="true"] .rail-top-actions { margin-inline-start: 0; }
      :root[dir="rtl"] .app-shell[data-sidebar="collapsed"][data-rail-peek="true"] .rail-wrap {
        inset: 0 0 0 auto; animation: railPeekInRtl 0.2s cubic-bezier(0.22, 1, 0.36, 1);
      }
    }
    @keyframes railPeekIn { from { transform: translateX(-100%); } to { transform: translateX(0); } }
    @keyframes railPeekInRtl { from { transform: translateX(100%); } to { transform: translateX(0); } }
    .rail-mobile-backdrop { display: none; position: fixed; inset: 0; background: var(--scrim); z-index: 45; }
    @media (max-width: 960px) {
      .app-shell, .app-shell[data-sidebar="collapsed"] { grid-template-columns: minmax(0, 1fr); }
      .rail-wrap { position: fixed; inset: 0 auto 0 0; width: min(300px, 86vw); z-index: 50; transform: translateX(-100%); visibility: hidden; transition: transform 0.22s ease, visibility 0s linear 0.22s; }
      :root[dir="rtl"] .rail-wrap { inset: 0 0 0 auto; transform: translateX(100%); }
      .app-shell[data-mobile-rail="open"] .rail-wrap { transform: translateX(0); visibility: visible; transition: transform 0.22s ease, visibility 0s; }
      .app-shell[data-mobile-rail="open"] .rail-mobile-backdrop { display: block; }
    }

    /* ── Gemini-style Sidebar: fixed brand + New chat on top, fading scroll list, Sign in · Register · Settings footer ── */
    .rail-wrap {
      background: var(--rail-bg); color: var(--rail-text); display: flex; flex-direction: column;
      overflow: hidden; height: 100dvh; contain: paint;
    }
    .rail-top { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; padding: max(0.7rem, env(safe-area-inset-top)) max(0.6rem, env(safe-area-inset-right)) 0.35rem max(1.1rem, env(safe-area-inset-left)); }
    .rail-brand { display: flex; align-items: center; gap: 0.55rem; min-width: 0; font-weight: 500; font-size: 1.05rem; letter-spacing: -0.01em; color: var(--rail-text); white-space: nowrap; }
    .rail-mark { display: inline-flex; color: #FCD34D; }
    .rail-mark svg { width: 20px; height: 20px; }
    .rail-top-actions { display: flex; align-items: center; gap: 2px; }
    .rail-icon-btn {
      position: relative; width: 40px; height: 40px; border-radius: 50%; background: transparent;
      border: 1px solid transparent; color: var(--rail-text); cursor: pointer; flex-shrink: 0;
      display: inline-flex; align-items: center; justify-content: center; transition: background-color 160ms ease;
    }
    .rail-icon-btn svg { width: 18px; height: 18px; }
    .rail-icon-btn:hover { background: var(--rail-hover); }
    .rail-icon-btn:active { background: var(--rail-active); }
    @media (pointer: coarse) { .rail-icon-btn { width: 44px; height: 44px; } }
    /* Gemini-style tooltip: end-aligned so it stays inside the rail; hoverable and Escape-dismissible (WCAG 1.4.13). */
    @media (hover: hover) {
      .rail-icon-btn[data-tip]::after {
        content: attr(data-tip); position: absolute; top: calc(100% + 4px); inset-inline-end: 0; z-index: 70;
        padding: 0.35rem 0.65rem; border-radius: 8px; background: var(--tooltip-bg); color: var(--tooltip-ink);
        font-size: 0.75rem; font-weight: 500; line-height: 1.3; white-space: nowrap; box-shadow: 0 4px 14px rgba(0, 0, 0, 0.18);
        opacity: 0; visibility: hidden; transform: translateY(-2px);
        transition: opacity 120ms ease 150ms, transform 120ms ease 150ms, visibility 0s linear 270ms;
      }
      .rail-footer .rail-icon-btn[data-tip]::after { top: auto; bottom: calc(100% + 4px); transform: translateY(2px); }
      .rail-icon-btn[data-tip]:hover::after, .rail-icon-btn[data-tip]:focus-visible::after {
        opacity: 1; visibility: visible; transform: translateY(0);
        transition: opacity 120ms ease 350ms, transform 120ms ease 350ms, visibility 0s linear 350ms;
      }
      :root[data-tips-hidden] .rail-icon-btn[data-tip]::after { display: none; }
    }

    .rail-new-btn {
      display: flex; align-items: center; gap: 0.7rem; min-height: 40px; margin: 0.35rem 0.5rem 0.25rem; padding: 0 0.85rem 0 0.75rem;
      border: 1px solid transparent; border-radius: 999px; background: transparent; color: var(--rail-text);
      font: inherit; font-size: 0.8125rem; font-weight: 500; cursor: pointer; text-align: start; transition: background-color 200ms ease;
    }
    .rail-new-btn svg { width: 18px; height: 18px; flex-shrink: 0; }
    .rail-new-btn.is-current { background: var(--rail-current); }
    .rail-new-btn:hover, .rail-new-btn.is-current:hover { background: var(--rail-hover); }
    .rail-new-btn:active, .rail-new-btn.is-current:active { background: var(--rail-active); }
    .rail-new-label { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .rail-kbd { font: inherit; font-size: 0.75rem; font-weight: 400; color: var(--rail-muted); white-space: nowrap; opacity: 0; transition: opacity 160ms ease; }
    .rail-new-btn:hover .rail-kbd, .rail-new-btn:focus-visible .rail-kbd { opacity: 1; }
    @media (hover: none) { .rail-kbd { display: none; } }
    .rail-device-note { margin: 0 1.1rem 0.25rem; font-size: 0.75rem; line-height: 1.4; color: var(--rail-muted); }

    .rail-section-label { margin: 0; padding: 0.85rem 0.75rem 0.3rem; font-size: 0.75rem; font-weight: 500; color: var(--rail-muted); }
    .rail-list {
      --rail-fade-top: 0px; --rail-fade-bottom: 0px;
      flex: 1; overflow-y: auto; padding: 0.1rem 0.5rem 0.5rem; display: flex; flex-direction: column; gap: 2px;
      scrollbar-width: thin; scrollbar-color: rgba(255, 255, 255, 0.28) transparent;
      -webkit-mask-image: linear-gradient(to bottom, transparent 0, #000 var(--rail-fade-top), #000 calc(100% - var(--rail-fade-bottom)), transparent 100%);
      mask-image: linear-gradient(to bottom, transparent 0, #000 var(--rail-fade-top), #000 calc(100% - var(--rail-fade-bottom)), transparent 100%);
    }
    .rail-list[data-fade-top] { --rail-fade-top: 28px; }
    .rail-list[data-fade-bottom] { --rail-fade-bottom: 28px; }

    /* 1-line conversation row: pill hover, quiet active state, hover actions (Gemini pattern) */
    .rail-group { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 1px; }
    .rail-row {
      position: relative; display: flex; align-items: center; justify-content: space-between; min-height: 36px;
      border-radius: 999px; transition: background-color 200ms ease;
    }
    .rail-row.active { background: var(--rail-current); }
    .rail-row:hover, .rail-row.active:hover { background: var(--rail-hover); }
    .rail-item {
      flex: 1; min-width: 0; min-height: 36px; padding: 0.4rem 0.75rem; color: var(--rail-text);
      font: inherit; font-size: 0.8125rem; font-weight: 400; cursor: pointer; white-space: nowrap; overflow: hidden;
      text-overflow: ellipsis; border: none; border-radius: 999px; background: transparent; text-align: start;
      display: inline-flex; align-items: center; gap: 8px;
    }
    .rail-row.active .rail-item { font-weight: 500; }
    .rail-item-dot { display: none; }
    .rail-item-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; unicode-bidi: plaintext; text-align: start; }
    .rail-row-actions { display: none; align-items: center; gap: 0; padding-inline-end: 4px; }
    .rail-row:hover .rail-row-actions, .rail-row:focus-within .rail-row-actions { display: inline-flex; }
    @media (hover: none) { .rail-row-actions { display: inline-flex; } }
    .rail-act-mini {
      width: 32px; height: 32px; border-radius: 50%; border: none; background: transparent;
      color: var(--rail-text); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; transition: background-color 160ms ease;
    }
    .rail-act-mini:hover { background: var(--rail-hover); }
    @media (pointer: coarse) { .rail-act-mini { width: 44px; height: 44px; } }

    /* Footer: no divider; the list fades out above it. */
    .rail-footer { display: flex; align-items: center; gap: 0.5rem; padding: 0.5rem 0.6rem max(0.7rem, env(safe-area-inset-bottom)) 0.75rem; }
    .rail-auth { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; }
    .rail-auth-btn {
      flex: 1 1 auto; min-width: 0; min-height: 36px; padding: 0 0.85rem; border-radius: 999px; border: 1px solid transparent;
      font: inherit; font-size: 0.78rem; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; cursor: pointer;
      transition: background-color 160ms ease, color 160ms ease, box-shadow 160ms ease;
    }
    .rail-auth-signin { background: var(--rail-field); color: var(--rail-text); }
    .rail-auth-signin:hover { background: var(--rail-field-hover); }
    .rail-auth-register { background: var(--rail-cta-bg); color: var(--rail-cta-ink); }
    .rail-auth-register:hover { background: var(--rail-cta-hover); box-shadow: 0 2px 10px rgba(0, 0, 0, 0.18); }
    :root[data-theme="high-contrast"] .rail-wrap { border-inline-end: 1px solid var(--border-0); }
    :root[data-theme="high-contrast"] .rail-new-btn.is-current, :root[data-theme="high-contrast"] .rail-row.active { box-shadow: inset 0 0 0 1px var(--accent); }
    :root[data-theme="high-contrast"] .rail-auth-signin { box-shadow: inset 0 0 0 1px var(--border-0); }
    @media (pointer: coarse) { .rail-auth-btn { min-height: 44px; } }

    /* Main Column & In-Canvas ChatHeader: no separate bar; controls float on the main surface (Gemini pattern). */
    .app-main-col { display: flex; flex-direction: column; height: 100dvh; padding-bottom: var(--keyboard-inset, 0px); overflow: hidden; position: relative; isolation: isolate; background: var(--bg-0); }
    /* gradient-background-4 (21st.dev), light and dark variants, ported to native CSS: apps/web stays framework-free under ADR-020. */
    .ssra-main-gradient { position: absolute; inset: 0; z-index: -1; pointer-events: none; background: var(--canvas-glow); }
    :root[data-theme="high-contrast"] .ssra-main-gradient, :root[data-low-data="true"] .ssra-main-gradient { display: none; }
    .chat-header {
      display: flex; align-items: center; justify-content: space-between; min-height: 56px; padding: max(0.5rem, env(safe-area-inset-top)) max(0.85rem, env(safe-area-inset-right)) 0.5rem max(0.85rem, env(safe-area-inset-left)); gap: 0.65rem;
      position: relative; z-index: 10; flex-shrink: 0; background: transparent; color: var(--text-0); border: 0; box-shadow: none;
    }
    .header-left { flex: 1; min-width: 0; display: flex; align-items: center; gap: 0.5rem; flex-wrap: nowrap; }
    .header-right { display: flex; align-items: center; gap: 0.4rem; flex-shrink: 0; flex-wrap: wrap; }
    .langsel { position: relative; display: inline-flex; align-items: center; }
    .langsel-btn { display: inline-flex; align-items: center; gap: 0.4rem; height: 40px; min-height: 40px; padding: 0 0.75rem; border: 1px solid transparent; border-radius: 999px; background: transparent; color: var(--text-0); font-family: inherit; font-size: 0.75rem; font-weight: 500; letter-spacing: 0.01em; cursor: pointer; white-space: nowrap; transition: background-color 160ms ease; }
    @media (pointer: coarse), (max-width: 640px) { .langsel-btn { min-height: 44px; height: 44px; padding: 0 0.65rem; } }
    .langsel-btn:hover, .langsel-btn[aria-expanded="true"] { background: var(--ghost-hover); color: var(--text-0); }
    .langsel-btn:active { background: var(--ghost-active); }
    .langsel-btn svg:last-child { margin-inline-start: -2px; opacity: 0.7; }
    .langsel-auto { display: inline; padding: 0; margin-inline-start: 0.1rem; color: var(--text-2); font-size: 0.75rem; font-weight: 500; letter-spacing: 0.04em; text-transform: uppercase; white-space: nowrap; }
    .lmv2 { display: flex; flex-direction: column; width: min(360px, 100%); max-height: min(74vh, 520px); background: var(--popover-bg); border: 1px solid var(--border-2); border-radius: 16px; box-shadow: var(--shadow-lg); overflow: hidden; }
    .lmv2-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 14px 12px 10px 18px; border-bottom: 1px solid var(--border-1); flex-shrink: 0; }
    .lmv2-head h2 { margin: 0; font-size: 0.95rem; font-weight: 600; color: var(--text-0); }
    .lmv2-x { width: 38px; height: 38px; min-width: 38px; min-height: 38px; padding: 0; border-radius: 8px; border: 1px solid transparent; background: transparent; color: var(--text-1); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
    @media (pointer: coarse) { .lmv2-x { width: 44px; height: 44px; min-width: 44px; min-height: 44px; } }
    .lmv2-x:hover { background: var(--surface-2); color: var(--text-0); }
    .lmv2-list { padding: 8px; overflow-y: auto; flex: 1; min-height: 0; overscroll-behavior: contain; -webkit-overflow-scrolling: touch; display: flex; flex-direction: column; gap: 2px; }
    .lmv2-group-label { padding: 8px 12px 4px; font-size: 0.75rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-3); }
    .lmv2-opt { display: flex; flex-shrink: 0; width: 100%; min-height: 44px; align-items: center; justify-content: space-between; gap: 8px; padding: 9px 12px; border: none; border-radius: 8px; background: transparent; cursor: pointer; color: var(--text-0); font-family: inherit; text-align: start; }
    .lmv2-opt:hover { background: var(--surface-2); }
    .lmv2-opt[aria-checked="true"] { font-weight: 600; background: var(--surface-1); }
    .lmv2-opt .lmv2-check { color: var(--success); display: none; flex-shrink: 0; }
    .lmv2-opt[aria-checked="true"] .lmv2-check { display: inline-flex; }
    .lmv2-names { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
    .lmv2-name { font-size: 0.88rem; color: var(--text-0); }
    .lmv2-native { font-size: 0.76rem; color: var(--text-2); font-weight: 400; }
    .lmv2-foot { padding: 9px 18px; border-top: 1px solid var(--border-1); background: var(--card-bg); font-size: 0.75rem; color: var(--text-2); flex-shrink: 0; }
    .icon-btn { min-height: 44px; min-width: 44px; padding: 0.36rem 0.68rem; border-radius: var(--radius-sm); background: var(--surface-2); color: var(--text-0); border: 1px solid var(--border-1); cursor: pointer; display: inline-flex; align-items: center; gap: 0.4rem; font-size: 0.8rem; font-weight: 600; text-decoration: none; }
    .icon-btn:hover { background: var(--surface-3); border-color: var(--border-2); }
    .chat-header .icon-btn { background: transparent; color: var(--text-0); border-color: transparent; transition: background-color 160ms ease; }
    .chat-header .icon-btn:hover, .chat-header .icon-btn[aria-expanded="true"] { background: var(--ghost-hover); color: var(--text-0); border-color: transparent; }
    .chat-header .icon-btn:active { background: var(--ghost-active); }
    .top-bar-icon-btn { width: 40px; height: 40px; min-width: 40px; min-height: 40px; padding: 0; border-radius: 999px; justify-content: center; flex-shrink: 0; }
    @media (pointer: coarse), (max-width: 640px) { .top-bar-icon-btn { width: 44px; height: 44px; min-width: 44px; min-height: 44px; } }
    .hdrv2-kebab { position: relative; display: inline-flex; }
    .hdrv2-menu { position: absolute; top: calc(100% + 6px); inset-inline-end: 0; z-index: 120; min-width: 215px; padding: 6px; background: var(--popover-bg); border: 1px solid var(--border-0); border-radius: 16px; box-shadow: var(--shadow-lg); display: none; flex-direction: column; gap: 2px; color: var(--text-0); }
    .hdrv2-menu.open { display: flex; }
    .hdrv2-menu-item { display: flex; align-items: center; gap: 10px; min-height: 40px; padding: 8px 12px; border: none; border-radius: 10px; background: transparent; color: var(--text-0); font: inherit; font-size: 0.82rem; text-align: start; white-space: nowrap; cursor: pointer; text-decoration: none; width: 100%; transition: background-color 160ms ease; }
    .hdrv2-menu-item:hover:not(:disabled) { background: var(--ghost-hover); color: var(--text-0); }
    .hdrv2-menu-item:disabled { opacity: 0.48; cursor: not-allowed; }
    .chat-header .call-btn, .chat-header .call-btn:hover { color: var(--ssra-green); }
    /* Connection state is a reading: plain text in a text-safe ink with a dot, no capsule. */
    .status-badge { display: inline-flex; align-items: center; gap: 0.45rem; color: var(--status-online); font-size: 0.75rem; font-weight: 600; }
    .status-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex-shrink: 0; }
    .status-badge[data-connection="offline"] { color: var(--status-offline); }
    .status-badge[data-connection="low-data"] { color: var(--status-lowdata); }

    /* Main Content Area: landing centres headline -> composer -> suggestions; chat docks the composer at the bottom. */
    .app-content { flex: 1; display: flex; flex-direction: column; overflow: hidden; position: relative; background: transparent; }
    .app-content[data-view="landing"] { overflow-y: auto; }
    .app-content[data-view="landing"] > .landing { margin-top: auto; }
    /* Gemini-sized landing composer: a 660px pill (692px dock less the 16px gutters); the chat view keeps the dock aligned with the conversation column. */
    .app-content[data-view="landing"] > .composer-dock { margin-bottom: auto; max-width: 692px; }
    .app-content[data-view="chat"] .landing-prompts { display: none; }
    .scroll-to-latest svg, .send-circle-btn svg { width: 20px; height: 20px; }
    /* With a file in the box its own questions count. The place stays, so that nothing jumps. */
    .app-content[data-has-files] .landing-prompts { visibility: hidden; }
    .landing { flex: none; display: flex; flex-direction: column; align-items: center; padding: 1rem 1.25rem 2.375rem; max-width: 820px; width: 100%; margin-inline: auto; }
    .ldv2-headline { font-size: clamp(1.6rem, 3.4vw, 2.4rem); font-weight: 500; color: var(--text-0); margin: 0; letter-spacing: -0.015em; line-height: 1.2; text-align: center; text-wrap: balance; }
    /* Suggestion text starts at the same x as the composer placeholder (56px in from the pill edge). */
    .landing-prompts { display: flex; flex-direction: column; align-items: flex-start; gap: 0.25rem; margin-top: 1.5rem; padding-inline: 0.575rem; }
    .landing-chip { display: inline-flex; align-items: center; gap: 0.75rem; max-width: 100%; min-height: 44px; padding: 0.55rem 1rem; border: 1px solid transparent; border-radius: 999px; background: transparent; color: var(--text-0); font: inherit; font-size: 0.95rem; font-weight: 400; text-align: start; cursor: pointer; transition: background-color 160ms ease; }
    .landing-chip:hover { background: var(--ghost-hover); }
    .landing-chip:active { background: var(--ghost-active); }
    .landing-chip-icon { display: inline-flex; flex-shrink: 0; color: var(--text-2); }
    .landing-chip-text { min-width: 0; line-height: 1.4; }

    /* Chat Stream Area (chatv2/messages.css & loading.css pattern) */
    .chat-area { flex: 1; display: flex; flex-direction: column; overflow: hidden; position: relative; }
    .message-list { flex: 1; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-color: var(--border-2) transparent; padding: 1.25rem clamp(1rem, 4vw, 3rem); display: flex; flex-direction: column; gap: 1.15rem; max-width: 880px; width: 100%; margin: 0 auto; container-type: inline-size; mask-image: linear-gradient(to bottom, transparent 0, #000 16px, #000 calc(100% - 16px), transparent 100%); -webkit-mask-image: linear-gradient(to bottom, transparent 0, #000 16px, #000 calc(100% - 16px), transparent 100%); }
    /* It stands beside the answers, so that it covers no words. */
    .scroll-to-latest { position: absolute; bottom: 0.75rem; inset-inline-end: max(0.5rem, calc(50% - 440px + 0.5rem)); width: 44px; height: 44px; padding: 0; border-radius: 50%; background: var(--bg-1); border: 1px solid var(--border-2); color: var(--text-0); box-shadow: var(--shadow-lg); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; z-index: 8; }
    @media (min-width: 641px) { .message-list { padding-inline: 3.5rem; } }
    .scroll-to-latest:hover { background: var(--surface-2); }
    /* Without "flex-shrink: 0" a message outside the view gets the height 0, and the answer in view moves up. */
    .message-row { display: flex; flex-direction: column; gap: 0.35rem; animation: fadeIn 0.22s var(--cv2-spring) both; flex-shrink: 0; content-visibility: auto; contain-intrinsic-size: auto 160px; }
    /* The newest turn always has its real height, which decides whether the view starts at its top or its end. */
    .message-row:last-child { content-visibility: visible; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: translateY(0); } }
    .message-row-user { align-items: flex-end; }
    .msg-spoken-tag { margin: 0 0 0.15rem; display: inline-flex; align-items: center; gap: 0.3rem; font-size: 0.75rem; font-weight: 600; color: var(--text-2); }
    .msg-files { margin: 0; padding: 0; list-style: none; display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 0.35rem; max-width: min(78%, 640px); }
    .msg-files li { display: inline-flex; align-items: center; gap: 0.35rem; min-width: 0; padding: 0.3rem 0.6rem; border-radius: 10px; background: var(--surface-1); border: 1px solid var(--border-1); font-size: 0.8rem; color: var(--text-0); overflow-wrap: anywhere; }
    .message-row-assistant { display: grid; grid-template-columns: 32px minmax(0, 1fr); gap: 12px; align-items: flex-start; }
    .avatar.assistant {
      width: 32px; height: 32px; border-radius: 8px; background: var(--grad-primary);
      color: var(--on-primary); display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
      margin-top: 2px; box-shadow: var(--shadow-sm);
    }
    @media (max-width: 720px) {
      .message-row-assistant { display: flex; flex-direction: column; }
      .avatar.assistant { display: none; }
    }
    .bubble { max-width: min(720px, 92%); padding: 0.95rem 1.15rem; border-radius: var(--radius-lg); line-height: 1.62; font-size: 0.94rem; }
    .bubble.user { background: var(--cv2-user-bubble); border: 1px solid var(--cv2-user-bubble-border); color: var(--text-0); border-radius: 16px; border-end-end-radius: 6px; max-width: min(78%, 640px); box-shadow: var(--bubble-user-shadow); }
    .bubble.assistant { background: var(--card-bg); border: 1px solid var(--border-1); color: var(--text-0); border-end-start-radius: 6px; box-shadow: var(--bubble-shadow); width: 100%; }
    .lds { display: inline-flex; align-items: center; gap: 10px; }
    .lds-grid { display: grid; grid-template-columns: repeat(3, 4px); gap: 1.5px; flex-shrink: 0; }
    .lds-cell { width: 4px; height: 4px; border-radius: 1px; background: var(--text-0); animation: pixelOn 1.2s ease-in-out infinite; }
    .lds-cell:nth-child(2), .lds-cell:nth-child(6) { animation-delay: 0.15s; }
    .lds-cell:nth-child(3), .lds-cell:nth-child(7) { animation-delay: 0.3s; }
    .lds-cell:nth-child(4), .lds-cell:nth-child(8) { animation-delay: 0.45s; }
    .lds-cell:nth-child(5), .lds-cell:nth-child(9) { animation-delay: 0.6s; }
    @keyframes pixelOn { 0%, 100% { opacity: 0.18; } 50% { opacity: 1; } }
    .turn-meta-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 0.35rem 1.25rem; margin-bottom: 0.55rem; font-size: 0.75rem; color: var(--text-2); }
    .meta-pill { display: inline-flex; align-items: center; gap: 0.35rem; color: var(--ssra-blue-bright); font-weight: 600; font-size: 0.75rem; }
    .meta-pill.verified { color: var(--success); }
    .meta-pill.caution { color: var(--warning); }

    /* Generative UI Cards */
    .gen-ui-card { margin-top: 0.85rem; padding: 0.95rem 1.1rem; border-radius: var(--radius-md); background: var(--surface-1); border: 1px solid var(--border-1); box-shadow: var(--card-shadow); }
    .gen-ui-title { font-size: 0.78rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ssra-blue-bright); margin-bottom: 0.55rem; display: flex; align-items: center; justify-content: space-between; }
    .ssra-guided-steps { margin: 0.4rem 0; padding-inline-start: 1.25rem; display: flex; flex-direction: column; gap: 0.4rem; font-size: 0.88rem; }
    .ssra-citation-badges { list-style: none; padding: 0; margin: 0.65rem 0 0; display: flex; flex-wrap: wrap; gap: 0.35rem 1.25rem; }
    .citation-pill { color: var(--success); font-size: 0.78rem; font-weight: 600; }
    .citation-link { color: inherit; text-decoration: underline; text-decoration-color: color-mix(in srgb, currentColor 45%, transparent); text-underline-offset: 2px; }
    .citation-link:hover { text-decoration-color: currentColor; }
    .gen-ui-card.is-warning { border-color: color-mix(in srgb, var(--warning) 55%, transparent); }
    .gen-ui-card p { margin: 0.35rem 0 0; font-size: 0.88rem; line-height: 1.5; }
    .gen-kv { margin: 0.45rem 0 0; display: grid; gap: 0.3rem; }
    .gen-kv > div { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0.25rem 0.75rem; padding: 0.3rem 0; border-bottom: 1px solid var(--border-0); font-size: 0.88rem; }
    .gen-kv dt { color: var(--text-2); }
    .gen-kv dd { margin: 0; font-weight: 600; color: var(--text-0); font-variant-numeric: tabular-nums lining-nums; }
    .gen-estimate-note { font-weight: 600; color: var(--warning); }
    .turn-actions { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; margin-top: 0.65rem; padding-top: 0.55rem; border-top: 1px solid var(--border-0); opacity: 0.45; transition: opacity 0.16s ease; }
    .message-list > article:last-of-type .turn-actions,
    .message-row:hover .turn-actions,
    .message-row:focus-within .turn-actions { opacity: 1; }
    @media (hover: none) { .turn-actions { opacity: 1; } }
    .turn-act-btn { min-height: 44px; padding: 0.25rem 0.75rem; border-radius: 8px; background: var(--surface-1); border: 1px solid var(--border-0); color: var(--text-2); font-family: inherit; font-size: 0.75rem; cursor: pointer; display: inline-flex; align-items: center; gap: 0.35rem; }
    .turn-act-btn:hover { background: var(--surface-3); color: var(--text-0); border-color: var(--border-1); }

    /* Two-Row Composer Dock (chatv2/composer.css, NarrationBar.tsx & interactions.css pattern) */
    .chatv2 button, .chatv2 [role="button"], .chatv2 .landing-chip { -webkit-tap-highlight-color: transparent; touch-action: manipulation; }
    .composer-dock { width: 100%; max-width: 820px; margin: 0 auto; padding: 0.65rem 1rem 0.35rem; }
    .narration-bar { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; margin-bottom: 0.45rem; padding: 0.4rem 0.75rem; border-radius: 12px; background: var(--surface-2); border: 1px solid var(--border-2); color: var(--text-0); font-size: 0.8rem; }
    .narration-text { display: flex; align-items: center; gap: 0.5rem; min-width: 0; flex: 1; overflow: hidden; }
    .narration-label { font-weight: 600; color: var(--ssra-gold); white-space: nowrap; }
    .narration-sentence { color: var(--text-1); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .narration-actions { display: inline-flex; align-items: center; gap: 0.35rem; flex-shrink: 0; }
    .narration-btn { min-width: 36px; min-height: 36px; padding: 0 0.5rem; border-radius: 8px; border: 1px solid var(--border-1); background: var(--surface-1); color: var(--text-0); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
    @media (pointer: coarse) { .narration-btn { min-width: 44px; min-height: 44px; } }
    /* Gemini-style pill composer: [+] [input] [mic · primary slot] on one row; attachments, recording and hints span the pill. */
    .composer-box {
      position: relative; display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: end; column-gap: 0; row-gap: 0;
      grid-template-areas: "attach attach attach" "privacy privacy privacy" "ask ask ask" "add input tools" "rec rec rec" "hint hint hint";
      min-height: 64px; padding: 0.6875rem 0.65rem; background: var(--card-bg); backdrop-filter: blur(20px); border: 1px solid var(--composer-border); border-radius: 32px;
      box-shadow: var(--composer-shadow); transition: border-color 0.15s ease, box-shadow 0.15s ease;
    }
    .composer-box:focus-within, .composer-box.composer-drag-active { border-color: var(--ssra-blue); box-shadow: var(--composer-focus-shadow); }
    .cmpv2 .composer-toolbar, .cmpv2 .composer-tools-left { display: contents; }
    .cmpv2 #composer-add-btn { grid-area: add; }
    .cmpv2 .composer-tools-right { grid-area: tools; gap: 0.25rem; flex-wrap: nowrap; }
    .cmpv2 .composer-attachments { grid-area: attach; padding: 0 0.5rem 0.5rem; }
    .cmpv2 .composer-attachment-privacy { grid-area: privacy; padding: 0 0.5rem 0.5rem; }
    .cmpv2 .composer-file-questions { grid-area: ask; display: flex; flex-wrap: wrap; gap: 0.4rem; padding: 0 0.5rem 0.55rem; }
    .composer-file-questions .turn-act-btn { min-height: 36px; border-radius: 999px; color: var(--text-0); font: inherit; font-size: 0.8rem; text-align: start; }
    @media (pointer: coarse) { .composer-file-questions .turn-act-btn { min-height: 44px; } }
    /* On a phone they stand in one row that moves sideways, so that the chat keeps its room. */
    @media (max-width: 640px) {
      .cmpv2 .composer-file-questions { flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; margin: -4px -0.5rem 0; padding: 4px 2.25rem 0.55rem 1rem; mask-image: linear-gradient(to right, #000 calc(100% - 2rem), transparent); }
      [dir="rtl"] .cmpv2 .composer-file-questions { padding-inline: 1rem 2.25rem; mask-image: linear-gradient(to left, #000 calc(100% - 2rem), transparent); }
      .composer-file-questions .turn-act-btn { flex: none; }
    }
    .cmpv2 .composer-active-recording { grid-area: rec; margin-top: 0.5rem; }
    .cmpv2 .composer-hint { grid-area: hint; padding: 0.4rem 0.75rem 0; }
    .cmpv2 .composer-keys { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0; }
    /* Placeholder overlay: one line with an ellipsis over the empty textarea, rotating (pass-by) unless motion is reduced.
       A textarea's native placeholder wraps and gets clipped on phones, so it stays only as the accessible hint. */
    .composer-placeholder { grid-area: input; align-self: end; display: flex; align-items: center; min-width: 0; height: 40px; padding-inline: 0.3rem; overflow: hidden; pointer-events: none; color: var(--text-3); font-size: 1rem; line-height: 1.5; }
    .composer-placeholder-text { display: block; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .composer-placeholder-text.is-leaving { animation: placeholderLeave 260ms ease-in forwards; }
    .composer-placeholder-text.is-entering { animation: placeholderEnter 320ms cubic-bezier(0.22, 1, 0.36, 1); }
    @keyframes placeholderLeave { to { opacity: 0; transform: translateY(-70%); } }
    @keyframes placeholderEnter { from { opacity: 0; transform: translateY(70%); } }
    .composer-box:not(.has-placeholder-overlay) .composer-placeholder, .composer-textarea:not(:placeholder-shown) ~ .composer-placeholder { display: none; }
    .composer-box.has-placeholder-overlay .composer-textarea::placeholder { color: transparent; }
    .composer-box.is-recording { border-color: var(--danger); }
    .composer-drop-overlay { position: absolute; inset: 4px; z-index: 6; display: flex; align-items: center; justify-content: center; padding: 0.75rem; border: 1.5px dashed var(--ssra-gold); border-radius: 12px; background: var(--bg-1); color: var(--text-0); font-size: 0.84rem; font-weight: 600; text-align: center; pointer-events: none; }
    .composer-active-recording { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; min-height: 48px; padding: 0.25rem 0.35rem; border-radius: 12px; background: rgba(251, 113, 133, 0.08); border: 1px solid rgba(251, 113, 133, 0.35); }
    .composer-rec-label { display: inline-flex; align-items: center; gap: 0.45rem; font-size: 0.84rem; font-weight: 600; color: var(--text-0); }
    .composer-rec-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--danger); animation: callDotPulse 1.4s ease-in-out infinite; }
    .composer-rec-controls { display: inline-flex; align-items: center; gap: 0.4rem; }
    .composer-rec-cancel, .composer-rec-confirm { width: 38px; height: 38px; border-radius: 50%; border: 1px solid var(--border-1); display: inline-flex; align-items: center; justify-content: center; cursor: pointer; }
    @media (pointer: coarse) { .composer-rec-cancel, .composer-rec-confirm { width: 44px; height: 44px; } }
    .composer-rec-cancel { background: var(--surface-1); color: var(--danger); }
    .composer-rec-confirm { background: var(--grad-primary); color: var(--on-primary); border-color: transparent; }
    .composer-textarea { grid-area: input; width: 100%; min-height: 40px; max-height: 140px; padding: 0.5rem 0.3rem; resize: none; border: none; background: transparent; color: var(--text-0); font: inherit; font-size: 1rem; outline: none; line-height: 1.5; }
    .composer-textarea::placeholder { color: var(--text-3); opacity: 1; }
    .composer-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; }
    .composer-tools-left, .composer-tools-right { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
    .composer-circle-btn, .add-circle-btn { width: 40px; height: 40px; border-radius: 50%; background: transparent; border: 1px solid transparent; color: var(--text-1); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; transition: transform 0.14s var(--cv2-spring), background-color 0.16s ease, border-color 0.14s ease; }
    .composer-circle-btn:hover:not(:disabled), .add-circle-btn:hover:not(:disabled) { background: var(--ghost-hover); }
    .composer-circle-btn:active:not(:disabled), .send-btn:active:not(:disabled) { transform: scale(0.95); }
    @media (pointer: coarse), (max-width: 640px) { .composer-circle-btn, .add-circle-btn { min-width: 44px; min-height: 44px; } }
    .mic-circle-btn.btn-recording { background: rgba(251, 113, 133, 0.18); border-color: var(--danger); color: var(--danger); box-shadow: 0 0 0 3px rgba(251, 113, 133, 0.25); }
    .mic-circle-btn.is-processing { color: var(--ssra-gold); border-color: var(--ssra-gold); animation: callDotPulse 1.4s ease-in-out infinite; }
    .composer-attachments { display: flex; flex-wrap: wrap; gap: 0.45rem; padding-bottom: 0.25rem; }
    .attachment-chip { display: inline-flex; align-items: center; max-width: min(100%, 21rem); border-radius: 14px; background: var(--surface-1); border: 1px solid var(--border-1); color: var(--text-0); }
    .attachment-chip-error { border-color: var(--danger); background: rgba(251, 113, 133, 0.1); }
    .attachment-open { display: flex; align-items: center; gap: 0.6rem; min-width: 0; min-height: 48px; padding: 0.3rem 0.2rem 0.3rem 0.35rem; border: 0; border-radius: 13px; background: transparent; color: inherit; font: inherit; text-align: start; cursor: pointer; }
    @media (hover: hover) { .attachment-open:hover .attachment-name { text-decoration: underline; text-underline-offset: 3px; } }
    .attachment-icon { position: relative; flex: none; display: inline-flex; align-items: center; justify-content: center; width: 38px; height: 38px; border-radius: 9px; overflow: hidden; background: var(--surface-3); color: var(--text-1); }
    .attachment-thumb { width: 100%; height: 100%; object-fit: cover; }
    .attachment-chip[data-state="problem"] .attachment-icon { color: var(--warning); }
    .attachment-chip[data-state="reading"] .attachment-icon::after { content: ""; position: absolute; inset: 0; margin: auto; width: 22px; height: 22px; border-radius: 50%; border: 2px solid var(--border-2); border-top-color: var(--ssra-blue-bright); animation: fileTurns 0.9s linear infinite; }
    .attachment-chip[data-state="reading"] .attachment-icon > * { opacity: 0; }
    @keyframes fileTurns { to { transform: rotate(1turn); } }
    .attachment-text { display: flex; flex-direction: column; min-width: 0; line-height: 1.35; }
    .attachment-name { display: flex; min-width: 0; font-size: 0.84rem; font-weight: 600; }
    /* The end of a long name is cut, and its type stays. */
    .attachment-stem { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .attachment-meta { color: var(--text-2); font-size: 0.75rem; overflow-wrap: anywhere; }
    .attachment-act-btn { flex: none; min-width: 32px; min-height: 32px; margin-inline: 0.25rem 0.4rem; padding: 0; border-radius: 50%; border: 0; background: transparent; color: var(--text-1); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
    .attachment-act-btn:hover { background: var(--surface-3); color: var(--text-0); }
    @media (pointer: coarse) { .attachment-act-btn { min-width: 44px; min-height: 44px; margin-inline-end: 0.15rem; } }
    @media (pointer: coarse), (max-width: 480px) {
      .composer-attachments { max-height: 25dvh; overflow-y: auto; }
      .attachment-chip { width: 100%; max-width: 100%; }
      .attachment-open { flex: 1; }
    }
    .composer-attachment-privacy { margin: 0; overflow-wrap: anywhere; font-size: 0.75rem; color: var(--text-2); line-height: 1.35; }
    .addmenu-modal, .doc-modal, .camera-modal { max-width: 520px; width: 100%; max-height: min(86vh, 700px); background: var(--bg-1); border: 1px solid var(--border-2); border-radius: var(--radius-xl); padding: 1.15rem 1.25rem; box-shadow: var(--shadow-lg); display: flex; flex-direction: column; gap: 0.75rem; overflow-y: auto; text-align: start; }
    .addmenu-list { display: flex; flex-direction: column; gap: 0.45rem; }
    .addmenu-opt { display: flex; align-items: center; gap: 0.7rem; width: 100%; min-height: 48px; padding: 0.55rem 0.75rem; border-radius: 12px; border: 1px solid var(--border-1); background: var(--surface-1); color: var(--text-0); font: inherit; cursor: pointer; text-align: start; }
    .addmenu-opt:hover { background: var(--surface-2); border-color: var(--ssra-gold); }
    .addmenu-opt-copy { display: flex; flex-direction: column; gap: 0.1rem; }
    .addmenu-opt-title { font-weight: 600; font-size: 0.86rem; color: var(--text-0); }
    .addmenu-opt-desc { font-size: 0.76rem; color: var(--text-2); }
    .doc-modal-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 0.65rem; padding-bottom: 0.6rem; border-bottom: 1px solid var(--border-1); }
    .doc-modal-badges { display: flex; flex-wrap: wrap; gap: 0.3rem 1.25rem; margin-top: 0.3rem; }
    .doc-modal-badge { font-size: 0.75rem; font-weight: 600; color: var(--text-1); }
    .doc-modal-section { display: flex; flex-direction: column; gap: 0.35rem; padding: 0.65rem 0.75rem; border-radius: 10px; background: var(--surface-1); border: 1px solid var(--border-1); font-size: 0.82rem; color: var(--text-1); line-height: 1.45; }
    .doc-modal-section-title { margin: 0; font-size: 0.78rem; font-weight: 600; text-transform: uppercase; color: var(--text-0); }
    .doc-modal-prompts-list { display: flex; flex-direction: column; gap: 0.35rem; }
    .doc-modal-prompt-btn { display: inline-flex; align-items: center; gap: 0.45rem; width: 100%; min-height: 44px; padding: 0.4rem 0.65rem; border-radius: 8px; border: 1px solid var(--border-1); background: var(--surface-2); color: var(--text-0); font: inherit; font-size: 0.8rem; cursor: pointer; text-align: start; }
    .doc-modal-footer { display: flex; align-items: center; justify-content: flex-end; gap: 0.5rem; flex-wrap: wrap; padding-top: 0.4rem; border-top: 1px solid var(--border-1); }
    .doc-read-facts { margin: 0; padding-inline-start: 1.1rem; display: flex; flex-direction: column; gap: 0.25rem; }
    .doc-read-facts:empty, .doc-read-status:empty { display: none; }
    .doc-read-status { margin: 0; font-weight: 600; color: var(--text-0); }
    .doc-read-actions { display: flex; flex-wrap: wrap; gap: 0.5rem; }
    .doc-read-result { display: flex; flex-direction: column; gap: 0.45rem; }
    .doc-read-result p, .doc-read-result h4 { margin: 0; }
    .doc-read-result h4 { font-size: 0.95rem; color: var(--text-0); }
    .doc-read-values { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 0.35rem; }
    .doc-read-values li { display: flex; flex-direction: column; gap: 0.15rem; padding: 0.5rem 0.65rem; border-radius: 8px; border: 1px solid var(--border-1); background: var(--surface-2); overflow-wrap: anywhere; }
    .doc-read-value { font-size: 1rem; font-weight: 600; color: var(--text-0); }
    .doc-read-verdict { font-weight: 600; color: var(--text-0); }
    /* An answer from attached files (ADR-061). The answer of SSRA stands under a line of its own. */
    .file-answer { display: flex; flex-direction: column; gap: 0.55rem; font-size: 0.88rem; line-height: 1.5; overflow-wrap: anywhere; }
    .file-answer > * { margin: 0; }
    .file-answer h2, .from-ssra { font-size: 1rem; font-weight: 600; line-height: 1.4; }
    .file-answer h3 { font-size: 0.92rem; }
    /* The rows of one file are one sheet, as they are on the paper. */
    .file-quotes { padding: 0.35rem 0; list-style: none; border-radius: 10px; border: 1px solid var(--border-1); background: var(--surface-2); }
    .file-quotes li { display: flex; flex-direction: column; gap: 0.1rem; padding: 0.3rem 0.85rem; }
    .file-quotes li + li.starts-page { margin-top: 0.35rem; padding-top: 0.55rem; border-top: 1px solid var(--border-1); }
    .file-quote-page { font-size: 0.75rem; color: var(--text-2); }
    .file-quotes .doc-read-value { font-size: 0.95rem; font-weight: 400; }
    .file-quotes .is-heading .doc-read-value { font-weight: 600; }
    .file-quotes .doc-read-verdict, .file-quotes .doc-read-verdict ~ span { font-size: 0.8rem; }
    .file-quotes .doc-read-verdict { color: var(--warning); }
    .file-note { font-size: 0.82rem; color: var(--text-1); }
    .update-notice { display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding-block: 0.35rem; }
    .update-notice .turn-act-btn { flex: none; color: var(--text-0); }
    .file-alarm { padding: 0.5rem 0.65rem; border: 1px solid var(--warning); border-radius: 8px; font-weight: 600; color: var(--warning); }
    .from-ssra { margin: 0.95rem 0 0.35rem; padding-top: 0.85rem; border-top: 1px solid var(--border-1); }
    .file-answer + .turn-meta-bar, [data-file-answer] + .turn-meta-bar, [data-file-answer] + .lds { margin-top: 0.75rem; }
    .next-questions { display: flex; flex-wrap: wrap; gap: 0.45rem; margin-top: 0.75rem; }
    .next-questions .turn-act-btn { color: var(--text-0); font-size: 0.8rem; text-align: start; }
    .camera-video { width: 100%; max-height: 280px; border-radius: 10px; background: #000; object-fit: cover; }
    .voicemode-circle-btn, .send-circle-btn { width: 40px; height: 40px; min-width: 40px; min-height: 40px; padding: 0; border-radius: 50%; background: var(--grad-primary); border: 1px solid rgba(46, 204, 113, 0.48); color: var(--on-primary); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0; }
    .voicemode-circle-btn:not(.is-active):hover:not(:disabled), .send-circle-btn:hover:not(:disabled) { background: var(--grad-primary); filter: brightness(1.08); }
    .voicemode-circle-btn.is-active { background: color-mix(in srgb, var(--success) 16%, transparent); border-color: var(--success); box-shadow: 0 0 0 3px color-mix(in srgb, var(--success) 24%, transparent); color: var(--success); }
    /* Touch and phones keep 44px targets; thinner pill padding keeps the empty composer 64px tall. */
    @media (pointer: coarse), (max-width: 640px) {
      .voicemode-circle-btn, .send-circle-btn { width: 44px; height: 44px; min-width: 44px; min-height: 44px; }
      .composer-box { padding-block: 0.5625rem; }
    }
    .stop-circle-btn { background: var(--text-0) !important; color: var(--bg-0) !important; border-color: var(--text-0) !important; }
    .voice-dock { --orb-size: 40px; --orb-wrap-w: 52px; --orb-wrap-h: 52px; --vd-floor: var(--border-1); display: flex; flex-direction: column; gap: 8px; padding: 12px 10px 10px 12px; background: var(--card-bg); border: 1px solid var(--vd-floor); border-radius: 16px; box-shadow: var(--shadow-sm), 0 0 0 3px color-mix(in srgb, var(--vd-floor) 16%, transparent); transition: border-color 200ms ease, box-shadow 200ms ease; }
    .voice-dock[data-floor="listening"] { --vd-floor: var(--ssra-teal-light); }
    .voice-dock[data-floor="thinking"] { --vd-floor: var(--ssra-gold); }
    .voice-dock[data-floor="speaking"] { --vd-floor: var(--ssra-blue-bright); }
    .voice-dock[data-floor="idle"] { --vd-floor: var(--border-1); box-shadow: var(--shadow-sm); }
    .voice-dock-status { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 52px; }
    .voice-dock-orb-wrap { width: var(--orb-wrap-w, 52px); height: var(--orb-wrap-h, 52px); flex: none; display: flex; align-items: center; justify-content: center; }
    .voice-dock-orb-wrap .call-orb { width: var(--orb-size, 40px); height: var(--orb-size, 40px); }
    .voice-dock-text { flex: 1 1 auto; min-width: 0; text-align: start; }
    .voice-dock-label { margin: 0; font-size: 15px; font-weight: 600; color: var(--text-0); line-height: 1.3; }
    .voice-dock-detail { margin: 2px 0 0; font-size: 13px; color: var(--text-2); line-height: 1.4; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; overflow-wrap: anywhere; }
    .voice-dock-detail.is-notice { color: var(--text-1); font-weight: 500; }
    .voice-dock-controls { display: flex; align-items: center; gap: 8px; }
    .voice-dock-spacer { flex: 1 1 auto; }
    .voice-dock-end { min-width: 44px; min-height: 44px; padding: 0 18px; border-radius: 999px; border: 1px solid var(--border-1); background: transparent; color: var(--text-1); font: inherit; font-size: 14px; font-weight: 600; cursor: pointer; touch-action: manipulation; }
    .voice-dock-end:hover { background: var(--surface-2); color: var(--text-0); }
    .voice-dock-btn { position: relative; width: 44px; height: 44px; flex: none; border-radius: 50%; border: 0; background: var(--surface-2); color: var(--text-0); display: inline-flex; align-items: center; justify-content: center; cursor: pointer; touch-action: manipulation; transition: background 150ms ease, transform 120ms ease; }
    .voice-dock-btn:hover:not([aria-disabled="true"]) { background: var(--surface-3); }
    .voice-dock-btn:active:not([aria-disabled="true"]) { transform: scale(0.94); }
    .voice-dock-primary { width: 56px; height: 56px; background: var(--btn-primary-bg); color: var(--on-primary); }
    .voice-dock-primary:hover:not([aria-disabled="true"]) { background: var(--btn-primary-hover); }
    .voice-dock-primary[data-action="send"] { background: #078930; color: #fff; }
    .voice-dock-primary[data-action="stop"], .voice-dock-primary[data-action="stop"]:hover { background: var(--text-0); color: var(--bg-0); }
    .voice-dock-primary svg { width: 22px; height: 22px; }
    .voice-dock-ring { position: absolute; inset: -6px; opacity: 0; pointer-events: none; transition: opacity 150ms ease; }
    .voice-dock[data-phase="pausing"] .voice-dock-ring, .voice-dock[data-phase="hearing"] .voice-dock-ring { opacity: 1; }
    .voice-dock-ring svg { width: 100%; height: 100%; transform: rotate(-90deg); }
    .voice-dock-ring circle { fill: none; stroke: var(--ssra-teal-light); stroke-width: 2.5; stroke-linecap: round; stroke-dasharray: 100; stroke-dashoffset: calc(100 - var(--eot, 0) * 100); }
    .setv2-segmented { display: inline-flex; align-items: center; gap: 2px; padding: 3px; border-radius: 999px; background: var(--seg-track); flex-wrap: wrap; max-width: 100%; }
    .setv2-seg-btn { min-height: 34px; padding: 0 0.85rem; border-radius: 999px; border: 1px solid transparent; background: transparent; color: var(--text-1); font: inherit; font-size: 0.78rem; font-weight: 500; cursor: pointer; transition: background-color 160ms ease, color 160ms ease, box-shadow 160ms ease, border-color 160ms ease; }
    .setv2-seg-btn:hover:not([aria-checked="true"]) { background: var(--ghost-hover); }
    .setv2-seg-btn[aria-checked="true"] { background: var(--seg-active-bg); color: var(--accent); box-shadow: var(--seg-active-shadow); }
    .setv2-segmented.is-chips { background: transparent; padding: 0; gap: 0.4rem; border-radius: 0; }
    .setv2-segmented.is-chips .setv2-seg-btn { border-color: var(--border-1); }
    .setv2-segmented.is-chips .setv2-seg-btn[aria-checked="true"] { background: var(--accent-soft); border-color: var(--accent); box-shadow: none; }
    :root[data-theme="high-contrast"] .setv2-segmented:not(.is-chips) { box-shadow: inset 0 0 0 1px var(--border-0); }
    @media (pointer: coarse) { .setv2-seg-btn { min-height: 44px; } }
    .send-btn:not(.send-circle-btn) { min-height: 44px; padding: 0 1rem; border-radius: var(--radius-pill); background: var(--grad-primary); color: var(--on-primary); border: none; font-weight: 600; font-size: 0.85rem; cursor: pointer; display: inline-flex; align-items: center; gap: 0.4rem; }
    .send-btn:disabled { opacity: 0.48; cursor: not-allowed; }
    .composer-waveform { display: inline-flex; align-items: center; gap: 3px; height: 16px; }
    .composer-waveform span { width: 3px; height: 12px; border-radius: 2px; background: var(--ssra-gold); display: inline-block; }

    /* Modals: CallScreen & CallOrb (FinalYearProject call.css pattern), ConversationSearch (⌘K), SettingsDialog */
    .modal-backdrop { position: fixed; inset: 0; background: var(--scrim); backdrop-filter: blur(8px); z-index: 100; display: none; place-items: center; padding: max(0.75rem, env(safe-area-inset-top)) max(0.75rem, env(safe-area-inset-right)) max(0.75rem, calc(0.75rem + var(--keyboard-inset, 0px) + env(safe-area-inset-bottom))) max(0.75rem, env(safe-area-inset-left)); overflow-y: auto; }
    .modal-backdrop.open { display: grid; }
    .call-modal { max-width: 540px; width: 100%; max-height: min(92dvh, 720px); background: var(--bg-1); border: 1px solid var(--border-2); border-radius: var(--radius-xl); padding: 1.15rem 1.25rem; text-align: center; box-shadow: var(--shadow-lg); display: flex; flex-direction: column; align-items: stretch; gap: 0.75rem; overflow-y: auto; overscroll-behavior: contain; }
    .call-header { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; flex-wrap: wrap; padding-bottom: 0.6rem; border-bottom: 1px solid var(--border-1); }
    .call-header-meta { display: inline-flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
    .call-status-pill { display: inline-flex; align-items: center; gap: 0.45rem; font-size: 0.78rem; font-weight: 600; color: var(--text-1); }
    .call-status-pill[data-status="ai"] { color: var(--success); }
    .call-status-pill[data-status="transferring"] { color: var(--warning); }
    .call-status-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
    .call-status-pill[data-status="ai"] .call-status-dot { animation: callDotPulse 1.6s infinite; }
    @keyframes callDotPulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.45; transform: scale(1.3); } }
    .call-lang { position: relative; }
    .call-lang-chip { display: inline-flex; align-items: center; gap: 0.3rem; font: inherit; font-size: 0.75rem; font-weight: 600; min-height: 34px; padding: 0.2rem 0.55rem; border-radius: 8px; background: var(--surface-2); color: var(--text-0); border: 1px solid var(--border-1); cursor: pointer; }
    .call-lang-menu { position: absolute; top: calc(100% + 0.35rem); inset-inline-end: 0; z-index: 10; min-width: 11rem; padding: 0.35rem; background: var(--bg-1); border: 1px solid var(--border-2); border-radius: 12px; box-shadow: var(--shadow-lg); display: flex; flex-direction: column; gap: 2px; }
    .call-lang-option { display: flex; align-items: center; justify-content: space-between; width: 100%; min-height: 38px; padding: 0.4rem 0.6rem; font: inherit; font-size: 0.82rem; color: var(--text-0); background: transparent; border: none; border-radius: 8px; cursor: pointer; text-align: start; }
    .call-lang-option[aria-pressed="true"], .call-lang-option:hover { background: var(--surface-2); }
    .call-timer { font-size: 0.8rem; font-weight: 600; color: var(--text-1); font-variant-numeric: tabular-nums lining-nums; }
    .call-thread-wrap { position: relative; min-height: 96px; max-height: 180px; flex: 1; display: flex; flex-direction: column; border-radius: 12px; background: var(--surface-1); border: 1px solid var(--border-1); overflow: hidden; }
    .call-thread { flex: 1; overflow-y: auto; padding: 0.75rem 0.85rem; display: flex; flex-direction: column; gap: 0.65rem; text-align: start; }
    .call-turn { display: flex; flex-direction: column; gap: 0.2rem; max-width: 100%; }
    .call-turn--caller { align-self: flex-end; align-items: flex-end; max-width: 85%; }
    .call-turn--agent { align-self: stretch; align-items: flex-start; }
    .call-bubble { padding: 0.45rem 0.75rem; border-radius: 14px; border-end-end-radius: 5px; background: var(--cv2-user-bubble); border: 1px solid var(--cv2-user-bubble-border); color: var(--text-0); font-size: 0.86rem; line-height: 1.4; }
    .call-say { font-size: 0.9rem; line-height: 1.5; color: var(--text-0); }
    .call-system-note { align-self: center; margin: 0; font-size: 0.75rem; color: var(--text-2); text-align: center; }
    .call-jump { position: absolute; inset-inline: 0; margin-inline: auto; width: fit-content; bottom: 0.45rem; display: inline-flex; align-items: center; gap: 0.3rem; padding: 0.3rem 0.65rem; border-radius: 999px; font-size: 0.75rem; font-weight: 600; color: var(--text-0); background: var(--bg-1); border: 1px solid var(--border-2); cursor: pointer; }
    .call-dock { display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; padding-top: 0.45rem; border-top: 1px solid var(--border-1); }
    .call-dock-side { display: inline-flex; align-items: center; gap: 0.45rem; }
    .call-ctl { width: 44px; height: 44px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; color: var(--text-0); background: var(--surface-2); border: 1px solid var(--border-1); }
    .call-ctl--muted { background: rgba(251, 191, 36, 0.2); border-color: var(--warning); color: var(--warning); }
    .call-ctl--hangup { background: rgba(251, 113, 133, 0.2); border-color: var(--danger); color: var(--danger); }
    .call-orb-wrap { width: 76px; height: 60px; display: flex; align-items: center; justify-content: center; flex: none; }
    .call-orb { position: relative; width: 54px; height: 54px; border-radius: 50%; display: flex; align-items: center; justify-content: center; transition: transform 0.08s linear; }
    .call-orb::after { content: ""; position: absolute; inset: -2px; border-radius: 50%; border: 1px solid rgba(255, 255, 255, 0.14); pointer-events: none; }
    :root[data-theme="light"] .call-orb::after { border-color: rgba(0, 48, 135, 0.18); }
    .call-orb-core { position: absolute; inset: 0; border-radius: 50%; background: radial-gradient(circle at 32% 28%, rgba(249, 199, 79, 0.55), transparent 42%), radial-gradient(circle at 60% 65%, #0F47AF, #078930 78%); box-shadow: inset 0 0 12px rgba(255, 255, 255, 0.18); transition: background 0.2s ease, filter 0.2s ease; }
    .call-orb-halo { position: absolute; inset: -12px; border-radius: 50%; background: radial-gradient(circle, rgba(15, 71, 175, 0.42), transparent 68%); opacity: 0.25; pointer-events: none; transition: opacity 0.08s linear; }
    .call-orb[data-mode="listening"] .call-orb-core, .call-orb[data-state="listening"] .call-orb-core { background: radial-gradient(circle at 32% 28%, rgba(255, 255, 255, 0.5), transparent 42%), radial-gradient(circle at 60% 65%, #2ECC71, #078930 74%); }
    .call-orb[data-mode="listening"] .call-orb-halo, .call-orb[data-state="listening"] .call-orb-halo { background: radial-gradient(circle, rgba(46, 204, 113, 0.45), transparent 68%); opacity: 0.65; }
    .call-orb[data-mode="thinking"] .call-orb-core { background: radial-gradient(circle at 32% 28%, rgba(255, 255, 255, 0.45), transparent 42%), radial-gradient(circle at 60% 65%, #FCDD09, #D97706 76%); }
    .call-orb[data-mode="thinking"] .call-orb-halo { background: radial-gradient(circle, rgba(252, 221, 9, 0.48), transparent 68%); opacity: 0.72; }
    .call-orb[data-state="thinking"]::after { inset: -4px; border: 2px solid transparent; border-top-color: var(--ssra-gold, #FCDD09); border-right-color: rgba(252, 221, 9, 0.45); animation: callOrbSpin 1.1s linear infinite; }
    @keyframes callOrbSpin { to { transform: rotate(360deg); } }
    .call-orb[data-state="idle"] .call-orb-core { filter: saturate(0.55) brightness(0.92); }
    .call-orb[data-state="idle"] .call-orb-halo { opacity: 0.12; }
    .call-orb[data-mode="speaking"] { transform: scale(1.1); }
    .call-orb[data-mode="speaking"] .call-orb-halo { opacity: 0.85; }
    .call-orb[data-mode="idle"], .call-orb[data-mode="thinking"] { animation: orbPulse 2.8s ease-in-out infinite; }
    .call-controls-strip { display: flex; align-items: center; justify-content: center; gap: 0.4rem; flex-wrap: wrap; }
    .call-chip-btn { display: inline-flex; align-items: center; gap: 0.3rem; min-height: 34px; padding: 0.25rem 0.65rem; border-radius: 999px; font: inherit; font-size: 0.76rem; font-weight: 600; background: var(--surface-2); color: var(--text-0); border: 1px solid var(--border-1); cursor: pointer; }
    .call-chip-btn.is-active { background: color-mix(in srgb, var(--success) 16%, transparent); border-color: var(--success); color: var(--success); }
    .call-text-form { display: flex; align-items: center; gap: 0.45rem; width: 100%; }
    .call-text-input { flex: 1; min-width: 0; min-height: 38px; padding: 0.35rem 0.65rem; border-radius: 10px; border: 1px solid var(--border-2); background: var(--surface-1); color: var(--text-0); font: inherit; font-size: 1rem; }
    .call-text-send { min-height: 38px; padding: 0 0.85rem; border-radius: 10px; border: none; background: var(--grad-primary); color: var(--on-primary); font: inherit; font-size: 0.82rem; font-weight: 600; cursor: pointer; }
    @media (pointer: coarse), (max-width: 640px) {
      .call-lang-chip, .call-chip-btn, .call-lang-option, .call-text-send, .call-text-input { min-height: 44px; }
    }
    @keyframes orbPulse { 0%, 100% { transform: scale(0.97); } 50% { transform: scale(1.03); } }
    @media (max-width: 720px) {
      .composer-dock .voice-dock, .composer-dock .narration-bar { pointer-events: auto; }
      .voice-dock { border-radius: 20px; }
    }
    @media (prefers-reduced-motion: reduce) {
      .call-orb, .call-orb[data-mode="idle"], .call-orb[data-mode="thinking"], .call-orb[data-mode="speaking"], .call-status-pill[data-status="ai"] .call-status-dot, .composer-rec-dot, .voice-dock, .voice-dock-btn { animation: none; transform: none; transition: none; }
      .call-orb[data-state="thinking"]::after { animation: none; border-style: dashed; border-color: var(--ssra-gold, #FCDD09); }
    }

    .search-modal { max-width: 540px; width: 100%; background: var(--bg-1); border: 1px solid var(--border-2); border-radius: var(--radius-lg); box-shadow: var(--shadow-lg); overflow: hidden; }
    .search-head { display: flex; align-items: center; border-bottom: 1px solid var(--border-1); padding-inline-end: 6px; }
    .search-input { flex: 1; min-width: 0; width: 100%; padding: 14px 16px; border: none; background: transparent; color: var(--text-0); font: inherit; font-size: 1rem; outline: none; }
    .search-close-btn { width: 44px; height: 44px; flex-shrink: 0; border: none; border-radius: 8px; background: transparent; color: var(--text-1); cursor: pointer; display: inline-flex; align-items: center; justify-content: center; }
    .search-close-btn:hover { background: var(--surface-2); color: var(--text-0); }
    .search-results { max-height: 320px; overflow-y: auto; padding: 8px; }
    .search-listbox { display: flex; flex-direction: column; gap: 4px; }
    .acct-pop-item {
      min-height: 44px; padding: 8px; border-radius: 7px; border: none; background: transparent;
      font-size: 0.78rem; font-family: inherit; cursor: pointer;
      display: flex; align-items: center; justify-content: space-between; text-decoration: none; text-align: start; width: 100%;
    }
    .search-modal .acct-pop-item { color: var(--text-0); }
    .search-modal .acct-pop-item:hover { background: var(--surface-2); color: var(--text-0); }
    .search-modal .acct-pop-item.active { color: var(--ssra-blue); font-weight: 600; }
    .search-modal .rail-empty-hint { color: var(--text-2); }

    /* SettingsDialog: Gemini-style surface, a sliding selection pill between tabs, and direction-aware pane transitions. */
    #settings-modal-backdrop { background: var(--scrim); backdrop-filter: blur(6px); }
    #settings-modal-backdrop.open { animation: settingsFade 180ms ease both; }
    #settings-modal-backdrop.open .settings-modal { animation: settingsRise 240ms cubic-bezier(0.22, 1, 0.36, 1) both; }
    @keyframes settingsFade { from { opacity: 0; } }
    @keyframes settingsRise { from { opacity: 0; transform: translateY(8px) scale(0.985); } }
    .settings-modal {
      width: min(760px, 100%); height: min(560px, 86dvh); background: var(--modal-bg); border: 1px solid var(--border-0); border-radius: 24px;
      box-shadow: var(--shadow-modal); display: grid; grid-template-columns: 220px minmax(0, 1fr); overflow: hidden;
    }
    .settings-tabs { min-width: 0; background: var(--surface-1); padding: 1.1rem 0.75rem; display: flex; flex-direction: column; gap: 0.5rem; }
    .settings-tablist { position: relative; display: flex; flex-direction: column; gap: 2px; }
    .settings-tab-indicator {
      position: absolute; top: 0; left: 0; z-index: 0; width: var(--tab-w, 0px); height: var(--tab-h, 0px); border-radius: 999px; background: var(--accent-pill); pointer-events: none;
      transform: translate(var(--tab-x, 0px), var(--tab-y, 0px));
      transition: transform 260ms cubic-bezier(0.22, 1, 0.36, 1), width 260ms cubic-bezier(0.22, 1, 0.36, 1), height 260ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    .settings-tab-indicator.is-instant { transition: none; }
    .settings-tab-btn {
      position: relative; z-index: 1; display: flex; align-items: center; gap: 0.7rem; min-height: 44px; padding: 0 0.9rem; border-radius: 999px; border: none;
      background: transparent; color: var(--text-1); font: inherit; font-size: 0.8125rem; font-weight: 500; text-align: start; white-space: nowrap; cursor: pointer;
      transition: background-color 160ms ease, color 200ms ease;
    }
    .settings-tab-btn svg { width: 18px; height: 18px; flex-shrink: 0; }
    .settings-tab-btn:hover:not([aria-selected="true"]) { background: var(--ghost-hover); }
    .settings-tab-btn[aria-selected="true"] { color: var(--accent); }
    :root[data-theme="high-contrast"] .settings-tab-indicator { box-shadow: inset 0 0 0 1px var(--accent); }
    .settings-pane { position: relative; min-width: 0; min-height: 0; padding: 1.1rem 1.4rem 1.25rem; display: flex; flex-direction: column; gap: 0.6rem; overflow-y: auto; overscroll-behavior: contain; }
    .settings-modal .settings-pane-head { gap: 0.75rem; }
    .settings-modal .settings-pane-title { font-size: 1.15rem; font-weight: 500; letter-spacing: -0.01em; }
    .settings-close-btn {
      width: 40px; height: 40px; flex-shrink: 0; border-radius: 50%; border: none; background: transparent; color: var(--text-1); cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center; transition: background-color 160ms ease;
    }
    .settings-close-btn:hover { background: var(--ghost-hover); }
    .settings-close-btn:active { background: var(--ghost-active); }
    @media (pointer: coarse) { .settings-close-btn { width: 44px; height: 44px; } }
    .settings-pane.is-entering .settings-pane-title, .settings-pane.is-entering .settings-pane-body { animation: settingsPaneDown 220ms cubic-bezier(0.22, 1, 0.36, 1) both; }
    .settings-pane.is-entering[data-enter="up"] .settings-pane-title, .settings-pane.is-entering[data-enter="up"] .settings-pane-body { animation-name: settingsPaneUp; }
    @keyframes settingsPaneDown { from { opacity: 0; transform: translateY(10px); } }
    @keyframes settingsPaneUp { from { opacity: 0; transform: translateY(-10px); } }

    /* Settings rows: title + description + control, hairline dividers, WAI-ARIA switches. */
    .set-intro { margin: 0 0 0.15rem; font-size: 0.82rem; line-height: 1.55; color: var(--text-2); }
    .set-list { display: flex; flex-direction: column; }
    .set-row { display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding: 0.8rem 0; border-top: 1px solid var(--border-0); }
    .set-row:first-child { border-top: 0; }
    .set-row.is-stacked { flex-direction: column; align-items: flex-start; gap: 0.6rem; }
    .set-row-text { display: flex; flex-direction: column; gap: 0.2rem; min-width: 0; }
    .set-row:not(.is-stacked) > .set-row-text { flex: 1 1 12rem; }
    /* Settings copy is English-only for now: isolate it so punctuation and units read correctly on RTL pages. */
    .set-intro, .set-row-title, .set-row-desc, .setv2-seg-btn { unicode-bidi: plaintext; text-align: start; }
    .set-row-title { font-size: 0.875rem; font-weight: 500; color: var(--text-0); }
    .set-row-desc { font-size: 0.78rem; line-height: 1.45; color: var(--text-2); }
    .set-switch {
      position: relative; flex-shrink: 0; width: 44px; height: 44px; margin-inline-end: -4px; padding: 0; border: none; border-radius: 999px;
      background: transparent; cursor: pointer; display: inline-flex; align-items: center; justify-content: center;
    }
    .set-switch::before { content: ""; width: 36px; height: 20px; border-radius: 999px; background: var(--switch-off); transition: background-color 180ms ease; }
    .set-switch::after {
      content: ""; position: absolute; top: 50%; left: 6px; width: 16px; height: 16px; margin-top: -8px; border-radius: 50%;
      background: #FFFFFF; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.3); transition: transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
    }
    .set-switch[aria-checked="true"]::before { background: var(--accent); }
    .set-switch[aria-checked="true"]::after { transform: translateX(16px); background: var(--switch-on-knob); }
    :root[dir="rtl"] .set-switch::after { left: auto; right: 6px; }
    :root[dir="rtl"] .set-switch[aria-checked="true"]::after { transform: translateX(-16px); }
    :root[data-theme="high-contrast"] .set-switch::before { box-shadow: inset 0 0 0 1px var(--border-1); }
    .set-btn {
      display: inline-flex; align-items: center; gap: 0.5rem; flex-shrink: 0; min-height: 40px; padding: 0 1rem; border-radius: 999px; border: 1px solid var(--border-1);
      background: transparent; color: var(--text-0); font: inherit; font-size: 0.8125rem; font-weight: 500; white-space: nowrap; text-decoration: none; cursor: pointer;
      transition: background-color 160ms ease, border-color 160ms ease;
    }
    .set-btn:hover { background: var(--ghost-hover); }
    .set-btn:active { background: var(--ghost-active); }
    .set-btn-danger { color: var(--danger); border-color: color-mix(in srgb, var(--danger) 45%, transparent); }
    .set-btn-danger:hover { background: color-mix(in srgb, var(--danger) 8%, transparent); }
    @media (pointer: coarse) { .set-btn { min-height: 44px; } }
    /* Phones: a near full-screen sheet with a horizontal, scrollable tab row; the same pill slides sideways. */
    @media (max-width: 640px) {
      .settings-modal { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); height: min(92dvh, 720px); border-radius: 20px; }
      .settings-tabs { padding: 0.9rem 0.75rem 0.4rem; gap: 0.35rem; }
      .settings-tablist { flex-direction: row; overflow-x: auto; scrollbar-width: none; }
      .settings-tablist::-webkit-scrollbar { display: none; }
      .settings-tab-btn { padding: 0 0.85rem; }
      .settings-pane { padding: 0.85rem 1rem 1rem; }
      .set-row { flex-wrap: wrap; }
      .set-row.is-stacked .set-btn { white-space: normal; text-align: start; }
      .setv2-segmented { border-radius: 18px; }
      .setv2-segmented:not(.is-chips) .setv2-seg-btn { flex: 1 1 auto; text-align: center; }
    }

    .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0, 0, 0, 0); border: 0; }
    .is-hidden { display: none !important; }
    .active-conv-title { font-weight: 600; font-size: 0.9rem; color: var(--text-0); max-width: 34ch; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; unicode-bidi: plaintext; }
    .composer-hint { flex: 1; min-width: 0; font-size: 0.8rem; color: var(--text-1); }
    .composer-hint:empty { display: none; }
    .composer-keys { font-size: 0.75rem; color: var(--text-2); }
    /* Pinned to the bottom of the main column: under the centred landing group, and under the docked composer in chat. */
    .composer-disclosure { flex-shrink: 0; width: 100%; max-width: 820px; margin: 0 auto; padding: 0.2rem 1.4rem max(0.7rem, env(safe-area-inset-bottom)); font-size: 0.75rem; line-height: 1.45; color: var(--text-2); text-align: center; }
    .locale-notice { margin: 0.75rem auto 0; max-width: 820px; width: calc(100% - 2rem); padding: 0.6rem 0.85rem; border-radius: var(--radius-sm); border: 1px solid var(--border-2); background: var(--surface-2); color: var(--text-0); font-size: 0.84rem; line-height: 1.45; }
    /* Beside a conversation the label of the demo is one quiet line, and no box that seems to cover the text. */
    .app-content[data-view="chat"] #rnd-disclosure { margin-top: 0; padding: 0.35rem 0.5rem; border-color: transparent; background: transparent; color: var(--text-1); font-size: 0.78rem; text-align: center; }
    .noscript-note { position: fixed; inset: auto 1rem 1rem 1rem; z-index: 200; margin: 0; padding: 1rem; border: 2px solid var(--focus-ring); border-radius: var(--radius-md); background: var(--bg-1); color: var(--text-0); }
    .confirm-modal { max-width: 440px; width: 100%; background: var(--bg-1); border: 1px solid var(--border-2); border-radius: var(--radius-lg); box-shadow: var(--shadow-lg); padding: 1.25rem 1.4rem; display: flex; flex-direction: column; gap: 0.75rem; }
    .confirm-modal-field { display: flex; flex-direction: column; gap: 0.35rem; font-size: 0.86rem; color: var(--text-1); }
    .confirm-modal-input { min-height: 44px; padding: 0.5rem 0.7rem; border-radius: var(--radius-sm); border: 1px solid var(--border-2); background: var(--surface-1); color: var(--text-0); font: inherit; font-size: 1rem; }
    .call-modal-title { margin: 0; color: var(--text-0); font-size: 1.25rem; }
    .call-transcript-live { flex-shrink: 0; margin: 0; font-size: 0.9rem; color: var(--text-1); min-height: 2.5rem; }
    .call-prompts-row { display: flex; gap: 0.5rem; flex-wrap: wrap; justify-content: center; }
    .call-actions-row { display: flex; gap: 0.65rem; margin-top: 0.5rem; }
    .danger-outline-btn { background: rgba(251, 113, 133, 0.2); border-color: var(--danger); color: var(--danger); }
    .danger-text-btn { color: var(--danger); }
    .settings-heading { margin: 0; padding: 0.15rem 0.75rem 0.35rem; font-size: 1.1rem; font-weight: 500; letter-spacing: -0.01em; color: var(--text-0); }
    .settings-pane-head { display: flex; justify-content: space-between; align-items: center; }
    .settings-pane-title { margin: 0; color: var(--text-0); font-size: 1.05rem; }
    .settings-pane-body { font-size: 0.86rem; color: var(--text-2); line-height: 1.55; }
    .settings-actions-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }
    .turn-content-text { display: flex; flex-direction: column; gap: 0.6rem; line-height: 1.64; color: var(--text-0); font-variant-numeric: tabular-nums; }
    .turn-content-text .md-p { margin: 0; white-space: pre-wrap; line-height: 1.64; }
    .turn-content-text .md-h2, .turn-content-text .md-h3 { margin: 0.35rem 0 0.05rem; font-size: 1rem; font-weight: 600; color: var(--text-0); line-height: 1.4; }
    .turn-content-text .md-h4 { margin: 0.25rem 0 0; font-size: 0.92rem; font-weight: 600; color: var(--text-1); line-height: 1.4; }
    .turn-content-text .md-list { margin: 0.15rem 0; padding-inline-start: 1.45rem; display: flex; flex-direction: column; gap: 0.42rem; max-width: 70ch; }
    .turn-content-text .md-list li { margin: 0; padding-inline-start: 0.15rem; line-height: 1.58; color: var(--text-0); }
    .turn-content-text .md-list li::marker { color: var(--ssra-blue-bright); font-weight: 600; }
    .turn-content-text .md-ol { list-style-type: decimal; }
    .turn-content-text .md-inline-code { padding: 0.12em 0.38em; background: var(--surface-2); border: 1px solid var(--border-1); border-radius: 5px; font-family: var(--font-mono); font-size: 0.86em; color: var(--ssra-blue-bright); unicode-bidi: isolate; }
    .turn-content-text .md-link { color: var(--ssra-blue-bright); font-weight: 600; text-decoration: underline; text-decoration-color: color-mix(in srgb, currentColor 40%, transparent); text-underline-offset: 2px; unicode-bidi: isolate; }
    .turn-content-text .md-link:hover { color: var(--ssra-green); text-decoration-color: currentColor; }
    .turn-content-text .md-blockquote { margin: 0.2rem 0; padding: 0.5rem 0.85rem; border-inline-start: 3px solid var(--ssra-blue-bright); background: var(--surface-1); border-start-end-radius: var(--radius-sm); border-end-end-radius: var(--radius-sm); color: var(--text-1); font-style: italic; }
    .turn-content-text .md-callout { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 0.45rem; align-items: baseline; margin: 0.2rem 0 0; padding: 0.65rem 0.85rem; background: color-mix(in srgb, var(--success) 6%, var(--card-bg)); border: 1px solid color-mix(in srgb, var(--success) 35%, transparent); border-radius: var(--radius-sm); font-size: 0.88rem; line-height: 1.55; color: var(--text-1); }
    .turn-content-text .md-callout strong { color: var(--success); font-size: 0.76rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }
    .turn-content-text .md-callout-warning, .turn-content-text .md-callout-caution, .turn-content-text .md-callout-important { background: color-mix(in srgb, var(--warning) 7%, var(--card-bg)); border-color: color-mix(in srgb, var(--warning) 40%, transparent); }
    .turn-content-text .md-callout-warning strong, .turn-content-text .md-callout-caution strong, .turn-content-text .md-callout-important strong { color: var(--warning); }
    .turn-content-text .md-hr { border: 0; border-top: 1px solid var(--border-1); margin: 0.45rem 0; }
    .turn-content-text .md-hr + .md-p { font-size: 0.8rem; color: var(--text-3); font-style: italic; line-height: 1.5; }
    .turn-content-text .md-code-block { margin: 0.35rem 0; padding: 0.75rem 0.9rem; background: var(--surface-2); border: 1px solid var(--border-1); border-radius: var(--radius-sm); font-family: var(--font-mono); font-size: 0.83rem; overflow-x: auto; white-space: pre; unicode-bidi: isolate; }
    .turn-content-text .md-table-wrap { margin: 0.35rem 0; overflow-x: auto; border: 1px solid var(--border-1); border-radius: var(--radius-sm); }
    .turn-content-text .md-table { width: 100%; border-collapse: collapse; font-size: 0.86rem; font-variant-numeric: tabular-nums; }
    .turn-content-text .md-table th, .turn-content-text .md-table td { padding: 0.48rem 0.7rem; text-align: start; border-bottom: 1px solid var(--border-1); }
    .turn-content-text .md-table th { background: var(--surface-2); color: var(--text-0); font-weight: 600; }
    .turn-content-text .md-table tbody tr:last-child td { border-bottom: 0; }
    .turn-content-text .md-table tbody tr:nth-child(even) { background: var(--surface-1); }
    @media (forced-colors: active) {
      .turn-content-text .md-callout, .turn-content-text .md-table-wrap { border: 1px solid CanvasText; }
      .turn-content-text .md-blockquote { border-inline-start: 4px solid CanvasText; }
    }
    .bubble, .landing-chip-text, .citation-pill, .gen-ui-card p, .gen-kv dd, .locale-notice, .composer-disclosure { overflow-wrap: anywhere; }
    .rail-empty-hint { padding: 0.75rem; font-size: 0.78rem; color: var(--rail-text); }
    :focus-visible { outline: 3px solid var(--focus-ring); outline-offset: 2px; }
    .rail-wrap *:focus-visible { outline: 3px solid var(--focus-ring-rail); outline-offset: 2px; }
    .search-input:focus-visible { outline: 3px solid var(--focus-ring) !important; outline-offset: 2px; box-shadow: 0 0 0 3px var(--focus-halo); }
    /* Keyboard focus keeps the composer's own 3px ring; pointer focus relies on the pill's focus-within ring. */
    .composer-textarea:focus-visible { outline: 3px solid var(--focus-ring); outline-offset: 2px; border-radius: 12px; box-shadow: 0 0 0 3px var(--focus-halo); }
    :root[data-input-modality="pointer"] .composer-textarea:focus-visible { outline: none; box-shadow: none; }
    /* One ring around the whole box is enough to show where the typing goes. */
    @supports selector(:has(*)) {
      .composer-box .composer-textarea:focus-visible { outline: none; box-shadow: none; }
      :root:not([data-input-modality="pointer"]) .composer-box:has(.composer-textarea:focus-visible) { outline: 3px solid var(--focus-ring); outline-offset: 0; border-color: transparent; box-shadow: none; }
    }
    /* Responsive overrides come after the base rules so they take effect. */
    @media (max-width: 640px) {
      .chat-header {
        display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto auto; gap: 0 0.25rem;
        grid-template-areas: "rail title voice locale kebab" "status status status status status"; padding: max(0.4rem, env(safe-area-inset-top)) max(0.55rem, env(safe-area-inset-right)) 0.4rem max(0.55rem, env(safe-area-inset-left));
      }
      .header-left, .header-right { display: contents; }
      #header-rail-btn { grid-area: rail; }
      #active-conv-title { grid-area: title; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      #open-call-btn { grid-area: voice; }
      #header-kebab-wrap { grid-area: kebab; }
      #net-status-badge { grid-area: status; justify-self: start; min-width: 0; margin-top: 0.3rem; }
      #header-langsel { grid-area: locale; }
      /* Phones show the globe only; the accessible name still comes from #langsel-sr-label. */
      #langsel-code, .langsel-btn .langsel-auto, .langsel-btn > svg:last-child { display: none; }
      .langsel-btn { width: 44px; min-width: 44px; padding: 0; justify-content: center; }
      .chat-header .btn-label { display: none; }
      .landing { padding: 1rem 0.85rem 1.25rem; }
      .landing-prompts { padding-inline: 0.825rem; }
      .composer-keys { display: none; }
      .composer-dock { padding: 0.45rem 0.6rem 0.25rem; }
      .composer-disclosure { padding: 0.15rem 0.85rem max(0.55rem, env(safe-area-inset-bottom)); }
    }
    /* Short screens (landscape phones): scroll the whole column so the conversation keeps its space. */
    @media (max-height: 500px) and (orientation: landscape) {
      .app-main-col { overflow-y: auto; }
      .app-content, .app-content[data-view="landing"], .chat-area, .message-list, .landing { flex: none; overflow: visible; }
      .message-list { mask-image: none; -webkit-mask-image: none; }
      .composer-keys { display: none; }
      .composer-dock { padding-block: 0.35rem 0.2rem; }
      .composer-disclosure { padding-bottom: max(0.45rem, env(safe-area-inset-bottom)); }
    }
    /* Low-data mode and reduced transparency drop blur, decorative backgrounds, shadows and motion. */
    :root[data-low-data="true"] body::before { background: var(--bg-0); }
    :root[data-low-data="true"] *, :root[data-low-data="true"] *::before, :root[data-low-data="true"] *::after {
      backdrop-filter: none !important; box-shadow: none !important; animation: none !important; transition: none !important;
    }
    @media (prefers-reduced-transparency: reduce) {
      body::before { background: var(--bg-0); }
      *, *::before, *::after { backdrop-filter: none !important; }
    }
    @media (forced-colors: active) {
      .send-btn, .rail-new-btn, .icon-btn, .turn-act-btn, .landing-chip, .bubble, .gen-ui-card, .composer-box { border: 1px solid CanvasText; }
      .status-dot { forced-color-adjust: none; background: CanvasText; }
      .ssra-main-gradient, .composer-placeholder { display: none !important; }
      .settings-tab-indicator { background: transparent; border: 2px solid Highlight; }
      .set-switch::before { border: 1px solid CanvasText; background: Canvas; }
      .set-switch[aria-checked="true"]::before { background: Highlight; }
      .set-switch::after { forced-color-adjust: none; background: CanvasText; }
      .composer-box.has-placeholder-overlay .composer-textarea::placeholder { color: GrayText; }
      :focus-visible { outline-color: Highlight; }
    }
    @media (prefers-reduced-motion: reduce) {
      .rail-wrap { transition: none !important; }
      *, *::before, *::after { scroll-behavior: auto !important; animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0.01ms !important; }
    }
    .jump-open-tag { font-size: 0.7rem; color: var(--text-3); }
  </style>
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <noscript><p class="noscript-note">SSRA Assist needs JavaScript to answer questions. For SSRA tax services, use the official e-Tax portal: https://etax.nra.gov.ss/</p></noscript>

  <div id="ssra-app-shell" class="app-shell chatv2" data-sidebar="open" data-mobile-rail="closed" data-locale="${locale}">
    <div id="rail-hotzone" class="rail-hotzone" aria-hidden="true"></div>
    <div id="rail-mobile-backdrop" class="rail-mobile-backdrop" aria-hidden="true"></div>
    <!-- Left Conversation Rail (ConversationRail.tsx + AccountRail.tsx pattern) -->
    <aside class="rail-wrap" id="conversation-rail" aria-label="Conversation history and account">
      <div class="rail-top">
        <div class="rail-brand">
          <span class="rail-mark" aria-hidden="true">${ICONS.ssraCrest}</span>
          <span>SSRA Assist</span>
        </div>
        <div class="rail-top-actions">
          <button type="button" id="rail-search-btn" class="rail-icon-btn" data-tip="Search conversations · Ctrl+K" aria-label="Search conversations" aria-keyshortcuts="Control+K">${ICONS.search}</button>
          <button type="button" id="rail-collapse-btn" class="rail-icon-btn" data-tip="Collapse sidebar · Ctrl+B" aria-label="Collapse conversations sidebar" aria-controls="conversation-rail">${ICONS.panelLeft}</button>
        </div>
      </div>

      <button type="button" id="new-chat-btn" class="rail-new-btn is-current" aria-label="New Conversation" aria-keyshortcuts="Control+Shift+O">
        ${ICONS.newChat}<span id="new-chat-label" class="rail-new-label">New Conversation</span><kbd class="rail-kbd" aria-hidden="true">Ctrl+Shift+O</kbd>
      </button>

      <p id="rail-device-note" class="rail-device-note is-hidden" role="status"></p>
      <nav id="rail-conv-list" class="rail-list" aria-label="Saved conversations"></nav>

      <!-- Signed-out footer: Sign in · Register navigate to /signin and /signup; the gear opens Settings -->
      <div class="rail-footer">
        <div class="rail-auth" role="group" aria-label="Your e-Tax account">
          <button type="button" id="rail-signin-btn" class="rail-auth-btn rail-auth-signin">Sign in</button>
          <button type="button" id="rail-register-btn" class="rail-auth-btn rail-auth-register">Register</button>
        </div>
        <button type="button" id="open-settings-btn" class="rail-icon-btn" data-tip="Settings" aria-label="Settings &amp; Privacy">${ICONS.settings}</button>
      </div>
    </aside>

    <!-- Main Column -->
    <div class="app-main-col">
      <!-- Main canvas gradient (21st.dev gradient-background-4 as native CSS; see .ssra-main-gradient) -->
      <div class="ssra-main-gradient" aria-hidden="true"></div>
      <header class="chat-header hdrv2">
        <div class="header-left">
          <button type="button" id="header-rail-btn" class="top-bar-icon-btn icon-btn hdrv2-collapse" aria-label="Open conversations" title="Open sidebar  Ctrl+B" aria-expanded="false" aria-controls="conversation-rail">${ICONS.panelLeft}</button>
          <span id="active-conv-title" class="active-conv-title is-hidden" dir="auto"></span>
          <span id="net-status-badge" class="status-badge is-hidden" role="status" aria-live="polite"><span class="status-dot" aria-hidden="true"></span><span id="net-status-text"></span></span>
        </div>
        <div class="header-right">
          <button type="button" id="open-call-btn" class="top-bar-icon-btn icon-btn call-btn hdrv2-call" aria-label="Open voice input options" title="Call receptionist">${ICONS.phone}</button>
          <div id="header-langsel" class="langsel">
            <button type="button" id="langsel-btn" class="langsel-btn" data-testid="langsel-btn" aria-haspopup="dialog" aria-expanded="false" aria-controls="lang-menu-dialog" title="Response language: auto-detected">
              <span id="langsel-sr-label" class="sr-only">Response language: Auto-detect (currently English)</span>
              ${ICONS.globe}
              <span id="langsel-code" aria-hidden="true">${locale.toUpperCase()}</span>
              <span id="lang-auto-badge" class="langsel-auto" data-testid="lang-auto-badge" aria-hidden="true">auto</span>
              ${ICONS.chevronDown}
            </button>
          </div>
          <div id="header-kebab-wrap" class="hdrv2-kebab">
            <button type="button" id="header-kebab-btn" class="top-bar-icon-btn icon-btn" data-testid="header-kebab-btn" aria-label="More options" aria-expanded="false" aria-controls="header-options-menu" title="More options">${ICONS.kebab}</button>
            <div id="header-options-menu" class="hdrv2-menu" role="group" aria-label="More options">
              <button type="button" id="header-menu-theme-btn" class="hdrv2-menu-item"><span id="header-menu-theme-icon" aria-hidden="true">${ICONS.moon}</span><span id="header-menu-theme-label">Theme: Dark</span></button>
              <button type="button" id="header-menu-settings-btn" class="hdrv2-menu-item">${ICONS.settings}<span id="header-menu-settings-label">Settings</span></button>
              <button type="button" id="header-menu-clear-btn" class="hdrv2-menu-item">${ICONS.trash}<span id="header-menu-clear-label">Clear conversation</span></button>
              <button type="button" id="export-conv-report-btn" class="hdrv2-menu-item" data-testid="export-conv-report-btn">${ICONS.download}<span id="export-conv-report-label">Download conversation report</span></button>
              <a href="https://etax.nra.gov.ss/" id="header-menu-portal-link" class="hdrv2-menu-item" rel="noopener noreferrer">${ICONS.bookOpen}<span id="header-menu-portal-label">Official e-Tax portal</span><span aria-hidden="true">${ICONS.arrowUpRight}</span></a>
            </div>
          </div>
        </div>
      </header>

      <main id="main-content" class="app-content" tabindex="-1" data-view="landing">
        ${IS_RND_DEPLOYMENT ? `<p id="rnd-disclosure" class="locale-notice" role="note">${RND_DISCLOSURES[uiLocale] ?? RND_DISCLOSURES.en}</p>` : ""}
        <p id="locale-notice" class="locale-notice is-hidden" role="status"></p>
        <div id="update-notice" class="locale-notice update-notice is-hidden">
          <span id="update-notice-text" role="status"></span>
          <button type="button" id="update-notice-btn" class="turn-act-btn"></button>
        </div>
        <!-- Landing Hero State: headline above the centred composer; suggestions sit under the composer -->
        <div id="landing-view" class="landing">
          <h1 id="landing-headline" class="ldv2-headline">How can I help with your South Sudan taxes today?</h1>
        </div>

        <!-- Active Conversation Message List -->
        <div id="chat-view" class="chat-area is-hidden" aria-label="Chat conversation">
          <h1 id="chat-view-heading" class="sr-only">SSRA Assist Conversation</h1>
          <div id="ssra-chat-messages" class="message-list" aria-label="Conversation messages"></div>
          <button type="button" id="scroll-to-latest-btn" class="scroll-to-latest is-hidden" aria-label="Go to the latest answer" title="Go to the latest answer">${ICONS.chevronDown}</button>
        </div>
        <div id="chat-announcer" class="sr-only" lang="en" role="status" aria-live="polite" aria-atomic="true"></div>

        <!-- Floating Composer Dock -->
        <div class="composer-dock">
          <!-- WCAG 2.2 SC 1.4.2 NarrationBar (NarrationBar.tsx pattern) -->
          <div id="narration-bar" class="narration-bar is-hidden" role="region" aria-label="Read-aloud controls" data-testid="narration-bar">
            <div class="narration-text">
              <span id="narration-label" class="narration-label" aria-live="polite">Reading aloud</span>
              <span id="narration-sentence" class="narration-sentence" aria-hidden="true"></span>
            </div>
            <div class="narration-actions">
              <button type="button" id="narration-pause-btn" class="narration-btn" aria-label="Pause reading">${ICONS.pause}</button>
              <button type="button" id="narration-stop-btn" class="narration-btn" aria-label="Stop reading" aria-keyshortcuts="Escape">${ICONS.stop}</button>
            </div>
          </div>
          <!-- Main Chat VoiceModeDock (VoiceModeDock.tsx & voice-dock.css pattern) -->
          <section id="voice-mode-dock" class="voice-dock is-hidden" data-phase="idle" data-floor="idle" aria-label="Voice mode" data-testid="voice-dock">
            <p id="voice-dock-sr" class="sr-only" role="status" aria-atomic="true"></p>
            <div class="voice-dock-status">
              <div class="voice-dock-orb-wrap" aria-hidden="true">
                <div id="voice-dock-orb" class="call-orb" data-mode="idle" data-state="idle">
                  <span class="call-orb-core"></span>
                  <span class="call-orb-halo"></span>
                </div>
              </div>
              <div class="voice-dock-text">
                <p id="voice-dock-label" class="voice-dock-label" data-testid="voice-dock-label">Listening</p>
                <p id="voice-dock-detail" class="voice-dock-detail" data-testid="voice-dock-detail">Go ahead — I’ll send it when you pause.</p>
              </div>
            </div>
            <div class="voice-dock-controls">
              <button type="button" id="voice-dock-end" class="voice-dock-end" data-testid="voice-dock-end" aria-label="End voice mode">End</button>
              <span class="voice-dock-spacer"></span>
              <button type="button" id="voice-dock-mic-off" class="voice-dock-btn" data-testid="voice-dock-mic-off" aria-label="Turn the microphone off — nothing is sent" aria-keyshortcuts="Escape" data-tip="Turn the microphone off — nothing is sent">${ICONS.micOff}</button>
              <button type="button" id="voice-dock-pause" class="voice-dock-btn is-hidden" data-testid="voice-dock-pause" aria-label="Pause reading" data-tip="Pause reading">${ICONS.pause}</button>
              <button type="button" id="voice-dock-primary" class="voice-dock-btn voice-dock-primary" data-testid="voice-dock-primary" data-action="send" aria-label="Send now" data-tip="Send now"><span id="voice-dock-ring" class="voice-dock-ring" aria-hidden="true"><svg viewBox="0 0 36 36"><circle cx="18" cy="18" r="16.5" pathLength="100"></circle></svg></span><span id="voice-dock-primary-icon">${ICONS.check}</span></button>
            </div>
          </section>
          <form id="ssra-chat-form" class="composer-box cmpv2" data-attachments="${attachmentsOn ? "on" : "off"}">
            <div id="composer-drop-overlay" class="composer-drop-overlay is-hidden" aria-hidden="true"><span id="composer-drop-text">Drop your files here</span></div>
            <!-- Composer Attachment Chips & Privacy Note (ChatInput.tsx pattern) -->
            <div id="composer-attachments" class="composer-attachments is-hidden" aria-label="Attached documents"></div>
            <p id="composer-attachment-privacy" class="composer-attachment-privacy is-hidden" role="note">Files are checked on this device for their format only. Server-side OCR and malware scanning remain disabled under OQ-017; do not attach confidential taxpayer records in public chat.</p>
            <div id="composer-file-questions" class="composer-file-questions is-hidden" role="group"></div>
            <input id="composer-file-input" type="file" multiple accept=".pdf,.docx,.xlsx,.csv,.txt,image/*" class="sr-only" aria-hidden="true" tabindex="-1" />
            <input id="composer-camera-input" type="file" accept="image/*" capture="environment" class="sr-only" aria-hidden="true" tabindex="-1" />
            <label for="ssra-chat-input" class="sr-only">Ask SSRA Assist</label>
            <button type="button" id="composer-add-btn" class="composer-circle-btn add-circle-btn${attachmentsOn ? "" : " is-hidden"}" data-testid="composer-add-btn" data-tip="Add to conversation" aria-haspopup="dialog" aria-expanded="false" aria-label="Add file or photo" title="Add file, screenshot, or photo">${ICONS.plus}</button>
            <textarea id="ssra-chat-input" class="composer-textarea" rows="1" required aria-describedby="composer-keys-text" placeholder="Ask anything you need about taxes"></textarea>
            <div id="composer-placeholder" class="composer-placeholder" aria-hidden="true"><span id="composer-placeholder-text" class="composer-placeholder-text">Ask anything you need about taxes</span></div>
            <!-- In-Composer Active Recording Panel (ChatInput.tsx composer-active-recording pattern) -->
            <div id="composer-recording-bar" class="composer-active-recording is-hidden" data-testid="composer-active-recording">
              <div class="composer-rec-label">
                <span class="composer-rec-dot" aria-hidden="true"></span>
                <span id="composer-rec-text">Listening…</span>
              </div>
              <div class="composer-rec-controls">
                <span class="composer-waveform" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span></span>
                <button type="button" id="composer-rec-cancel" class="composer-rec-cancel" data-testid="composer-rec-cancel" aria-label="Cancel voice recording">${ICONS.close}</button>
                <button type="button" id="composer-rec-confirm" class="composer-rec-confirm" data-testid="composer-rec-confirm" aria-label="Confirm voice recording">${ICONS.check}</button>
              </div>
            </div>
            <div class="composer-toolbar cmpv2-bar">
              <div class="composer-tools-left">
                <span id="composer-hint" class="composer-hint" lang="en" dir="ltr" role="status" aria-live="polite"></span>
                <span id="composer-keys-text" class="composer-keys">Enter to send · Shift+Enter for a new line · Ctrl+K to search</span>
              </div>
              <div class="composer-tools-right">
                <button type="button" id="voice-dictate-btn" class="composer-circle-btn mic-circle-btn" data-testid="composer-mic" data-tip="Dictate" title="Dictate into message" aria-label="Start speaking">${ICONS.mic}</button>
                <button type="button" id="composer-voicemode-btn" class="composer-circle-btn voicemode-circle-btn is-primary-slot" data-testid="composer-voicemode" data-tip="Enter voice mode" aria-pressed="false" aria-label="Enter voice conversation mode" title="Toggle hands-free voice conversation">${ICONS.voiceWave}</button>
                <button type="submit" id="ssra-chat-submit" class="composer-circle-btn send-circle-btn send-btn is-hidden" data-testid="composer-send" data-tip="Send message" aria-label="Send message">${ICONS.sendUp}</button>
              </div>
            </div>
          </form>
          <div id="landing-prompts" class="landing-prompts" role="group" aria-label="Suggested tax questions">
            <button type="button" class="landing-chip" data-chip-idx="0" data-prompt="How do I register for a TIN step by step?">
              <span class="landing-chip-icon" aria-hidden="true">${ICONS.idCard}</span>
              <span class="landing-chip-text" data-chip-text-idx="0">How do I register for a TIN step by step?</span>
            </button>
            <button type="button" class="landing-chip" data-chip-idx="1" data-prompt="How much is PAYE salary tax on 250,000 SSP per month?">
              <span class="landing-chip-icon" aria-hidden="true">${ICONS.calculator}</span>
              <span class="landing-chip-text" data-chip-text-idx="1">How much is PAYE salary tax on 250,000 SSP per month?</span>
            </button>
            <button type="button" class="landing-chip" data-chip-idx="2" data-prompt="Please calculate withholding tax WHT on a contract invoice of 1,000,000 SSP">
              <span class="landing-chip-icon" aria-hidden="true">${ICONS.receipt}</span>
              <span class="landing-chip-text" data-chip-text-idx="2">Calculate WHT on a contract invoice of 1,000,000 SSP</span>
            </button>
          </div>
        </div>
        <p class="composer-disclosure" lang="en" dir="ltr">SSRA Assist is an automated AI assistant and can make mistakes.</p>
      </main>
    </div>
  </div>

  <!-- AI Call Receptionist Modal (CallScreen.tsx & CallOrb.tsx pattern) -->
  <div id="call-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="call-modal-title">
    <div class="call-modal call-card--live">
      <header class="call-header">
        <div id="call-status-pill" class="call-status-pill" data-status="consent">
          <span class="call-status-dot" aria-hidden="true"></span>
          <span id="call-status-label">AI Receptionist · Automated</span>
        </div>
        <div class="call-header-meta">
          <div class="call-lang">
            <button type="button" id="call-lang-chip" class="call-lang-chip" aria-expanded="false" aria-controls="call-lang-menu" aria-label="Call language: English · auto">
              ${ICONS.globe}
              <span id="call-lang-chip-text">English · auto</span>
              ${ICONS.chevronDown}
            </button>
            <div id="call-lang-menu" class="call-lang-menu is-hidden" role="group" aria-label="Call language">
              <button type="button" aria-pressed="true" class="call-lang-option" data-call-lang="en"><span>English</span></button>
              <button type="button" aria-pressed="false" class="call-lang-option" data-call-lang="ar"><span>العربية</span></button>
            </div>
          </div>
          <span id="call-timer" class="call-timer">00:00</span>
        </div>
      </header>
      <div class="eyebrow-pill">${ICONS.mic} Voice input</div>
      <h2 id="call-modal-title" class="call-modal-title" lang="en" dir="ltr" tabindex="-1">Speak or choose a sample question</h2>
      <p id="call-transcript-live" class="call-transcript-live" lang="en" dir="ltr">Voice typing uses SSRA server speech recognition when available and falls back to your browser's speech recognition (English and Arabic; your browser may process audio outside SSRA) when server speech is offline. Do not speak or type a TIN, balance, or other private account details in this public chat.</p>
      <p id="call-voice-status" class="call-transcript-live" lang="en" dir="ltr" role="status" aria-live="polite">Ready. Tap Start voice conversation for hands-free back-and-forth, or choose a sample question.</p>
      <div class="call-thread-wrap">
        <div id="call-thread" class="call-thread" role="log" aria-label="Call transcript">
          <p class="call-system-note" lang="en" dir="ltr">You are speaking with SSRA Assist, an automated AI assistant. It can make mistakes.</p>
        </div>
        <button type="button" id="call-jump-btn" class="call-jump is-hidden">${ICONS.chevronDown} Jump to latest</button>
      </div>
      <div class="call-prompts-row">
        <button type="button" class="icon-btn call-sample-btn" data-voice-q="Where can I find general e-Tax filing guidance?">${ICONS.messageSquare} "General e-Tax guidance"</button>
        <button type="button" class="icon-btn call-sample-btn" data-voice-q="Where can I find general customs guidance?">${ICONS.messageSquare} "General customs guidance"</button>
      </div>
      <!-- In-Call Receptionist Controls Strip & Typed Turn Form (CallScreen.tsx lines 393-498 parity) -->
      <div class="call-controls-strip" role="toolbar" aria-label="Call receptionist controls">
        <button type="button" id="call-repeat-btn" class="call-chip-btn is-hidden" data-testid="call-repeat-btn">${ICONS.refresh} Repeat last</button>
        <button type="button" id="call-more-detail-btn" class="call-chip-btn is-hidden" data-testid="call-more-detail-btn">More detail</button>
        <button type="button" id="call-pace-btn" class="call-chip-btn" data-testid="call-pace-btn" aria-pressed="false">Slower pace</button>
        <button type="button" id="call-type-toggle-btn" class="call-chip-btn" data-testid="call-type-toggle-btn" aria-expanded="false" aria-controls="call-text-form">Type a question</button>
      </div>
      <form id="call-text-form" class="call-text-form is-hidden" data-testid="call-text-form">
        <input id="call-text-input" class="call-text-input" data-testid="call-text-input" type="text" maxlength="500" aria-label="Type your question" placeholder="Type your question for SSRA Assist…" autocomplete="off" />
        <button type="submit" id="call-text-send" class="call-text-send" data-testid="call-text-send">Send</button>
      </form>
      <footer class="call-dock">
        <div class="call-dock-side">
          <button type="button" id="call-mute-btn" class="call-ctl" aria-pressed="false" aria-label="Mute microphone" title="Mute microphone">${ICONS.mic}</button>
        </div>
        <div class="call-orb-wrap" aria-hidden="true">
          <div id="call-orb" class="call-orb" data-mode="idle">
            <span class="call-orb-core"></span>
            <span class="call-orb-halo"></span>
          </div>
        </div>
        <div class="call-dock-side">
          <button type="button" id="call-officer-btn" class="call-ctl" aria-label="How to contact SSRA" title="How to contact SSRA">${ICONS.user}</button>
          <button type="button" id="call-hangup-btn" class="call-ctl call-ctl--hangup" aria-label="End call" title="End call">${ICONS.phoneOff}</button>
        </div>
      </footer>
      <div class="call-actions-row">
        <button type="button" id="call-listen-btn" class="icon-btn">${ICONS.mic} Start voice conversation</button>
        <button type="button" id="call-interrupt-btn" class="icon-btn">${ICONS.stop} Interrupt &amp; speak</button>
        <button type="button" id="close-call-btn" class="icon-btn danger-outline-btn">${ICONS.close} Close</button>
      </div>
    </div>
  </div>

  <!-- ConversationSearch Modal (ConversationSearch.tsx pattern, Ctrl+K) -->
  <div id="search-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Search conversations">
    <div class="search-modal">
      <div class="search-head">
        <input id="conv-search-input" class="search-input" type="text" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="conv-search-listbox" aria-label="Search saved conversations" placeholder="Search saved conversations… (Esc to close)" autocomplete="off" />
        <button type="button" id="close-search-btn" class="search-close-btn" aria-label="Close search">${ICONS.close}</button>
      </div>
      <div id="conv-search-results" class="search-results"></div>
    </div>
  </div>

  <!-- Tabbed SettingsDialog Modal (SettingsDialog.tsx pattern) -->
  <div id="settings-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-label="Settings">
    <div class="settings-modal">
      <div class="settings-tabs">
        <div class="settings-heading">Settings</div>
        <div class="settings-tablist" role="tablist" aria-label="Settings categories" aria-orientation="vertical">
          <span id="settings-tab-indicator" class="settings-tab-indicator is-instant" aria-hidden="true"></span>
          <button type="button" id="settings-tab-general" class="settings-tab-btn active" role="tab" aria-selected="true" aria-controls="settings-pane" tabindex="0" data-settings-tab="general">${ICONS.sliders}<span>General &amp; Theme</span></button>
          <button type="button" id="settings-tab-voice" class="settings-tab-btn" role="tab" aria-selected="false" aria-controls="settings-pane" tabindex="-1" data-settings-tab="voice">${ICONS.speaker}<span>Voice &amp; Speech</span></button>
          <button type="button" id="settings-tab-profile" class="settings-tab-btn" role="tab" aria-selected="false" aria-controls="settings-pane" tabindex="-1" data-settings-tab="profile">${ICONS.user}<span>Taxpayer Profile</span></button>
          <button type="button" id="settings-tab-privacy" class="settings-tab-btn" role="tab" aria-selected="false" aria-controls="settings-pane" tabindex="-1" data-settings-tab="privacy">${ICONS.lock}<span>Privacy &amp; Erasure</span></button>
        </div>
      </div>
      <div id="settings-pane" class="settings-pane" role="tabpanel" aria-labelledby="settings-tab-general">
        <div class="settings-pane-head">
          <h2 id="settings-pane-title" class="settings-pane-title">General &amp; theme</h2>
          <button type="button" id="close-settings-btn" class="settings-close-btn" aria-label="Close settings">${ICONS.close}</button>
        </div>
        <div id="settings-pane-body" class="settings-pane-body"></div>
      </div>
    </div>
  </div>

  <!-- In-page confirmation and rename dialog (replaces window.prompt / window.confirm) -->
  <div id="confirm-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="confirm-modal-title" aria-describedby="confirm-modal-message">
    <form id="confirm-modal-form" class="confirm-modal">
      <h2 id="confirm-modal-title" class="settings-pane-title"></h2>
      <p id="confirm-modal-message" class="settings-pane-body"></p>
      <label id="confirm-modal-field" class="confirm-modal-field is-hidden">
        <span>Conversation name</span>
        <input id="confirm-modal-input" class="confirm-modal-input" type="text" maxlength="64" autocomplete="off" />
      </label>
      <div class="settings-actions-row">
        <button type="button" id="confirm-modal-cancel" class="icon-btn">Cancel</button>
        <button type="submit" id="confirm-modal-ok" class="icon-btn"></button>
      </div>
    </form>
  </div>

  <!-- Composer Add-Attachment Modal (ChatInput.tsx addmenu-dialog pattern) -->
  <div id="addmenu-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="composer-attach-title">
    <div class="addmenu-modal">
      <div class="settings-pane-head">
        <h2 id="composer-attach-title" class="settings-pane-title">${ICONS.plus} Add to conversation</h2>
        <button type="button" id="close-addmenu-btn" class="icon-btn" aria-label="Close attachment options">${ICONS.close} Close</button>
      </div>
      <div class="addmenu-list" role="group" aria-label="Attachment options">
        <button type="button" id="addmenu-upload-btn" class="addmenu-opt">
          <span aria-hidden="true">${ICONS.file}</span>
          <span class="addmenu-opt-copy">
            <span class="addmenu-opt-title">Upload a file or screenshot</span>
            <span id="addmenu-upload-desc" class="addmenu-opt-desc">PDF, DOCX, XLSX, CSV, TXT, or image (max 3 files, 40 MB)</span>
          </span>
        </button>
        <button type="button" id="addmenu-camera-btn" class="addmenu-opt">
          <span aria-hidden="true">${ICONS.camera}</span>
          <span class="addmenu-opt-copy">
            <span class="addmenu-opt-title">Take a photo</span>
            <span class="addmenu-opt-desc">Scan a tax notice, receipt, or portal screen with your camera</span>
          </span>
        </button>
      </div>
    </div>
  </div>

  <!-- Document & Screenshot Inspection Modal (DocumentInspectionModal.tsx pattern, OQ-017 truthful state) -->
  <div id="doc-inspect-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="doc-modal-title">
    <div class="doc-modal">
      <header class="doc-modal-header">
        <div>
          <h2 id="doc-modal-title" class="settings-pane-title" tabindex="-1">Document inspection</h2>
          <div id="doc-modal-badges" class="doc-modal-badges"></div>
        </div>
        <button type="button" id="close-doc-modal-btn" class="icon-btn" aria-label="Close document inspection">${ICONS.close}</button>
      </header>
      <section class="doc-modal-section" aria-label="Client security preflight">
        <h3 class="doc-modal-section-title">Client-Side Security Preflight</h3>
        <p id="doc-modal-preflight-note" class="composer-attachment-privacy"></p>
      </section>
      <section id="doc-read-section" class="doc-modal-section is-hidden" aria-labelledby="doc-read-title">
        <h3 id="doc-read-title" class="doc-modal-section-title"></h3>
        <ul id="doc-read-facts" class="doc-read-facts" role="list"></ul>
        <p id="doc-read-status" class="doc-read-status" role="status" tabindex="-1"></p>
        <div class="doc-read-actions">
          <button type="button" id="doc-read-btn" class="icon-btn is-hidden" aria-describedby="doc-read-status"></button>
          <button type="button" id="doc-read-cancel-btn" class="icon-btn is-hidden"></button>
        </div>
        <div id="doc-read-result" class="doc-read-result"></div>
      </section>
      <section class="doc-modal-section" aria-label="Analysis status">
        <h3 class="doc-modal-section-title">Analysis &amp; Reconciliation Status (OQ-017)</h3>
        <p id="doc-modal-oq017-note" class="composer-attachment-privacy">Automated OCR extraction, malware scanning, and tax figure reconciliation are unavailable until SSRA approves OQ-017 providers and legal snapshot rules. Do not upload confidential taxpayer records in public chat.</p>
        <p id="doc-modal-recon-note" class="composer-attachment-privacy is-hidden" data-testid="doc-modal-recon-note"></p>
      </section>
      <section id="doc-modal-copilot-section" class="doc-modal-section" aria-label="Portal Co-Pilot guidance">
        <h3 id="doc-modal-copilot-title" class="doc-modal-section-title">SSRA Official e-Tax Co-Pilot Guidance</h3>
        <ol id="doc-modal-copilot-steps" class="doc-modal-prompts-list" data-testid="doc-modal-copilot-steps"></ol>
      </section>
      <section class="doc-modal-section" aria-label="Suggested public questions">
        <h3 class="doc-modal-section-title">Suggested Public Questions</h3>
        <div id="doc-modal-prompts" class="doc-modal-prompts-list"></div>
      </section>
      <footer class="doc-modal-footer">
        <button type="button" id="doc-modal-report-btn" class="icon-btn">${ICONS.download} Download inspection receipt</button>
        <button type="button" id="doc-modal-close-secondary-btn" class="icon-btn">${ICONS.close} Close</button>
      </footer>
    </div>
  </div>

  <!-- CameraCapture Modal (CameraCapture.tsx pattern) -->
  <div id="camera-modal-backdrop" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="camera-modal-title">
    <div class="camera-modal">
      <div class="settings-pane-head">
        <h2 id="camera-modal-title" class="settings-pane-title">${ICONS.camera} Scan Document</h2>
        <button type="button" id="close-camera-btn" class="icon-btn" aria-label="Close camera">${ICONS.close} Close</button>
      </div>
      <p id="camera-error" class="composer-attachment-privacy" role="status">Rear-camera access is disabled under this public chat's Permissions-Policy (camera=()). Use Choose photo below or Upload a file.</p>
      <video id="camera-video" class="camera-video is-hidden" autoplay playsinline muted></video>
      <canvas id="camera-canvas" class="is-hidden"></canvas>
      <div class="doc-modal-footer">
        <button type="button" id="camera-fallback-file-btn" class="icon-btn">${ICONS.camera} Choose photo or image</button>
        <button type="button" id="camera-capture-btn" class="icon-btn" disabled>${ICONS.check} Capture</button>
      </div>
    </div>
  </div>

  <!-- LanguageMenu Dialog Overlay (LanguageMenu.tsx & overlays.css pattern) -->
  <div id="lang-menu-overlay" class="lmv2-overlay modal-backdrop" data-testid="lang-menu-overlay">
    <div id="lang-menu-dialog" class="lmv2" role="dialog" aria-modal="true" aria-label="Response language">
      <div class="lmv2-head">
        <h2 id="lang-menu-title">Response language</h2>
        <button type="button" id="close-lang-menu-btn" class="dlgv2-x lmv2-x" aria-label="Close language picker">${ICONS.close}</button>
      </div>
      <div id="lang-menu-list" class="lmv2-list" role="radiogroup" aria-label="Language selection">
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="auto" aria-checked="true" tabindex="0">
          <span class="lmv2-names">
            <span class="lmv2-name">Auto-detect</span>
            <span class="lmv2-native" id="lang-opt-auto-native">Answers follow the language you type</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <div id="lang-group-available" class="lmv2-group-label" role="none" aria-hidden="true">Available</div>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="en" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">English</span>
            <span class="lmv2-native">English (en)</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="pga" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Juba Arabic</span>
            <span class="lmv2-native">Arabi Juba · عربي جوبا (pga)</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="ar" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Arabic</span>
            <span class="lmv2-native">العربية (ar)</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <div id="lang-group-unreviewed" class="lmv2-group-label" role="none" aria-hidden="true">Not yet reviewed (interface in English)</div>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="din" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Thuɔŋjäŋ Dinka</span>
            <span class="lmv2-native">Thuɔŋjäŋ (din) · Not yet reviewed</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="nus" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Thok Naath Nuer</span>
            <span class="lmv2-native">Thok Naath (nus) · Not yet reviewed</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="bfa" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Bari</span>
            <span class="lmv2-native">Kutuk na Bari (bfa) · Not yet reviewed</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="zne" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Pazande</span>
            <span class="lmv2-native">Pazande (zne) · Not yet reviewed</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
        <button type="button" role="radio" class="lmv2-opt" data-lang-opt="shk" aria-checked="false" tabindex="-1">
          <span class="lmv2-names">
            <span class="lmv2-name">Dhøg Cøllø Shilluk</span>
            <span class="lmv2-native">Dhøg Cøllø (shk) · Not yet reviewed</span>
          </span>
          <span class="lmv2-check" aria-hidden="true">${ICONS.check}</span>
        </button>
      </div>
      <div id="lang-menu-foot" class="lmv2-foot">
        Pick a language to always answer in it, or let answers follow the language you type.
      </div>
    </div>
  </div>

  <script nonce="${nonce}">
    (() => {
      const ICONS = ${JSON.stringify(ICONS)};
      // Trusted Types: the only script URL this page may load is its own service worker.
      const scriptUrlPolicy = window.trustedTypes?.createPolicy
        ? window.trustedTypes.createPolicy("ssra-web-script-url", {
            createScriptURL: (url) => {
              if (url !== "/sw.js") throw new TypeError("Script URL not allowed: " + url);
              return url;
            },
          })
        : null;
      if ("serviceWorker" in navigator) {
        caches?.keys?.().then((keys) => {
          keys.forEach((k) => {
            if (k !== "ssra-assist-public-shell-v2026.10.8") caches.delete(k);
          });
        }).catch(() => {});
        navigator.serviceWorker
          .register(scriptUrlPolicy ? scriptUrlPolicy.createScriptURL("/sw.js") : "/sw.js", {
            updateViaCache: "none",
          })
          .then((reg) => reg.update())
          .catch(() => {});
      }

      // W3C Trusted Types & 6-character HTML Escaping (FE-G3)
      function escapeHtml(str) {
        return String(str ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;")
          .replace(/\x60/g, "&#96;");
      }
      const ttPolicy = window.trustedTypes?.createPolicy
        ? window.trustedTypes.createPolicy("ssra-web-html", { createHTML: (h) => h })
        : null;
      function setSafeHtml(el, htmlStr) {
        if (!el) return;
        el.innerHTML = ttPolicy ? ttPolicy.createHTML(htmlStr) : htmlStr;
      }

      // FE-G5: reviewed Phase 1 interface strings only (OQ-008). Other locales fall back to English.
      const RND_DISCLOSURES = ${JSON.stringify(RND_DISCLOSURES)};
      const LOCALE_UI_STRINGS = {
        en: {
          headline: "How can I help with your South Sudan taxes today?",
          placeholders: [
            "Ask anything you need about taxes",
            "Drag and drop a screenshot for guidance",
            "Ask me to guide you through any tax task",
          ],
          callLabel: "Call receptionist",
          dropFiles: "Drop your files here",
          spokenTag: "Spoken",
          latestLabel: "Go to the latest answer",
          newChatLabel: "New Conversation",
          exportReportLabel: "Download conversation report",
          openSettingsLabel: "Settings & Privacy",
          signInLabel: "Sign in",
          registerLabel: "Register",
          settingsTip: "Settings",
          composerKeys: "Enter to send · Shift+Enter for a new line · Ctrl+K to search",
          menuSettingsLabel: "Settings",
          menuClearLabel: "Clear conversation",
          menuPortalLabel: "Official e-Tax portal",
          langMenuTitle: "Response language",
          langSelectionLabel: "Language selection",
          langCloseLabel: "Close language picker",
          langAutoNative: "Answers follow the language you type",
          langGroupAvailable: "Available",
          langGroupUnreviewed: "Not yet reviewed (interface in English)",
          langMenuFoot: "Pick a language to always answer in it, or let answers follow the language you type.",
          netStatusOffline: "Offline · reconnect to get current guidance",
          netStatusLowData: "Low-data mode · online",
          netStatusOnline: "Online",
          newVersion: "There is a newer version of this page.",
          reload: "Reload",
          newVersionFiles: "Add your files again after that.",
          newVersionLost: "What you have written here is not kept.",
          tooManyQuestions: "Too many questions were sent in a short time, so this one wasn’t answered.",
          waitSeconds: "Wait {seconds} seconds, then try again.",
          waitMoment: "Wait a moment, then try again.",
          docRead: {
            title: "Document reading",
            button: "Read this document",
            cancel: "Cancel",
            offer: "If you press the button or send a question, this file is sent to the SSRA Assist service. Until then it stays on this device.",
            scanned: "The service checks it for malware first.",
            unscanned: "The service does NOT check it for malware.",
            limits: "The service reads at most {pages} pages.",
            notKept: "The file is not kept.",
            demo: "This is a demo. Do not send real taxpayer papers.",
            preparing: "Making the photo smaller to save data…",
            reading: "Sending and reading the document. This can take two minutes or more. You can cancel at any time.",
            done: "The document was read.",
            resultTitle: "What was read",
            notVerified: "SSRA has not verified this document. This reading decides nothing, and a value can be missing from the list.",
            pages: "Pages read: {read} of {count}.",
            page: "Page {page}",
            madeSmaller: "The photo was made smaller before it was sent.",
            scanFoundNothing: "The malware scan found nothing. That does not prove that the file is harmless.",
            notScanned: "The file was NOT checked for malware.",
            noValues: "No amounts, dates or numbers were found.",
            check: "Check this against the paper",
            review: "Must be checked by a person",
            probably: "Probably:",
            notSent: "The file was not sent to the SSRA Assist service. It was not read and not checked for malware.",
            sentNoResult: "Sending the file to the SSRA Assist service was started, but no result came back.",
            maybeRead: "The service may have read the file.",
            attachmentsOff: "Files and photos cannot be added at the moment. Type your question instead.",
            attachNote: "When you send your question, each attached file is sent to the SSRA Assist service to be read. It is not kept.",
            noSecrets: "Do not attach confidential taxpayer records in public chat.",
            noFigures: "SSRA Assist does not compare tax figures in a document and does not calculate tax from them (OQ-017).",
            chat: {
              // The core API has to know the words of these questions: libs/ssra_documents, asking.py and words.py.
              placeholder: "Ask about your file",
              overviewQuestion: "What is in this file?",
              amountsQuestion: "Which amounts are in this file?",
              datesQuestion: "Which dates are in this file?",
              askAccount: "Ask SSRA whether this account is official",
              cashQuestion: "Does SSRA accept tax in cash?",
              nothingFromSsra: "SSRA Assist has no approved answer to this question. To ask SSRA yourself, use https://etax.nra.gov.ss/.",
              accountQuestion: "Verify account {account}. Is it an official SSRA account for tax payment?",
              next: "Next questions",
              reading: "Reading {name}…",
              waiting: "Only a few files can be read at a time. This page tries again in {seconds} seconds.",
              waitingOne: "Only a few files can be read at a time. This page tries again in 1 second.",
              looking: "Looking in your file…",
              isReading: "Reading…",
              read: "Read",
              readOnePage: "Read, 1 page",
              readPages: "Read, {pages} pages",
              notRead: "Not read",
              cannotBeRead: "Cannot be read",
              added: "{name} attached.",
              removed: "File removed.",
              tooMany: "A conversation takes up to 3 files. Remove one to add another.",
              typeQuestion: "Type a question about your file.",
              notSent: "Attached files are not sent with your question.",
              stillAsked: "Your next questions are asked of each attached file too. Remove a file to ask without it.",
              files: "Attached files",
              oneFile: "1 file, not kept",
              manyFiles: "{count} files, not kept",
              fromFile: "From your file",
              fromSsra: "From SSRA",
              looksLike: "It looks like {document}, because it says:",
              canAsk: "You can ask what is in the file, or which amounts or dates it names. Try other words too.",
              canCheck: "Before you pay or sign anything, check with SSRA what the paper says.",
              more: "The file has more that fits your question. Ask about one part of it.",
              onlyShows: "These are lines of the file, word for word. SSRA Assist cannot explain a file, translate it, or sum it up in its own words.",
              notChecked: "SSRA has not checked this file. These are the words of the file, not of SSRA.",
              noText: "Questions about this file cannot be answered, because its text is not clear or too long. Try a clear photo of one page.",
              notAnswered: "Your question was not answered.",
              notKept: "An answer from your file was shown here. It was not kept. Attach the file again to ask more about it.",
              isInChat: "The answer from your file is in the chat.",
              withoutFile: "SSRA Assist answered your question without this file.",
              inOtherChat: "An answer arrived in another conversation.",
            },
            kinds: {
              overview: "Printed in the file, among other things:",
              found: "The file says:",
              compared: "Compare these lines:",
              genuine: "Nobody can tell from the picture of a paper whether it is genuine.",
              not_found: "The file does not seem to say this.",
              other: "The file says:",
            },
            documents: {
              receipt: "a receipt",
              invoice: "an invoice",
              assessment_notice: "a tax assessment notice",
              payment_slip: "a payment slip",
              tax_return: "a tax return",
              certificate: "a certificate",
              customs_declaration: "a customs declaration",
              bank_statement: "a bank statement",
              payslip: "a payslip",
              contract: "a contract",
              letter: "a letter",
            },
            warnings: {
              do_not_pay: "Do not pay into an account because a paper names it. Ask in the chat how to check the official payment channels of SSRA.",
              asks_for_cash: "The file asks for cash. Before you give money to anyone, ask in the chat how tax is paid.",
              names_a_phone: "The file names a phone number. Do not trust it only because the paper names it. Ask in the chat for the official contact of SSRA.",
              other: "Check with SSRA before you act on what this file says.",
            },
            legibility: {
              legible: "The text is clear enough to read.",
              partly_legible: "Only part of the text is clear enough to read.",
              not_legible: "The text is not clear enough to read.",
            },
            advice: {
              no_text_found: "No text was found. Take a photo of the whole printed side of the paper in daylight.",
              blurred: "The picture is blurred. Hold the phone still and straight over the page, then take the photo again.",
              faint_or_dark: "The text is too faint or too dark. Take the photo again in daylight, without a shadow on the page.",
              small_print: "The print is too small in the photo. Take the photo closer, one part of the page at a time.",
              language_not_supported: "The reader was tested only with English, Arabic and Juba Arabic. Compare every value with the paper.",
              pictures_not_read: "The file has pictures. What they show was not read.",
              hidden_text: "The file holds text that the page does not show. Compare every value with the page itself.",
              more_pages_than_read: "Not all pages were read. Send the other pages as a separate file.",
              more_values_than_shown: "The document has more values than this list. Look for the others in the document.",
              other: "Compare every value with the paper.",
            },
            names: {
              tin: "Taxpayer number, TIN",
              account_number: "Account number",
              document_reference: "Document number",
              amount: "Amount",
              rate: "Rate",
              date: "Date",
              other: "Value",
            },
            doubts: {
              lookalike_letters: "It has letters that look like digits, such as O and 0.",
              unusual_grouping: "The commas or points stand in unusual places.",
              second_reading_differs: "Two readings gave different results.",
              no_second_reading: "It was read only once, so there is nothing to compare it with.",
              low_confidence: "The text is hard to read here.",
              identity_value: "It points to a person, a business or an account.",
              language_not_supported: "The reader was not tested in this language.",
              irregular_table: "It stands in a table with an irregular form.",
              hidden_text_on_page: "This page holds text that it does not show.",
              numbers_of_page_unreliable: "Two readings of this page differ often. Trust no number on it without a look at the paper.",
              part_of_longer_number: "It may be only a piece of the number, or a minus may be missing.",
              no_such_date: "The calendar has no such date.",
            },
            problems: {
              too_large: "This file is larger than {size}. Send fewer pages or a smaller picture.",
              unsupported_kind: "This kind of file cannot be read. Save it as a PDF, or take a photo of it.",
              malware_found: "The malware scan refused this file, so it was not read. Do not open it and do not send it to anyone.",
              encrypted_or_damaged_pdf: "This PDF has a password or is damaged. Save a copy without a password, or take a photo of the page.",
              active_content: "This PDF has a program or other files inside, so it is not opened. Take a photo of the page.",
              unreadable_word_file: "This Word file has a password or a program inside, or it is damaged. Save it as a PDF and add that.",
              no_pages: "This file has no pages. Choose another file.",
              empty_page: "A page of this file is empty. Choose another file, or take the photo again.",
              image_too_large: "This picture is too large, or too long and narrow. Choose a smaller picture, or take the photo again.",
              unreadable_image: "This picture cannot be opened. Take the photo again, or save it as JPEG.",
              too_large_to_open: "This file gets too large when it is opened. Send fewer pages at a time.",
              unreadable_document: "The document could not be read. Take a clear photo of the page and try that.",
              time_limit_exceeded: "Reading took too long, so there is no result. Try again with fewer pages.",
              busy: "Too many documents are being read at the moment.",
              scan_unavailable: "The malware scan is not working at the moment, so nothing was read. Try again later.",
              daily_limit_reached: "No more pages can be read today. Try again tomorrow, or type your question in the chat.",
              sealed_text_unknown: "This file has to be read again before it can answer. Send your question once more.",
              reading_unavailable: "Documents cannot be read at the moment. Try again later, or type your question in the chat.",
              offline: "The connection was lost before a result came back. Check your connection and try again.",
              stopped: "You stopped the reading, so there is no result.",
              other: "Something went wrong, and there is no result. Try again in a few minutes.",
            },
          },
          chipTexts: [
            "How do I register for a TIN step by step?",
            "How much is PAYE salary tax on 250,000 SSP per month?",
            "Calculate WHT on a contract invoice of 1,000,000 SSP",
          ],
          chipPrompts: [
            "How do I register for a TIN step by step?",
            "How much is PAYE salary tax on 250,000 SSP per month?",
            "Please calculate withholding tax WHT on a contract invoice of 1,000,000 SSP",
          ],
        },
        pga: {
          headline: "Kif ana agdar asaidu inta fi darayib ta South Sudan al-yom?",
          placeholders: [
            "As'al ayi su'al inta dayir ala darayib",
            "Jurr sura ta shasha wa khalli hina aashan irshad",
            "Agul leya awarik tariga ta ayi shughul ta dariba",
          ],
          callLabel: "Ittasil bil istiqbal",
          dropFiles: "Khalli malafat taki hina",
          spokenTag: "Bil sot",
          latestLabel: "Amshi le ijaba al-akhir",
          newChatLabel: "Wanasa Jadida",
          exportReportLabel: "Nazzil taqrir ta al-wanasa",
          openSettingsLabel: "I'dadat wa Khususiya",
          signInLabel: "Sajjil dukhul",
          registerLabel: "Tasjil jadid",
          settingsTip: "I'dadat",
          composerKeys: "Enter aashan tarsil · Shift+Enter satir jadid · Ctrl+K bahis",
          menuSettingsLabel: "I'dadat",
          menuClearLabel: "Imsah al-wanasa",
          menuPortalLabel: "Mawqi e-Tax al-rasmi",
          langMenuTitle: "Lugha ta al-ijaba",
          langSelectionLabel: "Ikhtiyar al-lugha",
          langCloseLabel: "Aqfil qayima ta al-lugha",
          langAutoNative: "Al-ijaba bititba al-lugha al-inta bitaktub biha",
          langGroupAvailable: "Mutah",
          langGroupUnreviewed: "Lissa ma tammat muraja'a (al-wajiha bil-Inglizi)",
          langMenuFoot: "Ikhtar lugha aashan al-ijaba dayman takun biha, aw khalli al-ijaba tatba lughatak.",
          netStatusOffline: "Offline · arja' ittasal aashan talga irshad al-hali",
          netStatusLowData: "Wad' tawfir al-bayanat (Low-data mode) · online",
          netStatusOnline: "Online",
          newVersion: "Fi nuskha jadid ta safha de.",
          reload: "Fata tani",
          newVersionFiles: "Ba'ad kida, khutu malafat taki tani.",
          newVersionLost: "Kalam al katabta hini ma bi agud.",
          tooManyQuestions: "Nas rasal as'ila ketir fi wakit gisayir, ashan kida su'al de ma ligo ijaba.",
          waitSeconds: "Intazir {seconds} sawani, ba'den jarrib tani.",
          waitMoment: "Intazir shwaya, ba'den jarrib tani.",
          docRead: {
            title: "Gira'a ta waraga",
            button: "Agra waraga de",
            cancel: "Wagif",
            offer: "Kan inta dus zirar de aw rasil su'al, malaf de bi rasil le khidma ta SSRA Assist. Gabli kida huwa bi kun fi jihaz de bes.",
            scanned: "Khidma de bi fatish virus awal.",
            unscanned: "Khidma de MA bi fatish virus.",
            limits: "Khidma de bi agra {pages} safhat bes, ma aktar.",
            notKept: "Malaf ma bi hafiz.",
            demo: "De demo bes. Ma rasil warag hagigi ta nas al-bi dafa dariba.",
            preparing: "Bi sagir sura ashan wafir data…",
            reading: "Bi rasil wa bi agra waraga. Mumkin shil dagigaten. Inta bi agdar wagif ayi wakit.",
            done: "Gira'a ta waraga khalas.",
            resultTitle: "Al-haja al-gara",
            notVerified: "SSRA lissa ma akkid waraga de. Gira'a de ma bi garrir haja, wa yimkin haja nagis min lista de.",
            pages: "Safhat al-gara: {read} min {count}.",
            page: "Safha {page}",
            madeSmaller: "Sura bigo sagir gabli ma rasil.",
            scanFoundNothing: "Taftish ta virus ma ligo haja. Lakin de ma bi akkid malaf de kwes.",
            notScanned: "MA fatish virus fi malaf de.",
            noValues: "Ma ligo gurush, tarik aw nimra.",
            check: "Garin de ma waraga",
            review: "Lazim zol yashuf de",
            probably: "Yimkin:",
            notSent: "Malaf de ma rasil le khidma ta SSRA Assist. Ma gara wa ma fatish virus.",
            sentNoResult: "Bada rasil malaf le khidma ta SSRA Assist, lakin natija ma ja.",
            maybeRead: "Yimkin khidma gara malaf.",
            attachmentsOff: "Hassa ma mumkin khutu malafat wala suwar. Aktib su'al taki.",
            attachNote: "Lamma inta rasil su'al taki, kulu malaf al-inta khutu bi rasil le khidma ta SSRA Assist ashan gira'a. Malaf ma bi hafiz.",
            noSecrets: "Ma khutu sijillat sirri ta dariba fi wanasa al-amm.",
            noFigures: "SSRA Assist ma bi garin nimar ta dariba fi waraga, wa ma bi ahsib dariba minnu (OQ-017).",
            chat: {
              placeholder: "As'al an malaf taki",
              overviewQuestion: "Shunu maktub fi waraga de?",
              amountsQuestion: "Kam gurush maktub fi waraga de?",
              datesQuestion: "Tarikh shunu maktub fi waraga de?",
              askAccount: "As'al SSRA kan hisab de rasmi",
              cashQuestion: "SSRA bi shilu gurush cash?",
              nothingFromSsra: "SSRA Assist ma indu ijaba rasmi le su'al de. Kan inta dayir as'al SSRA be nafsak, amshi fi https://etax.nra.gov.ss/.",
              accountQuestion: "Verify account {account}. De hisab rasmi ta SSRA ashan dafa dariba?",
              next: "As'ila tani",
              reading: "Bi agra {name}…",
              waiting: "Mumkin agra warag shwaya bas fi wakit wahid. Safha de bi jarib tani ba'd {seconds} sawani.",
              waitingOne: "Mumkin agra warag shwaya bas fi wakit wahid. Safha de bi jarib tani ba'd shwaya.",
              looking: "Bi fatish fi malaf taki…",
              isReading: "Bi agra…",
              read: "Gara",
              readOnePage: "Gara, safha 1",
              readPages: "Gara, {pages} safhat",
              notRead: "Ma gara",
              cannotBeRead: "Ma mumkin agra",
              added: "{name} indafa.",
              removed: "Malaf shalo.",
              tooMany: "Wanasa wahid bi shilu 3 malafat bes. Shil wahid ashan tidif tani.",
              typeQuestion: "Aktib su'al an malaf taki.",
              notSent: "Malafat al murfaga ma bi mshi ma su'al taki.",
              stillAsked: "As'ila taki al-jaya bi as'al kulu malaf al-inta khutu kaman. Shil malaf kan inta dayir as'al bidun malaf.",
              files: "Malafat",
              oneFile: "Malaf 1, ma hafiz",
              manyFiles: "{count} malafat, ma hafiz",
              fromFile: "Min malaf taki",
              fromSsra: "Min SSRA",
              looksLike: "Yimkin de {document}, ashan fi maktub:",
              canAsk: "Inta bi agdar as'al shunu fi malaf, aw kam gurush wa tarikh maktub fi. Jarrib kalimat tani kaman.",
              canCheck: "Gabli inta dafa aw waggi ayi haja, as'al SSRA an kalam ta waraga de.",
              more: "Fi malaf de fi haja ziyada le su'al taki. As'al an hita wahid minnu.",
              onlyShows: "De kalamat ta malaf zey maktub. SSRA Assist ma bi agdar sharah malaf, tarjim huwo, wala lakhis huwo be kalam to.",
              notChecked: "SSRA lissa ma fatish malaf de. De kalam ta malaf, ma kalam ta SSRA.",
              noText: "Ma mumkin jawib as'ila an malaf de, ashan kitaba ma wadih aw tawil shadid. Jarrib sura wadih ta safha wahid.",
              notAnswered: "Su'al taki ma ligo ijaba.",
              notKept: "Hina kan fi ijaba min malaf taki. Ijaba de ma hafiz. Khutu malaf tani kan inta dayir as'al ziyada.",
              isInChat: "Ijaba min malaf taki fi wanasa.",
              withoutFile: "SSRA Assist jawab su'al taki bidun malaf de.",
              inOtherChat: "Ijaba ja fi wanasa tani.",
            },
            kinds: {
              overview: "Maktub fi malaf de, ma haja tani:",
              found: "Malaf bi gul:",
              compared: "Garin kitaba de:",
              genuine: "Ma fi zol bi agdar arif min sura ta waraga kan waraga de hagigi.",
              not_found: "Zey malaf de ma bi gul haja de.",
              other: "Malaf bi gul:",
            },
            documents: {
              receipt: "isal",
              invoice: "fatura",
              assessment_notice: "jawab ta rabit ta dariba",
              payment_slip: "waraga ta dafa",
              tax_return: "iqrar ta dariba",
              certificate: "shahada",
              customs_declaration: "bayan ta jamarik",
              bank_statement: "kashf hisab ta bank",
              payslip: "waraga ta mahiya",
              contract: "agid",
              letter: "jawab",
            },
            warnings: {
              do_not_pay: "Ma dafa fi hisab ashan waraga bes katibu. As’al fi wanasa keif tashuf mahal rasmi ta dafa le SSRA.",
              asks_for_cash: "Malaf de dayir cash. Gabli inta adi gurush le ayi zol, as'al fi wanasa keif dafa dariba.",
              names_a_phone: "Fi nimra ta telefon fi malaf de. Ma sadig nimra de ashan waraga bes katibu. As'al fi wanasa an nimra rasmi ta SSRA.",
              other: "As'al SSRA gabli ma taamil haja be kalam ta malaf de.",
            },
            legibility: {
              legible: "Kitaba wadih kifaya ashan gira'a.",
              partly_legible: "Hita bes min kitaba wadih kifaya ashan gira'a.",
              not_legible: "Kitaba ma wadih kifaya ashan gira'a.",
            },
            advice: {
              no_text_found: "Ma ligo kitaba. Sawir wijj ta waraga kulu fi nur ta nahar.",
              blurred: "Sura ma wadih. Amsik telefon sabit wa adil fog waraga, ba'den sawir tani.",
              faint_or_dark: "Kitaba khafif shadid aw dalam. Sawir tani fi nur ta nahar, bidun dull fog waraga.",
              small_print: "Kitaba sagir shadid fi sura. Garib telefon wa sawir hita hita ta safha.",
              language_not_supported: "Gira'a de jarrabu bil Inglizi, Arabi wa Arabi Juba bes. Garin kulu nimra ma waraga.",
              pictures_not_read: "Fi suwar fi malaf. Al-fi suwar ma gara.",
              hidden_text: "Fi malaf de fi kitaba al-ma bi zahir fi safha. Garin kulu nimra ma safha zatu.",
              more_pages_than_read: "Ma gara safhat kulu. Rasil safhat al-baagi fi malaf tani.",
              more_values_than_shown: "Waraga indu nimrat ziyada min lista de. Shuf al-baagi fi waraga zatu.",
              other: "Garin kulu nimra ma waraga.",
            },
            names: {
              tin: "Nimra ta dariba, TIN",
              account_number: "Nimra ta hisab",
              document_reference: "Nimra ta waraga",
              amount: "Gurush",
              rate: "Nisba",
              date: "Tarik",
              other: "Nimra",
            },
            doubts: {
              lookalike_letters: "Fi huruf al-bi shabih nimra, zey O wa 0.",
              unusual_grouping: "Fasla aw nugta fi mahal ma adi.",
              second_reading_differs: "Gira'a itnin jabu natija muktalif.",
              no_second_reading: "Gara marra wahid bes, ma fi gira'a tani ashan garin.",
              low_confidence: "Kitaba hina saab le gira'a.",
              identity_value: "De hagg zol, sharika aw hisab.",
              language_not_supported: "Gira'a de ma jarrabu bi lugha de.",
              irregular_table: "De fi jadwal al-ma munazzam.",
              hidden_text_on_page: "Fi kitaba fi safha de al-ma bi zahir.",
              numbers_of_page_unreliable: "Gira'a itnin ta safha de muktalif ketir. Ma sadig ayi nimra fiha gabli ma tashuf waraga.",
              part_of_longer_number: "Mumkin de hita bes min nimra tawil, wala minus ma fi.",
              no_such_date: "Tarik de ma fi fi kalendar.",
            },
            problems: {
              too_large: "Malaf de akbar min {size}. Rasil safhat agal aw sura asgar.",
              unsupported_kind: "Ma mumkin agra naw ta malaf de. Hafiz huwo zey PDF, aw sawir waraga.",
              malware_found: "Taftish ta virus rafad malaf de, ashan kida ma gara. Ma aftah wa ma rasil le ayi zol.",
              encrypted_or_damaged_pdf: "PDF de indu password aw kharban. Hafiz nuskha bidun password, aw sawir safha.",
              active_content: "PDF de indu barnamij aw malafat tani juwa, ashan kida ma bi aftah. Sawir safha.",
              unreadable_word_file: "Malaf Word de indu password aw barnamij juwa, aw huwo kharban. Hafiz huwo zey PDF wa khutu huwo.",
              no_pages: "Malaf de ma indu safhat. Ikhtar malaf tani.",
              empty_page: "Fi safha fadi fi malaf de. Ikhtar malaf tani, aw sawir tani.",
              image_too_large: "Sura de kabir shadid, aw tawil wa dayyig shadid. Ikhtar sura asgar, aw sawir tani.",
              unreadable_image: "Sura de ma bi aftah. Sawir tani, aw hafiz zey JPEG.",
              too_large_to_open: "Malaf de bi bigo kabir shadid lamma aftah. Rasil safhat agal.",
              unreadable_document: "Ma gidir agra waraga. Sawir safha be sura wadih wa jarrib tani.",
              time_limit_exceeded: "Gira'a shil wakit tawil, ashan kida natija mafi. Jarrib tani be safhat agal.",
              busy: "Hassa fi warag ketir fi gira'a.",
              scan_unavailable: "Taftish ta virus ma shagal hassa, ashan kida ma gara haja. Jarrib ba'den.",
              daily_limit_reached: "Al-yom ma mumkin agra safhat tani. Jarrib bukra, aw aktib su'al taki fi wanasa.",
              sealed_text_unknown: "Lazim agra malaf de tani gabli ijaba. Rasil su'al taki marra tani.",
              reading_unavailable: "Hassa ma mumkin agra warag. Jarrib ba'den, aw aktib su'al taki fi wanasa.",
              offline: "Shabaka gata gabli natija ja. Shuf shabaka wa jarrib tani.",
              stopped: "Inta wagif gira'a, ashan kida natija mafi.",
              other: "Fi haja galat, natija mafi. Jarrib tani ba'd dagayig.",
            },
          },
          chipTexts: [
            "Kif ana aml tasjil ta TIN khatwa bi khatwa?",
            "Kam dariba ta PAYE ala ماهية 250,000 SSP fi al-shahar?",
            "Ahseb withholding tax WHT ala fatura ta 1,000,000 SSP",
          ],
          chipPrompts: [
            "Kif ana aml tasjil ta TIN fi SSRA?",
            "How much is PAYE salary tax on 250,000 SSP per month?",
            "Please calculate withholding tax WHT on a contract invoice of 1,000,000 SSP",
          ],
        },
        ar: {
          headline: "كيف يمكنني مساعدتك في ضرائب جنوب السودان اليوم؟",
          placeholders: [
            "اسأل عن أي شيء تحتاجه بخصوص الضرائب",
            "اسحب لقطة شاشة وأفلتها هنا للحصول على إرشادات",
            "اطلب مني إرشادك خلال أي معاملة ضريبية",
          ],
          callLabel: "موظف الاستقبال الصوتي",
          dropFiles: "أفلت ملفاتك هنا",
          spokenTag: "منطوق صوتياً",
          latestLabel: "انتقل إلى أحدث إجابة",
          newChatLabel: "محادثة جديدة",
          exportReportLabel: "تنزيل تقرير المحادثة",
          openSettingsLabel: "الإعدادات والخصوصية",
          signInLabel: "تسجيل الدخول",
          registerLabel: "إنشاء حساب",
          settingsTip: "الإعدادات",
          composerKeys: "Enter للإرسال · Shift+Enter لسطر جديد · Ctrl+K للبحث",
          menuSettingsLabel: "الإعدادات",
          menuClearLabel: "مسح المحادثة",
          menuPortalLabel: "بوابة e-Tax الرسمية",
          langMenuTitle: "لغة الإجابة",
          langSelectionLabel: "اختيار اللغة",
          langCloseLabel: "إغلاق قائمة اللغات",
          langAutoNative: "تتبع الإجابات اللغة التي تكتب بها تلقائياً",
          langGroupAvailable: "اللغات المعتمدة",
          langGroupUnreviewed: "قيد المراجعة (الواجهة بالإنجليزية)",
          langMenuFoot: "اختر لغة للرد بها دائماً، أو اترك الإجابات تتبع اللغة التي تكتب بها.",
          netStatusOffline: "غير متصل · أعد الاتصال للحصول على الإرشادات المحدثة",
          netStatusLowData: "وضع توفير البيانات (Low-data mode) · متصل",
          netStatusOnline: "متصل الآن",
          newVersion: "توجد نسخة أحدث من هذه الصفحة.",
          reload: "إعادة التحميل",
          newVersionFiles: "بعد ذلك أضف ملفاتك مرة أخرى.",
          newVersionLost: "لن يُحفظ ما كتبته هنا.",
          tooManyQuestions: "أُرسلت أسئلة كثيرة خلال وقت قصير، لذلك لم تتم الإجابة عن هذا السؤال.",
          waitSeconds: "انتظر (المدة بالثواني: {seconds})، ثم حاول مرة أخرى.",
          waitMoment: "انتظر قليلاً، ثم حاول مرة أخرى.",
          docRead: {
            title: "قراءة المستند",
            button: "اقرأ هذا المستند",
            cancel: "إلغاء",
            offer: "إذا ضغطت على الزر أو أرسلت سؤالاً يُرسَل هذا الملف إلى خدمة SSRA Assist. وحتى ذلك الحين يبقى على هذا الجهاز.",
            scanned: "تفحصه الخدمة أولاً بحثاً عن البرامج الضارة.",
            unscanned: "تنبيه: لا تفحص الخدمة الملف بحثاً عن البرامج الضارة.",
            limits: "أقصى عدد للصفحات التي تقرؤها الخدمة: {pages}.",
            notKept: "لا يُحتفظ بالملف.",
            demo: "هذه نسخة تجريبية. لا ترسل أوراقاً حقيقية لدافعي الضرائب.",
            preparing: "يجري تصغير الصورة لتوفير البيانات…",
            reading: "يجري إرسال المستند وقراءته. قد يستغرق ذلك دقيقتين. يمكنك الإلغاء في أي وقت.",
            done: "تمت قراءة المستند.",
            resultTitle: "ما تمت قراءته",
            notVerified: "لم تتحقق هيئة الإيرادات (SSRA) من هذا المستند. هذه القراءة لا تقرر شيئاً، وقد تنقص القائمةَ بعضُ القيم.",
            pages: "الصفحات المقروءة: {read} من {count}.",
            page: "الصفحة {page}",
            madeSmaller: "صُغّرت الصورة قبل إرسالها.",
            scanFoundNothing: "لم يجد فحص البرامج الضارة شيئاً. وهذا لا يثبت أن الملف غير ضار.",
            notScanned: "تنبيه: لم يُفحص الملف بحثاً عن البرامج الضارة.",
            noValues: "لم يُعثر على مبالغ أو تواريخ أو أرقام.",
            check: "قارن هذه القيمة بالورقة",
            review: "يجب أن يراجعها شخص",
            probably: "على الأرجح:",
            notSent: "لم يُرسَل الملف إلى خدمة SSRA Assist، ولم يُقرأ ولم يُفحص بحثاً عن البرامج الضارة.",
            sentNoResult: "بدأ إرسال الملف إلى خدمة SSRA Assist، لكن لم تصل أي نتيجة.",
            maybeRead: "وربما قرأت الخدمة الملف.",
            attachmentsOff: "لا يمكن إضافة الملفات والصور حالياً. اكتب سؤالك بدلاً من ذلك.",
            attachNote: "عندما ترسل سؤالك يُرسَل كل ملف مرفق إلى خدمة SSRA Assist لقراءته. ولا يُحتفظ به.",
            noSecrets: "لا ترفق سجلات ضريبية سرية في المحادثة العامة.",
            noFigures: "لا يقارن SSRA Assist الأرقام الضريبية في المستند ولا يحسب الضريبة منها (OQ-017).",
            chat: {
              placeholder: "اسأل عن ملفك",
              overviewQuestion: "ماذا يوجد في هذا الملف؟",
              amountsQuestion: "ما المبالغ المكتوبة في هذا الملف؟",
              datesQuestion: "ما التواريخ المكتوبة في هذا الملف؟",
              askAccount: "اسأل SSRA هل هذا الحساب رسمي",
              cashQuestion: "هل تقبل SSRA دفع الضريبة نقداً (cash)؟",
              nothingFromSsra: "ليس لدى SSRA Assist إجابة معتمدة عن هذا السؤال. لتسأل SSRA بنفسك، استخدم https://etax.nra.gov.ss/.",
              accountQuestion: "تحقق من الحساب (verify account) {account}. هل هو حساب رسمي لهيئة الإيرادات (SSRA) لدفع الضرائب؟",
              next: "أسئلة تالية",
              reading: "تجري قراءة {name}…",
              waiting: "لا يمكن قراءة سوى ملفات قليلة في وقت واحد. ستحاول هذه الصفحة مرة أخرى (المدة بالثواني: {seconds}).",
              waitingOne: "لا يمكن قراءة سوى ملفات قليلة في وقت واحد. ستحاول هذه الصفحة مرة أخرى بعد ثانية.",
              looking: "يجري البحث في ملفك…",
              isReading: "تجري القراءة…",
              read: "تمت القراءة",
              readOnePage: "تمت القراءة، صفحة واحدة",
              readPages: "تمت القراءة، عدد الصفحات: {pages}",
              notRead: "لم يُقرأ",
              cannotBeRead: "لا يمكن قراءته",
              added: "أُرفق الملف {name}.",
              removed: "أُزيل الملف.",
              tooMany: "تتسع المحادثة لثلاثة ملفات كحد أقصى. أزل ملفاً لتضيف غيره.",
              typeQuestion: "اكتب سؤالاً عن ملفك.",
              notSent: "لا تُرسل الملفات المرفقة مع سؤالك.",
              stillAsked: "تُطرح أسئلتك التالية على كل ملف مرفق أيضاً. أزل الملف لتسأل من دونه.",
              files: "الملفات المرفقة",
              oneFile: "ملف واحد، لم يُحفظ",
              manyFiles: "عدد الملفات: {count}، لم تُحفظ",
              fromFile: "من ملفك",
              fromSsra: "من SSRA",
              looksLike: "يبدو أنه {document}، لأن فيه:",
              canAsk: "يمكنك أن تسأل عما في الملف، أو عن المبالغ أو التواريخ المذكورة فيه. وجرّب كلمات أخرى أيضاً.",
              canCheck: "قبل أن تدفع أو توقّع أي شيء، تحقق لدى SSRA مما تقوله الورقة.",
              more: "في الملف المزيد مما يناسب سؤالك. اسأل عن جزء واحد منه.",
              onlyShows: "هذه أسطر من الملف كما كُتبت. لا يستطيع SSRA Assist شرح الملف أو ترجمته أو تلخيصه بكلماته.",
              notChecked: "لم تتحقق SSRA من هذا الملف. هذا كلام الملف وليس كلام SSRA.",
              noText: "لا يمكن الإجابة عن أسئلة حول هذا الملف، لأن نصه غير واضح أو طويل جداً. جرّب صورة واضحة لصفحة واحدة.",
              notAnswered: "لم تتم الإجابة عن سؤالك.",
              notKept: "ظهرت هنا إجابة من ملفك ولم تُحفظ. أرفق الملف مرة أخرى لتسأل المزيد عنه.",
              isInChat: "الإجابة من ملفك موجودة في المحادثة.",
              withoutFile: "أجاب SSRA Assist عن سؤالك دون هذا الملف.",
              inOtherChat: "وصلت إجابة في محادثة أخرى.",
            },
            kinds: {
              overview: "مكتوب في الملف، من بين أمور أخرى:",
              found: "يقول الملف:",
              compared: "قارن بين هذه السطور:",
              genuine: "لا يستطيع أحد أن يعرف من صورة ورقة هل هي أصلية.",
              not_found: "يبدو أن الملف لا يذكر ذلك.",
              other: "يقول الملف:",
            },
            documents: {
              receipt: "إيصال",
              invoice: "فاتورة",
              assessment_notice: "إشعار ربط ضريبي",
              payment_slip: "قسيمة دفع",
              tax_return: "إقرار ضريبي",
              certificate: "شهادة",
              customs_declaration: "بيان جمركي",
              bank_statement: "كشف حساب بنكي",
              payslip: "قسيمة راتب",
              contract: "عقد",
              letter: "خطاب",
            },
            warnings: {
              do_not_pay: "لا تدفع إلى حساب لمجرد أن ورقة تذكره. اسأل في المحادثة كيف تتحقق من قنوات الدفع الرسمية لهيئة الإيرادات (SSRA).",
              asks_for_cash: "يطلب الملف الدفع نقداً. قبل أن تعطي مالاً لأي شخص، اسأل في المحادثة كيف تُدفع الضريبة.",
              names_a_phone: "يذكر الملف رقم هاتف. لا تثق به لمجرد أن الورقة تذكره. اسأل في المحادثة عن وسائل الاتصال الرسمية لهيئة الإيرادات (SSRA).",
              other: "تحقق لدى SSRA قبل أن تتصرف بناءً على ما يقوله هذا الملف.",
            },
            legibility: {
              legible: "النص واضح بما يكفي للقراءة.",
              partly_legible: "جزء فقط من النص واضح بما يكفي للقراءة.",
              not_legible: "النص غير واضح بما يكفي للقراءة.",
            },
            advice: {
              no_text_found: "لم يُعثر على نص. صوّر الوجه المطبوع من الورقة كاملاً في ضوء النهار.",
              blurred: "الصورة مهزوزة. ثبّت الهاتف فوق الصفحة مباشرة، ثم التقط الصورة مرة أخرى.",
              faint_or_dark: "النص باهت أو داكن أكثر من اللازم. التقط الصورة مرة أخرى في ضوء النهار ومن دون ظل على الصفحة.",
              small_print: "الكتابة صغيرة جداً في الصورة. التقط الصورة من مسافة أقرب، جزءاً من الصفحة في كل مرة.",
              language_not_supported: "اختُبر القارئ بالإنجليزية والعربية وعربي جوبا فقط. قارن كل قيمة بالورقة.",
              pictures_not_read: "في الملف صور، ولم يُقرأ ما تُظهره.",
              hidden_text: "يحتوي الملف على نص لا يظهر في الصفحة. قارن كل قيمة بالصفحة نفسها.",
              more_pages_than_read: "لم تُقرأ كل الصفحات. أرسل الصفحات الباقية في ملف منفصل.",
              more_values_than_shown: "في المستند قيم أكثر مما في هذه القائمة. ابحث عن الباقي في المستند نفسه.",
              other: "قارن كل قيمة بالورقة.",
            },
            names: {
              tin: "الرقم الضريبي، TIN",
              account_number: "رقم الحساب",
              document_reference: "رقم المستند",
              amount: "المبلغ",
              rate: "النسبة",
              date: "التاريخ",
              other: "قيمة",
            },
            doubts: {
              lookalike_letters: "فيها حروف تشبه الأرقام، مثل O و0.",
              unusual_grouping: "الفواصل أو النقاط في مواضع غير معتادة.",
              second_reading_differs: "أعطت قراءتان نتيجتين مختلفتين.",
              no_second_reading: "قُرئت مرة واحدة فقط، فلا توجد قراءة أخرى للمقارنة.",
              low_confidence: "النص هنا صعب القراءة.",
              identity_value: "تدل على شخص أو شركة أو حساب.",
              language_not_supported: "لم يُختبر القارئ بهذه اللغة.",
              irregular_table: "تقع في جدول غير منتظم.",
              hidden_text_on_page: "في هذه الصفحة نص لا يظهر.",
              numbers_of_page_unreliable: "اختلفت قراءتا هذه الصفحة كثيراً. لا تثق بأي رقم فيها قبل النظر إلى الورقة.",
              part_of_longer_number: "قد تكون جزءاً فقط من الرقم، أو قد تنقصها علامة الناقص.",
              no_such_date: "لا يوجد هذا التاريخ في التقويم.",
            },
            problems: {
              too_large: "هذا الملف أكبر من {size}. أرسل صفحات أقل أو صورة أصغر.",
              unsupported_kind: "لا يمكن قراءة هذا النوع من الملفات. احفظه بصيغة PDF أو التقط صورة له.",
              malware_found: "رفض فحص البرامج الضارة هذا الملف، لذلك لم يُقرأ. لا تفتحه ولا ترسله إلى أحد.",
              encrypted_or_damaged_pdf: "ملف PDF هذا محمي بكلمة مرور أو تالف. احفظ نسخة بلا كلمة مرور، أو التقط صورة للصفحة.",
              active_content: "يحتوي ملف PDF هذا على برنامج أو ملفات أخرى بداخله، لذلك لا يُفتح. التقط صورة للصفحة.",
              unreadable_word_file: "ملف Word هذا محمي بكلمة مرور أو بداخله برنامج أو هو تالف. احفظه بصيغة PDF ثم أضفه.",
              no_pages: "لا توجد صفحات في هذا الملف. اختر ملفاً آخر.",
              empty_page: "توجد صفحة فارغة في هذا الملف. اختر ملفاً آخر، أو التقط الصورة مرة أخرى.",
              image_too_large: "هذه الصورة كبيرة جداً، أو طويلة وضيقة جداً. اختر صورة أصغر، أو التقط الصورة مرة أخرى.",
              unreadable_image: "لا يمكن فتح هذه الصورة. التقطها مرة أخرى، أو احفظها بصيغة JPEG.",
              too_large_to_open: "يصبح هذا الملف كبيراً جداً عند فتحه. أرسل صفحات أقل في كل مرة.",
              unreadable_document: "تعذرت قراءة المستند. التقط صورة واضحة للصفحة وجرّبها.",
              time_limit_exceeded: "استغرقت القراءة وقتاً طويلاً، لذلك لا توجد نتيجة. حاول مرة أخرى بصفحات أقل.",
              busy: "تُقرأ مستندات كثيرة في هذه اللحظة.",
              scan_unavailable: "فحص البرامج الضارة لا يعمل حالياً، لذلك لم يُقرأ شيء. حاول لاحقاً.",
              daily_limit_reached: "لا يمكن قراءة مزيد من الصفحات اليوم. حاول غداً، أو اكتب سؤالك في المحادثة.",
              sealed_text_unknown: "يجب أن يُقرأ هذا الملف مرة أخرى قبل الإجابة منه. أرسل سؤالك مرة أخرى.",
              reading_unavailable: "لا يمكن قراءة المستندات حالياً. حاول لاحقاً، أو اكتب سؤالك في المحادثة.",
              offline: "انقطع الاتصال قبل وصول النتيجة. تحقق من الاتصال وحاول مرة أخرى.",
              stopped: "أوقفت القراءة، لذلك لا توجد نتيجة.",
              other: "حدث خطأ ولا توجد نتيجة. حاول مرة أخرى بعد بضع دقائق.",
            },
          },
          chipTexts: [
            "كيف أسجل الرقم الضريبي TIN خطوة بخطوة؟",
            "كم تبلغ ضريبة الدخل PAYE على راتب شهري 250,000 جنيه؟",
            "احسب ضريبة الاستقطاع WHT على فاتورة عقد بقيمة 1,000,000 جنيه",
          ],
          chipPrompts: [
            "كيف أسجل الرقم الضريبي TIN خطوة بخطوة؟",
            "كم تبلغ ضريبة الدخل PAYE على راتب شهري 250,000 جنيه؟",
            "احسب ضريبة الاستقطاع WHT على فاتورة عقد بقيمة 1,000,000 جنيه",
          ],
        },
      };

      const LOCALE_DISPLAY_NAMES = {
        en: "English (en)",
        pga: "Juba Arabic (pga)",
        ar: "العربية (ar)",
        din: "Thuɔŋjäŋ Dinka (din)",
        nus: "Thok Naath Nuer (nus)",
        bfa: "Bari (bfa)",
        zne: "Pazande (zne)",
        shk: "Dhøg Cøllø Shilluk (shk)",
      };
      const LOCALE_SHORT_NAMES = {
        en: "English",
        pga: "Juba Arabic",
        ar: "Arabic",
        din: "Thuɔŋjäŋ Dinka",
        nus: "Thok Naath Nuer",
        bfa: "Bari",
        zne: "Pazande",
        shk: "Dhøg Cøllø Shilluk",
      };
      const SELECTABLE_LOCALES = new Set(Object.keys(LOCALE_DISPLAY_NAMES));

      const shell = document.getElementById("ssra-app-shell");
      const mainContentEl = document.getElementById("main-content");
      const landingView = document.getElementById("landing-view");
      const chatView = document.getElementById("chat-view");
      const msgList = document.getElementById("ssra-chat-messages");
      const form = document.getElementById("ssra-chat-form");
      const input = document.getElementById("ssra-chat-input");
      const submitBtn = document.getElementById("ssra-chat-submit");
      const langselBtn = document.getElementById("langsel-btn");
      const langselCodeEl = document.getElementById("langsel-code");
      const langselSrLabelEl = document.getElementById("langsel-sr-label");
      const langAutoBadgeEl = document.getElementById("lang-auto-badge");
      const langMenuOverlay = document.getElementById("lang-menu-overlay");
      const langMenuList = document.getElementById("lang-menu-list");
      const convListEl = document.getElementById("rail-conv-list");
      const activeTitleEl = document.getElementById("active-conv-title");
      const hintEl = document.getElementById("composer-hint");

      function syncKeyboardInset() {
        const vv = window.visualViewport;
        if (!vv) {
          document.documentElement.style.setProperty("--keyboard-inset", "0px");
          return;
        }
        const inset = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
        document.documentElement.style.setProperty("--keyboard-inset", inset + "px");
      }
      if (window.visualViewport) {
        window.visualViewport.addEventListener("resize", syncKeyboardInset);
        window.visualViewport.addEventListener("scroll", syncKeyboardInset);
        syncKeyboardInset();
      }

      // Detect 2G / Save-Data network condition (FE-G4)
      const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
      const autoLowData = Boolean(
        conn && (conn.saveData || conn.effectiveType === "slow-2g" || conn.effectiveType === "2g")
      );

      const STORAGE_KEY = "ssra-chat-store-v2";
      // One theme choice for every page on this origin (packages/ui/theme.js): "system" or a theme name.
      const THEME_STORAGE_KEY = ${JSON.stringify(SSRA_THEME_STORAGE_KEY)};
      const VALID_THEMES = ["light", "dark", "high-contrast"];
      function readStoredTheme(key) {
        try {
          const value = localStorage.getItem(key);
          return VALID_THEMES.includes(value) ? value : null;
        } catch {
          return null;
        }
      }
      function writeSharedTheme() {
        try {
          localStorage.setItem(THEME_STORAGE_KEY, state.themeChosen ? state.theme : "system");
        } catch {}
      }
      function systemTheme() {
        if (window.matchMedia?.("(prefers-contrast: more)")?.matches) return "high-contrast";
        return window.matchMedia?.("(prefers-color-scheme: light)")?.matches ? "light" : "dark";
      }
      const urlExplicitLocale = window.location.pathname && window.location.pathname !== "/";
      let state = {
        locale: shell?.dataset.locale || "en",
        detectedLocale: shell?.dataset.locale || "en",
        localeExplicit: false,
        theme: systemTheme(),
        themeChosen: false,
        lowDataMode: autoLowData,
        autoNarrate: false,
        saveHistory: true,
        settingsTab: "general",
        conversations: [],
        activeId: null,
      };
      try {
        const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
        if (saved && Array.isArray(saved.conversations)) {
          const initialLocale = urlExplicitLocale ? state.locale : (saved.locale || state.locale);
          state = {
            ...state,
            theme: VALID_THEMES.includes(saved.theme) ? saved.theme : state.theme,
            themeChosen: VALID_THEMES.includes(saved.theme),
            locale: initialLocale,
            detectedLocale: initialLocale,
            localeExplicit: Boolean(saved.localeExplicit),
            lowDataMode: saved.lowDataMode ?? state.lowDataMode,
            autoNarrate: Boolean(saved.autoNarrate),
            saveHistory: saved.saveHistory !== false,
          };
        }
      } catch {}
      // Same order as the pre-paint bootstrap: shared choice, this page's saved store, the console's legacy key.
      let sharedThemeChoice = null;
      try {
        sharedThemeChoice = localStorage.getItem(THEME_STORAGE_KEY);
      } catch {}
      const storedTheme =
        sharedThemeChoice === "system"
          ? null
          : readStoredTheme(THEME_STORAGE_KEY) || (state.themeChosen ? null : readStoredTheme("ssra-ops-theme"));
      if (sharedThemeChoice === "system") {
        state.theme = systemTheme();
        state.themeChosen = false;
      } else if (storedTheme) {
        state.theme = storedTheme;
        state.themeChosen = true;
      }

      // FE-G1: Zero-PII Shared-Device Storage Hygiene — never persist non-T0 or TIN-bearing turns to localStorage
      const CURRENCY_BEFORE_RE = /(?:\\b(?:SSP|USD)|[$£€])\\s*(?:\\d{1,3}[\\s,])*$/i;
      const CURRENCY_AFTER_RE = /^(?:[\\s,]\\d{3})*(?:\\.\\d+)?\\s*(?:(?:SSP|USD|pounds?|dollars?)\\b|[$£€]|جنيه|دولار)/i;
      function scrubPiiForStorage(text) {
        const scrubbed = String(text || "")
          .replace(/[\\u0660-\\u0669\\u06f0-\\u06f9]/g, (c) => String(c.charCodeAt(0) & 15))
          .replace(/\\+?211[\\s-]?9\\d(?:[\\s-]?\\d){7}\\b|\\b09[12578](?:[\\s-]?\\d){7}\\b/g, "[REDACTED_PHONE]")
          .replace(/\\b(?:\\d{9,12}|\\d{3}[\\s-]\\d{3}[\\s-]?\\d{4})\\b/g, "[REDACTED_TIN]")
          // Money is grouped in threes too: keep round millions and numbers next to a currency.
          .replace(/\\b\\d{3}[\\s-]\\d{3}[\\s-]?\\d{3}\\b/g, (m, at, whole) =>
            !m.includes("-") &&
            (/\\s000\\s?000$/.test(m) ||
              CURRENCY_BEFORE_RE.test(whole.slice(Math.max(0, at - 24), at)) ||
              CURRENCY_AFTER_RE.test(whole.slice(at + m.length, at + m.length + 24)))
              ? m
              : "[REDACTED_TIN]",
          )
          .replace(/\\b[RP]\\d{7,8}\\b/gi, "[REDACTED_ID]");
        if (!scrubbed.includes("@")) return scrubbed;
        // Bounded (RFC 5321 lengths) so a long run of letters cannot make the match quadratic.
        return scrubbed.replace(/\\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\\.[A-Za-z]{2,63}\\b/g, (m) =>
          m.toLowerCase() === "support@nra.gov.ss" ? m : "[REDACTED_EMAIL]",
        );
      }
      // The attached files of each conversation by its id, and under null those of a chat that has not
      // started (ADR-061). They are in the memory of this page only.
      const filesByChat = new Map();
      const openFiles = () => filesByChat.get(state.activeId) ?? [];
      function dropFiles(chatId) {
        const files = filesByChat.get(chatId);
        if (!files) return;
        filesByChat.delete(chatId);
        for (const att of files.splice(0)) att.read?.stop?.abort();
        clearLastReply();
      }
      function dropFilesOfGoneChats() {
        for (const id of filesByChat.keys()) {
          if (id !== null && !state.conversations.some((c) => c.id === id)) dropFiles(id);
        }
      }
      /** What stays known of a turn about files without the files: only that there were some. */
      function tracesOfFiles({ files, fromFile }) {
        return {
          ...(files?.length ? { file_count: files.length } : {}),
          ...(fromFile?.answer ? { had_file_answer: true } : {}),
        };
      }
      function storableConversation(c) {
        // A question is stored together with its answer. While the answer loads, only this tab has it,
        // so another tab never sends the question back as one of its own turns.
        const isPending = c.turns?.at(-1)?.meta?.kind === "pending";
        const turns = isPending ? c.turns.slice(0, -2) : c.turns || [];
        let at = 0;
        // An account number of a file is in the question whether it is official, and in the reply.
        const storableText = (text) =>
          scrubPiiForStorage((c.accountsFromFiles ?? []).reduce((rest, account) => rest.replaceAll(account, "[REDACTED_ACCOUNT]"), String(text || "")));
        // A title is short, so it may end in the middle of an account number.
        const withoutCutAccount = (title) => {
          const end = /\\d[\\d .-]{4,}$/.exec(title)?.[0];
          const isPart = end && (c.accountsFromFiles ?? []).some((account) => account.startsWith(end));
          return isPart ? title.slice(0, -end.length) + "…" : title;
        };
        return {
          id: c.id,
          title: withoutCutAccount(storableText(c.title)),
          pinned: Boolean(c.pinned),
          isAuthenticated: false,
          updatedAtMs: Number.isFinite(c.updatedAtMs) ? c.updatedAtMs : null,
          turns: turns
            .filter((t) => !t.meta?.tier || t.meta.tier === "T0")
            .map((t, i) => {
              // retry_text is the question as typed; it stays in this tab's memory only.
              const { retry_text: _typed, ...known } = t.meta || {};
              const meta = { ...known, ...tracesOfFiles(t) };
              // Turns saved by an earlier version have no pair. Their place gives the same one in every tab.
              meta.pair ??= "old-" + i;
              meta.at = at = meta.at ?? at;
              // The payment check card repeats the number that the person asked about.
              if (meta.ui_component?.props?.identifier) {
                const { props } = meta.ui_component;
                meta.ui_component = { ...meta.ui_component, props: { ...props, identifier: storableText(props.identifier) } };
              }
              return { role: t.role, content: storableText(t.content), spoken: Boolean(t.spoken), meta };
            }),
        };
      }
      const DELETED_KEPT_MS = 24 * 60 * 60 * 1000;
      const MAX_DELETED_KEPT = 200;
      function parseStoredChats(raw) {
        let saved = null;
        try {
          saved = JSON.parse(raw || "null");
        } catch {}
        if (!saved || !Array.isArray(saved.conversations)) return { saveHistory: null, conversations: [], deleted: [] };
        return {
          saveHistory: saved.saveHistory !== false,
          deleted: Object.entries(saved.deleted || {}).filter(([, at]) => at > Date.now() - DELETED_KEPT_MS),
          conversations: saved.conversations.filter((c) => c?.id && !c.isAuthenticated).map(storableConversation),
        };
      }
      // The store as this tab last read or wrote it.
      let syncedRaw;
      let syncedSaveHistory = state.saveHistory;
      let syncedIds = new Set();
      // When each conversation was deleted. An answer that is still loading in another tab must not
      // bring its conversation back. The id opens the thread on the server, so only 48 of its 128
      // random bits are kept, for a day.
      const deletedAt = new Map();
      const deletionMark = (id) => id.slice(0, "thr_web_".length + 12);
      const isDeleted = (c) => deletedAt.has(deletionMark(c.id));
      function deleteConversations(ids) {
        const asked = state.conversations.filter((c) => ids.includes(c.id) && c.turns.length > 0);
        forgetOnServer(asked.map((c) => c.id));
        for (const id of ids) deletedAt.set(deletionMark(id), Date.now());
        state.conversations = state.conversations.filter((c) => !isDeleted(c));
        dropFilesOfGoneChats();
      }
      // Ids whose copy on the server still has to go. They stay in memory only, because an id opens its
      // thread. The server also forgets an answer that is still being written.
      const toForget = new Set();
      let isForgetting = false;
      let retryTimer = null;
      function tellServerCopy(message) {
        announce(message);
        if (hintEl) hintEl.textContent = message;
      }
      async function forgetOnServer(ids) {
        for (const id of ids) toForget.add(id);
        if (isForgetting) return;
        isForgetting = true;
        try {
          while (toForget.size > 0) {
            const batch = [...toForget].slice(0, ${MAX_FORGOTTEN_THREADS});
            const res = await fetch("/api/conversations/forget", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ thread_ids: batch }),
              keepalive: true,
              signal: AbortSignal.timeout(20_000),
            });
            if (!res.ok) throw new Error("FORGET_FAILED");
            for (const id of batch) toForget.delete(id);
          }
          if (retryTimer !== null) tellServerCopy("The copy on the assistant’s server is now deleted.");
          clearTimeout(retryTimer);
          retryTimer = null;
        } catch {
          if (retryTimer === null) {
            tellServerCopy("The copy on the assistant’s server is not deleted yet. This page tries again while it stays open.");
          }
          clearTimeout(retryTimer);
          retryTimer = setTimeout(() => forgetOnServer([]), 30_000);
        } finally {
          isForgetting = false;
        }
      }
      window.addEventListener("online", () => forgetOnServer([]));
      function rememberStoredChats(raw, { saveHistory, conversations }) {
        syncedRaw = raw;
        syncedSaveHistory = saveHistory ?? syncedSaveHistory;
        syncedIds = new Set(conversations.map((c) => c.id));
      }
      // Later than every version seen so far, also within one millisecond or after the clock was set back.
      const nextVersion = (c) => Math.max(Date.now(), (c.updatedAtMs || 0) + 1);
      const isAnswering = (c) => c.turns.at(-1)?.meta.kind === "pending";
      // A question and its reply share a random "pair" and the version "at" which the reply came. Tabs
      // can answer in one conversation at the same moment, so no copy replaces another: the result has
      // every exchange of both, in the order of the replies, then the one that this tab waits for.
      function mergeTurns(theirs, mine) {
        const inFlight = isAnswering(mine) ? mine.turns.slice(-2) : [];
        const settled = [...theirs.turns, ...mine.turns.slice(0, mine.turns.length - inFlight.length)];
        // A question that was tried again keeps its pair, and only the latest attempt counts. Its reply
        // may be missing here, because replies about a person's own case are not stored.
        const latest = new Map();
        for (const { meta } of settled) latest.set(meta.pair, Math.max(latest.get(meta.pair) ?? 0, meta.at));
        const kept = new Map();
        for (const turn of settled) if (turn.meta.at === latest.get(turn.meta.pair)) kept.set(turn.meta.pair + turn.role, turn);
        return [...kept.values()]
          .filter((turn) => turn.meta.pair !== inFlight[0]?.meta.pair)
          .sort((a, b) => a.meta.at - b.meta.at)
          .concat(inFlight);
      }
      // Bring other tabs' changes in, so that several open tabs never overwrite, erase or bring back
      // each other's conversations. Existing objects are updated in place because an answer in flight or
      // an open dialog still holds them.
      function mergeStoredChats({ saving }) {
        let raw = null;
        try {
          raw = localStorage.getItem(STORAGE_KEY);
        } catch {}
        if (raw === syncedRaw) return;
        const stored = parseStoredChats(raw);
        if (stored.saveHistory !== null && stored.saveHistory !== syncedSaveHistory) {
          state.saveHistory = stored.saveHistory;
        }
        for (const [mark, at] of stored.deleted) deletedAt.set(mark, at);
        const unseen = new Map(stored.conversations.filter((c) => !isDeleted(c)).map((c) => [c.id, c]));
        const kept = state.conversations.filter((mine) => {
          const theirs = unseen.get(mine.id);
          unseen.delete(mine.id);
          if (isDeleted(mine)) return false;
          // A conversation that was in the store and is gone was deleted, or the browser was cleared. It
          // must not come back on a shared device. With saving off, an empty store says nothing.
          if (!theirs) {
            const stays = stored.saveHistory === false || !syncedIds.has(mine.id) || isAnswering(mine);
            // Signing out, on any page, and clearing the browser's data remove the whole store. No page
            // has told the server then.
            if (!stays && raw === null) forgetOnServer([mine.id]);
            return stays;
          }
          mine.turns = mergeTurns(theirs, mine);
          const theirLead = (theirs.updatedAtMs || 0) - (mine.updatedAtMs || 0);
          // A rename or a pin does not move updatedAtMs.
          if (theirLead > 0 || (theirLead === 0 && !saving)) {
            mine.updatedAtMs = theirs.updatedAtMs;
            mine.pinned = theirs.pinned;
            if (scrubPiiForStorage(mine.title) !== theirs.title) mine.title = theirs.title;
          }
          return true;
        });
        state.conversations = [...unseen.values(), ...kept];
        if (!state.conversations.some((c) => c.id === state.activeId)) state.activeId = null;
        dropFilesOfGoneChats();
        rememberStoredChats(raw, stored);
      }
      // Two tabs that save at the same moment can write over each other. The tab whose exchange is
      // missing from a stored conversation then saves again.
      function isStoreMissingAnExchange() {
        const stored = parseStoredChats(syncedRaw);
        const idsOf = (c) => c.turns.map((t) => [c.id, t.meta.pair, t.role, t.meta.at].join());
        const has = new Set(stored.conversations.flatMap(idsOf));
        const known = new Set(stored.conversations.map((c) => c.id));
        return state.conversations
          .filter((c) => known.has(c.id))
          .map(storableConversation)
          .some((c) => idsOf(c).some((id) => !has.has(id)));
      }
      mergeStoredChats({ saving: false });
      function saveState() {
        try {
          mergeStoredChats({ saving: true });
          const saveHistory = state.saveHistory;
          const conversations = saveHistory
            ? state.conversations
                .filter((c) => !c.isAuthenticated)
                .sort((a, b) => (b.updatedAtMs || 0) - (a.updatedAtMs || 0))
                .slice(0, 25)
                .map(storableConversation)
                .filter((c) => c.turns.length > 0)
            : [];
          const raw = JSON.stringify({
            locale: state.locale,
            localeExplicit: Boolean(state.localeExplicit),
            theme: state.themeChosen ? state.theme : null,
            lowDataMode: state.lowDataMode,
            autoNarrate: state.autoNarrate,
            saveHistory,
            conversations,
            deleted: Object.fromEntries([...deletedAt].slice(-MAX_DELETED_KEPT)),
          });
          localStorage.setItem(STORAGE_KEY, raw);
          rememberStoredChats(raw, { saveHistory, conversations });
        } catch {}
        writeSharedTheme();
      }
      function forgetConversations() {
        // Learn every stored id first, so that none of them returns as another tab's new conversation.
        mergeStoredChats({ saving: false });
        deleteConversations(state.conversations.map((c) => c.id));
        dropFiles(null);
        state.activeId = null;
      }
      window.addEventListener("storage", (e) => {
        if (e.key !== null && e.key !== STORAGE_KEY) return;
        const activeChat = () => JSON.stringify(state.conversations.find((c) => c.id === state.activeId) || null);
        const before = activeChat();
        mergeStoredChats({ saving: false });
        if (isStoreMissingAnExchange()) saveState();
        // renderApp scrolls to the latest turn, so run it only when the open conversation changed.
        if (activeChat() === before) renderRail();
        else renderApp();
        if (state.settingsTab === "privacy" && settingsBackdrop?.classList.contains("open")) renderSettingsTabContent("privacy");
      });

      function dispatchSwLogoutPurge() {
        try {
          navigator.serviceWorker?.controller?.postMessage({ type: "SSRA_LOGOUT_PURGE" });
        } catch {}
      }

      const AUTH_SESSION_STORAGE_KEY = "ssra-authenticated-session-v1";
      function readActiveAuthSession() {
        try {
          const raw = localStorage.getItem(AUTH_SESSION_STORAGE_KEY);
          if (!raw) return null;
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed.role === "string" && typeof parsed.email === "string") {
            return parsed;
          }
        } catch {}
        return null;
      }

      const AUTH_BROADCAST_CHANNEL_NAME = "ssra-auth-session-v1";
      let authSyncChannel = null;
      try {
        if (typeof BroadcastChannel === "function") {
          authSyncChannel = new BroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
        }
      } catch {}
      let signOutInFlight = false;
      let hadRenderedAuthSession = false;

      function clearOidcClientStorage() {
        try {
          sessionStorage.removeItem("ssra_pkce_verifier");
          sessionStorage.removeItem("ssra_oidc_state");
          sessionStorage.removeItem("ssra_oidc_nonce");
          sessionStorage.removeItem("ssra_oidc_return_to");
          sessionStorage.removeItem("ssra_oidc_redirect_uri");
        } catch {}
      }

      async function clearActiveAuthSession(triggerBtn) {
        if (signOutInFlight) return false;
        signOutInFlight = true;
        const btn = triggerBtn || document.getElementById("rail-register-btn");
        const prevText = btn ? btn.textContent : "";
        if (btn) {
          btn.disabled = true;
          btn.setAttribute("aria-busy", "true");
          btn.textContent = "Signing out…";
        }
        try {
          const resp = await fetch("/realms/ssra/protocol/openid-connect/logout", {
            method: "POST",
            credentials: "same-origin",
            headers: { "X-SSRA-Logout": "1" },
          });
          if (!resp.ok) {
            throw new Error("SERVER_LOGOUT_FAILED");
          }
        } catch {
          signOutInFlight = false;
          if (btn) {
            btn.disabled = false;
            btn.removeAttribute("aria-busy");
            if (prevText) btn.textContent = prevText;
          }
          const errMsg = "Server sign-out did not complete. Please select Sign out again to retry.";
          announce(errMsg);
          if (hintEl) hintEl.textContent = errMsg;
          return false;
        }
        try {
          localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
        } catch {}
        clearOidcClientStorage();
        try {
          authSyncChannel?.postMessage({ type: "LOGOUT", reason: "self", ts: Date.now() });
        } catch {}
        dispatchSwLogoutPurge();
        clearSignedInWork();
        signOutInFlight = false;
        if (btn) {
          btn.disabled = false;
          btn.removeAttribute("aria-busy");
        }
        syncRailAuthButtons();
        const okMsg = "Signed out cleanly. Close this browser tab if you are on a shared device.";
        announce(okMsg);
        if (hintEl) hintEl.textContent = okMsg;
        return true;
      }

      // ADR-011: the next person on a shared device must not see the last one's chat, draft or files.
      function clearSignedInWork() {
        leaveVoiceMode();
        endVoiceTurn();
        forgetConversations();
        saveState();
        if (input) input.value = "";
        const callDraft = document.getElementById("call-text-input");
        if (callDraft) callDraft.value = "";
        lastHeardVoiceTranscript = "";
        lastSpokenAssistantText = "";
        if (inspectingAttachmentId) closeAllModals();
        callThreadEl?.querySelectorAll(":scope > :not(:first-child)").forEach((row) => row.remove());
        syncComposerRows();
        setVoiceStatus(callReadyText);
        syncVoiceModalButtons();
        renderApp();
      }

      function handleRemoteSessionChange(reason) {
        const wasSignedIn = hadRenderedAuthSession;
        clearOidcClientStorage();
        dispatchSwLogoutPurge();
        syncRailAuthButtons();
        if (reason === "logout" && wasSignedIn) {
          closeAllModals();
          clearSignedInWork();
          const msg = "Your session ended in another browser tab.";
          announce(msg);
          if (hintEl) hintEl.textContent = msg;
        }
      }
      if (authSyncChannel) {
        authSyncChannel.addEventListener("message", (ev) => {
          if (ev?.data?.type === "LOGOUT") {
            try { localStorage.removeItem(AUTH_SESSION_STORAGE_KEY); } catch {}
            handleRemoteSessionChange("logout");
          }
        });
      }
      window.addEventListener("storage", (e) => {
        if (e.key === null || e.key === AUTH_SESSION_STORAGE_KEY) {
          handleRemoteSessionChange(readActiveAuthSession() ? "login" : "logout");
        }
      });

      function syncRailAuthButtons() {
        const signInBtnEl = document.getElementById("rail-signin-btn");
        const registerBtnEl = document.getElementById("rail-register-btn");
        const uiLocale = LOCALE_UI_STRINGS[state.locale] ? state.locale : "en";
        const dict = LOCALE_UI_STRINGS[uiLocale];
        const authSess = readActiveAuthSession();
        hadRenderedAuthSession = Boolean(authSess);
        if (authSess) {
          if (signInBtnEl) {
            signInBtnEl.textContent =
              authSess.role === "ssra_admin"
                ? "Admin Console"
                : authSess.role === "ssra_staff"
                  ? "Staff Queue"
                  : authSess.role === "ssra_auditor"
                    ? "Auditor Console"
                    : authSess.displayName || "My Account";
            signInBtnEl.removeAttribute("aria-haspopup");
          }
          if (registerBtnEl) {
            registerBtnEl.textContent = "Sign out";
            registerBtnEl.removeAttribute("aria-haspopup");
          }
        } else {
          if (signInBtnEl && dict.signInLabel) signInBtnEl.textContent = dict.signInLabel;
          if (registerBtnEl && dict.registerLabel) registerBtnEl.textContent = dict.registerLabel;
        }
      }

      function syncLangAutoBadge() {
        const effectiveLocale = state.localeExplicit ? state.locale : (state.detectedLocale || state.locale);
        const code = String(effectiveLocale || "en").toUpperCase();
        const shortName = LOCALE_SHORT_NAMES[effectiveLocale] || "English";
        if (langselCodeEl) langselCodeEl.textContent = code;
        if (langAutoBadgeEl) {
          langAutoBadgeEl.textContent = "auto";
          langAutoBadgeEl.classList.toggle("is-hidden", Boolean(state.localeExplicit));
        }
        if (langselSrLabelEl) {
          langselSrLabelEl.textContent = state.localeExplicit
            ? "Response language: " + shortName
            : "Response language: Auto-detect (currently " + shortName + ")";
        }
        if (langselBtn) {
          langselBtn.setAttribute(
            "title",
            state.localeExplicit ? "Response language" : "Response language: auto-detected",
          );
        }
        const checkedVal = state.localeExplicit ? state.locale : "auto";
        if (langMenuList) {
          const opts = Array.from(langMenuList.querySelectorAll(".lmv2-opt[data-lang-opt]"));
          const activeIdx = Math.max(
            0,
            opts.findIndex((btn) => btn.getAttribute("data-lang-opt") === checkedVal),
          );
          opts.forEach((btn, idx) => {
            const isChecked = btn.getAttribute("data-lang-opt") === checkedVal;
            btn.setAttribute("aria-checked", String(isChecked));
            btn.tabIndex = idx === activeIdx ? 0 : -1;
          });
        }
      }

      const EXPLICIT_LOCALE_SWITCH_RULES = [
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+juba\\s+arabic\\b|\\bbi\\s+arabi\\s+juba\\b|بالعربي\\s+جوبا|بعربي\\s+جوبا/i, "pga"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+arabic\\b|(?:تحدث|تكلم|اجب|أجب|رد|اشرح)\\s+(?:بالعربي|بالعربية|عربي)/i, "ar"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+english\\b|(?:تحدث|تكلم|اجب|أجب|رد)\\s+بالانجليزي/i, "en"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+(?:dinka|thuɔŋjäŋ|thuongjang)\\b/i, "din"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+(?:nuer|thok\\s+naath|thok\\s+nath)\\b/i, "nus"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+(?:bari|kutuk\\s+na\\s+bari)\\b/i, "bfa"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+(?:pazande|zande)\\b/i, "zne"],
        [/\\b(?:answer|reply|respond|speak|explain|switch|talk)\\b[^.!?]{0,25}\\b(?:in|to)\\s+(?:shilluk|dhøg\\s+cøllø|dhog\\s+collo)\\b/i, "shk"],
      ];

      function detectExplicitLocaleSwitch(text) {
        const clean = String(text || "").trim().slice(0, 512);
        if (!clean) return null;
        for (const [rx, target] of EXPLICIT_LOCALE_SWITCH_RULES) {
          if (rx.test(clean)) return target;
        }
        return null;
      }

      function detectClientLocaleHint(text) {
        const clean = String(text || "").trim().slice(0, 512);
        if (!clean) return state.locale;
        const exp = detectExplicitLocaleSwitch(clean);
        if (exp) return exp;
        if (/[\\u0600-\\u06FF]/.test(clean)) {
          return /(?:^|\\s)(?:شنو|عشان|بتاع|بتاعي|بتاعت|هسي|قروش|بيشتغل|ندفع|نسجل)(?=\\s|$|[؟،.])/.test(clean) ? "pga" : "ar";
        }
        const folded = clean.toLowerCase().replace(/ë/g, "e").replace(/ɛ/g, "e").replace(/ɔ/g, "o").replace(/ŋ/g, "ng").replace(/[öä]/g, "a").replace(/ï/g, "i").replace(/ü/g, "u").replace(/ø/g, "o");
        if (/\\b(?:kif|shunu|gaaid|agdar|asaidu|tasjil|dariba|darayib|jamarik|bitaa|al-yom)\\b/.test(folded)) return "pga";
        if (/\\b(?:thuongjang|ajul|weu|bengic|akuma|tene|caar|nhialic|muk)\\b/.test(folded)) return "din";
        if (/\\b(?:thok|naath|nath|guaath|kuäär|miem|rwac)\\b/.test(folded)) return "nus";
        if (/\\b(?:kutuk|nyepo|konyo|bari|molok|gwoso)\\b/.test(folded)) return "bfa";
        if (/\\b(?:pazande|marimo|kumba|pai|gbia)\\b/.test(folded)) return "zne";
        if (/\\b(?:collo|dhog|jwok|kwer|kyew)\\b/.test(folded)) return "shk";
        return state.locale;
      }

      // Track the last input modality so pointer focus can drop the textarea ring while Tab navigation keeps it.
      document.addEventListener("pointerdown", () => {
        document.documentElement.dataset.inputModality = "pointer";
      }, { capture: true, passive: true });
      document.addEventListener("keydown", (event) => {
        if (event.key === "Tab") document.documentElement.dataset.inputModality = "keyboard";
      }, { capture: true });
      // Escape hides rail tooltips (WCAG 1.4.13 dismissible) until the pointer moves or focus changes.
      const showTips = () => document.documentElement.removeAttribute("data-tips-hidden");
      document.addEventListener("pointermove", showTips, { passive: true });
      document.addEventListener("focusin", showTips);

      // Composer placeholder overlay (one line, ellipsis). It rotates (pass-by), pausing while the composer is hovered, focused or filled and while the tab is hidden; reduced motion keeps the first phrase static (WCAG 2.2.2).
      const placeholderTextEl = document.getElementById("composer-placeholder-text");
      const PLACEHOLDER_ROTATE_MS = 5000;
      const PLACEHOLDER_LEAVE_MS = 260;
      let placeholderPhrases = [];
      let placeholderIdx = 0;
      let placeholderTimer = 0;
      function rotateComposerPlaceholder() {
        if (!placeholderTextEl || placeholderPhrases.length < 2) return;
        if (document.hidden || input?.value || form?.matches(":hover, :focus-within")) return;
        const phrases = placeholderPhrases;
        placeholderTextEl.classList.remove("is-entering");
        placeholderTextEl.classList.add("is-leaving");
        window.setTimeout(() => {
          if (phrases !== placeholderPhrases) return;
          placeholderIdx = (placeholderIdx + 1) % phrases.length;
          placeholderTextEl.textContent = phrases[placeholderIdx];
          placeholderTextEl.classList.remove("is-leaving");
          placeholderTextEl.classList.add("is-entering");
        }, PLACEHOLDER_LEAVE_MS);
      }
      function setComposerPlaceholders(phrases) {
        placeholderPhrases = Array.isArray(phrases) ? phrases.filter(Boolean) : [];
        placeholderIdx = 0;
        if (input && placeholderPhrases[0]) input.placeholder = placeholderPhrases[0];
        if (placeholderTextEl) {
          placeholderTextEl.classList.remove("is-leaving", "is-entering");
          placeholderTextEl.textContent = placeholderPhrases[0] || "";
        }
        const overlay = Boolean(placeholderTextEl) && placeholderPhrases.length > 0;
        const rotate = overlay && placeholderPhrases.length > 1 && !window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
        form?.classList.toggle("has-placeholder-overlay", overlay);
        form?.classList.toggle("has-rotating-placeholder", rotate);
        window.clearInterval(placeholderTimer);
        placeholderTimer = rotate ? window.setInterval(rotateComposerPlaceholder, PLACEHOLDER_ROTATE_MS) : 0;
      }

      /** With a file in the box the hint is about the file. Setting the same hint again would restart its turn. */
      function syncComposerPlaceholder() {
        const phrases = openFiles().some(canBeRead)
          ? [docReadTexts().chat.placeholder]
          : (LOCALE_UI_STRINGS[state.locale] || LOCALE_UI_STRINGS.en).placeholders;
        if (phrases.join() !== placeholderPhrases.join()) setComposerPlaceholders(phrases);
      }

      let isPageOld = false;
      /** Says that there is a newer page, and what would be lost with this one. */
      function showPageNotice() {
        if (!isPageOld) return;
        const dict = LOCALE_UI_STRINGS[state.locale] || LOCALE_UI_STRINGS.en;
        const isLost = Boolean(input?.value.trim()) || (!state.saveHistory && state.conversations.some((conv) => conv.turns.length));
        // Files of the other conversations are in the memory of this page too.
        const hasFiles = Array.from(filesByChat.values()).some((files) => files.length);
        const words = [dict.newVersion, isLost ? dict.newVersionLost : "", hasFiles ? dict.newVersionFiles : ""];
        const place = document.getElementById("update-notice-text");
        const text = words.filter(Boolean).join(" ");
        if (place.textContent !== text) place.textContent = text;
        document.getElementById("update-notice").classList.remove("is-hidden");
      }

      function applyLocaleStrings(loc) {
        state.locale = SELECTABLE_LOCALES.has(loc) ? loc : "en";
        state.detectedLocale = state.locale;
        const uiLocale = LOCALE_UI_STRINGS[state.locale] ? state.locale : "en";
        document.documentElement.lang = uiLocale;
        document.documentElement.dir = uiLocale === "ar" ? "rtl" : "ltr";
        const rndDisclosure = document.getElementById("rnd-disclosure");
        if (rndDisclosure) {
          rndDisclosure.textContent = RND_DISCLOSURES[uiLocale] || RND_DISCLOSURES.en;
        }
        const notice = document.getElementById("locale-notice");
        if (notice) {
          const name = LOCALE_DISPLAY_NAMES[state.locale] || state.locale;
          notice.textContent = uiLocale === state.locale
            ? ""
            : "Interface text in " + name + " hasn’t been reviewed yet, so it is shown in English. SSRA Assist hasn’t been tested in this language; for checked answers, ask in English, Arabic, or Juba Arabic.";
          notice.classList.toggle("is-hidden", uiLocale === state.locale);
        }
        const dict = LOCALE_UI_STRINGS[uiLocale];
        const hEl = document.getElementById("landing-headline");
        const openCallBtn = document.getElementById("open-call-btn");
        const dropEl = document.getElementById("composer-drop-text");
        const latestBtnEl = document.getElementById("scroll-to-latest-btn");
        const newChatLblEl = document.getElementById("new-chat-label");
        const signInBtnEl = document.getElementById("rail-signin-btn");
        const registerBtnEl = document.getElementById("rail-register-btn");
        const settingsBtnEl = document.getElementById("open-settings-btn");
        const exportRepLblEl = document.getElementById("export-conv-report-label");
        const compKeysEl = document.getElementById("composer-keys-text");
        const menuSetLblEl = document.getElementById("header-menu-settings-label");
        const menuClrLblEl = document.getElementById("header-menu-clear-label");
        const menuPorLblEl = document.getElementById("header-menu-portal-label");
        const langTitleEl = document.getElementById("lang-menu-title");
        const langDialogEl = document.getElementById("lang-menu-dialog");
        const langCloseBtnEl = document.getElementById("close-lang-menu-btn");
        const langAutoNatEl = document.getElementById("lang-opt-auto-native");
        const langGrpAvailEl = document.getElementById("lang-group-available");
        const langGrpUnrevEl = document.getElementById("lang-group-unreviewed");
        const langFootEl = document.getElementById("lang-menu-foot");
        if (hEl) hEl.textContent = dict.headline;
        syncComposerPlaceholder();
        if (openCallBtn && dict.callLabel) {
          openCallBtn.setAttribute("aria-label", "Open voice input options");
          openCallBtn.setAttribute("title", dict.callLabel);
        }
        if (dropEl && dict.dropFiles) dropEl.textContent = dict.dropFiles;
        for (const name of ["aria-label", "title"]) latestBtnEl?.setAttribute(name, dict.latestLabel);
        const updateBtnEl = document.getElementById("update-notice-btn");
        if (updateBtnEl) updateBtnEl.textContent = dict.reload;
        showPageNotice();
        if (newChatLblEl && dict.newChatLabel) newChatLblEl.textContent = dict.newChatLabel;
        if (signInBtnEl && dict.signInLabel) signInBtnEl.textContent = dict.signInLabel;
        if (registerBtnEl && dict.registerLabel) registerBtnEl.textContent = dict.registerLabel;
        if (settingsBtnEl && dict.openSettingsLabel) settingsBtnEl.setAttribute("aria-label", dict.openSettingsLabel);
        if (settingsBtnEl && dict.settingsTip) settingsBtnEl.setAttribute("data-tip", dict.settingsTip);
        if (exportRepLblEl && dict.exportReportLabel) exportRepLblEl.textContent = dict.exportReportLabel;
        if (compKeysEl && dict.composerKeys) compKeysEl.textContent = dict.composerKeys;
        if (menuSetLblEl && dict.menuSettingsLabel) menuSetLblEl.textContent = dict.menuSettingsLabel;
        if (menuClrLblEl && dict.menuClearLabel) menuClrLblEl.textContent = dict.menuClearLabel;
        if (menuPorLblEl && dict.menuPortalLabel) menuPorLblEl.textContent = dict.menuPortalLabel;
        if (langTitleEl && dict.langMenuTitle) langTitleEl.textContent = dict.langMenuTitle;
        if (langDialogEl && dict.langMenuTitle) langDialogEl.setAttribute("aria-label", dict.langMenuTitle);
        if (langMenuList && dict.langSelectionLabel) langMenuList.setAttribute("aria-label", dict.langSelectionLabel);
        if (langCloseBtnEl && dict.langCloseLabel) langCloseBtnEl.setAttribute("aria-label", dict.langCloseLabel);
        if (langAutoNatEl && dict.langAutoNative) langAutoNatEl.textContent = dict.langAutoNative;
        if (langGrpAvailEl && dict.langGroupAvailable) langGrpAvailEl.textContent = dict.langGroupAvailable;
        if (langGrpUnrevEl && dict.langGroupUnreviewed) langGrpUnrevEl.textContent = dict.langGroupUnreviewed;
        if (langFootEl && dict.langMenuFoot) langFootEl.textContent = dict.langMenuFoot;
        if (Array.isArray(dict.chipTexts)) {
          document.querySelectorAll("[data-chip-text-idx]").forEach((el) => {
            const idx = Number.parseInt(el.getAttribute("data-chip-text-idx") || "-1", 10);
            if (dict.chipTexts[idx]) el.textContent = dict.chipTexts[idx];
          });
        }
        if (Array.isArray(dict.chipPrompts)) {
          document.querySelectorAll("[data-chip-idx]").forEach((el) => {
            const idx = Number.parseInt(el.getAttribute("data-chip-idx") || "-1", 10);
            if (dict.chipPrompts[idx]) el.setAttribute("data-prompt", dict.chipPrompts[idx]);
          });
        }
        syncLangAutoBadge();
        syncNetworkStatusBadge();
        syncRailAuthButtons();
      }
      let prevNetConnectionState = null;
      const DEFAULT_NEW_CHAT_TITLES = new Set(["New Conversation", "Wanasa Jadida", "محادثة جديدة"]);
      applyLocaleStrings(state.locale);

      function adoptResponseLocale(responseLocale, localeSource, explicitSwitchTarget) {
        const target = explicitSwitchTarget || (SELECTABLE_LOCALES.has(responseLocale) ? responseLocale : null);
        if (!target) return;
        state.detectedLocale = target;
        if (explicitSwitchTarget || localeSource === "explicit_request") {
          state.localeExplicit = true;
          applyLocaleStrings(target);
        } else {
          syncLangAutoBadge();
        }
      }

      const THEME_COLORS = ${JSON.stringify(SSRA_THEME_COLORS)};
      function applyTheme(t) {
        state.theme = t;
        document.documentElement.setAttribute("data-theme", t);
        const iconHtml = t === "dark" ? ICONS.moon : t === "light" ? ICONS.sun : ICONS.contrast;
        const label = t === "dark" ? "Dark" : t === "light" ? "Light" : "High contrast";
        document.querySelectorAll('meta[name="theme-color"]').forEach((meta) => meta.setAttribute("content", THEME_COLORS[t]));
        const menuThemeIcon = document.getElementById("header-menu-theme-icon");
        const menuThemeLabel = document.getElementById("header-menu-theme-label");
        if (menuThemeIcon) setSafeHtml(menuThemeIcon, iconHtml);
        if (menuThemeLabel) menuThemeLabel.textContent = "Theme: " + label;
      }
      applyTheme(state.theme);
      saveState();
      // A theme picked on another page or tab (e.g. the staff console) applies here too.
      window.addEventListener("storage", (e) => {
        if (e.key !== THEME_STORAGE_KEY) return;
        const next = VALID_THEMES.includes(e.newValue) ? e.newValue : null;
        state.themeChosen = Boolean(next);
        applyTheme(next || systemTheme());
      });
      // Until the user picks a theme, follow later system colour or contrast changes.
      ["(prefers-color-scheme: light)", "(prefers-contrast: more)"].forEach((query) => {
        window.matchMedia?.(query)?.addEventListener?.("change", () => {
          if (!state.themeChosen) applyTheme(systemTheme());
        });
      });

      // Offline fallback abstains, says whether the question was sent, and never cites a source.
      function computeOfflineResilienceAnswer(text, opts = {}) {
        const q = String(text || "").toLowerCase();
        const isCalcOrRate =
          q.includes("paye") ||
          q.includes("salary") ||
          q.includes("wht") ||
          q.includes("withholding") ||
          q.includes("customs") ||
          q.includes("duty") ||
          q.includes("tariff") ||
          q.includes("cif");
        const status = opts.sent
          ? "The connection dropped before SSRA Assist replied, so your question may not have been answered."
          : "You’re offline, so your question wasn’t sent.";
        return {
          content:
            status +
            " You can send it again when you’re connected." +
            (isCalcOrRate ? " I can’t calculate or confirm tax figures while offline." : ""),
          meta: {
            tier: "T0",
            kind: "failure",
            outcome_verified: false,
            citations: [],
            retry_text: String(text || "").trim(),
          },
        };
      }

      // Public chat is anonymous (T0), so it renders only the public Generative UI
      // components. Every displayed prop is checked; a missing value is never filled in.
      const PUBLIC_UI_COMPONENTS = new Set(["CitationList", "CalculatorForm", "PaymentInstructionsCard", "HandoffCard"]);
      const SIGN_IN_UI_COMPONENTS = new Set(["BalanceCard", "FilingStatusTimeline", "ConfirmActionSheet"]);
      const OFFICIAL_PORTAL = "https://etax.nra.gov.ss/";
      const SIGN_IN_NOTICE = "Personal tax records and account actions aren’t available in this public chat. Sign in through the official e-Tax portal: " + OFFICIAL_PORTAL;

      function isFilledText(value) {
        return typeof value === "string" && value.trim().length > 0;
      }

      function cardHtml(title, body, tone) {
        return '<div class="gen-ui-card' + (tone ? " is-" + tone : "") + '" role="group" aria-label="' + escapeHtml(title) + '">' +
          '<div class="gen-ui-title">' + escapeHtml(title) + "</div>" + body + "</div>";
      }

      function definitionRows(rows) {
        const filled = rows.filter(([, value]) => isFilledText(value));
        return filled.length
          ? '<dl class="gen-kv">' + filled.map(([label, value]) => "<div><dt>" + escapeHtml(label) + "</dt><dd>" + escapeHtml(value) + "</dd></div>").join("") + "</dl>"
          : "";
      }

      function renderGuidedSteps(steps) {
        if (!Array.isArray(steps) || steps.length === 0) return "";
        const valid = steps.every(
          (s) => s && Number.isInteger(s.step_number) && s.step_number >= 1 && isFilledText(s.title) && isFilledText(s.instruction),
        );
        if (!valid) return "";
        return '<ol class="ssra-guided-steps">' + steps.map((s) =>
          "<li><strong>" + escapeHtml(s.title) + ":</strong> " + escapeHtml(s.instruction) + "</li>"
        ).join("") + "</ol>";
      }

      function renderDutyCard(p, citationCount) {
        // The figures are samples until OQ-002 closes, so a card without that warning is not shown.
        if (p.is_estimate !== true || !isFilledText(p.estimated_duty_ssp) || !isFilledText(p.disclaimer)) return "";
        if (p.estimated_tax_ssp !== undefined || p.withholding_tax_ssp !== undefined || citationCount < 1) return "";
        return cardHtml(
          "Customs duty estimate",
          '<p class="gen-estimate-note">' + escapeHtml(p.disclaimer) + "</p>" +
            definitionRows([
              ["HS code", p.hs_code],
              ["CIF value (USD)", p.cif_value_usd],
              ["Sample exchange rate (SSP per USD)", p.boss_official_fx_rate_ssp_per_usd],
              ["Customs value (SSP)", p.customs_value_ssp],
              ["Sample duty rate (%)", p.duty_rate_percent],
              ["Estimated duty (SSP)", p.estimated_duty_ssp],
            ]),
          "warning",
        );
      }

      function renderCalculatorCard(p, citationCount) {
        if (p.calculator_type === "CUSTOMS_DUTY") return renderDutyCard(p, citationCount);
        const hasPaye = p.estimated_tax_ssp !== undefined;
        const hasWht = p.withholding_tax_ssp !== undefined;
        const type = hasWht ? "WHT" : hasPaye ? "PAYE" : null;
        if (p.is_estimate !== true || !type || (hasPaye && hasWht)) return "";
        if (p.calculator_type !== undefined && p.calculator_type !== type) return "";
        if (!isFilledText(type === "WHT" ? p.withholding_tax_ssp : p.estimated_tax_ssp)) return "";
        if (citationCount < 1) {
          return cardHtml("Estimate unavailable", "<p>An estimate can’t be shown because no approved source came with it.</p>", "warning");
        }
        const rows = type === "WHT"
          ? [["Gross payment (SSP)", p.gross_amount_ssp], ["Rate (%)", p.rate_percent], ["Withholding tax (SSP)", p.withholding_tax_ssp], ["Net payable (SSP)", p.net_payable_ssp]]
          : [["Gross monthly pay (SSP)", p.gross_monthly_ssp], ["Estimated PAYE (SSP)", p.estimated_tax_ssp], ["Net monthly pay (SSP)", p.net_monthly_ssp]];
        return cardHtml(
          type === "WHT" ? "Withholding tax estimate" : "PAYE estimate",
          '<p class="gen-estimate-note">Estimate only. It is not an official assessment.</p>' + definitionRows(rows),
        );
      }

      function renderPaymentCheckCard(p) {
        const official = p.status === "OFFICIAL_VERIFIED";
        if ((!official && p.status !== "UNVERIFIED_OR_SCAM") || !isFilledText(p.identifier) || !isFilledText(p.guidance) || p.official_portal !== OFFICIAL_PORTAL) {
          return "";
        }
        return cardHtml(
          official ? "Official SSRA channel" : "Not a confirmed SSRA channel",
          definitionRows([["Checked", p.identifier]]) + "<p>" + escapeHtml(p.guidance) + "</p><p>Official e-Tax portal: " + OFFICIAL_PORTAL + "</p>",
          official ? "" : "warning",
        );
      }

      const SAYS_HOW_TO_CONTACT = ["Please contact SSRA yourself through ", "تواصل مع الهيئة بنفسك عبر "].map(
        (words) => words + OFFICIAL_PORTAL,
      );
      function renderPublicCard(ui, citationCount, content) {
        if (!ui || typeof ui.name !== "string") return "";
        if (SIGN_IN_UI_COMPONENTS.has(ui.name)) return cardHtml("Secure sign-in needed", "<p>" + escapeHtml(SIGN_IN_NOTICE) + "</p>");
        const p = ui.props && typeof ui.props === "object" ? ui.props : null;
        if (!PUBLIC_UI_COMPONENTS.has(ui.name) || !p) return "";
        if (ui.name === "CitationList") {
          const steps = renderGuidedSteps(p.guided_steps);
          return steps ? cardHtml("Steps", steps) : "";
        }
        if (ui.name === "CalculatorForm") return renderCalculatorCard(p, citationCount);
        if (ui.name === "PaymentInstructionsCard") return renderPaymentCheckCard(p);
        if (!isFilledText(p.reason)) return "";
        // Most such answers end with these words already.
        if (SAYS_HOW_TO_CONTACT.some((words) => content.includes(words))) return "";
        return cardHtml(
          "How to contact SSRA",
          "<p>An SSRA officer has to handle this. This assistant cannot pass your request to an officer yet. Please contact SSRA yourself through " + OFFICIAL_PORTAL + ".</p>",
        );
      }

      function renderCitations(citations) {
        if (!Array.isArray(citations) || citations.length === 0) return "";
        return '<ul class="ssra-citation-badges" aria-label="Approved sources">' + citations.map((c) => {
          const label = [c?.doc_title, c?.section_anchor].filter(isFilledText).join(" · ") || "Source";
          const detail = [
            isFilledText(c?.effective_from) ? "effective from " + c.effective_from : "",
            isFilledText(c?.snapshot_version) ? "version " + c.snapshot_version : "",
          ].filter(Boolean).join(", ");
          const text = ICONS.bookOpen + " " + escapeHtml(label) + (detail ? " (" + escapeHtml(detail) + ")" : "");
          const href = typeof c?.url === "string" && c.url.startsWith("https://") ? c.url : "";
          return '<li class="citation-pill">' + (href ? '<a class="citation-link" href="' + escapeHtml(href) + '" rel="noopener noreferrer">' + text + "</a>" : text) + "</li>";
        }).join("") + "</ul>";
      }

      function renderTrustPills(meta) {
        if (meta.kind === "failure") return '<div class="turn-meta-bar" lang="en"><span class="meta-pill caution">' + ICONS.alertTriangle + " Not answered</span></div>";
        const count = Array.isArray(meta.citations) ? meta.citations.length : 0;
        const pills = [
          count > 0
            ? '<span class="meta-pill verified">' + ICONS.bookOpen + " " + count + (count === 1 ? " approved source" : " approved sources") + "</span>"
            : '<span class="meta-pill caution">No source cited</span>',
        ];
        if (meta.outcome_verified === false) pills.push('<span class="meta-pill caution">Not fully verified</span>');
        if (meta.is_estimate === true) pills.push('<span class="meta-pill">Estimate</span>');
        return '<div class="turn-meta-bar" lang="en">' + pills.join("") + "</div>";
      }

      function safeMarkdownHref(rawHref) {
        const h = String(rawHref || "").trim();
        if (!h) return null;
        const probe = Array.from(h).filter((ch) => ch.charCodeAt(0) > 32).join("");
        return /^(?:https?:\\/\\/|mailto:|tel:|\\/(?!\\/)|#)/i.test(probe) ? h : null;
      }

      function cleanAnswerTextForCopy(rawText) {
        return String(rawText || "")
          .slice(0, 16000)
          .replace(/\\[\\d{1,3}(?:[ \\t]*[,;][ \\t]*\\d{1,3}){0,10}\\](?!\\()/g, "")
          .replace(/(\\s)--(\\s)/g, "$1—$2")
          .replace(/[ \\t]+/g, " ")
          .replace(/ ([.,;:!?])/g, "$1")
          .replace(/\\[([^\\]\\n]{1,120})\\]\\(([^)\\s<]+)\\)/g, (_, label, url) => {
            const safe = safeMarkdownHref(url);
            return safe && /^https?:\\/\\//i.test(safe) && safe !== label ? label + " (" + safe + ")" : label;
          })
          .replace(/\\*\\*([^*]+)\\*\\*/g, "$1")
          .trim();
      }

      function renderInlineAnswerHtml(rawText) {
        let html = escapeHtml(rawText);
        const mdLinks = [];
        html = html.replace(
          /\\[([^\\]\\n]{1,120})\\]\\(([^)\\n]{1,300})\\)/g,
          (_, label, rawHref) => {
            const idx = mdLinks.length;
            const formattedLabel = label.replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>");
            const safe = safeMarkdownHref(rawHref.replace(/&amp;/g, "&"));
            if (safe) {
              const ext = /^https?:\\/\\//i.test(safe);
              mdLinks.push(
                '<a class="md-link" dir="ltr" href="' +
                  escapeHtml(safe) +
                  '"' +
                  (ext ? ' target="_blank" rel="noopener noreferrer"' : "") +
                  ">" +
                  formattedLabel +
                  "</a>",
              );
            } else {
              mdLinks.push('<span class="md-link">' + formattedLabel + "</span>");
            }
            return "\\u0000MDLINK_" + idx + "\\u0000";
          },
        );
        html = html
          .replace(/\\*\\*([^*]+)\\*\\*/g, "<strong>$1</strong>")
          .replace(/(?<![*\\w])\\*([^\\s*][^*]{0,120}?[^\\s*])\\*(?![*\\w])/g, "<em>$1</em>")
          .replace(/\\x60([^\\x60]+)\\x60/g, '<code class="md-inline-code">$1</code>')
          .replace(
            /^(ESTIMATE ONLY(?: \\([^)]+\\))?:|OFFICIAL_VERIFIED:|UNVERIFIED_OR_SCAM:)/,
            "<strong>$1</strong>",
          );
        html = html.replace(
          /(https?:\\/\\/[^\\s<]+|\\b(?:www\\.nra|etax\\.nra|ecustoms\\.nra|cms\\.nra|nra|assist\\.ssra|ssra|business\\.eservices|customs\\.eservices|www\\.trade\\.eservices|trade\\.eservices|eservices|mofp|boss|mojca)\\.gov\\.ss(?:\\/[^\\s<]*)?|\\b(?:support|info)@nra\\.gov\\.ss\\b|(?<!\\w)\\+211[ \\t-]\\d{3}[ \\t-]?\\d{3}[ \\t-]?\\d{3}\\b)/gi,
          (match) => {
            const trailMatch = /(?<![.,;:!?)\\]}،؛؟»])[.,;:!?)\\]}،؛؟»]+$/.exec(match);
            const clean = trailMatch ? match.slice(0, match.length - trailMatch[0].length) : match;
            const trail = trailMatch ? trailMatch[0] : "";
            if (!clean) return match;
            if (clean.includes("@") && !/^https?:/i.test(clean)) {
              return '<a class="md-link" dir="ltr" href="mailto:' + clean + '">' + clean + "</a>" + trail;
            }
            if (clean.startsWith("+211")) {
              const digits = clean.replace(/[\\s-]/g, "");
              return '<a class="md-link" dir="ltr" href="tel:' + digits + '">' + clean + "</a>" + trail;
            }
            const href = /^https?:\\/\\//i.test(clean) ? clean : "https://" + clean;
            return (
              '<a class="md-link" dir="ltr" href="' +
              href +
              '" target="_blank" rel="noopener noreferrer">' +
              clean +
              "</a>" +
              trail
            );
          },
        );
        if (mdLinks.length > 0) {
          html = html.replace(/\\u0000MDLINK_(\\d+)\\u0000/g, (_, idx) => mdLinks[Number(idx)] || "");
        }
        return html;
      }

      function parseInlineNumberedProcedure(rawText) {
        const text = String(rawText || "").slice(0, 16000);
        const parenRe = /(?:^|[\\s:;.,!?؛،])\\((\\d{1,2}|[٠-٩]{1,2})\\)[ \\t]+/g;
        const parenFound = [];
        let pm = parenRe.exec(text);
        while (pm !== null) {
          const openIdx = pm[0].indexOf("(");
          parenFound.push({
            n: Number(toAsciiSpeechDigits(pm[1] || "0")),
            start: pm.index + Math.max(0, openIdx),
            end: pm.index + pm[0].length,
          });
          pm = parenRe.exec(text);
        }
        let found = parenFound;
        let minItems = 2;
        if (found.length < 2) {
          const dotRe = /(?:^|[\\s:;.,!?؛،])(\\d{1,2}|[٠-٩]{1,2})[).][ \\t]+/g;
          const dotFound = [];
          let dm = dotRe.exec(text);
          while (dm !== null) {
            const digitMatch = /\\d{1,2}|[٠-٩]{1,2}/.exec(dm[0]);
            const digitOffset = digitMatch ? digitMatch.index : 0;
            dotFound.push({
              n: Number(toAsciiSpeechDigits(dm[1] || "0")),
              start: dm.index + digitOffset,
              end: dm.index + dm[0].length,
            });
            dm = dotRe.exec(text);
          }
          found = dotFound;
          minItems = 3;
        }
        if (found.length < minItems || found[0].n !== 1) return null;
        for (let i = 1; i < found.length; i += 1) {
          if (found[i].n !== found[i - 1].n + 1) return null;
        }
        const lead = text.slice(0, found[0].start).trim();
        const items = [];
        let trailingPara = null;
        let trailingCallout = null;
        for (let i = 0; i < found.length; i += 1) {
          const stop = i + 1 < found.length ? found[i + 1].start : text.length;
          let item = text.slice(found[i].end, stop).trim();
          if (i + 1 < found.length) {
            item = item
              .replace(/(?:[,;،؛][ \\t]+)?\\band$/i, "")
              .replace(/(?<![;؛])[;؛]+$/, ".")
              .replace(/(?<![,،])[,،]+$/, "")
              .trim();
          } else {
            const calloutMarker = /\\b(Note|Important|Warning|Caution|Tip|Summary):[ \\t]+/i.exec(item);
            if (calloutMarker && calloutMarker.index > 0) {
              const prefix = item.slice(0, calloutMarker.index).trimEnd();
              const suffix = item.slice(calloutMarker.index + calloutMarker[0].length).trim();
              if (/[.!?؟]$/.test(prefix) && suffix) {
                item = prefix;
                trailingCallout = { kind: calloutMarker[1].toLowerCase(), label: calloutMarker[1], text: suffix };
              }
            }
            const dotIdx = item.indexOf(". ");
            if (dotIdx > 3 && dotIdx <= 95 && items.every((prev) => prev.length <= 95)) {
              const firstClause = item.slice(0, dotIdx + 1).trim();
              const restSentence = item.slice(dotIdx + 2).trim();
              if (/^[A-Z\\u0600-\\u06FF]/.test(restSentence) && restSentence.length >= 20) {
                item = firstClause;
                trailingPara = restSentence;
              }
            }
          }
          if (!item) return null;
          items.push(item);
        }
        return { lead, items, trailingPara, trailingCallout };
      }

      function parseSemicolonEnumeration(rawText) {
        const text = String(rawText || "").slice(0, 16000);
        const firstSeg = text.split(/[;؛]/)[0] || "";
        const colonIdx = firstSeg.indexOf(":");
        let lead = "";
        let rest = text.trim();
        if (colonIdx >= 0) {
          lead = text.slice(0, colonIdx + 1).trim();
          rest = text.slice(colonIdx + 1).trim();
        }
        if (!rest || rest.length < 80) return null;
        const parts = rest.split(/[;؛]/).map((p) => p.trim()).filter(Boolean);
        if (parts.length < 3) return null;
        let trailingPara = null;
        const lastIdx = parts.length - 1;
        const lastPart = parts[lastIdx] || "";
        const trailMatch = /\\.[ \\t]+([A-Z\\u0600-\\u06FF][^.!?؟]{2,200}[.!?؟])$/.exec(lastPart);
        if (trailMatch && trailMatch.index > 0) {
          parts[lastIdx] = lastPart.slice(0, trailMatch.index).trim();
          trailingPara = trailMatch[1].trim();
        } else {
          parts[lastIdx] = lastPart.replace(/\\.$/, "").trim();
        }
        if (parts.some((p) => p.length > 220 || !p.length)) return null;
        const items = parts.map((p, idx) => (idx === lastIdx ? p.replace(/^and[ \\t]+/i, "") : p));
        return { lead, items, trailingPara };
      }

      function splitLongParagraphSafe(text) {
        const cleaned = String(text || "").slice(0, 16000).trim();
        if (cleaned.length < 200) return cleaned ? [cleaned] : [];
        const prot = cleaned.replace(
          /\\b(Sec|Secs|Reg|Regs|Art|Arts|No|Nos|Vol|VOL|Ch|Pt|Dr|Mr|Mrs|Ms|R\\.E|P\\.O|I|II|III|IV|V|VI|VII|VIII)\\.[ \\t]+/g,
          "$1<DOT> ",
        );
        const parts = prot
          .split(/(?<=[.!?؟])[ \\t]+/)
          .map((s) => s.replace(/<DOT>/g, ".").trim())
          .filter(Boolean);
        if (parts.length < 2) return [cleaned];
        const chunks = [];
        let buf = "";
        for (let i = 0; i < parts.length; i += 1) {
          const part = parts[i];
          if (!buf) buf = part;
          else if (buf.length + part.length < 190) buf += " " + part;
          else {
            chunks.push(buf);
            buf = part;
          }
        }
        if (buf) chunks.push(buf);
        return chunks.length >= 2 ? chunks : [cleaned];
      }

      function isMdTableSeparator(line) {
        const trimmed = String(line || "").trim();
        if (!trimmed.includes("|") || !trimmed.includes("-")) return false;
        const cells = trimmed.replace(/^\\|/, "").replace(/\\|$/, "").split("|").map((c) => c.trim());
        return cells.length >= 2 && cells.every((c) => /^:?-{3,}:?$/.test(c));
      }

      function isMdTableRow(line) {
        const trimmed = String(line || "").trim();
        return trimmed.includes("|") && !isMdTableSeparator(trimmed);
      }

      function parseMdTableRow(line) {
        return String(line || "")
          .trim()
          .replace(/^\\|/, "")
          .replace(/\\|$/, "")
          .split("|")
          .map((c) => c.trim());
      }

      function cleanInlineMdLine(rawLine) {
        return String(rawLine || "")
          .replace(/\\[\\d{1,3}(?:[ \\t]*[,;][ \\t]*\\d{1,3}){0,10}\\](?!\\()/g, "")
          .replace(/(\\s)--(\\s)/g, "$1—$2")
          .replace(/[ \\t]+/g, " ")
          .replace(/ ([.,;:!?])/g, "$1")
          .trim();
      }

      function renderStructuredAnswerHtml(rawContent) {
        const bounded = String(rawContent || "").slice(0, 16000);
        if (!bounded.trim()) return "";
        const blocksHtml = [];
        const lines = bounded.split("\\n");
        const proseLines = [];
        const lineHeadingRe = /^(#{1,4})[ \\t]+(.+)$/;
        const lineCalloutRe = /^(Note|Important|Warning|Caution|Tip|Summary):[ \\t]+(.+)$/i;
        const lineUlRe = /^(?:[-*+•])[ \\t]+(.+)$/;
        const lineOlRe = /^(?:(?:Step|الخطوة|Khatwa|Dhöl|Dia|Daket|Di|Yoo)[ \\t]+)?(?:\\((\\d{1,2}|[٠-٩]{1,2})\\)|(\\d{1,2}|[٠-٩]{1,2})[.)])[ \\t]+(.+)$/i;

        function flushProseLines() {
          if (proseLines.length === 0) return;
          const para = cleanInlineMdLine(proseLines.join(" "));
          proseLines.length = 0;
          if (!para) return;
          const proc = parseInlineNumberedProcedure(para);
          if (proc) {
            if (proc.lead) {
              blocksHtml.push('<p class="md-p">' + renderInlineAnswerHtml(proc.lead) + "</p>");
            }
            blocksHtml.push(
              '<ol class="md-list md-ol">' +
                proc.items.map((it) => "<li>" + renderInlineAnswerHtml(it) + "</li>").join("") +
                "</ol>",
            );
            if (proc.trailingPara) {
              blocksHtml.push('<p class="md-p">' + renderInlineAnswerHtml(proc.trailingPara) + "</p>");
            }
            if (proc.trailingCallout) {
              blocksHtml.push(
                '<aside class="md-callout md-callout-' +
                  escapeHtml(proc.trailingCallout.kind) +
                  '"><strong>' +
                  escapeHtml(proc.trailingCallout.label) +
                  ':</strong> <span>' +
                  renderInlineAnswerHtml(proc.trailingCallout.text) +
                  "</span></aside>",
              );
            }
            return;
          }
          const enumBlock = parseSemicolonEnumeration(para);
          if (enumBlock) {
            if (enumBlock.lead) {
              blocksHtml.push('<p class="md-p">' + renderInlineAnswerHtml(enumBlock.lead) + "</p>");
            }
            blocksHtml.push(
              '<ul class="md-list">' +
                enumBlock.items.map((it) => "<li>" + renderInlineAnswerHtml(it) + "</li>").join("") +
                "</ul>",
            );
            if (enumBlock.trailingPara) {
              blocksHtml.push('<p class="md-p">' + renderInlineAnswerHtml(enumBlock.trailingPara) + "</p>");
            }
            return;
          }
          const subParas = splitLongParagraphSafe(para);
          for (let sIdx = 0; sIdx < subParas.length; sIdx += 1) {
            blocksHtml.push('<p class="md-p">' + renderInlineAnswerHtml(subParas[sIdx]) + "</p>");
          }
        }

        let lIdx = 0;
        while (lIdx < lines.length) {
          const rawLine = lines[lIdx] || "";
          const trimmedRaw = rawLine.trim();
          if (!trimmedRaw) {
            flushProseLines();
            lIdx += 1;
            continue;
          }
          if (trimmedRaw.startsWith("\\x60\\x60\\x60")) {
            flushProseLines();
            const codeLines = [];
            lIdx += 1;
            while (lIdx < lines.length && !(lines[lIdx] || "").trim().startsWith("\\x60\\x60\\x60")) {
              codeLines.push(lines[lIdx] || "");
              lIdx += 1;
            }
            if (lIdx < lines.length) lIdx += 1;
            blocksHtml.push('<pre class="md-code-block"><code>' + escapeHtml(codeLines.join("\\n")) + "</code></pre>");
            continue;
          }
          const line = cleanInlineMdLine(rawLine);
          if (!line) {
            flushProseLines();
            lIdx += 1;
            continue;
          }
          if (/^-{3,}$/.test(line)) {
            flushProseLines();
            blocksHtml.push('<hr class="md-hr" />');
            lIdx += 1;
            continue;
          }
          if (isMdTableRow(line) && lIdx + 1 < lines.length && isMdTableSeparator(lines[lIdx + 1])) {
            flushProseLines();
            const headRow = parseMdTableRow(line);
            const bodyRows = [];
            lIdx += 2;
            while (lIdx < lines.length && isMdTableRow(cleanInlineMdLine(lines[lIdx]))) {
              bodyRows.push(parseMdTableRow(cleanInlineMdLine(lines[lIdx])));
              lIdx += 1;
            }
            const theadHtml =
              "<thead><tr>" +
              headRow.map((cell) => '<th scope="col">' + renderInlineAnswerHtml(cell) + "</th>").join("") +
              "</tr></thead>";
            const tbodyHtml =
              "<tbody>" +
              bodyRows
                .map(
                  (row) =>
                    "<tr>" +
                    headRow.map((_, cIdx) => "<td>" + renderInlineAnswerHtml(row[cIdx] || "") + "</td>").join("") +
                    "</tr>",
                )
                .join("") +
              "</tbody>";
            blocksHtml.push('<div class="md-table-wrap"><table class="md-table">' + theadHtml + tbodyHtml + "</table></div>");
            continue;
          }
          const hMatch = lineHeadingRe.exec(line);
          if (hMatch) {
            flushProseLines();
            const hTag = hMatch[1].length >= 4 ? "h4" : "h3";
            blocksHtml.push(
              "<" + hTag + ' class="md-' + hTag + '">' + renderInlineAnswerHtml(hMatch[2].trim()) + "</" + hTag + ">",
            );
            lIdx += 1;
            continue;
          }
          const cMatch = lineCalloutRe.exec(line);
          if (cMatch) {
            flushProseLines();
            const cKind = cMatch[1].toLowerCase();
            blocksHtml.push(
              '<aside class="md-callout md-callout-' +
                escapeHtml(cKind) +
                '"><strong>' +
                escapeHtml(cMatch[1]) +
                ':</strong> <span>' +
                renderInlineAnswerHtml(cMatch[2].trim()) +
                "</span></aside>",
            );
            lIdx += 1;
            continue;
          }
          if (line.startsWith(">")) {
            flushProseLines();
            const qParts = [];
            while (lIdx < lines.length) {
              const qLine = cleanInlineMdLine(lines[lIdx] || "");
              if (!qLine.startsWith(">")) break;
              const qBody = qLine.replace(/^>[ \\t]*/, "").trim();
              if (qBody) qParts.push(qBody);
              lIdx += 1;
            }
            if (qParts.length > 0) {
              blocksHtml.push('<blockquote class="md-blockquote">' + renderInlineAnswerHtml(qParts.join(" ")) + "</blockquote>");
            }
            continue;
          }
          const ulMatch = lineUlRe.exec(line);
          if (ulMatch) {
            flushProseLines();
            const ulItems = [];
            while (lIdx < lines.length) {
              const cur = cleanInlineMdLine(lines[lIdx] || "");
              const m = lineUlRe.exec(cur);
              if (m) {
                ulItems.push(m[1].trim());
                lIdx += 1;
              } else if (!cur) {
                let nxt = lIdx + 1;
                while (nxt < lines.length && !cleanInlineMdLine(lines[nxt] || "")) nxt += 1;
                if (nxt < lines.length && lineUlRe.test(cleanInlineMdLine(lines[nxt] || ""))) {
                  lIdx = nxt;
                } else {
                  break;
                }
              } else {
                break;
              }
            }
            blocksHtml.push(
              '<ul class="md-list">' +
                ulItems.map((it) => "<li>" + renderInlineAnswerHtml(it) + "</li>").join("") +
                "</ul>",
            );
            continue;
          }
          const olMatch = lineOlRe.exec(line);
          if (olMatch) {
            flushProseLines();
            const rawOlItems = [];
            while (lIdx < lines.length) {
              const cur = cleanInlineMdLine(lines[lIdx] || "");
              const m = lineOlRe.exec(cur);
              if (m) {
                rawOlItems.push(
                  m[3]
                    .replace(/(?:[,;،؛][ \\t]+)?\\band$/i, "")
                    .replace(/(?<![;؛])[;؛]+$/, ".")
                    .trim(),
                );
                lIdx += 1;
              } else if (!cur) {
                let nxt = lIdx + 1;
                while (nxt < lines.length && !cleanInlineMdLine(lines[nxt] || "")) nxt += 1;
                if (nxt < lines.length && lineOlRe.test(cleanInlineMdLine(lines[nxt] || ""))) {
                  lIdx = nxt;
                } else {
                  break;
                }
              } else {
                break;
              }
            }
            const olItems = [];
            for (let oIdx = 0; oIdx < rawOlItems.length; oIdx += 1) {
              const subProc = parseInlineNumberedProcedure(rawOlItems[oIdx]);
              if (subProc && subProc.items.length > 0) {
                for (let sIdx = 0; sIdx < subProc.items.length; sIdx += 1) {
                  olItems.push(subProc.items[sIdx]);
                }
              } else {
                olItems.push(rawOlItems[oIdx]);
              }
            }
            blocksHtml.push(
              '<ol class="md-list md-ol">' +
                olItems.map((it) => "<li>" + renderInlineAnswerHtml(it) + "</li>").join("") +
                "</ol>",
            );
            continue;
          }
          proseLines.push(line);
          lIdx += 1;
        }
        flushProseLines();
        return blocksHtml.join("");
      }

      // Failure and system messages exist only in English, whatever the page language (OQ-008). Only
      // the message about too many questions has translations, and it names its language.
      const ENGLISH_ATTRS = ' lang="en" dir="ltr"';
      const TRANSLATED_ATTRS = new Map([["pga", ' lang="pga" dir="ltr"'], ["ar", ' lang="ar" dir="rtl"']]);
      const interfaceLang = () => (LOCALE_UI_STRINGS[state.locale] ? state.locale : "en");
      const interfaceAttrs = () => TRANSLATED_ATTRS.get(interfaceLang()) || ENGLISH_ATTRS;

      /** The files that went with a question, by name. After a reload only their number is known. */
      function questionFileLines({ files, meta }) {
        if (files?.length) return files;
        const count = Number(meta?.file_count) || 0;
        const t = docReadTexts().chat;
        return count ? [count === 1 ? t.oneFile : t.manyFiles.replace("{count}", count)] : [];
      }
      function renderQuestionFiles(turn) {
        const lines = questionFileLines(turn);
        if (!lines.length) return "";
        return '<ul class="msg-files" role="list" aria-label="' + escapeHtml(docReadTexts().chat.files) + '"' + interfaceAttrs() + ">" +
          lines.map((line) => '<li><span aria-hidden="true">' + ICONS.file + "</span><bdi>" + escapeHtml(line) + "</bdi></li>").join("") + "</ul>";
      }

      /** An answer from files has only its place here. fillFileAnswers puts it in. */
      function renderFilePart(turn) {
        if (turn.fromFile) return '<div data-file-answer="' + escapeHtml(turn.meta.at) + '"></div>';
        if (!turn.meta?.had_file_answer) return "";
        return '<div class="file-answer"' + interfaceAttrs() + "><p>" + escapeHtml(docReadTexts().chat.notKept) + "</p></div>";
      }

      function renderTurnHtml(turn, index) {
        if (turn.role === "user") {
          const spokenDict = LOCALE_UI_STRINGS[state.locale] || LOCALE_UI_STRINGS.en;
          const spokenHtml = turn.spoken
            ? '<p class="msg-spoken-tag" aria-hidden="true">' + ICONS.mic + " <span>" + escapeHtml(spokenDict.spokenTag || "Spoken") + "</span></p>"
            : "";
          return '<article class="message-row message-row-user" aria-label="Your question">' + spokenHtml + renderQuestionFiles(turn) + '<div class="bubble user">' + escapeHtml(turn.content) + "</div></article>";
        }
        const meta = turn.meta || {};
        if (meta.kind === "pending") {
          const grid = '<span class="lds-grid" aria-hidden="true">' + '<span class="lds-cell"></span>'.repeat(9) + "</span>";
          return '<article class="message-row message-row-assistant" aria-label="SSRA Assist is replying" aria-busy="true"><div class="avatar assistant" aria-hidden="true">' + ICONS.ssraCrest + '</div><div class="bubble assistant"' + (TRANSLATED_ATTRS.get(meta.lang) || ENGLISH_ATTRS) + ">" + renderFilePart(turn) + '<div class="lds">' + grid + '<div class="turn-content-text">' + escapeHtml(turn.content) + "</div></div></div></article>";
        }
        const citationCount = Array.isArray(meta.citations) ? meta.citations.length : 0;
        const isFromFile = Boolean(turn.fromFile?.answer || meta.had_file_answer);
        const isOnlyFromFile = isFromFile && !turn.content;
        // The words of a file are not written into HTML, so fillFileAnswers sets what these buttons take.
        const cleanCopy = turn.fromFile ? "" : screenTextOf(turn, cleanAnswerTextForCopy(turn.content));
        const actions = isOnlyFromFile && !turn.fromFile ? "" : meta.kind === "failure"
          ? (isFilledText(meta.retry_text) ? '<button type="button" class="turn-act-btn" data-retry-turn="' + index + '">' + ICONS.refresh + " Try again</button>" : "")
          : '<button type="button" class="turn-act-btn" data-speak="' + escapeHtml(cleanCopy) + '">' + ICONS.speaker + " Listen</button>" +
            '<button type="button" class="turn-act-btn" data-copy="' + escapeHtml(cleanCopy) + '">' + ICONS.copy + " Copy</button>" +
            (isFilledText(meta.thread_id)
              ? '<button type="button" class="turn-act-btn" data-csat="5" data-thread-id="' + escapeHtml(meta.thread_id) + '">' + ICONS.thumbUp + " Helpful</button>" +
                '<button type="button" class="turn-act-btn" data-csat="1" data-thread-id="' + escapeHtml(meta.thread_id) + '">' + ICONS.thumbDown + " Not helpful</button>"
              : "");

        return '<article class="message-row message-row-assistant" aria-label="SSRA Assist response">' +
          '<div class="avatar assistant" aria-hidden="true">' + ICONS.ssraCrest + "</div>" +
          '<div class="bubble assistant"' + (meta.kind === "failure" ? TRANSLATED_ATTRS.get(meta.lang) || ENGLISH_ATTRS : "") + ">" +
            renderFilePart(turn) +
            (isFromFile && turn.content ? '<h2 class="from-ssra"' + interfaceAttrs() + ">" + escapeHtml(docReadTexts().chat.fromSsra) + "</h2>" : "") +
            (isOnlyFromFile ? "" : renderTrustPills(meta) + '<div class="turn-content-text">' + renderStructuredAnswerHtml(turn.content) + "</div>") +
            (meta.kind === "failure" ? "" : renderPublicCard(meta.ui_component, citationCount, turn.content)) +
            (meta.needs_sign_in || meta.pending_confirmation ? cardHtml("Secure sign-in needed", "<p>" + escapeHtml(SIGN_IN_NOTICE) + "</p>") : "") +
            renderCitations(meta.citations) +
            (turn.fromFile ? "<div data-next-questions></div>" : "") +
            (actions ? '<div class="turn-actions" lang="en">' + actions + "</div>" : "") +
          "</div>" +
        "</article>";
      }

      // The rows of an answer from files that the screen shows one under the other.
      const fileAnswerLines = (fromFile) =>
        Array.from(fileAnswer(fromFile).querySelectorAll("h2, h3, p, li > span, li > strong"), (el) => el.textContent);

      /** What the screen shows of a turn, for Copy, Listen and the report. */
      function screenTextOf(turn, content = turn.content) {
        if (turn.role === "user") return [...questionFileLines(turn), content].join("\\n");
        const t = docReadTexts().chat;
        const isFromFile = Boolean(turn.fromFile?.answer || turn.meta?.had_file_answer);
        return [
          ...(turn.fromFile ? fileAnswerLines(turn.fromFile) : isFromFile ? [t.notKept] : []),
          ...(content && isFromFile ? ["", t.fromSsra] : []),
          ...(content ? [content] : []),
        ].join("\\n");
      }

      /** Puts the answers from files in their places. Their words are a stranger's, so they never pass through HTML. */
      function fillFileAnswers() {
        const turns = state.conversations.find((c) => c.id === state.activeId)?.turns ?? [];
        msgList.querySelectorAll("[data-file-answer]:empty").forEach((place) => {
          const turn = turns.find((t) => t.fromFile && String(t.meta.at) === place.dataset.fileAnswer);
          if (!turn) return;
          place.append(fileAnswer(turn.fromFile));
          const bubble = place.parentElement;
          bubble.querySelector("[data-next-questions]")?.replaceWith(...nextQuestions(turn.fromFile));
          const shown = screenTextOf(turn, cleanAnswerTextForCopy(turn.content));
          const speakBtn = bubble.querySelector("[data-speak]");
          speakBtn?.setAttribute("data-speak", shown);
          if (turn.fromFile.answer) {
            const { isInChat } = docReadTexts().chat;
            speakBtn?.setAttribute("data-speak-without-file", [isInChat, cleanAnswerTextForCopy(turn.content)].filter(Boolean).join(" "));
          }
          bubble.querySelector("[data-copy]")?.setAttribute("data-copy", shown);
        });
        offerFileQuestions();
      }

      function renderConvRow(c) {
        const active = c.id === state.activeId ? " active" : "";
        return '<li class="rail-row' + active + '">' +
          '<button type="button" class="rail-item" data-conv-id="' + escapeHtml(c.id) + '" aria-label="Open conversation: ' + escapeHtml(c.title) + '"' + (active ? ' aria-current="true"' : "") + '>' +
            '<span class="rail-item-dot" aria-hidden="true"></span>' +
            '<span class="rail-item-title">' + (c.pinned ? ICONS.pin + " " : "") + escapeHtml(c.title) + "</span>" +
          "</button>" +
          '<div class="rail-row-actions">' +
            '<button type="button" class="rail-act-mini" data-pin-conv="' + escapeHtml(c.id) + '" aria-label="' + (c.pinned ? "Unpin" : "Pin") + ' conversation: ' + escapeHtml(c.title) + '" title="' + (c.pinned ? "Unpin" : "Pin") + ' conversation">' + ICONS.pin + "</button>" +
            '<button type="button" class="rail-act-mini" data-rename-conv="' + escapeHtml(c.id) + '" aria-label="Rename conversation: ' + escapeHtml(c.title) + '" title="Rename conversation">' + ICONS.edit + "</button>" +
            '<button type="button" class="rail-act-mini" data-del-conv="' + escapeHtml(c.id) + '" aria-label="Delete conversation: ' + escapeHtml(c.title) + '" title="Delete conversation">' + ICONS.trash + "</button>" +
          "</div>" +
        "</li>";
      }

      function focusRailAction(attribute, conversationId) {
        const buttons = Array.from(convListEl?.querySelectorAll("[" + attribute + "]") || []);
        buttons.find((button) => button.getAttribute(attribute) === conversationId)?.focus();
      }

      function localDayOrdinal(timestamp) {
        const value = Number(timestamp);
        if (!Number.isFinite(value) || value <= 0) return null;
        const parts = new Intl.DateTimeFormat("en-CA", {
          timeZone: "Africa/Juba",
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
        }).formatToParts(new Date(value));
        const part = (type) => parts.find((item) => item.type === type)?.value;
        const year = Number(part("year"));
        const month = Number(part("month"));
        const day = Number(part("day"));
        return Number.isInteger(year) && Number.isInteger(month) && Number.isInteger(day)
          ? Math.floor(Date.UTC(year, month - 1, day) / 86_400_000)
          : null;
      }

      function groupConversationRows(conversations) {
        const today = localDayOrdinal(Date.now());
        const groups = new Map([
          ["Pinned", []],
          ["Today", []],
          ["Yesterday", []],
          ["Previous 7 days", []],
          ["Older", []],
          ["Date unavailable", []],
        ]);
        const sorted = [...conversations].sort((a, b) => {
          const aTime = Number.isFinite(a.updatedAtMs) ? a.updatedAtMs : Number.NEGATIVE_INFINITY;
          const bTime = Number.isFinite(b.updatedAtMs) ? b.updatedAtMs : Number.NEGATIVE_INFINITY;
          return bTime - aTime || String(a.id).localeCompare(String(b.id));
        });
        for (const conversation of sorted) {
          const day = localDayOrdinal(conversation.updatedAtMs);
          const age = day === null || today === null ? null : today - day;
          const label = conversation.pinned
            ? "Pinned"
            : age === null || age < 0
              ? "Date unavailable"
              : age === 0
                ? "Today"
                : age === 1
                  ? "Yesterday"
                  : age <= 7
                    ? "Previous 7 days"
                    : "Older";
          groups.get(label)?.push(conversation);
        }
        return [...groups.entries()].filter(([, rows]) => rows.length > 0);
      }

      // Rebuild only the turns that changed, and open long conversations progressively: rewriting
      // a long transcript on every update made 80-turn interactions exceed 200 ms (AUD-029).
      const FIRST_PAINT_TURNS = 30;
      const PREPEND_CHUNK_TURNS = 20;
      let renderedTranscript = { convId: null, turnHtml: [], offset: 0 };
      let prependTimer = 0;

      function appendTurnHtml(htmlList, prepend) {
        const holder = document.createElement("div");
        setSafeHtml(holder, htmlList.join(""));
        if (prepend) msgList.prepend(...holder.children);
        else msgList.append(...holder.children);
        fillFileAnswers();
      }

      function prependEarlierTurns(convId) {
        const rt = renderedTranscript;
        if (rt.convId !== convId || rt.offset === 0) return;
        const start = Math.max(0, rt.offset - PREPEND_CHUNK_TURNS);
        const scroller = msgList.scrollHeight > msgList.clientHeight + 1 ? msgList : document.querySelector(".app-main-col");
        const anchor = msgList.lastElementChild;
        const anchorTop = anchor ? anchor.getBoundingClientRect().top : 0;
        appendTurnHtml(rt.turnHtml.slice(start, rt.offset), true);
        // Keep the latest turn where it was; a no-op where the browser's scroll anchoring already did.
        if (scroller && anchor) scroller.scrollTop += anchor.getBoundingClientRect().top - anchorTop;
        renderedTranscript = { ...rt, offset: start };
        if (start > 0) prependTimer = window.setTimeout(() => prependEarlierTurns(convId), 0);
      }

      function renderTranscript(conv) {
        const turnHtml = conv.turns.map(renderTurnHtml);
        const prev = renderedTranscript;
        const domMatches = prev.convId === conv.id && msgList.children.length === prev.turnHtml.length - prev.offset;
        const unchangedBeforeOffset = domMatches && prev.turnHtml.slice(0, prev.offset).every((h, i) => h === turnHtml[i]);
        if (unchangedBeforeOffset) {
          let first = prev.offset;
          while (first < turnHtml.length && turnHtml[first] === prev.turnHtml[first]) first += 1;
          while (msgList.children.length > first - prev.offset) msgList.lastElementChild.remove();
          if (first < turnHtml.length) appendTurnHtml(turnHtml.slice(first), false);
          renderedTranscript = { convId: conv.id, turnHtml, offset: prev.offset };
          return;
        }
        window.clearTimeout(prependTimer);
        const offset = Math.max(0, turnHtml.length - FIRST_PAINT_TURNS);
        setSafeHtml(msgList, turnHtml.slice(offset).join(""));
        fillFileAnswers();
        renderedTranscript = { convId: conv.id, turnHtml, offset };
        if (offset > 0) prependTimer = window.setTimeout(() => prependEarlierTurns(conv.id), 0);
      }

      // Gemini-style separation: the list fades under the fixed brand row and footer only when content is scrolled beneath them.
      function syncRailScrollFade() {
        if (!convListEl) return;
        const { scrollTop, scrollHeight, clientHeight } = convListEl;
        convListEl.toggleAttribute("data-fade-top", scrollTop > 1);
        convListEl.toggleAttribute("data-fade-bottom", scrollTop + clientHeight < scrollHeight - 1);
      }
      convListEl?.addEventListener("scroll", syncRailScrollFade, { passive: true });
      window.addEventListener("resize", syncRailScrollFade, { passive: true });

      const newChatBtnEl = document.getElementById("new-chat-btn");
      const DEFAULT_CHAT_HEADING = "SSRA Assist Conversation";
      let renderedRailHtml = null;
      function renderRail() {
        // Saving on this device is the quiet default (explained in Settings, Privacy tab); only the off state is called out.
        const deviceNote = document.getElementById("rail-device-note");
        if (deviceNote) {
          deviceNote.textContent = state.saveHistory ? "" : "Conversations are not saved on this device.";
          deviceNote.classList.toggle("is-hidden", state.saveHistory);
        }
        if (convListEl) {
          const railHtml = groupConversationRows(state.conversations).map(([label, rows]) =>
            '<h2 class="rail-section-label">' + escapeHtml(label) + '</h2><ul class="rail-group">' + rows.map(renderConvRow).join("") + "</ul>"
          ).join("");
          if (railHtml !== renderedRailHtml) {
            setSafeHtml(convListEl, railHtml);
            renderedRailHtml = railHtml;
          }
          syncRailScrollFade();
        }
      }
      function renderApp() {
        const activeConv = state.conversations.find((c) => c.id === state.activeId) || null;
        const chatHeadingEl = document.getElementById("chat-view-heading");
        renderRail();
        const menuClearBtn = document.getElementById("header-menu-clear-btn");
        if (menuClearBtn) menuClearBtn.disabled = !activeConv || activeConv.turns.length === 0;
        if (!activeConv || activeConv.turns.length === 0) {
          landingView?.classList.remove("is-hidden");
          chatView?.classList.add("is-hidden");
          if (mainContentEl) mainContentEl.dataset.view = "landing";
          newChatBtnEl?.classList.add("is-current");
          document.getElementById("scroll-to-latest-btn")?.classList.add("is-hidden");
          if (activeTitleEl) {
            activeTitleEl.textContent = "";
            activeTitleEl.removeAttribute("title");
            activeTitleEl.classList.add("is-hidden");
          }
          window.clearTimeout(prependTimer);
          renderedTranscript = { convId: null, turnHtml: [], offset: 0 };
          // Hidden is not gone: a deleted or signed-out chat must leave the page too.
          msgList?.replaceChildren();
          if (chatHeadingEl) chatHeadingEl.textContent = DEFAULT_CHAT_HEADING;
        } else {
          landingView?.classList.add("is-hidden");
          chatView?.classList.remove("is-hidden");
          if (mainContentEl) mainContentEl.dataset.view = "chat";
          newChatBtnEl?.classList.remove("is-current");
          document.getElementById("scroll-to-latest-btn")?.classList.add("is-hidden");
          if (activeTitleEl) {
            const trimmedTitle = String(activeConv.title || "").trim();
            const hasCustomTitle = Boolean(trimmedTitle && !DEFAULT_NEW_CHAT_TITLES.has(trimmedTitle));
            activeTitleEl.textContent = hasCustomTitle ? trimmedTitle : "";
            if (chatHeadingEl) chatHeadingEl.textContent = hasCustomTitle ? trimmedTitle : DEFAULT_CHAT_HEADING;
            if (hasCustomTitle) {
              activeTitleEl.setAttribute("title", trimmedTitle);
            } else {
              activeTitleEl.removeAttribute("title");
            }
            activeTitleEl.classList.toggle("is-hidden", !hasCustomTitle);
          } else if (chatHeadingEl) {
            chatHeadingEl.textContent = DEFAULT_CHAT_HEADING;
          }
          if (msgList) {
            renderTranscript(activeConv);
            const lastTurn = msgList.lastElementChild;
            const visibleHeight = Math.min(msgList.clientHeight, window.innerHeight);
            lastTurn?.scrollIntoView({ block: lastTurn.offsetHeight > visibleHeight ? "start" : "end" });
          }
        }
        renderComposerAttachments();
      }

      let activeTurnAbortController = null;
      const TURN_TIMEOUT_MS = 30000;

      const SPEECH_LANGS = { en: "en", ar: "ar" };
      const POST_TTS_ECHO_COOLDOWN_MS = 450;
      const MAX_VOICE_EMPTY_RETRIES = 3;
      const VOICE_BACKCHANNELS = new Set(["mm", "mmm", "mm hm", "mmhm", "uh huh", "okay", "ok", "i see", "right", "got it", "نعم", "تمام", "ايوه", "أيوة"]);
      let activeSpeechRec = null;
      const SERVER_VOICE_STATUS_TTL_MS = 30_000;
      let serverVoiceSttAvailable = false;
      let serverVoiceSttCheckedAtMs = 0;
      let serverVoiceStatusPromise = null;
      let activeUtterance = null;
      let voiceContinuousActive = false;
      let voiceTurnEpoch = 0;
      let voiceConsecutiveEmptyRetries = 0;
      let lastSpokenAssistantText = "";
      // What to say instead when no voice of this device is there. Only set if a file was read aloud.
      let lastSpokenWithoutFile;
      let lastTtsEndedAtMs = 0;
      let ttsKeepAliveTimer = null;
      let postTtsResumeTimer = null;
      let assistantCurrentlySpeaking = false;
      let callSpeechRateSlow = false;
      let voiceSilenceTimeoutMs = 1200;
      let lastHeardVoiceTranscript = "";
      const VOICE_SPEAKERS_BY_LOCALE = {
        en: [
          { id: "ssra_eng_0001", name: "Abuk", dialect: "Juba Standard (en-SS)", tone: "Warm & Clear", pitch: 1.02, rate: 1.0, bcp47: "en" },
          { id: "ssra_eng_0002", name: "Lado", dialect: "East African Regional", tone: "Structured & Crisp", pitch: 0.95, rate: 0.98, bcp47: "en-KE" },
          { id: "ssra_eng_0003", name: "Akol", dialect: "South Sudan Civic", tone: "Patient & Step-by-Step", pitch: 1.0, rate: 0.95, bcp47: "en-GB" }
        ],
        ar: [
          { id: "ssra_ara_0001", name: "Amira (أميرة)", dialect: "Nile Valley / Sudanese Standard", tone: "Official & Reassuring", pitch: 1.02, rate: 1.0, bcp47: "ar" },
          { id: "ssra_ara_0002", name: "Tariq (طارق)", dialect: "Modern Standard Statutory", tone: "Precise & Structured", pitch: 0.95, rate: 0.98, bcp47: "ar-SA" }
        ],
        pga: [
          { id: "ssra_pga_0001", name: "Kiden", dialect: "Juba Arabic (Central Equatoria)", tone: "Friendly & Natural", pitch: 1.02, rate: 1.0, bcp47: "ar-SD" },
          { id: "ssra_pga_0002", name: "Sebit", dialect: "Juba Arabic (Wau / Bahr el Ghazal)", tone: "Steady & Direct", pitch: 0.96, rate: 0.97, bcp47: "ar-SD" }
        ],
        din: [
          { id: "ssra_din_0001", name: "Achai", dialect: "Thuɔŋjäŋ (Rek / Bahr el Ghazal)", tone: "Calm & Supportive", pitch: 1.02, rate: 1.0, bcp47: "en-SS" },
          { id: "ssra_din_0002", name: "Deng", dialect: "Thuɔŋjäŋ (Bor / Jonglei)", tone: "Steady & Authoritative", pitch: 0.95, rate: 0.97, bcp47: "en-SS" },
          { id: "ssra_din_0003", name: "Nyanut", dialect: "Thuɔŋjäŋ (Agar / Lakes)", tone: "Patient & Articulate", pitch: 1.0, rate: 0.96, bcp47: "en-SS" }
        ],
        nus: [
          { id: "ssra_nus_0001", name: "Nyaruach", dialect: "Thok Nath (Western / Bentiu)", tone: "Clear & Reassuring", pitch: 1.02, rate: 1.0, bcp47: "en-SS" },
          { id: "ssra_nus_0002", name: "Gatluak", dialect: "Thok Nath (Lou / Eastern Jikany)", tone: "Firm & Structured", pitch: 0.95, rate: 0.98, bcp47: "en-SS" }
        ],
        bfa: [
          { id: "ssra_bfa_0001", name: "Poni", dialect: "Kutuk na Bari (Central Equatoria)", tone: "Warm & Clear", pitch: 1.02, rate: 1.0, bcp47: "en-SS" },
          { id: "ssra_bfa_0002", name: "Wani", dialect: "Kutuk na Bari (Kajo-Keji)", tone: "Steady & Direct", pitch: 0.96, rate: 0.98, bcp47: "en-SS" }
        ],
        zne: [
          { id: "ssra_zne_0001", name: "Nagero", dialect: "Pa Pazande (Yambio)", tone: "Gentle & Clear", pitch: 1.02, rate: 1.0, bcp47: "en-SS" },
          { id: "ssra_zne_0002", name: "Bage", dialect: "Pa Pazande (Tambura)", tone: "Steady & Reliable", pitch: 0.96, rate: 0.98, bcp47: "en-SS" }
        ],
        shk: [
          { id: "ssra_shk_0001", name: "Ayak", dialect: "Dhøg Cøllø (Malakal / Upper Nile)", tone: "Calm & Articulate", pitch: 1.02, rate: 1.0, bcp47: "en-SS" },
          { id: "ssra_shk_0002", name: "Otti", dialect: "Dhøg Cøllø (Kodok)", tone: "Structured & Clear", pitch: 0.96, rate: 0.98, bcp47: "en-SS" }
        ]
      };
      const selectedVoiceByLocale = {};

      function getActiveVoiceSpeaker(loc) {
        const list = VOICE_SPEAKERS_BY_LOCALE[loc] || VOICE_SPEAKERS_BY_LOCALE.en;
        const chosenId = selectedVoiceByLocale[loc];
        return list.find((s) => s.id === chosenId) || list[0];
      }

      // Stop the microphone, the reply being read and the answer in flight.
      function endVoiceTurn() {
        voiceTurnEpoch += 1;
        voiceContinuousActive = false;
        activeTurnAbortController?.abort();
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
        syncNarrationBar(false, "");
      }
      // Entering voice mode turned narration on, so every way of cancelling the mode turns it off.
      function leaveVoiceMode() {
        if (!voiceContinuousActive) return;
        voiceContinuousActive = false;
        state.autoNarrate = false;
        saveState();
      }

      function speechUtterance(text) {
        const utterance = new SpeechSynthesisUtterance(cleanTextForSpeech(text));
        const spk = getActiveVoiceSpeaker(state.locale);
        const langTag = (spk && spk.bcp47) || SPEECH_LANGS[state.locale] || "";
        if (langTag) utterance.lang = langTag;
        utterance.pitch = (spk && spk.pitch) || 1.0;
        utterance.rate = (callSpeechRateSlow ? 0.82 : 1.0) * ((spk && spk.rate) || 1.0);
        return utterance;
      }

      const SPEECH_DOMAIN_EN = { etax: "e-tax", ecustoms: "e-customs", eservices: "e-services", nra: "n r a", ssra: "s s r a", mofp: "m o f p", boss: "b o s s", mojca: "m o j c a", cms: "c m s", gov: "gov", ss: "s s" };
      const SPEECH_DOMAIN_AR = { etax: "إي تاكس", ecustoms: "إي كاستمز", eservices: "إي سيرفيسز", nra: "إن آر إيه", ssra: "إس إس آر إيه", mofp: "إم أو إف بي", boss: "بي أو إس إس", mojca: "إم أو جيه سي إيه", cms: "سي إم إس", gov: "جوف", ss: "إس إس" };

      function formatGovDomainSpeech(host) {
        const isAr = state.locale === "ar";
        const map = isAr ? SPEECH_DOMAIN_AR : SPEECH_DOMAIN_EN;
        const dotW = isAr ? " دوت " : " dot ";
        return String(host || "").trim().toLowerCase().replace(/^www\\./, "").split(".").filter(Boolean).map((l) => map[l] || l).join(dotW);
      }

      const SPEECH_STEP_WORDS = { en: "Step", ar: "الخطوة", pga: "Khatwa", din: "Dhöl", nus: "Dia", bfa: "Daket", zne: "Di", shk: "Yoo" };

      function toAsciiSpeechDigits(s) {
        return String(s || "").replace(/[٠-٩]/g, (c) => String(c.charCodeAt(0) - 0x0660));
      }

      function cleanTextForSpeech(raw) {
        const isAr = state.locale === "ar";
        const isPga = state.locale === "pga";
        const starW = isAr ? "نجمة" : "star";
        const hashW = isAr ? "شباك" : isPga ? "shibak" : "hash";
        const atW = isAr ? "آت" : "at";
        const plusW = isAr ? "زائد" : "plus";
        const tinW = isAr ? "الرقم الضريبي المنتهي بـ" : "T I N ending in";
        const tinFullW = isAr ? "الرقم الضريبي" : "T I N";
        const poBoxW = isAr ? "صندوق بريد" : isPga ? "Sandug Barid" : "P O Box";
        const secW = isAr ? "المادة" : isPga ? "Madda" : "Section";
        const artW = isAr ? "المادة" : isPga ? "Madda" : "Article";
        const linkW = isAr ? "رابط إلكتروني" : "web link";
        const stepW = SPEECH_STEP_WORDS[state.locale] || "Step";
        return String(raw || "")
          .replace(/\\bhttps?:\\/\\/[^\\s/@]{1,128}@[^\\s.,;:!?)]{1,256}/gi, linkW)
          .replace(/(?<!\\w)\\*(\\d{2,4}(?:\\*\\d{1,4}){0,5})#(?!\\w)/g, (_, c) => starW + " " + c.split("*").map((s) => s.split("").join(" ")).join(" " + starW + " ") + " " + hashW)
          .replace(/(?:(?:\\bTIN|\\bT\\.I\\.N\\.)[ \\t]+)?(?:••••|\\*{4,8})(\\d{4})\\b/gi, (_, d) => tinW + " " + d.split("").join(" "))
          .replace(/\\b(?:T-?I-?N|T\\.I\\.N\\.)(?::|[ \\t]+(?:is|number|no\\.?))?[ \\t]{0,4}(\\d{3})-(\\d{3})-(\\d{4})\\b/gi, (_, g1, g2, g3) => tinFullW + " " + g1.split("").join(" ") + ", " + g2.split("").join(" ") + ", " + g3.split("").join(" "))
          .replace(/\\s*\\[\\d+(?:\\s*[,;]\\s*\\d+)*\\](?!\\()/g, "")
          .replace(/\\[([^\\]]+)\\]\\([^\\)]+\\)/g, "$1")
          .replace(/\\*\\*([^*]+)\\*\\*|__([^_]+)__/g, "$1$2")
          .replace(/(?<![:/A-Za-z0-9._%+-])\\b([A-Za-z0-9._%+-]{1,64})@([A-Za-z0-9-]{1,63}(?:\\.[A-Za-z0-9-]{1,63}){1,4})\\b(?![/])/gi, (_, u, d) => u.replace(/\\./g, isAr ? " دوت " : " dot ").replace(/_/g, isAr ? " شرطة سفلية " : " underscore ").replace(/-/g, isAr ? " شرطة " : " dash ").replace(/\\+/g, isAr ? " زائد " : " plus ") + " " + atW + " " + formatGovDomainSpeech(d))
          .replace(/(?<![A-Za-z0-9@.-])<?(?:https?:\\/\\/)?((?:www\\.)?(?:etax\\.nra|ecustoms\\.nra|cms\\.nra|nra|etax\\.ssra|assist\\.ssra|ssra|business\\.eservices|customs\\.eservices|trade\\.eservices|eservices|mofp|boss|mojca)\\.gov\\.ss)(?:\\/(?![^\\s]*@)[^\\s.,;:!?)>\\]"'،؛؟»]*)?>?(?=$|\\s|[,;:!?)>\\]"'،؛؟»](?=$|\\s)|\\.+(?=$|\\s))/gi, (_, h) => formatGovDomainSpeech(h))
          .replace(/https?:\\/\\/\\S+/gi, linkW)
          .replace(/(?<!\\w)\\+211[ \\t-]?(?:\\(0\\)[ \\t-]?)?\\(?0?([19]\\d{2})\\)?[ \\t-]?(\\d{3})[ \\t-]?(\\d{3})\\b/g, (_, a, b, c) => plusW + " 2 1 1, " + a.split("").join(" ") + ", " + b.split("").join(" ") + ", " + c.split("").join(" "))
          .replace(/(?<![\\w+])\\(?(0[19]\\d{2})\\)?[ \\t-](\\d{3})[ \\t-](\\d{3})\\b/g, (_, a, b, c) => a.split("").join(" ") + ", " + b.split("").join(" ") + ", " + c.split("").join(" "))
          .replace(/\\b0800[ \\t-]*(\\d{3})[ \\t-]*(\\d{3})\\b/g, (_, a, b) => "0 800, " + a.split("").join(" ") + ", " + b.split("").join(" "))
          .replace(/\\bP\\.?[ \\t]?O\\.?[ \\t]?Box[ \\t]{1,4}(\\d{1,6})\\b/gi, (_, box) => poBoxW + " " + box.split("").join(" "))
          .replace(/^[ \\t]*(?:\\((\\d{1,2}|[٠-٩]{1,2})\\)|(\\d{1,2}|[٠-٩]{1,2})[.)])[ \\t]+/gm, (_, n1, n2) => stepW + " " + toAsciiSpeechDigits(n1 || n2) + ": ")
          .replace(/(?<=[:.!?؟؛;])[ \\t]+(?:\\((\\d{1,2}|[٠-٩]{1,2})\\)|(\\d{1,2}|[٠-٩]{1,2})[.)])[ \\t]+(?=[A-Za-z0-9\\u0600-\\u06FF\\u00C0-\\u024F])/g, (_, n1, n2) => " " + stepW + " " + toAsciiSpeechDigits(n1 || n2) + ": ")
          .replace(/\\bSec\\.\\s*(\\d+[A-Za-z]?)\\b/g, secW + " $1")
          .replace(/\\bArt\\.\\s*(\\d+[A-Za-z]?)\\b/g, artW + " $1")
          .replace(/[*_\\x60#~>-]+/g, " ")
          .replace(/\\s+/g, " ")
          .trim();
      }

      function normalizeSpeechTokens(text) {
        const matches = String(text || "").toLowerCase().match(/[\\p{L}\\p{N}]+/gu);
        return matches ? matches.filter(Boolean) : [];
      }

      function isBackchannelUtterance(text) {
        const tokens = normalizeSpeechTokens(text);
        return tokens.length > 0 && tokens.length <= 2 && VOICE_BACKCHANNELS.has(tokens.join(" "));
      }

      function isLikelyAssistantEcho(transcript, lastAssistantText, elapsedMs) {
        const callerTokens = normalizeSpeechTokens(transcript);
        const assistantTokens = normalizeSpeechTokens(lastAssistantText);
        if (!callerTokens.length || !assistantTokens.length) return false;
        const callerJoined = callerTokens.join(" ");
        const assistantJoined = assistantTokens.join(" ");
        const callerPadded = " " + callerJoined + " ";
        const assistantPadded = " " + assistantJoined + " ";
        const assistantSet = new Set(assistantTokens);
        const matched = callerTokens.filter((t) => assistantSet.has(t)).length;
        const overlap = matched / callerTokens.length;
        const inTail = typeof elapsedMs === "number" && Number.isFinite(elapsedMs) && elapsedMs <= POST_TTS_ECHO_COOLDOWN_MS;
        if (inTail && (assistantPadded.includes(callerPadded) || (callerTokens.length >= 2 && overlap >= 0.75))) {
          return true;
        }
        return callerTokens.length >= 4 && (assistantPadded.includes(callerPadded) || overlap >= 0.85);
      }

      function stopActiveSpeechRecognition() {
        voiceTurnEpoch += 1;
        if (postTtsResumeTimer) {
          window.clearTimeout(postTtsResumeTimer);
          postTtsResumeTimer = null;
        }
        if (activeSpeechRec) {
          const rec = activeSpeechRec;
          activeSpeechRec = null;
          try {
            rec.cancel();
          } catch {}
        }
      }

      function stopAssistantSpeechPlayback() {
        if (ttsKeepAliveTimer) {
          window.clearInterval(ttsKeepAliveTimer);
          ttsKeepAliveTimer = null;
        }
        activeUtterance = null;
        assistantCurrentlySpeaking = false;
        const resetSpeakBtns = () => {
          document.querySelectorAll("[data-speak]").forEach((btn) => {
            setSafeHtml(btn, ICONS.speaker + " Listen");
          });
        };
        if ("speechSynthesis" in window) {
          window.speechSynthesis.cancel();
        }
        resetSpeakBtns();
      }

      function newThreadId() {
        const bytes = new Uint8Array(16);
        crypto.getRandomValues(bytes);
        return "thr_web_" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
      }

      function failureTurn(content, retryText, lang = "en") {
        return {
          role: "assistant",
          content,
          meta: { tier: "T0", kind: "failure", outcome_verified: false, citations: [], retry_text: retryText, lang },
        };
      }

      function describeTooManyQuestions(retryAfter) {
        const lang = LOCALE_UI_STRINGS[state.locale] ? state.locale : "en";
        const dict = LOCALE_UI_STRINGS[lang];
        const seconds = Number.parseInt(String(retryAfter || ""), 10);
        const wait = seconds > 1 ? dict.waitSeconds.replace("{seconds}", String(seconds)) : dict.waitMoment;
        return { lang, text: dict.tooManyQuestions + " " + wait };
      }

      // Describe only what the HTTP status tells us; never show a raw error body.
      function describeHttpFailure(status) {
        if (status === 413) return "Your message is too long to send. Shorten it and try again.";
        if (status === 400 || status === 422) return "SSRA Assist couldn’t read this request, so it wasn’t answered. Edit your message and try again.";
        if (status === 401 || status === 403) return "This request isn’t available in public chat. " + SIGN_IN_NOTICE;
        if (status === 503) return "SSRA Assist isn’t available right now, so your question wasn’t answered. Try again later, or use the official e-Tax portal: " + OFFICIAL_PORTAL;
        if (status === 502 || status === 504) return "SSRA Assist didn’t reply in time, so your question may not have been answered. You can try again.";
        return "Something went wrong at SSRA Assist, so your question wasn’t answered. You can try again.";
      }

      const announcer = document.getElementById("chat-announcer");
      let announceTimer = null;
      function announce(message, lang = "en") {
        if (!announcer) return;
        window.clearTimeout(announceTimer);
        announcer.textContent = "";
        announcer.lang = lang;
        announceTimer = window.setTimeout(() => {
          announcer.textContent = message;
        }, 60);
      }
      /** Takes the last answer out of the places that said it, because it can quote a file. */
      function clearLastReply() {
        stopAssistantSpeechPlayback();
        syncNarrationBar(false, "");
        syncComposerRecordingUi();
        lastSpokenAssistantText = "";
        window.clearTimeout(announceTimer);
        if (announcer) announcer.textContent = "";
        if (hintEl) hintEl.textContent = "";
      }
      function announceReply(reply) {
        const text = screenTextOf(reply, cleanAnswerTextForCopy(reply.content));
        let summary = text.length > 280 ? text.slice(0, 277) + "…" : text;
        if (reply.fromFile?.answer && summary !== text) {
          const t = LOCALE_UI_STRINGS[reply.fromFile.lang].docRead;
          const warnings = reply.fromFile.answer.warnings.map((word) => textFor(t.warnings, word));
          const rows = showControls(reply.fromFile.answer.quotes.map((quote) => quote.text).join("; "));
          const begun = rows.length > 200 ? rows.slice(0, 197) + "…" : rows;
          summary = [...warnings, t.chat.isInChat, begun, reply.content].filter(Boolean).join(" ");
        }
        // The translated message already says that the question was not answered.
        if (TRANSLATED_ATTRS.has(reply.meta?.lang)) announce(summary, reply.meta.lang);
        else if (reply.meta?.kind === "failure") announce("Not answered. " + summary);
        else announce("Answer received. " + summary, document.documentElement.lang);
      }

      function restoreDraft(text) {
        if (!input || input.value.trim()) return false;
        input.value = text;
        syncComposerRows();
        syncComposerRecordingUi();
        return true;
      }

      // One question at a time: while an answer loads, a new question is kept, never sent or dropped.
      const STILL_ANSWERING = "An answer is still loading. ";
      function tellStillAnswering(nextStep) {
        showStatus(STILL_ANSWERING + nextStep);
      }
      // The composer hint is behind the open call dialog, which has its own status line.
      function showStatus(message) {
        if (callBackdrop?.classList.contains("open")) setVoiceStatus(message);
        else if (hintEl) hintEl.textContent = message;
      }

      function joinDictatedText(base, spoken) {
        const b = String(base || "").trimEnd();
        const s = String(spoken || "").trimStart();
        if (!b) return s;
        if (!s) return b;
        return b + " " + s;
      }

      async function sendTurn(text, opts) {
        const trimmed = String(text || "").trim();
        if (!trimmed) return;
        if (activeTurnAbortController) {
          tellStillAnswering(
            restoreDraft(trimmed)
              ? "Your question is in the message box. Send it when the answer arrives."
              : "Send your question when the answer arrives.",
          );
          return;
        }
        const fromVoiceLoop = Boolean(opts && opts.fromVoiceLoop);
        if (hintEl && !fromVoiceLoop) hintEl.textContent = "";
        const isSpoken = Boolean(fromVoiceLoop || (opts && opts.spoken));
        const explicitSwitchTarget = detectExplicitLocaleSwitch(trimmed);
        if (!voiceContinuousActive && activeSpeechRec) {
          stopActiveSpeechRecognition();
          syncComposerRecordingUi();
        }

        let conv = state.conversations.find((c) => c.id === state.activeId);
        if (!conv) {
          conv = {
            id: newThreadId(),
            title: scrubPiiForStorage(trimmed).slice(0, 48),
            pinned: false,
            isAuthenticated: false,
            updatedAtMs: Date.now(),
            turns: [],
          };
          state.conversations.unshift(conv);
          state.activeId = conv.id;
          if (filesByChat.has(null)) filesByChat.set(conv.id, filesByChat.get(null));
          filesByChat.delete(null);
        }
        conv.updatedAtMs = nextVersion(conv);
        const withoutFiles = Boolean(opts && opts.withoutFiles);
        const exchange = {
          pair: (opts && opts.pair) || newThreadId().slice(-12),
          at: conv.updatedAtMs,
          ...(withoutFiles ? { without_files: true } : {}),
        };
        const question = { role: "user", content: trimmed, spoken: isSpoken, meta: { ...exchange } };
        conv.turns.push(question);
        if (callBackdrop?.classList.contains("open")) {
          appendCallCaption("caller", trimmed);
        }

        if (navigator.onLine === false) {
          const offline = computeOfflineResilienceAnswer(trimmed);
          const offlineReply = { role: "assistant", content: offline.content, meta: { ...offline.meta, ...exchange } };
          conv.turns.push(offlineReply);
          if (callBackdrop?.classList.contains("open")) {
            appendCallCaption("assistant", offline.content, "en");
          }
          restoreDraft(trimmed);
          saveState();
          renderApp();
          announceReply(offlineReply);
          if (voiceContinuousActive && !assistantCurrentlySpeaking && !activeSpeechRec) {
            setVoiceStatus("Listening for your next question…");
            scheduleNextVoiceTurnListen();
          }
          return;
        }

        const PREPARING = "Preparing an answer…";
        const pending = { role: "assistant", content: PREPARING, meta: { tier: "T0", kind: "pending", ...exchange } };
        conv.turns.push(pending);
        renderApp();
        announce("Preparing an answer.");
        const tellProgress = (content, lang = "en") => {
          pending.content = content;
          pending.meta.lang = lang;
          if (state.activeId !== conv.id) return;
          renderApp();
          announce(content, lang);
        };

        const payload = {
          message: trimmed,
          thread_id: conv.id,
          locale: state.localeExplicit ? state.locale : (state.detectedLocale || state.locale),
          channel: "web",
          low_data_mode: Boolean(state.lowDataMode),
          auth_level: "ANONYMOUS",
          subject_ref: null,
        };

        // Read the store first: another tab's storage event can still be on its way.
        const isStillOpen = () => {
          mergeStoredChats({ saving: false });
          return state.conversations.includes(conv);
        };
        const controller = new AbortController();
        activeTurnAbortController = controller;
        voiceTurnEpoch += 1;
        const turnEpoch = voiceTurnEpoch;
        let timedOut = false;
        let timeoutId = 0;
        syncComposerRecordingUi();
        /** The reply of SSRA, or null when the conversation was deleted while it was loading. */
        const askRuntime = async () => {
          timeoutId = window.setTimeout(() => {
            timedOut = true;
            controller.abort();
          }, TURN_TIMEOUT_MS);
          const res = await fetch("/api/turns", {
            method: "POST",
            headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "true" },
            body: JSON.stringify(payload),
            signal: controller.signal,
          });
          notePageVersion(res);
          let data = null;
          if ((res.headers.get("content-type") || "").includes("json")) {
            try {
              data = await res.json();
            } catch {
              data = null;
            }
          }
          // A deleted conversation's answer must not change the language, speak or show anything.
          if (!isStillOpen()) return null;
          const segments = Array.isArray(data?.answer?.segments) ? data.answer.segments : [];
          const replyText = segments.map((s) => (typeof s?.text === "string" ? s.text : "")).join(" ").trim();
          if (res.status === 429) {
            const { lang, text } = describeTooManyQuestions(res.headers.get("retry-after"));
            return failureTurn(text, trimmed, lang);
          }
          if (!res.ok) return failureTurn(describeHttpFailure(res.status), trimmed);
          if (!replyText) {
            return failureTurn("SSRA Assist sent a reply it couldn’t display, so your question wasn’t answered. You can try again.", trimmed);
          }
          adoptResponseLocale(
            data.locale || data.english_router_envelope?.detected_input_language,
            data.locale_source,
            explicitSwitchTarget,
          );
          const answerCitations = Array.isArray(data.answer.citations) ? data.answer.citations : [];
          return {
            role: "assistant",
            content: replyText,
            meta: {
              tier: typeof data.tier === "string" ? data.tier : "T0",
              kind: "answer",
              outcome_verified: typeof data.outcome_verified === "boolean" ? data.outcome_verified : null,
              is_estimate: data.answer.is_estimate === true,
              ui_component: data.answer.ui_component || null,
              needs_sign_in: Boolean(data.pending_confirmation),
              has_no_answer: data.answer.abstained === true && data.policy_decision === "ALLOW",
              citations: answerCitations.length > 0 ? answerCitations : Array.isArray(data.citations) ? data.citations : [],
              thread_id: typeof data.thread_id === "string" ? data.thread_id : conv.id,
            },
          };
        };
        let reply = null;
        let asked = {};
        try {
          if (!withoutFiles) {
            asked = await askFiles({ conv, question, language: payload.locale, signal: controller.signal, tellProgress });
          }
          reply = asked.reply ?? null;
          pending.fromFile = asked.fromFile;
          if (!reply && isStillOpen()) {
            if (pending.content !== PREPARING) tellProgress(PREPARING);
            reply = await askRuntime();
          }
        } catch (err) {
          if (err && err.name === "AbortError" && !timedOut) {
            reply = failureTurn("You stopped this answer before it arrived.", trimmed);
          } else if (timedOut) {
            reply = failureTurn(describeHttpFailure(504), trimmed);
          } else {
            const offline = computeOfflineResilienceAnswer(trimmed, { sent: true });
            reply = { role: "assistant", content: offline.content, meta: offline.meta };
          }
        } finally {
          window.clearTimeout(timeoutId);
          activeTurnAbortController = null;
          syncComposerRecordingUi();
        }
        // The conversation was deleted, or its owner signed out, while the answer was loading.
        if (!isStillOpen()) {
          renderApp();
          return;
        }
        // If files were switched off while the answer of SSRA loaded, the pending answer lost its part of
        // the file. It does not come back, also when files are on again.
        const { fromFile } = pending;
        if (fromFile) {
          if (fromFile.answer && reply.meta.has_no_answer) {
            // The file has answered, so one sentence says that SSRA has nothing to add.
            reply.content = LOCALE_UI_STRINGS[fromFile.lang].docRead.chat.nothingFromSsra;
            reply.meta.ui_component = null;
          }
          reply.fromFile = fromFile;
          conv.accountsFromFiles = [...(conv.accountsFromFiles ?? []), ...accountsIn(fromFile.answer)];
        }
        if (reply.meta.kind === "answer") for (const att of asked.files ?? []) att.wasAsked = true;
        // By voice only the answer of SSRA is said. The words of a file are for the eyes (ADR-061).
        const reasons = reply.meta.kind === "failure" ? new Set(reply.fromFile?.problems.map(({ text }) => text)) : [];
        const spokenText = [reply.fromFile?.answer ? docReadTexts().chat.isInChat : "", reply.content, ...reasons].filter(Boolean).join(" ");
        const isByVoice = fromVoiceLoop || voiceContinuousActive || Boolean(callBackdrop?.classList.contains("open"));
        const said = isByVoice ? spokenText : screenTextOf(reply);
        // The visitor may have opened another conversation, which must not get this one's words.
        const isOnScreen = state.activeId === conv.id;
        const isStaleVoiceTurn =
          turnEpoch !== voiceTurnEpoch || callStatusPillEl?.getAttribute("data-status") === "ended";
        if (
          reply.meta.kind === "answer" &&
          isOnScreen &&
          !isStaleVoiceTurn &&
          (state.autoNarrate || fromVoiceLoop || voiceContinuousActive) &&
          "speechSynthesis" in window
        ) {
          speakAssistantReply(said, reply.fromFile?.answer ? { withoutFile: spokenText } : {});
        }
        conv.updatedAtMs = nextVersion(conv);
        exchange.at = conv.updatedAtMs;
        Object.assign(question.meta, exchange);
        Object.assign(reply.meta, exchange);
        conv.turns[conv.turns.length - 1] = reply;
        if (fromVoiceLoop || voiceContinuousActive || callBackdrop?.classList.contains("open")) {
          lastSpokenAssistantText = cleanTextForSpeech(said);
          lastSpokenWithoutFile = undefined;
        }
        if (callBackdrop?.classList.contains("open")) {
          document.getElementById("call-repeat-btn")?.classList.remove("is-hidden");
          document.getElementById("call-more-detail-btn")?.classList.remove("is-hidden");
          appendCallCaption(
            "assistant",
            said,
            reply.meta?.kind === "failure" ? reply.meta.lang || "en" : undefined,
          );
        }
        if (reply.meta?.kind === "failure") {
          showStatus(
            isOnScreen && restoreDraft(trimmed) && !callBackdrop?.classList.contains("open")
              ? "Not answered. Your message is back in the box."
              : "Not answered.",
          );
        } else if (hintEl?.textContent.startsWith(STILL_ANSWERING)) {
          showStatus("The answer arrived. You can send your question now.");
        }
        saveState();
        renderApp();
        if (isOnScreen) announceReply(reply);
        else announce(docReadTexts().chat.inOtherChat, interfaceLang());
        if (
          turnEpoch === voiceTurnEpoch &&
          voiceContinuousActive &&
          !assistantCurrentlySpeaking &&
          !activeSpeechRec &&
          callStatusPillEl?.getAttribute("data-status") !== "ended"
        ) {
          setVoiceStatus("Listening for your next question…");
          scheduleNextVoiceTurnListen();
        }
      }

      submitBtn?.addEventListener("click", (e) => {
        if (activeTurnAbortController) {
          e.preventDefault();
          activeTurnAbortController.abort();
        }
      });

      form?.addEventListener("submit", (e) => {
        e.preventDefault();
        if (activeTurnAbortController) {
          tellStillAnswering("Send your question when it arrives, or select Stop first.");
          return;
        }
        const val = input.value.trim() || (hasNewFile() ? docReadTexts().chat.overviewQuestion : "");
        if (!val && openFiles().length > 0) {
          if (hintEl) hintEl.textContent = docReadTexts().chat.typeQuestion;
          input?.focus();
          return;
        }
        input.value = "";
        input.rows = 1;
        syncComposerRecordingUi();
        sendTurn(val);
      });

      // Grow the composer with its text, wrapped lines included, up to five lines; longer drafts scroll inside.
      function syncComposerRows() {
        if (!input) return;
        const scrollTop = input.scrollTop;
        input.rows = 1;
        if (input.value) {
          const style = getComputedStyle(input);
          const lineHeight = Number.parseFloat(style.lineHeight) || 24;
          const paddingY = Number.parseFloat(style.paddingTop) + Number.parseFloat(style.paddingBottom);
          input.rows = Math.min(5, Math.max(1, Math.round((input.scrollHeight - paddingY) / lineHeight)));
        }
        input.scrollTop = scrollTop;
      }
      // Re-wrap when the composer's width changes (window resize, rail toggle, landing to chat view).
      if (input && "ResizeObserver" in window) {
        let composerWidth = 0;
        new ResizeObserver(([entry]) => {
          const width = Math.round(entry.contentRect.width);
          if (width === composerWidth) return;
          composerWidth = width;
          syncComposerRows();
        }).observe(input);
      }

      input?.addEventListener("input", () => {
        syncComposerRows();
        if (!state.localeExplicit) {
          state.detectedLocale = detectClientLocaleHint(input.value);
          syncLangAutoBadge();
        }
        syncComposerRecordingUi();
        showPageNotice();
      });

      input?.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          form?.requestSubmit();
        }
      });

      document.querySelectorAll(".landing-chip[data-prompt]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const prompt = btn.getAttribute("data-prompt");
          sendTurn(prompt, { withoutFiles: true });
        });
      });

      convListEl?.addEventListener("click", (e) => {
        const pinBtn = e.target.closest("[data-pin-conv]");
        if (pinBtn) {
          const cid = pinBtn.getAttribute("data-pin-conv");
          const c = state.conversations.find((x) => x.id === cid);
          if (c) c.pinned = !c.pinned;
          saveState();
          renderApp();
          focusRailAction("data-pin-conv", cid);
          return;
        }
        const renBtn = e.target.closest("[data-rename-conv]");
        if (renBtn) {
          const cid = renBtn.getAttribute("data-rename-conv");
          const c = state.conversations.find((x) => x.id === cid);
          if (!c) return;
          askInPage({
            title: "Rename conversation",
            message: "Conversation names are saved only on this device.",
            confirmLabel: "Save name",
            value: c.title,
          }).then((nextTitle) => {
            if (typeof nextTitle !== "string" || !nextTitle.trim()) return;
            c.title = nextTitle.trim().slice(0, 64);
            saveState();
            renderApp();
            focusRailAction("data-rename-conv", cid);
          });
          return;
        }
        const delBtn = e.target.closest("[data-del-conv]");
        if (delBtn) {
          const cid = delBtn.getAttribute("data-del-conv");
          askInPage({
            title: "Delete this conversation?",
            message: "It will be removed from this device and from the assistant’s server. This cannot be undone.",
            confirmLabel: "Delete conversation",
            destructive: true,
          }).then((confirmed) => {
            if (confirmed !== true) return;
            deleteConversations([cid]);
            if (state.activeId === cid) state.activeId = state.conversations[0]?.id || null;
            saveState();
            renderApp();
            const nextConversation = convListEl?.querySelector(".rail-item");
            if (nextConversation) nextConversation.focus();
            else document.getElementById("new-chat-btn")?.focus();
          });
          return;
        }
        const btn = e.target.closest("[data-conv-id]");
        if (btn) {
          state.activeId = btn.getAttribute("data-conv-id");
          saveState();
          renderApp();
          if (window.matchMedia?.("(max-width: 960px)")?.matches) {
            shell?.setAttribute("data-mobile-rail", "closed");
            syncMobileRailA11y(false);
          }
          input?.focus();
        }
      });

      msgList?.addEventListener("click", (e) => {
        const retryBtn = e.target.closest("[data-retry-turn]");
        if (retryBtn) {
          const conv = state.conversations.find((c) => c.id === state.activeId);
          const index = Number(retryBtn.getAttribute("data-retry-turn"));
          const { retry_text: retryText, pair, without_files: withoutFiles } = conv?.turns[index]?.meta || {};
          if (!conv || !retryText || conv.turns[index - 1]?.role !== "user") return;
          if (activeTurnAbortController) {
            tellStillAnswering("Try this question again when the answer arrives.");
            return;
          }
          conv.turns.splice(index - 1, 2);
          if (input && input.value.trim() === retryText) {
            input.value = "";
            syncComposerRows();
          }
          input?.focus();
          sendTurn(retryText, { pair, withoutFiles });
          return;
        }
        const speakBtn = e.target.closest("[data-speak]");
        if (speakBtn) {
          if (!("speechSynthesis" in window) || typeof SpeechSynthesisUtterance === "undefined") {
            if (hintEl) hintEl.textContent = "Browser speech output is unavailable on this device.";
            return;
          }
          if (assistantCurrentlySpeaking || window.speechSynthesis.speaking) {
            stopAssistantSpeechPlayback();
            syncNarrationBar(false, "");
            syncComposerRecordingUi();
            return;
          }
          setSafeHtml(speakBtn, ICONS.stop + " Stop Audio");
          const withoutFile = speakBtn.getAttribute("data-speak-without-file");
          speakAssistantReply(speakBtn.getAttribute("data-speak") || "", withoutFile === null ? {} : { withoutFile });
          return;
        }
        const copyBtn = e.target.closest("[data-copy]");
        if (copyBtn) {
          const showCopyResult = (copied) => {
            setSafeHtml(copyBtn, copied ? ICONS.check + " Copied" : ICONS.alertTriangle + " Copy failed");
            announce(copied ? "Answer copied." : "The answer was not copied.");
          };
          if (!navigator.clipboard?.writeText) {
            showCopyResult(false);
            return;
          }
          navigator.clipboard.writeText(copyBtn.getAttribute("data-copy") || "").then(
            () => showCopyResult(true),
            () => showCopyResult(false),
          );
          return;
        }
        const csatBtn = e.target.closest("[data-csat]");
        if (csatBtn) {
          const csatScore = Number(csatBtn.getAttribute("data-csat")) || 5;
          const convId = csatBtn.getAttribute("data-thread-id");
          if (!convId) return;
          const reason = csatScore >= 4 ? "ACCURATE" : "MISSING_INFO";
          csatBtn.disabled = true;
          fetch("/v1/analytics/feedback", {
            method: "POST",
            headers: { "Content-Type": "application/json", "ngrok-skip-browser-warning": "true" },
            body: JSON.stringify({
              conversation_id: convId,
              csat: csatScore,
              reason,
              locale: state.locale || "en",
            }),
          })
            .then(
              (res) => res.ok,
              () => false,
            )
            .then((sent) => {
              setSafeHtml(csatBtn, sent ? ICONS.check + " Feedback sent" : ICONS.alertTriangle + " Not sent · try again");
              announce(sent ? "Feedback sent." : "Feedback was not sent. Try again.");
            })
            .finally(() => {
              csatBtn.disabled = false;
            });
        }
      });

      document.getElementById("new-chat-btn")?.addEventListener("click", () => {
        state.activeId = null;
        saveState();
        renderApp();
        if (window.matchMedia?.("(max-width: 960px)")?.matches) {
          shell?.setAttribute("data-mobile-rail", "closed");
          syncMobileRailA11y(false);
        }
        input?.focus();
      });

      const railAsideEl = document.querySelector(".rail-wrap");
      const focusAfterRailStateSync = (target) => {
        if (!target || typeof target.focus !== "function") return;
        const activeBeforeSync = document.activeElement;
        window.requestAnimationFrame(() => {
          window.requestAnimationFrame(() => {
            const focusWasMovedByAnotherInteraction =
              document.activeElement !== activeBeforeSync && document.activeElement !== document.body;
            if (!focusWasMovedByAnotherInteraction && target.isConnected && !target.closest("[inert]")) {
              target.focus({ preventScroll: true });
            }
          });
        });
      };
      const syncMobileRailA11y = (moveFocus = false) => {
        const isMobileViewport = window.matchMedia?.("(max-width: 960px)")?.matches ?? false;
        if (!isMobileViewport) shell?.setAttribute("data-mobile-rail", "closed");
        const isMobOpen = shell?.getAttribute("data-mobile-rail") === "open";
        const isDesktopCollapsed = shell?.getAttribute("data-sidebar") === "collapsed";
        const isPeeking = shell?.getAttribute("data-rail-peek") === "true";
        const isHidden = isMobileViewport ? !isMobOpen : isDesktopCollapsed;
        const isRailInert = isMobileViewport ? !isMobOpen : isDesktopCollapsed && !isPeeking;
        if (railAsideEl) {
          railAsideEl.toggleAttribute("inert", Boolean(isRailInert));
        }
        document.querySelector(".app-main-col")?.toggleAttribute("inert", Boolean(isMobileViewport && isMobOpen));
        const headerRailBtn = document.getElementById("header-rail-btn");
        const railCollapseBtn = document.getElementById("rail-collapse-btn");
        headerRailBtn?.setAttribute("aria-expanded", String(!isHidden));
        headerRailBtn?.setAttribute("aria-label", isHidden ? "Open conversations" : "Close conversations");
        headerRailBtn?.setAttribute(
          "title",
          isMobileViewport
            ? isHidden
              ? "Open conversations"
              : "Close conversations"
            : "Open sidebar  Ctrl+B",
        );
        railCollapseBtn?.setAttribute(
          "aria-label",
          isMobileViewport
            ? "Close conversations sidebar"
            : isDesktopCollapsed && isPeeking
              ? "Open conversations sidebar"
              : "Collapse conversations sidebar",
        );
        railCollapseBtn?.setAttribute(
          "data-tip",
          isMobileViewport
            ? "Close conversations"
            : isDesktopCollapsed && isPeeking
              ? "Open sidebar · Ctrl+B"
              : "Collapse sidebar · Ctrl+B",
        );
        if (moveFocus && isHidden) {
          focusAfterRailStateSync(headerRailBtn);
        } else if (moveFocus && !isHidden) {
          focusAfterRailStateSync(document.getElementById("new-chat-btn"));
        }
      };
      let railPeekTimer = null;
      let suppressPeekUntil = 0;
      const clearRailPeekTimer = () => {
        if (railPeekTimer) {
          window.clearTimeout(railPeekTimer);
          railPeekTimer = null;
        }
      };
      const setRailPeek = (peek) => {
        const isMobileViewport = window.matchMedia?.("(max-width: 960px)")?.matches ?? false;
        if (isMobileViewport || shell?.getAttribute("data-sidebar") !== "collapsed") {
          shell?.removeAttribute("data-rail-peek");
          return;
        }
        if (peek) {
          shell?.setAttribute("data-rail-peek", "true");
          railAsideEl?.removeAttribute("inert");
        } else {
          shell?.removeAttribute("data-rail-peek");
          railAsideEl?.setAttribute("inert", "");
        }
        syncMobileRailA11y(false);
      };
      const handlePeekEnter = () => {
        if (Date.now() < suppressPeekUntil) return;
        const isMobileViewport = window.matchMedia?.("(max-width: 960px)")?.matches ?? false;
        if (isMobileViewport || shell?.getAttribute("data-sidebar") !== "collapsed") return;
        clearRailPeekTimer();
        railPeekTimer = window.setTimeout(() => setRailPeek(true), 120);
      };
      const handlePeekLeave = () => {
        clearRailPeekTimer();
        railPeekTimer = window.setTimeout(() => {
          if (
            railAsideEl?.matches(":hover") ||
            headerRailBtnEl?.matches(":hover") ||
            railHotzoneEl?.matches(":hover")
          ) {
            return;
          }
          setRailPeek(false);
        }, 220);
      };
      const toggleSidebar = () => {
        const isMobileViewport = window.matchMedia?.("(max-width: 960px)")?.matches ?? false;
        clearRailPeekTimer();
        shell?.removeAttribute("data-rail-peek");
        if (isMobileViewport) {
          const mob = shell?.getAttribute("data-mobile-rail");
          shell?.setAttribute("data-mobile-rail", mob === "open" ? "closed" : "open");
        } else {
          const cur = shell?.getAttribute("data-sidebar");
          const next = cur === "collapsed" ? "open" : "collapsed";
          if (next === "collapsed") {
            suppressPeekUntil = Date.now() + 400;
          }
          shell?.setAttribute("data-sidebar", next);
          try {
            window.localStorage.setItem("ssra-rail-collapsed-v1", String(next === "collapsed"));
          } catch {}
        }
        syncMobileRailA11y(true);
      };
      try {
        if (window.localStorage.getItem("ssra-rail-collapsed-v1") === "true") {
          shell?.setAttribute("data-sidebar", "collapsed");
        }
      } catch {}
      const headerRailBtnEl = document.getElementById("header-rail-btn");
      const railHotzoneEl = document.getElementById("rail-hotzone");
      headerRailBtnEl?.addEventListener("mouseenter", handlePeekEnter);
      headerRailBtnEl?.addEventListener("mouseleave", handlePeekLeave);
      railHotzoneEl?.addEventListener("mouseenter", handlePeekEnter);
      railHotzoneEl?.addEventListener("mouseleave", handlePeekLeave);
      railAsideEl?.addEventListener("mouseenter", () => {
        if (Date.now() < suppressPeekUntil) return;
        if (shell?.getAttribute("data-sidebar") === "collapsed") {
          clearRailPeekTimer();
          setRailPeek(true);
        }
      });
      railAsideEl?.addEventListener("mouseleave", () => {
        if (shell?.getAttribute("data-rail-peek") === "true") handlePeekLeave();
      });
      document.getElementById("rail-collapse-btn")?.addEventListener("click", toggleSidebar);
      headerRailBtnEl?.addEventListener("click", toggleSidebar);
      // Mobile edge-swipe gesture (28px edge, 56px threshold — matching FinalYearProject page.tsx)
      let touchSwipeStartX = 0;
      let touchSwipeStartY = 0;
      let touchSwipeTracking = false;
      window.addEventListener(
        "touchstart",
        (e) => {
          if (e.touches.length !== 1) return;
          const target = e.target;
          if (target instanceof Element && target.closest('textarea, input, [contenteditable="true"]')) return;
          const isMobileOpen = shell?.getAttribute("data-mobile-rail") === "open";
          const isRtl = document.documentElement.getAttribute("dir") === "rtl";
          const x = e.touches[0].clientX;
          const y = e.touches[0].clientY;
          const atOpenEdge = isRtl ? x >= window.innerWidth - 28 : x <= 28;
          if (isMobileOpen || atOpenEdge) {
            touchSwipeTracking = true;
            touchSwipeStartX = x;
            touchSwipeStartY = y;
          }
        },
        { passive: true },
      );
      window.addEventListener(
        "touchmove",
        (e) => {
          if (!touchSwipeTracking || e.touches.length !== 1) return;
          const dx = e.touches[0].clientX - touchSwipeStartX;
          const dy = e.touches[0].clientY - touchSwipeStartY;
          if (Math.abs(dy) > 48 && Math.abs(dy) > Math.abs(dx)) {
            touchSwipeTracking = false;
            return;
          }
          const isMobileOpen = shell?.getAttribute("data-mobile-rail") === "open";
          const isRtl = document.documentElement.getAttribute("dir") === "rtl";
          const openGesture = isRtl ? dx < -56 : dx > 56;
          const closeGesture = isRtl ? dx > 56 : dx < -56;
          if (!isMobileOpen && openGesture) {
            shell?.setAttribute("data-mobile-rail", "open");
            syncMobileRailA11y(true);
            touchSwipeTracking = false;
          } else if (isMobileOpen && closeGesture) {
            shell?.setAttribute("data-mobile-rail", "closed");
            syncMobileRailA11y(true);
            touchSwipeTracking = false;
          }
        },
        { passive: true },
      );
      window.addEventListener("touchend", () => {
        touchSwipeTracking = false;
      });
      document.getElementById("rail-mobile-backdrop")?.addEventListener("click", () => {
        shell?.setAttribute("data-mobile-rail", "closed");
        syncMobileRailA11y(true);
      });
      window.addEventListener("resize", () => syncMobileRailA11y(false));
      syncMobileRailA11y(false);

      function openLangMenu() {
        if (!langMenuOverlay) return;
        syncLangAutoBadge();
        const checkedBtn =
          langMenuList?.querySelector('.lmv2-opt[aria-checked="true"]') ||
          langMenuList?.querySelector(".lmv2-opt");
        langselBtn?.setAttribute("aria-expanded", "true");
        openModal(langMenuOverlay, checkedBtn, langselBtn);
        const topEntry = modalStack[modalStack.length - 1];
        if (topEntry?.backdrop === langMenuOverlay) {
          topEntry.onClose = () => {
            langselBtn?.setAttribute("aria-expanded", "false");
          };
        }
      }
      function selectLangMenuOption(code) {
        if (code === "auto") {
          state.localeExplicit = false;
          syncLangAutoBadge();
          saveState();
        } else if (SELECTABLE_LOCALES.has(code)) {
          state.localeExplicit = true;
          applyLocaleStrings(code);
          renderComposerAttachments();
          try {
            window.history?.replaceState?.(null, "", "/" + state.locale);
          } catch {}
          saveState();
        }
        if (modalStack[modalStack.length - 1]?.backdrop === langMenuOverlay) {
          closeTopModal();
        }
      }
      langselBtn?.addEventListener("click", () => {
        if (langMenuOverlay?.classList.contains("open")) {
          closeTopModal();
        } else {
          openLangMenu();
        }
      });
      langselBtn?.addEventListener("keydown", (e) => {
        if (!langMenuOverlay?.classList.contains("open") && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
          e.preventDefault();
          openLangMenu();
        }
      });
      document.getElementById("close-lang-menu-btn")?.addEventListener("click", () => {
        if (modalStack[modalStack.length - 1]?.backdrop === langMenuOverlay) closeTopModal();
      });
      langMenuOverlay?.addEventListener("click", (e) => {
        if (e.target === langMenuOverlay && modalStack[modalStack.length - 1]?.backdrop === langMenuOverlay) {
          closeTopModal();
        }
      });
      langMenuList?.addEventListener("click", (e) => {
        const optBtn = e.target.closest(".lmv2-opt[data-lang-opt]");
        if (!optBtn) return;
        selectLangMenuOption(optBtn.getAttribute("data-lang-opt"));
      });
      langMenuList?.addEventListener("keydown", (e) => {
        const opts = Array.from(langMenuList.querySelectorAll(".lmv2-opt[data-lang-opt]"));
        if (opts.length === 0) return;
        const currentBtn = e.target.closest(".lmv2-opt[data-lang-opt]");
        const idx = Math.max(0, opts.indexOf(currentBtn));
        const moveFocus = (nextIdx) => {
          const clamped = ((nextIdx % opts.length) + opts.length) % opts.length;
          opts.forEach((b, i) => {
            b.tabIndex = i === clamped ? 0 : -1;
          });
          opts[clamped]?.focus();
        };
        if (e.key === "ArrowDown" || e.key === "ArrowRight") {
          e.preventDefault();
          moveFocus(idx + 1);
        } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
          e.preventDefault();
          moveFocus(idx - 1);
        } else if (e.key === "Home") {
          e.preventDefault();
          moveFocus(0);
        } else if (e.key === "End") {
          e.preventDefault();
          moveFocus(opts.length - 1);
        } else if (/^[a-z]$/i.test(e.key) && !e.ctrlKey && !e.metaKey && !e.altKey) {
          const lower = e.key.toLowerCase();
          const matchIdx = opts.findIndex((b) =>
            (b.querySelector(".lmv2-name")?.textContent || "").trim().toLowerCase().startsWith(lower),
          );
          if (matchIdx >= 0) {
            e.preventDefault();
            moveFocus(matchIdx);
          }
        }
      });

      const headerKebabBtn = document.getElementById("header-kebab-btn");
      const headerOptionsMenu = document.getElementById("header-options-menu");
      function setHeaderKebabMenu(open, returnFocus) {
        headerOptionsMenu?.classList.toggle("open", open);
        headerKebabBtn?.setAttribute("aria-expanded", String(open));
        if (!open && returnFocus) headerKebabBtn?.focus();
      }
      headerKebabBtn?.addEventListener("click", (e) => {
        e.stopPropagation();
        setHeaderKebabMenu(!headerOptionsMenu?.classList.contains("open"), false);
      });
      document.getElementById("header-menu-theme-btn")?.addEventListener("click", () => {
        const next = state.theme === "dark" ? "light" : state.theme === "light" ? "high-contrast" : "dark";
        state.themeChosen = true;
        applyTheme(next);
        saveState();
      });
      document.getElementById("header-menu-settings-btn")?.addEventListener("click", () => {
        setHeaderKebabMenu(false, false);
        openSettings(headerKebabBtn);
      });
      document.getElementById("header-menu-clear-btn")?.addEventListener("click", () => {
        setHeaderKebabMenu(false, false);
        if (!state.activeId) return;
        askInPage({
          title: "Clear this conversation?",
          message: "All messages in the current conversation will be removed from this device and from the assistant’s server.",
          confirmLabel: "Clear conversation",
          destructive: true,
        }).then((confirmed) => {
          if (confirmed !== true) return;
          deleteConversations([state.activeId]);
          // The page goes to the chat that has not started. Files that wait there go too.
          dropFiles(null);
          state.activeId = null;
          saveState();
          renderApp();
          input?.focus();
        });
      });
      document.getElementById("header-menu-portal-link")?.addEventListener("click", () => {
        setHeaderKebabMenu(false, false);
      });
      document.addEventListener("click", (e) => {
        if (!e.target.closest("#header-kebab-wrap")) setHeaderKebabMenu(false, false);
      });
      document.getElementById("header-kebab-wrap")?.addEventListener("focusout", (e) => {
        if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) {
          setHeaderKebabMenu(false, false);
        }
      });

      // Offline / Low-Data Network Indicator (FE-G4 & WCAG 2.2 SC 4.1.3: hidden visually when online in standard mode, announced via #chat-announcer on transitions)
      function syncNetworkStatusBadge() {
        const txt = document.getElementById("net-status-text");
        const badge = document.getElementById("net-status-badge");
        if (!txt || !badge) return;
        const offline = navigator.onLine === false;
        const lowData = !offline && state.lowDataMode;
        const nextState = offline ? "offline" : lowData ? "low-data" : "available";
        const uiLoc = LOCALE_UI_STRINGS[state.locale] ? state.locale : "en";
        const dict = LOCALE_UI_STRINGS[uiLoc];
        document.documentElement.setAttribute("data-low-data", String(Boolean(state.lowDataMode)));
        badge.setAttribute("data-connection", nextState);
        badge.classList.toggle("is-hidden", !offline && !lowData);
        const statusMsg = offline
          ? dict.netStatusOffline || "Offline · reconnect to get current guidance"
          : lowData
            ? dict.netStatusLowData || "Low-data mode · online"
            : "";
        txt.textContent = statusMsg;
        if (prevNetConnectionState !== null && prevNetConnectionState !== nextState) {
          announce(statusMsg || dict.netStatusOnline, uiLoc);
        }
        prevNetConnectionState = nextState;
      }
      window.addEventListener("online", syncNetworkStatusBadge);
      window.addEventListener("offline", syncNetworkStatusBadge);
      syncNetworkStatusBadge();

      // Modal stack (FE-G6): the page behind an open dialog is inert, Escape closes the
      // top dialog, and focus returns to the control that opened it.
      const modalStack = [];
      function syncModalInert() {
        shell?.toggleAttribute("inert", modalStack.length > 0);
        modalStack.forEach((entry, i) => entry.backdrop.toggleAttribute("inert", i < modalStack.length - 1));
      }
      function openModal(backdrop, focusTarget, returnFocusEl) {
        if (!backdrop || modalStack.some((entry) => entry.backdrop === backdrop)) return;
        modalStack.push({ backdrop, returnFocusEl: returnFocusEl || document.activeElement, onClose: null });
        backdrop.classList.add("open");
        syncModalInert();
        focusTarget?.focus();
      }
      function closeTopModal() {
        const entry = modalStack.pop();
        if (!entry) return;
        entry.backdrop.classList.remove("open");
        entry.backdrop.removeAttribute("inert");
        syncModalInert();
        entry.onClose?.();
        if (entry.returnFocusEl?.isConnected && !entry.returnFocusEl.closest("[inert]")) entry.returnFocusEl.focus();
      }
      function closeAllModals() {
        while (modalStack.length > 0) closeTopModal();
      }

      // In-page confirmation and rename dialog. Resolves true, the entered text, or null.
      const confirmBackdrop = document.getElementById("confirm-modal-backdrop");
      const confirmField = document.getElementById("confirm-modal-field");
      const confirmInput = document.getElementById("confirm-modal-input");
      const confirmOk = document.getElementById("confirm-modal-ok");
      let resolveConfirm = null;
      function askInPage({ title, message, confirmLabel, value, destructive }) {
        return new Promise((resolve) => {
          const wantsText = typeof value === "string";
          document.getElementById("confirm-modal-title").textContent = title;
          document.getElementById("confirm-modal-message").textContent = message;
          if (confirmOk) {
            confirmOk.textContent = confirmLabel;
            confirmOk.classList.toggle("danger-outline-btn", Boolean(destructive));
          }
          confirmField?.classList.toggle("is-hidden", !wantsText);
          if (confirmInput) confirmInput.value = wantsText ? value : "";
          resolveConfirm = resolve;
          openModal(confirmBackdrop, wantsText ? confirmInput : document.getElementById("confirm-modal-cancel"));
          const entry = modalStack[modalStack.length - 1];
          if (entry?.backdrop === confirmBackdrop) {
            entry.onClose = () => {
              const pending = resolveConfirm;
              resolveConfirm = null;
              pending?.(null);
            };
          }
          if (wantsText) confirmInput?.select();
        });
      }
      document.getElementById("confirm-modal-form")?.addEventListener("submit", (e) => {
        e.preventDefault();
        const pending = resolveConfirm;
        resolveConfirm = null;
        const result = confirmField?.classList.contains("is-hidden") ? true : confirmInput?.value || "";
        closeTopModal();
        pending?.(result);
      });
      document.getElementById("confirm-modal-cancel")?.addEventListener("click", closeTopModal);
      confirmBackdrop?.addEventListener("click", (e) => {
        if (e.target === confirmBackdrop) closeTopModal();
      });

      // ConversationSearch Modal (Ctrl+K — ConversationSearch.tsx pattern)
      const searchBackdrop = document.getElementById("search-modal-backdrop");
      const searchInput = document.getElementById("conv-search-input");
      const searchResults = document.getElementById("conv-search-results");
      let searchActiveIdx = 0;
      function getSearchMatches() {
        const q = (searchInput?.value || "").trim().toLocaleLowerCase();
        return state.conversations.filter((c) => !q || c.title.toLocaleLowerCase().includes(q));
      }
      function selectSearchConversation(convId) {
        if (!convId) return;
        state.activeId = convId;
        closeAllModals();
        renderApp();
        if (window.matchMedia?.("(max-width: 960px)")?.matches) {
          shell?.setAttribute("data-mobile-rail", "closed");
          syncMobileRailA11y(false);
        }
        input?.focus();
      }
      function renderSearchModalList() {
        const q = (searchInput?.value || "").trim().toLocaleLowerCase();
        const matches = getSearchMatches();
        if (searchActiveIdx >= matches.length) searchActiveIdx = 0;
        let html = matches.map((c, idx) =>
          '<button type="button" role="option" id="conv-search-opt-' + idx + '" aria-selected="' + (idx === searchActiveIdx) + '" class="acct-pop-item' + (idx === searchActiveIdx ? " active" : "") + '" data-jump-conv="' + escapeHtml(c.id) + '"><span>' + ICONS.messageSquare + " " + escapeHtml(c.title) + '</span><span class="jump-open-tag">Open</span></button>'
        ).join("");
        if (html) html = '<div id="conv-search-listbox" class="search-listbox" role="listbox" aria-label="Search results">' + html + "</div>";
        searchInput?.setAttribute("aria-expanded", String(matches.length > 0));
        if (matches.length) searchInput?.setAttribute("aria-activedescendant", "conv-search-opt-" + searchActiveIdx);
        else searchInput?.removeAttribute("aria-activedescendant");
        if (!matches.length && q) {
          html = '<p class="rail-empty-hint" role="status">No saved conversations match this search.</p>';
        } else if (!matches.length) {
          html = '<p class="rail-empty-hint" role="status">No saved conversations yet.</p>';
        }
        setSafeHtml(searchResults, html);
        searchResults?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
      }
      function openSearchModal() {
        if (searchInput) searchInput.value = "";
        searchActiveIdx = 0;
        renderSearchModalList();
        openModal(searchBackdrop, searchInput);
      }
      document.getElementById("rail-search-btn")?.addEventListener("click", openSearchModal);
      document.getElementById("close-search-btn")?.addEventListener("click", closeAllModals);
      searchBackdrop?.addEventListener("click", (e) => {
        if (e.target === searchBackdrop) closeAllModals();
      });
      searchInput?.addEventListener("input", () => {
        searchActiveIdx = 0;
        renderSearchModalList();
      });
      searchInput?.addEventListener("keydown", (e) => {
        const matches = getSearchMatches();
        if (!matches.length) return;
        if (e.key === "ArrowDown") {
          e.preventDefault();
          searchActiveIdx = (searchActiveIdx + 1) % matches.length;
          renderSearchModalList();
        } else if (e.key === "ArrowUp") {
          e.preventDefault();
          searchActiveIdx = (searchActiveIdx - 1 + matches.length) % matches.length;
          renderSearchModalList();
        } else if (e.key === "Home") {
          e.preventDefault();
          searchActiveIdx = 0;
          renderSearchModalList();
        } else if (e.key === "End") {
          e.preventDefault();
          searchActiveIdx = matches.length - 1;
          renderSearchModalList();
        } else if (e.key === "Enter") {
          e.preventDefault();
          selectSearchConversation(matches[searchActiveIdx]?.id);
        }
      });
      searchResults?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-jump-conv]");
        if (btn) selectSearchConversation(btn.getAttribute("data-jump-conv"));
      });

      // FE-G6: Interactive 5-Tab SettingsDialog Modal
      const settingsBackdrop = document.getElementById("settings-modal-backdrop");
      const settingsTitleEl = document.getElementById("settings-pane-title");
      const settingsBodyEl = document.getElementById("settings-pane-body");
      const settingsPaneEl = document.getElementById("settings-pane");

      const settingsTablistEl = settingsBackdrop?.querySelector(".settings-tablist");
      const settingsIndicatorEl = document.getElementById("settings-tab-indicator");
      const SETTINGS_TAB_ORDER = ["general", "voice", "profile", "privacy"];

      // The selection pill glides to the selected tab (vertical list on desktop, horizontal row on phones).
      function syncSettingsIndicator(animate) {
        const activeTab = settingsBackdrop?.querySelector('[data-settings-tab][aria-selected="true"]');
        if (!settingsIndicatorEl || !activeTab || activeTab.offsetHeight === 0) return;
        if (settingsTablistEl) {
          settingsTablistEl.setAttribute("aria-orientation", getComputedStyle(settingsTablistEl).flexDirection === "row" ? "horizontal" : "vertical");
        }
        settingsIndicatorEl.classList.toggle("is-instant", !animate);
        settingsIndicatorEl.style.setProperty("--tab-x", activeTab.offsetLeft + "px");
        settingsIndicatorEl.style.setProperty("--tab-y", activeTab.offsetTop + "px");
        settingsIndicatorEl.style.setProperty("--tab-w", activeTab.offsetWidth + "px");
        settingsIndicatorEl.style.setProperty("--tab-h", activeTab.offsetHeight + "px");
        if (!animate) {
          void settingsIndicatorEl.offsetWidth;
          settingsIndicatorEl.classList.remove("is-instant");
        }
      }
      window.addEventListener("resize", () => {
        if (settingsBackdrop?.classList.contains("open")) syncSettingsIndicator(false);
      }, { passive: true });

      function settingsSwitchRow(id, title, description, checked) {
        return '<div class="set-row">' +
          '<div class="set-row-text">' +
            '<span class="set-row-title" id="' + id + '-label">' + escapeHtml(title) + "</span>" +
            '<span class="set-row-desc" id="' + id + '-desc">' + escapeHtml(description) + "</span>" +
          "</div>" +
          '<button type="button" role="switch" class="set-switch" id="' + id + '" aria-checked="' + String(Boolean(checked)) + '" aria-labelledby="' + id + '-label" aria-describedby="' + id + '-desc"></button>' +
        "</div>";
      }
      function settingsChoiceRow(labelId, title, description, choicesHtml, chips) {
        return '<div class="set-row is-stacked">' +
          '<div class="set-row-text">' +
            '<span class="set-row-title" id="' + labelId + '">' + escapeHtml(title) + "</span>" +
            (description ? '<span class="set-row-desc">' + escapeHtml(description) + "</span>" : "") +
          "</div>" +
          '<div class="setv2-segmented' + (chips ? " is-chips" : "") + '" role="radiogroup" aria-labelledby="' + labelId + '">' + choicesHtml + "</div>" +
        "</div>";
      }
      function settingsRadio(attr, value, label, checked) {
        return '<button type="button" role="radio" class="setv2-seg-btn" ' + attr + '="' + escapeHtml(String(value)) + '" aria-checked="' + String(Boolean(checked)) + '">' + escapeHtml(label) + "</button>";
      }

      function renderSettingsTabContent(tabId) {
        const prevTab = state.settingsTab;
        state.settingsTab = tabId || "general";
        document.querySelectorAll("[data-settings-tab]").forEach((btn) => {
          const isAct = btn.getAttribute("data-settings-tab") === state.settingsTab;
          btn.classList.toggle("active", isAct);
          btn.setAttribute("aria-selected", String(isAct));
          btn.tabIndex = isAct ? 0 : -1;
          if (isAct) settingsPaneEl?.setAttribute("aria-labelledby", btn.id);
        });
        // Changing tabs slides the new content in from the direction of travel; re-renders after a toggle stay still.
        if (settingsPaneEl && prevTab && prevTab !== state.settingsTab) {
          settingsPaneEl.dataset.enter = SETTINGS_TAB_ORDER.indexOf(state.settingsTab) > SETTINGS_TAB_ORDER.indexOf(prevTab) ? "down" : "up";
          settingsPaneEl.classList.remove("is-entering");
          void settingsPaneEl.offsetWidth;
          settingsPaneEl.classList.add("is-entering");
          settingsPaneEl.scrollTop = 0;
          settingsBackdrop?.querySelector('[data-settings-tab][aria-selected="true"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
        }
        syncSettingsIndicator(true);
        if (state.settingsTab === "voice") {
          if (settingsTitleEl) settingsTitleEl.textContent = "Voice & speech";
          const pauseOpts = [
            { value: 0, label: "Off" },
            { value: 800, label: "0.8 s" },
            { value: 1200, label: "1.2 s" },
            { value: 2000, label: "2 s" },
          ];
          const spkList = VOICE_SPEAKERS_BY_LOCALE[state.locale] || VOICE_SPEAKERS_BY_LOCALE.en;
          const activeSpk = getActiveVoiceSpeaker(state.locale);
          setSafeHtml(
            settingsBodyEl,
            '<p class="set-intro">' +
              "Voice typing prefers SSRA server speech recognition when online and falls back to your browser's speech recognition (English and Arabic; your browser may process audio outside SSRA) when server speech is offline. Auto-narration uses browser speech synthesis; available voices vary by device." +
            "</p>" +
            '<div class="set-list">' +
              settingsSwitchRow("toggle-narrate-btn", "Auto-narrate replies", "Read each answer aloud when it arrives.", state.autoNarrate) +
              settingsSwitchRow("settings-voice-pace-btn", "Slower speech pace", "Read answers at 0.82x speed.", callSpeechRateSlow) +
              settingsChoiceRow(
                "set-pause-label",
                "Send after a pause",
                "Voice typing sends your message after this much silence.",
                pauseOpts.map((opt) => settingsRadio("data-voice-pause", opt.value, opt.label, voiceSilenceTimeoutMs === opt.value)).join(""),
                false,
              ) +
              settingsChoiceRow(
                "set-speaker-label",
                "Voice (" + state.locale.toUpperCase() + ")",
                "",
                spkList.map((spk) => settingsRadio("data-voice-speaker", spk.id, spk.name + " · " + spk.dialect + " (" + spk.tone + ")", activeSpk.id === spk.id)).join(""),
                true,
              ) +
              '<div class="set-row">' +
                '<div class="set-row-text"><span class="set-row-title">Preview voice</span><span class="set-row-desc">Hear the selected voice read a short sample.</span></div>' +
                '<button type="button" class="set-btn" id="settings-voice-preview-btn">' + ICONS.play + " Play sample</button>" +
              "</div>" +
            "</div>",
          );
        } else if (state.settingsTab === "profile") {
          if (settingsTitleEl) settingsTitleEl.textContent = "Your e-Tax account";
          const activeAuth = readActiveAuthSession();
          const authRowHtml = activeAuth
            ? '<div class="set-row">' +
                '<div class="set-row-text"><span class="set-row-title">' + escapeHtml(activeAuth.displayName) + " (" + escapeHtml(activeAuth.roleLabel) + ')</span><span class="set-row-desc">' + escapeHtml(activeAuth.email) + " · Office: " + escapeHtml(activeAuth.officeCode || "JUBA_HQ") + "</span></div>" +
                (activeAuth.landingPath && activeAuth.landingPath !== "/en"
                  ? '<a class="set-btn" href="' + escapeHtml(activeAuth.landingPath) + '">Open console</a>'
                  : "") +
                '<button type="button" class="set-btn set-btn-danger" id="settings-signout-btn">Sign out</button>' +
              "</div>"
            : '<div class="set-row">' +
                '<div class="set-row-text"><span class="set-row-title">SSRA Assist &amp; Operations Console</span><span class="set-row-desc">Sign in as Administrator, Tax Agent, Forensic Auditor, or Verified Taxpayer.</span></div>' +
                '<a class="set-btn" href="/signin">Sign in</a>' +
                '<a class="set-btn" href="/signup">Register</a>' +
              "</div>";
          setSafeHtml(
            settingsBodyEl,
            '<p class="set-intro">This public chat does not show personal balances, filing records, or taxpayer identity details.</p>' +
            '<div class="set-list">' +
              authRowHtml +
              '<div class="set-row">' +
                '<div class="set-row-text"><span class="set-row-title">Official e-Tax portal</span><span class="set-row-desc">Sign in there for your balances, filings, payments and TIN registration.</span></div>' +
                '<a class="set-btn" href="' + OFFICIAL_PORTAL + '" rel="noopener noreferrer">Open portal ' + ICONS.arrowUpRight + "</a>" +
              "</div>" +
            "</div>",
          );
        } else if (state.settingsTab === "privacy") {
          if (settingsTitleEl) settingsTitleEl.textContent = "Privacy on this device";
          setSafeHtml(
            settingsBodyEl,
            '<p class="set-intro">Only public questions and answers are saved on this device. Numbers that look like a TIN or phone number are hidden before saving. The assistant’s server keeps a temporary copy to follow the conversation. Deleting a conversation deletes both.</p>' +
            '<div class="set-list">' +
              settingsSwitchRow("toggle-history-btn", "Save conversations on this device", "Turn this off on shared devices; conversations then disappear when you close or reload the page.", state.saveHistory) +
              '<div class="set-row is-stacked">' +
                '<div class="set-row-text"><span class="set-row-title">Clear history</span><span class="set-row-desc">Removes every conversation saved on this device and its copy on the server. This cannot be undone.</span></div>' +
                '<button type="button" id="purge-local-btn" class="set-btn set-btn-danger">' + ICONS.trash + " Clear saved conversations on this device</button>" +
              "</div>" +
            "</div>",
          );
        } else {
          if (settingsTitleEl) settingsTitleEl.textContent = "General & theme";
          const activeThemeChoice = state.themeChosen ? state.theme : "system";
          const themeChoices = [["system", "System"], ["light", "Light"], ["dark", "Dark"], ["high-contrast", "High contrast"]];
          setSafeHtml(
            settingsBodyEl,
            '<div class="set-list">' +
              settingsChoiceRow(
                "set-theme-label",
                "Theme",
                "System follows your device setting.",
                themeChoices.map(([value, label]) => settingsRadio("data-theme-choice", value, label, activeThemeChoice === value)).join(""),
                false,
              ) +
              settingsSwitchRow("toggle-lowdata-btn", "2G low-data mode", "Turns off blur, decorative backgrounds and motion so pages load faster on slow networks.", state.lowDataMode) +
            "</div>",
          );
        }
      }

      function openSettings(returnFocusEl) {
        renderSettingsTabContent("general");
        openModal(settingsBackdrop, settingsBackdrop?.querySelector('[data-settings-tab][aria-selected="true"]'), returnFocusEl);
        syncSettingsIndicator(false);
      }

      document.getElementById("rail-signin-btn")?.addEventListener("click", () => {
        const authSess = readActiveAuthSession();
        if (authSess && authSess.landingPath && authSess.landingPath !== "/en") {
          window.location.assign(authSess.landingPath);
          return;
        }
        if (authSess) {
          renderSettingsTabContent("profile");
          openModal(settingsBackdrop, settingsBackdrop?.querySelector('[data-settings-tab][aria-selected="true"]'), document.getElementById("rail-signin-btn"));
          syncSettingsIndicator(false);
          return;
        }
        window.location.assign("/signin");
      });
      document.getElementById("rail-register-btn")?.addEventListener("click", async (e) => {
        const authSess = readActiveAuthSession();
        if (authSess) {
          await clearActiveAuthSession(e.currentTarget);
          return;
        }
        window.location.assign("/signup");
      });

      const openSettingsBtn = document.getElementById("open-settings-btn");
      openSettingsBtn?.addEventListener("click", () => openSettings(openSettingsBtn));
      document.getElementById("close-settings-btn")?.addEventListener("click", closeAllModals);
      // APG tabs: arrow keys, Home and End move and select; only the selected tab is in the Tab order.
      document.querySelector(".settings-tablist")?.addEventListener("keydown", (e) => {
        const tabs = Array.from(document.querySelectorAll("[data-settings-tab]"));
        const current = tabs.indexOf(document.activeElement);
        if (current < 0) return;
        const isRtl = document.documentElement.getAttribute("dir") === "rtl";
        const forward = e.key === "ArrowDown" || e.key === (isRtl ? "ArrowLeft" : "ArrowRight");
        const backward = e.key === "ArrowUp" || e.key === (isRtl ? "ArrowRight" : "ArrowLeft");
        const next = forward
          ? (current + 1) % tabs.length
          : backward
            ? (current - 1 + tabs.length) % tabs.length
            : e.key === "Home"
              ? 0
              : e.key === "End"
                ? tabs.length - 1
                : -1;
        if (next < 0) return;
        e.preventDefault();
        renderSettingsTabContent(tabs[next].getAttribute("data-settings-tab"));
        tabs[next].focus();
      });
      settingsBackdrop?.addEventListener("click", (e) => {
        if (e.target === settingsBackdrop) {
          closeAllModals();
          return;
        }
        const tabBtn = e.target.closest("[data-settings-tab]");
        if (tabBtn) {
          renderSettingsTabContent(tabBtn.getAttribute("data-settings-tab"));
          return;
        }
        const themeChoiceBtn = e.target.closest("[data-theme-choice]");
        if (themeChoiceBtn) {
          const choice = themeChoiceBtn.getAttribute("data-theme-choice") || "system";
          state.themeChosen = choice !== "system";
          applyTheme(choice === "system" ? systemTheme() : choice);
          saveState();
          renderSettingsTabContent("general");
          settingsBackdrop?.querySelector('[data-theme-choice="' + choice + '"]')?.focus();
          return;
        }
        if (e.target.closest("#toggle-lowdata-btn")) {
          state.lowDataMode = !state.lowDataMode;
          saveState();
          syncNetworkStatusBadge();
          renderSettingsTabContent("general");
          document.getElementById("toggle-lowdata-btn")?.focus();
          return;
        }
        if (e.target.closest("#toggle-history-btn")) {
          state.saveHistory = !state.saveHistory;
          saveState();
          renderApp();
          renderSettingsTabContent("privacy");
          document.getElementById("toggle-history-btn")?.focus();
          return;
        }
        if (e.target.closest("#toggle-narrate-btn")) {
          state.autoNarrate = !state.autoNarrate;
          if (!state.autoNarrate) {
            voiceContinuousActive = false;
            stopActiveSpeechRecognition();
            stopAssistantSpeechPlayback();
            syncNarrationBar(false, "");
          }
          saveState();
          syncVoiceModalButtons();
          renderSettingsTabContent("voice");
          document.getElementById("toggle-narrate-btn")?.focus();
          return;
        }
        const pauseBtn = e.target.closest("[data-voice-pause]");
        if (pauseBtn) {
          voiceSilenceTimeoutMs = Number.parseInt(pauseBtn.getAttribute("data-voice-pause") || "1200", 10);
          renderSettingsTabContent("voice");
          settingsBackdrop?.querySelector('[data-voice-pause="' + voiceSilenceTimeoutMs + '"]')?.focus();
          return;
        }
        if (e.target.closest("#settings-voice-pace-btn")) {
          callSpeechRateSlow = !callSpeechRateSlow;
          const paceBtn = document.getElementById("call-pace-btn");
          if (paceBtn) {
            paceBtn.classList.toggle("is-active", callSpeechRateSlow);
            paceBtn.setAttribute("aria-pressed", String(callSpeechRateSlow));
            paceBtn.textContent = callSpeechRateSlow ? "Normal pace" : "Slower pace";
          }
          renderSettingsTabContent("voice");
          document.getElementById("settings-voice-pace-btn")?.focus();
          return;
        }
        const spkBtn = e.target.closest("[data-voice-speaker]");
        if (spkBtn) {
          const spkId = spkBtn.getAttribute("data-voice-speaker") || "";
          const list = VOICE_SPEAKERS_BY_LOCALE[state.locale] || VOICE_SPEAKERS_BY_LOCALE.en;
          if (list[0] && spkId === list[0].id) {
            delete selectedVoiceByLocale[state.locale];
          } else {
            selectedVoiceByLocale[state.locale] = spkId;
          }
          renderSettingsTabContent("voice");
          document.querySelector('[data-voice-speaker="' + spkId + '"]')?.focus();
          return;
        }
        if (e.target.closest("#settings-voice-preview-btn")) {
          const spk = getActiveVoiceSpeaker(state.locale);
          const sample =
            state.locale === "ar"
              ? "مرحبا، أنا " + spk.name + "، مساعد هيئة الإيرادات في جنوب السودان."
              : "Hello, I am " + spk.name + " (" + spk.dialect + ") from SSRA Assist. I can read tax answers aloud.";
          speakAssistantReply(sample);
          return;
        }
        const settingsSignOutBtn = e.target.closest("#settings-signout-btn");
        if (settingsSignOutBtn) {
          clearActiveAuthSession(settingsSignOutBtn).then((ok) => {
            if (ok) renderSettingsTabContent("profile");
          });
          return;
        }
        if (e.target.closest("#purge-local-btn")) {
          askInPage({
            title: "Delete all saved conversations?",
            message: "Every conversation saved on this device will be removed, here and on the assistant’s server. This cannot be undone.",
            confirmLabel: "Delete all",
            destructive: true,
          }).then((confirmed) => {
            if (confirmed !== true) return;
            forgetConversations();
            dispatchSwLogoutPurge();
            saveState();
            renderApp();
            closeAllModals();
            input?.focus();
          });
        }
      });

      function trapModalTabFocus(e, containerEl) {
        if (!containerEl || e.key !== "Tab") return;
        const focusables = Array.from(
          containerEl.querySelectorAll(
            'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }

      window.addEventListener("keydown", (e) => {
        const openModal = modalStack[modalStack.length - 1]?.backdrop || null;
        if (openModal && e.key === "Tab") {
          trapModalTabFocus(e, openModal);
          return;
        }
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
          e.preventDefault();
          if (searchBackdrop?.classList.contains("open")) closeAllModals();
          else if (!openModal) openSearchModal();
        } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "b" && !openModal) {
          e.preventDefault();
          toggleSidebar();
        } else if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "o" && !openModal) {
          e.preventDefault();
          newChatBtnEl?.click();
        } else if (e.key === "Escape") {
          document.documentElement.setAttribute("data-tips-hidden", "");
          if (callLangMenuEl && !callLangMenuEl.classList.contains("is-hidden")) {
            e.preventDefault();
            callLangMenuEl.classList.add("is-hidden");
            callLangChipBtn?.setAttribute("aria-expanded", "false");
            callLangChipBtn?.focus();
          } else if (openModal && openModal === callBackdrop) {
            closeCallDialog();
          } else if (openModal) {
            closeTopModal();
          } else if (headerOptionsMenu?.classList.contains("open")) {
            setHeaderKebabMenu(false, true);
          } else if (shell?.getAttribute("data-mobile-rail") === "open") {
            shell.setAttribute("data-mobile-rail", "closed");
            syncMobileRailA11y(true);
          } else if (activeSpeechRec || voiceContinuousActive) {
            e.preventDefault();
            leaveVoiceMode();
            stopActiveSpeechRecognition();
            stopAssistantSpeechPlayback();
            syncNarrationBar(false, "");
            syncVoiceModalButtons();
            setVoiceStatus("Voice recording cancelled.");
          } else if (assistantCurrentlySpeaking || !narrationBarEl?.classList.contains("is-hidden")) {
            e.preventDefault();
            stopAssistantSpeechPlayback();
            syncNarrationBar(false, "");
            syncComposerRecordingUi();
          }
        }
      });

      const callBackdrop = document.getElementById("call-modal-backdrop");
      const callVoiceStatusEl = document.getElementById("call-voice-status");
      const callReadyText = callVoiceStatusEl?.textContent || "";
      const callListenBtn = document.getElementById("call-listen-btn");
      const callInterruptBtn = document.getElementById("call-interrupt-btn");
      const callStatusPillEl = document.getElementById("call-status-pill");
      const callStatusLabelEl = document.getElementById("call-status-label");
      const callLangChipBtn = document.getElementById("call-lang-chip");
      const callLangChipTextEl = document.getElementById("call-lang-chip-text");
      const callLangMenuEl = document.getElementById("call-lang-menu");
      const callTimerEl = document.getElementById("call-timer");
      const callThreadEl = document.getElementById("call-thread");
      const callJumpBtn = document.getElementById("call-jump-btn");
      const callMuteBtn = document.getElementById("call-mute-btn");
      const callOrbEl = document.getElementById("call-orb");
      const callOfficerBtn = document.getElementById("call-officer-btn");
      const narrationBarEl = document.getElementById("narration-bar");
      const narrationLabelEl = document.getElementById("narration-label");
      const narrationSentenceEl = document.getElementById("narration-sentence");
      const narrationPauseBtn = document.getElementById("narration-pause-btn");
      const narrationStopBtn = document.getElementById("narration-stop-btn");
      const composerRecBarEl = document.getElementById("composer-recording-bar");
      const composerRecCancelBtn = document.getElementById("composer-rec-cancel");
      const composerRecConfirmBtn = document.getElementById("composer-rec-confirm");
      const composerVoiceModeBtn = document.getElementById("composer-voicemode-btn");
      let callMuted = false;
      let callDurationSec = 0;
      let callDurationTimer = null;
      let callPinnedToBottom = true;
      let callLangSource = "auto";
      let narrationPaused = false;

      function formatMmSs(sec) {
        const s = Math.max(0, Math.floor(sec || 0));
        return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
      }

      function syncCallLanguageChipUi() {
        const langName = state.locale === "ar" ? "العربية" : "English";
        const suffix = callLangSource === "chosen" ? " · chosen" : " · auto";
        const label = langName + suffix;
        if (callLangChipTextEl) callLangChipTextEl.textContent = label;
        callLangChipBtn?.setAttribute("aria-label", "Call language: " + label);
        document.querySelectorAll(".call-lang-option[data-call-lang]").forEach((opt) => {
          const isChosen = opt.getAttribute("data-call-lang") === (state.locale === "ar" ? "ar" : "en");
          opt.setAttribute("aria-pressed", String(isChosen));
        });
      }

      function markLanguage(el, lang) {
        el.lang = lang;
        el.dir = lang === "ar" ? "rtl" : "ltr";
      }
      function markEnglish(el) {
        markLanguage(el, "en");
      }
      // The language is given only for a text that is not in the language of the page.
      function appendCallCaption(speaker, text, lang) {
        if (!callThreadEl || !text) return;
        const row = document.createElement("div");
        if (speaker === "caller") {
          row.className = "call-turn call-turn--caller";
          const b = document.createElement("div");
          b.className = "call-bubble";
          b.textContent = text;
          row.appendChild(b);
        } else if (speaker === "system") {
          const p = document.createElement("p");
          p.className = "call-system-note";
          markEnglish(p);
          p.textContent = text;
          callThreadEl.appendChild(p);
        } else {
          row.className = "call-turn call-turn--agent";
          const s = document.createElement("div");
          s.className = "call-say";
          if (lang) markLanguage(s, lang);
          const lines = String(text || "")
            .replace(/(?<=[:.!?؟؛;])\\s+(?=(?:\\((?:\\d{1,2}|[٠-٩]{1,2})\\)|(?:\\d{1,2}|[٠-٩]{1,2})[.)]|(?:Step|الخطوة|Khatwa|Dhöl|Dia|Daket|Di|Yoo)\\s+(?:\\d{1,2}|[٠-٩]{1,2})[:.)])\\s+\\S)/gi, "\\n")
            .split(/\\n+/)
            .map((l) => l.trim())
            .filter(Boolean);
          if (lines.length <= 1) {
            s.textContent = String(text || "").replace(/\\*\\*([^*]+)\\*\\*|__([^_]+)__/g, "$1$2").trim();
          } else {
            let activeOl = null;
            lines.forEach((line) => {
              const stepMatch = /^(?:(?:Step|الخطوة|Khatwa|Dhöl|Dia|Daket|Di|Yoo)\\s+)?(?:\\((\\d{1,2}|[٠-٩]{1,2})\\)|(\\d{1,2}|[٠-٩]{1,2})[:.)])\\s+(.+)$/i.exec(line);
              if (stepMatch) {
                const rawStepNum = stepMatch[1] || stepMatch[2] || "1";
                const stepNum = Number.parseInt(toAsciiSpeechDigits(rawStepNum), 10) || 1;
                if (!activeOl) {
                  activeOl = document.createElement("ol");
                  activeOl.className = "call-say-steps";
                  activeOl.start = stepNum;
                  s.appendChild(activeOl);
                }
                const li = document.createElement("li");
                li.value = stepNum;
                li.textContent = stepMatch[3].replace(/\\*\\*([^*]+)\\*\\*|__([^_]+)__/g, "$1$2").replace(/[;؛]+$/, "").trim();
                activeOl.appendChild(li);
              } else {
                activeOl = null;
                const p = document.createElement("p");
                p.className = "call-say-p";
                p.textContent = line.replace(/\\*\\*([^*]+)\\*\\*|__([^_]+)__/g, "$1$2").trim();
                s.appendChild(p);
              }
            });
          }
          row.appendChild(s);
        }
        if (speaker !== "system") callThreadEl.appendChild(row);
        if (callPinnedToBottom) {
          callThreadEl.scrollTop = callThreadEl.scrollHeight;
          callJumpBtn?.classList.add("is-hidden");
        } else {
          callJumpBtn?.classList.remove("is-hidden");
        }
      }

      callThreadEl?.addEventListener("scroll", () => {
        if (!callThreadEl) return;
        const dist = callThreadEl.scrollHeight - callThreadEl.scrollTop - callThreadEl.clientHeight;
        callPinnedToBottom = dist < 48;
        callJumpBtn?.classList.toggle("is-hidden", callPinnedToBottom);
      });
      callJumpBtn?.addEventListener("click", () => {
        if (!callThreadEl) return;
        callPinnedToBottom = true;
        callThreadEl.scrollTop = callThreadEl.scrollHeight;
        callJumpBtn.classList.add("is-hidden");
      });

      function syncNarrationBar(active, sentenceText) {
        if (!narrationBarEl) return;
        const showVoiceDock = Boolean(voiceContinuousActive) && !callBackdrop?.classList.contains("open");
        narrationBarEl.classList.toggle("is-hidden", !active || showVoiceDock);
        if (!active) {
          narrationPaused = false;
          if (narrationSentenceEl) narrationSentenceEl.textContent = "";
          return;
        }
        if (narrationLabelEl) narrationLabelEl.textContent = narrationPaused ? "Paused" : "Reading aloud";
        if (narrationSentenceEl && typeof sentenceText === "string") narrationSentenceEl.textContent = sentenceText;
        if (narrationPauseBtn) {
          narrationPauseBtn.setAttribute("aria-label", narrationPaused ? "Resume reading" : "Pause reading");
          setSafeHtml(narrationPauseBtn, narrationPaused ? ICONS.play : ICONS.pause);
        }
      }

      function syncComposerRecordingUi() {
        const isListening = Boolean(activeSpeechRec) && !callMuted;
        const isCallOpen = Boolean(callBackdrop?.classList.contains("open"));
        const showDock = Boolean(voiceContinuousActive) && !isCallOpen;
        composerRecBarEl?.classList.toggle("is-hidden", !isListening || showDock);
        form?.classList.toggle("is-recording", isListening && !showDock);
        form?.classList.toggle("is-hidden", showDock);
        if (showDock && narrationBarEl) {
          narrationBarEl.classList.add("is-hidden");
        }
        const dictateBtn = document.getElementById("voice-dictate-btn");
        if (dictateBtn) {
          dictateBtn.classList.toggle("btn-recording", isListening);
          dictateBtn.setAttribute("aria-label", isListening ? "Stop listening" : "Start speaking");
          dictateBtn.setAttribute("data-tip", isListening ? "Stop listening" : "Dictate");
        }
        if (composerRecConfirmBtn) {
          composerRecConfirmBtn.setAttribute(
            "aria-label",
            voiceContinuousActive ? "Send voice recording" : "Stop and insert voice text",
          );
        }
        offerFileQuestions();
        const isThinking = Boolean(activeTurnAbortController);
        const hasTypedText = Boolean(input && input.value.trim().length > 0);
        const showSubmitInPrimarySlot = isThinking || hasTypedText || hasNewFile();
        if (composerVoiceModeBtn) {
          const vmOn = Boolean(voiceContinuousActive);
          composerVoiceModeBtn.classList.toggle("is-hidden", showSubmitInPrimarySlot);
          composerVoiceModeBtn.classList.toggle("is-active", vmOn);
          composerVoiceModeBtn.classList.toggle("is-primary-slot", !showSubmitInPrimarySlot);
          composerVoiceModeBtn.setAttribute("aria-pressed", String(vmOn));
          composerVoiceModeBtn.setAttribute("data-tip", vmOn ? "Exit voice mode" : "Enter voice mode");
          composerVoiceModeBtn.setAttribute(
            "aria-label",
            vmOn ? "Exit voice conversation mode" : "Enter voice conversation mode",
          );
        }
        if (submitBtn) {
          submitBtn.classList.toggle("is-hidden", !showSubmitInPrimarySlot);
          submitBtn.classList.toggle("stop-circle-btn", isThinking);
          submitBtn.type = isThinking ? "button" : "submit";
          submitBtn.setAttribute("aria-label", isThinking ? "Stop generating" : "Send message");
          submitBtn.setAttribute("data-tip", isThinking ? "Stop" : "Send message");
          setSafeHtml(submitBtn, isThinking ? ICONS.stop : ICONS.sendUp);
        }
        const orbMode = assistantCurrentlySpeaking
          ? "speaking"
          : isThinking
            ? "thinking"
            : isListening
              ? "listening"
              : "idle";
        if (callOrbEl) {
          // Playback (speaking) wins ties over thinking and listening so speaker echo never flickers the orb.
          callOrbEl.setAttribute("data-mode", orbMode);
        }
        const voiceDockEl = document.getElementById("voice-mode-dock");
        const voiceDockSrEl = document.getElementById("voice-dock-sr");
        const voiceDockOrbEl = document.getElementById("voice-dock-orb");
        const voiceDockLabelEl = document.getElementById("voice-dock-label");
        const voiceDockDetailEl = document.getElementById("voice-dock-detail");
        const voiceDockPauseBtn = document.getElementById("voice-dock-pause");
        const voiceDockMicOffBtn = document.getElementById("voice-dock-mic-off");
        const voiceDockPrimaryBtn = document.getElementById("voice-dock-primary");
        const voiceDockPrimaryIconEl = document.getElementById("voice-dock-primary-icon");
        if (voiceDockEl) {
          voiceDockEl.classList.toggle("is-hidden", !showDock);
          const dockPhase = assistantCurrentlySpeaking
            ? narrationPaused
              ? "paused"
              : "speaking"
            : isThinking
              ? "thinking"
              : isListening
                ? "listening"
                : "idle";
          voiceDockEl.setAttribute("data-phase", dockPhase);
          voiceDockEl.setAttribute("data-floor", orbMode);
          if (voiceDockOrbEl) {
            voiceDockOrbEl.setAttribute("data-mode", orbMode);
            voiceDockOrbEl.setAttribute("data-state", orbMode);
          }
          const dockLabelText =
            dockPhase === "paused"
              ? "Paused"
              : dockPhase === "speaking"
                ? "Speaking"
                : dockPhase === "thinking"
                  ? "Working on your answer…"
                  : dockPhase === "listening"
                    ? lastHeardVoiceTranscript
                      ? "Hearing you…"
                      : "Listening"
                    : "Tap the mic to talk";
          if (voiceDockLabelEl) {
            voiceDockLabelEl.textContent = dockLabelText;
          }
          if (voiceDockSrEl) {
            // WCAG 2.2 SC 4.1.3 (VoiceModeDock.tsx lines 190-199): never announce while mic is open so screen reader isn't recorded.
            voiceDockSrEl.textContent =
              !showDock || dockPhase === "listening" || dockPhase === "speaking"
                ? ""
                : dockPhase === "thinking"
                  ? "Working on your answer…"
                  : dockLabelText;
          }
          if (voiceDockDetailEl) {
            const isReadingPhase = dockPhase === "speaking" || dockPhase === "paused";
            if (isReadingPhase) {
              voiceDockDetailEl.setAttribute("aria-hidden", "true");
            } else {
              voiceDockDetailEl.removeAttribute("aria-hidden");
            }
            voiceDockDetailEl.textContent =
              isReadingPhase
                ? lastSpokenAssistantText || "Tap the mic to interrupt."
                : (dockPhase === "thinking" || dockPhase === "listening") && lastHeardVoiceTranscript
                  ? 'You said: “' + lastHeardVoiceTranscript + "”"
                  : dockPhase === "idle"
                    ? "Voice mode is on. Replies are read aloud."
                    : voiceSilenceTimeoutMs > 0
                      ? "Go ahead — I’ll send it when you pause."
                      : "Go ahead, then tap the tick to send.";
          }
          voiceDockMicOffBtn?.classList.toggle("is-hidden", dockPhase !== "listening");
          if (voiceDockPauseBtn) {
            const canPause = dockPhase === "speaking" || dockPhase === "paused";
            voiceDockPauseBtn.classList.toggle("is-hidden", !canPause);
            voiceDockPauseBtn.setAttribute("aria-label", narrationPaused ? "Resume reading" : "Pause reading");
            setSafeHtml(voiceDockPauseBtn, narrationPaused ? ICONS.play : ICONS.pause);
          }
          if (voiceDockPrimaryBtn) {
            const action =
              dockPhase === "listening"
                ? "send"
                : dockPhase === "thinking"
                  ? "stop"
                  : dockPhase === "speaking" || dockPhase === "paused"
                    ? "interrupt"
                    : "talk";
            const actionLabel =
              action === "send"
                ? "Send now"
                : action === "stop"
                  ? "Stop"
                  : action === "interrupt"
                    ? "Interrupt and talk"
                    : "Start talking";
            voiceDockPrimaryBtn.setAttribute("data-action", action);
            voiceDockPrimaryBtn.setAttribute("aria-label", actionLabel);
            voiceDockPrimaryBtn.setAttribute("data-tip", actionLabel);
            setSafeHtml(
              voiceDockPrimaryIconEl || voiceDockPrimaryBtn,
              action === "send" ? ICONS.check : action === "stop" ? ICONS.stop : ICONS.mic,
            );
          }
        }
        if (isCallOpen && callStatusPillEl && callStatusLabelEl) {
          const curStatus = callStatusPillEl.getAttribute("data-status");
          if (voiceContinuousActive || assistantCurrentlySpeaking || isThinking || isListening) {
            if (curStatus !== "transferring") {
              callStatusPillEl.setAttribute("data-status", "ai");
              callStatusLabelEl.textContent = assistantCurrentlySpeaking
                ? "Speaking · Automated AI"
                : isThinking
                  ? "Thinking · Automated AI"
                  : isListening
                    ? "Listening · Automated AI"
                    : "Connected · Automated AI";
            }
          } else if (curStatus !== "transferring" && curStatus !== "ended") {
            callStatusPillEl.setAttribute("data-status", "consent");
            callStatusLabelEl.textContent = "AI Receptionist · Automated";
          }
        }
      }

      let voiceStatusSeq = 0;

      function setVoiceStatus(message, lang = "en") {
        voiceStatusSeq += 1;
        for (const el of [callVoiceStatusEl, hintEl]) {
          if (!el) continue;
          el.textContent = message;
          if (lang === "en") continue;
          // The status lines are marked as English, so a translation brings its own language.
          const part = document.createElement("span");
          markLanguage(part, lang);
          part.textContent = message;
          el.replaceChildren(part);
        }
        syncComposerRecordingUi();
      }

      function syncVoiceModalButtons() {
        syncCallLanguageChipUi();
        syncComposerRecordingUi();
        const isCallOpen = Boolean(callBackdrop?.classList.contains("open"));
        if (voiceContinuousActive && isCallOpen && !callDurationTimer) {
          callDurationSec = 0;
          if (callTimerEl) callTimerEl.textContent = "00:00";
          callDurationTimer = window.setInterval(() => {
            callDurationSec += 1;
            if (callTimerEl) callTimerEl.textContent = formatMmSs(callDurationSec);
          }, 1000);
        } else if ((!voiceContinuousActive || !isCallOpen) && callDurationTimer) {
          window.clearInterval(callDurationTimer);
          callDurationTimer = null;
        }
        if (!callListenBtn) return;
        if (voiceContinuousActive && isCallOpen) {
          callListenBtn.setAttribute("aria-pressed", "true");
          setSafeHtml(callListenBtn, ICONS.stop + " Stop voice conversation");
        } else {
          callListenBtn.setAttribute("aria-pressed", "false");
          setSafeHtml(callListenBtn, ICONS.mic + " Start voice conversation");
        }
      }

      function scheduleNextVoiceTurnListen() {
        if (!voiceContinuousActive || callMuted) return;
        if (postTtsResumeTimer) window.clearTimeout(postTtsResumeTimer);
        postTtsResumeTimer = window.setTimeout(() => {
          postTtsResumeTimer = null;
          if (voiceContinuousActive && !callMuted && !assistantCurrentlySpeaking && !activeTurnAbortController) {
            startVoiceRecognition({ continuousLoop: true });
          }
        }, POST_TTS_ECHO_COOLDOWN_MS);
      }

      /** A voice that speaks without sending the text to a service on the internet, if there is one. */
      function voiceOnThisDevice(lang) {
        return window.speechSynthesis.getVoices?.().find(
          (voice) => voice.localService && (!lang || voice.lang.toLowerCase().startsWith(lang.slice(0, 2).toLowerCase())),
        );
      }

      /** Reads a reply aloud. What a file says is read only by a voice of this device. */
      function speakAssistantReply(text, { withoutFile } = {}) {
        if (!("speechSynthesis" in window)) return;
        const ownVoice = withoutFile === undefined ? undefined : voiceOnThisDevice(speechUtterance("").lang);
        const replyText = withoutFile === undefined || ownVoice ? text : withoutFile;
        // Pause SpeechRecognition before TTS begins so the mic never records the assistant's own voice.
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
        if (window.speechSynthesis.paused) {
          window.speechSynthesis.resume();
        }
        const u = speechUtterance(replyText);
        if (ownVoice) u.voice = ownVoice;
        activeUtterance = u;
        lastSpokenAssistantText = cleanTextForSpeech(replyText);
        lastSpokenWithoutFile = ownVoice ? withoutFile : undefined;
        assistantCurrentlySpeaking = true;
        narrationPaused = false;
        syncNarrationBar(true, lastSpokenAssistantText);
        syncComposerRecordingUi();
        if (voiceContinuousActive) {
          setVoiceStatus("Speaking answer… tap Interrupt & speak at any time to ask a follow-up.");
        }
        // Keep Chromium speechSynthesis awake across long answers (>15s).
        u.onstart = () => {
          if (activeUtterance !== u) return;
          if (ttsKeepAliveTimer) window.clearInterval(ttsKeepAliveTimer);
          ttsKeepAliveTimer = window.setInterval(() => {
            if (window.speechSynthesis.speaking && !window.speechSynthesis.paused) {
              window.speechSynthesis.pause();
              window.speechSynthesis.resume();
            }
          }, 10000);
        };
        const onSpeechDone = () => {
          if (activeUtterance !== u) return;
          activeUtterance = null;
          if (ttsKeepAliveTimer) {
            window.clearInterval(ttsKeepAliveTimer);
            ttsKeepAliveTimer = null;
          }
          assistantCurrentlySpeaking = false;
          lastTtsEndedAtMs = Date.now();
          document.querySelectorAll("[data-speak]").forEach((btn) => {
            setSafeHtml(btn, ICONS.speaker + " Listen");
          });
          syncNarrationBar(false, "");
          syncComposerRecordingUi();
          if (voiceContinuousActive && !callMuted) {
            setVoiceStatus("Answer finished. Listening for your next question…");
            scheduleNextVoiceTurnListen();
          }
        };
        let speechStarted = false;
        const speechStartWatchdog = window.setTimeout(() => {
          if (activeUtterance === u && !speechStarted && !window.speechSynthesis.speaking) {
            onSpeechDone();
          }
        }, 1500);
        const origOnStart = u.onstart;
        u.onstart = () => {
          speechStarted = true;
          window.clearTimeout(speechStartWatchdog);
          if (origOnStart) origOnStart();
        };
        u.onend = () => {
          window.clearTimeout(speechStartWatchdog);
          onSpeechDone();
        };
        u.onerror = () => {
          window.clearTimeout(speechStartWatchdog);
          onSpeechDone();
        };
        window.speechSynthesis.speak(u);
      }

      narrationPauseBtn?.addEventListener("click", () => {
        if (!("speechSynthesis" in window) || !assistantCurrentlySpeaking) return;
        if (narrationPaused) {
          window.speechSynthesis.resume();
          narrationPaused = false;
        } else {
          window.speechSynthesis.pause();
          narrationPaused = true;
        }
        syncNarrationBar(true, lastSpokenAssistantText);
      });
      narrationStopBtn?.addEventListener("click", () => {
        stopAssistantSpeechPlayback();
        syncNarrationBar(false, "");
        syncComposerRecordingUi();
      });

      composerRecCancelBtn?.addEventListener("click", () => {
        leaveVoiceMode();
        lastHeardVoiceTranscript = "";
        const recTextEl = document.getElementById("composer-rec-text");
        if (recTextEl) recTextEl.textContent = "Listening…";
        stopActiveSpeechRecognition();
        syncVoiceModalButtons();
        setVoiceStatus("Voice recording cancelled.");
      });
      composerRecConfirmBtn?.addEventListener("click", () => {
        const recTextEl = document.getElementById("composer-rec-text");
        if (recTextEl) recTextEl.textContent = "Listening…";
        if (!voiceContinuousActive) {
          if (lastHeardVoiceTranscript.trim()) {
            stopActiveSpeechRecognition();
            if (input && !input.value.includes(lastHeardVoiceTranscript.trim())) {
              input.value = joinDictatedText(input.value, lastHeardVoiceTranscript);
              syncComposerRows();
            }
            lastHeardVoiceTranscript = "";
            syncComposerRecordingUi();
            input?.focus();
            setVoiceStatus("Voice text added. Check it before you send.");
            return;
          }
          if (activeSpeechRec) {
            try {
              activeSpeechRec.stop();
            } catch {
              stopActiveSpeechRecognition();
              syncComposerRecordingUi();
            }
            return;
          }
          syncComposerRecordingUi();
          input?.focus();
          return;
        }
        if (activeSpeechRec) {
          if (activeSpeechRec.submitsOnStop) {
            try {
              activeSpeechRec.stop();
            } catch {
              stopActiveSpeechRecognition();
              syncComposerRecordingUi();
            }
            return;
          }
          stopActiveSpeechRecognition();
        }
        syncComposerRecordingUi();
        const candidate = (input && input.value.trim()) || lastHeardVoiceTranscript.trim();
        if (candidate) {
          if (input) {
            input.value = "";
            input.rows = 1;
          }
          lastHeardVoiceTranscript = "";
          sendTurn(candidate, { fromVoiceLoop: true, spoken: true });
        }
      });
      composerVoiceModeBtn?.addEventListener("click", () => {
        const nextMode = !voiceContinuousActive;
        state.autoNarrate = nextMode;
        saveState();
        if (!nextMode) {
          voiceContinuousActive = false;
          if (activeTurnAbortController) activeTurnAbortController.abort();
          stopActiveSpeechRecognition();
          stopAssistantSpeechPlayback();
          syncNarrationBar(false, "");
          syncVoiceModalButtons();
          setVoiceStatus("Voice conversation mode off.");
          return;
        }
        voiceConsecutiveEmptyRetries = 0;
        startVoiceRecognition({ continuousLoop: true });
        window.requestAnimationFrame(() => {
          document.getElementById("voice-dock-primary")?.focus({ preventScroll: true });
        });
      });

      document.getElementById("voice-dock-end")?.addEventListener("click", () => {
        const dockHadFocus = Boolean(document.activeElement?.closest("#voice-mode-dock"));
        voiceContinuousActive = false;
        state.autoNarrate = false;
        saveState();
        if (activeTurnAbortController) activeTurnAbortController.abort();
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
        syncNarrationBar(false, "");
        syncVoiceModalButtons();
        setVoiceStatus("Voice conversation mode off.");
        if (dockHadFocus) {
          window.requestAnimationFrame(() => input?.focus());
        }
      });
      document.getElementById("voice-dock-mic-off")?.addEventListener("click", () => {
        lastHeardVoiceTranscript = "";
        stopActiveSpeechRecognition();
        syncComposerRecordingUi();
      });
      document.getElementById("voice-dock-pause")?.addEventListener("click", () => {
        narrationPauseBtn?.click();
        syncComposerRecordingUi();
      });
      document.getElementById("voice-dock-primary")?.addEventListener("click", () => {
        const act = document.getElementById("voice-dock-primary")?.getAttribute("data-action");
        if (act === "send") {
          composerRecConfirmBtn?.click();
        } else if (act === "stop") {
          if (activeTurnAbortController) activeTurnAbortController.abort();
          syncComposerRecordingUi();
        } else {
          stopAssistantSpeechPlayback();
          startVoiceRecognition({ continuousLoop: true });
        }
      });

      callLangChipBtn?.addEventListener("click", () => {
        const isOpen = !callLangMenuEl?.classList.contains("is-hidden");
        callLangMenuEl?.classList.toggle("is-hidden", isOpen);
        callLangChipBtn.setAttribute("aria-expanded", String(!isOpen));
      });
      document.addEventListener("click", (e) => {
        if (!callLangMenuEl || callLangMenuEl.classList.contains("is-hidden")) return;
        const target = e.target;
        if (target instanceof Element && !target.closest(".call-lang")) {
          callLangMenuEl.classList.add("is-hidden");
          callLangChipBtn?.setAttribute("aria-expanded", "false");
        }
      });
      document.querySelector(".call-controls-strip")?.addEventListener("keydown", (e) => {
        const items = Array.from(e.currentTarget.querySelectorAll("button:not(.is-hidden):not([disabled])"));
        const current = items.indexOf(document.activeElement);
        if (current < 0 || !items.length) return;
        const isRtl = document.documentElement.getAttribute("dir") === "rtl";
        const fwd = e.key === (isRtl ? "ArrowLeft" : "ArrowRight");
        const back = e.key === (isRtl ? "ArrowRight" : "ArrowLeft");
        const next = fwd
          ? (current + 1) % items.length
          : back
            ? (current - 1 + items.length) % items.length
            : e.key === "Home"
              ? 0
              : e.key === "End"
                ? items.length - 1
                : -1;
        if (next < 0) return;
        e.preventDefault();
        items[next]?.focus();
      });
      document.querySelectorAll(".call-lang-option[data-call-lang]").forEach((opt) => {
        opt.addEventListener("click", () => {
          const chosenLang = opt.getAttribute("data-call-lang") || "en";
          callLangSource = "chosen";
          state.localeExplicit = true;
          applyLocaleStrings(chosenLang);
          saveState();
          callLangMenuEl?.classList.add("is-hidden");
          callLangChipBtn?.setAttribute("aria-expanded", "false");
          syncCallLanguageChipUi();
        });
      });

      callMuteBtn?.addEventListener("click", () => {
        callMuted = !callMuted;
        callMuteBtn.classList.toggle("call-ctl--muted", callMuted);
        callMuteBtn.setAttribute("aria-pressed", String(callMuted));
        callMuteBtn.setAttribute("aria-label", callMuted ? "Unmute microphone" : "Mute microphone");
        setSafeHtml(callMuteBtn, callMuted ? ICONS.micOff : ICONS.mic);
        if (callMuted) {
          stopActiveSpeechRecognition();
          setVoiceStatus("Microphone muted. Tap Unmute microphone to continue speaking.");
        } else if (voiceContinuousActive && !assistantCurrentlySpeaking) {
          startVoiceRecognition({ continuousLoop: true });
        } else {
          syncComposerRecordingUi();
        }
      });

      const callHangupBtn = document.getElementById("call-hangup-btn");

      function resetOfficerBtnUi() {
        if (!callOfficerBtn) return;
        callOfficerBtn.setAttribute("aria-label", "How to contact SSRA");
        callOfficerBtn.setAttribute("title", "How to contact SSRA");
        setSafeHtml(callOfficerBtn, ICONS.user);
      }

      function endCall(statusText, caption) {
        endVoiceTurn();
        resetOfficerBtnUi();
        document.getElementById("call-text-form")?.classList.add("is-hidden");
        const toggleBtn = document.getElementById("call-type-toggle-btn");
        toggleBtn?.classList.remove("is-active");
        toggleBtn?.setAttribute("aria-expanded", "false");
        if (callStatusPillEl) callStatusPillEl.setAttribute("data-status", "ended");
        if (callStatusLabelEl) callStatusLabelEl.textContent = statusText;
        appendCallCaption("system", caption);
        syncVoiceModalButtons();
        setVoiceStatus("Call ended. Tap Start voice conversation to begin a new session.");
      }

      callOfficerBtn?.addEventListener("click", () => {
        const curStatus = callStatusPillEl?.getAttribute("data-status");
        if (curStatus === "transferring") {
          // CallScreen.tsx requestCallback parity: one button changes its job when the wait starts.
          endCall(
            "Call ended · How to contact SSRA",
            "An SSRA officer has to handle this. This assistant cannot pass your request to an officer yet. Please contact SSRA yourself through https://etax.nra.gov.ss/.",
          );
          return;
        }
        if (activeTurnAbortController) {
          tellStillAnswering("Ask how to contact SSRA when it arrives.");
          return;
        }
        if (callStatusPillEl) callStatusPillEl.setAttribute("data-status", "transferring");
        if (callStatusLabelEl) callStatusLabelEl.textContent = "How to contact SSRA";
        callOfficerBtn.setAttribute("aria-label", "End call and show how to contact SSRA");
        callOfficerBtn.setAttribute("title", "End call and show how to contact SSRA");
        setSafeHtml(callOfficerBtn, ICONS.phone);
        appendCallCaption(
          "system",
          "An SSRA officer has to handle this. This assistant cannot pass your request to an officer yet. Please contact SSRA yourself through https://etax.nra.gov.ss/.",
        );
        sendTurn("How to contact SSRA", { fromVoiceLoop: voiceContinuousActive, withoutFiles: true });
      });

      callHangupBtn?.addEventListener("click", () => {
        endCall("Call ended", "Thank you for calling SSRA Assist.");
      });

      const callRepeatBtn = document.getElementById("call-repeat-btn");
      const callMoreDetailBtn = document.getElementById("call-more-detail-btn");
      const callPaceBtn = document.getElementById("call-pace-btn");
      const callTypeToggleBtn = document.getElementById("call-type-toggle-btn");
      const callTextForm = document.getElementById("call-text-form");
      const callTextInput = document.getElementById("call-text-input");

      function openCallTextFallback(statusMessage) {
        if (callBackdrop?.classList.contains("open") && callTextForm) {
          callTextForm.classList.remove("is-hidden");
          callTypeToggleBtn?.classList.add("is-active");
          callTypeToggleBtn?.setAttribute("aria-expanded", "true");
          window.requestAnimationFrame(() => callTextInput?.focus());
        }
        if (statusMessage) setVoiceStatus(statusMessage);
      }

      callRepeatBtn?.addEventListener("click", () => {
        if (!lastSpokenAssistantText || callStatusPillEl?.getAttribute("data-status") === "ended") return;
        voiceTurnEpoch += 1;
        if (activeTurnAbortController) activeTurnAbortController.abort();
        appendCallCaption("system", "Repeating last answer…");
        speakAssistantReply(lastSpokenAssistantText, { withoutFile: lastSpokenWithoutFile });
      });

      callMoreDetailBtn?.addEventListener("click", () => {
        if (callStatusPillEl?.getAttribute("data-status") === "ended") return;
        if (activeTurnAbortController) {
          tellStillAnswering("Ask for more detail when it arrives.");
          return;
        }
        sendTurn("Please provide more detail on the previous answer.", {
          fromVoiceLoop: voiceContinuousActive,
        });
      });

      callPaceBtn?.addEventListener("click", () => {
        callSpeechRateSlow = !callSpeechRateSlow;
        callPaceBtn.classList.toggle("is-active", callSpeechRateSlow);
        callPaceBtn.setAttribute("aria-pressed", String(callSpeechRateSlow));
        callPaceBtn.textContent = callSpeechRateSlow ? "Normal pace" : "Slower pace";
        setVoiceStatus(
          callSpeechRateSlow
            ? "Speech pace set to slower (0.82x)."
            : "Speech pace set to normal (1.0x).",
        );
      });

      callTypeToggleBtn?.addEventListener("click", () => {
        const isOpen = !callTextForm?.classList.contains("is-hidden");
        callTextForm?.classList.toggle("is-hidden", isOpen);
        callTypeToggleBtn.classList.toggle("is-active", !isOpen);
        callTypeToggleBtn.setAttribute("aria-expanded", String(!isOpen));
        if (!isOpen) {
          callTextInput?.focus();
        }
      });

      callTextForm?.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          e.preventDefault();
          callTextForm.classList.add("is-hidden");
          callTypeToggleBtn?.classList.remove("is-active");
          callTypeToggleBtn?.setAttribute("aria-expanded", "false");
          callTypeToggleBtn?.focus();
        }
      });

      callTextForm?.addEventListener("submit", (e) => {
        e.preventDefault();
        const val = (callTextInput?.value || "").trim();
        if (!val) return;
        if (activeTurnAbortController) {
          tellStillAnswering("Your question is still in the box. Send it when the answer arrives.");
          return;
        }
        if (callTextInput) callTextInput.value = "";
        callTextForm.classList.add("is-hidden");
        callTypeToggleBtn?.classList.remove("is-active");
        callTypeToggleBtn?.setAttribute("aria-expanded", "false");
        callTypeToggleBtn?.focus();
        sendTurn(val, { fromVoiceLoop: true });
      });

      const SPOKEN_REPEAT_RE = /\\b(?:repeat\\s+that|say\\s+that\\s+again|could\\s+you\\s+repeat|pardon\\s+me|what\\s+did\\s+you\\s+say|أعد\\s+ذلك|ممكن\\s+تعيد)\\b/i;
      const SPOKEN_SLOW_RE = /\\b(?:speak\\s+slower|more\\s+slowly|talk\\s+slower|slow\\s+down|تحدث\\s+ببطء|تكلم\\s+ببطء)\\b/i;
      const SPOKEN_NORMAL_RE = /\\b(?:speak\\s+(?:normally|faster)|normal\\s+(?:speed|pace)|regular\\s+(?:speed|pace)|talk\\s+faster|سرعة\\s+عادية)\\b/i;
      const SPOKEN_MORE_RE = /\\b(?:tell\\s+me\\s+more|more\\s+detail|تفاصيل\\s+أكثر)\\b/i;
      const SPOKEN_HANGUP_RE = /\\b(?:hang\\s+up|end\\s+(?:the\\s+)?call|disconnect|good[\\s-]?bye|مع\\s+السلامة|أنهي\\s+المكالمة)\\b/i;
      const SPOKEN_DONE_RE = /^[\\s,!.?]*(?:(?:ok|okay|thanks|thank\\s+you|alright|great|no)[\\s,!.?]+)?(?:that'?s\\s+all|that\\s+is\\s+all|good[\\s-]?bye|bye\\s+bye|bye|i'?m\\s+done)(?:[\\s,!.?]+(?:for\\s+(?:now|today)|thank\\s+you|thanks|bye))?[\\s,!.?]*$/i;

      function handleSpokenCallControl(transcript) {
        const clean = String(transcript || "").trim();
        if (!clean) return false;
        const wordCount = clean.split(/\\s+/).filter(Boolean).length;
        if (SPOKEN_DONE_RE.test(clean) || (wordCount <= 8 && SPOKEN_HANGUP_RE.test(clean))) {
          appendCallCaption("caller", clean);
          callHangupBtn?.click();
          return true;
        }
        if (wordCount > 8) return false;
        if (SPOKEN_REPEAT_RE.test(clean) && lastSpokenAssistantText) {
          appendCallCaption("caller", clean);
          callRepeatBtn?.click();
          return true;
        }
        if (SPOKEN_MORE_RE.test(clean) && lastSpokenAssistantText) {
          appendCallCaption("caller", clean);
          callMoreDetailBtn?.click();
          return true;
        }
        if (SPOKEN_SLOW_RE.test(clean)) {
          appendCallCaption("caller", clean);
          if (!callSpeechRateSlow) callPaceBtn?.click();
          speakAssistantReply("Okay, I will speak more slowly.");
          return true;
        }
        if (SPOKEN_NORMAL_RE.test(clean)) {
          appendCallCaption("caller", clean);
          if (callSpeechRateSlow) callPaceBtn?.click();
          speakAssistantReply("Okay, I will speak at a normal pace.");
          return true;
        }
        return false;
      }

      window.addEventListener("pagehide", () => {
        voiceContinuousActive = false;
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
      });

      function refreshServerVoiceStatus() {
        if (navigator.onLine === false) {
          serverVoiceSttCheckedAtMs = 0;
          serverVoiceSttAvailable = false;
          return Promise.resolve(null);
        }
        if (serverVoiceStatusPromise) return serverVoiceStatusPromise;
        serverVoiceStatusPromise = fetch("/api/voice/status", {
          headers: { Accept: "application/json" },
          signal: AbortSignal.timeout(4000),
        })
          .then((r) => (r.ok ? r.json() : null))
          .then((vs) => {
            serverVoiceSttCheckedAtMs = Date.now();
            serverVoiceSttAvailable = Boolean(vs?.speech_engines?.stt?.available);
            return vs;
          })
          .catch(() => {
            serverVoiceSttCheckedAtMs = Date.now();
            serverVoiceSttAvailable = false;
            return null;
          })
          .finally(() => {
            serverVoiceStatusPromise = null;
          });
        return serverVoiceStatusPromise;
      }

      async function blobToBase64(blob) {
        const bytes = new Uint8Array(await blob.arrayBuffer());
        let binary = "";
        const chunk = 0x8000;
        for (let i = 0; i < bytes.length; i += chunk) {
          binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
        }
        return btoa(binary);
      }

      function deliverVoiceTranscript(transcript, { continuousLoop, disclosure }) {
        const clean = String(transcript || "").trim();
        if (!clean) return false;
        const elapsedSinceTts = assistantCurrentlySpeaking ? 0 : Date.now() - lastTtsEndedAtMs;
        if (isLikelyAssistantEcho(clean, lastSpokenAssistantText, elapsedSinceTts)) {
          setVoiceStatus("Ignored speaker echo. Listening for your question…");
          return false;
        }
        if (assistantCurrentlySpeaking && isBackchannelUtterance(clean)) {
          return false;
        }
        voiceConsecutiveEmptyRetries = 0;
        const recTextEl = document.getElementById("composer-rec-text");
        if (recTextEl) recTextEl.textContent = "Listening…";
        const suffix = disclosure ? " (" + disclosure + ")" : "";
        if (continuousLoop && voiceContinuousActive) {
          if (handleSpokenCallControl(clean)) {
            return true;
          }
          if (voiceSilenceTimeoutMs === 0) {
            if (input) {
              input.value = joinDictatedText(input.value, clean);
              syncComposerRows();
            }
            setVoiceStatus("Voice text ready. Tap Send to submit." + suffix);
            return true;
          }
          setVoiceStatus('Heard: "' + clean + '" — preparing answer…' + suffix);
          sendTurn(clean, { fromVoiceLoop: true, spoken: true });
          return true;
        }
        if (continuousLoop) return false;
        stopActiveSpeechRecognition();
        if (input) {
          input.value = joinDictatedText(input.value, clean);
          syncComposerRows();
          input.focus();
        }
        lastHeardVoiceTranscript = "";
        setVoiceStatus("Voice text added. Check it before you send." + suffix);
        return true;
      }

      function startSovereignVoiceRecording(continuousLoop) {
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
        if (callStatusPillEl?.getAttribute("data-status") === "ended") {
          resetOfficerBtnUi();
          callStatusPillEl.setAttribute("data-status", "ai");
        }
        voiceContinuousActive = continuousLoop;
        let cancelled = false;
        let stopRequested = false;
        let stopBeforeReady = false;
        let mediaStream = null;
        let recorder = null;
        let autoStopTimer = null;
        let asrAbortController = null;
        const captureEpoch = voiceTurnEpoch;
        const chunks = [];
        const startedAtMs = Date.now();
        const releaseTracks = () => {
          if (autoStopTimer) {
            window.clearTimeout(autoStopTimer);
            autoStopTimer = null;
          }
          if (mediaStream) {
            for (const track of mediaStream.getTracks()) {
              try {
                track.stop();
              } catch {}
            }
            mediaStream = null;
          }
        };
        const handle = {
          submitsOnStop: true,
          cancel() {
            cancelled = true;
            if (asrAbortController) {
              try {
                asrAbortController.abort();
              } catch {}
              asrAbortController = null;
            }
            if (recorder && recorder.state !== "inactive") {
              try {
                recorder.stop();
              } catch {}
            }
            releaseTracks();
          },
          stop() {
            if (stopRequested) return;
            stopRequested = true;
            if (autoStopTimer) {
              window.clearTimeout(autoStopTimer);
              autoStopTimer = null;
            }
            if (!recorder) {
              stopBeforeReady = true;
              cancelled = true;
              if (activeSpeechRec === handle) activeSpeechRec = null;
              syncComposerRecordingUi();
              setVoiceStatus("No audio captured. Tap the microphone or type your question.");
              return;
            }
            if (recorder.state !== "inactive") {
              try {
                recorder.stop();
              } catch {
                releaseTracks();
                if (activeSpeechRec === handle) activeSpeechRec = null;
                syncComposerRecordingUi();
              }
            }
          },
        };
        activeSpeechRec = handle;
        lastHeardVoiceTranscript = "";
        lastMicStartAtMs = startedAtMs;
        syncVoiceModalButtons();
        const recTextEl = document.getElementById("composer-rec-text");
        if (recTextEl) recTextEl.textContent = "Listening (SSRA server ASR)…";
        setVoiceStatus(
          continuousLoop
            ? "Listening via SSRA server speech recognition… speak your question."
            : "Listening via SSRA server speech recognition… tap confirm when finished.",
        );
        navigator.mediaDevices
          .getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } })
          .then((stream) => {
            if (cancelled || stopBeforeReady || activeSpeechRec !== handle || captureEpoch !== voiceTurnEpoch) {
              for (const track of stream.getTracks()) {
                try {
                  track.stop();
                } catch {}
              }
              return;
            }
            mediaStream = stream;
            const preferredMime =
              typeof MediaRecorder.isTypeSupported === "function" && MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
                ? "audio/webm;codecs=opus"
                : "";
            recorder = preferredMime ? new MediaRecorder(stream, { mimeType: preferredMime }) : new MediaRecorder(stream);
            recorder.ondataavailable = (ev) => {
              if (ev?.data && ev.data.size > 0) chunks.push(ev.data);
            };
            recorder.onerror = () => {
              releaseTracks();
              if (activeSpeechRec === handle) activeSpeechRec = null;
              voiceContinuousActive = false;
              syncVoiceModalButtons();
              setVoiceStatus("Voice capture failed. Type your question instead.");
            };
            recorder.onstop = async () => {
              releaseTracks();
              let switchedToBrowserFallback = false;
              const fallbackFromServerAsrFailure = (failMsg) => {
                serverVoiceSttAvailable = false;
                serverVoiceSttCheckedAtMs = Date.now();
                const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
                if (SR && (state.locale === "en" || state.locale === "ar" || state.locale === "pga")) {
                  if (activeSpeechRec === handle) activeSpeechRec = null;
                  switchedToBrowserFallback = true;
                  setVoiceStatus(
                    "Server speech recognition is unavailable; switching to browser speech recognition (your browser may process audio outside SSRA).",
                  );
                  startBrowserVoiceRecognition(continuousLoop && voiceContinuousActive);
                  return;
                }
                voiceContinuousActive = false;
                syncVoiceModalButtons();
                setVoiceStatus(failMsg);
              };
              try {
                if (cancelled || captureEpoch !== voiceTurnEpoch) return;
                const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
                if (blob.size === 0 || blob.size > 2_000_000) {
                  voiceContinuousActive = false;
                  syncVoiceModalButtons();
                  setVoiceStatus(
                    blob.size > 2_000_000
                      ? "Recording exceeded the 2 MB upload limit. Please speak a shorter question."
                      : "No audio captured. Tap the microphone or type your question.",
                  );
                  return;
                }
                if (recTextEl) recTextEl.textContent = "Transcribing…";
                setVoiceStatus("Transcribing via SSRA server speech recognition…");
                const audioBase64 = await blobToBase64(blob);
                if (cancelled || captureEpoch !== voiceTurnEpoch) return;
                const durationSeconds = Math.max(0.5, Math.min(60, (Date.now() - startedAtMs) / 1000));
                asrAbortController = new AbortController();
                const asrTimeoutId = window.setTimeout(() => asrAbortController?.abort(), 45_000);
                let resp;
                let data = null;
                try {
                  resp = await fetch("/api/voice/asr", {
                    method: "POST",
                    headers: { "Content-Type": "application/json", Accept: "application/json" },
                    body: JSON.stringify({
                      audio_base64: audioBase64,
                      locale: state.locale,
                      duration_seconds: durationSeconds,
                    }),
                    signal: asrAbortController.signal,
                  });
                  if (resp.ok) {
                    data = await resp.json().catch(() => null);
                  }
                } finally {
                  window.clearTimeout(asrTimeoutId);
                  asrAbortController = null;
                }
                if (cancelled || captureEpoch !== voiceTurnEpoch) return;
                if (resp.status === 429) {
                  // Server speech recognition still works, so do not switch to the browser's.
                  const { lang, text } = describeTooManyQuestions(resp.headers.get("retry-after"));
                  voiceContinuousActive = false;
                  syncVoiceModalButtons();
                  setVoiceStatus(text, lang);
                  return;
                }
                if (!resp.ok || !data || data.status !== "ok") {
                  fallbackFromServerAsrFailure("Server speech recognition failed. Type your question instead.");
                  return;
                }
                const tx = String(data.text || "").trim();
                const disclosure =
                  data.engine?.fallback_used && data.engine?.disclosure ? String(data.engine.disclosure) : "";
                if (data.silence_detected || !tx) {
                  if (
                    continuousLoop &&
                    voiceContinuousActive &&
                    !callMuted &&
                    !assistantCurrentlySpeaking &&
                    !activeTurnAbortController
                  ) {
                    voiceConsecutiveEmptyRetries += 1;
                    if (voiceConsecutiveEmptyRetries <= MAX_VOICE_EMPTY_RETRIES) {
                      scheduleNextVoiceTurnListen();
                      return;
                    }
                    voiceContinuousActive = false;
                    syncVoiceModalButtons();
                    setVoiceStatus("Voice conversation paused after silence. Tap Start voice conversation to continue.");
                    return;
                  }
                  setVoiceStatus("No speech detected. Tap the microphone or type your question.");
                  return;
                }
                deliverVoiceTranscript(tx, { continuousLoop, disclosure });
              } catch {
                if (cancelled || captureEpoch !== voiceTurnEpoch) return;
                fallbackFromServerAsrFailure("Server speech recognition could not be reached. Type your question instead.");
              } finally {
                if (!switchedToBrowserFallback) {
                  if (activeSpeechRec === handle) activeSpeechRec = null;
                  syncComposerRecordingUi();
                }
              }
            };
            const maxClipMs = continuousLoop
              ? Math.max(4500, Math.min(10000, (voiceSilenceTimeoutMs || 1200) * 4))
              : 15000;
            autoStopTimer = window.setTimeout(() => {
              handle.stop();
            }, maxClipMs);
            recorder.start();
          })
          .catch(() => {
            releaseTracks();
            if (cancelled || stopBeforeReady || activeSpeechRec !== handle || captureEpoch !== voiceTurnEpoch) {
              return;
            }
            activeSpeechRec = null;
            voiceContinuousActive = false;
            syncVoiceModalButtons();
            openCallTextFallback(
              "Microphone permission or capture failed — allow microphone access or type your question below.",
            );
          });
      }

      function startBrowserVoiceRecognition(continuousLoop) {
        const speechLocale =
          state.locale === "ar"
            ? "ar-SS"
            : state.locale === "en" || state.locale === "pga"
              ? "en-US"
              : null;
        if (!speechLocale) {
          voiceContinuousActive = false;
          syncVoiceModalButtons();
          openCallTextFallback(
            "Voice typing is unavailable for this selected language. Type your question below instead.",
          );
          return;
        }
        const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!SR) {
          voiceContinuousActive = false;
          syncVoiceModalButtons();
          openCallTextFallback(
            "Browser speech recognition is unavailable right now — type your question below to continue.",
          );
          return;
        }
        stopActiveSpeechRecognition();
        stopAssistantSpeechPlayback();
        if (callStatusPillEl?.getAttribute("data-status") === "ended") {
          resetOfficerBtnUi();
          callStatusPillEl.setAttribute("data-status", "ai");
        }
        voiceContinuousActive = continuousLoop;
        syncVoiceModalButtons();

        const rec = new SR();
        const handle = {
          submitsOnStop: false,
          cancel() {
            rec.onresult = null;
            rec.onerror = null;
            rec.onend = null;
            try {
              rec.stop();
            } catch {}
          },
          stop() {
            rec.stop();
          },
        };
        activeSpeechRec = handle;
        rec.lang = speechLocale;
        rec.continuous = false;
        rec.interimResults = true;
        let receivedTranscript = false;
        let hadError = false;
        const recTextEl = document.getElementById("composer-rec-text");
        if (recTextEl) recTextEl.textContent = "Listening…";
        setVoiceStatus(
          voiceContinuousActive
            ? "Listening via browser speech recognition (audio may be processed outside SSRA)… speak your question for hands-free conversation."
            : "Listening via browser speech recognition (audio may be processed outside SSRA)… speak your question.",
        );
        rec.onresult = (ev) => {
          const resultsArr = Array.from(ev.results || []);
          const transcript = resultsArr
            .map((r) => String(r?.[0]?.transcript || "").trim())
            .filter(Boolean)
            .join(" ")
            .trim();
          if (!transcript) return;
          const lastRes = resultsArr[resultsArr.length - 1];
          const isInterim = Boolean(lastRes && lastRes.isFinal === false);
          const elapsedSinceTts = assistantCurrentlySpeaking ? 0 : Date.now() - lastTtsEndedAtMs;
          if (isLikelyAssistantEcho(transcript, lastSpokenAssistantText, elapsedSinceTts)) {
            setVoiceStatus("Ignored speaker echo. Listening for your question…");
            return;
          }
          if (assistantCurrentlySpeaking && isBackchannelUtterance(transcript)) {
            return;
          }
          lastHeardVoiceTranscript = transcript;
          if (isInterim) {
            if (recTextEl) {
              recTextEl.textContent = 'Listening… "' + transcript.slice(0, 64) + '"';
            }
            syncComposerRecordingUi();
            return;
          }
          receivedTranscript = true;
          deliverVoiceTranscript(transcript, { continuousLoop: voiceContinuousActive, disclosure: "" });
        };
        rec.onerror = (ev) => {
          hadError = true;
          if (activeSpeechRec === handle) activeSpeechRec = null;
          const errCode = String(ev?.error || "");
          const isFatal = errCode === "not-allowed" || errCode === "service-not-allowed" || errCode === "audio-capture";
          if (!isFatal && voiceContinuousActive) {
            voiceConsecutiveEmptyRetries += 1;
            if (voiceConsecutiveEmptyRetries <= MAX_VOICE_EMPTY_RETRIES) {
              scheduleNextVoiceTurnListen();
              return;
            }
            voiceContinuousActive = false;
            syncVoiceModalButtons();
            setVoiceStatus("Voice conversation paused after silence. Tap Start voice conversation to continue.");
            return;
          }
          voiceContinuousActive = false;
          syncVoiceModalButtons();
          if (isFatal) {
            openCallTextFallback(
              "Microphone permission or capture failed — allow microphone access or type your question below.",
            );
          } else {
            setVoiceStatus("Voice typing stopped. Type your question instead.");
          }
        };
        rec.onend = () => {
          if (activeSpeechRec === handle) {
            activeSpeechRec = null;
          }
          syncComposerRecordingUi();
          if (!hadError && !receivedTranscript && voiceContinuousActive && !callMuted && !assistantCurrentlySpeaking && !activeTurnAbortController) {
            voiceConsecutiveEmptyRetries += 1;
            if (voiceConsecutiveEmptyRetries <= MAX_VOICE_EMPTY_RETRIES) {
              scheduleNextVoiceTurnListen();
            } else {
              voiceContinuousActive = false;
              syncVoiceModalButtons();
              setVoiceStatus("Voice conversation paused after silence. Tap Start voice conversation to continue.");
            }
          }
        };
        try {
          lastHeardVoiceTranscript = "";
          lastMicStartAtMs = Date.now();
          rec.start();
        } catch {
          activeSpeechRec = null;
          voiceContinuousActive = false;
          syncVoiceModalButtons();
          setVoiceStatus("Voice typing stopped. Type your question instead.");
        }
      }

      function startVoiceRecognition(options) {
        const continuousLoop = Boolean(options && options.continuousLoop);
        const canSovereignCapture =
          typeof MediaRecorder === "function" && Boolean(navigator.mediaDevices?.getUserMedia);
        if (serverVoiceSttAvailable && canSovereignCapture) {
          startSovereignVoiceRecording(continuousLoop);
          return;
        }
        const statusStale =
          serverVoiceSttCheckedAtMs === 0 || Date.now() - serverVoiceSttCheckedAtMs >= SERVER_VOICE_STATUS_TTL_MS;
        if (statusStale && canSovereignCapture && navigator.onLine !== false) {
          const statusEpoch = voiceTurnEpoch;
          refreshServerVoiceStatus().then(() => {
            if (statusEpoch !== voiceTurnEpoch || activeSpeechRec) return;
            if (serverVoiceSttAvailable) {
              startSovereignVoiceRecording(continuousLoop);
            } else {
              startBrowserVoiceRecognition(continuousLoop);
            }
          });
          return;
        }
        startBrowserVoiceRecognition(continuousLoop);
      }

      let lastMicStartAtMs = 0;
      document.getElementById("voice-dictate-btn")?.addEventListener("click", () => {
        if (activeSpeechRec && !voiceContinuousActive) {
          if (Date.now() - lastMicStartAtMs < 250 && !lastHeardVoiceTranscript) return;
          composerRecConfirmBtn?.click();
          return;
        }
        if (assistantCurrentlySpeaking || activeTurnAbortController) {
          stopAssistantSpeechPlayback();
          if (activeTurnAbortController) activeTurnAbortController.abort();
          startVoiceRecognition({ continuousLoop: true });
          return;
        }
        startVoiceRecognition({ continuousLoop: false });
      });

      callListenBtn?.addEventListener("click", () => {
        if (voiceContinuousActive) {
          voiceContinuousActive = false;
          if (activeTurnAbortController) activeTurnAbortController.abort();
          stopActiveSpeechRecognition();
          stopAssistantSpeechPlayback();
          syncVoiceModalButtons();
          setVoiceStatus("Voice conversation stopped. Tap Start voice conversation when ready.");
          return;
        }
        voiceConsecutiveEmptyRetries = 0;
        startVoiceRecognition({ continuousLoop: true });
      });

      callInterruptBtn?.addEventListener("click", () => {
        voiceTurnEpoch += 1;
        stopAssistantSpeechPlayback();
        if (activeTurnAbortController) {
          activeTurnAbortController.abort();
        }
        voiceConsecutiveEmptyRetries = 0;
        startVoiceRecognition({ continuousLoop: true });
      });

      callBackdrop?.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && assistantCurrentlySpeaking) {
          e.preventDefault();
          e.stopPropagation();
          voiceTurnEpoch += 1;
          stopAssistantSpeechPlayback();
          if (activeTurnAbortController) activeTurnAbortController.abort();
          setVoiceStatus("Speech interrupted. Tap Speak or type your follow-up.");
        }
      });

      // Voice input options dialog
      document.getElementById("open-call-btn")?.addEventListener("click", (e) => {
        if (voiceContinuousActive) {
          voiceTurnEpoch += 1;
          leaveVoiceMode();
          stopActiveSpeechRecognition();
          stopAssistantSpeechPlayback();
        }
        openModal(callBackdrop, document.getElementById("call-modal-title"), e.currentTarget);
        syncVoiceModalButtons();
        if (navigator.onLine !== false) {
          const statusSeqAtOpen = voiceStatusSeq;
          refreshServerVoiceStatus()
            .then((vs) => {
              if (!vs || !callBackdrop?.classList.contains("open") || voiceStatusSeq !== statusSeqAtOpen) return;
              const speech = vs.speech_engines;
              if (speech?.stt?.available === false && speech?.tts?.available === false) {
                setVoiceStatus("Server speech services are offline; browser speech or typed questions are available.");
              }
            })
            .catch(() => {});
        }
      });
      function closeCallDialog() {
        endVoiceTurn();
        closeAllModals();
        syncVoiceModalButtons();
      }
      document.getElementById("close-call-btn")?.addEventListener("click", closeCallDialog);
      callBackdrop?.addEventListener("click", (e) => {
        if (e.target === callBackdrop) closeCallDialog();
      });
      document.querySelectorAll(".call-sample-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          const q = btn.getAttribute("data-voice-q");
          closeAllModals();
          sendTurn(q, { fromVoiceLoop: voiceContinuousActive, withoutFiles: true });
        });
      });

      // Document & Screenshot Attachment Intake, Security Preflight & Inspection Modal (ChatInput.tsx & DocumentInspectionModal.tsx parity, OQ-017 truthful state)
      const MAX_ATTACHMENTS = 3;
      const MAX_ATTACHMENT_BYTES = 40 * 1024 * 1024;
      const addMenuBackdrop = document.getElementById("addmenu-modal-backdrop");
      const docModalBackdrop = document.getElementById("doc-inspect-modal-backdrop");
      const cameraModalBackdrop = document.getElementById("camera-modal-backdrop");
      const composerAddBtn = document.getElementById("composer-add-btn");
      const composerFileInput = document.getElementById("composer-file-input");
      const composerCameraInput = document.getElementById("composer-camera-input");
      const composerAttachmentsEl = document.getElementById("composer-attachments");
      const composerAttachPrivacyEl = document.getElementById("composer-attachment-privacy");
      const docModalTitleEl = document.getElementById("doc-modal-title");
      const docModalBadgesEl = document.getElementById("doc-modal-badges");
      const docModalPreflightEl = document.getElementById("doc-modal-preflight-note");
      const docModalPromptsEl = document.getElementById("doc-modal-prompts");
      const docModalReportBtn = document.getElementById("doc-modal-report-btn");
      let inspectingAttachmentId = null;
      let attachmentsOn = form?.getAttribute("data-attachments") !== "off";

      // Staff can switch attachments off while this page is open (ADR-059).
      function switchOffAttachments() {
        attachmentsOn = false;
        if (inspectingAttachmentId || addMenuBackdrop?.classList.contains("open")) closeAllModals();
        composerAddBtn?.classList.add("is-hidden");
        for (const id of filesByChat.keys()) dropFiles(id);
        for (const turn of state.conversations.flatMap((c) => c.turns)) {
          Object.assign(turn.meta, tracesOfFiles(turn));
          delete turn.files;
          delete turn.fromFile;
        }
        renderApp();
        if (hintEl) hintEl.textContent = docReadTexts().attachmentsOff;
        input?.focus();
      }

      /** Where the type of a file begins in its name, such as ".pdf". A name without one ends there. */
      function typeStartOf(name) {
        const at = name.search(/\\.[a-z0-9]{1,8}$/i);
        return at > 0 ? at : name.length;
      }

      function sanitizeAttachmentName(rawName) {
        const normalizedRaw =
          !rawName || rawName === "image.png" || rawName === "blob"
            ? "pasted_image_" + Date.now().toString().slice(-4) + ".png"
            : String(rawName);
        const stripped = Array.from(normalizedRaw)
          .filter((ch) => {
            const code = ch.charCodeAt(0);
            return (
              code >= 32 &&
              code !== 127 &&
              !(code >= 0x200b && code <= 0x200f) &&
              !(code >= 0x202a && code <= 0x202e) &&
              !(code >= 0x2066 && code <= 0x2069) &&
              code !== 0xfeff
            );
          })
          .join("")
          .split("\\\\")
          .join("/");
        const base = stripped.split("/").pop() || "document";
        const safeChars = base.replace(/[^\\p{L}\\p{N}.\\- ()[\\]_]+/gu, "_");
        let sIdx = 0;
        let eIdx = safeChars.length;
        while (sIdx < eIdx && (safeChars[sIdx] === "." || safeChars[sIdx] === " ")) sIdx += 1;
        while (eIdx > sIdx && (safeChars[eIdx - 1] === "." || safeChars[eIdx - 1] === " ")) eIdx -= 1;
        const name = safeChars.slice(sIdx, eIdx) || "document";
        const type = name.slice(typeStartOf(name));
        return name.slice(0, Math.min(name.length, 120) - type.length) + type;
      }

      function formatBytes(bytes) {
        const n = Number(bytes) || 0;
        if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
        if (n >= 1024) return Math.round(n / 1024) + " KB";
        return Math.round(n) + " B";
      }

      const DOC_LABELS = {
        en: {
          receipt: "Payment Receipt",
          tin_card: "TIN Certificate",
          assessment: "Tax Assessment Notice",
          customs_declaration: "TANCIS++ Customs Declaration",
          invoice: "Sales Tax Invoice",
          portal_screenshot: "SSRA e-Tax Portal Screenshot",
          generic: "Document",
        },
        ar: {
          receipt: "إيصال دفع",
          tin_card: "شهادة الرقم الضريبي TIN",
          assessment: "إشعار ربط ضريبي",
          customs_declaration: "بيان جمركي TANCIS++",
          invoice: "فاتورة ضريبية",
          portal_screenshot: "لقطة شاشة بوابة الضرائب e-Tax",
          generic: "مستند",
        },
        pga: {
          receipt: "Isal ta Dafa",
          tin_card: "Shahada ta TIN",
          assessment: "Rabit ta Dariba",
          customs_declaration: "Bayan ta Jamarik",
          invoice: "Fatura ta Dariba",
          portal_screenshot: "Sura ta Mawqi SSRA e-Tax",
          generic: "Waraga",
        },
      };

      function formatDocCategory(docType) {
        const dict = DOC_LABELS[state.locale] || DOC_LABELS.en;
        return dict[docType] || DOC_LABELS.en[docType] || dict.generic;
      }

      function classifyAttachmentName(safeName) {
        const lower = safeName.toLowerCase();
        if (/(?:screenshot|screen|portal|etax|error|capture|snip)/.test(lower)) {
          return {
            docType: "portal_screenshot",
            prompts: [
              "Where can I find general e-Tax filing guidance?",
              "Is https://etax.nra.gov.ss/ an official SSRA payment portal?",
            ],
          };
        }
        if (/(?:customs|declaration|tancis|asycuda|nimule)/.test(lower)) {
          return {
            docType: "customs_declaration",
            prompts: [
              "Where can I find general customs guidance?",
              "What is the customs tariff rate for HS 8703.23?",
            ],
          };
        }
        if (/(?:tin|registration|certificate)/.test(lower)) {
          return {
            docType: "tin_card",
            prompts: [
              "How do I register for a TIN on e-Tax?",
              "Where can I find general e-Tax filing guidance?",
            ],
          };
        }
        if (/(?:receipt|payment|bank|remittance)/.test(lower)) {
          return {
            docType: "receipt",
            prompts: [
              "Verify account TSA-ETAX-BANK for tax payment",
              "How do I file and pay my tax return on e-Tax?",
            ],
          };
        }
        if (/(?:invoice|wht|withholding)/.test(lower)) {
          return {
            docType: "invoice",
            prompts: [
              "Calculate withholding tax on 1,000,000 SSP for rent",
              "Where can I find general e-Tax filing guidance?",
            ],
          };
        }
        if (/(?:assessment|demand|notice)/.test(lower)) {
          return {
            docType: "assessment",
            prompts: [
              "How do I file and pay my tax return on e-Tax?",
              "How to contact SSRA",
            ],
          };
        }
        return {
          docType: "generic",
          prompts: [
            "Where can I find general e-Tax filing guidance?",
            "How do I register for a TIN on e-Tax?",
          ],
        };
      }

      // The same check as findPdfNames in packages/chat-ui/src/document-analysis.ts, which says why
      // the short name /JS has a rule of its own.
      const PDF_SCAN_CHUNK_BYTES = 1024 * 1024;
      const PDF_SCAN_OVERLAP_BYTES = 64;
      function findPdfNames(uint8) {
        const decoder = new TextDecoder("latin1");
        const found = new Set();
        for (let start = 0; start < uint8.byteLength; start += PDF_SCAN_CHUNK_BYTES) {
          const end = start + PDF_SCAN_CHUNK_BYTES + PDF_SCAN_OVERLAP_BYTES;
          const text = decoder
            .decode(uint8.subarray(start, end))
            .replace(/#([0-9A-Fa-f]{2})/g, (_, hex) => String.fromCharCode(Number.parseInt(hex, 16)));
          const known = end < uint8.byteLength ? text.length - 3 : text.length;
          for (const { 0: name, index } of text.matchAll(
            /\\/(?:JavaScript|Launch|SubmitForm|ImportData|GoToR|RichMedia|EmbeddedFiles|XFA|Encrypt)\\b/g,
          )) {
            if (index + name.length <= known) found.add(name);
          }
          for (const { index } of text.matchAll(/\\/JS[\\0\\t\\n\\f\\r (<%]/g)) {
            if (/^[\\t\\n\\f\\r -~]{4}$/.test(text.slice(Math.max(0, index - 4), index))) found.add("/JS");
          }
        }
        return found;
      }

      function inspectPdfPreflight(uint8) {
        if (!uint8 || !uint8.byteLength) return { ok: false, findings: ["Empty PDF file."] };
        let off = 0;
        while (off < Math.min(uint8.byteLength, 8) && (uint8[off] === 0x20 || uint8[off] === 0x09 || uint8[off] === 0x0d || uint8[off] === 0x0a)) {
          off += 1;
        }
        const magicOk =
          uint8.byteLength >= off + 5 &&
          uint8[off] === 0x25 &&
          uint8[off + 1] === 0x50 &&
          uint8[off + 2] === 0x44 &&
          uint8[off + 3] === 0x46 &&
          uint8[off + 4] === 0x2d;
        if (!magicOk) {
          return { ok: false, findings: ["File content does not match the .pdf header (%PDF- required)."] };
        }
        const names = findPdfNames(uint8);
        const findings = [];
        if (names.delete("/Encrypt")) {
          findings.push("Encrypted or password-protected PDF documents are not accepted.");
        }
        if (names.size) {
          findings.push("PDF contains active or embedded content (" + Array.from(names).join(", ") + ").");
        }
        return { ok: findings.length === 0, findings, hasActiveContent: names.size > 0 };
      }

      /** The name opens the file. A long name is cut before its type, which always stays. */
      function attachmentChipHtml(att) {
        const name = escapeHtml(att.name);
        const id = escapeHtml(att.id);
        const typeAt = typeStartOf(att.name);
        return (
          '<div class="attachment-chip' + (att.status === "error" ? " attachment-chip-error" : "") + '" data-testid="attachment-chip">' +
          '<button type="button" class="attachment-open" data-inspect-att="' + id + '" aria-label="Inspect ' + name +
          '" aria-describedby="state-' + id + '" title="' + name + '">' +
          '<span class="attachment-icon" aria-hidden="true">' + ICONS.file + "</span>" +
          '<span class="attachment-text"><bdi class="attachment-name" dir="auto"><span class="attachment-stem">' +
          escapeHtml(att.name.slice(0, typeAt)) + "</span><span>" + escapeHtml(att.name.slice(typeAt)) + "</span></bdi>" +
          '<span id="state-' + id + '" class="attachment-meta"></span></span></button>' +
          '<button type="button" class="attachment-act-btn" data-remove-att="' + id + '" aria-label="Remove ' + name +
          '" title="Remove attachment">' + ICONS.close + "</button></div>"
        );
      }

      /** The names in the list at the end of a ZIP file, or null when there is no such list. */
      function zipEntryNames(uint8) {
        const view = new DataView(uint8.buffer, uint8.byteOffset, uint8.byteLength);
        const LIST_END = 0x06054b50;
        const ENTRY = 0x02014b50;
        let end = uint8.byteLength - 22;
        const firstEnd = Math.max(0, end - 65_535);
        while (end >= firstEnd && view.getUint32(end, true) !== LIST_END) end -= 1;
        if (end < firstEnd) return null;
        const names = [];
        let at = view.getUint32(end + 16, true);
        for (let left = view.getUint16(end + 10, true); left > 0; left -= 1) {
          if (at + 46 > end || view.getUint32(at, true) !== ENTRY) return null;
          const length = view.getUint16(at + 28, true);
          names.push(new TextDecoder().decode(uint8.subarray(at + 46, at + 46 + length)).toLowerCase());
          at += 46 + length + view.getUint16(at + 30, true) + view.getUint16(at + 32, true);
        }
        return names;
      }

      const THUMBNAIL_PX = 76;
      /** A small picture of a photo, made on this device. A file that is no picture keeps its icon. */
      async function takeThumbnail(att) {
        if (!att.mediaType?.startsWith("image/")) return;
        try {
          const picture = await createImageBitmap(att.file);
          const side = Math.min(picture.width, picture.height);
          const canvas = document.createElement("canvas");
          canvas.width = canvas.height = THUMBNAIL_PX;
          canvas
            .getContext("2d")
            .drawImage(picture, (picture.width - side) / 2, (picture.height - side) / 2, side, side, 0, 0, THUMBNAIL_PX, THUMBNAIL_PX);
          picture.close();
          att.thumbnail = canvas.toDataURL("image/jpeg", 0.7);
          showThumbnails();
        } catch {}
      }
      function showThumbnails() {
        for (const att of openFiles()) {
          const place = composerAttachmentsEl?.querySelector('[data-inspect-att="' + att.id + '"] .attachment-icon');
          if (!att.thumbnail || !place || place.querySelector("img")) continue;
          const picture = new Image();
          picture.alt = "";
          picture.className = "attachment-thumb";
          picture.src = att.thumbnail;
          place.replaceChildren(picture);
        }
      }

      /** One word for the look of a file: reading, problem or ready. */
      function attachmentState(att) {
        if (att.read?.stop) return "reading";
        return att.status === "error" || att.read?.problem || (documentReader && !canBeRead(att)) ? "problem" : "ready";
      }

      function attachmentStateText(att) {
        const t = docReadTexts().chat;
        const { stop, reading, problem } = att.read || {};
        if (att.status === "error") return documentReader ? t.cannotBeRead : att.error;
        if (stop) return t.isReading;
        if (reading && !hasPages(att)) return t.read;
        if (reading) return reading.pages_read === 1 ? t.readOnePage : t.readPages.replace("{pages}", reading.pages_read);
        if (problem) return t.notRead;
        if (documentReader && !canBeRead(att)) return t.cannotBeRead;
        // In a line of Arabic the unit would stand before the number.
        return document.documentElement.dir === "rtl" ? "\\u2066" + formatBytes(att.sizeBytes) + "\\u2069" : formatBytes(att.sizeBytes);
      }

      /** What happens to the attached files, in plain words, before the visitor sends anything. */
      function attachNote(files) {
        if (!documentReader) return files.length ? closedAttachNote : "";
        const t = docReadTexts();
        const ready = files.filter((att) => att.status === "ready");
        const isWaiting = ready.some((att) => canBeRead(att) && !att.read?.reading && !isOfNoUse(att));
        return [
          ...(isWaiting ? [t.attachNote, document.getElementById("rnd-disclosure") ? t.demo : t.noSecrets] : []),
          ...files
            .filter((att) => !canBeRead(att))
            // With several files the reason names its file, and the name keeps its own direction.
            .map((att) => (files.length > 1 ? "\u2068" + att.name + "\u2069: " : "") + whyNotUsed(att, t)),
          ...(!isWaiting && ready.some((att) => att.read?.reading?.sealed_text) ? [t.chat.stillAsked] : []),
        ].join(" ");
      }

      /** Shows the buttons with questions about files only while there is a file to ask. */
      function offerFileQuestions() {
        const areThere = openFiles().some(canBeRead);
        const t = docReadTexts().chat;
        const group = document.getElementById("composer-file-questions");
        if (group && group.lang !== interfaceLang()) {
          markLanguage(group, interfaceLang());
          group.setAttribute("aria-label", t.next);
          group.replaceChildren(...[t.overviewQuestion, t.amountsQuestion, t.datesQuestion].map((question) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "turn-act-btn";
            button.textContent = question;
            button.addEventListener("click", () => {
              // The buttons leave with the question, and the focus must not get lost. In the message box it
              // would open the keyboard of a phone, which hides the answer.
              const isTyped = button.matches(":focus-visible") || window.matchMedia("(pointer: fine)").matches;
              (isTyped ? input : composerAttachmentsEl?.querySelector("[data-inspect-att]"))?.focus();
              sendTurn(question);
            });
            return button;
          }));
        }
        group?.classList.toggle("is-hidden", !hasNewFile() || Boolean(activeTurnAbortController));
        msgList?.querySelectorAll("[data-about-files]").forEach((button) => button.classList.toggle("is-hidden", !areThere));
      }

      let shownAttachmentIds = "";
      function renderComposerAttachments() {
        if (!composerAttachmentsEl) return;
        const files = openFiles();
        const ids = files.map((att) => att.id).join();
        if (ids !== shownAttachmentIds) setSafeHtml(composerAttachmentsEl, files.map(attachmentChipHtml).join(""));
        shownAttachmentIds = ids;
        showThumbnails();
        // While a file is read only these words change, so the focus stays on the button that has it.
        composerAttachmentsEl.querySelectorAll(".attachment-meta").forEach((el, i) => {
          el.textContent = attachmentStateText(files[i]);
          el.closest(".attachment-chip").dataset.state = attachmentState(files[i]);
        });
        mainContentEl?.toggleAttribute("data-has-files", files.length > 0);
        showPageNotice();
        syncComposerPlaceholder();
        composerAttachmentsEl.classList.toggle("is-hidden", !files.length);
        const note = attachNote(files);
        if (composerAttachPrivacyEl) composerAttachPrivacyEl.textContent = note;
        composerAttachPrivacyEl?.classList.toggle("is-hidden", !note);
        // With a new file the message may stay empty: then the question is what the file holds.
        if (input) input.required = !hasNewFile();
        syncComposerRecordingUi();
      }

      // A question that is sent while a file is still being added waits for it.
      let filesBeingAdded = null;
      function handleAttachFiles(fileList) {
        const isAdded = Promise.allSettled([filesBeingAdded, addFiles(fileList)]).then(() => {
          if (filesBeingAdded === isAdded) filesBeingAdded = null;
        });
        filesBeingAdded = isAdded;
        return isAdded;
      }

      async function addFiles(fileList) {
        if (!fileList || !fileList.length) return;
        const files = Array.from(fileList);
        if (!filesByChat.has(state.activeId)) filesByChat.set(state.activeId, []);
        const attached = openFiles();
        // Somebody signed out, or the chat was deleted, while this was waiting.
        const isGone = () => !Array.from(filesByChat.values()).includes(attached);
        if (!attachmentsOn) await askDocumentReader({ again: true });
        if (isGone()) return;
        if (!attachmentsOn) {
          switchOffAttachments();
          return;
        }
        const alreadyListed = new Set(attached.map((att) => att.id));
        let limitNote = "";
        for (const f of files) {
          if (attached.length >= MAX_ATTACHMENTS) {
            limitNote = docReadTexts().chat.tooMany;
            break;
          }
          const safeName = sanitizeAttachmentName(f.name);
          const lower = safeName.toLowerCase();
          const attId = "att_" + Math.random().toString(36).slice(2, 10);
          if (f.size > MAX_ATTACHMENT_BYTES) {
            attached.push({
              id: attId,
              name: safeName,
              sizeBytes: f.size,
              docType: "generic",
              status: "error",
              error: "Exceeds 40 MB limit",
              problem: "too_large",
              findings: ["File exceeds the 40 MB attachment limit."],
              prompts: [],
            });
            continue;
          }
          if (lower.endsWith(".xlsm") || lower.endsWith(".docm") || lower.endsWith(".pptm") || lower.endsWith(".xls")) {
            attached.push({
              id: attId,
              name: safeName,
              sizeBytes: f.size,
              docType: "generic",
              status: "error",
              error: "Macros / legacy .xls blocked",
              findings: ["Macro-enabled or legacy binary Office files are blocked. Save the file as a PDF."],
              prompts: [],
            });
            continue;
          }
          let shaHex = "local_preflight";
          let findings = [];
          let status = "ready";
          let errText = "";
          let problem = "";
          let reconNote = "";
          let mediaType = "";
          try {
            const buf = await f.arrayBuffer();
            const uint8 = new Uint8Array(buf);
            mediaType = readableMediaType(uint8, lower);
            if (window.crypto?.subtle?.digest) {
              const digestBuf = await window.crypto.subtle.digest("SHA-256", buf);
              shaHex = Array.from(new Uint8Array(digestBuf), (b) => b.toString(16).padStart(2, "0")).join("");
            }
            if (lower.endsWith(".pdf") || f.type === "application/pdf") {
              const pdfCheck = inspectPdfPreflight(uint8);
              if (!pdfCheck.ok) {
                status = "error";
                errText = "Blocked by PDF security guard";
                problem = pdfCheck.hasActiveContent ? "active_content" : "encrypted_or_damaged_pdf";
                findings = pdfCheck.findings;
              }
            } else if (lower.endsWith(".docx") || lower.endsWith(".xlsx")) {
              const isOle2 =
                uint8.byteLength >= 8 &&
                uint8[0] === 0xd0 &&
                uint8[1] === 0xcf &&
                uint8[2] === 0x11 &&
                uint8[3] === 0xe0;
              const isZip =
                uint8.byteLength >= 4 &&
                uint8[0] === 0x50 &&
                uint8[1] === 0x4b &&
                uint8[2] === 0x03 &&
                uint8[3] === 0x04;
              const zipEncrypted =
                isZip && uint8.byteLength >= 30 && uint8[5] === 0 && (uint8[6] & 0x01) !== 0;
              const zipSample = new TextDecoder("latin1")
                .decode(uint8.subarray(0, Math.min(uint8.byteLength, 256 * 1024)))
                .toLowerCase();
              // The packed bytes can hold any three letters by chance, so the names are looked at, and all of them.
              const names = isZip ? zipEntryNames(uint8) : [];
              const hasMacros = zipSample.includes("vbaproject.bin") || names?.some((name) => name.endsWith("vbaproject.bin"));
              const isUnsafe = !names || names.some((name) => name.split(/[\\/\\\\]/).includes(".."));
              const hasExtRels =
                zipSample.includes('targetmode="external"') ||
                zipSample.includes("targetmode='external'");
              if (
                isOle2 ||
                !isZip ||
                zipEncrypted ||
                zipSample.includes("encryptedpackage") ||
                hasMacros ||
                hasExtRels ||
                isUnsafe
              ) {
                status = "error";
                errText = "Blocked by Office container guard";
                problem = lower.endsWith(".docx") ? "unreadable_word_file" : "unsupported_kind";
                findings = [
                  isOle2 || zipEncrypted || zipSample.includes("encryptedpackage")
                    ? "Encrypted or password-protected Office documents are not accepted."
                    : hasMacros
                      ? "Office container embeds vbaProject.bin macros (blocked)."
                      : hasExtRels
                        ? "Office container contains external relationship targets (blocked)."
                        : "Invalid or unsafe Office OpenXML ZIP container.",
                ];
              }
            } else if (lower.endsWith(".txt") || lower.endsWith(".csv")) {
              const txtSample = new TextDecoder("utf-8").decode(
                uint8.subarray(0, Math.min(uint8.byteLength, 16384)),
              );
              const subMatch = /(?:Sub-?total|Taxable[ \\t]+Amount|Gross[ \\t]+Invoice)[ \\t:=-]{0,6}(?:(?:SSP|USD)[ \\t]{0,4})?(\\d{1,15}(?:,\\d{3})*(?:\\.\\d{1,2})?)/i.exec(txtSample);
              const taxMatch = /(?:Sales[ \\t]+Tax|Tax[ \\t]+Amount|Withholding[ \\t]+Tax|W\\.?H\\.?T\\.?)[ \\t:=-]{0,6}(?:(?:SSP|USD)[ \\t]{0,4})?(\\d{1,15}(?:,\\d{3})*(?:\\.\\d{1,2})?)/i.exec(txtSample);
              const totMatch = /(?:Total[ \\t]+Payable|Grand[ \\t]+Total|Net[ \\t]+Payable)[ \\t:=-]{0,6}(?:(?:SSP|USD)[ \\t]{0,4})?(\\d{1,15}(?:,\\d{3})*(?:\\.\\d{1,2})?)/i.exec(txtSample);
              if (subMatch && totMatch) {
                const subVal = Number(subMatch[1].replace(/,/g, ""));
                const taxVal = taxMatch ? Number(taxMatch[1].replace(/,/g, "")) : 0;
                const totVal = Number(totMatch[1].replace(/,/g, ""));
                const balanced =
                  Math.abs(totVal - (subVal + taxVal)) <= 2 ||
                  Math.abs(totVal - (subVal - taxVal)) <= 2;
                reconNote = balanced
                  ? "Client-side plain-text arithmetic check: figures balance (this check ran on your device)."
                  : "Client-side plain-text arithmetic check: variance detected between Subtotal/Tax and Total (this check ran on your device).";
              }
            }
          } catch {
            findings = ["Could not read file bytes for local preflight."];
          }
          if (isGone()) return;
          const cls = classifyAttachmentName(safeName);
          attached.push({
            id: attId,
            name: safeName,
            sizeBytes: f.size,
            docType: cls.docType,
            sha256Hex: shaHex,
            status,
            error: errText,
            problem,
            findings,
            reconNote,
            prompts: cls.prompts,
            file: f,
            mediaType,
          });
          void takeThumbnail(attached.at(-1));
        }
        renderComposerAttachments();
        askDocumentReader({ again: true });
        const added = attached.filter((att) => !alreadyListed.has(att.id));
        const t = docReadTexts();
        // The box shows each file and why one was refused, so only a screen reader needs the words.
        announce(
          added
            .map((att) => (att.status === "error" ? att.name + ": " + whyNotUsed(att, t) : t.chat.added.replace("{name}", () => att.name)))
            .join(" "),
          interfaceLang(),
        );
        if (hintEl) hintEl.textContent = limitNote;
      }

      // A tab that stays open never learns of a new release by itself (ADR-064). It is not reloaded for the
      // visitor: files and a half-written question are only in this page.
      const PAGE_VERSION = ${JSON.stringify(PAGE_VERSION)};
      const PAGE_VERSION_CHECK_MS = 10 * 60_000;
      let pageVersionSeenAt = Date.now();
      function notePageVersion(resp) {
        const version = resp.headers.get("x-ssra-page-version");
        if (!version) return;
        pageVersionSeenAt = Date.now();
        isPageOld ||= version !== PAGE_VERSION;
        showPageNotice();
      }
      function askForPageVersion() {
        if (document.hidden || Date.now() - pageVersionSeenAt < PAGE_VERSION_CHECK_MS) return;
        pageVersionSeenAt = Date.now();
        fetch("/sw.js", { method: "HEAD", cache: "no-store" }).then(notePageVersion, () => {});
      }
      document.addEventListener("visibilitychange", askForPageVersion);
      document.getElementById("update-notice-btn")?.addEventListener("click", () => window.location.reload());

      // Document reading (ADR-058). A file leaves this device only when its button is pressed or a question
      // is sent with it (ADR-061). What was read comes from a stranger's paper: it is shown as plain text,
      // and SSRA is asked only with words that the visitor typed or chose.
      const docReadSection = document.getElementById("doc-read-section");
      const docReadTitleEl = document.getElementById("doc-read-title");
      const docReadFactsEl = document.getElementById("doc-read-facts");
      const docReadStatusEl = document.getElementById("doc-read-status");
      const docReadBtn = document.getElementById("doc-read-btn");
      const docReadCancelBtn = document.getElementById("doc-read-cancel-btn");
      const docReadResultEl = document.getElementById("doc-read-result");
      const docStatusNoteEl = document.getElementById("doc-modal-oq017-note");
      const closedAttachNote = composerAttachPrivacyEl?.textContent || "";
      const closedStatusNote = docStatusNoteEl?.textContent || "";
      const MAX_PHOTO_SIDE_PX = 2400;
      const PHOTO_JPEG_QUALITY = 0.82;
      const PROBLEM_BY_STATUS = {
        413: "too_large",
        415: "unsupported_kind",
        429: "busy",
        503: "reading_unavailable",
        504: "time_limit_exceeded",
      };
      // Another try cannot help here, so such a file is not sent a second time.
      const LASTING_PROBLEMS = new Set([
        "too_large",
        "unsupported_kind",
        "malware_found",
        "encrypted_or_damaged_pdf",
        "unreadable_word_file",
        "no_pages",
        "empty_page",
        "image_too_large",
        "unreadable_image",
        "too_large_to_open",
        "unreadable_document",
      ]);
      const MAX_TRIES_WHEN_BUSY = 4;
      const LONGEST_BUSY_WAIT_SECONDS = 60;
      const LONGEST_WAIT_FOR_ABOUT_MS = 4000;
      const MAX_FILE_QUESTION_LENGTH = 4096; // As many as a message to SSRA Assist may have.
      const WORD_FILE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
      const FIRST_BYTES = [
        ["%PDF-", "application/pdf"],
        ["\\xff\\xd8\\xff", "image/jpeg"],
        ["\\x89PNG\\r\\n\\x1a\\n", "image/png"],
        ["II*\\0", "image/tiff"],
        ["MM\\0*", "image/tiff"],
      ];
      // What the service says about itself while it is open. Null when it is closed or has not answered.
      let documentReader = null;

      function docReadTexts() {
        return (LOCALE_UI_STRINGS[state.locale] || LOCALE_UI_STRINGS.en).docRead;
      }

      // The service sends fixed words. A word that this page does not know gets the general text.
      function textFor(texts, word) {
        return Object.hasOwn(texts, word) ? texts[word] : texts.other;
      }

      // The service looks at the first bytes too, and not at the name of the file.
      function readableMediaType(uint8, name) {
        const first = String.fromCharCode(...uint8.subarray(0, 12));
        // Text has no first bytes of its own, and a Word file begins as each ZIP file does.
        if (name.endsWith(".docx") && first.startsWith("PK\\x03\\x04")) return WORD_FILE;
        if (/\\.(txt|csv)$/.test(name)) return "text/plain";
        if (first.startsWith("RIFF") && first.endsWith("WEBP")) return "image/webp";
        return FIRST_BYTES.find(([bytes]) => first.startsWith(bytes))?.[1] || "";
      }

      // One question at a time: an older answer that comes late would undo what a newer one said.
      let readerQuestion = null;
      async function askDocumentReader({ again = false } = {}) {
        if (documentReader && !again) return;
        readerQuestion ??= takeReaderAnswer().finally(() => {
          readerQuestion = null;
        });
        await readerQuestion;
      }

      async function takeReaderAnswer() {
        let answer = null;
        // The others wait for this question, so a connection that hangs must not hold it forever.
        const stop = new AbortController();
        const deadline = setTimeout(() => stop.abort(), 15_000);
        try {
          const resp = await fetch("/api/documents/capability", {
            headers: { Accept: "application/json" },
            signal: stop.signal,
          });
          notePageVersion(resp);
          answer = await resp.json();
        } catch {}
        clearTimeout(deadline);
        if (answer?.attachments === false) {
          if (attachmentsOn) switchOffAttachments();
          return;
        }
        if (answer?.attachments === true && !attachmentsOn) {
          attachmentsOn = true;
          composerAddBtn?.classList.remove("is-hidden");
          if (hintEl) hintEl.textContent = "";
        }
        documentReader = answer?.available === true ? answer : null;
        offerReadableKinds();
        renderComposerAttachments();
        const shown = openFiles().find((a) => a.id === inspectingAttachmentId);
        if (shown) updateDocRead(shown);
      }

      /** While the service reads files, the picker offers the kinds that it can read, and no others. */
      function offerReadableKinds() {
        if (!documentReader) return;
        const kinds = documentReader.media_types;
        const names = [
          ["application/pdf", ".pdf", "PDF"],
          [WORD_FILE, ".docx", "Word (DOCX)"],
          ["text/plain", ".txt,.csv", "TXT, CSV"],
        ].filter(([kind]) => kinds.includes(kind));
        // With the exact kinds of picture a phone turns its own kind of photo into one of them.
        const pictures = kinds.filter((kind) => kind.startsWith("image/"));
        composerFileInput?.setAttribute("accept", [...names.map(([, ending]) => ending), ...pictures].join());
        const desc = document.getElementById("addmenu-upload-desc");
        const limit = formatBytes(documentReader.max_bytes);
        if (desc) {
          desc.textContent =
            [...names.map(([, , name]) => name), ...(pictures.length ? ["photo"] : [])].join(", ") + " (max 3 files, " + limit + " each)";
        }
      }

      // The button for files is hidden while they are off, so nobody can press it to ask again.
      function askWhetherFilesAreBack() {
        if (!attachmentsOn && !document.hidden) void askDocumentReader({ again: true });
      }
      window.addEventListener("focus", askWhetherFilesAreBack);
      document.addEventListener("visibilitychange", askWhetherFilesAreBack);

      function canBeRead(att) {
        return att.status === "ready" && Boolean(documentReader?.media_types.includes(att.mediaType));
      }
      /** A file that gave no text for questions, or that no further try can read. */
      function isOfNoUse({ read }) {
        return Boolean(read?.reading ? !read.reading.sealed_text : LASTING_PROBLEMS.has(read?.problem));
      }
      function hasNewFile() {
        return openFiles().some((att) => canBeRead(att) && !att.wasAsked && !isOfNoUse(att));
      }

      // Characters that are not seen but change the order of the text around them are written out.
      function showControls(text) {
        return String(text).replace(
          /[\\u0000-\\u001f\\u007f-\\u009f\\u061c\\u200b-\\u200f\\u2028-\\u202e\\u2060-\\u2069\\ufeff]/g,
          (c) => "[U+" + c.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0") + "]",
        );
      }

      function addText(parent, tag, text, className = "") {
        const el = document.createElement(tag);
        el.textContent = text;
        el.className = className;
        parent.append(el);
        return el;
      }

      function addReadValue(parent, value) {
        addText(parent, "bdi", showControls(value)).dir = "auto";
      }

      // Only a person can say that a value is right. So every status but one means "must be checked by
      // a person", and so does a doubt that this page does not know yet.
      function verdictOf(field, t) {
        const isExplained = field.doubts.every((word) => Object.hasOwn(t.doubts, word));
        return field.status === "use_with_warning" && isExplained ? t.check : t.review;
      }

      function doubtsOf(field, t) {
        return field.doubts.filter((word) => Object.hasOwn(t.doubts, word)).map((word) => t.doubts[word]);
      }

      function notesOn(field, t) {
        return [
          ...doubtsOf(field, t),
          // A letter with a wrong account is how impostors collect money.
          ...(field.name === "account_number" ? [t.warnings.do_not_pay] : []),
        ];
      }

      /** What a reading says apart from its values, as sentences. */
      function readingFacts({ reading, wasMadeSmaller }, t) {
        return [
          textFor({ ...t.legibility, other: t.legibility.not_legible }, reading.legibility),
          ...reading.advice.map((word) => textFor(t.advice, word)),
          ...(hasPages({ read: { reading } }) ? [t.pages.replace("{read}", reading.pages_read).replace("{count}", reading.page_count)] : []),
          reading.malware_scan === "clamd" ? t.scanFoundNothing : t.notScanned,
          ...(wasMadeSmaller ? [t.madeSmaller] : []),
        ];
      }

      function showReading(read, t) {
        const title = addText(docReadResultEl, "h4", t.resultTitle);
        title.id = "doc-read-result-title";
        title.tabIndex = -1;
        addText(docReadResultEl, "p", t.notVerified, "doc-read-verdict");
        const facts = addText(docReadResultEl, "ul", "", "doc-read-facts");
        facts.setAttribute("role", "list");
        readingFacts(read, t).forEach((fact) => addText(facts, "li", fact));
        if (!read.reading.fields.length) {
          addText(docReadResultEl, "p", t.noValues);
          return;
        }
        const values = addText(docReadResultEl, "ul", "", "doc-read-values");
        values.setAttribute("role", "list");
        values.setAttribute("aria-labelledby", title.id);
        read.reading.fields.forEach((field) => {
          const item = addText(values, "li", "");
          const page = hasPages({ read }) ? " · " + t.page.replace("{page}", field.page) : "";
          addText(item, "span", textFor(t.names, field.name) + page);
          addReadValue(addText(item, "span", "", "doc-read-value"), field.value);
          addText(item, "span", verdictOf(field, t), "doc-read-verdict");
          if (field.suggestion) {
            addReadValue(addText(item, "span", t.probably + " "), field.suggestion);
          }
          const notes = notesOn(field, t).join(" ");
          if (notes) addText(item, "span", notes);
        });
      }

      function problemText({ problem, retryAfter }, t) {
        const dict = LOCALE_UI_STRINGS[state.locale] || LOCALE_UI_STRINGS.en;
        const text = textFor(t.problems, problem).replace("{size}", formatBytes(documentReader?.max_bytes ?? MAX_ATTACHMENT_BYTES));
        if (problem !== "busy") return text;
        const seconds = Number.parseInt(retryAfter, 10);
        return text + " " + (seconds > 1 ? dict.waitSeconds.replace("{seconds}", seconds) : dict.waitMoment);
      }

      /** Shows where the reading of this attachment stands: offered, running, done or failed. */
      function showDocRead(att) {
        const t = docReadTexts();
        const read = att.read || {};
        const isShown = att.status === "ready" && Boolean(documentReader || att.read);
        docReadSection.classList.toggle("is-hidden", !isShown);
        docStatusNoteEl.textContent = documentReader || att.read ? t.noFigures : closedStatusNote;
        docReadResultEl.replaceChildren();
        docReadFactsEl.replaceChildren();
        if (!isShown) return;
        const canRead = canBeRead(att);
        const isOffered = canRead && !read.stop && !read.reading && read.problem !== "malware_found";
        docReadTitleEl.textContent = t.title;
        setSafeHtml(docReadBtn, ICONS.eye + " <span>" + escapeHtml(t.button) + "</span>");
        setSafeHtml(docReadCancelBtn, ICONS.stop + " <span>" + escapeHtml(t.cancel) + "</span>");
        docReadBtn.classList.toggle("is-hidden", !isOffered);
        docReadCancelBtn.classList.toggle("is-hidden", !read.stop);
        if (isOffered) {
          [
            t.offer,
            documentReader.malware_scan === "clamd" ? t.scanned : t.unscanned,
            t.limits.replace("{pages}", documentReader.max_pages) + " " + t.notKept,
            ...(document.getElementById("rnd-disclosure") ? [t.demo] : []),
          ].forEach((fact) => addText(docReadFactsEl, "li", fact));
        }
        let status = "";
        if (read.stop) status = read.isSending ? t.reading : t.preparing;
        else if (read.reading) status = t.done;
        else if (read.problem) {
          status = problemText(read, t);
          // Without an answer of the service nobody here knows how far it came.
          if (read.wasSent && ["stopped", "offline", "time_limit_exceeded", "other"].includes(read.problem)) status += " " + t.maybeRead;
        }
        else if (!canRead) status = t.problems.unsupported_kind;
        docReadStatusEl.textContent = status;
        if (read.reading) showReading(read, t);
      }

      /** Shows the state and keeps the keyboard focus, or moves it on when its place is gone. */
      function updateDocRead(att) {
        const focused = document.activeElement;
        const hadFocus = docReadSection.contains(focused);
        showDocRead(att);
        const isInView = (el) => el?.isConnected && !el.closest(".is-hidden");
        if (!hadFocus || isInView(focused)) return;
        [
          docReadCancelBtn,
          document.getElementById("doc-read-result-title"),
          docReadBtn,
          docReadStatusEl,
          document.getElementById("close-doc-modal-btn"),
        ].find(isInView).focus();
      }

      /** The photo as a smaller JPEG, because many visitors pay for each megabyte. */
      async function smallerPhoto(file) {
        const picture = await createImageBitmap(file);
        const scale = Math.min(1, MAX_PHOTO_SIDE_PX / Math.max(picture.width, picture.height));
        const canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(picture.width * scale));
        canvas.height = Math.max(1, Math.round(picture.height * scale));
        const paint = canvas.getContext("2d");
        // JPEG has no transparency. Without the white, such places become black.
        paint.fillStyle = "#fff";
        paint.fillRect(0, 0, canvas.width, canvas.height);
        paint.imageSmoothingQuality = "high";
        paint.drawImage(picture, 0, 0, canvas.width, canvas.height);
        picture.close();
        return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", PHOTO_JPEG_QUALITY));
      }

      async function fileToSend(att) {
        if (att.mediaType.startsWith("image/") && att.mediaType !== "image/tiff") {
          try {
            const photo = await smallerPhoto(att.file);
            if (photo && photo.size < att.file.size) return photo;
          } catch {} // A browser that cannot do this sends the photo as it is.
        }
        return att.file;
      }

      function problemOf(resp, answer) {
        return {
          problem: answer?.reason || PROBLEM_BY_STATUS[resp.status] || "other",
          retryAfter: resp.headers.get("retry-after"),
        };
      }

      async function askForReading(att, stop) {
        const body = await fileToSend(att);
        if (stop.signal.aborted) return { problem: "stopped" };
        if (body.size > documentReader.max_bytes) return { problem: "too_large" };
        Object.assign(att.read, { isSending: true, wasSent: true });
        showReadingState(att);
        const resp = await fetch("/api/documents/check?language=" + encodeURIComponent(state.locale), {
          method: "POST",
          headers: { "Content-Type": body === att.file ? att.mediaType : "image/jpeg", Accept: "application/json" },
          body,
          signal: stop.signal,
        });
        // A server on the way may answer with a page of its own instead of JSON.
        const answer = await resp.json().catch(() => null);
        if (stop.signal.aborted) return { problem: "stopped" };
        if (resp.ok && answer) return { reading: answer, wasMadeSmaller: body !== att.file };
        return problemOf(resp, answer);
      }

      function showReadingState(att) {
        renderComposerAttachments();
        if (inspectingAttachmentId === att.id) updateDocRead(att);
      }

      /** Has a file read and keeps the result with it. Who asks during the reading waits for the same one. */
      function takeReading(att) {
        if (att.read?.stop) return att.read.isDone;
        const stop = new AbortController();
        const read = { stop, wasSent: att.read?.wasSent };
        att.read = read;
        read.isDone = askForReading(att, stop)
          .catch(() => ({ problem: stop.signal.aborted ? "stopped" : "offline" }))
          .then(async (outcome) => {
            att.read = { ...outcome, wasSent: read.wasSent };
            showReadingState(att);
            // The service may have been closed since this page asked it.
            if (outcome.problem === "reading_unavailable") await askDocumentReader({ again: true });
          });
        showReadingState(att);
        return read.isDone;
      }

      // The reading that the dialog started. Closing the dialog stops it, and no other.
      let dialogReading = null;
      function readDocument(att) {
        takeReading(att);
        dialogReading = att.read.stop;
        docReadCancelBtn.focus();
      }

      function pause(ms, signal) {
        return new Promise((resolve) => {
          const timer = window.setTimeout(resolve, ms);
          signal.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
        });
      }

      /** Reads a file for a question. A busy reader is asked again after the time that it names. */
      async function readForQuestion(att, { isWanted, signal, tellProgress }) {
        const t = docReadTexts().chat;
        const stopReading = () => att.read?.stop?.abort();
        signal.addEventListener("abort", stopReading);
        for (let tries = 1; isWanted(att); tries += 1) {
          // The marks keep a name in another script in its place.
          tellProgress(t.reading.replace("{name}", "\\u2068" + att.name + "\\u2069"), interfaceLang());
          await takeReading(att);
          const seconds = Number.parseInt(att.read.retryAfter, 10) || 10;
          if (att.read.problem !== "busy" || tries === MAX_TRIES_WHEN_BUSY || seconds > LONGEST_BUSY_WAIT_SECONDS) break;
          tellProgress(seconds === 1 ? t.waitingOne : t.waiting.replace("{seconds}", seconds), interfaceLang());
          for (let left = seconds; left > 0 && isWanted(att); left -= 1) await pause(1000, signal);
        }
        signal.removeEventListener("abort", stopReading);
      }

      /** Each file keeps its place in the question, so that "the second file" stays the second. */
      async function postFileQuestion(question, language, files, usable, signal) {
        try {
          const resp = await fetch("/api/documents/ask", {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({
              // Who writes a long story asks at its end.
              question: Array.from(question).slice(-MAX_FILE_QUESTION_LENGTH).join(""),
              language,
              just_attached: (usable.length ? usable : files).some((att) => !att.wasAsked),
              files: files.map((att) => (usable.includes(att) ? att.read.reading.sealed_text : null)),
            }),
            signal,
          });
          notePageVersion(resp);
          const answer = await resp.json().catch(() => null);
          return resp.ok && answer ? { answer } : problemOf(resp, answer);
        } catch (err) {
          if (signal.aborted) throw err;
          return { problem: "offline" };
        }
      }

      /** A Word file and a text have no pages until somebody prints them. */
      const hasPages = (att) => !["docx", "text"].includes(att.read?.reading?.kind);

      function whyNotUsed(att, t) {
        if (!canBeRead(att)) return problemText({ problem: att.problem || "unsupported_kind" }, t);
        if (!att.read?.reading) return problemText(att.read, t);
        return att.read.reading.advice.includes("no_text_found") ? t.advice.no_text_found : t.chat.noText;
      }

      /** What to know about a reading. Each answer says that pages are missing or hard to read. */
      function notesOnReading({ reading }, t, { isShort }) {
        return [
          ...(reading.legibility === "legible" ? [] : [textFor({ ...t.legibility, other: t.legibility.not_legible }, reading.legibility)]),
          ...(reading.pages_read < reading.page_count ? [t.pages.replace("{read}", reading.pages_read).replace("{count}", reading.page_count)] : []),
          ...(isShort ? [] : reading.advice).filter((word) => word !== "more_values_than_shown").map((word) => textFor(t.advice, word)),
        ];
      }

      /**
       * Asks the files of a conversation (ADR-061). Returns their part of the answer as fromFile, and
       * a reply when SSRA is not to be asked too: the files are the whole answer, or there is none.
       */
      async function askFiles({ conv, question, language, signal, tellProgress }) {
        if (filesBeingAdded) await filesBeingAdded;
        const attached = filesByChat.get(conv.id) ?? [];
        if (!attached.length) return {};
        if (readerQuestion) await readerQuestion;
        const lang = interfaceLang();
        const t = docReadTexts();
        if (!documentReader) {
          if (hintEl && attachmentsOn) hintEl.textContent = t.chat.notSent;
          return {};
        }
        const fail = (text, fromFile, canRetry = true) => ({
          reply: failureTurn(text, canRetry ? question.content : "", lang),
          fromFile,
        });
        const files = attached.slice();
        question.files = files.filter((att) => canBeRead(att) && !att.wasAsked).map((att) => att.name);
        const toAsk = files.filter((att) => canBeRead(att) && !isOfNoUse(att));
        const isWanted = (att) => !signal.aborted && attached.includes(att);
        let usable = toAsk;
        let outcome = {};
        // Twice, because the service forgets its key when it starts anew. This page still has the files.
        for (let round = 1; round <= 2; round += 1) {
          for (const att of usable) {
            if (!att.read?.reading) await readForQuestion(att, { isWanted, signal, tellProgress });
          }
          usable = usable.filter((att) => isWanted(att) && att.read?.reading?.sealed_text);
          outcome = {};
          if (!usable.length) break;
          tellProgress(t.chat.looking, lang);
          outcome = await postFileQuestion(question.content, language, files, usable, signal);
          if (outcome.problem !== "sealed_text_unknown") break;
          for (const att of usable) att.read = { wasSent: true };
        }
        if (signal.aborted) {
          const isMaybeRead = files.some(({ read }) => read?.problem === "stopped" && read.wasSent);
          return fail(t.problems.stopped + (isMaybeRead ? " " + t.maybeRead : ""));
        }
        if (outcome.problem === "reading_unavailable") await askDocumentReader({ again: true });
        // Files were switched off in between, and perhaps on again.
        if (filesByChat.get(conv.id) !== attached) return fail(t.problems.reading_unavailable);

        const isNew = files.some((att) => !att.wasAsked);
        // "Not found" can be about a file that was not read, so then each of them is named again.
        const problemsOf = (isToBeNamed) =>
          files
            .filter((att) => attached.includes(att) && !usable.includes(att) && isToBeNamed(att))
            .map((att) => ({ name: att.name, text: whyNotUsed(att, t) }));
        const problemsNow = () =>
          problemsOf((att) => toAsk.includes(att) || !att.wasAsked || outcome.answer?.kind === "not_found");
        if (outcome.problem) return fail(problemText(outcome, t), { lang, problems: problemsNow() });
        if (!usable.length) {
          const left = toAsk.filter((att) => attached.includes(att));
          // No further try can read them, so SSRA answers without them. About "What is in this file?",
          // the question of the page for an empty message, SSRA has nothing to say.
          const isForSsra =
            !toAsk.length || (left.length > 0 && left.every(isOfNoUse) && question.content !== t.chat.overviewQuestion);
          if (isForSsra) {
            // "Summarise it" is not for SSRA either. The service says whom the question was for, and a
            // question about tax does not wait long for that.
            const { answer } = await Promise.race([
              postFileQuestion(question.content, language, files, [], signal),
              pause(LONGEST_WAIT_FOR_ABOUT_MS, signal).then(() => ({})),
            ]);
            if (signal.aborted) return fail(t.problems.stopped);
            // A file that was removed in between is not named again.
            const problems = problemsNow();
            if (answer?.about !== "paper") return { fromFile: problems.length ? { lang, problems, isLeftOut: true } : undefined, files };
          }
          // Without the file that was removed, SSRA can answer the same question.
          const canRetry = left.some((att) => !isOfNoUse(att)) || files.some((att) => !attached.includes(att));
          return fail(t.chat.notAnswered, { lang, problems: problemsOf(() => true) }, canRetry);
        }
        const problems = problemsNow();
        const { answer } = outcome;
        if (answer.about === "ssra") return { fromFile: problems.length ? { lang, problems } : undefined, files };
        const notes = usable.flatMap((att) =>
          notesOnReading(att.read, t, { isShort: att.hadNotes && answer.kind !== "not_found" }).map((text) => ({ name: att.name, text })),
        );
        for (const att of usable) att.hadNotes = true;
        const fromFile = {
          lang,
          isNew,
          asked: question.content,
          names: files.map((att) => att.name),
          havePages: files.map(hasPages),
          notes,
          problems,
          answer,
        };
        if (answer.about === "both") return { fromFile, files };
        return { reply: { role: "assistant", content: "", meta: { tier: "T0", kind: "answer", citations: [] } }, fromFile, files };
      }

      function addVerdict(parent, quote, t) {
        const verdicts = quote.values.map((value) => verdictOf(value, t));
        if (quote.is_doubted || verdicts.length) {
          addText(parent, "span", verdicts.includes(t.review) ? t.review : t.check, "doc-read-verdict");
        }
      }

      /** One printed row of a file, with what is to be said about it. */
      function addQuote(list, quote, t, startsPage) {
        const item = addText(list, "li", "", startsPage ? "starts-page" : "");
        item.classList.toggle("is-heading", quote.is_heading);
        if (startsPage) addText(item, "span", t.page.replace("{page}", quote.page), "file-quote-page");
        addReadValue(addText(item, quote.is_heading ? "strong" : "span", "", "doc-read-value"), quote.text);
        addVerdict(item, quote, t);
        const said = new Set();
        for (const value of quote.values) {
          const text = [textFor(t.names, value.name) + ":", ...doubtsOf(value, t)].join(" ");
          if (!value.suggestion && (said.has(text) || !doubtsOf(value, t).length)) continue;
          said.add(text);
          const line = addText(item, "span", text + (value.suggestion ? " " + t.probably + " " : ""));
          if (value.suggestion) addReadValue(line, value.suggestion);
        }
      }

      function accountValues(answer) {
        const values = (answer?.quotes ?? []).flatMap((quote) => quote.values);
        return Array.from(new Set(values.filter(({ name }) => name === "account_number").map(({ value }) => value)));
      }

      /** The accounts that may stand in a question of the visitor: short, and digits more than letters. */
      function accountsIn(answer) {
        const count = (text, kind) => text.match(kind)?.length ?? 0;
        return accountValues(answer).filter(
          (account) => /^[\\p{L}\\p{N} .\\/-]{4,40}$/u.test(account) && count(account, /\\p{N}/gu) > count(account, /\\p{L}/gu),
        );
      }

      /** What files say, as elements. Each word of a file goes in as text, isolated and never as a link. */
      function fileAnswer({ lang, isNew, asked, names, havePages, notes, problems, isLeftOut, answer }) {
        const t = LOCALE_UI_STRINGS[lang].docRead;
        const box = document.createElement("div");
        box.className = "file-answer";
        markLanguage(box, lang);
        const addAbout = ({ name, text }) => {
          const line = addText(box, "p", "");
          addReadValue(line, name);
          line.append(": " + text);
        };
        if (answer) {
          addText(box, "h2", t.chat.fromFile);
          const warnings = new Set([...(accountValues(answer).length ? ["do_not_pay"] : []), ...answer.warnings]);
          // Who holds a letter that demands cash has to read this before anything that the letter says.
          if (warnings.delete("asks_for_cash")) addText(box, "p", t.warnings.asks_for_cash, "file-alarm");
          const guesses = isNew || answer.kind === "overview" ? answer.looks_like : [];
          const guessOn = (file) => guesses.find((g) => g.file === file && Object.hasOwn(t.documents, g.document));
          const addGuess = (file) => {
            const guess = guessOn(file);
            if (!guess) return;
            const line = addText(box, "p", t.chat.looksLike.replace("{document}", t.documents[guess.document]) + " ");
            addReadValue(line, guess.quote.text);
            line.append(" ");
            addVerdict(line, guess.quote, t);
          };
          const areSeveral = names.length > 1;
          if (!areSeveral) addGuess(0);
          addText(box, "p", textFor(t.kinds, answer.kind));
          if (answer.kind === "genuine") addText(box, "p", t.chat.canCheck);
          if (answer.kind === "not_found") addText(box, "p", t.chat.canAsk);
          names.forEach((name, file) => {
            const quotes = answer.quotes.filter((quote) => quote.file === file);
            if (areSeveral && (quotes.length || guessOn(file))) {
              addReadValue(addText(box, "h3", ""), name);
              addGuess(file);
            }
            if (!quotes.length) return;
            const list = addText(box, "ul", "", "file-quotes");
            list.setAttribute("role", "list");
            quotes.forEach((quote, i) => addQuote(list, quote, t, havePages[file] && quote.page !== quotes[i - 1]?.page));
          });
          if (answer.more) addText(box, "p", t.chat.more, "file-note");
          if (answer.kind === "overview" && asked !== t.chat.overviewQuestion) addText(box, "p", t.chat.onlyShows, "file-note");
          // A letter with a wrong account is how impostors collect money.
          for (const word of warnings) addText(box, "p", textFor(t.warnings, word));
          for (const note of notes) areSeveral ? addAbout(note) : addText(box, "p", note.text, "file-note");
          addText(box, "p", t.chat.notChecked, "file-note");
        }
        problems.forEach(addAbout);
        if (isLeftOut) addText(box, "p", t.chat.withoutFile);
        return box;
      }

      /** Buttons for the next question. An account number of a file goes to SSRA only by such a press. */
      function nextQuestions({ lang, isNew, asked, answer }) {
        if (!answer) return [];
        const t = LOCALE_UI_STRINGS[lang].docRead.chat;
        const group = document.createElement("div");
        group.className = "next-questions";
        group.setAttribute("role", "group");
        group.setAttribute("aria-label", t.next);
        markLanguage(group, lang);
        const addButton = (label, question, opts = { aboutFiles: true }) => {
          const button = addText(group, "button", label, "turn-act-btn");
          button.type = "button";
          button.toggleAttribute("data-about-files", Boolean(opts.aboutFiles));
          button.addEventListener("click", () => sendTurn(question, opts));
          return button;
        };
        const isAsked = (question) => question === asked || (question === t.overviewQuestion && answer.kind === "overview");
        if (isNew || answer.kind === "not_found") {
          for (const question of [t.overviewQuestion, t.amountsQuestion, t.datesQuestion]) {
            if (!isAsked(question)) addButton(question, question);
          }
        }
        if (answer.kind === "genuine" || answer.warnings.includes("asks_for_cash")) {
          addButton(t.cashQuestion, t.cashQuestion, { withoutFiles: true });
        }
        const [account, another] = accountsIn(answer);
        if (account) {
          const button = addButton(t.askAccount, t.accountQuestion.replace("{account}", account), { withoutFiles: true });
          if (another) {
            button.append(": ");
            addReadValue(button, account);
          }
        }
        return group.children.length ? [group] : [];
      }

      /** The last part of the receipt: what the service did with the file, or that it did nothing. */
      function readingReceiptLines(att) {
        const t = docReadTexts();
        const read = att.read || {};
        if (!read.reading) return [read.wasSent ? t.sentNoResult + " " + t.maybeRead : t.notSent];
        return [
          t.done + " " + t.notKept,
          "Reading ID        : " + read.reading.reading_id,
          "Reader Version    : " + showControls(read.reading.reader_version),
          "SHA-256 As Sent   : " + read.reading.document_sha256,
          "",
          ...readingFacts(read, t),
          "",
          ...(read.reading.fields.length ? [t.resultTitle + ":"] : [t.noValues]),
          ...read.reading.fields.flatMap((field, i) => [
            i + 1 + ". " + textFor(t.names, field.name) + (hasPages(att) ? " (" + t.page.replace("{page}", field.page) + ")" : "") + ": " + showControls(field.value),
            "   " + [verdictOf(field, t) + ".", ...notesOn(field, t)].join(" "),
            ...(field.suggestion ? ["   " + t.probably + " " + showControls(field.suggestion)] : []),
          ]),
          "",
          t.notVerified,
        ];
      }

      function buildInspectionReceiptText(att) {
        const isClosed = !documentReader && !att.read;
        const lines = [
          "========================================================================",
          "SOUTH SUDAN REVENUE AUTHORITY (SSRA) — ATTACHMENT PREFLIGHT RECEIPT",
          "========================================================================",
          "Attachment ID     : " + att.id,
          "File Name         : " + att.name,
          "Detected Category : " + formatDocCategory(att.docType) + " (" + att.docType + ")",
          "File Size         : " + formatBytes(att.sizeBytes) + " (" + att.sizeBytes + " bytes)",
          "SHA-256 Digest    : " + (att.sha256Hex || "local_preflight"),
          "Client Preflight  : " + (att.status === "ready" ? "PASSED (format check only)" : "BLOCKED"),
          "Preflight Notes   : " + (att.findings && att.findings.length ? att.findings.join("; ") : "Client-side extension and header preflight passed."),
          "------------------------------------------------------------------------",
          ...(isClosed
            ? [
                "GOVERNANCE & TRUTHFULNESS NOTICE (OQ-017):",
                "Server-side OCR extraction, malware scanning, and automated tax figure",
                "reconciliation are disabled until SSRA approves OQ-017 providers.",
              ]
            : [docReadTexts().title + ":", ...readingReceiptLines(att), docReadTexts().noFigures]),
          "Official e-Tax portal: https://etax.nra.gov.ss/",
          "========================================================================",
        ];
        return lines.join("\\n");
      }

      function openDocInspectionModal(attId, triggerEl) {
        const att = openFiles().find((a) => a.id === attId);
        if (!att || !docModalBackdrop) return;
        inspectingAttachmentId = att.id;
        if (docModalTitleEl) docModalTitleEl.textContent = att.name;
        if (docModalBadgesEl) {
          setSafeHtml(
            docModalBadgesEl,
            '<span class="doc-modal-badge">' +
              escapeHtml(formatDocCategory(att.docType)) +
              "</span>" +
              '<span class="doc-modal-badge">' +
              escapeHtml(formatBytes(att.sizeBytes)) +
              "</span>" +
              '<span class="doc-modal-badge">' +
              escapeHtml("SHA-256: " + String(att.sha256Hex || "local").slice(0, 12) + "…") +
              "</span>",
          );
        }
        if (docModalPreflightEl) {
          docModalPreflightEl.textContent =
            att.findings && att.findings.length
              ? att.findings.join(" ")
              : "Client-side extension, filename BiDi, and header preflight passed. This is a format check only and does not show that the file is harmless.";
        }
        const reconEl = document.getElementById("doc-modal-recon-note");
        if (reconEl) {
          const hasRecon = Boolean(att.reconNote);
          reconEl.classList.toggle("is-hidden", !hasRecon);
          reconEl.textContent = att.reconNote || "";
        }
        if (docModalPromptsEl) {
          const promptsHtml = (att.prompts || [])
            .map(
              (p) =>
                '<button type="button" class="doc-modal-prompt-btn" data-doc-prompt="' +
                escapeHtml(p) +
                '">' +
                ICONS.sparkles +
                " <span>" +
                escapeHtml(p) +
                "</span></button>",
            )
            .join("");
          setSafeHtml(docModalPromptsEl, promptsHtml);
        }
        const copilotTitleEl = document.getElementById("doc-modal-copilot-title");
        const copilotStepsEl = document.getElementById("doc-modal-copilot-steps");
        if (copilotTitleEl) {
          copilotTitleEl.textContent =
            att.docType === "customs_declaration"
              ? "SSRA TANCIS++ Customs Co-Pilot Steps"
              : "SSRA Official e-Tax Co-Pilot Steps";
        }
        if (copilotStepsEl) {
          const steps =
            att.docType === "customs_declaration"
              ? [
                  "Confirm the 6-digit HS code and CIF valuation in USD on your commercial invoice.",
                  "Submit the declaration through a licensed clearing agent in TANCIS++.",
                ]
              : [
                  "Verify that you are on the official SSRA portal https://etax.nra.gov.ss/.",
                  "Pay strictly through designated commercial banks remitting to the Treasury Single Account (TSA).",
                ];
          setSafeHtml(
            copilotStepsEl,
            steps
              .map(
                (st, idx) =>
                  '<li class="doc-modal-prompt-btn"><span>' +
                  escapeHtml(idx + 1 + ". " + st) +
                  "</span></li>",
              )
              .join(""),
          );
        }
        showDocRead(att);
        askDocumentReader();
        openModal(docModalBackdrop, document.getElementById("close-doc-modal-btn"), triggerEl || composerAddBtn);
        const entry = modalStack[modalStack.length - 1];
        if (entry?.backdrop === docModalBackdrop) {
          entry.onClose = () => {
            inspectingAttachmentId = null;
            dialogReading?.abort();
            // The name of a file can be the name of a person, so the closed dialog keeps nothing of it.
            [docReadResultEl, docModalTitleEl, docModalBadgesEl, docModalPreflightEl].forEach((el) => el?.replaceChildren());
          };
        }
      }

      function downloadAttachmentReceipt(attId) {
        const att = openFiles().find((a) => a.id === attId);
        if (!att) return;
        const receipt = buildInspectionReceiptText(att);
        try {
          const blob = new Blob([receipt], { type: "text/plain;charset=utf-8" });
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = "ssra_inspection_" + att.name.replace(/\\.[^.]+$/, "") + ".txt";
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(url);
        } catch {}
        if (hintEl) hintEl.textContent = "Inspection receipt downloaded for " + att.name + ".";
      }

      composerAddBtn?.addEventListener("click", (e) => {
        openModal(addMenuBackdrop, document.getElementById("addmenu-upload-btn"), e.currentTarget);
      });
      document.getElementById("close-addmenu-btn")?.addEventListener("click", closeAllModals);
      addMenuBackdrop?.addEventListener("click", (e) => {
        if (e.target === addMenuBackdrop) closeAllModals();
      });
      document.getElementById("addmenu-upload-btn")?.addEventListener("click", () => {
        closeAllModals();
        composerFileInput?.click();
      });
      document.getElementById("addmenu-camera-btn")?.addEventListener("click", () => {
        closeAllModals();
        openModal(cameraModalBackdrop, document.getElementById("camera-fallback-file-btn"), composerAddBtn);
      });
      document.getElementById("close-camera-btn")?.addEventListener("click", closeAllModals);
      cameraModalBackdrop?.addEventListener("click", (e) => {
        if (e.target === cameraModalBackdrop) closeAllModals();
      });
      document.getElementById("camera-fallback-file-btn")?.addEventListener("click", () => {
        closeAllModals();
        composerCameraInput?.click();
      });
      composerFileInput?.addEventListener("change", (e) => {
        if (e.target.files?.length) handleAttachFiles(e.target.files);
        e.target.value = "";
      });
      composerCameraInput?.addEventListener("change", (e) => {
        if (e.target.files?.length) handleAttachFiles(e.target.files);
        e.target.value = "";
      });
      const composerDropOverlayEl = document.getElementById("composer-drop-overlay");
      // The element that the files entered last. Leaving any other one means that they are still here, also
      // if the element under the pointer was replaced in between.
      let lastEntered = null;
      const dragHasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
      const showDropPlace = (isShown) => {
        form?.classList.toggle("composer-drag-active", isShown);
        composerDropOverlayEl?.classList.toggle("is-hidden", !isShown);
      };
      // A file can be dropped anywhere. Without this the browser would open it in place of the page.
      document.addEventListener("dragenter", (e) => {
        if (!dragHasFiles(e)) return;
        e.preventDefault();
        lastEntered = e.target;
        if (attachmentsOn && !modalStack.length) showDropPlace(true);
      });
      document.addEventListener("dragover", (e) => {
        if (dragHasFiles(e)) e.preventDefault();
      });
      document.addEventListener("dragleave", (e) => {
        if (dragHasFiles(e) && e.target === lastEntered) showDropPlace(false);
      });
      document.addEventListener("drop", (e) => {
        if (!dragHasFiles(e)) return;
        e.preventDefault();
        showDropPlace(false);
        if (e.dataTransfer.files.length && !modalStack.length) handleAttachFiles(e.dataTransfer.files);
      });
      document.addEventListener("paste", (e) => {
        const files = Array.from(e.clipboardData?.files ?? []);
        if (!files.length || modalStack.length) return;
        // Some computers add the name or the place of a copied file as text. Other text is what the
        // visitor copied.
        const lines = e.clipboardData.getData("text/plain").split(/[\\r\\n]+/).map((line) => line.trim());
        const isPlaceOf = (line, name) =>
          line === name || (/^(?:file:|[/~]|\\\\|[a-z]:)/i.test(line) && /[/\\\\]$/.test(line.slice(0, -name.length)) && line.endsWith(name));
        if (lines.some((line) => line && !files.some((file) => isPlaceOf(line, file.name)))) return;
        e.preventDefault();
        handleAttachFiles(files);
      });
      const scrollLatestBtn = document.getElementById("scroll-to-latest-btn");
      msgList?.addEventListener("scroll", () => {
        if (!msgList || !scrollLatestBtn) return;
        const dist = msgList.scrollHeight - msgList.scrollTop - msgList.clientHeight;
        scrollLatestBtn.classList.toggle("is-hidden", dist < 72);
      });
      scrollLatestBtn?.addEventListener("click", () => {
        if (!msgList) return;
        const reduceMotion = Boolean(state.lowDataMode || window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
        msgList.lastElementChild?.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "end" });
        scrollLatestBtn.classList.add("is-hidden");
      });
      composerAttachmentsEl?.addEventListener("click", (e) => {
        const inspectBtn = e.target.closest("[data-inspect-att]");
        if (inspectBtn) {
          openDocInspectionModal(inspectBtn.getAttribute("data-inspect-att"), inspectBtn);
          return;
        }
        const removeBtn = e.target.closest("[data-remove-att]");
        if (removeBtn) {
          const rid = removeBtn.getAttribute("data-remove-att");
          const files = openFiles();
          const [removed] = files.splice(files.findIndex((a) => a.id === rid), 1);
          removed.read?.stop?.abort();
          renderComposerAttachments();
          if (hintEl) hintEl.textContent = "";
          announce(docReadTexts().chat.removed, interfaceLang());
          composerAddBtn?.focus();
        }
      });
      document.getElementById("close-doc-modal-btn")?.addEventListener("click", closeAllModals);
      document.getElementById("doc-modal-close-secondary-btn")?.addEventListener("click", closeAllModals);
      docModalBackdrop?.addEventListener("click", (e) => {
        if (e.target === docModalBackdrop) {
          closeAllModals();
          return;
        }
        const promptBtn = e.target.closest("[data-doc-prompt]");
        if (promptBtn) {
          const q = promptBtn.getAttribute("data-doc-prompt");
          closeAllModals();
          if (q) sendTurn(q, { withoutFiles: true });
        }
      });
      docReadBtn?.addEventListener("click", () => {
        const att = openFiles().find((a) => a.id === inspectingAttachmentId);
        if (att) readDocument(att);
      });
      docReadCancelBtn?.addEventListener("click", () => {
        openFiles().find((a) => a.id === inspectingAttachmentId)?.read?.stop?.abort();
      });
      docModalReportBtn?.addEventListener("click", () => {
        if (inspectingAttachmentId) downloadAttachmentReceipt(inspectingAttachmentId);
      });

      document.getElementById("export-conv-report-btn")?.addEventListener("click", () => {
        setHeaderKebabMenu(false, false);
        const activeConv = state.conversations.find((c) => c.id === state.activeId);
        const turns = (activeConv?.turns || []).map((t) => ({ ...t, content: screenTextOf(t) }));
        const canonical = JSON.stringify(turns.map((t) => ({ role: t.role, content: t.content })));
        let h1 = 0xdeadbeef ^ canonical.length;
        let h2 = 0x41c6ce57 ^ canonical.length;
        for (let i = 0; i < canonical.length; i += 1) {
          const ch = canonical.charCodeAt(i);
          h1 = Math.imul(h1 ^ ch, 2654435761);
          h2 = Math.imul(h2 ^ ch, 1597334677);
        }
        const digestHex =
          (h2 >>> 0).toString(16).padStart(8, "0") + (h1 >>> 0).toString(16).padStart(8, "0");
        const lines = [
          "========================================================================",
          "SOUTH SUDAN REVENUE AUTHORITY (SSRA) — CONVERSATION & TAX SUMMARY REPORT",
          "========================================================================",
          "Conversation Title : " + (activeConv?.title || "New Conversation"),
          "Thread ID          : " + (activeConv?.id || "local_session"),
          "Turns Recorded     : " + turns.length,
          "Integrity Digest   : " + digestHex,
          "------------------------------------------------------------------------",
        ];
        turns.forEach((t, idx) => {
          const scrubbed = String(t.content || "")
            .replace(/\\b(\\d{6})(\\d{4})\\b/g, "••••$2")
            .replace(/\\+211[ -]?\\d{3}[ -]?\\d{3}[ -]?\\d(\\d{2})\\b/g, "+211•••••••$1");
          lines.push("[" + (idx + 1) + "] " + (t.role === "user" ? "Taxpayer" : "SSRA Assist (Automated)") + ":");
          lines.push(scrubbed);
          if (Array.isArray(t.meta?.citations) && t.meta.citations.length > 0) {
            lines.push(
              "    Citations: " +
                t.meta.citations.map((c) => c.section_anchor || c.title || "").filter(Boolean).join(", "),
            );
          }
          lines.push("");
        });
        lines.push("------------------------------------------------------------------------");
        lines.push("STATUTORY DISCLAIMER: Informational guidance only; verify on https://etax.nra.gov.ss/.");
        lines.push("========================================================================");
        try {
          const blob = new Blob([lines.join("\\n")], { type: "text/plain;charset=utf-8" });
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = "ssra_conversation_report.txt";
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(url);
        } catch {}
        if (hintEl) hintEl.textContent = "Conversation report downloaded.";
      });

      // Show saved conversations (or the empty state) as soon as the page loads.
      renderApp();
    })();
  </script>
</body>
</html>`;
  return compactHtmlAssetBlocks(rawHtml);
}

async function readRequestBytes(req, maxBytes) {
  const chunks = [];
  let total = 0;
  for await (const chunk of req) {
    total += chunk.length;
    if (total > maxBytes) {
      throw new Error("PAYLOAD_TOO_LARGE");
    }
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

async function readRequestBody(req, maxBytes = 1_048_576) {
  return (await readRequestBytes(req, maxBytes)).toString("utf-8");
}

class InvalidTurnRequestError extends Error {}

const REQUEST_LIMITER = createRequestLimiter();
const documentSwitches = createDocumentSwitches();
const BUSY_RETRY_SECONDS = 5;
const JSON_ONLY = new Set(["application/json"]);

// Document reading (ADR-058). The bytes go to the core API and back comes what was read.
const MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
// A question about files that were read (ADR-061). The page sends their sealed texts with it.
const MAX_FILE_QUESTION_BYTES = 1024 * 1024;
const MAX_SEALED_TEXT_LENGTH = 300_000;
const MAX_ASKED_FILES = 3;
const FILE_QUESTION_TIME_LIMIT_MS = 30_000;
const DOCUMENT_TIME_LIMIT_MS = 150_000; // 30 s for the scan, 90 s for the reading, and the ways.
const DOCUMENT_BUSY_RETRY_SECONDS = 20;
const DOCUMENT_MEDIA_TYPES = new Set([
  "application/pdf",
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/tiff",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "text/plain",
]);
const DOCUMENT_STATUSES = new Set([409, 413, 415, 422, 429, 503, 504]); // Any other becomes 502.
// Why a document was not read. The page has a sentence for each of these words.
const DOCUMENT_REASONS = new Set([
  "too_large",
  "unsupported_kind",
  "malware_found",
  "encrypted_or_damaged_pdf",
  "unreadable_word_file",
  "no_pages",
  "empty_page",
  "image_too_large",
  "unreadable_image",
  "too_large_to_open",
  "unreadable_document",
  "busy",
  "daily_limit_reached",
  "scan_unavailable",
  "reading_unavailable",
  "time_limit_exceeded",
  "sealed_text_unknown",
]);

function sendTooManyRequests(res, secHeaders, error, retryAfterSeconds) {
  res.writeHead(429, {
    "Content-Type": "application/json",
    "Retry-After": String(retryAfterSeconds),
    ...secHeaders,
  });
  res.end(JSON.stringify({ error }));
}

/** Answers with 429 and returns true when this client has used up its requests for the group. */
function refuseOverLimit(req, res, secHeaders, group) {
  const retryAfterSeconds = REQUEST_LIMITER.retryAfter(req, group);
  if (retryAfterSeconds === 0) return false;
  sendTooManyRequests(res, secHeaders, "BFF_RATE_LIMITED", retryAfterSeconds);
  return true;
}

/**
 * Answers with 403 and returns true when the page of another origin sent this request. A program,
 * which sends neither `Sec-Fetch-Site` nor `Origin`, passes.
 */
function refuseOtherOrigin(req, res, headers, expectedOrigin, action) {
  const originCheck = isTrustedSameOriginPost(req, expectedOrigin);
  if (originCheck.ok) return false;
  res.writeHead(403, { "Content-Type": "application/json", ...headers });
  res.end(JSON.stringify({ error: `${originCheck.reason}_${action}_FORBIDDEN` }));
  return true;
}

/**
 * `refuseOverLimit` for the sign-in routes: a submitted form gets a page that a person can read.
 * Each route refuses foreign requests first, so another site cannot use up a visitor's tokens.
 */
function refuseSignInOverLimit(req, res, secHeaders, nonce) {
  const fetchMode = req.headers["sec-fetch-mode"];
  const isPageNavigation = fetchMode
    ? fetchMode === "navigate"
    : String(req.headers.accept ?? "")
        .toLowerCase()
        .includes("text/html");
  if (!isPageNavigation) return refuseOverLimit(req, res, secHeaders, "signIn");
  const retryAfterSeconds = REQUEST_LIMITER.retryAfter(req, "signIn");
  if (retryAfterSeconds === 0) return false;
  sendBodyWithCompression(
    req,
    res,
    429,
    {
      "Content-Type": "text/html; charset=utf-8",
      "Retry-After": String(retryAfterSeconds),
      ...secHeaders,
      "Cache-Control": "no-store",
    },
    renderSignInLimitHtml(nonce, retryAfterSeconds),
  );
  return true;
}

function renderSignInLimitHtml(nonce, retryAfterSeconds) {
  const wait = `${retryAfterSeconds} ${retryAfterSeconds === 1 ? "second" : "seconds"}`;
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Too many sign-in requests — SSRA Assist</title>
  <style nonce="${nonce}">
    body { margin: 0; padding: 24px 16px; background: #F8FAFC; color: #0F172A; font-family: "IBM Plex Sans", system-ui, -apple-system, sans-serif; line-height: 1.5; }
    main { max-width: 440px; margin: 0 auto; }
    h1 { font-size: 1.45rem; font-weight: 600; }
    a { display: inline-block; padding: 10px 0; color: #005DB4; font-weight: 600; }
    a:focus-visible { outline: 3px solid #005DB4; outline-offset: 2px; }
  </style>
</head>
<body>
  <main>
    <h1>Too many sign-in requests</h1>
    <p>Too many sign-in or registration requests came from your network connection in a short time. Your last request was not processed.</p>
    <p>Wait ${wait}, then start again from the sign-in page.</p>
    <a href="/signin">Back to the sign-in page</a>
  </main>
</body>
</html>`;
}

function mediaTypeOf(req) {
  return String(req.headers["content-type"] ?? "")
    .split(";")[0]
    .trim()
    .toLowerCase();
}

/**
 * Answers and returns true unless the body has one of the types and no browser says that another
 * site sent it. Clients that are not browsers send no `Sec-Fetch-Site`.
 */
function refuseForeignPost(req, res, secHeaders, errorPrefix, mediaTypes = JSON_ONLY) {
  if (!mediaTypes.has(mediaTypeOf(req))) {
    res.writeHead(415, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: `${errorPrefix}_UNSUPPORTED_MEDIA_TYPE` }));
    return true;
  }
  if (isCrossSiteRequest(req)) {
    res.writeHead(403, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: `${errorPrefix}_CROSS_SITE_FORBIDDEN` }));
    return true;
  }
  return false;
}

// Pass through only the content type and a delta-seconds Retry-After from upstream.
function upstreamResponseHeaders(upstream, fallbackContentType) {
  const headers = { "Content-Type": upstream.headers.get("content-type") ?? fallbackContentType };
  const retryAfter = upstream.headers.get("retry-after")?.trim();
  if (retryAfter && /^\d{1,6}$/.test(retryAfter)) headers["Retry-After"] = retryAfter;
  return headers;
}

function sanitizeBrowserTurnBody(rawBodyStr) {
  const parsed = JSON.parse(rawBodyStr);
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new InvalidTurnRequestError("INVALID_TURN_BODY");
  }
  if (
    parsed.thread_id !== undefined &&
    parsed.thread_id !== null &&
    (typeof parsed.thread_id !== "string" || !WEB_THREAD_ID_RE.test(parsed.thread_id))
  ) {
    throw new InvalidTurnRequestError("INVALID_THREAD_ID");
  }
  return JSON.stringify({
    message: typeof parsed.message === "string" ? parsed.message : "",
    locale: typeof parsed.locale === "string" ? parsed.locale : "en",
    channel: "web",
    // The caller gets this id back and can continue or delete the conversation with it.
    thread_id: parsed.thread_id ?? `thr_web_${crypto.randomBytes(16).toString("hex")}`,
    low_data_mode: Boolean(parsed.low_data_mode),
    auth_level: "ANONYMOUS",
    subject_ref: null,
  });
}

/** The core API answered in a form that the page does not know. */
class UnknownAnswerError extends Error {}

function known(isKnown, value) {
  if (!isKnown) throw new UnknownAnswerError();
  return value;
}
const knownMatch = (pattern, value) =>
  known(typeof value === "string" && pattern.test(value), value);
const WORD_RE = /^[a-z][a-z0-9_]{0,59}$/;
const knownWord = (value) => knownMatch(WORD_RE, value);
// For words that only explain a value. An odd one must not hide the value or the whole reading.
const wordOrOther = (value) => (typeof value === "string" && WORD_RE.test(value) ? value : "other");
const knownCount = (value) => known(Number.isSafeInteger(value) && value > 0, value);
// The API counts letters, and JavaScript counts an emoji twice.
const knownText = (value, maxLength) =>
  known(
    typeof value === "string" &&
      (value.length <= maxLength ||
        (value.length <= 2 * maxLength && [...value].length <= maxLength)),
    value,
  );
const knownList = (value, maxLength) =>
  known(Array.isArray(value) && value.length <= maxLength, value);
const wordsOrOther = (value) => knownList(value, 50).map(wordOrOther);

function publicDocumentCapability(answer) {
  if (answer.available !== true) {
    const reason = answer.closed_because;
    return { available: false, closed_because: reason == null ? null : knownWord(reason) };
  }
  return {
    available: true,
    closed_because: null,
    malware_scan: knownWord(answer.malware_scan),
    max_bytes: Math.min(knownCount(answer.max_bytes), MAX_DOCUMENT_BYTES),
    max_pages: knownCount(answer.max_pages),
    media_types: knownList(answer.media_types, 20).filter((type) => DOCUMENT_MEDIA_TYPES.has(type)),
    languages: wordsOrOther(answer.languages),
  };
}

/** Asks the core API whether this deployment reads documents. The switches do not count here. */
async function askDocumentCapability(traceparent) {
  try {
    const upstream = await fetch(`${INTERNAL_API_URL}/v1/documents/capability`, {
      headers: { Accept: "application/json", traceparent },
      signal: AbortSignal.timeout(15_000),
    });
    known(upstream.status === 200);
    return publicDocumentCapability(await upstream.json());
  } catch {
    return { available: false, closed_because: "unreachable" };
  }
}

function publicValue(value) {
  return {
    name: wordOrOther(value?.name),
    value: knownText(value.value, 500),
    status: wordOrOther(value.status),
    doubts: wordsOrOther(value.doubts),
    suggestion: value.suggestion == null ? null : knownText(value.suggestion, 500),
  };
}

const isSealedText = (value) =>
  typeof value === "string" &&
  value.length <= MAX_SEALED_TEXT_LENGTH &&
  /^[A-Za-z0-9_-]+$/.test(value);

/**
 * The parts of a reading that the page shows. The confidence of the model stays here, because people
 * take such a number for certainty. So do the positions on the page and the list of models.
 */
function publicDocumentReading(answer) {
  return {
    reading_id: knownMatch(/^[A-Za-z0-9_-]{1,64}$/, answer.reading_id),
    document_sha256: knownMatch(/^[0-9a-f]{64}$/, answer.document_sha256),
    kind: wordOrOther(answer.kind),
    malware_scan: knownWord(answer.malware_scan),
    legibility: knownWord(answer.legibility),
    advice: wordsOrOther(answer.advice),
    page_count: knownCount(answer.page_count),
    pages_read: knownCount(answer.pages_read),
    fields: knownList(answer.fields, 200).map((field) => ({
      ...publicValue(field),
      page: knownCount(field.page),
    })),
    reader_version: knownText(answer.reader_version, 40),
    // Without it the page shows the reading, and only questions about the file cannot be answered.
    sealed_text: isSealedText(answer.sealed_text) ? answer.sealed_text : null,
    // The page promises that the file is not kept, so an answer that does not say so is not shown.
    kept: known(answer.kept === false, false),
  };
}

const MAX_FILE_QUESTION_LENGTH = 4_096;

/** The known parts of a question about files, or `null` when it is not such a question. */
function publicFileQuestion(text) {
  let asked;
  try {
    asked = JSON.parse(text);
  } catch {
    return null;
  }
  const { question, language, just_attached, files } = asked ?? {};
  const isQuestion =
    typeof question === "string" &&
    question.trim() !== "" &&
    [...question].length <= MAX_FILE_QUESTION_LENGTH;
  const areFiles =
    Array.isArray(files) &&
    files.length >= 1 &&
    files.length <= MAX_ASKED_FILES &&
    // The page sends null in the place of a file that could not be read. If none could, the answer only
    // says whom the question was for.
    files.every((file) => file === null || isSealedText(file));
  if (!isQuestion || !areFiles) return null;
  return {
    question,
    language: SUPPORTED_LOCALES.has(language) ? language : "en",
    just_attached: just_attached === true,
    files,
  };
}

/** The parts of an answer from files that the page shows. The page inserts them as plain text. */
function publicFileAnswer(answer, fileCount) {
  const fileOf = ({ file }) => known(Number.isInteger(file) && file >= 0 && file < fileCount, file);
  const publicQuote = (quote) => ({
    file: fileOf(quote),
    page: knownCount(quote.page),
    text: knownText(quote.text, 400),
    is_doubted: quote.is_doubted !== false,
    is_heading: quote.is_heading === true,
    values: knownList(quote.values, 200).map(publicValue),
  });
  return {
    kind: wordOrOther(answer.kind),
    // When in doubt the visitor gets both answers.
    about: ["paper", "ssra"].includes(answer.about) ? answer.about : "both",
    looks_like: knownList(answer.looks_like, fileCount).map((guess) => ({
      file: fileOf(guess),
      document: wordOrOther(guess.document),
      quote: publicQuote(guess.quote),
    })),
    quotes: knownList(answer.quotes, 12).map(publicQuote),
    more: answer.more === true,
    warnings: wordsOrOther(answer.warnings),
  };
}

const MAX_FORGOTTEN_THREADS = 50;

function sanitizeForgetBody(rawBodyStr) {
  const ids = JSON.parse(rawBodyStr)?.thread_ids;
  if (
    !Array.isArray(ids) ||
    ids.length === 0 ||
    ids.length > MAX_FORGOTTEN_THREADS ||
    !ids.every((id) => typeof id === "string" && WEB_THREAD_ID_RE.test(id))
  ) {
    throw new InvalidTurnRequestError("INVALID_THREAD_IDS");
  }
  return JSON.stringify({ thread_ids: ids });
}

const OIDC_KEY_MATERIAL = createEd25519OidcKeyMaterial(
  process.env.SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM ?? "",
);
const KEYCLOAK_PKCE_CHALLENGE_RE = /^[A-Za-z0-9_-]{43}$/;
const KEYCLOAK_PKCE_VERIFIER_RE = /^[A-Za-z0-9._~-]{43,128}$/;
const KEYCLOAK_OPAQUE_STATE_RE = /^[\x21-\x7E]{16,256}$/;

const KEYCLOAK_USERS_STORE_PATH =
  process.env.SSRA_KEYCLOAK_USERS_FILE || "/tmp/ssra-keycloak-registered-users.json";
const KEYCLOAK_USERS_STORE = createRegisteredUsersStore(KEYCLOAK_USERS_STORE_PATH);
const KEYCLOAK_AUTH_CODES = new Map();
const KEYCLOAK_ACCESS_TOKENS = new Map();
const MAX_KEYCLOAK_JTIS = 4096;
const KEYCLOAK_REVOCATION_STORE = createDurableRevocationStore(
  process.env.SSRA_REVOCATION_STORE_PATH || "",
  { maxEntries: MAX_KEYCLOAK_JTIS * 2 },
);

const KEYCLOAK_ALLOWED_CLIENT_IDS = new Set(["ssra-staff-console", "ssra-web-bff"]);
const KEYCLOAK_STAFF_ALLOWED_ROUTES = new Set([
  "/agent",
  "/admin/tickets",
  "/calls",
  "/admin/discrepancies",
  "/admin/connectors",
]);
const KEYCLOAK_CONSOLE_ALL_ROUTES = new Set([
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

const KEYCLOAK_CONSOLE_ROUTE_ALIASES = Object.freeze({
  "/auditor": "/admin/audit",
  "/queue": "/agent",
  "/ops": "/admin",
});

function normalizeConsoleAliasPath(routePath) {
  const clean = String(routePath ?? "").trim();
  return KEYCLOAK_CONSOLE_ROUTE_ALIASES[clean] || clean;
}

function isConsoleRouteAllowedForRole(role, routePath) {
  const canonical = normalizeConsoleAliasPath(routePath);
  if (role === "ssra_admin" || role === "ssra_auditor") {
    return KEYCLOAK_CONSOLE_ALL_ROUTES.has(canonical);
  }
  if (role === "ssra_staff") {
    return KEYCLOAK_STAFF_ALLOWED_ROUTES.has(canonical);
  }
  return false;
}

function resolveKcTargetPathForRole(role, requestedReturnTo, fallbackLandingPath) {
  const defaultLanding =
    fallbackLandingPath ||
    (role === "ssra_admin"
      ? "/admin"
      : role === "ssra_staff"
        ? "/agent"
        : role === "ssra_auditor"
          ? "/analytics"
          : "/en");
  if (!requestedReturnTo) return defaultLanding;
  if (role === "verified_taxpayer") {
    const seg = requestedReturnTo.split("/").filter(Boolean)[0] ?? "";
    return SUPPORTED_LOCALES.has(seg) ? `/${seg}` : "/en";
  }
  const canonical = normalizeConsoleAliasPath(requestedReturnTo);
  return isConsoleRouteAllowedForRole(role, canonical) ? canonical : defaultLanding;
}

function isHttpsRequest(req) {
  const protoHdr = String(req.headers["x-forwarded-proto"] ?? "")
    .split(",")[0]
    ?.trim()
    .toLowerCase();
  return protoHdr === "https" || IS_HF_SPACE_EMBED;
}

function buildKcCookie(name, value, { secure, maxAge, pathVal = "/" }) {
  // RFC 6265bis §4.1.3 & OWASP ASVS 5.0 V3.3.1/V3.3.3: __Host- requires Secure, Path=/, and no Domain.
  const cookieName = secure ? `__Host-${name}` : name;
  const effectivePath = secure ? "/" : pathVal;
  const attrs = [
    `${cookieName}=${value}`,
    `Path=${effectivePath}`,
    "HttpOnly",
    "SameSite=Lax",
    `Max-Age=${maxAge}`,
  ];
  if (secure) attrs.push("Secure");
  return attrs.join("; ");
}

function readKcCookie(req, baseName) {
  return (
    readCookieValue(req.headers.cookie, `__Host-${baseName}`) ||
    readCookieValue(req.headers.cookie, baseName)
  );
}

function buildClearKcSessionCookies(secure) {
  const cookies = ["ssra_kc_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"];
  if (secure) {
    cookies.push("__Host-ssra_kc_session=; Path=/; HttpOnly; SameSite=Lax; Secure; Max-Age=0");
  }
  return cookies;
}

function buildClearKcFlowStateCookies(secure) {
  const cookies = [
    "ssra_kc_flow_state=; Path=/realms/ssra/protocol/openid-connect/session-exchange; HttpOnly; SameSite=Lax; Max-Age=0",
    "ssra_kc_flow_state=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0",
  ];
  if (secure) {
    cookies.push("__Host-ssra_kc_flow_state=; Path=/; HttpOnly; SameSite=Lax; Secure; Max-Age=0");
  }
  return cookies;
}

function isCrossSiteRequest(req) {
  const secFetchSite = String(req.headers["sec-fetch-site"] ?? "").toLowerCase();
  return !["", "same-origin", "same-site", "none"].includes(secFetchSite);
}

function isTrustedSameOriginPost(req, expectedOrigin) {
  const secFetchSite = String(req.headers["sec-fetch-site"] ?? "").toLowerCase();
  if (isCrossSiteRequest(req)) return { ok: false, reason: "CROSS_SITE" };
  const rawOrigin = req.headers.origin;
  if (rawOrigin !== undefined) {
    const cleanOrigin = String(rawOrigin).trim();
    if (cleanOrigin.toLowerCase() === "null") {
      // WHATWG Fetch: HTML <form method="POST"> from a same-origin page with
      // `Referrer-Policy: no-referrer` sends `Origin: null` alongside `Sec-Fetch-Site: same-origin`.
      // Reject `Origin: null` whenever Fetch Metadata does not prove `same-origin` (CVE-2026-27978).
      if (secFetchSite !== "same-origin") {
        return { ok: false, reason: "ORIGIN_MISMATCH" };
      }
      return { ok: true };
    }
    try {
      const parsedOrigin = new URL(cleanOrigin).origin.toLowerCase();
      if (parsedOrigin !== String(expectedOrigin).toLowerCase()) {
        return { ok: false, reason: "ORIGIN_MISMATCH" };
      }
    } catch {
      return { ok: false, reason: "ORIGIN_MISMATCH" };
    }
  }
  return { ok: true };
}

const KEYCLOAK_CLIENT_CALLBACK_PATHS = Object.freeze({
  "ssra-staff-console": ["/signin/callback"],
  "ssra-web-bff": ["/signin/callback"],
});

function validateKcRedirectUri(clientId, rawRedirectUri, scheme, hostHeader) {
  const allowedPaths = KEYCLOAK_CLIENT_CALLBACK_PATHS[clientId];
  if (!Array.isArray(allowedPaths)) return null;
  const trimmed = String(rawRedirectUri ?? "").trim();
  if (!trimmed || trimmed.includes("#") || trimmed.includes("?")) return null;
  for (const cbPath of allowedPaths) {
    const expectedAbsolute = `${scheme}://${hostHeader}${cbPath}`;
    if (timingSafeHexMatch(trimmed, expectedAbsolute)) {
      return trimmed;
    }
  }
  return null;
}

function consumeWebLogoutJti(jti, nowSec, expSec) {
  const ttlSeconds = Math.max(120, (Number(expSec) || nowSec + 120) - nowSec);
  return KEYCLOAK_REVOCATION_STORE.consumeOnce(`logout:${jti}`, ttlSeconds, nowSec * 1000);
}

function verifyKeycloakJwt(token, { allowExpired = false } = {}) {
  return OIDC_KEY_MATERIAL.verifyJwt(token, {
    expectedIssuer: KEYCLOAK_CANONICAL_ISSUER,
    allowExpired,
  });
}

function isKeycloakJtiRevoked(jti) {
  if (!jti) return false;
  return KEYCLOAK_REVOCATION_STORE.isRevoked(`revoked:${jti}`);
}

function resolveVerifiedKeycloakSession(token) {
  const clean = String(token ?? "").trim();
  if (!clean) return null;
  const pld = verifyKeycloakJwt(clean);
  if (!pld || isKeycloakJtiRevoked(pld.jti)) return null;
  const entry = KEYCLOAK_ACCESS_TOKENS.get(clean);
  if (!entry || Date.now() > entry.expiresAt) {
    if (entry) KEYCLOAK_ACCESS_TOKENS.delete(clean);
    return null;
  }
  return { account: entry.account, claims: pld };
}

function revokeKeycloakToken(token) {
  const clean = String(token ?? "").trim();
  if (!clean) return false;
  const existed = KEYCLOAK_ACCESS_TOKENS.delete(clean);
  const pld = verifyKeycloakJwt(clean, { allowExpired: true });
  if (pld?.jti) {
    const nowSec = Math.floor(Date.now() / 1000);
    const ttlSeconds = Math.max(60, (Number(pld.exp) || nowSec + 300) - nowSec);
    KEYCLOAK_REVOCATION_STORE.revoke(`revoked:${pld.jti}`, ttlSeconds, nowSec * 1000);
  }
  return existed;
}

function revokeKeycloakSessionsForSubject(sub) {
  const targetSub = String(sub ?? "").trim();
  if (!targetSub) return 0;
  let count = 0;
  for (const [tok, entry] of KEYCLOAK_ACCESS_TOKENS.entries()) {
    if (entry?.account?.staffId === targetSub) {
      revokeKeycloakToken(tok);
      count += 1;
    }
  }
  return count;
}

function revokeKeycloakSessionsForSid(sid) {
  const targetSid = String(sid ?? "").trim();
  if (!targetSid) return 0;
  let count = 0;
  for (const [tok, entry] of KEYCLOAK_ACCESS_TOKENS.entries()) {
    if (entry?.sid && timingSafeHexMatch(entry.sid, targetSid)) {
      revokeKeycloakToken(tok);
      count += 1;
    }
  }
  return count;
}

function escapeKcHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
    .replace(/\x60/g, "&#96;");
}

function timingSafeHexMatch(aHex, bHex) {
  return timingSafeStringEqual(aHex, bHex);
}

function readCookieValue(cookieHeader, targetName) {
  for (const part of String(cookieHeader ?? "").split(";")) {
    const eqIdx = part.indexOf("=");
    if (eqIdx <= 0) continue;
    const k = part.slice(0, eqIdx).trim();
    if (k === targetName) {
      return part.slice(eqIdx + 1).trim();
    }
  }
  return "";
}

function sanitizeKcReturnTo(raw) {
  const trimmed = String(raw ?? "").trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || !/^[A-Za-z0-9/_-]*$/.test(trimmed)) {
    return "";
  }
  const seg = trimmed.split("/")[1] || "";
  return ["signin", "signup", "api", "v1", "realms"].includes(seg) ? "" : trimmed;
}

function issueKeycloakAuthCode({
  clientId,
  redirectUri,
  codeChallenge,
  state,
  nonce,
  account,
  isNewRegistration = false,
}) {
  const now = Date.now();
  for (const [k, v] of KEYCLOAK_AUTH_CODES.entries()) {
    if (v.expiresAt <= now) KEYCLOAK_AUTH_CODES.delete(k);
  }
  if (KEYCLOAK_AUTH_CODES.size >= 1024) {
    const oldest = KEYCLOAK_AUTH_CODES.keys().next().value;
    if (oldest) KEYCLOAK_AUTH_CODES.delete(oldest);
  }
  const code = `kc_code_${crypto.randomBytes(24).toString("base64url")}`;
  KEYCLOAK_AUTH_CODES.set(code, {
    clientId,
    redirectUri,
    codeChallenge,
    state,
    nonce: nonce || "",
    account,
    isNewRegistration,
    expiresAt: now + 300_000,
  });
  return code;
}

function consumeKeycloakAuthCode(
  code,
  codeVerifier,
  expectedState = "",
  expectedClientId = "",
  expectedRedirectUri = "",
) {
  const cleanCode = String(code ?? "").trim();
  const cleanVerifier = String(codeVerifier ?? "").trim();
  const cleanExpectedState = String(expectedState ?? "").trim();
  const cleanExpectedClientId = String(expectedClientId ?? "").trim();
  const cleanExpectedRedirectUri = String(expectedRedirectUri ?? "").trim();
  if (
    !cleanCode ||
    !KEYCLOAK_PKCE_VERIFIER_RE.test(cleanVerifier) ||
    !cleanExpectedClientId ||
    !cleanExpectedRedirectUri
  ) {
    return null;
  }
  const record = KEYCLOAK_AUTH_CODES.get(cleanCode);
  // CVE-2026-1035: atomic single-use deletion before verification
  KEYCLOAK_AUTH_CODES.delete(cleanCode);
  if (!record || Date.now() > record.expiresAt) {
    return null;
  }
  if (!timingSafeHexMatch(cleanExpectedClientId, record.clientId)) {
    return null;
  }
  if (!timingSafeHexMatch(cleanExpectedRedirectUri, record.redirectUri)) {
    return null;
  }
  if (cleanExpectedState && !timingSafeHexMatch(cleanExpectedState, record.state)) {
    return null;
  }
  const computedChallenge = crypto
    .createHash("sha256")
    .update(cleanVerifier, "utf8")
    .digest("base64url");
  const expectedBuf = Buffer.from(record.codeChallenge, "utf8");
  const actualBuf = Buffer.from(computedChallenge, "utf8");
  if (expectedBuf.length !== actualBuf.length || !crypto.timingSafeEqual(expectedBuf, actualBuf)) {
    return null;
  }
  return record;
}

function signKeycloakJwt(payload) {
  return OIDC_KEY_MATERIAL.signJwt(payload, "JWT");
}

function mintKeycloakTokens(account, clientId, oidcNonce) {
  const nowSec = Math.floor(Date.now() / 1000);
  const jti = `kc_jti_${crypto.randomBytes(16).toString("hex")}`;
  const sid = `kc_sid_${crypto.randomBytes(16).toString("hex")}`;
  const baseClaims = {
    iss: KEYCLOAK_CANONICAL_ISSUER,
    sub: account.staffId,
    sid,
    aud: [clientId || "ssra-staff-console", "ssra-web-bff", "ssra-api"],
    azp: clientId || "ssra-staff-console",
    iat: nowSec,
    exp: nowSec + 300,
    jti,
    acr: "urn:ssra:acr:pwd-reference",
    email: account.email,
    email_verified: Boolean(account.emailVerified),
    preferred_username: account.username,
    name: account.displayName,
    office_code: account.officeCode,
    realm_access: { roles: [account.role] },
  };
  const accessToken = signKeycloakJwt({ ...baseClaims, scope: "openid profile email" });
  const idToken = signKeycloakJwt({
    ...baseClaims,
    ...(oidcNonce ? { nonce: oidcNonce } : {}),
  });
  if (KEYCLOAK_ACCESS_TOKENS.size >= 1024) {
    const oldest = KEYCLOAK_ACCESS_TOKENS.keys().next().value;
    if (oldest) KEYCLOAK_ACCESS_TOKENS.delete(oldest);
  }
  KEYCLOAK_ACCESS_TOKENS.set(accessToken, {
    account,
    sid,
    expiresAt: Date.now() + 300_000,
  });
  return { accessToken, idToken, sid, expiresIn: 300 };
}

function renderKeycloakRealmAuthHtml({
  nonce,
  mode = "signin",
  clientId = "ssra-staff-console",
  redirectUri = "/signin/callback",
  codeChallenge = "",
  state = "",
  oidcNonce = "",
  errorMsg = "",
}) {
  const isRegister = mode === "register";
  const switchQuery = new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    scope: "openid profile email",
    code_challenge: codeChallenge,
    code_challenge_method: "S256",
    state,
    ...(oidcNonce ? { nonce: oidcNonce } : {}),
    acr_values: "urn:ssra:acr:pwd-reference",
    ...(isRegister ? {} : { prompt: "create", screen_hint: "signup" }),
  }).toString();
  const switchHref = `/realms/ssra/protocol/openid-connect/auth?${switchQuery}`;

  return `<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <script nonce="${nonce}">${renderThemeBootstrapScript()}</script>
  <title>${isRegister ? "Register with SSRA Single Sign-On" : "Sign in to SSRA Single Sign-On"}</title>
  <style nonce="${nonce}">
    :root {
      --bg-0: #F8FAFC;
      --card-bg: #FFFFFF;
      --text-0: #0F172A;
      --text-1: #334155;
      --text-2: #475569;
      --border-1: #CBD5E1;
      --border-2: #94A3B8;
      --ssra-blue: #005DB4;
      --ssra-green: #078930;
      --btn-bg: #005DB4;
      --btn-hover: #004A91;
      --btn-ink: #FFFFFF;
      --surface-1: #F1F5F9;
      --danger-bg: #FEF2F2;
      --danger-border: #FECACA;
      --danger-ink: #991B1B;
    }
    :root[data-theme="dark"] {
      --bg-0: #0B1120;
      --card-bg: #111827;
      --text-0: #F8FAFC;
      --text-1: #E2E8F0;
      --text-2: #94A3B8;
      --border-1: #1E293B;
      --border-2: #334155;
      --btn-bg: #2563EB;
      --btn-hover: #1D4ED8;
      --surface-1: #1E293B;
      --danger-bg: #450A0A;
      --danger-border: #7F1D1D;
      --danger-ink: #FECACA;
    }
    :root[data-theme="high-contrast"] {
      --bg-0: #0A0C10;
      --card-bg: #0A0C10;
      --text-0: #F0F3F6;
      --text-1: #F0F3F6;
      --text-2: #D1D7E0;
      --border-1: #9EA7B3;
      --border-2: #F0F3F6;
      --ssra-blue: #71B7FF;
      --ssra-green: #26CD4D;
      --btn-bg: #71B7FF;
      --btn-hover: #9ACBFF;
      --btn-ink: #0A0C10;
      --surface-1: #151B23;
      --danger-bg: #2D0B0E;
      --danger-border: #FF9492;
      --danger-ink: #FF9492;
    }
    @media (forced-colors: active) {
      .kc-card, .kc-input, .kc-btn-primary, .kc-btn-secondary, .kc-error { border: 1px solid CanvasText; }
      :is(a, button, input):focus-visible { outline: 3px solid Highlight; outline-offset: 2px; }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100dvh;
      font-family: "IBM Plex Sans", system-ui, -apple-system, sans-serif;
      background: var(--bg-0);
      color: var(--text-0);
      display: grid;
      place-items: center;
      padding: 24px 16px;
    }
    .kc-wrap { width: 100%; max-width: 440px; display: flex; flex-direction: column; gap: 14px; }
    .kc-card {
      background: var(--card-bg);
      border: 1px solid var(--border-1);
      border-radius: 20px;
      padding: 28px 26px;
      box-shadow: 0 12px 32px rgba(15, 23, 42, 0.08);
    }
    .kc-brand { display: flex; align-items: center; justify-content: center; gap: 10px; margin-bottom: 14px; }
    .kc-crest {
      width: 38px;
      height: 38px;
      border-radius: 10px;
      background: var(--ssra-blue);
      color: #FFFFFF;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .kc-wordmark { font-weight: 600; font-size: 1rem; color: var(--text-0); }
    .kc-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.75rem;
      font-weight: 600;
      color: var(--ssra-green);
      background: var(--surface-1);
      padding: 4px 10px;
      border-radius: 999px;
      margin: 0 auto 10px;
    }
    .kc-head { text-align: center; margin-bottom: 20px; display: flex; flex-direction: column; align-items: center; }
    .kc-head h1 { margin: 0; font-size: 1.45rem; font-weight: 600; color: var(--text-0); }
    .kc-sub { margin: 6px 0 0; font-size: 0.85rem; line-height: 1.45; color: var(--text-2); }
    .kc-error {
      margin: 0 0 16px;
      padding: 10px 12px;
      border-radius: 10px;
      background: var(--danger-bg);
      border: 1px solid var(--danger-border);
      color: var(--danger-ink);
      font-size: 0.82rem;
      font-weight: 500;
    }
    .kc-form { display: grid; gap: 14px; }
    .kc-field { display: grid; gap: 6px; }
    .kc-label { font-size: 0.8125rem; font-weight: 500; color: var(--text-1); }
    .kc-input {
      min-height: 44px;
      padding: 10px 12px;
      border-radius: 10px;
      border: 1px solid var(--border-1);
      background: var(--card-bg);
      color: var(--text-0);
      font: inherit;
      font-size: 1rem;
    }
    .kc-input:focus { outline: 2px solid var(--ssra-blue); outline-offset: 1px; border-color: var(--ssra-blue); }
    .kc-btn-primary, .kc-btn-secondary {
      min-height: 44px;
      padding: 10px 14px;
      border-radius: 10px;
      font: inherit;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      text-decoration: none;
      width: 100%;
    }
    .kc-btn-primary {
      background: var(--btn-bg);
      color: var(--btn-ink);
      border: 1px solid transparent;
    }
    .kc-btn-primary:hover { background: var(--btn-hover); }
    .kc-btn-secondary {
      background: var(--surface-1);
      color: var(--text-0);
      border: 1px solid var(--border-1);
      justify-content: space-between;
      text-align: start;
      font-weight: 500;
    }
    .kc-btn-secondary:hover { border-color: var(--border-2); }
    .kc-foot {
      margin-top: 18px;
      padding-top: 14px;
      border-top: 1px solid var(--border-1);
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
      font-size: 0.82rem;
      color: var(--text-2);
    }
    .kc-foot a { color: var(--ssra-blue); font-weight: 600; text-decoration: none; }
    .kc-foot a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <main class="kc-wrap">
    <div class="kc-card">
      <div class="kc-brand">
        <span class="kc-crest" aria-hidden="true">${ICONS.ssraCrest}</span>
        <span class="kc-wordmark">SSRA Sovereign Identity</span>
      </div>
      <header class="kc-head">
        <span class="kc-badge">${ICONS.shieldCheck} Demo sign-in · Realm: ssra · PKCE S256</span>
        <h1>${isRegister ? "Register your SSRA account" : "Sign in with SSRA Single Sign-On"}</h1>
        <p class="kc-sub">${
          isRegister
            ? "Create a verified taxpayer account in the SSRA Keycloak realm and return directly to SSRA Assist."
            : "Authenticate via Keycloak OIDC + PKCE S256 with your SSRA account credentials."
        }</p>
      </header>
      ${errorMsg ? `<p class="kc-error" role="alert" data-testid="kc-auth-error">${escapeKcHtml(errorMsg)}</p>` : ""}
      ${
        isRegister
          ? `<form id="kc-register-form" class="kc-form" method="POST" action="/realms/ssra/protocol/openid-connect/auth" data-testid="keycloak-register-form">
              <input type="hidden" name="mode" value="register" />
              <input type="hidden" name="client_id" value="${escapeKcHtml(clientId)}" />
              <input type="hidden" name="redirect_uri" value="${escapeKcHtml(redirectUri)}" />
              <input type="hidden" name="code_challenge" value="${escapeKcHtml(codeChallenge)}" />
              <input type="hidden" name="code_challenge_method" value="S256" />
              <input type="hidden" name="state" value="${escapeKcHtml(state)}" />
              <input type="hidden" name="nonce" value="${escapeKcHtml(oidcNonce)}" />
              <div class="kc-field">
                <label class="kc-label" for="kc-reg-name">Full name or business name</label>
                <input class="kc-input" id="kc-reg-name" data-testid="kc-reg-name" type="text" name="name" autocomplete="name" required />
              </div>
              <div class="kc-field">
                <label class="kc-label" for="kc-reg-email">Email address</label>
                <input class="kc-input" id="kc-reg-email" data-testid="kc-reg-email" type="email" name="email" autocomplete="email" autocapitalize="none" spellcheck="false" placeholder="name@example.com" required />
              </div>
              <div class="kc-field">
                <label class="kc-label" for="kc-reg-password">Password</label>
                <input class="kc-input" id="kc-reg-password" data-testid="kc-reg-password" type="password" name="password" autocomplete="new-password" placeholder="At least 8 characters" required />
              </div>
              <button type="submit" class="kc-btn-primary" id="kc-reg-submit-btn" data-testid="kc-reg-submit-btn">Create account &amp; continue</button>
            </form>`
          : `<form id="kc-login-form" class="kc-form" method="POST" action="/realms/ssra/protocol/openid-connect/auth" data-testid="keycloak-login-form">
              <input type="hidden" name="mode" value="signin" />
              <input type="hidden" name="client_id" value="${escapeKcHtml(clientId)}" />
              <input type="hidden" name="redirect_uri" value="${escapeKcHtml(redirectUri)}" />
              <input type="hidden" name="code_challenge" value="${escapeKcHtml(codeChallenge)}" />
              <input type="hidden" name="code_challenge_method" value="S256" />
              <input type="hidden" name="state" value="${escapeKcHtml(state)}" />
              <input type="hidden" name="nonce" value="${escapeKcHtml(oidcNonce)}" />
              <div class="kc-field">
                <label class="kc-label" for="kc-login-username">Email or username</label>
                <input class="kc-input" id="kc-login-username" data-testid="kc-login-username" type="text" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="name@example.com" required />
              </div>
              <div class="kc-field">
                <label class="kc-label" for="kc-login-password">Password</label>
                <input class="kc-input" id="kc-login-password" data-testid="kc-login-password" type="password" name="password" autocomplete="current-password" required />
              </div>
              <button type="submit" class="kc-btn-primary" id="kc-login-submit-btn" data-testid="kc-login-submit-btn">Sign in with Keycloak SSO</button>
            </form>`
      }
      <footer class="kc-foot">
        <p>${
          isRegister
            ? `Already have an account? <a href="${escapeKcHtml(switchHref)}" data-testid="kc-switch-signin">Sign in</a>`
            : `Need a taxpayer account? <a href="${escapeKcHtml(switchHref)}" data-testid="kc-switch-register">Register with SSRA SSO</a>`
        }</p>
        <a href="/en">Back to SSRA Assist</a>
      </footer>
    </div>
  </main>
</body>
</html>`;
}

const server = http.createServer(async (req, res) => {
  const nonce = crypto.randomBytes(16).toString("base64");
  const secHeaders = buildSecurityHeaders(nonce);
  const method = String(req.method ?? "GET").toUpperCase();
  if (!ALLOWED_METHODS.has(method)) {
    res.writeHead(405, {
      "Content-Type": "application/json",
      Allow: "GET, HEAD, POST, OPTIONS",
      "Cache-Control": "no-store",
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
    if (
      !rawTarget.startsWith("/") ||
      rawTarget.includes("\0") ||
      rawTarget.toLowerCase().includes("%00")
    ) {
      throw new Error("INVALID_TARGET");
    }
    // Validate traversal and encoded path separators against the pathname segment only so
    // RFC 9207 `iss` and OAuth 2.1 `redirect_uri` query values (`https%3A%2F%2F...`) pass safely.
    const queryIdx = rawTarget.indexOf("?");
    const rawPath = queryIdx >= 0 ? rawTarget.slice(0, queryIdx) : rawTarget;
    const lowerRawPath = rawPath.toLowerCase();
    if (
      rawPath.includes("..") ||
      rawPath.includes("\\") ||
      lowerRawPath.includes("%2e") ||
      lowerRawPath.includes("%2f") ||
      lowerRawPath.includes("%5c")
    ) {
      throw new Error("INVALID_TARGET");
    }
    const decodedPath = decodeURIComponent(new URL(rawTarget, "http://127.0.0.1").pathname);
    pathname = path.posix.normalize(decodedPath);
    if (!pathname.startsWith("/") || pathname.includes("..")) {
      throw new Error("INVALID_TARGET");
    }
  } catch {
    res.writeHead(400, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: "INVALID_REQUEST_TARGET" }));
    return;
  }

  const isGetOrHead = method === "GET" || method === "HEAD";
  const traceparent = createTraceparent(req.headers.traceparent);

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
        service: "ssra-web",
      }),
    );
    return;
  }

  if (isGetOrHead && pathname === "/manifest.webmanifest") {
    res.writeHead(200, { "Content-Type": "application/manifest+json", ...secHeaders });
    res.end(
      JSON.stringify({
        name: "SSRA Assist — South Sudan Revenue Authority",
        short_name: "SSRA Assist",
        description: "Public AI assistant for general South Sudan Revenue Authority tax guidance.",
        id: "/",
        lang: "en",
        dir: "ltr",
        scope: "/",
        start_url: "/en",
        display: "standalone",
        background_color: SSRA_THEME_COLORS.light,
        theme_color: "#1E40AF",
      }),
    );
    return;
  }

  // The identity provider below is synthetic (its seeded passwords are public), so it exists only
  // in reference mode.
  const isCredentialPost = method === "POST" && (pathname === "/signin" || pathname === "/signup");
  if ((pathname.startsWith("/realms/ssra/") || isCredentialPost) && !isReferenceMode()) {
    res.writeHead(503, {
      "Content-Type": "application/json",
      ...secHeaders,
      "Cache-Control": "no-store",
    });
    res.end(method === "HEAD" ? undefined : JSON.stringify({ error: "SIGN_IN_UNAVAILABLE" }));
    return;
  }

  if (pathname.startsWith("/realms/ssra/")) {
    const secureReq = isHttpsRequest(req);
    const scheme = secureReq ? "https" : "http";
    const expectedOrigin = `${scheme}://${hostHeader}`;
    const realmBase = `${expectedOrigin}/realms/ssra`;
    const noStoreHeaders = {
      ...secHeaders,
      "Cache-Control": "no-store",
      Pragma: "no-cache",
    };

    if (isGetOrHead && pathname === "/realms/ssra/.well-known/openid-configuration") {
      res.writeHead(200, { "Content-Type": "application/json", ...secHeaders });
      res.end(
        method === "HEAD"
          ? undefined
          : JSON.stringify({
              issuer: KEYCLOAK_CANONICAL_ISSUER,
              authorization_endpoint: `${realmBase}/protocol/openid-connect/auth`,
              registration_endpoint: `${realmBase}/protocol/openid-connect/registrations`,
              token_endpoint: `${realmBase}/protocol/openid-connect/token`,
              userinfo_endpoint: `${realmBase}/protocol/openid-connect/userinfo`,
              end_session_endpoint: `${realmBase}/protocol/openid-connect/logout`,
              jwks_uri: `${realmBase}/protocol/openid-connect/certs`,
              pushed_authorization_request_endpoint: `${realmBase}/protocol/openid-connect/ext/par/request`,
              response_types_supported: ["code"],
              grant_types_supported: [
                "authorization_code",
                "urn:ietf:params:oauth:grant-type:token-exchange",
              ],
              subject_types_supported: ["public"],
              id_token_signing_alg_values_supported: ["EdDSA"],
              code_challenge_methods_supported: ["S256"],
              authorization_response_iss_parameter_supported: true,
              dpop_signing_alg_values_supported: ["ES256", "EdDSA"],
              acr_values_supported: ["urn:ssra:acr:pwd-reference"],
            }),
      );
      return;
    }

    if (isGetOrHead && pathname === "/realms/ssra/protocol/openid-connect/certs") {
      res.writeHead(200, { "Content-Type": "application/json", ...secHeaders });
      res.end(method === "HEAD" ? undefined : JSON.stringify(OIDC_KEY_MATERIAL.jwksDocument));
      return;
    }

    if (
      isGetOrHead &&
      (pathname === "/realms/ssra/protocol/openid-connect/auth" ||
        pathname === "/realms/ssra/protocol/openid-connect/registrations")
    ) {
      const urlObj = new URL(req.url ?? pathname, "http://127.0.0.1");
      const q = urlObj.searchParams;
      const clientId = (q.get("client_id") ?? "").trim();
      const rawRedirectUri = (q.get("redirect_uri") ?? "").trim();
      const redirectUri = validateKcRedirectUri(clientId, rawRedirectUri, scheme, hostHeader);
      const codeChallenge = (q.get("code_challenge") || "").trim();
      const codeChallengeMethod = (q.get("code_challenge_method") || "S256").trim();
      const stateParam = (q.get("state") || "").trim();
      const oidcNonce = (q.get("nonce") || "").trim();
      const promptParam = (q.get("prompt") || "").trim();
      const screenHint = (q.get("screen_hint") || "").trim();
      const isReg =
        pathname.endsWith("/registrations") || promptParam === "create" || screenHint === "signup";
      const clientValid = KEYCLOAK_ALLOWED_CLIENT_IDS.has(clientId);
      const paramsValid =
        clientValid &&
        Boolean(redirectUri) &&
        KEYCLOAK_PKCE_CHALLENGE_RE.test(codeChallenge) &&
        codeChallengeMethod === "S256" &&
        KEYCLOAK_OPAQUE_STATE_RE.test(stateParam);
      sendBodyWithCompression(
        req,
        res,
        paramsValid ? 200 : 400,
        { "Content-Type": "text/html; charset=utf-8", ...noStoreHeaders },
        renderKeycloakRealmAuthHtml({
          nonce,
          mode: isReg ? "register" : "signin",
          clientId: clientValid ? clientId : "ssra-staff-console",
          redirectUri: redirectUri || `${expectedOrigin}/signin/callback`,
          codeChallenge,
          state: stateParam,
          oidcNonce,
          errorMsg: paramsValid
            ? ""
            : !clientValid || !redirectUri
              ? "Invalid OAuth 2.1 client_id or unregistered redirect_uri (RFC 9700 exact match required)."
              : "Missing or invalid OAuth 2.1 PKCE S256 parameters (code_challenge, state). Start again from /signin or /signup.",
        }),
      );
      return;
    }

    if (
      method === "POST" &&
      (pathname === "/realms/ssra/protocol/openid-connect/auth" ||
        pathname === "/realms/ssra/protocol/openid-connect/registrations")
    ) {
      if (refuseOtherOrigin(req, res, noStoreHeaders, expectedOrigin, "AUTH")) return;
      if (refuseSignInOverLimit(req, res, secHeaders, nonce)) return;
      try {
        const rawBody = await readRequestBody(req);
        const form = new URLSearchParams(rawBody);
        const mode = (form.get("mode") || "signin").trim();
        const clientId = (form.get("client_id") ?? "").trim();
        const rawRedirectUri = (form.get("redirect_uri") ?? "").trim();
        const redirectUri = validateKcRedirectUri(clientId, rawRedirectUri, scheme, hostHeader);
        const codeChallenge = (form.get("code_challenge") || "").trim();
        const codeChallengeMethod = (form.get("code_challenge_method") || "S256").trim();
        const stateParam = (form.get("state") || "").trim();
        const oidcNonce = (form.get("nonce") || "").trim();

        if (
          !KEYCLOAK_ALLOWED_CLIENT_IDS.has(clientId) ||
          !redirectUri ||
          !KEYCLOAK_PKCE_CHALLENGE_RE.test(codeChallenge) ||
          codeChallengeMethod !== "S256" ||
          !KEYCLOAK_OPAQUE_STATE_RE.test(stateParam)
        ) {
          sendBodyWithCompression(
            req,
            res,
            400,
            { "Content-Type": "text/html; charset=utf-8", ...noStoreHeaders },
            renderKeycloakRealmAuthHtml({
              nonce,
              mode: mode === "register" ? "register" : "signin",
              clientId: KEYCLOAK_ALLOWED_CLIENT_IDS.has(clientId) ? clientId : "ssra-staff-console",
              redirectUri: redirectUri || `${expectedOrigin}/signin/callback`,
              codeChallenge,
              state: stateParam,
              oidcNonce,
              errorMsg:
                !KEYCLOAK_ALLOWED_CLIENT_IDS.has(clientId) || !redirectUri
                  ? "Invalid OAuth 2.1 client_id or unregistered redirect_uri (RFC 9700 exact match required)."
                  : "Invalid PKCE S256 code_challenge or OAuth state parameter.",
            }),
          );
          return;
        }

        let resolvedAccount = null;
        let isNewRegistration = false;

        if (mode === "register") {
          const regResult = await KEYCLOAK_USERS_STORE.registerTaxpayer({
            name: form.get("name") || "",
            email: form.get("email") || "",
            password: form.get("password") || "",
          });
          if (!regResult.ok) {
            sendBodyWithCompression(
              req,
              res,
              regResult.status,
              {
                "Content-Type": "text/html; charset=utf-8",
                ...noStoreHeaders,
                ...retryAfterHeader(regResult),
              },
              renderKeycloakRealmAuthHtml({
                nonce,
                mode: "register",
                clientId,
                redirectUri,
                codeChallenge,
                state: stateParam,
                oidcNonce,
                errorMsg: regResult.error,
              }),
            );
            return;
          }
          resolvedAccount = regResult.account;
          isNewRegistration = true;
        } else if (mode === "passkey") {
          // ADR-018 / NIST SP 800-63-4 AAL3: passwordless role-selection shortcuts are forbidden.
          sendBodyWithCompression(
            req,
            res,
            400,
            { "Content-Type": "text/html; charset=utf-8", ...noStoreHeaders },
            renderKeycloakRealmAuthHtml({
              nonce,
              mode: "signin",
              clientId,
              redirectUri,
              codeChallenge,
              state: stateParam,
              oidcNonce,
              errorMsg:
                "WebAuthn Passkey authentication requires a verified FIDO2 cryptographic assertion (NIST SP 800-63-4 AAL3 / OQ-014). Sign in with your account credentials.",
            }),
          );
          return;
        } else {
          const signIn = await KEYCLOAK_USERS_STORE.verifyCredentials(
            form.get("username") || "",
            form.get("password") || "",
          );
          if (!signIn.ok) {
            sendBodyWithCompression(
              req,
              res,
              signIn.status,
              {
                "Content-Type": "text/html; charset=utf-8",
                ...noStoreHeaders,
                ...retryAfterHeader(signIn),
              },
              renderKeycloakRealmAuthHtml({
                nonce,
                mode: "signin",
                clientId,
                redirectUri,
                codeChallenge,
                state: stateParam,
                oidcNonce,
                errorMsg: signIn.error,
              }),
            );
            return;
          }
          resolvedAccount = signIn.account;
        }

        const code = issueKeycloakAuthCode({
          clientId,
          redirectUri,
          codeChallenge,
          state: stateParam,
          nonce: oidcNonce,
          account: resolvedAccount,
          isNewRegistration,
        });
        const callbackQs = new URLSearchParams({
          code,
          state: stateParam,
          iss: KEYCLOAK_CANONICAL_ISSUER,
        }).toString();
        res.writeHead(303, {
          Location: `/signin/callback?${callbackQs}`,
          "Set-Cookie": buildKcCookie("ssra_kc_flow_state", stateParam, {
            secure: secureReq,
            maxAge: 300,
            pathVal: "/realms/ssra/protocol/openid-connect/session-exchange",
          }),
          ...noStoreHeaders,
        });
        res.end();
      } catch {
        res.writeHead(400, { "Content-Type": "application/json", ...noStoreHeaders });
        res.end(JSON.stringify({ error: "INVALID_KEYCLOAK_AUTH_REQUEST" }));
      }
      return;
    }

    if (method === "POST" && pathname === "/realms/ssra/protocol/openid-connect/token") {
      if (refuseOtherOrigin(req, res, noStoreHeaders, expectedOrigin, "AUTH")) return;
      if (refuseSignInOverLimit(req, res, secHeaders, nonce)) return;
      try {
        const rawBody = await readRequestBody(req);
        const params = rawBody.startsWith("{")
          ? new URLSearchParams(JSON.parse(rawBody))
          : new URLSearchParams(rawBody);
        const code = (params.get("code") ?? "").trim();
        const codeVerifier = (params.get("code_verifier") ?? "").trim();
        const clientId = (params.get("client_id") ?? "").trim();
        const redirectUri = (params.get("redirect_uri") ?? "").trim();
        const record =
          clientId && redirectUri
            ? consumeKeycloakAuthCode(code, codeVerifier, "", clientId, redirectUri)
            : null;
        if (!record) {
          res.writeHead(400, { "Content-Type": "application/json", ...noStoreHeaders });
          res.end(
            JSON.stringify({
              error: "invalid_grant",
              error_description:
                "Authorization code is expired, already used, client/redirect_uri mismatch, or PKCE S256 verification failed.",
            }),
          );
          return;
        }
        const tokens = mintKeycloakTokens(record.account, clientId, record.nonce);
        res.writeHead(200, { "Content-Type": "application/json", ...noStoreHeaders });
        res.end(
          JSON.stringify({
            access_token: tokens.accessToken,
            id_token: tokens.idToken,
            token_type: "Bearer",
            expires_in: tokens.expiresIn,
            scope: "openid profile email",
            account: {
              role: record.account.role,
              email: record.account.email,
              username: record.account.username,
              displayName: record.account.displayName,
              roleLabel: record.account.roleLabel,
              staffId: record.account.staffId,
              officeCode: record.account.officeCode,
              initials: record.account.initials,
              landingPath: record.account.landingPath,
            },
          }),
        );
      } catch {
        res.writeHead(400, { "Content-Type": "application/json", ...noStoreHeaders });
        res.end(JSON.stringify({ error: "invalid_request" }));
      }
      return;
    }

    if (method === "POST" && pathname === "/realms/ssra/protocol/openid-connect/session-exchange") {
      try {
        if (refuseOtherOrigin(req, res, noStoreHeaders, expectedOrigin, "SESSION_EXCHANGE")) return;
        if (refuseSignInOverLimit(req, res, secHeaders, nonce)) return;
        const rawBody = await readRequestBody(req);
        const params = new URLSearchParams(rawBody);
        const code = (params.get("code") ?? "").trim();
        const codeVerifier = (params.get("code_verifier") ?? "").trim();
        const stateParam = (params.get("state") ?? "").trim();
        const flowStateCookie = readKcCookie(req, "ssra_kc_flow_state");
        const clientId = (params.get("client_id") ?? "").trim();
        const redirectUri = (params.get("redirect_uri") ?? "").trim();
        const returnTo = sanitizeKcReturnTo(params.get("return_to"));
        const stateCookieOk = !flowStateCookie || timingSafeHexMatch(flowStateCookie, stateParam);
        const record =
          stateParam && stateCookieOk && clientId && redirectUri
            ? consumeKeycloakAuthCode(code, codeVerifier, stateParam, clientId, redirectUri)
            : null;
        if (!record) {
          res.writeHead(303, {
            Location: "/signin/callback?error=invalid_grant",
            ...noStoreHeaders,
          });
          res.end();
          return;
        }
        const tokens = mintKeycloakTokens(record.account, clientId, record.nonce);
        const targetPath = resolveKcTargetPathForRole(
          record.account.role,
          returnTo,
          record.account.landingPath,
        );
        sendBodyWithCompression(
          req,
          res,
          200,
          {
            "Content-Type": "text/html; charset=utf-8",
            "Set-Cookie": [
              buildKcCookie("ssra_kc_session", tokens.accessToken, {
                secure: secureReq,
                maxAge: 300,
                pathVal: "/",
              }),
              ...buildClearKcFlowStateCookies(secureReq),
            ],
            ...noStoreHeaders,
          },
          renderSessionHandoffHtml({
            nonce,
            account: record.account,
            targetPath,
          }),
        );
      } catch {
        res.writeHead(303, {
          Location: "/signin?error=session_exchange_failed",
          ...noStoreHeaders,
        });
        res.end();
      }
      return;
    }

    if (isGetOrHead && pathname === "/realms/ssra/protocol/openid-connect/userinfo") {
      const authHdr = String(req.headers.authorization ?? "").trim();
      const token = authHdr.startsWith("Bearer ") ? authHdr.slice(7).trim() : "";
      const verified = resolveVerifiedKeycloakSession(token);
      if (!verified) {
        res.writeHead(401, { "Content-Type": "application/json", ...noStoreHeaders });
        res.end(JSON.stringify({ error: "invalid_token" }));
        return;
      }
      res.writeHead(200, { "Content-Type": "application/json", ...noStoreHeaders });
      res.end(
        JSON.stringify({
          sub: verified.account.staffId,
          email: verified.account.email,
          email_verified: Boolean(verified.account.emailVerified),
          preferred_username: verified.account.username,
          name: verified.account.displayName,
          office_code: verified.account.officeCode,
          realm_access: { roles: [verified.account.role] },
          acr: verified.claims.acr || "urn:ssra:acr:pwd-reference",
        }),
      );
      return;
    }

    if (
      (isGetOrHead || method === "POST") &&
      pathname === "/realms/ssra/protocol/openid-connect/logout"
    ) {
      const secFetchSite = String(req.headers["sec-fetch-site"] ?? "").toLowerCase();
      const urlObj = new URL(req.url ?? pathname, "http://127.0.0.1");

      if (method === "POST") {
        if (refuseOtherOrigin(req, res, noStoreHeaders, expectedOrigin, "LOGOUT")) return;
        const activeToken = readKcCookie(req, "ssra_kc_session");
        revokeKeycloakToken(activeToken);
        const isAjaxLogout = String(req.headers["x-ssra-logout"] ?? "").trim() === "1";
        if (isAjaxLogout) {
          res.writeHead(200, {
            "Content-Type": "application/json",
            "Set-Cookie": buildClearKcSessionCookies(secureReq),
            "Clear-Site-Data": '"cookies", "storage"',
            ...noStoreHeaders,
          });
          res.end(JSON.stringify({ status: "logged_out" }));
          return;
        }
        let postTarget = "/signin";
        try {
          const rawLogoutBody = await readRequestBody(req);
          const formLogout = new URLSearchParams(rawLogoutBody);
          const rawPostRedirect = (formLogout.get("post_logout_redirect_uri") || "/signin").trim();
          if (
            rawPostRedirect === "/en" ||
            rawPostRedirect === "/signin" ||
            rawPostRedirect === "/signin?signed_out=1"
          ) {
            postTarget = rawPostRedirect;
          } else {
            const parsedPost = new URL(rawPostRedirect);
            if (
              parsedPost.origin.toLowerCase() === expectedOrigin.toLowerCase() &&
              (parsedPost.pathname === "/en" || parsedPost.pathname === "/signin")
            ) {
              postTarget =
                parsedPost.pathname === "/signin" &&
                parsedPost.searchParams.get("signed_out") === "1"
                  ? "/signin?signed_out=1"
                  : parsedPost.pathname;
            }
          }
        } catch {}
        res.writeHead(303, {
          Location: postTarget,
          "Set-Cookie": buildClearKcSessionCookies(secureReq),
          "Clear-Site-Data": '"cookies", "storage"',
          ...noStoreHeaders,
        });
        res.end();
        return;
      }

      // OWASP ASVS 5.0 V10.6.2: Block cross-site GET forced-logout DoS unless a valid
      // server-signed id_token_hint (with registered audience and matching the active browser
      // session when present) proves the logout originates from an authentic session.
      const idTokenHint = (urlObj.searchParams.get("id_token_hint") || "").trim();
      const rawHintClaims = idTokenHint
        ? verifyKeycloakJwt(idTokenHint, { allowExpired: true })
        : null;
      const hintAudList = Array.isArray(rawHintClaims?.aud)
        ? rawHintClaims.aud
        : typeof rawHintClaims?.aud === "string"
          ? [rawHintClaims.aud]
          : [];
      const hintClaims =
        rawHintClaims &&
        typeof rawHintClaims.sub === "string" &&
        hintAudList.some((a) => KEYCLOAK_ALLOWED_CLIENT_IDS.has(a))
          ? rawHintClaims
          : null;
      const activeToken = readKcCookie(req, "ssra_kc_session");
      const activeSession = resolveVerifiedKeycloakSession(activeToken);
      const hintMatchesActiveSession =
        !activeSession ||
        Boolean(hintClaims && timingSafeHexMatch(hintClaims.sub, activeSession.claims.sub));
      if (secFetchSite === "cross-site" && (!hintClaims || !hintMatchesActiveSession)) {
        res.writeHead(403, { "Content-Type": "application/json", ...noStoreHeaders });
        res.end(JSON.stringify({ error: "FORCED_LOGOUT_BLOCKED" }));
        return;
      }

      const rawRedirect = (urlObj.searchParams.get("post_logout_redirect_uri") || "/signin").trim();
      let target = "/signin";
      if (rawRedirect === "/en" || rawRedirect === "/signin") {
        target = rawRedirect;
      } else {
        try {
          const parsed = new URL(rawRedirect);
          if (
            parsed.origin.toLowerCase() === expectedOrigin.toLowerCase() &&
            (parsed.pathname === "/en" || parsed.pathname === "/signin")
          ) {
            target = parsed.pathname;
          }
        } catch {}
      }
      revokeKeycloakToken(activeToken);
      if (hintClaims?.sid) {
        revokeKeycloakSessionsForSid(hintClaims.sid);
      } else if (hintClaims?.sub && hintMatchesActiveSession) {
        revokeKeycloakSessionsForSubject(hintClaims.sub);
      }
      res.writeHead(303, {
        Location: target,
        "Set-Cookie": buildClearKcSessionCookies(secureReq),
        "Clear-Site-Data": '"cookies", "storage"',
        ...noStoreHeaders,
      });
      res.end();
      return;
    }

    res.writeHead(404, { "Content-Type": "application/json", ...noStoreHeaders });
    res.end(JSON.stringify({ error: "KEYCLOAK_REALM_ROUTE_NOT_FOUND" }));
    return;
  }

  if (
    isGetOrHead &&
    (pathname === "/signin" || pathname === "/signup" || pathname === "/signin/callback")
  ) {
    sendBodyWithCompression(
      req,
      res,
      200,
      { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
      renderOpsDashboardHtml(pathname, nonce, "/en", { keycloakSsoEnabled: isReferenceMode() }),
    );
    return;
  }

  if (method === "POST" && (pathname === "/signin" || pathname === "/signup")) {
    const secureReq = isHttpsRequest(req);
    const expectedOrigin = `${secureReq ? "https" : "http"}://${hostHeader}`;
    const noStoreHeaders = {
      ...secHeaders,
      "Cache-Control": "no-store",
      Pragma: "no-cache",
    };
    if (refuseOtherOrigin(req, res, noStoreHeaders, expectedOrigin, "AUTH")) return;
    if (refuseSignInOverLimit(req, res, secHeaders, nonce)) return;
    try {
      const rawBody = await readRequestBody(req);
      const form = new URLSearchParams(rawBody);
      if (pathname === "/signup") {
        const regResult = await KEYCLOAK_USERS_STORE.registerTaxpayer({
          name: form.get("name") || "",
          email: form.get("email") || "",
          password: form.get("password") || form.get("new-password") || "",
        });
        if (!regResult.ok) {
          sendBodyWithCompression(
            req,
            res,
            regResult.status,
            {
              "Content-Type": "text/html; charset=utf-8",
              ...noStoreHeaders,
              ...retryAfterHeader(regResult),
            },
            renderOpsDashboardHtml("/signup", nonce, "/en", {
              keycloakSsoEnabled: true,
              authError: regResult.error,
            }),
          );
          return;
        }
        const tokens = mintKeycloakTokens(regResult.account, "ssra-web-bff", "");
        sendBodyWithCompression(
          req,
          res,
          200,
          {
            "Content-Type": "text/html; charset=utf-8",
            "Set-Cookie": buildKcCookie("ssra_kc_session", tokens.accessToken, {
              secure: secureReq,
              maxAge: 300,
              pathVal: "/",
            }),
            ...noStoreHeaders,
          },
          renderSessionHandoffHtml({
            nonce,
            account: regResult.account,
            targetPath: "/en",
          }),
        );
        return;
      }

      const requestedNext = sanitizeKcReturnTo(form.get("next"));
      const signIn = await KEYCLOAK_USERS_STORE.verifyCredentials(
        form.get("username") || form.get("email") || "",
        form.get("password") || "",
      );
      if (!signIn.ok) {
        sendBodyWithCompression(
          req,
          res,
          signIn.status,
          {
            "Content-Type": "text/html; charset=utf-8",
            ...noStoreHeaders,
            ...retryAfterHeader(signIn),
          },
          renderOpsDashboardHtml("/signin", nonce, "/en", {
            keycloakSsoEnabled: true,
            nextPath: requestedNext,
            authError: signIn.error,
          }),
        );
        return;
      }
      const { account } = signIn;
      const tokens = mintKeycloakTokens(account, "ssra-staff-console", "");
      const targetPath = resolveKcTargetPathForRole(
        account.role,
        requestedNext,
        account.landingPath,
      );
      sendBodyWithCompression(
        req,
        res,
        200,
        {
          "Content-Type": "text/html; charset=utf-8",
          "Set-Cookie": buildKcCookie("ssra_kc_session", tokens.accessToken, {
            secure: secureReq,
            maxAge: 300,
            pathVal: "/",
          }),
          ...noStoreHeaders,
        },
        renderSessionHandoffHtml({
          nonce,
          account,
          targetPath,
        }),
      );
    } catch {
      res.writeHead(400, { "Content-Type": "application/json", ...noStoreHeaders });
      res.end(JSON.stringify({ error: "INVALID_AUTH_REQUEST" }));
    }
    return;
  }

  if (/^\/(?:admin|agent|calls|analytics|queue|auditor|ops)(?:\/|$)/.test(pathname)) {
    // Navigation heuristic only (not an authorization check): serves the Operations Console HTML
    // shell for browser document requests while keeping programmatic API probes at 404.
    const acceptHdr = String(req.headers.accept ?? "").toLowerCase();
    const isBrowserDocNav =
      acceptHdr.includes("text/html") || req.headers["sec-fetch-mode"] === "navigate";
    if (isGetOrHead && isBrowserDocNav) {
      // OWASP API5:2023 BFLA server-side isolation: normalize supported console aliases and,
      // when a verified Keycloak session cookie is present, redirect unauthorized roles away
      // from restricted console routes before rendering.
      const canonicalConsolePath = normalizeConsoleAliasPath(pathname);
      const verifiedSession = resolveVerifiedKeycloakSession(readKcCookie(req, "ssra_kc_session"));
      if (
        verifiedSession &&
        !isConsoleRouteAllowedForRole(verifiedSession.account.role, canonicalConsolePath)
      ) {
        res.writeHead(303, {
          Location: resolveKcTargetPathForRole(
            verifiedSession.account.role,
            "",
            verifiedSession.account.landingPath,
          ),
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end();
        return;
      }
      sendBodyWithCompression(
        req,
        res,
        200,
        { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
        renderOpsDashboardHtml(canonicalConsolePath, nonce, "/en", {
          keycloakSsoEnabled: isReferenceMode(),
          evalSummary: loadEvalSummaryFromRepo(),
        }),
      );
      return;
    }
    res.writeHead(404, {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      ...secHeaders,
    });
    res.end(JSON.stringify({ error: "NOT_FOUND" }));
    return;
  }

  if (isGetOrHead && pathname === "/.well-known/security.txt") {
    const body = [
      "Contact: mailto:security@ssra.gov.ss",
      "Expires: 2027-12-20T00:00:00.000Z",
      "Preferred-Languages: en, ar",
      "Policy: https://ssra.gov.ss/security-policy",
      "",
    ].join("\n");
    res.writeHead(200, {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "public, max-age=86400",
      ...secHeaders,
    });
    res.end(method === "HEAD" ? undefined : body);
    return;
  }

  if (
    pathname === "/metrics" ||
    pathname === "/openapi.json" ||
    pathname === "/mcp" ||
    pathname.startsWith("/mcp/") ||
    pathname === "/a2a" ||
    pathname.startsWith("/a2a/") ||
    pathname === "/internal" ||
    pathname.startsWith("/internal/")
  ) {
    res.writeHead(404, {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      ...secHeaders,
    });
    res.end(method === "HEAD" ? undefined : JSON.stringify({ error: "NOT_FOUND" }));
    return;
  }

  if (isGetOrHead && pathname === "/sw.js") {
    res.writeHead(200, {
      "Content-Type": "application/javascript; charset=utf-8",
      "Cache-Control": "no-cache, no-store, must-revalidate",
      ...secHeaders,
    });
    res.end(method === "HEAD" ? undefined : getServiceWorkerContent());
    return;
  }

  if (isGetOrHead && pathname === "/api/status") {
    try {
      const upstream = await fetch(`${INTERNAL_API_URL}/v1/admin/public-status`, {
        headers: { Accept: "application/json", traceparent },
        signal: AbortSignal.timeout(15_000),
      });
      const text = await upstream.text();
      res.writeHead(upstream.status, { "Content-Type": "application/json", ...secHeaders });
      res.end(text);
    } catch {
      res.writeHead(503, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ status: "degraded", service: "ssra-web" }));
    }
    return;
  }

  if (pathname === "/api/scorecard") {
    res.writeHead(403, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: "STAFF_CONSOLE_REQUIRED" }));
    return;
  }

  if (pathname === "/api/flags" || pathname === "/api/kill-switches") {
    res.writeHead(403, { "Content-Type": "application/json", ...secHeaders });
    res.end(JSON.stringify({ error: "STAFF_CONSOLE_REQUIRED" }));
    return;
  }

  if (method === "POST" && pathname === "/api/auth/backchannel-logout") {
    try {
      const rawBody = await readRequestBody(req);
      const tokenParam = rawBody.startsWith("{")
        ? String(JSON.parse(rawBody).logout_token ?? "")
        : String(new URLSearchParams(rawBody).get("logout_token") ?? "");
      const nowSec = Math.floor(Date.now() / 1000);
      const verified = verifyBackchannelLogoutJwt(tokenParam, {
        publicKeyPem: process.env.KEYCLOAK_LOGOUT_PUBLIC_KEY ?? "",
        expectedAudience: "ssra-web-bff",
        expectedIssuer: KEYCLOAK_CANONICAL_ISSUER,
        nowSec,
      });
      if (!verified.ok) {
        res.writeHead(400, {
          "Content-Type": "application/json",
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end(JSON.stringify({ error: verified.error }));
        return;
      }
      const pld = verified.claims;
      if (!consumeWebLogoutJti(pld.jti, nowSec, pld.exp)) {
        res.writeHead(400, {
          "Content-Type": "application/json",
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end(JSON.stringify({ error: "INVALID_BACKCHANNEL_LOGOUT_CLAIMS" }));
        return;
      }
      if (pld?.sid) {
        revokeKeycloakSessionsForSid(pld.sid);
      }
      if (pld?.sub) {
        revokeKeycloakSessionsForSubject(pld.sub);
      }
      res.writeHead(200, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        "Clear-Site-Data": '"cache", "cookies", "storage"',
        ...secHeaders,
      });
      res.end(JSON.stringify({ status: "logged_out", client_id: "ssra-web-bff" }));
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

  async function fetchUpstreamWithReloadRetry(url, init, maxAttempts = 3) {
    const isPost = String(init?.method || "GET").toUpperCase() === "POST";
    let lastErr;
    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        return await fetch(url, init);
      } catch (err) {
        lastErr = err;
        const isTimeout = err instanceof Error && err.name === "TimeoutError";
        const errCode =
          err && typeof err === "object" && "cause" in err ? err.cause?.code : undefined;
        const postSafeToRetry = !isPost || errCode === "ECONNREFUSED";
        if (isTimeout || !postSafeToRetry || attempt >= maxAttempts) {
          throw err;
        }
        await new Promise((resolve) => setTimeout(resolve, 250 * attempt));
      }
    }
    throw lastErr;
  }

  const browserPost = {
    "/api/turns": {
      group: "turns",
      sanitize: sanitizeBrowserTurnBody,
      upstreamPath: "/v1/turns",
    },
    "/api/conversations/forget": {
      group: "forget",
      sanitize: sanitizeForgetBody,
      upstreamPath: "/v1/conversations/forget",
    },
  }[pathname];
  if (method === "POST" && browserPost) {
    if (refuseForeignPost(req, res, secHeaders, "BFF_TURN")) return;
    if (refuseOverLimit(req, res, secHeaders, browserPost.group)) return;
    let releaseSlot;
    try {
      const safeBody = browserPost.sanitize(await readRequestBody(req));
      releaseSlot = REQUEST_LIMITER.takeSlot(req, browserPost.group);
      if (!releaseSlot) {
        sendTooManyRequests(res, secHeaders, "BFF_BUSY", BUSY_RETRY_SECONDS);
        return;
      }
      const upstreamUrl = `${INTERNAL_RUNTIME_URL}${browserPost.upstreamPath}`;
      const upstream = await fetchUpstreamWithReloadRetry(upstreamUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", traceparent },
        body: safeBody,
        signal: AbortSignal.timeout(15_000),
      });
      const text = await upstream.text();
      res.writeHead(upstream.status, {
        ...upstreamResponseHeaders(upstream, "application/json"),
        ...secHeaders,
      });
      res.end(text);
    } catch (err) {
      const code =
        err instanceof Error && err.message === "PAYLOAD_TOO_LARGE"
          ? 413
          : err instanceof SyntaxError || err instanceof InvalidTurnRequestError
            ? 400
            : 502;
      res.writeHead(code, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ error: "BFF_TURN_PROXY_ERROR" }));
    } finally {
      releaseSlot?.();
    }
    return;
  }

  if (isGetOrHead && pathname === "/api/voice/status") {
    try {
      const upstream = await fetchUpstreamWithReloadRetry(
        `${INTERNAL_RUNTIME_URL}/v1/voice/status`,
        {
          headers: { Accept: "application/json", traceparent },
          signal: AbortSignal.timeout(15_000),
        },
      );
      const text = await upstream.text();
      res.writeHead(upstream.status, {
        ...upstreamResponseHeaders(upstream, "application/json"),
        ...secHeaders,
      });
      res.end(method === "HEAD" ? undefined : text);
    } catch {
      res.writeHead(502, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ error: "BFF_VOICE_STATUS_PROXY_ERROR" }));
    }
    return;
  }

  if (
    method === "POST" &&
    (pathname === "/api/voice/tts" ||
      pathname === "/api/voice/asr" ||
      pathname === "/api/voice/receptionist/turn")
  ) {
    if (refuseForeignPost(req, res, secHeaders, "BFF_VOICE")) return;
    if (refuseOverLimit(req, res, secHeaders, "voice")) return;
    const upstreamPath = pathname.replace(/^\/api\/voice/, "/v1/voice");
    const maxBodyLimit = pathname === "/api/voice/asr" ? 3_145_728 : 1_048_576;
    let releaseSlot;
    try {
      const rawBodyStr = await readRequestBody(req, maxBodyLimit);
      const parsedBody = JSON.parse(rawBodyStr);
      if (parsedBody === null || typeof parsedBody !== "object" || Array.isArray(parsedBody)) {
        throw new InvalidTurnRequestError("INVALID_VOICE_BODY");
      }
      releaseSlot = REQUEST_LIMITER.takeSlot(req);
      if (!releaseSlot) {
        sendTooManyRequests(res, secHeaders, "BFF_BUSY", BUSY_RETRY_SECONDS);
        return;
      }
      const fwdHeaders = { "Content-Type": "application/json", traceparent };
      if (req.headers["x-voice-session-token"]) {
        const rawTok = String(req.headers["x-voice-session-token"]).trim();
        if (VALID_OPAQUE_HEADER_RE.test(rawTok)) {
          fwdHeaders["X-Voice-Session-Token"] = rawTok;
        }
      }
      const upstream = await fetch(`${INTERNAL_RUNTIME_URL}${upstreamPath}`, {
        method: "POST",
        headers: fwdHeaders,
        body: JSON.stringify(parsedBody),
        signal: AbortSignal.timeout(45_000),
      });
      const text = await upstream.text();
      res.writeHead(upstream.status, {
        ...upstreamResponseHeaders(upstream, "application/json"),
        ...secHeaders,
      });
      res.end(text);
    } catch (err) {
      const code =
        err instanceof Error && err.message === "PAYLOAD_TOO_LARGE"
          ? 413
          : err instanceof SyntaxError || err instanceof InvalidTurnRequestError
            ? 400
            : 502;
      res.writeHead(code, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ error: "BFF_VOICE_PROXY_ERROR" }));
    } finally {
      releaseSlot?.();
    }
    return;
  }

  const sendDocumentAnswer = (status, body, headers = {}) => {
    res.writeHead(status, {
      ...secHeaders,
      ...headers,
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
    });
    res.end(method === "HEAD" ? undefined : JSON.stringify(body));
  };

  const refuseDocument = (status, reason, headers) =>
    sendDocumentAnswer(status, { error: "BFF_DOCUMENT_NOT_READ", reason }, headers);

  /** Passes on the known parts of what the core API answered, and never its words about an error. */
  const passOnDocumentAnswer = async (upstream, knownParts) => {
    const answer = await upstream.json().catch((err) => {
      if (err instanceof SyntaxError) return null;
      throw err;
    });
    if (upstream.status === 200) {
      sendDocumentAnswer(200, knownParts(answer));
    } else if (DOCUMENT_STATUSES.has(upstream.status)) {
      const { "Retry-After": wait } = upstreamResponseHeaders(upstream, "");
      refuseDocument(
        upstream.status,
        DOCUMENT_REASONS.has(answer?.reason) ? answer.reason : undefined,
        wait ? { "Retry-After": wait } : {},
      );
    } else {
      refuseDocument(502);
    }
  };

  const refuseFailedDocument = (err) => {
    if (err?.message === "PAYLOAD_TOO_LARGE") refuseDocument(413, "too_large");
    else if (err?.name === "TimeoutError") refuseDocument(504, "time_limit_exceeded");
    else refuseDocument(502);
  };

  if (isGetOrHead && pathname === "/api/documents/capability") {
    const capability = documentSwitches.allowed("reading")
      ? await askDocumentCapability(traceparent)
      : { available: false, closed_because: "switched_off" };
    sendDocumentAnswer(capability.closed_because === "unreachable" ? 503 : 200, {
      ...capability,
      attachments: documentSwitches.allowed("attachments"),
    });
    return;
  }

  // The switches of the admin dashboard (ADR-059). Outside reference mode this server has no staff
  // sign-in (OQ-014), so nobody can reach them there.
  if (pathname === "/api/admin/document-switches") {
    const isChange = method === "POST";
    const refuse = (status, error) => sendDocumentAnswer(status, { error });
    if (isChange) {
      const ownOrigin = `${isHttpsRequest(req) ? "https" : "http"}://${hostHeader}`;
      if (refuseForeignPost(req, res, secHeaders, "BFF_SWITCH")) return;
      if (refuseOtherOrigin(req, res, secHeaders, ownOrigin, "BFF_SWITCH")) return;
    }
    if (!isReferenceMode()) {
      refuse(403, "STAFF_CONSOLE_REQUIRED");
      return;
    }
    const session = resolveVerifiedKeycloakSession(readKcCookie(req, "ssra_kc_session"));
    if (!session) {
      refuse(401, "STAFF_SESSION_REQUIRED");
      return;
    }
    const { role, staffId, displayName } = session.account;
    const canChange = role === "ssra_admin";
    if (!canChange && (isChange || role !== "ssra_auditor")) {
      refuse(403, "ADMIN_ROLE_REQUIRED");
      return;
    }
    if (refuseOverLimit(req, res, secHeaders, "turns")) return;
    if (isChange) {
      let wanted;
      try {
        wanted = JSON.parse(await readRequestBody(req, 1_024));
      } catch {}
      if (!DOCUMENT_SWITCHES.includes(wanted?.name) || typeof wanted.on !== "boolean") {
        refuse(400, "INVALID_SWITCH");
        return;
      }
      if (documentSwitches.set(wanted.name, wanted.on, displayName)) {
        const change = { event: "document_switch_changed", switch: wanted.name, on: wanted.on };
        const at = new Date().toISOString();
        process.stderr.write(`${JSON.stringify({ ...change, staff_id: staffId, at })}\n`);
      }
    }
    const { available, closed_because, malware_scan } = await askDocumentCapability(traceparent);
    sendDocumentAnswer(200, {
      switches: documentSwitches.view(),
      deployment: { available, closed_because, malware_scan },
      can_change: canChange,
      observed_at: new Date().toISOString(),
    });
    return;
  }

  if (method === "POST" && pathname === "/api/documents/check") {
    const ownOrigin = `${isHttpsRequest(req) ? "https" : "http"}://${hostHeader}`;
    if (refuseForeignPost(req, res, secHeaders, "BFF_DOCUMENT", DOCUMENT_MEDIA_TYPES)) return;
    // A browser sends plain text to another site without asking that site first.
    if (refuseOtherOrigin(req, res, secHeaders, ownOrigin, "BFF_DOCUMENT")) return;
    if (!documentSwitches.allowed("reading")) {
      refuseDocument(503, "reading_unavailable");
      return;
    }
    if (Number(req.headers["content-length"]) > MAX_DOCUMENT_BYTES) {
      refuseDocument(413, "too_large");
      return;
    }
    // The place is taken before the document arrives, so that only so many are in memory.
    const releaseSlot = REQUEST_LIMITER.takeSlot(req, "documents");
    if (!releaseSlot) {
      sendTooManyRequests(res, secHeaders, "BFF_BUSY", DOCUMENT_BUSY_RETRY_SECONDS);
      return;
    }
    const visitor = new AbortController();
    res.on("close", () => visitor.abort());
    try {
      if (refuseOverLimit(req, res, secHeaders, "documents")) return;
      const document = await readRequestBytes(req, MAX_DOCUMENT_BYTES);
      // Somebody may have switched reading off while the document was on its way.
      if (!documentSwitches.allowed("reading")) {
        refuseDocument(503, "reading_unavailable");
        return;
      }
      const stated = new URL(req.url, "http://127.0.0.1").searchParams.get("language");
      const language = SUPPORTED_LOCALES.has(stated) ? stated : "en";
      const upstream = await fetch(`${INTERNAL_API_URL}/v1/documents/check?language=${language}`, {
        method: "POST",
        headers: {
          "Content-Type": mediaTypeOf(req),
          Accept: "application/json",
          traceparent,
        },
        body: document,
        signal: AbortSignal.any([visitor.signal, AbortSignal.timeout(DOCUMENT_TIME_LIMIT_MS)]),
      });
      await passOnDocumentAnswer(upstream, publicDocumentReading);
    } catch (err) {
      refuseFailedDocument(err);
    } finally {
      releaseSlot();
    }
    return;
  }

  // A question about files that were read before (ADR-061). Neither the question nor the answer is kept
  // or written into the log, and no language model sees them.
  if (method === "POST" && pathname === "/api/documents/ask") {
    const ownOrigin = `${isHttpsRequest(req) ? "https" : "http"}://${hostHeader}`;
    if (refuseForeignPost(req, res, secHeaders, "BFF_DOCUMENT")) return;
    if (refuseOtherOrigin(req, res, secHeaders, ownOrigin, "BFF_DOCUMENT")) return;
    if (!documentSwitches.allowed("reading")) {
      refuseDocument(503, "reading_unavailable");
      return;
    }
    if (refuseOverLimit(req, res, secHeaders, "turns")) return;
    const visitor = new AbortController();
    res.on("close", () => visitor.abort());
    let releaseSlot;
    try {
      const asked = publicFileQuestion(await readRequestBody(req, MAX_FILE_QUESTION_BYTES));
      if (!asked) {
        refuseDocument(422);
        return;
      }
      // Somebody may have switched reading off while the question was on its way.
      if (!documentSwitches.allowed("reading")) {
        refuseDocument(503, "reading_unavailable");
        return;
      }
      releaseSlot = REQUEST_LIMITER.takeSlot(req, "fileQuestions");
      if (!releaseSlot) {
        sendTooManyRequests(res, secHeaders, "BFF_BUSY", BUSY_RETRY_SECONDS);
        return;
      }
      const upstream = await fetch(`${INTERNAL_API_URL}/v1/documents/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", traceparent },
        body: JSON.stringify(asked),
        signal: AbortSignal.any([visitor.signal, AbortSignal.timeout(FILE_QUESTION_TIME_LIMIT_MS)]),
      });
      await passOnDocumentAnswer(upstream, (answer) =>
        publicFileAnswer(answer, asked.files.length),
      );
    } catch (err) {
      refuseFailedDocument(err);
    } finally {
      releaseSlot?.();
    }
    return;
  }

  if (method === "POST" && pathname === "/api/chat/stream") {
    if (refuseForeignPost(req, res, secHeaders, "BFF_TURN")) return;
    if (refuseOverLimit(req, res, secHeaders, "turns")) return;
    let releaseSlot;
    const ac = new AbortController();
    let inactivityTimer;
    const resetInactivityTimeout = () => {
      clearTimeout(inactivityTimer);
      inactivityTimer = setTimeout(() => ac.abort(), 15_000);
    };
    try {
      const safeBody = sanitizeBrowserTurnBody(await readRequestBody(req));
      releaseSlot = REQUEST_LIMITER.takeSlot(req);
      if (!releaseSlot) {
        sendTooManyRequests(res, secHeaders, "BFF_BUSY", BUSY_RETRY_SECONDS);
        return;
      }
      // The wait starts here, so a slowly sent body cannot shorten the time that the slot is held.
      resetInactivityTimeout();
      const upstream = await fetchUpstreamWithReloadRetry(
        `${INTERNAL_RUNTIME_URL}/v1/agui/stream`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream", traceparent },
          body: safeBody,
          signal: ac.signal,
        },
      );
      // The runtime answers when the turn is done, and an abort before that does not stop the turn.
      // So only from here on does a reader who leaves end the call and give back its slot.
      if (res.destroyed) {
        ac.abort();
        return;
      }
      res.on("close", () => ac.abort());
      resetInactivityTimeout();
      res.writeHead(upstream.status, {
        "Content-Type": upstream.headers.get("content-type") ?? "text/event-stream",
        "X-Accel-Buffering": "no",
        ...secHeaders,
      });
      if (upstream.body) {
        for await (const chunk of upstream.body) {
          resetInactivityTimeout();
          if (res.destroyed) {
            break;
          }
          res.write(chunk);
        }
      }
      res.end();
    } catch (err) {
      if (!res.headersSent) {
        const code =
          err instanceof Error && err.message === "PAYLOAD_TOO_LARGE"
            ? 413
            : err instanceof SyntaxError || err instanceof InvalidTurnRequestError
              ? 400
              : 502;
        res.writeHead(code, { "Content-Type": "application/json", ...secHeaders });
        res.end(JSON.stringify({ error: "BFF_STREAM_PROXY_ERROR" }));
      } else {
        res.end();
      }
    } finally {
      clearTimeout(inactivityTimer);
      releaseSlot?.();
    }
    return;
  }

  if (pathname.startsWith("/v1/")) {
    if (pathname === "/v1/analytics/feedback" && method === "OPTIONS") {
      res.writeHead(204, {
        Allow: "POST, OPTIONS",
        "Cache-Control": "no-store",
        ...secHeaders,
      });
      res.end();
      return;
    }
    if (pathname !== "/v1/analytics/feedback" || method !== "POST") {
      res.writeHead(403, {
        "Content-Type": "application/json",
        "Cache-Control": "no-store",
        ...secHeaders,
      });
      res.end(JSON.stringify({ error: "PUBLIC_BFF_ROUTE_NOT_ALLOWED" }));
      return;
    }
    if (refuseForeignPost(req, res, secHeaders, "BFF_FEEDBACK")) return;
    if (refuseOverLimit(req, res, secHeaders, "forget")) return;
    const upstreamBase = INTERNAL_API_URL;
    let releaseSlot;
    try {
      const hasBody = method === "POST";
      const bodyStr = hasBody ? await readRequestBody(req) : undefined;
      const fwdHeaders = { Accept: req.headers.accept ?? "application/json", traceparent };
      if (hasBody) {
        fwdHeaders["Content-Type"] = "application/json";
      }
      for (const hName of ["last-event-id", "idempotency-key"]) {
        if (req.headers[hName]) {
          const rawVal = String(req.headers[hName]).trim();
          if (!VALID_OPAQUE_HEADER_RE.test(rawVal)) {
            res.writeHead(400, { "Content-Type": "application/json", ...secHeaders });
            res.end(JSON.stringify({ error: "INVALID_HEADER_VALUE" }));
            return;
          }
          fwdHeaders[hName] = rawVal;
        }
      }
      releaseSlot = REQUEST_LIMITER.takeSlot(req, "forget");
      if (!releaseSlot) {
        sendTooManyRequests(res, secHeaders, "BFF_BUSY", BUSY_RETRY_SECONDS);
        return;
      }
      const upstream = await fetch(`${upstreamBase}${pathname}`, {
        method,
        headers: fwdHeaders,
        body: bodyStr,
        signal: AbortSignal.timeout(15_000),
      });
      const text = await upstream.text();
      res.writeHead(upstream.status, {
        "Content-Type": upstream.headers.get("content-type") ?? "application/json",
        ...secHeaders,
      });
      res.end(text);
    } catch (err) {
      const code = err instanceof Error && err.message === "PAYLOAD_TOO_LARGE" ? 413 : 502;
      res.writeHead(code, { "Content-Type": "application/json", ...secHeaders });
      res.end(JSON.stringify({ error: "UPSTREAM_V1_PROXY_ERROR" }));
    } finally {
      releaseSlot?.();
    }
    return;
  }

  if (pathname === "/api" || pathname.startsWith("/api/")) {
    const allowedApiMethods = KNOWN_WEB_API_METHODS[pathname];
    if (allowedApiMethods) {
      const allowHeader = `${allowedApiMethods}, OPTIONS`;
      if (method === "OPTIONS") {
        res.writeHead(204, {
          Allow: allowHeader,
          "Cache-Control": "no-store",
          ...secHeaders,
        });
        res.end();
        return;
      }
      res.writeHead(405, {
        "Content-Type": "application/json",
        Allow: allowHeader,
        "Cache-Control": "no-store",
        ...secHeaders,
      });
      res.end(method === "HEAD" ? undefined : JSON.stringify({ error: "METHOD_NOT_ALLOWED" }));
      return;
    }
    res.writeHead(404, {
      "Content-Type": "application/json",
      "Cache-Control": "no-store",
      ...secHeaders,
    });
    res.end(method === "HEAD" ? undefined : JSON.stringify({ error: "API_ROUTE_NOT_FOUND" }));
    return;
  }

  if (method === "OPTIONS") {
    res.writeHead(204, {
      Allow: "GET, HEAD, OPTIONS",
      "Cache-Control": "no-store",
      ...secHeaders,
    });
    res.end();
    return;
  }

  if (!isGetOrHead) {
    res.writeHead(405, {
      "Content-Type": "application/json",
      Allow: "GET, HEAD, OPTIONS",
      "Cache-Control": "no-store",
      ...secHeaders,
    });
    res.end(JSON.stringify({ error: "METHOD_NOT_ALLOWED" }));
    return;
  }

  const seg = pathname.split("/").filter(Boolean)[0] ?? "";
  const locale = SUPPORTED_LOCALES.has(seg)
    ? seg
    : negotiateAcceptLanguage(req.headers["accept-language"]);
  sendBodyWithCompression(
    req,
    res,
    200,
    { "Content-Type": "text/html; charset=utf-8", ...secHeaders },
    renderPwaShellHtml(locale, nonce, { attachmentsOn: documentSwitches.allowed("attachments") }),
  );
});

server.headersTimeout = 15_000;
server.requestTimeout = 35_000;
server.keepAliveTimeout = 5_000;

// Inside Docker's 10 s stop grace, so an answer in flight can finish before SIGKILL.
const SHUTDOWN_GRACE_MS = 9_000;
function shutdownGracefully() {
  // Kept-alive sockets become idle as their last answer ends; close them then, not 5 s later.
  setInterval(() => server.closeIdleConnections(), 250).unref();
  const forceTimer = setTimeout(() => {
    process.stderr.write("ssra-web: forced exit with requests still open after 9 s\n");
    process.exit(0);
  }, SHUTDOWN_GRACE_MS);
  forceTimer.unref?.();
  server.close(() => process.exit(0));
}
process.on("SIGTERM", shutdownGracefully);
process.on("SIGINT", shutdownGracefully);

server.listen(PORT, HOSTNAME, () => {
  process.stdout.write(`ssra-web listening on http://${HOSTNAME}:${PORT}\n`);
});
