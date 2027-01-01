/**
 * SSRA Assist Operations Console Preview & Staff Sidebar Design System (`packages/ui/ops-console.js`).
 *
 * Shares the public assistant's visual language (`apps/web/server.js`):
 * - IBM Plex Sans (400/500/600), white canvas with the indigo top glow, `#1E40AF` rail with pill rows
 * - Pill buttons with ghost hovers and a spring press; white cards with hairline borders and soft shadows
 * - Status readings are plain text in text-safe inks (no capsules, no leading-edge colour bars)
 * - Collapsible `.staff-rail` (`56px` collapsed / `248px` expanded, `always-open` vs `hover` mode)
 * - 4-group navigation hierarchy (`Work` / `Audit` / `Configure` / `Observe`) + `AccountMenu` upward popover
 * - `CommandPalette` (`⌘K` / `Ctrl+K`) modal with keyboard navigation and role-scoped destinations
 * - Light (default), Dark and High contrast themes
 * - Explicit non-operational preview until authenticated staff sessions and provenance-bearing data are available
 */

import { ICONS } from "./icons.js";
import { isReferenceMode } from "./server-auth.js";
import {
  renderThemeBootstrapScript,
  SSRA_PALETTE,
  SSRA_THEME_COLORS,
  SSRA_THEME_STORAGE_KEY,
  SSRA_TOKENS_CSS,
} from "./theme.js";

const DARK = SSRA_PALETTE.dark;
const HC = SSRA_PALETTE["high-contrast"];

const OPS_ROUTE_PREFIXES = [
  "/admin",
  "/agent",
  "/calls",
  "/analytics",
  "/queue",
  "/auditor",
  "/ops",
  "/signin",
  "/signup",
];

// Preview destinations. Every route renders the same non-operational preview card.
const DESTINATIONS = [
  {
    href: "/admin",
    label: "Operations overview",
    navLabel: "Overview",
    group: "Work",
    icon: ICONS.gauge,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/agent",
    label: "My queue & Copilot",
    navLabel: "My queue",
    group: "Work",
    icon: ICONS.inbox,
    roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/tickets",
    label: "All tickets",
    navLabel: "All tickets",
    group: "Work",
    icon: ICONS.list,
    roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
  },
  {
    href: "/calls",
    label: "Phone calls desk",
    navLabel: "Calls",
    group: "Work",
    icon: ICONS.phone,
    roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/quality",
    label: "Service quality audit",
    navLabel: "Quality audit",
    group: "Audit",
    icon: ICONS.clipboardCheck,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/audit",
    label: "WORM Audit trail",
    navLabel: "Audit trail",
    group: "Audit",
    icon: ICONS.shieldCheck,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/replay",
    label: "Forensic turn replay",
    navLabel: "Forensic replay",
    group: "Audit",
    icon: ICONS.history,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/flags",
    label: "Flags & kill switches",
    navLabel: "Flags",
    group: "Configure",
    icon: ICONS.flag,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/discrepancies",
    label: "Knowledge & Bug Reports",
    navLabel: "Bug Reports",
    group: "Configure",
    icon: ICONS.alertTriangle,
    roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/overrides",
    label: "Knowledge release & overrides",
    navLabel: "Overrides",
    group: "Configure",
    icon: ICONS.sliders,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/outbox",
    label: "Notification outbox",
    navLabel: "Outbox",
    group: "Configure",
    icon: ICONS.send,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/admin/connectors",
    label: "MCP System connectors",
    navLabel: "Connectors",
    group: "Configure",
    icon: ICONS.plug,
    roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
  },
  {
    href: "/analytics",
    label: "Analytics & CX Scorecard",
    navLabel: "Analytics",
    group: "Observe",
    icon: ICONS.chart,
    roles: ["ssra_admin", "ssra_auditor"],
  },
  {
    href: "/analytics/evaluation",
    label: "Answer evaluation",
    navLabel: "Evaluation",
    group: "Observe",
    icon: ICONS.beaker,
    roles: ["ssra_admin", "ssra_auditor"],
  },
];

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;")
    .replace(/\x60/g, "&#96;");
}

const ROUTE_SPECS = {
  "/admin": {
    roles: "ssra_admin, ssra_auditor",
    standard: "ISO/IEC 42001 §9.1 · ADR-012",
    surface: "Service levels, officers on duty & answer authority",
    gate: "Server-verified passkey session + freshness provenance",
  },
  "/agent": {
    roles: "ssra_staff, ssra_admin, ssra_auditor",
    standard: "ISO/IEC 25010 §4 · OWASP ASI03",
    surface: "One-case-at-a-time queue & Cited Copilot draft review",
    gate: "Passkey session + Principle 1 citation & TIN redaction guard",
  },
  "/admin/tickets": {
    roles: "ssra_staff, ssra_admin, ssra_auditor",
    standard: "ISO/IEC 42001 §8.3 · SLA Triage",
    surface: "Omnichannel escalations across Web, WhatsApp, SMS, USSD & Voice",
    gate: "Server-verified staff session + priority SLA thresholds",
  },
  "/calls": {
    roles: "ssra_staff, ssra_admin, ssra_auditor",
    standard: "ADR-024 · ADR-025 · ADR-026",
    surface: "Voice call lobby, officer takeover & post-call wrap-up",
    gate: "First-claim-wins lobby lock + rule-attributed call briefs",
  },
  "/admin/quality": {
    roles: "ssra_admin, ssra_auditor",
    standard: "ISO/IEC 42001 §9.2 · NIST MEASURE 2.6",
    surface: "Sampled 4-dimension QA rubric & discrepancy triggers",
    gate: "Finding note required when any rubric dimension < gate",
  },
  "/admin/audit": {
    roles: "ssra_admin, ssra_auditor",
    standard: "ISO/IEC 42001 A.6.2.8 · EU AI Act Art. 12",
    surface: "Hash-chained WORM ledger & batch integrity verification",
    gate: "Sealing paused automatically on any hash or anchor break",
  },
  "/admin/replay": {
    roles: "ssra_admin, ssra_auditor",
    standard: "Principle 9 · NIST AI 600-1",
    surface: "Turn-by-turn redacted input, policy decision & tool reconstruction",
    gate: "64-hex WORM event digest + snapshot version provenance",
  },
  "/admin/flags": {
    roles: "ssra_admin, ssra_auditor",
    standard: "Section 6.4 · ADR-012 JIT Admin",
    surface: "5-step degradation ladder & channel/tool kill switches",
    gate: "Active JIT passkey elevation + two-officer maker-checker",
  },
  "/admin/discrepancies": {
    roles: "ssra_staff, ssra_admin, ssra_auditor",
    standard: "ISO/IEC 42001 §10.2 · Continuous Improvement",
    surface: "Taxpayer-reported statutory discrepancies & corpus gaps",
    gate: "Server-verified staff session + legal reviewer triage",
  },
  "/admin/overrides": {
    roles: "ssra_admin, ssra_auditor",
    standard: "Principle 1 · Section 7 Knowledge Release",
    surface: "6-step knowledge release & exact-match answer overrides",
    gate: "Maker-checker separation + approved sectionAnchor citation",
  },
  "/admin/outbox": {
    roles: "ssra_admin, ssra_auditor",
    standard: "Section 11 · Omnichannel Delivery",
    surface: "Transactional SMS, WhatsApp template & email outbox queue",
    gate: "24-hour WhatsApp window guard + GSM-7/UCS-2 segment bounds",
  },
  "/admin/connectors": {
    roles: "ssra_staff, ssra_admin, ssra_auditor",
    standard: "OQ-001 · OQ-002 · OQ-006",
    surface: "Circuit-breaker health for e-Tax, e-Customs & BoSS FX",
    gate: "Fail-closed circuit breakers + T3 write step-up gating",
  },
  "/analytics": {
    roles: "ssra_admin, ssra_auditor",
    standard: "OpenSLO v1 · OQ-013 Warehouse Provenance",
    surface: "p95 TTFT, quality-adjusted containment & language parity",
    gate: "Observation timestamp freshness <= 5 min (fail-closed)",
  },
  "/analytics/evaluation": {
    roles: "ssra_admin, ssra_auditor",
    standard: "NIST AI RMF MEASURE 2.6 · OWASP ASI01–ASI10",
    surface: "Golden evaluation suite, groundedness & red-team gates",
    gate: "All-gates-pass claim forbidden on illustrative fallback data",
  },
};

function destinationMeta(route) {
  if (route === "/signin") {
    return {
      href: "/signin",
      label: "Sign in",
      navLabel: "Sign in",
      group: "Account",
    };
  }
  if (route === "/signup") {
    return {
      href: "/signup",
      label: "Create an account",
      navLabel: "Create account",
      group: "Account",
    };
  }
  if (route === "/signin/callback") {
    return {
      href: "/signin/callback",
      label: "Signing you in",
      navLabel: "Callback",
      group: "Account",
    };
  }
  return (
    DESTINATIONS.find((destination) => destination.href === route) || {
      href: "/admin",
      label: "Operations overview",
      navLabel: "Overview",
      group: "Work",
    }
  );
}

function resolvePublicAssistantUrl(publicWebOrigin) {
  const candidate = String(
    publicWebOrigin ??
      process.env.PUBLIC_WEB_URL ??
      process.env.NEXT_PUBLIC_WEB_URL ??
      "http://127.0.0.1:3000",
  ).trim();
  if (candidate === "/en") {
    return "/en";
  }
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return `${parsed.origin}/en`;
    }
  } catch {}
  return "http://127.0.0.1:3000/en";
}

// Rendered on the server so the preview state is readable without JavaScript.
function renderPreviewCard(title, group = "Work", routePath = "/admin") {
  const spec = ROUTE_SPECS[routePath] || ROUTE_SPECS["/admin"];
  return `<header class="ops-page-head">
          <div>
            <span id="preview-eyebrow" class="ops-eyebrow">${escapeHtml(group)} · Preview only</span>
            <h1 id="preview-title">${escapeHtml(title)}</h1>
            <p id="preview-desc" class="ops-page-desc">Read-only layout preview of the SSRA Assist operations console. Staff data and action routes fail closed until server-verified staff sessions are active.</p>
          </div>
          <div class="ops-page-actions">
            <span class="ops-fresh"><span class="ops-fresh-dot is-stale" aria-hidden="true"></span>Session unverified · preview only</span>
            <a class="ops-btn" id="ops-header-signin-link" href="/signin" data-nav="/signin">Sign in</a>
            <a class="ops-btn primary" id="ops-header-signup-link" href="/signup" data-nav="/signup">Create account</a>
          </div>
        </header>

        <section class="ops-panel ops-preview-card" aria-labelledby="preview-title">
          <span class="ops-preview-chip">${ICONS.eye} Preview only</span>
          <p>This screen is not connected to an authenticated staff session. It contains no live taxpayer records, casework, service telemetry, or operational controls.</p>
          <p>Staff access will be enabled after SSRA approves the identity provider and role mapping, and the service can verify those permissions on the server.</p>
          <ul><li>Use a staff identity provider with server-validated sessions.</li><li>Show live data only with its source, observation time, and freshness state.</li><li>Require server-side authorization and an audit record for every staff action.</li></ul>
        </section>

        <section aria-label="Service quality summary preview">
          <div class="ops-stat-grid ov-stats">
            <div class="ops-stat">
              <span class="ops-stat-label">AI answers found helpful</span>
              <span class="ops-stat-row"><strong class="ops-stat-value">—</strong><span class="ops-delta">Unverified</span></span>
              <span class="ops-stat-hint">Requires an authenticated staff session and live telemetry source</span>
            </div>
            <div class="ops-stat">
              <span class="ops-stat-label">Voice &amp; call reviews</span>
              <span class="ops-stat-row"><strong class="ops-stat-value">—</strong><span class="ops-delta">Unverified</span></span>
              <span class="ops-stat-hint">Requires an authenticated staff session and live telemetry source</span>
            </div>
            <div class="ops-stat">
              <span class="ops-stat-label">Officer chat satisfaction</span>
              <span class="ops-stat-row"><strong class="ops-stat-value">—</strong><span class="ops-delta">Unverified</span></span>
              <span class="ops-stat-hint">Requires an authenticated staff session and live telemetry source</span>
            </div>
            <div class="ops-stat">
              <span class="ops-stat-label">Officer call satisfaction</span>
              <span class="ops-stat-row"><strong class="ops-stat-value">—</strong><span class="ops-delta">Unverified</span></span>
              <span class="ops-stat-hint">Requires an authenticated staff session and live telemetry source</span>
            </div>
          </div>
        </section>

        <div class="ov-cols">
          <section class="ops-panel is-bare ov-review-panel" aria-labelledby="nr-h">
            <div class="ops-panel-head">
              <h2 id="nr-h">Needs review</h2>
              <div class="ops-panel-end"><span class="ops-chip is-warn">Preview only</span></div>
            </div>
            <div class="ops-panel-body">
              <p class="ops-panel-note">Escalated conversations, low-rated answers, and cases awaiting supervisor review appear here only when connected to an authenticated staff session.</p>
              <div class="ops-empty">
                <span class="ops-empty-mark" aria-hidden="true">${ICONS.inboxEmpty}</span>
                <p class="ops-empty-title">No live review queue connected</p>
                <p class="ops-empty-body">Sign-in and server-side role verification are required before casework or taxpayer transcripts can be loaded.</p>
              </div>
            </div>
          </section>

          <div class="ov-side">
            <section class="ops-panel is-bare" aria-labelledby="a-h">
              <div class="ops-panel-head">
                <h2 id="a-h">Answer authority</h2>
                <div class="ops-panel-end"><span class="ops-chip">Unverified</span></div>
              </div>
              <div class="ops-panel-body">
                <p class="ops-panel-note">Statutory rate and deadline answers require an approved knowledge snapshot manifest with verified freshness.</p>
                <dl class="ov-kv">
                  <div><dt>Status</dt><dd><span class="ov-chip warn">Session required</span></dd></div>
                  <div><dt>Snapshot version</dt><dd>—</dd></div>
                  <div><dt>Observation time</dt><dd>—</dd></div>
                  <div><dt>Verified sources</dt><dd>—</dd></div>
                </dl>
              </div>
            </section>

            <section class="ops-panel is-bare" aria-labelledby="s-h">
              <div class="ops-panel-head">
                <h2 id="s-h">Service levels</h2>
                <div class="ops-panel-end"><span class="ops-chip">Unverified</span></div>
              </div>
              <div class="ops-panel-body">
                <p class="ops-panel-note">Live queue depth and SLA response medians are hidden until authenticated telemetry provenance is configured.</p>
                <dl class="ov-kv">
                  <div><dt>Open escalations</dt><dd>—</dd></div>
                  <div><dt>Past 24-hour SLA</dt><dd>—</dd></div>
                  <div><dt>Median first response</dt><dd>—</dd></div>
                  <div><dt>Median time to resolve</dt><dd>—</dd></div>
                </dl>
              </div>
            </section>

            <section id="route-spec-panel" class="ops-panel is-bare" aria-labelledby="g-h">
              <div class="ops-panel-head">
                <h2 id="g-h">Route governance &amp; specification</h2>
                <div class="ops-panel-end"><span class="ops-chip is-info">Keycloak RBAC</span></div>
              </div>
              <div class="ops-panel-body">
                <dl class="ov-kv">
                  <div><dt>Permitted roles</dt><dd id="spec-roles">${escapeHtml(spec.roles)}</dd></div>
                  <div><dt>Standard anchor</dt><dd id="spec-standard">${escapeHtml(spec.standard)}</dd></div>
                  <div><dt>Workbench surface</dt><dd id="spec-surface">${escapeHtml(spec.surface)}</dd></div>
                  <div><dt>Fail-closed gate</dt><dd id="spec-gate">${escapeHtml(spec.gate)}</dd></div>
                </dl>
              </div>
            </section>
          </div>
        </div>`;
}

const AUTH_ROUTES = new Set(["/signin", "/signup", "/signin/callback"]);

function isAuthRoute(route) {
  return AUTH_ROUTES.has(route);
}

// Dedicated auth pages: brand, heading, one form, single sign-on, and a way back. No navigation or role choice;
// the account you sign in with decides the workspace you land in.
function renderAuthBrand() {
  return `<div class="auth-brand">
              <span class="signin-mark" aria-hidden="true">${ICONS.ssraCrest}</span>
              <span class="auth-wordmark">SSRA Assist</span>
            </div>`;
}

function renderAuthDivider() {
  return `<div class="auth-divider"><span class="auth-divider-line" aria-hidden="true"></span><span>or</span><span class="auth-divider-line" aria-hidden="true"></span></div>`;
}

function renderSignInCard(
  publicAssistantUrl = "http://127.0.0.1:3000/en",
  authError = "",
  nextPath = "",
) {
  const errorAttr = authError
    ? 'class="signin-status error" role="alert"'
    : 'class="signin-status is-hidden" role="status"';
  return `<div class="signin-wrap">
          <div class="signin-card">
            ${renderAuthBrand()}
            <header class="signin-head">
              <h1 id="preview-title">Sign in</h1>
              <p class="signin-sub">Use your SSRA account. You&#39;ll go straight to your workspace.</p>
            </header>

            <form id="console-signin-form" class="signin-form" method="POST" action="/signin" data-testid="console-signin-form" novalidate>
              <input type="hidden" name="next" id="signin-next-input" value="${escapeHtml(nextPath)}" />
              <div class="signin-field">
                <label for="signin-email-input" class="signin-label">Email or username</label>
                <input id="signin-email-input" data-testid="signin-email-input" class="signin-input" type="text" name="username" autocomplete="username" autocapitalize="none" spellcheck="false" placeholder="name@example.com" required />
              </div>
              <div class="signin-field">
                <label for="signin-password-input" class="signin-label">Password</label>
                <input id="signin-password-input" data-testid="signin-password-input" class="signin-input" type="password" name="password" autocomplete="current-password" required />
              </div>
              <button type="submit" id="console-signin-submit-btn" class="signin-primary" data-testid="console-signin-submit-btn">Sign in</button>
            </form>
            <p id="signin-status-banner" ${errorAttr} aria-live="polite">${escapeHtml(authError)}</p>

            ${renderAuthDivider()}
            <button type="button" id="keycloak-signin-btn" class="signin-secondary" data-testid="keycloak-signin-btn">${ICONS.shieldCheck} Continue with SSRA single sign-on</button>
            <p id="iframe-sso-notice" class="signin-status info is-hidden" role="note">Embedded view detected. <a id="iframe-top-link" href="/signin" target="_top" rel="noopener">Open in a dedicated tab</a> for full single sign-on and cookie session support.</p>

            <footer class="auth-foot">
              <p>Don&#39;t have an account? <a href="/signup" data-nav="/signup">Create one</a></p>
              <a class="auth-back" href="${escapeHtml(publicAssistantUrl)}" data-nav="${escapeHtml(publicAssistantUrl)}">Back to SSRA Assist</a>
            </footer>
          </div>
          <p class="auth-note">Reference preview: credentials are verified server-side; staff APIs remain fail-closed (OQ-014).</p>
        </div>`;
}

function renderSignUpCard(publicAssistantUrl = "http://127.0.0.1:3000/en", authError = "") {
  const errorAttr = authError
    ? 'class="signin-status error" role="alert"'
    : 'class="signin-status is-hidden" role="status"';
  return `<div class="signin-wrap">
          <div class="signin-card">
            ${renderAuthBrand()}
            <header class="signin-head">
              <h1 id="preview-title">Create an account</h1>
              <p class="signin-sub">For taxpayers. SSRA staff accounts are issued by SSRA, so staff should sign in instead.</p>
            </header>

            <form id="console-signup-form" class="signin-form" method="POST" action="/signup" data-testid="console-signup-form" novalidate>
              <div class="signin-field">
                <label for="signup-name-input" class="signin-label">Full name or business name</label>
                <input id="signup-name-input" data-testid="signup-name-input" class="signin-input" type="text" name="name" autocomplete="name" required />
              </div>
              <div class="signin-field">
                <label for="signup-email-input" class="signin-label">Email address</label>
                <input id="signup-email-input" data-testid="signup-email-input" class="signin-input" type="email" name="email" autocomplete="email" autocapitalize="none" spellcheck="false" placeholder="name@example.com" required />
              </div>
              <div class="signin-field">
                <label for="signup-password-input" class="signin-label">Password</label>
                <input id="signup-password-input" data-testid="signup-password-input" class="signin-input" type="password" name="password" autocomplete="new-password" placeholder="At least 8 characters" required />
              </div>
              <button type="submit" id="console-signup-submit-btn" class="signin-primary" data-testid="console-signup-submit-btn">Create account</button>
            </form>
            <p id="signup-status-banner" ${errorAttr} aria-live="polite">${escapeHtml(authError)}</p>

            ${renderAuthDivider()}
            <button type="button" id="keycloak-signup-btn" class="signin-secondary" data-testid="keycloak-signup-btn">${ICONS.shieldCheck} Continue with SSRA single sign-on</button>
            <p id="iframe-sso-notice" class="signin-status info is-hidden" role="note">Embedded view detected. <a id="iframe-top-link" href="/signup" target="_top" rel="noopener">Open in a dedicated tab</a> for full single sign-on and cookie session support.</p>

            <footer class="auth-foot">
              <p>Already have an account? <a href="/signin" data-nav="/signin">Sign in</a></p>
              <a class="auth-back" href="${escapeHtml(publicAssistantUrl)}" data-nav="${escapeHtml(publicAssistantUrl)}">Continue without an account</a>
            </footer>
          </div>
          <p class="auth-note">Reference preview: accounts are created server-side; staff APIs remain fail-closed (OQ-014).</p>
        </div>`;
}

function renderSignInCallbackCard(publicAssistantUrl = "http://127.0.0.1:3000/en") {
  return `<div class="signin-wrap">
          <div class="signin-card">
            ${renderAuthBrand()}
            <header class="signin-head">
              <h1 id="preview-title">Signing you in</h1>
              <p class="signin-sub">Checking the response from SSRA single sign-on.</p>
            </header>

            <p id="callback-status-banner" class="signin-status" role="status" aria-live="polite">Verifying the sign-in response…</p>

            <div class="auth-actions">
              <a class="signin-primary" href="/signin" data-nav="/signin">Back to sign in</a>
              <a class="signin-secondary" href="${escapeHtml(publicAssistantUrl)}" data-nav="${escapeHtml(publicAssistantUrl)}">Back to SSRA Assist</a>
            </div>
          </div>
        </div>`;
}

function renderAuthUnavailableCard(title, publicAssistantUrl) {
  return `<div class="signin-wrap">
          <div class="signin-card">
            ${renderAuthBrand()}
            <header class="signin-head">
              <h1 id="preview-title">${escapeHtml(title)}</h1>
              <p class="signin-sub">Accounts are not connected on this service yet. You can still ask tax questions in SSRA Assist without an account.</p>
            </header>
            <div class="auth-actions">
              <a class="signin-primary" href="${escapeHtml(publicAssistantUrl)}" data-nav="${escapeHtml(publicAssistantUrl)}">Back to SSRA Assist</a>
            </div>
          </div>
        </div>`;
}

function renderRouteBody(
  currentPath,
  currentTitle,
  currentGroup,
  publicAssistantUrl,
  authError = "",
  nextPath = "",
) {
  if (isAuthRoute(currentPath) && !isReferenceMode()) {
    return renderAuthUnavailableCard(
      currentPath === "/signup" ? "Registration is not available" : "Sign-in is not available",
      publicAssistantUrl,
    );
  }
  if (currentPath === "/signin") return renderSignInCard(publicAssistantUrl, authError, nextPath);
  if (currentPath === "/signup") return renderSignUpCard(publicAssistantUrl, authError);
  if (currentPath === "/signin/callback") return renderSignInCallbackCard(publicAssistantUrl);
  return renderPreviewCard(currentTitle, currentGroup, currentPath);
}

function renderServerRailGroups(currentPath = "/admin", role = "ssra_admin") {
  const groups = ["Work", "Audit", "Configure", "Observe"];
  return groups
    .map((group) => {
      const destinations = DESTINATIONS.filter(
        (item) => item.group === group && item.roles.includes(role),
      );
      if (!destinations.length) return "";
      const groupId = `rail-group-${group.toLowerCase()}`;
      return `<div class="staff-rail-group"><p class="staff-rail-group-label" id="${escapeHtml(groupId)}">${escapeHtml(group)}</p><ul aria-labelledby="${escapeHtml(groupId)}">${destinations
        .map((item) => {
          const active = item.href === currentPath;
          return `<li><a href="${escapeHtml(item.href)}" data-nav="${escapeHtml(item.href)}" class="nav-item${active ? " active" : ""}" title="${escapeHtml(item.label)}"${active ? ' aria-current="page"' : ""}><span class="staff-rail-icon" aria-hidden="true">${item.icon}</span><span class="staff-rail-label">${escapeHtml(item.navLabel)}</span></a></li>`;
        })
        .join("")}</ul></div>`;
    })
    .join("");
}

export function isOpsDashboardPath(pathname) {
  if (!pathname || pathname === "/") return false;
  return OPS_ROUTE_PREFIXES.some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

export function normalizeOpsRoute(pathname) {
  if (!pathname || pathname === "/" || pathname === "/ops") return "/admin";
  if (pathname === "/queue") return "/agent";
  if (pathname === "/auditor") return "/admin/audit";
  return pathname;
}

function compactOpsCss(css) {
  return css
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/\s+/g, " ")
    .replace(/\s*([{}:;,>~])\s*/g, "$1")
    .replace(/;}/g, "}")
    .trim();
}

function compactOpsJs(js) {
  return js
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !line.startsWith("//"))
    .join("\n");
}

export function renderOpsDashboardHtml(rawPathname, nonce, publicWebOrigin, options = {}) {
  const currentPath = normalizeOpsRoute(rawPathname);
  const currentMeta = destinationMeta(currentPath);
  const currentTitle = currentMeta.label;
  const publicAssistantUrl = resolvePublicAssistantUrl(publicWebOrigin);
  const keycloakSsoEnabled = Boolean(options?.keycloakSsoEnabled);
  const authError = String(options?.authError ?? "").trim();
  const nextPath = String(options?.nextPath ?? "").trim();
  const evalSummaryJson = (() => {
    if (isAuthRoute(currentPath)) return "null";
    try {
      return JSON.stringify(options?.evalSummary ?? null)
        .replace(/</g, "\\u003c")
        .replace(/>/g, "\\u003e")
        .replace(/&/g, "\\u0026")
        .replace(/\u2028/g, "\\u2028")
        .replace(/\u2029/g, "\\u2029");
    } catch {
      return "null";
    }
  })();
  const rawHtml = `<!DOCTYPE html>
<html lang="en" data-theme="light" data-rail-mode="always-open" data-density="default">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content" />
  <meta name="theme-color" id="ops-theme-color" content="${SSRA_THEME_COLORS.light}" />
  <script nonce="${nonce}">${compactOpsJs(renderThemeBootstrapScript())}</script>
  <meta name="description" content="Non-operational preview of SSRA Assist staff navigation. No live taxpayer data, service telemetry, or staff actions." />
  <link rel="preload" href="/fonts/IBMPlexSans-Regular.woff2" as="font" type="font/woff2" crossorigin />
  <link rel="preload" href="/fonts/IBMPlexSans-Medium.woff2" as="font" type="font/woff2" crossorigin />
  <link rel="preload" href="/fonts/IBMPlexSans-SemiBold.woff2" as="font" type="font/woff2" crossorigin />
  <title>${isAuthRoute(currentPath) ? `${escapeHtml(currentTitle)} — SSRA Assist` : `SSRA Operations Console Preview — ${escapeHtml(currentTitle)}`}</title>
  <style nonce="${nonce}">${compactOpsCss(`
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

    ${SSRA_TOKENS_CSS}
    :root,
    :root[data-theme="light"] {
      color-scheme: light;
      --ops-text-xl: clamp(1.5rem, 1.25rem + 0.7vw, 1.875rem);
      --ops-max-w: 1440px;
      --ops-danger-ink: #FFFFFF;
      --ops-dur-fast: 160ms;
      --ops-dur-base: 200ms;
      --ops-dur-slow: 280ms;
      --ops-ease: ease;
      --ops-ease-out: cubic-bezier(0.22, 1, 0.36, 1);
      --ops-spring: cubic-bezier(0.34, 1.35, 0.64, 1);

      --border-0: rgba(0, 72, 145, 0.10);
      --border-1: rgba(0, 72, 145, 0.18);
      --border-2: rgba(0, 72, 145, 0.28);
      --accent-soft: #EEF2FF;
      --ssra-blue: #005DB4;
      --ssra-civic-green: #078930;
      --ssra-gold: #FCD34D;
      --grad-primary: linear-gradient(135deg, #005DB4 0%, #056824 100%);
      --canvas-glow: #C7D2FE;
      --topbar-bg: rgba(255, 255, 255, 0.78);
      --ghost-hover: rgba(15, 23, 42, 0.08);
      --ghost-active: rgba(15, 23, 42, 0.12);
      --seg-track: rgba(15, 23, 42, 0.05);
      --seg-active-bg: #FFFFFF;
      --btn-primary-bg: #1E40AF;
      --btn-primary-hover: #1E3A8A;
      --btn-primary-ink: #FFFFFF;

      --ops-row-hover: rgba(15, 23, 42, 0.035);
      --ops-hairline: rgba(0, 72, 145, 0.08);
      --shadow-sm: 0 1px 2px rgba(15, 23, 42, 0.04), 0 1px 3px rgba(0, 45, 98, 0.06);
      --shadow-md: 0 6px 20px rgba(0, 45, 98, 0.08), 0 1px 3px rgba(15, 23, 42, 0.05);
      --shadow-lg: 0 16px 44px rgba(0, 45, 98, 0.14), 0 0 0 1px rgba(0, 72, 145, 0.08);
      --shadow-modal: 0 24px 64px rgba(15, 23, 42, 0.18);

      --rail-bg: #1E40AF;
      --rail-text: #FFFFFF;
      --rail-current: rgba(0, 0, 0, 0.18);
      --rail-hover: rgba(255, 255, 255, 0.12);
      --rail-active: rgba(255, 255, 255, 0.18);
      --rail-muted: rgba(255, 255, 255, 0.72);
      --rail-field: rgba(255, 255, 255, 0.12);
      --rail-field-hover: rgba(255, 255, 255, 0.2);
      --avatar-bg: #FFFFFF;
      --avatar-ink: #1E40AF;
      --on-grad: #FFFFFF;
      --auth-canvas: radial-gradient(125% 125% at 50% -50%, #C7D2FE 40%, transparent 100%);
      --auth-card-shadow: 0 24px 64px rgba(15, 23, 42, 0.10), 0 1px 3px rgba(15, 23, 42, 0.05);
      --scrim: rgba(15, 23, 42, 0.32);

      --ops-info-ink: var(--accent);
      --ops-focus-rail: #FFD60A;
    }

    /* Dark: #0A0A0A canvas with the public assistant's indigo top glow and a #1F1F1F rail (packages/ui/theme.js). */
    :root[data-theme="dark"] {
      color-scheme: dark;
      --bg-0: ${DARK.canvas};
      --border-0: ${DARK.border0};
      --border-1: ${DARK.border1};
      --border-2: ${DARK.border2};
      --text-0: ${DARK.text0};
      --text-1: ${DARK.text1};
      --text-2: ${DARK.text2};
      --text-3: ${DARK.text3};
      --accent: ${DARK.accent};
      --accent-soft: ${DARK.accentSoft};
      --ssra-blue: ${DARK.accent};
      --canvas-glow: ${DARK.glow};
      --auth-canvas: radial-gradient(125% 125% at 50% -50%, ${DARK.glow} 40%, transparent 100%);
      --auth-card-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
      --topbar-bg: rgba(10, 10, 10, 0.78);
      --ghost-hover: ${DARK.ghostHover};
      --ghost-active: ${DARK.ghostActive};
      --seg-track: rgba(255, 255, 255, 0.06);
      --seg-active-bg: ${DARK.surface4};
      --btn-primary-bg: ${DARK.primary};
      --btn-primary-hover: ${DARK.primaryHover};
      --btn-primary-ink: ${DARK.primaryInk};
      --ops-panel: ${DARK.card};
      --ops-inset: ${DARK.inset};
      --ops-row-hover: ${DARK.rowHover};
      --ops-hairline: rgba(255, 255, 255, 0.06);
      --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.32);
      --shadow-md: 0 8px 24px rgba(0, 0, 0, 0.42);
      --shadow-lg: 0 16px 44px rgba(0, 0, 0, 0.55), 0 0 0 1px ${DARK.border0};
      --shadow-modal: 0 24px 64px rgba(0, 0, 0, 0.6);
      --scrim: ${DARK.scrim};
      --rail-bg: ${DARK.railBg};
      --rail-text: ${DARK.railText};
      --rail-current: ${DARK.railCurrent};
      --rail-hover: ${DARK.railHover};
      --rail-active: ${DARK.railActive};
      --rail-muted: ${DARK.railMuted};
      --rail-field: ${DARK.railField};
      --rail-field-hover: ${DARK.railFieldHover};
      --avatar-bg: ${DARK.avatarBg};
      --avatar-ink: ${DARK.avatarInk};
      --ops-good-ink: ${DARK.good};
      --ops-warn-ink: ${DARK.warn};
      --ops-bad-ink: ${DARK.bad};
      --ops-info-ink: ${DARK.accent};
      --ops-focus: ${DARK.focus};
      --ops-focus-rail: ${DARK.focus};
    }

    /* High contrast: GitHub "Dark high contrast"-style palette; borders >= 3:1, yellow reserved for focus. */
    :root[data-theme="high-contrast"] {
      color-scheme: dark;
      --bg-0: ${HC.canvas};
      --border-0: ${HC.border0};
      --border-1: ${HC.border1};
      --border-2: ${HC.border2};
      --text-0: ${HC.text0};
      --text-1: ${HC.text1};
      --text-2: ${HC.text2};
      --text-3: ${HC.text3};
      --accent: ${HC.accent};
      --accent-soft: ${HC.accentSoft};
      --ssra-blue: ${HC.accent};
      --grad-primary: linear-gradient(135deg, ${HC.primary} 0%, ${HC.primary} 100%);
      --on-grad: ${HC.primaryInk};
      --canvas-glow: transparent;
      --auth-canvas: none;
      --auth-card-shadow: none;
      --topbar-bg: ${HC.canvas};
      --ghost-hover: ${HC.ghostHover};
      --ghost-active: ${HC.ghostActive};
      --seg-track: transparent;
      --seg-active-bg: ${HC.accentPill};
      --btn-primary-bg: ${HC.primary};
      --btn-primary-hover: ${HC.primaryHover};
      --btn-primary-ink: ${HC.primaryInk};
      --ops-panel: ${HC.card};
      --ops-inset: ${HC.inset};
      --ops-row-hover: ${HC.rowHover};
      --ops-hairline: #4B525C;
      --shadow-sm: none;
      --shadow-md: none;
      --shadow-lg: none;
      --shadow-modal: none;
      --scrim: ${HC.scrim};
      --rail-bg: ${HC.railBg};
      --rail-text: ${HC.railText};
      --rail-current: ${HC.railCurrent};
      --rail-hover: ${HC.railHover};
      --rail-active: ${HC.railActive};
      --rail-muted: ${HC.railMuted};
      --rail-field: ${HC.railField};
      --rail-field-hover: ${HC.railFieldHover};
      --avatar-bg: ${HC.avatarBg};
      --avatar-ink: ${HC.avatarInk};
      --ops-good-ink: ${HC.good};
      --ops-warn-ink: ${HC.warn};
      --ops-bad-ink: ${HC.bad};
      --ops-info-ink: ${HC.accent};
      --ops-focus: ${HC.focus};
      --ops-focus-rail: ${HC.focus};
    }

    *, *::before, *::after { box-sizing: border-box; }
    :root { --keyboard-inset: 0px; }
    html { scroll-padding-top: calc(var(--ops-topbar-actual-h, var(--ops-topbar-h)) + var(--space-5)); }
    html, body {
      margin: 0; padding: 0; min-height: 100dvh;
      font-family: var(--ops-font-sans); font-variant-numeric: tabular-nums lining-nums;
      -webkit-font-smoothing: antialiased; -moz-osx-font-smoothing: grayscale;
      -webkit-text-size-adjust: 100%; text-size-adjust: 100%;
      background: var(--bg-0); color: var(--text-1);
    }
    :root[dir="rtl"] body { font-family: var(--ops-font-sans-rtl); line-height: var(--lh-rtl-body); }
    :root[dir="rtl"] * { letter-spacing: 0 !important; }
    :root[dir="rtl"] .ops-table, :root[dir="rtl"] .ops-stat-label { line-height: var(--lh-rtl-data); font-size: 0.875rem; }
    :root[dir="rtl"] .ops-meta-xs, :root[dir="rtl"] .ops-table th { line-height: var(--lh-rtl-meta); font-size: 0.8125rem; }
    :root[dir="rtl"] .ops-stat-value, :root[dir="rtl"] .ops-page-head h1, :root[dir="rtl"] .ops-panel-head h2 { font-weight: 500; }
    ::selection { background: var(--accent-soft); color: var(--text-0); }
    input, textarea { caret-color: var(--accent); }
    code, kbd { font-family: var(--ops-font-mono); font-size: max(0.75rem, 0.92em); font-weight: 400; font-variant-numeric: tabular-nums lining-nums slashed-zero; }

    .ops-sr-only {
      position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
      overflow: hidden; clip: rect(0, 0, 0, 0); border: 0;
    }
    .staff-skip {
      position: absolute; inset-inline-start: 12px; top: -48px; z-index: 95; padding: 8px 14px;
      background: var(--ops-panel); color: var(--text-0); border: 2px solid var(--ops-focus);
      border-radius: 10px; font-size: 0.84rem; font-weight: 600; text-decoration: none;
    }
    .staff-skip:focus { top: 10px; }
    :is(a, button, input, select, textarea, [tabindex]):focus-visible {
      outline: 3px solid var(--ops-focus);
      outline-offset: 2px;
      scroll-margin-top: 84px;
    }
    .staff-rail *:focus-visible { outline-color: var(--ops-focus-rail); outline-offset: 1px; }
    .staff-rail .staff-acct-menu *:focus-visible { outline-color: var(--ops-focus); }
    #staff-main:focus { outline: none; }

    /* Neutral scrollbars that only appear on hover, as on the public assistant. */
    .staff-shell *::-webkit-scrollbar { width: 10px; height: 10px; }
    .staff-shell *::-webkit-scrollbar-track,
    .staff-shell *::-webkit-scrollbar-corner { background: transparent; }
    .staff-shell *::-webkit-scrollbar-thumb {
      background-color: transparent; background-clip: padding-box;
      border: 3px solid transparent; border-radius: 999px;
    }
    .staff-shell *:hover::-webkit-scrollbar-thumb { background-color: var(--border-2); }
    .staff-shell * { scrollbar-width: thin; scrollbar-color: transparent transparent; }
    .staff-shell *:hover { scrollbar-color: var(--border-2) transparent; }

    /* App shell: fixed indigo rail (56px collapsed / 248px expanded) beside the content column. */
    .staff-shell {
      --rail-w-collapsed: 56px;
      --rail-w-expanded: 248px;
      --rail-w: var(--rail-w-collapsed);
      min-height: 100dvh;
    }
    .staff-shell:has(.staff-rail.is-expanded),
    :root[data-rail-mode="always-open"] .staff-shell {
      --rail-w: var(--rail-w-expanded);
    }
    .staff-shell-content {
      container-type: inline-size; container-name: workspace;
      margin-inline-start: var(--rail-w);
      transition: margin-inline-start var(--ops-dur-slow) var(--ops-ease-out);
      min-height: 100dvh; min-width: 0; display: flex; flex-direction: column;
      background:
        radial-gradient(125% 125% at 50% -50%, var(--canvas-glow) 40%, transparent 100%) top center / 100% 760px no-repeat,
        var(--bg-0);
    }

    .staff-rail {
      position: fixed; inset-block: 0; inset-inline-start: 0; z-index: 30;
      display: flex; flex-direction: column;
      width: var(--rail-w-collapsed);
      background: var(--rail-bg); color: var(--rail-text);
      overflow: hidden; contain: paint;
      transition: width var(--ops-dur-slow) var(--ops-ease-out), box-shadow var(--ops-dur-base) var(--ops-ease);
    }
    .staff-rail.is-expanded,
    :root[data-rail-mode="always-open"] .staff-rail {
      width: var(--rail-w-expanded);
    }
    :root[data-rail-mode="hover"] .staff-rail.is-expanded { box-shadow: 0 18px 48px rgba(0, 0, 0, 0.32); }
    :root[data-theme="high-contrast"] .staff-rail { border-inline-end: 1px solid var(--border-0); }

    .staff-rail-head {
      display: flex; align-items: center; justify-content: space-between; gap: var(--space-1);
      min-height: 60px; padding-block: 10px 6px; padding-inline: 14px 8px; flex: none;
    }
    .staff-brand {
      display: flex; align-items: center; gap: 10px; min-width: 0;
      color: var(--rail-text); text-decoration: none; white-space: nowrap; border-radius: 10px;
    }
    .staff-brand-mark {
      display: inline-flex; align-items: center; justify-content: center; flex: none;
      width: 28px; height: 28px; color: var(--ssra-gold);
    }
    .staff-brand-mark svg { width: 22px; height: 22px; }
    .staff-brand-text {
      display: flex; flex-direction: column; min-width: 0; line-height: 1.2;
      font-size: 1.05rem; font-weight: 500; letter-spacing: -0.01em;
      opacity: 0; transition: opacity var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-rail.is-expanded .staff-brand-text { opacity: 1; }
    .staff-brand-sub {
      font-size: 0.75rem; font-weight: 400; letter-spacing: 0; color: var(--rail-muted);
      overflow: hidden; text-overflow: ellipsis;
    }
    .staff-rail-pin {
      flex: none; width: 36px; height: 36px; border-radius: 50%; padding: 0;
      background: transparent; border: 1px solid transparent; color: var(--rail-text); cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center;
      transition: background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-rail-pin:hover { background: var(--rail-hover); }
    .staff-rail-pin:active { background: var(--rail-active); }
    .staff-rail.is-collapsed .staff-rail-pin { display: none; }

    .staff-rail-search { flex: none; padding: 4px 8px 8px; }
    .ops-cmdk-trigger {
      width: 100%; min-height: 40px; padding-block: 0; padding-inline: 12px 14px; border-radius: 999px;
      background: var(--rail-field); border: 1px solid transparent; color: var(--rail-text);
      font: inherit; font-size: 0.8125rem; font-weight: 400; cursor: pointer;
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
      transition: background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-cmdk-trigger:hover { background: var(--rail-field-hover); }
    .ops-cmdk-trigger:active { background: var(--rail-active); }
    .ops-cmdk-trigger > span:first-child { display: inline-flex; align-items: center; gap: 10px; min-width: 0; white-space: nowrap; }
    .ops-cmdk-trigger-text { color: rgba(255, 255, 255, 0.9); overflow: hidden; text-overflow: ellipsis; }
    .ops-kbd { font: inherit; font-size: 0.75rem; font-weight: 400; color: var(--text-3); white-space: nowrap; }
    .ops-cmdk-kbd { color: var(--rail-muted); opacity: 0; transition: opacity var(--ops-dur-fast) var(--ops-ease); }
    .ops-cmdk-trigger:hover .ops-cmdk-kbd,
    .ops-cmdk-trigger:focus-visible .ops-cmdk-kbd { opacity: 1; }
    @media (hover: none) { .ops-cmdk-kbd { display: none; } }
    .staff-rail.is-collapsed .ops-cmdk-trigger { justify-content: center; padding-inline: 0; }
    .staff-rail.is-collapsed .ops-cmdk-trigger-text,
    .staff-rail.is-collapsed .ops-cmdk-kbd { display: none; }

    .staff-rail-scroll {
      flex: 1; overflow-y: auto; overflow-x: hidden; padding: 0 0 12px;
      scrollbar-color: rgba(255, 255, 255, 0.28) transparent;
    }
    .staff-rail-group + .staff-rail-group { margin-top: 6px; }
    .staff-rail-group-label {
      margin: 0; padding: 0 20px; height: 0; overflow: hidden; opacity: 0;
      font-size: 0.75rem; font-weight: 500; color: var(--rail-muted); white-space: nowrap;
      transition: opacity var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-rail.is-expanded .staff-rail-group-label { opacity: 1; height: auto; padding-block: 12px 6px; }
    .staff-rail ul {
      list-style: none; margin: 0; padding: 0 8px;
      display: flex; flex-direction: column; gap: 2px;
    }
    .staff-rail a.nav-item {
      position: relative; display: flex; align-items: center; gap: 12px; min-height: 40px; padding: 0 10px;
      border-radius: 999px; color: var(--rail-text); text-decoration: none; white-space: nowrap;
      font-size: 0.8125rem; font-weight: 400;
      transition: background-color var(--ops-dur-base) var(--ops-ease);
    }
    .staff-rail a.nav-item:hover { background: var(--rail-hover); }
    .staff-rail a.nav-item:active { background: var(--rail-active); }
    .staff-rail a.nav-item.active { background: var(--rail-current); font-weight: 500; }
    .staff-rail a.nav-item.active:hover { background: var(--rail-hover); }
    :root[data-theme="high-contrast"] .staff-rail a.nav-item.active { box-shadow: inset 0 0 0 1px var(--accent); }
    :root[data-theme="high-contrast"] .ops-cmdk-trigger { box-shadow: inset 0 0 0 1px var(--border-0); }
    .staff-rail-icon { display: inline-flex; flex: none; width: 20px; justify-content: center; }
    .staff-rail-icon svg, .ops-cmdk-trigger svg { width: 18px; height: 18px; }
    .staff-rail-label {
      min-width: 0; overflow: hidden; text-overflow: ellipsis;
      opacity: 0; transition: opacity var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-rail.is-expanded .staff-rail-label { opacity: 1; }

    /* Account footer with an upward popover menu (public assistant header-menu pattern). */
    .staff-rail-foot { flex: none; padding: 8px; position: relative; }
    .staff-acct-trigger {
      width: 100%; min-height: 48px; display: flex; align-items: center; gap: 10px;
      padding-block: 4px; padding-inline: 4px 10px; border-radius: 999px; background: transparent; border: 1px solid transparent;
      color: var(--rail-text); cursor: pointer; text-align: start; font: inherit;
      transition: background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-acct-trigger:hover,
    .staff-acct-trigger[aria-expanded="true"] { background: var(--rail-hover); }
    .staff-acct-avatar {
      position: relative; width: 36px; height: 36px; border-radius: 50%;
      background: var(--avatar-bg); color: var(--avatar-ink); font-size: 0.75rem; font-weight: 600; letter-spacing: 0.02em;
      display: inline-flex; align-items: center; justify-content: center; flex: none;
    }
    .staff-acct-meta {
      display: flex; flex-direction: column; gap: 1px; min-width: 0; flex: 1;
      opacity: 0; transition: opacity var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-rail.is-expanded .staff-acct-meta { opacity: 1; }
    .staff-acct-name,
    .staff-acct-role { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .staff-acct-name { font-size: 0.8125rem; font-weight: 500; color: var(--rail-text); }
    .staff-acct-role { font-size: 0.75rem; color: var(--rail-muted); }
    .staff-acct-chevron { display: inline-flex; flex: none; color: var(--rail-muted); }
    .staff-rail.is-collapsed .staff-acct-trigger { justify-content: center; padding-inline: 0; }
    .staff-rail.is-collapsed .staff-acct-meta,
    .staff-rail.is-collapsed .staff-acct-chevron { display: none; }
    .staff-acct-menu {
      position: absolute; bottom: calc(100% + 6px); inset-inline: 8px;
      background: var(--ops-panel); color: var(--text-0); border: 1px solid var(--border-0);
      border-radius: 16px; box-shadow: var(--shadow-lg); padding: 6px;
      display: none; flex-direction: column; gap: 2px; z-index: 45;
    }
    .staff-acct-menu.open { display: flex; animation: opsMenuIn var(--ops-dur-base) var(--ops-ease-out) both; }
    .staff-acct-heading { padding: 8px 12px 4px; font-size: 0.75rem; font-weight: 500; color: var(--text-3); }
    .staff-acct-hr { border: 0; border-top: 1px solid var(--border-0); margin: 4px 6px; }
    .staff-acct-item {
      width: 100%; min-height: 40px; padding: 8px 12px; border-radius: 10px; border: none;
      background: transparent; color: var(--text-0); font: inherit; font-size: 0.8125rem; text-align: start;
      cursor: pointer; display: flex; align-items: center; justify-content: space-between; gap: 10px;
      text-decoration: none; transition: background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .staff-acct-item > span:first-child { display: inline-flex; align-items: center; gap: 10px; min-width: 0; }
    .staff-acct-item:hover { background: var(--ghost-hover); }
    .staff-acct-item:active { background: var(--ghost-active); }
    .staff-acct-item.active { color: var(--accent); font-weight: 500; }

    /* Top bar: session state as plain text plus the global actions. */
    .call-console-bar {
      position: sticky; top: 0; z-index: 20;
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap;
      gap: var(--space-2) var(--space-4); min-height: var(--ops-topbar-h);
      padding-block: max(8px, env(safe-area-inset-top)) 8px;
      padding-left: max(32px, env(safe-area-inset-left));
      padding-right: max(32px, env(safe-area-inset-right));
      background: var(--topbar-bg); border-bottom: 1px solid var(--border-0);
      -webkit-backdrop-filter: saturate(180%) blur(12px); backdrop-filter: saturate(180%) blur(12px);
      font-size: 0.8125rem;
    }
    .call-bar-left, .call-bar-right { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); min-width: 0; }
    .call-bar-left { flex: 1 1 360px; gap: 2px var(--space-3); }
    .call-bar-right { flex: none; margin-inline-start: auto; }
    .presence-pill { display: inline-flex; align-items: center; gap: var(--offset-icon-text); font-weight: 500; color: var(--ops-warn-ink); }
    .presence-pill.is-authenticated { color: var(--ops-good-ink); }
    .presence-icon { display: inline-flex; flex: none; }
    #ops-presence-note { color: var(--text-2); }

    /* Page layout & header */
    .ops-page {
      max-width: var(--ops-max-w); width: 100%; margin: 0 auto;
      padding-block: var(--space-6) max(var(--space-12), env(safe-area-inset-bottom));
      padding-left: max(var(--space-8), env(safe-area-inset-left));
      padding-right: max(var(--space-8), env(safe-area-inset-right));
      color: var(--text-1);
    }
    .ops-page > * + * { margin-top: var(--ops-band); }
    .ops-page-head {
      display: flex; align-items: flex-end; justify-content: space-between;
      gap: 16px 24px; flex-wrap: wrap;
    }
    .ops-page-head > * { min-width: 0; }
    .ops-eyebrow { display: block; margin-bottom: 6px; font-size: 0.8125rem; font-weight: 500; color: var(--text-3); }
    .ops-page-head h1 {
      margin: 0; font-size: clamp(1.5rem, 2.2vw, 1.75rem); line-height: 1.2;
      font-weight: 500; letter-spacing: -0.015em; color: var(--text-0); text-wrap: balance;
    }
    .ops-page-desc { margin: 8px 0 0; max-width: 68ch; font-size: 0.875rem; line-height: 1.55; color: var(--text-2); }
    .ops-page-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; max-width: 100%; }
    .ops-page-actions > * { min-width: 0; }

    /* Segmented control (public assistant Settings pattern) */
    .ops-segmented {
      display: inline-flex; align-items: center; gap: 2px; padding: 3px;
      border-radius: 999px; background: var(--seg-track); flex-wrap: wrap; max-width: 100%;
    }
    .ops-seg-btn {
      min-height: 32px; min-width: 40px; padding: 0 12px; border-radius: 999px; border: 1px solid transparent;
      background: transparent; color: var(--text-1); font: inherit; font-size: 0.78rem; font-weight: 500; cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), color var(--ops-dur-fast) var(--ops-ease), box-shadow var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-seg-btn:hover:not(.active) { background: var(--ghost-hover); }
    .ops-seg-btn.active { background: var(--seg-active-bg); color: var(--accent); box-shadow: 0 1px 3px rgba(15, 23, 42, 0.16); }
    :root[data-theme="high-contrast"] .ops-seg-btn.active { border-color: var(--accent); box-shadow: none; }
    :root[data-theme="high-contrast"] .ops-segmented { box-shadow: inset 0 0 0 1px var(--border-0); }

    /* Switches of the service for documents (ADR-059) */
    #document-switches { margin-bottom: var(--ops-band); }
    .ops-switches { margin: 0; padding: 0; list-style: none; }
    .ops-switch-row { display: flex; align-items: center; justify-content: space-between; gap: 8px 24px; padding: 12px 0; border-top: 1px solid var(--ops-hairline); }
    .ops-switch-row:first-child { padding-top: 0; border-top: 0; }
    .ops-switch-copy { min-width: 0; max-width: 65ch; font-size: 0.8125rem; line-height: 1.5; color: var(--text-2); }
    .ops-switch-copy strong { display: block; font-size: 0.875rem; font-weight: 600; color: var(--text-0); }
    .ops-switch {
      flex: none; min-height: 44px; padding: 0 8px; border: 0; border-radius: 999px; background: transparent; color: var(--text-0);
      font: inherit; font-size: 0.8125rem; font-weight: 500; cursor: pointer; display: inline-flex; align-items: center; gap: 10px;
    }
    .ops-switch:hover { background: var(--ghost-hover); }
    .ops-switch:active { background: var(--ghost-active); }
    .ops-switch-state { min-width: 3.5em; text-align: end; }
    .ops-switch-track {
      box-sizing: border-box; width: 42px; height: 24px; padding: 4px; border: 2px solid var(--text-2); border-radius: 999px;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), border-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-switch-track::after {
      content: ""; display: block; width: 12px; height: 12px; border-radius: 50%; background: var(--text-2);
      transition: transform var(--ops-dur-fast) var(--ops-ease), background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-switch[aria-checked="true"] .ops-switch-track { background: var(--btn-primary-bg); border-color: var(--btn-primary-bg); }
    .ops-switch[aria-checked="true"] .ops-switch-track::after { background: var(--btn-primary-ink); transform: translateX(18px); }
    :root[dir="rtl"] .ops-switch[aria-checked="true"] .ops-switch-track::after { transform: translateX(-18px); }
    .ops-switch[aria-disabled="true"] { cursor: progress; }
    .ops-switch[aria-disabled="true"] .ops-switch-track { opacity: 0.55; }
    .ops-switches-foot { margin: 12px 0 0; font-size: 0.75rem; line-height: 1.5; color: var(--text-2); }
    @media (forced-colors: active) {
      .ops-switch-track::after { background: ButtonText; }
      .ops-switch[aria-checked="true"] .ops-switch-track { background: Highlight; border-color: Highlight; forced-color-adjust: none; }
      .ops-switch[aria-checked="true"] .ops-switch-track::after { background: HighlightText; }
    }

    /* Buttons: pill shaped, ghost hover, spring press */
    .ops-btn {
      min-height: 40px; padding: 0 16px; border-radius: 999px;
      background: transparent; border: 1px solid var(--border-1); color: var(--text-0);
      font: inherit; font-size: 0.8125rem; font-weight: 500; line-height: 1.2;
      cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 8px;
      text-decoration: none; white-space: nowrap;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), border-color var(--ops-dur-fast) var(--ops-ease),
        box-shadow var(--ops-dur-fast) var(--ops-ease), transform 140ms var(--ops-spring);
    }
    .ops-btn svg { flex: none; }
    .ops-btn:hover { background: var(--ghost-hover); }
    .ops-btn:active { background: var(--ghost-active); transform: scale(0.97); }
    a.ops-btn { color: var(--text-0); }
    .ops-btn.primary,
    .ops-btn.gold,
    a.ops-btn.primary { background: var(--btn-primary-bg); border-color: transparent; color: var(--btn-primary-ink); }
    .ops-btn.primary:hover,
    .ops-btn.gold:hover,
    a.ops-btn.primary:hover { background: var(--btn-primary-hover); box-shadow: var(--shadow-sm); }

    .ops-grid { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: var(--ops-grid-gap); }
    .ops-span-3 { grid-column: span 3; }
    .ops-span-4 { grid-column: span 4; }
    .ops-span-6 { grid-column: span 6; }
    .ops-span-8 { grid-column: span 8; }
    .ops-span-12 { grid-column: span 12; }

    .ops-stat-grid {
      display: grid; grid-template-columns: repeat(var(--ops-stat-cols, 3), minmax(0, 1fr)); gap: var(--ops-grid-gap);
    }
    .ops-stat-grid.cols-3 { --ops-stat-cols: 3; }
    .ops-stat-grid.cols-4,
    .ov-stats { --ops-stat-cols: 4; }
    @container workspace (max-width: 960px) {
      .ops-stat-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .ops-span-3, .ops-span-4 { grid-column: span 6; }
      .ops-span-8 { grid-column: span 12; }
    }
    @container workspace (max-width: 560px) {
      .ops-stat-grid { grid-template-columns: minmax(0, 1fr); }
      .ops-grid > * { grid-column: span 12; }
    }
    .ops-stat {
      position: relative; display: flex; flex-direction: column; gap: var(--offset-icon-text); min-width: 0;
      padding: var(--ops-card-pad); border-radius: 16px;
      background: var(--ops-panel); border: 1px solid var(--border-0); box-shadow: var(--shadow-sm);
      text-decoration: none; color: inherit;
      transition: border-color var(--ops-dur-fast) var(--ops-ease), box-shadow var(--ops-dur-base) var(--ops-ease), transform 140ms var(--ops-spring);
    }
    @supports (grid-template-rows: subgrid) {
      .ops-stat-grid:not(:has(.ops-stat-slot)) > .ops-stat { display: grid; grid-row: span 3; grid-template-rows: subgrid; row-gap: var(--offset-icon-text); }
    }
    a.ops-stat:hover { border-color: var(--border-1); box-shadow: var(--shadow-md); }
    a.ops-stat:active { transform: scale(0.99); }
    .ops-stat-label {
      display: flex; align-items: center; justify-content: space-between; gap: var(--space-2);
      font-size: 0.8125rem; font-weight: 500; line-height: var(--lh-section); color: var(--text-2);
    }
    .ops-stat-go {
      display: inline-flex; flex: none; color: var(--text-3); opacity: 0; transform: translate(-2px, 2px);
      transition: opacity var(--ops-dur-fast) var(--ops-ease), transform var(--ops-dur-base) var(--ops-ease-out), color var(--ops-dur-fast) var(--ops-ease);
    }
    :root[dir="rtl"] .ops-stat-go { transform: translate(2px, 2px) scaleX(-1); }
    a.ops-stat:hover .ops-stat-go,
    a.ops-stat:focus-visible .ops-stat-go { opacity: 1; transform: none; color: var(--accent); }
    :root[dir="rtl"] a.ops-stat:hover .ops-stat-go,
    :root[dir="rtl"] a.ops-stat:focus-visible .ops-stat-go { transform: scaleX(-1); }
    @media (hover: none) { .ops-stat-go { opacity: 1; transform: none; } }
    .ops-stat-row { display: flex; align-items: baseline; justify-content: space-between; gap: 4px 12px; flex-wrap: wrap; }
    .ops-stat-value {
      font-size: var(--ops-text-xl); line-height: var(--lh-tight); font-weight: 600; letter-spacing: -0.02em;
      color: var(--text-0); font-variant-numeric: tabular-nums lining-nums;
    }
    .ops-stat-unit { font-size: 0.875rem; font-weight: 400; letter-spacing: 0; color: var(--text-2); white-space: pre; }
    .ops-delta {
      display: inline-flex; align-items: center; gap: var(--space-1);
      font-size: 0.75rem; font-weight: 600; font-variant-numeric: tabular-nums lining-nums; color: var(--text-2);
    }
    .ops-delta.is-good { color: var(--ops-good-ink); }
    .ops-delta.is-bad { color: var(--ops-bad-ink); }
    .ops-stat-hint { font-size: 0.75rem; line-height: var(--lh-body); color: var(--text-3); font-variant-numeric: tabular-nums lining-nums; }
    .ops-sparkline { display: block; width: 100%; height: 42px; margin-top: 6px; color: var(--accent); overflow: visible; }
    .ops-chart-gate { stroke: var(--ops-good-ink); stroke-width: 1.25; stroke-dasharray: 4 3; }
    .ops-chart-band { fill: currentColor; fill-opacity: 0.14; stroke: none; }
    .ops-stat-slot { display: flex; flex-direction: column; gap: 4px; min-width: 0; height: 100%; }
    .ops-stat-slot > .ops-stat { flex: 1; }
    .ops-chart-table { font-size: 0.75rem; color: var(--text-3); padding-inline: 4px; }
    .ops-chart-table summary { cursor: pointer; display: inline-flex; align-items: center; min-height: 24px; color: var(--text-2); }
    .ops-chart-table summary:hover { color: var(--accent); }
    .ops-chart-table table { width: 100%; border-collapse: collapse; margin-top: 4px; font-variant-numeric: tabular-nums lining-nums; }
    .ops-chart-table th, .ops-chart-table td { padding: 4px 6px; border-bottom: 1px solid var(--ops-hairline); text-align: start; }
    .ops-chart-table .is-num { text-align: end; }

    .ov-cols { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); gap: var(--ops-band); align-items: start; }
    @media (max-width: 1080px) { .ov-cols { grid-template-columns: minmax(0, 1fr); } }
    .ov-side { display: grid; gap: var(--ops-band); min-width: 0; }
    .ops-panel {
      min-width: 0; background: var(--ops-panel); border: 1px solid var(--border-0);
      border-radius: 16px; box-shadow: var(--shadow-sm); overflow: hidden;
    }
    .ops-panel-head {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 20px;
      min-height: 56px; padding: 14px 20px; border-bottom: 1px solid var(--ops-hairline);
    }
    .ops-panel-head h2 { margin: 0; min-width: 0; font-size: 0.9375rem; line-height: 1.35; font-weight: 600; color: var(--text-0); }
    .ops-panel-body { padding: 16px 20px 20px; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    .ops-panel-body:has(> .ops-table:only-child) { padding: 0; }
    .ops-panel-end { margin-inline-start: auto; display: flex; align-items: center; gap: 8px; }
    .ops-panel-note { margin: 0 0 16px; font-size: 0.8125rem; line-height: 1.55; color: var(--text-2); }

    /* Status readings: plain text, meaning carried by a text-safe ink (no capsules). */
    .ops-chip,
    .ov-chip {
      display: inline-flex; align-items: center; gap: var(--offset-icon-text); padding: 0; border: 0; border-radius: 0; background: none;
      font-size: 0.8125rem; font-weight: 500; line-height: var(--lh-data); color: var(--text-2);
    }
    .ops-chip svg, .ov-chip svg { flex: none; }
    .ops-chip-row { display: inline-flex; align-items: center; flex-wrap: wrap; gap: var(--space-2) var(--space-4); }
    .ops-page-actions > .ops-chip,
    .ops-page-actions > .ops-fresh { margin-inline-end: var(--space-2); }
    .ops-chip.good, .ops-chip.is-good, .ov-chip.good { color: var(--ops-good-ink); }
    .ops-chip.warn, .ops-chip.is-warn, .ov-chip.warn { color: var(--ops-warn-ink); }
    .ops-chip.bad, .ops-chip.is-danger { color: var(--ops-bad-ink); }
    .ops-chip.info, .ops-chip.is-info { color: var(--ops-info-ink); }
    .ops-fresh { display: inline-flex; align-items: center; gap: 8px; font-size: 0.8125rem; font-weight: 500; color: var(--text-2); }
    .ops-fresh-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ssra-civic-green); flex: none; }
    .ops-fresh-dot.is-stale { background: var(--text-3); }
    .ops-meta-xs { font-size: 0.75rem; color: var(--text-3); }

    .ops-table-scroll { overflow-x: auto; max-block-size: min(70dvh, 720px); }
    .ops-table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: var(--ops-table-font); color: var(--text-1); font-variant-numeric: tabular-nums lining-nums; }
    .ops-table th, .ops-table td {
      min-height: var(--ops-row-h); padding: var(--ops-cell-py) var(--ops-cell-px); text-align: start; vertical-align: middle; border-bottom: 1px solid var(--ops-hairline);
    }
    .ops-table th {
      position: sticky; inset-block-start: 0; z-index: 2;
      padding-block: 10px; background: var(--ops-inset); border-bottom-color: var(--border-0);
      font-size: 0.75rem; font-weight: 500; line-height: var(--lh-meta); color: var(--text-3); white-space: nowrap;
    }
    .ops-table th:first-child, .ops-table td:first-child { position: sticky; inset-inline-start: 0; z-index: 1; background: var(--ops-panel); border-inline-end: 1px solid var(--ops-hairline); }
    .ops-table th:first-child { background: var(--ops-inset); z-index: 3; }
    @media (max-width: 640px) {
      .ops-table th, .ops-table td { padding-inline: 10px; }
      /* Narrow the pinned column on a phone: the row keeps its name and its buttons stay uncovered. */
      .ops-table th:first-child, .ops-table td:first-child { min-width: 7rem; max-width: 7rem; white-space: normal; overflow-wrap: anywhere; }
      .ops-panel-body, .ops-table-scroll { scroll-padding-inline-start: 7.5rem; }
    }
    .ops-table tbody tr:hover td:first-child { background: linear-gradient(var(--ops-row-hover), var(--ops-row-hover)), var(--ops-panel); }
    .ops-table .is-num { text-align: end; font-variant-numeric: tabular-nums lining-nums; white-space: nowrap; }
    .ops-panel-body > .ops-table:only-child th:first-child,
    .ops-panel-body > .ops-table:only-child td:first-child { padding-inline-start: 20px; }
    .ops-panel-body > .ops-table:only-child th:last-child,
    .ops-panel-body > .ops-table:only-child td:last-child { padding-inline-end: 20px; }
    .ops-table tbody tr { transition: background-color var(--ops-dur-fast) var(--ops-ease); }
    .ops-table tbody tr:hover { background: var(--ops-row-hover); }
    .ops-table tbody tr:last-child td { border-bottom: 0; }
    .ops-table td strong { font-weight: 500; color: var(--text-0); }

    /* Definition lists */
    .ov-kv { margin: 0; display: grid; }
    .ov-kv > div {
      display: flex; align-items: baseline; justify-content: space-between; flex-wrap: wrap; gap: 4px 16px;
      padding: 10px 0; border-bottom: 1px solid var(--ops-hairline);
    }
    .ov-kv > div:first-child { padding-top: 0; }
    .ov-kv > div:last-child { padding-bottom: 0; border-bottom: 0; }
    .ov-kv dt { font-size: 0.8125rem; color: var(--text-2); }
    .ov-kv dd { margin: 0; font-size: 0.8125rem; font-weight: 500; color: var(--text-0); text-align: end; overflow-wrap: anywhere; }

    /* Review queue rows: selection is carried by the row's own border colour and a surface tint. */
    .ov-review-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
    .ov-review-item {
      display: grid; gap: 4px; padding: var(--ops-row-pad); border: 1px solid transparent; border-radius: 12px; background: transparent;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), border-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ov-review-item.is-clickable { cursor: pointer; }
    .ov-review-item.is-clickable:hover { background: var(--ops-row-hover); }
    .ov-review-item.is-selected,
    .ov-review-item.is-selected:hover { border-color: var(--accent); background: var(--accent-soft); }
    .ov-review-list > .ov-review-item:not(.is-clickable) {
      padding-inline: 0; border-radius: 0; border-bottom-color: var(--ops-hairline);
    }
    .ov-review-list > .ov-review-item:not(.is-clickable):first-child { padding-top: 0; }
    .ov-review-list > .ov-review-item:not(.is-clickable):last-child { padding-bottom: 0; border-bottom-color: transparent; }
    .ov-review-top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--space-1) var(--space-4); }
    .ops-ticket-title { font-size: 0.875rem; font-weight: 500; color: var(--text-0); }
    .ops-review-link { justify-self: start; font-size: 0.875rem; font-weight: 500; color: var(--text-0); text-decoration: none; }
    .ops-review-link:hover { color: var(--accent); text-decoration: underline; text-underline-offset: 2px; }
    .ops-review-quote { margin: 0; font-size: 0.8125rem; line-height: 1.5; color: var(--text-2); }
    .ops-duty-lead { margin: 0 0 16px; font-size: 0.875rem; color: var(--text-2); }
    .ops-duty-lead strong { font-weight: 600; color: var(--text-0); }

    /* Copilot case panel */
    .ops-msg-box { margin-bottom: 16px; padding: 14px 16px; border-radius: 12px; background: var(--ops-inset); border: 1px solid var(--border-0); }
    .ops-msg-head { margin-bottom: 4px; font-size: 0.75rem; font-weight: 500; color: var(--text-3); }
    .ops-msg-body { font-size: 0.875rem; line-height: 1.55; color: var(--text-0); }
    .ops-draft-wrap { margin-bottom: 12px; }
    .ops-draft-label { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; font-size: 0.8125rem; font-weight: 500; color: var(--text-1); }
    .ops-draft-label svg { color: var(--accent); }
    .ops-draft-textarea {
      display: block; width: 100%; min-height: 136px; padding: 12px 14px; border-radius: 12px; resize: vertical;
      background: var(--ops-panel); color: var(--text-0); border: 1px solid var(--border-1);
      font: inherit; font-size: 0.875rem; line-height: 1.55;
      transition: border-color 150ms var(--ops-ease), box-shadow 150ms var(--ops-ease);
    }
    .ops-draft-textarea:hover { border-color: var(--border-2); }
    .ops-draft-textarea:focus { border-color: var(--ssra-blue); }
    .ops-chips-row { display: flex; flex-wrap: wrap; gap: 8px 20px; margin-bottom: 16px; }
    .ops-chips-row > .ops-chip + .ops-chip { margin-inline-start: 0; }
    .ops-actions-row, .ops-actions-row-mt { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
    .ops-actions-row-mt { margin-top: 16px; }
    .ops-status-msg { margin-top: 12px; font-size: 0.8125rem; font-weight: 500; color: var(--ops-warn-ink); }

    /* Control-plane pieces */
    .ops-degrade-bar {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px;
      margin-bottom: 16px; padding-bottom: 16px; border-bottom: 1px solid var(--ops-hairline);
    }
    .ops-degrade-label { font-size: 0.8125rem; font-weight: 500; color: var(--text-0); }
    .ops-release-steps { margin: 0; padding: 0; list-style: none; display: grid; font-size: 0.8125rem; line-height: 1.5; }
    .ops-release-steps li { padding: 10px 0; border-bottom: 1px solid var(--ops-hairline); }
    .ops-release-steps li:first-child { padding-top: 0; }
    .ops-release-steps li:last-child { padding-bottom: 0; border-bottom: 0; }
    .ops-release-steps strong { font-weight: 600; color: var(--text-0); }
    .ops-release-steps .ops-chip { display: inline; }

    /* Empty states & the preview notice */
    .ops-empty {
      display: flex; flex-direction: column; align-items: center; gap: 8px;
      padding: 32px 20px; text-align: center; border-radius: 12px; background: var(--ops-inset);
    }
    .ops-empty-mark {
      display: grid; place-items: center; width: 44px; height: 44px; margin-bottom: 4px;
      border-radius: 50%; background: var(--accent-soft); color: var(--accent);
    }
    .ops-empty-title { margin: 0; font-size: 0.9375rem; font-weight: 600; color: var(--text-0); }
    .ops-empty-body { margin: 0; max-width: 44ch; font-size: 0.8125rem; line-height: 1.55; color: var(--text-2); }
    .ops-preview-card { padding: 20px 24px; }
    .ops-preview-card p, .ops-preview-card li { margin: 0; font-size: 0.875rem; line-height: 1.6; color: var(--text-1); }
    .ops-preview-card p + p { margin-top: 8px; }
    .ops-preview-card ul { display: grid; gap: 4px; margin: 12px 0 0; padding-inline-start: 1.25rem; }
    .ops-preview-chip { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; font-size: 0.8125rem; font-weight: 600; color: var(--ops-warn-ink); }
    .is-hidden { display: none !important; }

    /* Command palette (public assistant Settings modal motion) */
    .ops-cmdk-backdrop {
      position: fixed; inset: 0; z-index: 90; display: none; place-items: start center; padding: 12vh 16px max(16px, calc(16px + var(--keyboard-inset, 0px)));
      background: var(--scrim); -webkit-backdrop-filter: blur(6px); backdrop-filter: blur(6px);
    }
    .ops-cmdk-backdrop.open { display: grid; animation: opsFade 180ms var(--ops-ease) both; }
    .ops-cmdk-dialog {
      width: min(600px, 100%); background: var(--ops-panel); border: 1px solid var(--border-0);
      border-radius: 20px; box-shadow: var(--shadow-modal); overflow: hidden;
    }
    .ops-cmdk-backdrop.open .ops-cmdk-dialog { animation: opsRise 240ms var(--ops-ease-out) both; }
    .ops-cmdk-input {
      width: 100%; min-height: 56px; padding: 0 20px; border: none; border-bottom: 1px solid var(--border-0);
      background: transparent; color: var(--text-0); font: inherit; font-size: 1rem;
    }
    .ops-cmdk-input::placeholder { color: var(--text-3); }
    .ops-cmdk-input:focus-visible { outline-offset: -3px; }
    .ops-cmdk-list { list-style: none; margin: 0; padding: 8px; max-height: min(360px, 50vh); overflow-y: auto; }
    .ops-cmdk-item {
      min-height: 40px; padding: 8px 12px; border-radius: 10px; cursor: pointer;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      color: var(--text-0); font-size: 0.875rem; transition: background-color 120ms var(--ops-ease);
    }
    .ops-cmdk-item:hover,
    .ops-cmdk-item[data-active="true"] { background: var(--ghost-hover); }
    .ops-cmdk-foot {
      display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 12px; padding: 10px 16px;
      border-top: 1px solid var(--border-0); background: var(--ops-inset); font-size: 0.75rem; color: var(--text-3);
    }
    .ops-cmdk-foot > span { display: inline-flex; align-items: center; gap: 6px; }

    /* Dedicated auth pages (/signin, /signup, /signin/callback): no rail, top bar or palette; one centred card on the
       public assistant's canvas. */
    .staff-shell[data-layout="auth"] .staff-rail,
    .staff-shell[data-layout="auth"] .call-console-bar,
    .staff-shell[data-layout="auth"] .ops-mobile-backdrop { display: none !important; }
    .staff-shell[data-layout="auth"] .staff-shell-content {
      margin-inline-start: 0; transition: none; background: var(--auth-canvas), var(--bg-0);
    }
    .staff-shell[data-layout="auth"] .ops-page {
      max-width: none; min-height: 100dvh; padding: 40px 16px;
      display: flex; flex-direction: column; align-items: center; justify-content: center;
    }
    .signin-wrap { width: 100%; max-width: 420px; display: flex; flex-direction: column; align-items: stretch; gap: 16px; }
    .signin-card {
      width: 100%; padding: 32px; background: var(--ops-panel); border: 1px solid var(--border-0); border-radius: 24px;
      box-shadow: var(--auth-card-shadow);
    }
    .auth-brand { display: flex; flex-direction: column; align-items: center; gap: 10px; margin-bottom: 20px; }
    .signin-mark {
      display: grid; place-items: center; width: 48px; height: 48px;
      border-radius: 50%; background: var(--grad-primary); color: var(--on-grad); box-shadow: 0 6px 20px rgba(0, 93, 180, 0.25);
    }
    .signin-mark svg { width: 22px; height: 22px; }
    .auth-wordmark { font-size: 0.9375rem; font-weight: 500; letter-spacing: -0.005em; color: var(--text-1); }
    .signin-head { text-align: center; margin-bottom: 24px; }
    .signin-head h1 { margin: 0; font-size: 1.625rem; line-height: 1.2; font-weight: 500; letter-spacing: -0.015em; color: var(--text-0); }
    .signin-sub { margin: 8px 0 0; font-size: 0.875rem; line-height: 1.5; color: var(--text-2); }
    .signin-form { display: grid; gap: 16px; }
    .signin-field { display: grid; gap: 6px; }
    .signin-label { font-size: 0.8125rem; font-weight: 500; color: var(--text-1); }
    .signin-input {
      width: 100%; min-height: 44px; padding: 0 14px; border-radius: 12px; border: 1px solid var(--border-1);
      background: var(--ops-panel); color: var(--text-0); font: inherit; font-size: 0.875rem;
      transition: border-color 150ms var(--ops-ease), box-shadow 150ms var(--ops-ease);
    }
    .signin-input:hover { border-color: var(--border-2); }
    .signin-input:focus { border-color: var(--ssra-blue); }
    .signin-input::placeholder { color: var(--text-3); }
    .signin-primary, .signin-secondary {
      width: 100%; min-height: 44px; padding: 0 20px; border-radius: 999px;
      font: inherit; font-size: 0.875rem; font-weight: 500; cursor: pointer; text-decoration: none;
      display: inline-flex; align-items: center; justify-content: center; gap: 8px;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), box-shadow var(--ops-dur-fast) var(--ops-ease), transform 140ms var(--ops-spring);
    }
    .signin-primary { margin-top: 4px; background: var(--btn-primary-bg); color: var(--btn-primary-ink); border: 1px solid transparent; }
    .signin-primary:hover { background: var(--btn-primary-hover); box-shadow: var(--shadow-sm); }
    .signin-secondary { background: transparent; color: var(--text-0); border: 1px solid var(--border-1); }
    .signin-secondary:hover { background: var(--ghost-hover); }
    .signin-primary:active, .signin-secondary:active { transform: scale(0.98); }
    .auth-divider { display: flex; align-items: center; gap: 12px; margin: 20px 0; font-size: 0.75rem; color: var(--text-3); }
    .auth-divider-line { flex: 1; height: 1px; background: var(--border-0); }
    .auth-actions { display: grid; gap: 8px; margin-top: 20px; }
    .signin-status {
      margin: 16px 0 0; padding: 12px 14px; border-radius: 12px; border: 1px solid var(--border-1);
      background: var(--ops-inset); color: var(--text-1); font-size: 0.8125rem; line-height: 1.5; overflow-wrap: anywhere;
    }
    .signin-status.ok {
      border-color: color-mix(in srgb, var(--ops-good-ink) 35%, transparent);
      background: color-mix(in srgb, var(--ops-good-ink) 7%, var(--ops-panel)); color: var(--ops-good-ink);
    }
    .signin-status.error {
      border-color: color-mix(in srgb, var(--ops-bad-ink) 35%, transparent);
      background: color-mix(in srgb, var(--ops-bad-ink) 6%, var(--ops-panel)); color: var(--ops-bad-ink);
    }
    .signin-status.info {
      border-color: color-mix(in srgb, var(--accent) 35%, transparent);
      background: var(--accent-soft); color: var(--text-0);
    }
    .auth-foot { display: grid; justify-items: center; gap: 12px; margin-top: 24px; font-size: 0.8125rem; color: var(--text-2); text-align: center; }
    .auth-foot p { margin: 0; }
    .auth-foot a { color: var(--accent); font-weight: 500; text-decoration: underline; text-underline-offset: 2px; }
    .auth-foot .auth-back { color: var(--text-2); font-weight: 400; text-decoration: none; }
    .auth-foot .auth-back:hover { color: var(--text-0); text-decoration: underline; }
    .auth-note { margin: 0; font-size: 0.75rem; line-height: 1.5; color: var(--text-2); text-align: center; }
    @media (max-width: 480px) {
      .staff-shell[data-layout="auth"] .ops-page { justify-content: flex-start; padding: 24px 16px; }
      .signin-card { padding: 24px 20px; border-radius: 20px; }
    }

    @keyframes opsFade { from { opacity: 0; } }
    @keyframes opsRise { from { opacity: 0; transform: translateY(8px) scale(0.985); } }
    @keyframes opsMenuIn { from { opacity: 0; transform: translateY(4px); } }
    @keyframes opsDrawerIn { from { opacity: 0; transform: translateX(24px); } }
    :root[dir="rtl"] .ops-notif-backdrop.open .ops-notif-drawer { animation-name: opsDrawerInRtl; }
    @keyframes opsDrawerInRtl { from { opacity: 0; transform: translateX(-24px); } }

    /* Enterprise top-bar breadcrumb, utility icon buttons, danger controls & density indicator */
    .ops-breadcrumb {
      display: inline-flex; align-items: center; gap: 6px; min-width: 0;
      margin-inline-end: 14px; font-size: 0.78rem; color: var(--text-3); white-space: nowrap;
    }
    .ops-breadcrumb ol { list-style: none; margin: 0; padding: 0; display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
    .ops-breadcrumb li { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
    .ops-breadcrumb a { color: var(--text-2); text-decoration: none; border-radius: 6px; padding: 2px 4px; }
    .ops-breadcrumb a:hover { color: var(--accent); text-decoration: underline; text-underline-offset: 3px; }
    .ops-breadcrumb-cur { color: var(--text-0); font-weight: 500; overflow: hidden; text-overflow: ellipsis; max-width: 24ch; }
    .ops-breadcrumb-sep { display: inline-flex; color: var(--text-3); opacity: 0.7; }
    :root[dir="rtl"] .ops-breadcrumb-sep { transform: scaleX(-1); }
    @media (max-width: 1120px) { .ops-breadcrumb { display: none; } }

    .ops-icon-btn {
      position: relative; min-width: 40px; min-height: 40px; padding: 0 10px; border-radius: 999px;
      background: transparent; border: 1px solid var(--border-1); color: var(--text-0);
      font: inherit; font-size: 0.78rem; font-weight: 500; cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), border-color var(--ops-dur-fast) var(--ops-ease), transform 140ms var(--ops-spring);
    }
    .ops-icon-btn:hover { background: var(--ghost-hover); border-color: var(--border-2); }
    .ops-icon-btn:active { background: var(--ghost-active); transform: scale(0.97); }
    .ops-icon-btn[aria-pressed="true"],
    .ops-icon-btn[aria-expanded="true"] { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
    .ops-notif-badge {
      display: inline-flex; align-items: center; justify-content: center;
      min-width: 18px; height: 18px; padding: 0 5px; border-radius: 999px;
      background: var(--btn-primary-bg); color: var(--btn-primary-ink);
      font-size: 0.75rem; font-weight: 600; line-height: 1; font-variant-numeric: tabular-nums lining-nums;
      transform: translateY(calc(var(--offset-badge-nudge) * -0.5));
    }
    .ops-notif-badge.is-zero { display: none; }
    .ops-btn.danger {
      background: var(--ops-bad-ink); border-color: transparent; color: var(--ops-danger-ink);
    }
    .ops-btn.danger:hover { filter: brightness(0.92); box-shadow: var(--shadow-sm); }
    .ops-btn[disabled], .ops-icon-btn[disabled] { opacity: 0.55; cursor: not-allowed; transform: none; }
    .staff-acct-item.is-danger { color: var(--ops-bad-ink); }

    /* Enterprise Notification Center Slide-Over Drawer */
    .ops-notif-backdrop {
      position: fixed; inset: 0; z-index: 88; display: none; justify-content: flex-end; align-items: stretch;
      background: var(--scrim); -webkit-backdrop-filter: blur(4px); backdrop-filter: blur(4px);
    }
    .ops-notif-backdrop.open { display: flex; animation: opsFade 160ms var(--ops-ease) both; }
    .ops-notif-drawer {
      width: min(440px, 100vw); height: 100dvh; display: flex; flex-direction: column;
      background: var(--ops-panel); color: var(--text-1);
      border-inline-start: 1px solid var(--border-0); box-shadow: var(--shadow-modal);
      padding-bottom: max(0px, calc(var(--keyboard-inset, 0px) + env(safe-area-inset-bottom)));
    }
    .ops-notif-backdrop.open .ops-notif-drawer { animation: opsDrawerIn 220ms var(--ops-ease-out) both; }
    .ops-notif-head {
      display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
      padding: max(16px, env(safe-area-inset-top)) 20px 12px; border-bottom: 1px solid var(--ops-hairline);
    }
    .ops-notif-head h2 { margin: 0; font-size: 1rem; font-weight: 600; color: var(--text-0); }
    .ops-notif-sub { margin: 4px 0 0; font-size: 0.75rem; line-height: 1.45; color: var(--text-3); }
    .ops-notif-tabs {
      display: flex; align-items: center; gap: 4px; overflow-x: auto; padding: 10px 16px;
      border-bottom: 1px solid var(--ops-hairline); scrollbar-width: none;
    }
    .ops-notif-tabs::-webkit-scrollbar { display: none; }
    .ops-notif-tab {
      flex: none; min-height: 34px; padding: 0 11px; border-radius: 999px; border: 1px solid transparent;
      background: transparent; color: var(--text-2); font: inherit; font-size: 0.78rem; font-weight: 500;
      cursor: pointer; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;
      transition: background-color var(--ops-dur-fast) var(--ops-ease), color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-notif-tab:hover { background: var(--ghost-hover); color: var(--text-0); }
    .ops-notif-tab[aria-selected="true"] {
      background: var(--accent-soft); border-color: var(--accent); color: var(--accent);
    }
    .ops-tab-count { font-size: 0.75rem; font-weight: 600; font-variant-numeric: tabular-nums lining-nums; opacity: 0.85; }
    .ops-notif-bulk {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;
      padding: 8px 16px; background: var(--ops-inset); border-bottom: 1px solid var(--ops-hairline);
    }
    .ops-notif-bulk-btn {
      min-height: 32px; padding: 0 10px; border-radius: 8px; border: 1px solid var(--border-1);
      background: var(--ops-panel); color: var(--text-1); font: inherit; font-size: 0.75rem; font-weight: 500;
      cursor: pointer; display: inline-flex; align-items: center; gap: 6px;
      transition: background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-notif-bulk-btn:hover:not([disabled]) { background: var(--ghost-hover); color: var(--text-0); }
    .ops-notif-bulk-btn[disabled] { opacity: 0.45; cursor: not-allowed; }
    .ops-notif-body { flex: 1; overflow-y: auto; padding: 12px 16px 20px; }
    .ops-notif-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
    .ops-notif-row {
      border: 1px solid var(--border-0); border-radius: 12px; background: var(--ops-panel);
      transition: border-color var(--ops-dur-fast) var(--ops-ease), background-color var(--ops-dur-fast) var(--ops-ease);
    }
    .ops-notif-row.is-unread {
      border-color: var(--border-1);
      background: color-mix(in srgb, var(--accent-soft) 55%, var(--ops-panel));
    }
    .ops-notif-row.is-expanded { border-color: var(--accent); }
    .ops-notif-trigger {
      width: 100%; padding: 12px 14px; border: 0; background: transparent; color: inherit;
      font: inherit; text-align: start; cursor: pointer; display: grid; gap: 4px; border-radius: 11px;
    }
    .ops-notif-trigger:hover { background: var(--ops-row-hover); }
    .ops-notif-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 0.75rem; }
    .ops-notif-actor { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; color: var(--text-0); min-width: 0; }
    .ops-unread-dot {
      width: 8px; height: 8px; border-radius: 50%; background: var(--accent); flex: none;
    }
    .ops-notif-time { color: var(--text-3); font-variant-numeric: tabular-nums; white-space: nowrap; }
    .ops-notif-title { font-size: 0.84rem; font-weight: 500; line-height: 1.4; color: var(--text-0); }
    .ops-notif-row:not(.is-unread) .ops-notif-title { font-weight: 400; color: var(--text-1); }
    .ops-notif-preview { font-size: 0.78rem; line-height: 1.45; color: var(--text-2); }
    .ops-notif-detail {
      padding: 10px 14px 12px; border-top: 1px solid var(--ops-hairline);
      display: grid; gap: 10px; font-size: 0.8rem; line-height: 1.5; color: var(--text-1);
    }
    .ops-notif-detail p { margin: 0; }
    .ops-notif-meta-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--offset-icon-text); font-size: 0.75rem; color: var(--text-3); }
    .ops-notif-row-actions { display: flex; align-items: center; flex-wrap: wrap; gap: var(--offset-icon-text); }
    .ops-notif-foot {
      padding: 10px 16px; border-top: 1px solid var(--ops-hairline); background: var(--ops-inset);
      font-size: 0.75rem; color: var(--text-3); display: flex; justify-content: space-between; align-items: center; gap: var(--space-2);
    }

    /* Accessible Confirmation & Shortcuts Modals */
    .ops-dialog-backdrop {
      position: fixed; inset: 0; z-index: 92; display: none; place-items: center; padding: 16px;
      background: var(--scrim); -webkit-backdrop-filter: blur(6px); backdrop-filter: blur(6px);
    }
    .ops-dialog-backdrop.open { display: grid; animation: opsFade 160ms var(--ops-ease) both; }
    .ops-dialog-card {
      width: min(480px, 100%); max-height: min(86dvh, 640px); overflow-y: auto;
      background: var(--ops-panel); color: var(--text-1); border: 1px solid var(--border-0);
      border-radius: 20px; box-shadow: var(--shadow-modal); padding: 22px 24px; display: grid; gap: 14px;
    }
    .ops-dialog-backdrop.open .ops-dialog-card { animation: opsRise 200ms var(--ops-ease-out) both; }
    .ops-dialog-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
    .ops-dialog-head h2 { margin: 0; font-size: 1.05rem; font-weight: 600; color: var(--text-0); display: inline-flex; align-items: center; gap: 8px; }
    .ops-dialog-body { margin: 0; font-size: 0.875rem; line-height: 1.55; color: var(--text-2); }
    .ops-dialog-actions { display: flex; align-items: center; justify-content: flex-end; flex-wrap: wrap; gap: 8px; margin-top: 4px; }
    .ops-kbd-grid { margin: 0; display: grid; gap: 8px; }
    .ops-kbd-grid > div {
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 8px 0; border-bottom: 1px solid var(--ops-hairline); font-size: 0.82rem;
    }
    .ops-kbd-grid > div:last-child { border-bottom: 0; padding-bottom: 0; }
    .ops-kbd-grid dt { color: var(--text-1); }
    .ops-kbd-grid dd { margin: 0; }
    .ops-kbd-pill {
      display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 6px;
      background: var(--ops-inset); border: 1px solid var(--border-1); color: var(--text-0);
      font-size: 0.75rem; font-weight: 500;
    }

    /* Filter Toolbars, Dirty-Draft Bar, Expandable Forensic Details & Polite Toast */
    .ops-toolbar {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px 12px;
      padding: 12px 16px; border-bottom: 1px solid var(--ops-hairline); background: var(--ops-inset);
    }
    .ops-search-input {
      flex: 1 1 200px; min-height: 36px; padding: 6px 12px; border-radius: 999px;
      border: 1px solid var(--border-1); background: var(--ops-panel); color: var(--text-0);
      font: inherit; font-size: 0.82rem;
    }
    .ops-search-input::placeholder { color: var(--text-3); }
    .ops-vc-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
    .ops-vc-result {
      margin-top: 12px; padding: 12px 14px; border-radius: 12px;
      border: 1px solid var(--border-1); background: var(--ops-inset);
      font-size: 0.82rem; line-height: 1.5; color: var(--text-1);
    }
    .ops-draft-head-row {
      display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 8px;
    }
    .ops-draft-head-row .ops-draft-label { margin-bottom: 0; }
    .ops-draft-dirty-bar { display: inline-flex; align-items: center; gap: 8px; font-size: 0.76rem; color: var(--ops-warn-ink); font-weight: 500; }
    .ops-link-btn {
      padding: 4px 8px; min-height: 28px; border-radius: 6px; border: 1px solid var(--border-1);
      background: transparent; color: var(--text-1); font: inherit; font-size: 0.75rem; font-weight: 500;
      cursor: pointer; display: inline-flex; align-items: center; gap: 4px;
    }
    .ops-link-btn:hover { background: var(--ghost-hover); color: var(--text-0); }
    .ops-expand-btn {
      min-width: 28px; min-height: 28px; padding: 0 8px; border-radius: 8px; border: 1px solid var(--border-1);
      background: transparent; color: var(--text-1); font: inherit; font-size: 0.74rem; font-weight: 500;
      cursor: pointer; display: inline-flex; align-items: center; gap: 4px; white-space: nowrap;
    }
    .ops-expand-btn:hover { background: var(--ghost-hover); color: var(--text-0); }
    .ops-expand-btn[aria-expanded="true"] { background: var(--accent-soft); border-color: var(--accent); color: var(--accent); }
    .ops-detail-row td { background: var(--ops-inset); padding: 12px 20px; border-bottom: 1px solid var(--border-0); }
    .ops-detail-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 8px 16px; font-size: 0.76rem; }
    .ops-detail-grid dt { color: var(--text-3); font-weight: 500; margin-bottom: 2px; }
    .ops-detail-grid dd { margin: 0; color: var(--text-0); overflow-wrap: anywhere; }
    .ops-review-select-btn {
      width: 100%; border: 0; background: transparent; color: inherit; font: inherit; text-align: start;
      cursor: pointer; display: grid; gap: 4px; padding: 0;
    }

    .ops-toast-region {
      position: fixed; inset-block-end: max(16px, calc(16px + env(safe-area-inset-bottom)));
      inset-inline-end: max(16px, env(safe-area-inset-right)); z-index: 96;
      pointer-events: none; max-width: min(380px, calc(100vw - 32px));
    }
    .ops-toast {
      pointer-events: auto; padding: 10px 14px; border-radius: 12px;
      background: var(--ops-panel); color: var(--text-0); border: 1px solid var(--border-1);
      box-shadow: var(--shadow-lg); font-size: 0.8125rem; line-height: 1.45;
      display: flex; align-items: center; gap: 8px; animation: opsRise 180ms var(--ops-ease-out) both;
    }

    /* Phone drawer */
    .mobile-nav-btn { display: none; }
    .ops-mobile-backdrop { display: none; position: fixed; inset: 0; background: var(--scrim); z-index: 25; }
    @media (pointer: coarse), (max-width: 820px) {
      .staff-rail-pin, .staff-rail-toggle, .ops-cmdk-trigger, .ops-btn, .ops-icon-btn, .ops-notif-tab, .ops-notif-bulk-btn, .ops-expand-btn, .staff-acct-item, .staff-rail a.nav-item, .ops-seg-btn, .ops-cmdk-item { min-height: 44px; min-block-size: 44px; }
      .staff-rail-pin, .staff-rail-toggle, .ops-icon-btn, .ops-seg-btn { min-width: 44px; min-inline-size: 44px; }
      .signin-input, .ops-draft-textarea, .ops-search-input { font-size: 1rem; }
    }
    @media (max-width: 820px) {
      .staff-shell { --rail-w: 0px !important; }
      .staff-rail {
        transform: translateX(-100%); visibility: hidden; width: min(280px, 86vw) !important;
        transition: transform 220ms var(--ops-ease), visibility 0s linear 220ms;
      }
      :root[dir="rtl"] .staff-rail { transform: translateX(100%); }
      .staff-rail.is-drawer-open {
        transform: translateX(0); visibility: visible; box-shadow: 0 18px 48px rgba(0, 0, 0, 0.32);
        transition: transform 220ms var(--ops-ease), visibility 0s;
      }
      :root[dir="rtl"] .staff-rail.is-drawer-open { transform: translateX(0); }
      .ops-mobile-backdrop.open { display: block; }
      .mobile-nav-btn { display: inline-flex; }
      .call-console-bar {
        position: static; display: grid; grid-template-columns: auto minmax(0, 1fr);
        grid-template-areas: "menu actions" "presence presence" "note note"; gap: 8px 12px; padding: max(8px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right)) 12px max(16px, env(safe-area-inset-left));
      }
      .call-bar-left { display: contents; }
      .call-bar-right { grid-area: actions; justify-content: flex-end; }
      #mobile-ops-nav-btn { grid-area: menu; justify-self: start; }
      .presence-pill { grid-area: presence; }
      #ops-presence-note { grid-area: note; margin-inline-start: 0; }
      .ops-page { padding: 20px max(16px, env(safe-area-inset-right)) max(48px, calc(24px + var(--keyboard-inset, 0px) + env(safe-area-inset-bottom))) max(16px, env(safe-area-inset-left)); }
      /* Always show labels, group headings, search text & account details inside the drawer. */
      .staff-rail .staff-rail-label,
      .staff-rail .staff-rail-group-label,
      .staff-rail .staff-brand-text,
      .staff-rail .staff-acct-meta { opacity: 1; }
      .staff-rail .staff-rail-group-label { height: auto; padding-block: 12px 6px; }
      .staff-rail.is-collapsed .ops-cmdk-trigger { justify-content: space-between; padding-inline: 12px 14px; }
      .staff-rail.is-collapsed .ops-cmdk-trigger-text { display: inline; }
      .staff-rail.is-collapsed .staff-acct-trigger { justify-content: flex-start; padding-inline: 4px 10px; }
      .staff-rail.is-collapsed .staff-acct-meta,
      .staff-rail.is-collapsed .staff-acct-chevron { display: flex; }
      .staff-rail-pin { display: none; }
    }
    @media (max-width: 480px) {
      .ops-panel-head, .ops-panel-body { padding-inline: 16px; }
      .ops-stat { padding: 16px; }
      .call-bar-right .ops-btn.primary { width: 44px; padding: 0; }
      .call-bar-right .ops-btn-label {
        position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
        overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
      }
    }

    @media (prefers-reduced-transparency: reduce) {
      .call-console-bar, .ops-cmdk-backdrop, .ops-notif-backdrop, .ops-dialog-backdrop { -webkit-backdrop-filter: none; backdrop-filter: none; }
      .call-console-bar { background: var(--bg-0); }
    }
    @media (forced-colors: active) {
      .staff-rail, .ops-stat, .ops-panel, .ops-btn, .ops-icon-btn, .ops-cmdk-dialog, .ops-notif-drawer, .ops-dialog-card, .ops-toast, .signin-card, .signin-secondary, .staff-acct-menu {
        border: 1px solid CanvasText;
      }
      .staff-rail a.nav-item.active, .ops-seg-btn.active, .ov-review-item.is-selected, .ops-notif-tab[aria-selected="true"] {
        outline: 2px solid Highlight;
        outline-offset: -2px;
      }
      :is(a, button, input, select, textarea, [tabindex]):focus-visible { outline-color: Highlight; }
    }
    @media print {
      .staff-rail, .call-console-bar, .ops-cmdk-backdrop, .ops-notif-backdrop, .ops-dialog-backdrop, .ops-toast-region, .ops-mobile-backdrop {
        display: none !important;
      }
      .staff-shell-content {
        margin-inline-start: 0 !important;
        background: #FFFFFF !important;
      }
      body, .ops-page, .ops-panel, .ops-stat {
        background: #FFFFFF !important;
        color: #000000 !important;
        box-shadow: none !important;
      }
    }
    @media (prefers-reduced-motion: reduce) {
      .staff-rail, .staff-shell-content, .staff-rail-label, .staff-rail-group-label, .staff-brand-text { transition: none !important; }
      *, *::before, *::after { scroll-behavior: auto !important; animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0s !important; }
    }
  `)}</style>
</head>
<body>
  <a class="staff-skip" href="#staff-main">Skip to content</a>

  <div class="staff-shell" id="ssra-staff-shell" data-layout="${isAuthRoute(currentPath) ? "auth" : "app"}">
    <div id="ops-mobile-backdrop" class="ops-mobile-backdrop" aria-hidden="true"></div>
    <!-- Left Vertical Operations Rail (StaffGuard.tsx pattern) -->
    <nav id="staff-rail" class="staff-rail is-expanded" aria-label="Staff console preview navigation">
      <div class="staff-rail-head">
        <a class="staff-brand" href="/admin" aria-label="SSRA Operations Console preview">
          <span class="staff-brand-mark" aria-hidden="true">${ICONS.ssraCrest}</span>
          <span class="staff-brand-text">
            SSRA Assist
            <span class="staff-brand-sub">Operations console</span>
          </span>
        </a>
        <button type="button" id="rail-pin-btn" class="staff-rail-pin is-on" aria-label="Toggle preview navigation width" aria-pressed="true" title="Toggle preview navigation width">${ICONS.chevronsLeft}</button>
      </div>

      <div class="staff-rail-search">
        <button type="button" id="cmdk-open-btn" class="ops-cmdk-trigger" aria-haspopup="dialog" aria-label="Search console destinations">
          <span>${ICONS.search} <span class="ops-cmdk-trigger-text">Search console…</span></span>
          <kbd class="ops-kbd ops-cmdk-kbd">Ctrl+K</kbd>
        </button>
      </div>

      <div class="staff-rail-scroll" id="staff-rail-groups">${renderServerRailGroups(currentPath, "ssra_admin")}</div>

      <div class="staff-rail-foot">
        <div id="staff-acct-menu" class="staff-acct-menu" role="menu" aria-label="Preview persona and appearance">
          <div id="staff-preview-persona-group" role="group" aria-label="Preview persona, not access control">
            <div class="staff-acct-heading" aria-hidden="true">Preview persona · not access control</div>
            <button type="button" class="staff-acct-item" data-set-role="ssra_admin" role="menuitemradio" aria-checked="true" tabindex="-1"><span>Administrator view (preview)</span><span>${ICONS.check}</span></button>
            <button type="button" class="staff-acct-item" data-set-role="ssra_staff" role="menuitemradio" aria-checked="false" tabindex="-1"><span>Tax agent view (preview)</span><span></span></button>
            <button type="button" class="staff-acct-item" data-set-role="ssra_auditor" role="menuitemradio" aria-checked="false" tabindex="-1"><span>Auditor view (preview)</span><span></span></button>
          </div>
          <hr id="staff-preview-persona-sep" class="staff-acct-hr" role="separator" />
          <div role="group" aria-label="Appearance">
            <div class="staff-acct-heading" aria-hidden="true">Appearance</div>
            <button type="button" class="staff-acct-item" data-set-theme="system" role="menuitemradio" aria-checked="true" tabindex="-1"><span>${ICONS.monitor} System</span></button>
            <button type="button" class="staff-acct-item" data-set-theme="light" role="menuitemradio" aria-checked="false" tabindex="-1"><span>${ICONS.sun} Light</span></button>
            <button type="button" class="staff-acct-item" data-set-theme="dark" role="menuitemradio" aria-checked="false" tabindex="-1"><span>${ICONS.moon} Dark</span></button>
            <button type="button" class="staff-acct-item" data-set-theme="high-contrast" role="menuitemradio" aria-checked="false" tabindex="-1"><span>${ICONS.contrast} High contrast</span></button>
          </div>
          <hr class="staff-acct-hr" role="separator" />
          <div role="group" aria-label="Layout density">
            <div class="staff-acct-heading" aria-hidden="true">Table &amp; card density</div>
            <button type="button" class="staff-acct-item" data-set-density="comfortable" role="menuitemradio" aria-checked="false" tabindex="-1"><span>${ICONS.layoutDensity} Comfortable</span><span></span></button>
            <button type="button" class="staff-acct-item" data-set-density="default" role="menuitemradio" aria-checked="true" tabindex="-1"><span>${ICONS.layoutDensity} Default</span><span>${ICONS.check}</span></button>
            <button type="button" class="staff-acct-item" data-set-density="compact" role="menuitemradio" aria-checked="false" tabindex="-1"><span>${ICONS.layoutDensity} Compact</span><span></span></button>
          </div>
          <hr class="staff-acct-hr" role="separator" />
          <a id="acct-signin-link" href="/signin" data-nav="/signin" class="staff-acct-item" role="menuitem" tabindex="-1"><span>${ICONS.logIn} Sign in with Keycloak SSO</span></a>
          <a id="acct-signup-link" href="/signup" data-nav="/signup" class="staff-acct-item" role="menuitem" tabindex="-1"><span>${ICONS.userPlus} Create an account</span></a>
          <button type="button" id="acct-signout-btn" class="staff-acct-item is-danger is-hidden" data-action="signout" role="menuitem" tabindex="-1"><span>${ICONS.logOut} Sign out</span></button>
          <a href="${escapeHtml(publicAssistantUrl)}" class="staff-acct-item" role="menuitem" tabindex="-1"><span>${ICONS.messageSquare} Return to the public assistant</span><span>${ICONS.arrowUpRight}</span></a>
        </div>
        <button type="button" id="staff-acct-trigger" class="staff-acct-trigger" aria-label="Preview persona menu; not signed in" aria-expanded="false" aria-haspopup="menu">
          <span class="staff-acct-avatar"><span id="acct-initials">P</span></span>
          <span class="staff-acct-meta">
            <span class="staff-acct-name" id="acct-display-name">Preview persona</span>
            <span class="staff-acct-role" id="acct-role-label">Not signed in · preview only</span>
          </span>
          <span class="staff-acct-chevron">${ICONS.chevronUpDown}</span>
        </button>
      </div>
    </nav>

    <!-- Main Operations Content Column -->
    <div class="staff-shell-content">
      <!-- Preview status: operational data is hidden until an authenticated staff session is configured. -->
      <div class="call-console-bar" id="call-console-bar" role="note" aria-label="Staff console preview status">
        <div class="call-bar-left">
          <button type="button" id="mobile-ops-nav-btn" class="ops-btn mobile-nav-btn" aria-expanded="false" aria-controls="staff-rail">${ICONS.panelLeft} Menu</button>
          <nav id="ops-breadcrumb" class="ops-breadcrumb" aria-label="Breadcrumb">
            <ol>
              <li><a href="/admin" data-nav="/admin">SSRA Console</a><span class="ops-breadcrumb-sep" aria-hidden="true">${ICONS.chevronRight}</span></li>
              <li id="ops-bc-group">${escapeHtml(currentMeta.group)}<span class="ops-breadcrumb-sep" aria-hidden="true">${ICONS.chevronRight}</span></li>
              <li id="ops-bc-page" class="ops-breadcrumb-cur" aria-current="page">${escapeHtml(currentTitle)}</li>
            </ol>
          </nav>
          <span id="ops-presence-pill" class="presence-pill"><span id="ops-presence-icon" class="presence-icon" aria-hidden="true">${ICONS.eye}</span><span id="ops-presence-text">Preview only · no authenticated staff session</span></span>
          <span id="ops-presence-note">No live calls, taxpayer records, or service telemetry are shown.</span>
        </div>
        <div class="call-bar-right">
          <button type="button" id="ops-density-btn" class="ops-icon-btn" data-testid="ops-density-btn" data-action="toggle-density" aria-pressed="false" aria-label="Switch to compact density" title="Toggle table density (d)">${ICONS.layoutDensity}</button>
          <button type="button" id="ops-notif-btn" class="ops-icon-btn" data-testid="ops-notif-btn" aria-haspopup="dialog" aria-expanded="false" aria-controls="ops-notif-drawer" aria-label="Notifications" title="Notifications (n)">
            ${ICONS.bell}
            <span id="ops-notif-badge" class="ops-notif-badge is-zero" aria-hidden="true">0</span>
          </button>
          <button type="button" id="ops-shortcuts-btn" class="ops-icon-btn" data-testid="ops-shortcuts-btn" aria-haspopup="dialog" aria-expanded="false" aria-controls="ops-shortcuts-dialog" aria-label="Keyboard shortcuts and help" title="Keyboard shortcuts (?)">${ICONS.keyboard}</button>
          <a id="call-bar-signin-link" href="/signin" data-nav="/signin" class="ops-btn">Sign in</a>
          <a id="call-bar-signup-link" href="/signup" data-nav="/signup" class="ops-btn">Sign up</a>
          <button type="button" id="ops-signout-btn" class="ops-btn is-hidden" data-testid="ops-signout-btn" data-action="signout">${ICONS.logOut}<span>Sign out</span></button>
          <a href="${escapeHtml(publicAssistantUrl)}" class="ops-btn primary">${ICONS.messageSquare}<span class="ops-btn-label">Taxpayer MainChat</span></a>
        </div>
      </div>

      <main id="staff-main" class="ops-page" data-route="${escapeHtml(currentPath)}" tabindex="-1">
        ${renderRouteBody(currentPath, currentTitle, currentMeta.group, publicAssistantUrl, authError, nextPath)}
      </main>
    </div>
  </div>

  <!-- Enterprise Notification Center Slide-Over Drawer -->
  <div id="ops-notif-backdrop" class="ops-notif-backdrop" role="dialog" aria-modal="true" aria-labelledby="ops-notif-heading">
    <section id="ops-notif-drawer" class="ops-notif-drawer">
      <header class="ops-notif-head">
        <div>
          <h2 id="ops-notif-heading">Notifications</h2>
          <p id="ops-notif-sub" class="ops-notif-sub">Preview only · live operational alerts require a verified staff session.</p>
        </div>
        <button type="button" id="ops-notif-close-btn" class="ops-icon-btn" aria-label="Close notifications">${ICONS.close}</button>
      </header>
      <div id="ops-notif-tabs" class="ops-notif-tabs" role="tablist" aria-label="Notification filters"></div>
      <div id="ops-notif-bulk" class="ops-notif-bulk"></div>
      <div id="ops-notif-body" class="ops-notif-body"></div>
      <footer class="ops-notif-foot">
        <span>Up/Down navigate · Enter read · Esc close</span>
        <span id="ops-notif-foot-provenance">Preview mode</span>
      </footer>
    </section>
  </div>

  <!-- Unsaved-Work Sign-Out Confirmation Modal -->
  <div id="ops-signout-backdrop" class="ops-dialog-backdrop" role="dialog" aria-modal="true" aria-labelledby="ops-signout-heading">
    <div id="ops-signout-dialog" class="ops-dialog-card">
      <div class="ops-dialog-head">
        <h2 id="ops-signout-heading">${ICONS.alertTriangle} Unsaved Copilot edits</h2>
        <button type="button" id="ops-signout-close-btn" class="ops-icon-btn" aria-label="Cancel sign out">${ICONS.close}</button>
      </div>
      <p id="ops-signout-desc" class="ops-dialog-body">You have unsaved edits in the current Copilot reply draft. Signing out will discard unsaved text and terminate your session across all open browser tabs.</p>
      <div class="ops-dialog-actions">
        <button type="button" id="ops-signout-cancel-btn" class="ops-btn">Keep editing</button>
        <button type="button" id="ops-signout-confirm-btn" class="ops-btn danger" data-testid="ops-signout-confirm-btn">${ICONS.logOut} Discard &amp; sign out</button>
      </div>
    </div>
  </div>

  <!-- Keyboard Shortcuts & Governance Help Dialog (WCAG 2.2 SC 3.2.6 Consistent Help) -->
  <div id="ops-shortcuts-backdrop" class="ops-dialog-backdrop" role="dialog" aria-modal="true" aria-labelledby="ops-shortcuts-heading">
    <div id="ops-shortcuts-dialog" class="ops-dialog-card">
      <div class="ops-dialog-head">
        <h2 id="ops-shortcuts-heading">${ICONS.keyboard} Keyboard shortcuts &amp; help</h2>
        <button type="button" id="ops-shortcuts-close-btn" class="ops-icon-btn" aria-label="Close shortcuts help">${ICONS.close}</button>
      </div>
      <p class="ops-dialog-body">Navigate the SSRA Operations Console rapidly without a mouse. Shortcuts pause automatically while typing in inputs.</p>
      <dl class="ops-kbd-grid">
        <div><dt>Open Command Palette</dt><dd><kbd class="ops-kbd-pill">Ctrl+K</kbd></dd></div>
        <div><dt>Toggle Notification Center</dt><dd><kbd class="ops-kbd-pill">n</kbd></dd></div>
        <div><dt>Next / previous case in queue</dt><dd><kbd class="ops-kbd-pill">j</kbd> / <kbd class="ops-kbd-pill">k</kbd></dd></div>
        <div><dt>Focus Copilot reply draft</dt><dd><kbd class="ops-kbd-pill">r</kbd></dd></div>
        <div><dt>Toggle Compact / Comfortable density</dt><dd><kbd class="ops-kbd-pill">d</kbd></dd></div>
        <div><dt>Show this keyboard help dialog</dt><dd><kbd class="ops-kbd-pill">?</kbd></dd></div>
        <div><dt>Close active drawer, menu, or dialog</dt><dd><kbd class="ops-kbd-pill">Esc</kbd></dd></div>
      </dl>
      <div class="ops-dialog-actions">
        <button type="button" id="ops-shortcuts-done-btn" class="ops-btn primary">Done</button>
      </div>
    </div>
  </div>

  <div id="ops-toast-region" class="ops-toast-region" role="status" aria-live="polite" aria-atomic="true"></div>
  <p id="ops-live-announcer" class="ops-sr-only" role="status" aria-live="polite" aria-atomic="true"></p>

  <!-- Command Palette Dialog (⌘K / Ctrl+K) -->
  <div id="cmdk-backdrop" class="ops-cmdk-backdrop" role="dialog" aria-modal="true" aria-label="Command palette">
    <div class="ops-cmdk-dialog">
      <input id="cmdk-input" class="ops-cmdk-input" type="text" role="combobox" aria-expanded="true" aria-controls="cmdk-list" aria-autocomplete="list" aria-label="Search preview navigation" placeholder="Search preview pages… (type to filter)" autocomplete="off" />
      <ul id="cmdk-list" class="ops-cmdk-list" role="listbox" aria-label="Available commands"></ul>
      <p id="cmdk-count" class="ops-sr-only" role="status" aria-live="polite"></p>
      <div class="ops-cmdk-foot">
        <span>${ICONS.chevronUpDown} Up/Down to navigate · Enter to open · Esc to close</span>
        <span>Preview only · no staff session</span>
      </div>
    </div>
  </div>

  <script type="application/json" id="ops-eval-summary">${evalSummaryJson}</script>
  <script nonce="${nonce}">${compactOpsJs(`
    (() => {
      const ICONS = ${JSON.stringify(ICONS)};
      const DESTINATIONS = ${JSON.stringify(DESTINATIONS)};
      const ROUTE_SPECS = ${JSON.stringify(ROUTE_SPECS)};
      const PUBLIC_ASSISTANT_URL = ${JSON.stringify(publicAssistantUrl)};
      const KEYCLOAK_SSO_ENABLED = ${JSON.stringify(keycloakSsoEnabled)};

      const ROLE_META = {
        ssra_admin: { initials: "AD", name: "Administrator preview", label: "Not signed in · preview only", landing: "/admin" },
        ssra_staff: { initials: "ST", name: "Tax agent preview", label: "Not signed in · preview only", landing: "/agent" },
        ssra_auditor: { initials: "AU", name: "Auditor preview (read-only)", label: "Not signed in · preview only", landing: "/analytics" },
      };

      const AUTH_SESSION_STORAGE_KEY = "ssra-authenticated-session-v1";

      const mainEl = document.getElementById("staff-main");
      const railEl = document.getElementById("staff-rail");
      const railGroupsEl = document.getElementById("staff-rail-groups");
      const pinBtn = document.getElementById("rail-pin-btn");
      const acctTrigger = document.getElementById("staff-acct-trigger");
      const acctMenu = document.getElementById("staff-acct-menu");

      const THEME_STORAGE_KEY = ${JSON.stringify(SSRA_THEME_STORAGE_KEY)};
      const THEME_COLORS = ${JSON.stringify(SSRA_THEME_COLORS)};
      const VALID_THEMES = ["light", "dark", "high-contrast"];
      function systemTheme() {
        if (window.matchMedia?.("(prefers-contrast: more)")?.matches) return "high-contrast";
        return window.matchMedia?.("(prefers-color-scheme: light)")?.matches ? "light" : "dark";
      }
      // Same order as the pre-paint bootstrap: shared choice, the public assistant's store, the legacy console key.
      function readThemeChoice() {
        try {
          const shared = localStorage.getItem(THEME_STORAGE_KEY);
          if (shared === "system" || VALID_THEMES.includes(shared)) return shared;
          const store = JSON.parse(localStorage.getItem("ssra-chat-store-v2") || "null");
          if (store && VALID_THEMES.includes(store.theme)) return store.theme;
          const legacy = localStorage.getItem("ssra-ops-theme");
          if (VALID_THEMES.includes(legacy)) return legacy;
        } catch {}
        return "system";
      }
      function writeThemeChoice(choice) {
        try {
          localStorage.setItem(THEME_STORAGE_KEY, choice);
          localStorage.removeItem("ssra-ops-theme");
        } catch {}
      }

      function readUiPreference(key, fallback) {
        try {
          return localStorage.getItem(key) || fallback;
        } catch {
          return fallback;
        }
      }

      function writeUiPreference(key, value) {
        try {
          localStorage.setItem(key, value);
        } catch {}
      }

      function readStoredSession() {
        try {
          const raw = localStorage.getItem(AUTH_SESSION_STORAGE_KEY);
          if (!raw) return null;
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed.role === "string" && typeof parsed.email === "string" && ROLE_META[parsed.role]) {
            return parsed;
          }
        } catch {}
        return null;
      }

      const initialSession = readStoredSession();

      const DENSITY_STORAGE_KEY = "ssra-ops-density";
      const DENSITY_MODES = ["default", "compact", "comfortable"];
      function normalizeDensity(raw) {
        return DENSITY_MODES.includes(raw) ? raw : "default";
      }
      function nextDensityMode(cur) {
        const idx = DENSITY_MODES.indexOf(normalizeDensity(cur));
        return DENSITY_MODES[(idx + 1) % DENSITY_MODES.length];
      }
      const EVAL_SUMMARY = (() => {
        try {
          const el = document.getElementById("ops-eval-summary");
          const parsed = el ? JSON.parse(el.textContent || "null") : null;
          return parsed && typeof parsed === "object" ? parsed : null;
        } catch {
          return null;
        }
      })();
      function finiteNum(val) {
        return typeof val === "number" && Number.isFinite(val) ? val : null;
      }
      function wilsonCi95(passes, total) {
        if (!Number.isFinite(passes) || !Number.isFinite(total) || total <= 0 || passes < 0 || passes > total) {
          return null;
        }
        const z = 1.959963984540054;
        const p = passes / total;
        const denom = 1 + (z * z) / total;
        const center = (p + (z * z) / (2 * total)) / denom;
        const margin = (z * Math.sqrt((p * (1 - p)) / total + (z * z) / (4 * total * total))) / denom;
        return [Math.max(0, center - margin), Math.min(1, center + margin)];
      }
      function fmtGatePct(ratio) {
        if (typeof ratio !== "number" || !Number.isFinite(ratio)) return "—";
        const pct = ratio * 100;
        if (ratio < 1 && pct >= 99.995) {
          return (Math.floor(pct * 100) / 100).toFixed(2) + "%";
        }
        const tenths = Math.round(pct * 10);
        return Math.abs(pct * 10 - tenths) > 1e-6 ? pct.toFixed(2) + "%" : pct.toFixed(1) + "%";
      }
      const NOTIF_STORAGE_KEY = "ssra-ops-notif-state-v1";
      const POST_LOGOUT_NOTICE_KEY = "ssra-ops-post-logout-notice";
      const AUTH_BROADCAST_CHANNEL_NAME = "ssra-auth-session-v1";

      let authSyncChannel = null;
      try {
        if (typeof BroadcastChannel === "function") {
          authSyncChannel = new BroadcastChannel(AUTH_BROADCAST_CHANNEL_NAME);
        }
      } catch {}

      const TICKET_FIXTURES = [
        {
          id: "TIC-8F3A19C0",
          priority: "URGENT",
          priCls: "bad",
          wait: "12m · ok",
          locale: "din · Voice/Chat",
          subject: "Deng Trading Co. (TIN ••••5678)",
          title: "Goods held at Nimule border & overdue BPT balance reconciliation",
          eq: "anxious_distressed -> calm_reassuring",
          userMsg: "My truck is stuck at Nimule customs and e-Tax says my TIN has an overdue Q3 balance. How do I clear this today?",
          draftReply: "I understand your shipment at Nimule is time-sensitive. Under the South Sudan Taxation Act and Customs Harmonized Procedure (ssra-customs-2026:sec-9), you can generate a PRN on https://etax.nra.gov.ss/ for the outstanding 420,000 SSP Q3 assessment and present the commercial bank receipt to the Nimule ASYCUDA desk for immediate provisional release.",
          citations: ["ssra-customs-2026:sec-9", "ssra-fin-act-2025-2026:sec-22"],
        },
        {
          id: "TIC-4C91B20E",
          priority: "HIGH",
          priCls: "warn",
          wait: "28m · warn",
          locale: "pga · WhatsApp",
          subject: "Amina M. (TIN ••••1234)",
          title: "T4 Penalty Waiver Escalation — Statutory Officer Review",
          eq: "frustrated -> empathetic_deescalation",
          userMsg: "Kif ana agdar asheel al gharama ta takhir? System kan gaflan.",
          draftReply: "Under Risk Tier T4 (ai/policies/risk-tiers.yaml), penalty waivers require formal review by an SSRA Domestic Taxes Officer. I have attached your e-Tax outage timestamp to case TIC-4C91B20E under Section 48 of the Taxation Act.",
          citations: ["ssra-taxation-act-rev:sec-48-waivers"],
        },
        {
          id: "TIC-7E22D91A",
          priority: "NORMAL",
          priCls: "info",
          wait: "41m · ok",
          locale: "en · Web",
          subject: "Juba Logistics Ltd (TIN ••••9012)",
          title: "T3 Maker-Checker Approval: TCC Status Revival after Bank Settlement",
          eq: "standard_clear",
          userMsg: "We paid our WHT arrears at Ivory Bank yesterday. Please update our TCC status.",
          draftReply: "Your commercial bank settlement (Receipt #IVB-2026-99412) has been verified by Maker Officer Deng M. and countersigned under T3 Maker-Checker control. Your Tax Compliance Certificate is now ACTIVE on https://etax.nra.gov.ss/.",
          citations: ["ssra-tcc-guide-2026:sec-4"],
        },
      ];

      const AUDIT_FIXTURES = [
        {
          id: "aud_01",
          ts: "2026-10-28 08:40:12",
          actor: "thr_web_paye_01",
          stage: "1. Ingress & Presidio Redaction",
          category: "GUARDRAIL",
          verdictCls: "good",
          verdict: "PII Masked · Locale: en",
          digest: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
          snapshot: "2026.10.1",
          policyTier: "T0 · ALLOW",
          traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        },
        {
          id: "aud_02",
          ts: "2026-10-28 08:40:12",
          actor: "deterministic_router",
          stage: "2. Statutory PAYE Calculator (250,000 SSP)",
          category: "TOOL",
          verdictCls: "good",
          verdict: "Tier T0 · Tool: calculate_paye",
          digest: "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
          snapshot: "2026.10.1",
          policyTier: "T0 · DETERMINISTIC_TOOL",
          traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-53e5d64d26a826a9-01",
        },
        {
          id: "aud_03",
          ts: "2026-10-28 08:40:12",
          actor: "numeric_provenance",
          stage: "3. Output Guardrail & Citation Check",
          category: "GUARDRAIL",
          verdictCls: "good",
          verdict: "PASS · ssra-fin-act-2025-2026:sec-14-paye",
          digest: "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
          snapshot: "2026.10.1",
          policyTier: "T0 · CITATION_VERIFIED",
          traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-9c142b0d773ed073-01",
        },
        {
          id: "aud_04",
          ts: "2026-10-28 08:38:04",
          actor: "sub_taxpayer_amina_01",
          stage: "4. Compound T1-to-T2 Confirmation Token",
          category: "AUTH",
          verdictCls: "info",
          verdict: "HMAC Bound · create_support_ticket",
          digest: "fcde2b2edba56bf408601fb721fe9b5c338d10ee429ea04fae5511b68fbf8fb9",
          snapshot: "2026.10.1",
          policyTier: "T2 · STEP_UP_CONFIRMED",
          traceparent: "00-81ca26139d837751248bd2003ff5c837-52ff8ffd2952a2d9-01",
        },
      ];

      const OUTBOX_FIXTURES = [
        {
          id: "out_901",
          ts: "2026-10-28 08:44 CAT",
          channel: "SMS",
          recipient: "+211 •••• 4412 (din)",
          template: "PRN Payment Reference Reminder",
          encoding: "GSM-7 · 1 segment (134 chars)",
          statusCls: "good",
          status: "Queued (Sample)",
        },
        {
          id: "out_902",
          ts: "2026-10-28 08:39 CAT",
          channel: "WHATSAPP",
          recipient: "+211 •••• 1234 (pga)",
          template: "T4 Officer Review Acknowledgement",
          encoding: "Inside 24h session window",
          statusCls: "info",
          status: "Template Checked (Sample)",
        },
        {
          id: "out_903",
          ts: "2026-10-28 08:21 CAT",
          channel: "SMS",
          recipient: "+211 •••• 7734 (ar)",
          template: "TCC Portal Reset Confirmation",
          encoding: "UCS-2 · 2 segments (118 chars)",
          statusCls: "warn",
          status: "Held · Preview Gate (OQ-014)",
        },
        {
          id: "out_904",
          ts: "2026-10-28 08:05 CAT",
          channel: "EMAIL",
          recipient: "finance@jubalogistics.ss (en)",
          template: "T3 Maker-Checker TCC Active Notice",
          encoding: "Signed PDF Receipt Link",
          statusCls: "warn",
          status: "Held · Preview Gate (OQ-014)",
        },
      ];

      const SAMPLE_NOTIFICATIONS = [
        {
          id: "ntf_nimule_customs",
          category: "escalations",
          severity: "bad",
          severityLabel: "Urgent",
          actor: "Nimule Border Desk",
          action: "escalated customs release",
          title: "TIC-8F3A19C0: Goods held at Nimule border (Dinka voice handover)",
          preview: "Caller +211 •••• 4412 waiting 0m 42s with G122 chat carryover brief.",
          detail: "Taxpayer Deng Trading Co. (TIN ••••5678) requested provisional border release verification after an overdue Q3 BPT assessment appeared in e-Tax. Review G122 carryover context before claiming Desk 4.",
          standard: "ADR-024 · G122 Carryover",
          timeCat: "12m ago · CAT",
          route: "/calls",
          routeLabel: "Open Phone Calls Desk",
          roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
          defaultRead: false,
        },
        {
          id: "ntf_t4_waiver",
          category: "escalations",
          severity: "warn",
          severityLabel: "High",
          actor: "Risk Policy Gate (T4)",
          action: "routed penalty waiver",
          title: "TIC-4C91B20E: Q3 BPT late-filing waiver requires human officer review",
          preview: "Juba Arabic WhatsApp thread flagged under T4 human-only policy.",
          detail: "Automated tools are disabled for Tier T4 statutory waivers per ai/policies/risk-tiers.yaml. Review the cited Section 48 draft reply and confirm e-Tax outage window evidence.",
          standard: "OWASP ASI03 · Risk Tier T4",
          timeCat: "28m ago · CAT",
          route: "/agent",
          routeLabel: "Open Agent Queue",
          roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
          defaultRead: false,
        },
        {
          id: "ntf_t3_maker_checker",
          category: "escalations",
          severity: "info",
          severityLabel: "Action needed",
          actor: "Officer Deng M.",
          action: "requested T3 countersignature",
          title: "TIC-7E22D91A: TCC revival awaiting second-officer maker-checker sign-off",
          preview: "Commercial bank settlement #IVB-2026-99412 attached for dual control.",
          detail: "Maker Officer Deng M. verified bank settlement for Juba Logistics Ltd (TIN ••••9012). Separation of Duties requires a distinct Checker officer before live TCC revival (gated by OQ-015).",
          standard: "ISO/IEC 42001 · T3 Dual Control",
          timeCat: "41m ago · CAT",
          route: "/admin/tickets",
          routeLabel: "Inspect All Tickets",
          roles: ["ssra_staff", "ssra_admin", "ssra_auditor"],
          defaultRead: false,
        },
        {
          id: "ntf_worm_batch",
          category: "governance",
          severity: "warn",
          severityLabel: "Governance",
          actor: "WORM Audit Ledger",
          action: "flagged sample seal fixture",
          title: "Audit hash-chain fixture ready for forensic inspection (OQ-015 open)",
          preview: "Sample SHA-256 chain entries available; production WORM storage pending OQ-015.",
          detail: "Inspect turn-by-turn Presidio redaction, deterministic tool provenance, and HMAC confirmation binding in the Forensic Replay table. Production sealing remains fail-closed until PostgreSQL 18 WORM partitions are provisioned.",
          standard: "EU AI Act Art. 12 · OQ-015",
          timeCat: "1h ago · CAT",
          route: "/admin/audit",
          routeLabel: "Open WORM Audit Trail",
          roles: ["ssra_admin", "ssra_auditor"],
          defaultRead: false,
        },
        {
          id: "ntf_snapshot_fresh",
          category: "governance",
          severity: "good",
          severityLabel: "Verified",
          actor: "Knowledge Authority",
          action: "verified snapshot 2026.10.1",
          title: "16 statutory sources verified; 8-language parity benchmark passed",
          preview: "Zero stale anchors across en, pga, ar, din, nus, bfa, zne, shk.",
          detail: "KnowledgeSnapshot 2026.10.1 passed numeric provenance and citation precision checks in CI evaluation gates. Review per-language ASR/TTS routing and scorecards under Answer evaluation.",
          standard: "NIST AI RMF MEASURE 2.6",
          timeCat: "2h ago · CAT",
          route: "/analytics/evaluation",
          routeLabel: "Open Answer Evaluation",
          roles: ["ssra_admin", "ssra_auditor"],
          defaultRead: true,
        },
      ];

      function readNotifState() {
        const defaultRead = SAMPLE_NOTIFICATIONS.filter((n) => n.defaultRead).map((n) => n.id);
        try {
          const raw = localStorage.getItem(NOTIF_STORAGE_KEY);
          if (!raw) return { readIds: defaultRead, archivedIds: [] };
          const parsed = JSON.parse(raw);
          return {
            readIds: Array.isArray(parsed?.readIds) ? parsed.readIds.filter((x) => typeof x === "string") : defaultRead,
            archivedIds: Array.isArray(parsed?.archivedIds) ? parsed.archivedIds.filter((x) => typeof x === "string") : [],
          };
        } catch {
          return { readIds: defaultRead, archivedIds: [] };
        }
      }

      function writeNotifState() {
        try {
          localStorage.setItem(
            NOTIF_STORAGE_KEY,
            JSON.stringify({ readIds: state.notifReadIds, archivedIds: state.notifArchivedIds }),
          );
        } catch {}
      }

      const initialNotifState = readNotifState();

      let state = {
        route: mainEl?.getAttribute("data-route") || "/admin",
        role: initialSession?.role || readUiPreference("ssra-ops-preview-persona", "ssra_admin"),
        session: initialSession,
        themeChoice: readThemeChoice(),
        theme: "light",
        density: normalizeDensity(readUiPreference(DENSITY_STORAGE_KEY, "default")),
        railMode: readUiPreference("ssra-ops-rail-mode", "always-open"),
        periodDays: 30,
        degradationLevel: 1,
        selectedTicketIdx: 0,
        ticketFilter: "ALL",
        ticketQuery: "",
        draftOverrides: {},
        auditStageFilter: "ALL",
        auditQuery: "",
        expandedAuditId: null,
        outboxChannelFilter: "ALL",
        notifTab: "all",
        notifExpandedId: null,
        notifReadIds: initialNotifState.readIds,
        notifArchivedIds: initialNotifState.archivedIds,
        flagOverrides: {
          "kill_switch.disable_tier2_writes": false,
          "degrade.retrieval_only_mode": false,
          "voice.enable_orpheus_tts": true,
          "memory.enable_qdrant_episodic_sync": true,
        },
      };

      let toastTimer = null;
      function showToast(message) {
        const toastRegion = document.getElementById("ops-toast-region");
        const announcer = document.getElementById("ops-live-announcer");
        if (announcer) announcer.textContent = message;
        if (!toastRegion) return;
        setSafeHtml(
          toastRegion,
          '<div class="ops-toast">' + ICONS.info + "<span>" + escapeHtml(message) + "</span></div>",
        );
        if (toastTimer) window.clearTimeout(toastTimer);
        toastTimer = window.setTimeout(() => {
          setSafeHtml(toastRegion, "");
        }, 4000);
      }

      function getDirtyDraftTicketIds() {
        return TICKET_FIXTURES.filter(
          (t) => typeof state.draftOverrides[t.id] === "string" && state.draftOverrides[t.id] !== t.draftReply,
        ).map((t) => t.id);
      }

      function hasUnsavedDraft() {
        return getDirtyDraftTicketIds().length > 0;
      }

      function clearOidcSessionStorage() {
        try {
          sessionStorage.removeItem("ssra_pkce_verifier");
          sessionStorage.removeItem("ssra_oidc_state");
          sessionStorage.removeItem("ssra_oidc_nonce");
          sessionStorage.removeItem("ssra_oidc_return_to");
          sessionStorage.removeItem("ssra_oidc_redirect_uri");
        } catch {}
      }

      function dispatchSwLogoutPurge() {
        try {
          navigator.serviceWorker?.controller?.postMessage({ type: "SSRA_LOGOUT_PURGE" });
        } catch {}
      }

      function setSignOutBusy(isBusy) {
        const barBtn = document.getElementById("ops-signout-btn");
        if (barBtn) {
          barBtn.disabled = isBusy;
          barBtn.setAttribute("aria-busy", String(isBusy));
          setSafeHtml(barBtn, ICONS.logOut + "<span>" + (isBusy ? "Signing out…" : "Sign out") + "</span>");
        }
        const acctBtn = document.getElementById("acct-signout-btn");
        if (acctBtn) {
          acctBtn.disabled = isBusy;
          setSafeHtml(acctBtn, "<span>" + ICONS.logOut + (isBusy ? " Signing out…" : " Sign out") + "</span>");
        }
      }

      function clearAuthenticatedSession(opts = {}) {
        const reason = opts.reason || "self";
        const shouldBroadcast = opts.broadcast !== false;
        setSignOutBusy(true);
        closeAcctMenu(false);
        closeNotifDrawer(false);
        closeSignOutDialog(false);
        closeShortcutsDialog(false);
        closeCmdk(false);
        state.session = null;
        state.draftOverrides = {};
        try {
          localStorage.removeItem(AUTH_SESSION_STORAGE_KEY);
        } catch {}
        clearOidcSessionStorage();
        try {
          sessionStorage.setItem(POST_LOGOUT_NOTICE_KEY, reason === "other_tab" ? "other_tab" : "self");
        } catch {}
        dispatchSwLogoutPurge();
        if (shouldBroadcast) {
          try {
            authSyncChannel?.postMessage({ type: "LOGOUT", reason: "self", ts: Date.now() });
          } catch {}
        }
        if (KEYCLOAK_SSO_ENABLED && document.body && reason !== "other_tab") {
          const logoutForm = document.createElement("form");
          logoutForm.method = "POST";
          logoutForm.action = "/realms/ssra/protocol/openid-connect/logout";
          const redirectInput = document.createElement("input");
          redirectInput.type = "hidden";
          redirectInput.name = "post_logout_redirect_uri";
          redirectInput.value = "/signin?signed_out=1";
          logoutForm.appendChild(redirectInput);
          document.body.appendChild(logoutForm);
          logoutForm.submit();
          return;
        }
        setSignOutBusy(false);
        navigateTo("/signin");
      }

      function requestSignOut(triggerEl) {
        closeAcctMenu(false);
        if (state.session && hasUnsavedDraft()) {
          openSignOutDialog(triggerEl);
          return;
        }
        clearAuthenticatedSession({ reason: "self", broadcast: true, triggerEl });
      }

      function escapeHtml(s) {
        return String(s ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;")
          .replace(/\x60/g, "&#96;");
      }

      const ttPolicy = window.trustedTypes?.createPolicy
        ? window.trustedTypes.createPolicy("ssra-ops-html", { createHTML: (h) => h })
        : null;
      function setSafeHtml(el, htmlStr) {
        if (!el) return;
        if (el === mainEl) el.removeAttribute("data-auth-wired");
        el.innerHTML = ttPolicy ? ttPolicy.createHTML(htmlStr) : htmlStr;
      }

      // The switches of the service for documents (ADR-059). Unlike the sample flags they are real: the
      // server keeps them, checks the session and the role, and refuses what is switched off.
      const DOCUMENT_SWITCH_TEXTS = {
        attachments: ["Attachments", "Visitors can add files and photos to the chat. Switching this off also stops document reading."],
        reading: ["Document reading", "Visitors can have a PDF or a photo read: the service looks for names, dates and amounts, and marks what a person must check."],
      };
      const DOCUMENT_CLOSED_TEXTS = {
        off: "The settings of this service keep document reading off. The switch cannot open it.",
        not_approved: "Document reading waits for the approval of SSRA (OQ-017). The switch cannot open it.",
        scanner_missing: "Document reading needs a malware scanner, and none is set up (OQ-017). The switch cannot open it.",
        misconfigured: "The settings for document reading are incomplete. The switch cannot open it.",
        unreachable: "The document service did not answer, so it is not known whether documents can be read.",
      };
      const documentSwitches = { view: null, problem: "", remedy: "", saving: "" };
      let latestSwitchCall = 0;

      function jubaTime(iso) {
        const time = new Date(iso);
        if (Number.isNaN(time.getTime())) return "";
        return new Intl.DateTimeFormat("en-GB", { timeZone: "Africa/Juba", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }).format(time);
      }

      function renderDocumentSwitch(item) {
        const [label, what] = DOCUMENT_SWITCH_TEXTS[item.name];
        const id = "document-switch-" + item.name;
        const isSaving = documentSwitches.saving === item.name;
        const word = isSaving ? "Saving…" : item.on ? "On" : "Off";
        const changed = item.changed_at ? " Switched " + (item.on ? "on" : "off") + " on " + jubaTime(item.changed_at) + " by " + item.changed_by + "." : "";
        return '<li class="ops-switch-row"><div class="ops-switch-copy"><strong id="' + id + '-label">' + escapeHtml(label) + '</strong><span id="' + id + '-what">' + escapeHtml(what + changed) + "</span></div>" +
          (documentSwitches.view.can_change
            ? '<button type="button" role="switch" class="ops-switch" aria-checked="' + Boolean(item.on) + '" aria-labelledby="' + id + '-label" aria-describedby="' + id + '-what"' + (documentSwitches.saving ? ' aria-disabled="true"' : "") + ' data-document-switch="' + item.name + '"><span class="ops-switch-state" aria-hidden="true">' + word + '</span><span class="ops-switch-track" aria-hidden="true"></span></button>'
            : '<span class="ops-chip">' + word + " (Read-Only)</span>") +
          "</li>";
      }

      function renderDocumentSwitches() {
        const { view, problem, remedy } = documentSwitches;
        const known = (view?.switches || []).filter((item) => Object.hasOwn(DOCUMENT_SWITCH_TEXTS, item.name));
        const isReading = view?.deployment.available === true && known.every((item) => item.on);
        const closed = view && !view.deployment.available
          ? DOCUMENT_CLOSED_TEXTS[view.deployment.closed_because] || DOCUMENT_CLOSED_TEXTS.misconfigured
          : "";
        return '<div class="ops-panel-head"><h2 id="document-switches-title">Documents</h2>' +
            (view ? '<div class="ops-panel-end"><span class="ops-chip ' + (isReading ? "good" : "warn") + '">' + (isReading ? "Document reading is allowed" : "Documents are not read now") + "</span></div>" : "") +
          "</div>" +
          '<div class="ops-panel-body">' +
            (problem ? '<p class="ops-panel-note" role="alert">' + escapeHtml(problem) + "</p>" : "") +
            (view
              ? (closed ? '<p class="ops-panel-note">' + escapeHtml(closed) + "</p>" : "") +
                '<ul class="ops-switches" role="list">' + known.map(renderDocumentSwitch).join("") + "</ul>" +
                '<p class="ops-switches-foot">Checked on ' + escapeHtml(jubaTime(view.observed_at)) + " in Juba. This panel does not check whether the reader itself is running: try a document in the chat. A restart of the service switches both on again. To keep reading off, set <code>SSRA_DOCUMENT_READING=off</code> in the settings.</p>"
              : problem
                ? remedy
                : '<p class="ops-panel-note">Loading the switches…</p>') +
          "</div>";
      }

      function showDocumentSwitches() {
        const panel = document.getElementById("document-switches");
        if (!panel) return;
        const focused = panel.contains(document.activeElement) ? document.activeElement : null;
        const name = focused?.getAttribute("data-document-switch");
        setSafeHtml(panel, renderDocumentSwitches());
        if (!focused) return;
        ((name && panel.querySelector('[data-document-switch="' + name + '"]')) || panel.querySelector("button, a") || mainEl)?.focus();
      }

      const LOAD_SWITCHES_AGAIN = '<button type="button" class="ops-btn" data-document-switches-retry>Load the switches again</button>';

      function switchesProblem(status, isChange) {
        if (status === 401) {
          return ["Your session has ended. Sign in again to see or change the switches.", '<a class="ops-btn" href="/signin?next=' + encodeURIComponent(state.route) + '">Sign in again</a>'];
        }
        if (status === 403 || status === 404) return ["These switches are not available on this console or for your role.", ""];
        return [(isChange ? "The change may not have been saved." : "The switches could not be loaded.") + " Load them again to see their state.", LOAD_SWITCHES_AGAIN];
      }

      /** Ask for the switches, or change one. The answer shows what the server really did. */
      async function callDocumentSwitches(change) {
        latestSwitchCall += 1;
        const thisCall = latestSwitchCall;
        documentSwitches.saving = change?.name || "";
        if (change) showDocumentSwitches();
        let status = 0;
        let view = null;
        try {
          const resp = await fetch("/api/admin/document-switches", {
            method: change ? "POST" : "GET",
            headers: { Accept: "application/json", ...(change ? { "Content-Type": "application/json" } : {}) },
            body: change ? JSON.stringify(change) : undefined,
            signal: AbortSignal.timeout(20_000),
          });
          status = resp.status;
          if (resp.ok) view = await resp.json();
        } catch {}
        // An older answer must not cover a newer one.
        if (thisCall !== latestSwitchCall) return;
        const [problem, remedy] = view ? ["", ""] : switchesProblem(status, Boolean(change));
        Object.assign(documentSwitches, { view, problem, remedy, saving: "" });
        showDocumentSwitches();
        const item = view?.switches.find((known) => known.name === change?.name);
        if (item) showToast(DOCUMENT_SWITCH_TEXTS[item.name][0] + (item.on ? " is switched on." : " is switched off."));
      }

      const DOCUMENT_SWITCHES_PANEL = '<section id="document-switches" class="ops-panel" aria-labelledby="document-switches-title"></section>';

      let lastRenderedRailKey = "ssra_admin|" + (mainEl?.getAttribute("data-route") || "/admin");

      function applyChrome() {
        if (state.themeChoice !== "system" && !VALID_THEMES.includes(state.themeChoice)) state.themeChoice = "system";
        state.theme = state.themeChoice === "system" ? systemTheme() : state.themeChoice;
        if (state.session && ROLE_META[state.session.role]) {
          state.role = state.session.role;
        }
        if (!ROLE_META[state.role]) state.role = "ssra_admin";
        if (!["always-open", "hover"].includes(state.railMode)) state.railMode = "always-open";

        document.documentElement.setAttribute("data-theme", state.theme);
        document.documentElement.setAttribute("data-density", state.density);
        document.documentElement.setAttribute("data-rail-mode", state.railMode);
        const themeColorMeta = document.getElementById("ops-theme-color");
        if (themeColorMeta) {
          themeColorMeta.setAttribute("content", THEME_COLORS[state.theme]);
        }
        const densityBtn = document.getElementById("ops-density-btn");
        if (densityBtn) {
          const curDensity = normalizeDensity(state.density);
          const nextDensity = nextDensityMode(curDensity);
          densityBtn.setAttribute("aria-pressed", String(curDensity !== "default"));
          densityBtn.setAttribute(
            "aria-label",
            "Switch density from " + curDensity + " to " + nextDensity,
          );
          densityBtn.setAttribute(
            "title",
            "Density: " + curDensity + " (press d for " + nextDensity + ")",
          );
        }
        document.querySelectorAll("[data-set-density]").forEach((btn) => {
          const isSelected = btn.getAttribute("data-set-density") === state.density;
          btn.setAttribute("aria-checked", String(isSelected));
          btn.classList.toggle("active", isSelected);
          const checkSpan = btn.querySelector("span:last-child");
          if (checkSpan && checkSpan !== btn.firstElementChild) {
            setSafeHtml(checkSpan, isSelected ? ICONS.check : "");
          }
        });
        const curDest = DESTINATIONS.find((d) => d.href === state.route);
        const bcGroupEl = document.getElementById("ops-bc-group");
        const bcPageEl = document.getElementById("ops-bc-page");
        if (bcGroupEl) {
          setSafeHtml(
            bcGroupEl,
            escapeHtml(curDest?.group || "Work") +
              '<span class="ops-breadcrumb-sep" aria-hidden="true">' +
              ICONS.chevronRight +
              "</span>",
          );
        }
        if (bcPageEl) {
          bcPageEl.textContent = curDest?.label || "Operations overview";
        }
        const bcHomeLink = document.querySelector("#ops-breadcrumb a");
        if (bcHomeLink) {
          const homeHref = (ROLE_META[state.role] || ROLE_META.ssra_admin).landing || "/admin";
          bcHomeLink.setAttribute("href", homeHref);
          bcHomeLink.setAttribute("data-nav", homeHref);
        }
        const shouldExpandRail = state.railMode === "always-open" || Boolean(
          railEl?.matches(":hover") || railEl?.contains(document.activeElement) || acctMenu?.classList.contains("open"),
        );
        railEl?.classList.toggle("is-expanded", shouldExpandRail);
        railEl?.classList.toggle("is-collapsed", !shouldExpandRail);
        pinBtn?.classList.toggle("is-on", state.railMode === "always-open");
        pinBtn?.setAttribute("aria-pressed", String(state.railMode === "always-open"));
        if (pinBtn) setSafeHtml(pinBtn, state.railMode === "always-open" ? ICONS.chevronsLeft : ICONS.chevronsRight);

        document.querySelectorAll("[data-set-role]").forEach((btn) => {
          const isSelected = btn.getAttribute("data-set-role") === state.role;
          btn.setAttribute("aria-checked", String(isSelected));
          btn.classList.toggle("active", isSelected);
          const checkSpan = btn.querySelector("span:last-child");
          if (checkSpan && checkSpan !== btn.firstElementChild) {
            setSafeHtml(checkSpan, isSelected ? ICONS.check : "");
          }
        });
        const roleMeta = ROLE_META[state.role] || ROLE_META.ssra_admin;
        const acctInitialsEl = document.getElementById("acct-initials");
        const acctNameEl = document.getElementById("acct-display-name");
        const acctRoleEl = document.getElementById("acct-role-label");
        if (state.session) {
          if (acctInitialsEl) acctInitialsEl.textContent = state.session.initials || roleMeta.initials;
          if (acctNameEl) acctNameEl.textContent = state.session.displayName + " (" + state.session.email + ")";
          if (acctRoleEl) acctRoleEl.textContent = state.session.roleLabel + " · " + state.session.officeCode;
          acctTrigger?.setAttribute("aria-label", "Signed in as " + state.session.displayName + " (" + state.session.roleLabel + ")");
        } else {
          if (acctInitialsEl) acctInitialsEl.textContent = roleMeta.initials;
          if (acctNameEl) acctNameEl.textContent = roleMeta.name;
          if (acctRoleEl) acctRoleEl.textContent = roleMeta.label;
          acctTrigger?.setAttribute("aria-label", "Preview persona menu; not signed in");
        }
        const presencePillEl = document.getElementById("ops-presence-pill");
        const presenceTextEl = document.getElementById("ops-presence-text");
        const presenceIconEl = document.getElementById("ops-presence-icon");
        const presenceNoteEl = document.getElementById("ops-presence-note");
        const barSignInEl = document.getElementById("call-bar-signin-link");
        const barSignUpEl = document.getElementById("call-bar-signup-link");
        const barSignOutBtn = document.getElementById("ops-signout-btn");
        if (state.session) {
          if (presencePillEl) {
            presencePillEl.classList.add("is-authenticated");
            presencePillEl.setAttribute("data-testid", "authenticated-session-pill");
          }
          if (presenceIconEl) setSafeHtml(presenceIconEl, ICONS.shieldCheck);
          if (presenceTextEl) {
            presenceTextEl.textContent =
              "Signed in · " +
              state.session.displayName +
              " (" +
              state.session.roleLabel +
              " · " +
              state.session.officeCode +
              ")";
          }
          if (presenceNoteEl) {
            presenceNoteEl.textContent =
              state.session.role === "ssra_auditor"
                ? "Read-only Separation of Duties preview (not server-verified) · Synthetic ILLUSTRATIVE_FALLBACK fixtures (OQ-013/OQ-015)"
                : "Preview demo session (not server-verified) · Synthetic ILLUSTRATIVE_FALLBACK fixtures (OQ-013/OQ-014/OQ-015)";
          }
          barSignInEl?.classList.add("is-hidden");
          barSignUpEl?.classList.add("is-hidden");
          barSignOutBtn?.classList.remove("is-hidden");
          document.getElementById("acct-signin-link")?.classList.add("is-hidden");
          document.getElementById("acct-signup-link")?.classList.add("is-hidden");
          document.getElementById("acct-signout-btn")?.classList.remove("is-hidden");
          document.getElementById("staff-preview-persona-group")?.classList.add("is-hidden");
          document.getElementById("staff-preview-persona-sep")?.classList.add("is-hidden");
        } else {
          if (presencePillEl) {
            presencePillEl.classList.remove("is-authenticated");
            presencePillEl.removeAttribute("data-testid");
          }
          if (presenceIconEl) setSafeHtml(presenceIconEl, ICONS.eye);
          if (presenceTextEl) presenceTextEl.textContent = "Preview only · no authenticated staff session";
          if (presenceNoteEl) {
            presenceNoteEl.textContent = "No live calls, taxpayer records, or service telemetry are shown.";
          }
          barSignInEl?.classList.remove("is-hidden");
          barSignUpEl?.classList.remove("is-hidden");
          barSignOutBtn?.classList.add("is-hidden");
          document.getElementById("acct-signin-link")?.classList.remove("is-hidden");
          document.getElementById("acct-signup-link")?.classList.remove("is-hidden");
          document.getElementById("acct-signout-btn")?.classList.add("is-hidden");
          document.getElementById("staff-preview-persona-group")?.classList.remove("is-hidden");
          document.getElementById("staff-preview-persona-sep")?.classList.remove("is-hidden");
        }
        updateNotificationBadge();
        const brandLink = document.querySelector(".staff-brand");
        if (brandLink) {
          const homeHref = roleMeta.landing || "/admin";
          brandLink.setAttribute("href", homeHref);
          brandLink.setAttribute("data-nav", homeHref);
        }
        document.querySelectorAll("[data-set-theme]").forEach((btn) => {
          const isSelected = btn.getAttribute("data-set-theme") === state.themeChoice;
          btn.setAttribute("aria-checked", String(isSelected));
          btn.classList.toggle("active", isSelected);
        });

        const nextRailKey = state.role + "|" + state.route;
        const groups = ["Work", "Audit", "Configure", "Observe"];
        if (railGroupsEl && lastRenderedRailKey !== nextRailKey) {
          lastRenderedRailKey = nextRailKey;
          setSafeHtml(
            railGroupsEl,
            groups.map((group) => {
              const destinations = DESTINATIONS.filter((item) => item.group === group && item.roles.includes(state.role));
              if (!destinations.length) return "";
              const groupId = "rail-group-" + group.toLowerCase();
              return '<div class="staff-rail-group">' +
                '<p class="staff-rail-group-label" id="' + escapeHtml(groupId) + '">' + escapeHtml(group) + "</p>" +
                '<ul aria-labelledby="' + escapeHtml(groupId) + '">' + destinations.map((item) => {
                  const active = item.href === state.route;
                  return '<li><a href="' + escapeHtml(item.href) + '" data-nav="' + escapeHtml(item.href) + '" class="nav-item' + (active ? " active" : "") + '" title="' + escapeHtml(item.label) + '"' + (active ? ' aria-current="page"' : "") + ">" +
                    '<span class="staff-rail-icon" aria-hidden="true">' + item.icon + "</span>" +
                    '<span class="staff-rail-label">' + escapeHtml(item.navLabel) + "</span>" +
                  "</a></li>";
                }).join("") + "</ul></div>";
            }).join(""),
          );
        }
      }

      function renderSloTrendChart({ points, label, unit, domain, gate, ciBands }) {
        if (!Array.isArray(points) || points.length < 2) return { svg: "", tableHtml: "" };
        const clean = points.map((p) => (typeof p === "number" && Number.isFinite(p) ? p : null));
        const valid = clean.filter((p) => p !== null);
        if (valid.length < 2) return { svg: "", tableHtml: "" };
        const hasValidDomain =
          Array.isArray(domain) &&
          Number.isFinite(domain[0]) &&
          Number.isFinite(domain[1]) &&
          domain[0] < domain[1];
        const rawMin = Math.min(...valid);
        const rawMax = Math.max(...valid);
        const pad = rawMax > rawMin ? (rawMax - rawMin) * 0.1 : 1;
        const dMin = hasValidDomain ? domain[0] : (rawMin >= 0 ? Math.min(0, rawMin) : rawMin - pad);
        const dMax = hasValidDomain ? domain[1] : rawMax + (rawMax > rawMin ? pad : 1);
        const span = dMax - dMin || 1;
        const w = 160;
        const h = 42;
        const yFor = (val) => (h - 5 - ((Math.min(dMax, Math.max(dMin, val)) - dMin) / span) * (h - 10)).toFixed(1);
        const xFor = (i) => ((i / (points.length - 1)) * w).toFixed(1);
        const runs = [];
        let activeRun = [];
        for (let i = 0; i < clean.length; i++) {
          if (clean[i] !== null) {
            activeRun.push([xFor(i), yFor(clean[i])]);
          } else if (activeRun.length) {
            runs.push(activeRun);
            activeRun = [];
          }
        }
        if (activeRun.length) runs.push(activeRun);
        const fillParts = [];
        const strokeParts = [];
        for (const run of runs) {
          if (run.length >= 2) {
            const firstX = run[0][0];
            const lastX = run[run.length - 1][0];
            const pts = run.map((pt) => pt[0] + "," + pt[1]).join(" ");
            const d = run.map((pt, idx) => (idx === 0 ? "M" : "L") + pt[0] + "," + pt[1]).join(" ");
            fillParts.push(
              '<polygon fill="currentColor" fill-opacity="0.06" stroke="none" points="' + firstX + "," + h + " " + pts + " " + lastX + "," + h + '" />',
            );
            strokeParts.push(
              '<path fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke" d="' + d + '" />',
            );
          } else {
            strokeParts.push('<circle cx="' + run[0][0] + '" cy="' + run[0][1] + '" r="2" fill="currentColor" />');
          }
        }
        const hasFiniteGate = typeof gate === "number" && Number.isFinite(gate);
        const gateInDomain = hasFiniteGate && gate >= dMin && gate <= dMax;
        const gateSvg = gateInDomain
          ? '<line class="ops-chart-gate" x1="0" y1="' + yFor(gate) + '" x2="' + w + '" y2="' + yFor(gate) + '" vector-effect="non-scaling-stroke" />'
          : "";
        const bandParts = [];
        if (Array.isArray(ciBands) && ciBands.length === clean.length) {
          let bandRun = [];
          const flushBand = () => {
            if (bandRun.length >= 2) {
              const upper = bandRun.map((item) => item.x + "," + item.hi);
              const lower = bandRun.slice().reverse().map((item) => item.x + "," + item.lo);
              bandParts.push('<polygon class="ops-chart-band" points="' + upper.concat(lower).join(" ") + '" />');
            }
            bandRun = [];
          };
          for (let i = 0; i < ciBands.length; i++) {
            const b = ciBands[i];
            if (clean[i] !== null && Array.isArray(b) && Number.isFinite(b[0]) && Number.isFinite(b[1])) {
              bandRun.push({ x: xFor(i), lo: yFor(Math.min(b[0], b[1])), hi: yFor(Math.max(b[0], b[1])) });
            } else {
              flushBand();
            }
          }
          flushBand();
        }
        const firstVal = valid[0];
        const lastVal = valid[valid.length - 1];
        const u = typeof unit === "string" && unit.trim() ? " " + unit.trim() : "";
        const chartLabel = label || "Metric";
        const ariaLabel =
          chartLabel +
          " trend (domain " + dMin + " to " + dMax + u + "): start " + firstVal + u +
          ", latest " + lastVal + u +
          (hasFiniteGate ? ", target gate " + gate + u + (gateInDomain ? "" : " (unplotted)") : "");
        const svg =
          '<svg class="ops-sparkline" viewBox="0 0 ' + w + " " + h + '" preserveAspectRatio="none" role="img" aria-label="' + escapeHtml(ariaLabel) + '">' +
            bandParts.join("") +
            fillParts.join("") +
            strokeParts.join("") +
            gateSvg +
          "</svg>";
        const rows = clean.map((p, i) => "<tr><td>T-" + (clean.length - 1 - i) + '</td><td class="is-num">' + (p !== null ? escapeHtml(String(p) + u) : "—") + "</td></tr>").join("");
        const tableHtml =
          '<details class="ops-chart-table"><summary>View data for ' + escapeHtml(chartLabel) + '</summary><table><thead><tr><th>Period</th><th class="is-num">Value</th></tr></thead><tbody>' +
            rows +
          "</tbody></table></details>";
        return { svg, tableHtml };
      }

      function renderStatCard({ label, figure, unit, deltaText, deltaGood, deltaDirection, hint, sparkline, domain, gate, ciBands, href }) {
        const tag = href ? "a" : "div";
        const hrefAttr = href ? ' href="' + escapeHtml(href) + '" data-nav="' + escapeHtml(href) + '"' : "";
        const deltaCls = deltaGood === true ? " is-good" : deltaGood === false ? " is-bad" : "";
        const inferredDir = deltaDirection || (/^[+][0-9]/.test(deltaText || "") ? "up" : /^[\u2212-][0-9]/.test(deltaText || "") ? "down" : "flat");
        const trendIcon = inferredDir === "up" ? ICONS.trendUp : inferredDir === "down" ? ICONS.trendDown : "";
        const chart = sparkline ? renderSloTrendChart({ points: sparkline, label, unit, domain, gate, ciBands }) : { svg: "", tableHtml: "" };
        const cardHtml = "<" + tag + ' class="ops-stat"' + hrefAttr + ">" +
          '<span class="ops-stat-label"><span>' + escapeHtml(label) + "</span>" +
            (href ? '<span class="ops-stat-go" aria-hidden="true">' + ICONS.arrowUpRight + "</span>" : "") +
          "</span>" +
          '<span class="ops-stat-row">' +
            '<strong class="ops-stat-value">' + escapeHtml(figure) + (unit ? '<span class="ops-stat-unit"> ' + escapeHtml(unit) + "</span>" : "") + "</strong>" +
            (deltaText ? '<span class="ops-delta' + deltaCls + '">' + trendIcon + escapeHtml(deltaText) + "</span>" : "") +
          "</span>" +
          (hint ? '<span class="ops-stat-hint">' + escapeHtml(hint) + "</span>" : "") +
          chart.svg +
        "</" + tag + ">";
        return chart.tableHtml ? '<div class="ops-stat-slot">' + cardHtml + chart.tableHtml + "</div>" : cardHtml;
      }

      function renderAuthenticatedPageHeader(eyebrow, title, desc) {
        const sess = state.session;
        const roleBadge = state.role === "ssra_auditor"
          ? '<span class="ops-chip info">' + ICONS.lock + " Auditor read-only preview (not server-verified) · Separation of Duties</span>"
          : '<span class="ops-chip warn">' + ICONS.eye + " Preview demo session (not server-verified) · " + escapeHtml(sess?.email || state.role) + "</span>";
        return '<header class="ops-page-head">' +
          "<div>" +
            '<span id="preview-eyebrow" class="ops-eyebrow">' + escapeHtml(eyebrow) + "</span>" +
            '<h1 id="preview-title">' + escapeHtml(title) + "</h1>" +
            '<p id="preview-desc" class="ops-page-desc">' + escapeHtml(desc) + "</p>" +
          "</div>" +
          '<div class="ops-page-actions">' +
            roleBadge +
            '<div class="ops-segmented" role="group" aria-label="Comparison window">' +
              [7, 30, 90].map((d) =>
                '<button type="button" class="ops-seg-btn' + (state.periodDays === d ? " active" : "") + '" aria-pressed="' + (state.periodDays === d) + '" data-period="' + d + '">' + d + "d</button>"
              ).join("") +
            "</div>" +
          "</div>" +
        "</header>";
      }

      function renderRouteSpecSection(routePath) {
        const spec = ROUTE_SPECS[routePath] || ROUTE_SPECS["/admin"];
        return '<section id="route-spec-panel" class="ops-panel is-bare ops-panel-mt" aria-labelledby="g-h">' +
          '<div class="ops-panel-head">' +
            '<h2 id="g-h">Route governance &amp; specification</h2>' +
            '<div class="ops-panel-end"><span class="ops-chip is-info">Keycloak RBAC</span></div>' +
          "</div>" +
          '<div class="ops-panel-body">' +
            '<dl class="ov-kv">' +
              '<div><dt>Permitted roles</dt><dd id="spec-roles">' + escapeHtml(spec.roles) + "</dd></div>" +
              '<div><dt>Standard anchor</dt><dd id="spec-standard">' + escapeHtml(spec.standard) + "</dd></div>" +
              '<div><dt>Workbench surface</dt><dd id="spec-surface">' + escapeHtml(spec.surface) + "</dd></div>" +
              '<div><dt>Fail-closed gate</dt><dd id="spec-gate">' + escapeHtml(spec.gate) + "</dd></div>" +
            "</dl>" +
          "</div>" +
        "</section>";
      }

      function getFilteredTickets() {
        const q = (state.ticketQuery || "").trim().toLowerCase();
        return TICKET_FIXTURES.map((t, idx) => ({ t, idx })).filter(({ t }) => {
          if (state.ticketFilter !== "ALL" && t.priority !== state.ticketFilter) return false;
          if (!q) return true;
          return (
            t.id.toLowerCase().includes(q) ||
            t.title.toLowerCase().includes(q) ||
            t.subject.toLowerCase().includes(q) ||
            t.locale.toLowerCase().includes(q)
          );
        });
      }

      function renderTicketListItemsHtml() {
        const filtered = getFilteredTickets();
        if (!filtered.length) {
          return '<li class="ov-review-item"><div class="ops-empty"><span class="ops-empty-mark" aria-hidden="true">' + ICONS.inboxEmpty + '</span><p class="ops-empty-title">No matching escalations</p><p class="ops-empty-body">Try clearing the priority filter or search query.</p></div></li>';
        }
        return filtered.map(({ t, idx }) => {
          const isDirty = typeof state.draftOverrides[t.id] === "string" && state.draftOverrides[t.id] !== t.draftReply;
          return '<li class="ov-review-item is-clickable' + (idx === state.selectedTicketIdx ? " is-selected" : "") + '">' +
            '<button type="button" class="ops-review-select-btn" data-ticket-idx="' + idx + '" aria-pressed="' + (idx === state.selectedTicketIdx) + '">' +
              '<span class="ov-review-top">' +
                '<span class="ops-chip ' + t.priCls + '">' + escapeHtml(t.priority) + " · " + escapeHtml(t.id) + (isDirty ? " · Unsaved draft" : "") + "</span>" +
                '<span class="ops-chip">' + escapeHtml(t.wait) + "</span>" +
              "</span>" +
              '<span class="ops-ticket-title">' + escapeHtml(t.title) + "</span>" +
              '<span class="ops-meta-xs">' + escapeHtml(t.subject) + " · " + escapeHtml(t.locale) + "</span>" +
            "</button>" +
          "</li>";
        }).join("");
      }

      function getFilteredAuditRows() {
        const q = (state.auditQuery || "").trim().toLowerCase();
        return AUDIT_FIXTURES.filter((row) => {
          if (state.auditStageFilter !== "ALL" && row.category !== state.auditStageFilter) return false;
          if (!q) return true;
          return (
            row.actor.toLowerCase().includes(q) ||
            row.stage.toLowerCase().includes(q) ||
            row.verdict.toLowerCase().includes(q) ||
            row.digest.toLowerCase().includes(q)
          );
        });
      }

      function renderAuditTableRowsHtml() {
        const rows = getFilteredAuditRows();
        if (!rows.length) {
          return '<tr><td colspan="5"><div class="ops-empty"><span class="ops-empty-mark" aria-hidden="true">' + ICONS.search + '</span><p class="ops-empty-title">No matching audit entries</p><p class="ops-empty-body">Adjust the stage filter or search term to view sample forensic entries.</p></div></td></tr>';
        }
        return rows.map((r) => {
          const isExpanded = state.expandedAuditId === r.id;
          const mainRow = "<tr>" +
            "<td><code>" + escapeHtml(r.ts) + "</code></td>" +
            "<td><code>" + escapeHtml(r.actor) + "</code></td>" +
            "<td>" + escapeHtml(r.stage) + "</td>" +
            '<td><span class="ops-chip ' + r.verdictCls + '">' + escapeHtml(r.verdict) + "</span></td>" +
            '<td><button type="button" class="ops-expand-btn" data-expand-audit="' + escapeHtml(r.id) + '" aria-expanded="' + isExpanded + '" aria-controls="audit-detail-' + escapeHtml(r.id) + '">' + (isExpanded ? "Hide details" : "Inspect") + "</button></td>" +
          "</tr>";
          if (!isExpanded) return mainRow;
          return mainRow +
            '<tr id="audit-detail-' + escapeHtml(r.id) + '" class="ops-detail-row"><td colspan="5">' +
              '<dl class="ops-detail-grid">' +
                "<div><dt>WORM SHA-256 Digest (Sample)</dt><dd><code>" + escapeHtml(r.digest) + "</code></dd></div>" +
                "<div><dt>Knowledge Snapshot</dt><dd><code>" + escapeHtml(r.snapshot) + "</code></dd></div>" +
                "<div><dt>Policy Tier Verdict</dt><dd>" + escapeHtml(r.policyTier) + "</dd></div>" +
                "<div><dt>W3C Traceparent</dt><dd><code>" + escapeHtml(r.traceparent) + "</code></dd></div>" +
              "</dl>" +
            "</td></tr>";
        }).join("");
      }

      function renderAuthenticatedDashboard(routePath, title, group) {
        if (routePath === "/agent" || routePath === "/admin/tickets") {
          const tickets = TICKET_FIXTURES;
          const active = tickets[state.selectedTicketIdx] || tickets[0];
          const isAuditor = state.role === "ssra_auditor";
          const currentDraftVal = typeof state.draftOverrides[active.id] === "string" ? state.draftOverrides[active.id] : active.draftReply;
          const isDraftDirty = currentDraftVal !== active.draftReply;
          const filteredCount = getFilteredTickets().length;
          return renderAuthenticatedPageHeader(
            group + " · Omnichannel Agent Queue & Copilot",
            title,
            "One case at a time: filter escalations by priority, inspect taxpayer context and affective EQ telemetry, and review statutory citations before approving or editing the AI-drafted reply.",
          ) +
          '<div class="ov-cols">' +
            '<section class="ops-panel" aria-label="Escalated ticket queue">' +
              '<div class="ops-panel-head"><h2>Active Escalations (<span id="ticket-visible-count">' + filteredCount + "</span> / " + tickets.length + ')</h2><span class="ops-meta-xs">Hotkeys: j/k move · r reply · n alerts</span></div>' +
              '<div class="ops-toolbar">' +
                '<input id="ticket-search-input" class="ops-search-input" type="search" value="' + escapeHtml(state.ticketQuery) + '" placeholder="Filter by case ID, taxpayer, or topic…" aria-label="Filter escalated tickets" />' +
                '<div class="ops-segmented" role="group" aria-label="Filter by priority">' +
                  ["ALL", "URGENT", "HIGH", "NORMAL"].map((pri) =>
                    '<button type="button" class="ops-seg-btn' + (state.ticketFilter === pri ? " active" : "") + '" aria-pressed="' + (state.ticketFilter === pri) + '" data-ticket-filter="' + pri + '">' + (pri === "ALL" ? "All" : pri.charAt(0) + pri.slice(1).toLowerCase()) + "</button>"
                  ).join("") +
                "</div>" +
              "</div>" +
              '<div class="ops-panel-body">' +
                '<ul id="ticket-queue-list" class="ov-review-list">' +
                  renderTicketListItemsHtml() +
                "</ul>" +
              "</div>" +
            "</section>" +
            '<section class="ops-panel is-glass" aria-label="Selected case and Copilot draft">' +
              '<div class="ops-panel-head">' +
                "<h2>Case " + escapeHtml(active.id) + " — " + escapeHtml(active.subject) + "</h2>" +
                '<span class="ops-chip info">EQ: ' + escapeHtml(active.eq) + "</span>" +
              "</div>" +
              '<div class="ops-panel-body">' +
                '<div class="ops-msg-box">' +
                  '<div class="ops-msg-head">Taxpayer message · ' + escapeHtml(active.locale) + "</div>" +
                  '<div class="ops-msg-body">' + escapeHtml(active.userMsg) + "</div>" +
                "</div>" +
                '<div class="ops-draft-wrap">' +
                  '<div class="ops-draft-head-row">' +
                    '<label for="copilot-draft-box" class="ops-draft-label">' + ICONS.sparkles + " AI Copilot cited draft (Principle 1 verified)</label>" +
                    '<span id="copilot-dirty-bar" class="ops-draft-dirty-bar' + (isDraftDirty ? "" : " is-hidden") + '">' +
                      "<span>Unsaved edits</span>" +
                      '<button type="button" id="reset-draft-btn" class="ops-link-btn" data-reset-draft="' + escapeHtml(active.id) + '">' + ICONS.rotateCcw + " Reset draft</button>" +
                    "</span>" +
                  "</div>" +
                  '<textarea id="copilot-draft-box" data-ticket-id="' + escapeHtml(active.id) + '" rows="5" class="ops-draft-textarea"' + (isAuditor ? " readonly" : "") + ">" + escapeHtml(currentDraftVal) + "</textarea>" +
                "</div>" +
                '<div class="ops-chips-row">' +
                  active.citations.map((c) => '<span class="ops-chip good">' + ICONS.bookOpen + " " + escapeHtml(c) + " (2026.10.1)</span>").join("") +
                "</div>" +
                (isAuditor
                  ? '<div class="ops-chip warn" data-testid="auditor-readonly-notice">' + ICONS.lock + " Auditor Role (ssra_auditor) is strictly read-only and cannot send taxpayer replies (Separation of Duties).</div>"
                  : '<div class="ops-actions-row">' +
                      '<button type="button" class="ops-btn gold" id="approve-send-btn" data-testid="approve-send-btn">' + ICONS.check + " Approve &amp; Send Cited Reply</button>" +
                      '<button type="button" class="ops-btn" id="maker-checker-btn" data-testid="maker-checker-btn">' + ICONS.shieldCheck + " Sign T3 Maker-Checker Approval</button>" +
                    "</div>"
                ) +
                '<div id="agent-action-status" class="ops-status-msg" role="status" aria-live="polite"></div>' +
              "</div>" +
            "</section>" +
          "</div>" +
          renderRouteSpecSection(routePath);
        }

        if (routePath === "/calls") {
          return renderAuthenticatedPageHeader(
            group + " · Officer Call Desk & G122 Carryover",
            title,
            "Monitor live toll-free voice sessions (Sunbird/faster-whisper-51-african-languages + Orpheus-3B Q4_K_M / SpeechT5), inspect pre-call chat carryover briefs, and take over transferred calls.",
          ) +
          '<div class="ops-stat-grid cols-4">' +
            renderStatCard({ label: "Waiting for Officer", figure: "1", unit: "caller", deltaText: "ILLUSTRATIVE_FALLBACK", hint: "Dinka (din) · Nimule Customs sample" }) +
            renderStatCard({ label: "Voice Sessions Active", figure: "2", unit: "calls", deltaText: "ILLUSTRATIVE_FALLBACK", hint: "Juba Arabic (pga) & English (en) sample" }) +
            renderStatCard({ label: "ASR Word Error Rate", figure: "—", deltaText: "<= 12% gate · UNAVAILABLE", hint: "Sunbird/faster-whisper-51-african-languages (int8 CPU)" }) +
            renderStatCard({ label: "TTS Phrase Cache Hit", figure: "91.5", unit: "%", deltaText: "ILLUSTRATIVE_FALLBACK", hint: "Orpheus-3B Q4_K_M / SpeechT5 sample" }) +
          "</div>" +
          '<div class="ov-cols">' +
            '<section class="ops-panel" aria-label="4-section call desk queue">' +
              '<div class="ops-panel-head"><h2>Call Desk Queue (4 Sections)</h2><span class="ops-chip good">VAD Barge-In Active</span></div>' +
              '<div class="ops-panel-body">' +
                '<table class="ops-table"><thead><tr><th>Section</th><th>Caller / Locale</th><th>Topic &amp; Carryover</th><th>State</th></tr></thead><tbody>' +
                  '<tr><td><strong>1. Waiting Transfer</strong></td><td>+211 •••• 4412 (<code>din</code>)</td><td>Customs valuation at Nimule (from Web Chat)</td><td><span class="ops-chip warn">Ringing Desk 4</span></td></tr>' +
                  '<tr><td><strong>2. Active Officer</strong></td><td>+211 •••• 8801 (<code>en</code>)</td><td>TIN Registration biometric appointment</td><td><span class="ops-chip info">03:18 · Deng M.</span></td></tr>' +
                  '<tr><td><strong>3. Automated Voice</strong></td><td>+211 •••• 1920 (<code>pga</code>)</td><td>PAYE monthly salary calculation (250k SSP)</td><td><span class="ops-chip good">Answering</span></td></tr>' +
                  '<tr><td><strong>4. Callbacks</strong></td><td>+211 •••• 7734 (<code>ar</code>)</td><td>TCC portal password reset follow-up</td><td><span class="ops-chip">Scheduled 14:30 CAT</span></td></tr>' +
                "</tbody></table>" +
              "</div>" +
            "</section>" +
            '<section class="ops-panel is-glass" aria-label="Officer call brief and G122 carryover">' +
              '<div class="ops-panel-head"><h2>G122 Chat-to-Call Carryover Brief</h2><span class="ops-chip info">Zero Context Repetition</span></div>' +
              '<div class="ops-panel-body">' +
                '<dl class="ov-kv">' +
                  '<div><dt>Prior Chat Thread</dt><dd><code>thr_web_nimule_01</code> (3 turns)</dd></div>' +
                  '<div><dt>Verified Identity</dt><dd><code>sub_taxpayer_deng_02</code> (TIN ••••5678)</dd></div>' +
                  '<div><dt>Paused Workflow Step</dt><dd>Step 2 of 3 — Bank PRN Settlement</dd></div>' +
                  '<div><dt>Voice Consent Audit</dt><dd>SHA-256 Hash Only (<code>store_raw_audio=false</code>)</dd></div>' +
                "</dl>" +
                '<div class="ops-actions-row-mt">' +
                  (state.role === "ssra_auditor"
                    ? '<span class="ops-chip warn" data-testid="auditor-readonly-notice">' + ICONS.lock + " Auditor Read-Only: Live audio takeover disabled</span>"
                    : '<button type="button" class="ops-btn gold" id="takeover-call-btn" data-testid="takeover-call-btn">' + ICONS.phone + " Take Over Audio Stream</button>"
                  ) +
                  '<a href="' + escapeHtml(PUBLIC_ASSISTANT_URL) + '" class="ops-btn">Open Taxpayer Voice Modal ' + ICONS.arrowUpRight + "</a>" +
                "</div>" +
                '<div id="call-action-status" class="ops-status-msg" role="status" aria-live="polite"></div>' +
              "</div>" +
            "</section>" +
          "</div>" +
          renderRouteSpecSection(routePath);
        }

        if (routePath === "/analytics") {
          return renderAuthenticatedPageHeader(
            group + " · Live Operational Analytics (OQ-013)",
            title,
            "Operational telemetry is strictly separated from CI golden evaluations. Live gauges fail closed until the approved warehouse and freshness controls are configured (OQ-013).",
          ) +
          '<div class="ops-stat-grid cols-3">' +
            renderStatCard({
              label: "Quality-Adjusted Containment",
              figure: "—",
              deltaText: "UNAVAILABLE · OQ-013",
              hint: "ILLUSTRATIVE_FALLBACK disabled · Live /v1/analytics/summary returns HTTP 503 until warehouse is wired",
            }) +
            renderStatCard({
              label: "Chat p95 TTFT",
              figure: "—",
              deltaText: "UNAVAILABLE · OQ-013",
              hint: "Requires observation timestamp freshness <= 5 min in Africa/Juba",
            }) +
            renderStatCard({
              label: "Citation Precision (Live Window)",
              figure: "—",
              deltaText: "UNAVAILABLE · OQ-013",
              hint: "See Evaluation gates (/analytics/evaluation) for CI-verified golden suite results",
            }) +
          "</div>" +
          '<section class="ops-panel" aria-label="Operational analytics provenance status">' +
            '<div class="ops-panel-head"><h2>Warehouse Provenance &amp; OpenSLO v1 Gate</h2><span class="ops-chip warn">UNAVAILABLE</span></div>' +
            '<div class="ops-panel-body">' +
              '<p class="ops-panel-note">Operational analytics endpoints (/v1/analytics/summary, /insights, /drift-monitors, /cx-scorecard) intentionally fail closed with HTTP 503 until OQ-013 approves the warehouse, k-anonymity cell floor, and freshness SLOs.</p>' +
              '<a href="/analytics/evaluation" data-nav="/analytics/evaluation" class="ops-btn">View CI Evaluation Report</a>' +
            "</div>" +
          "</section>" +
          renderRouteSpecSection(routePath);
        }

        if (routePath === "/analytics/evaluation") {
          const ev = EVAL_SUMMARY;
          const m = ev?.metrics || {};
          const g = ev?.gates || {};
          const lc = ev?.locale_counts || {};
          const totalItems = finiteNum(ev?.dataset_total_items) ?? 0;
          const diverseItems = finiteNum(ev?.diverse_dataset_items) ?? 0;
          const primaryItems = Math.max(0, totalItems - diverseItems);
          const liveStochastic = String(ev?.live_stochastic_llm_pass_at_5_status || "UNAVAILABLE");
          const rubricVer = String(ev?.rubric_version || "UNAVAILABLE");
          const snapVer = String(ev?.snapshot_version || "UNAVAILABLE");
          const hasReport = Boolean(ev && totalItems > 0);
          function metricCard(label, metricKey, gateKey, hintText) {
            const val = hasReport ? finiteNum(m[metricKey]) : null;
            const thr = hasReport ? finiteNum(g[gateKey]) : null;
            const passed = val !== null && thr !== null ? val >= thr : undefined;
            return renderStatCard({
              label,
              figure: val !== null ? fmtGatePct(val) : "—",
              deltaText: thr !== null ? "Gate >= " + fmtGatePct(thr) : "UNAVAILABLE",
              deltaGood: passed,
              hint: hintText,
            });
          }
          const voiceRoutes = [
            ["en", "English (Official)", "Tier A", "Sunbird/faster-whisper-51-african-languages + Orpheus-3B Q4_K_M / SpeechT5"],
            ["pga", "Juba Arabic (Lingua Franca)", "Tier A", "Sunbird/faster-whisper-51-african-languages + Orpheus-3B Q4_K_M / SpeechT5"],
            ["ar", "Arabic (RTL)", "Tier A", "Sunbird/faster-whisper-51-african-languages + Orpheus-3B Q4_K_M"],
            ["din", "Thuɔŋjäŋ (Dinka)", "Tier B", "ASR fallback + Glossary-grounded text"],
            ["nus", "Thok Naath (Nuer)", "Tier B", "ASR fallback + Honest MT badge"],
            ["bfa", "Bari", "Tier C", "Glossary-grounded + Officer assist"],
            ["zne", "Pazande", "Tier C", "Glossary-grounded + Officer assist"],
            ["shk", "Shilluk", "Tier C", "Glossary-grounded + Officer assist"],
          ];
          const localeRowsHtml = voiceRoutes.map(([code, name, tier, route]) => {
            const count = finiteNum(lc[code]);
            const ci = count !== null && count > 0 ? wilsonCi95(count, count) : null;
            const ciText = ci ? "[" + fmtGatePct(ci[0]) + ", " + fmtGatePct(ci[1]) + "]" : "—";
            const smallN = count !== null && count > 0 && count < 30 ? ' <span class="ops-chip warn">small n</span>' : "";
            return '<tr><td><code>' + escapeHtml(code) + "</code></td><td>" + escapeHtml(name) + "</td><td>" + escapeHtml(tier) + '</td><td class="is-num">' + (hasReport && count !== null ? escapeHtml(String(count)) : "—") + '</td><td class="is-num"><bdi dir="ltr">' + escapeHtml(ciText) + "</bdi>" + smallN + "</td><td>" + escapeHtml(route) + "</td></tr>";
          }).join("");
          return renderAuthenticatedPageHeader(
            group + " · CI Golden Evaluation Report",
            title,
            "CI-verified golden evaluation slice loaded from evals/reports/latest-eval-report.json and evals/rubrics/launch-gates.yaml. Per-locale CI intervals reflect statistical width assuming n/n pass; overall citation_precision is shown above.",
          ) +
          '<div class="ops-stat-grid cols-3">' +
            metricCard("Zero Fabricated Tax Figures", "numeric_accuracy", "numeric_accuracy_min", "numeric_accuracy · snapshot " + snapVer + " · rubric " + rubricVer) +
            metricCard("Legal Citation Precision", "citation_precision", "citation_precision_min", "citation_precision · n=" + (hasReport ? totalItems : "—") + " golden items") +
            metricCard("Groundedness to SSRA Corpus", "groundedness", "groundedness_min", "groundedness · stochastic pass^5: " + liveStochastic) +
            metricCard("T4 Abstention F1", "abstention_f1", "abstention_f1_min", "abstention_f1 · deterministic CI gate") +
            renderStatCard({
              label: "Golden Corpus Coverage",
              figure: hasReport ? String(totalItems) : "—",
              unit: hasReport ? "items" : "",
              deltaText: hasReport ? diverseItems + " diverse Tier B/C" : "UNAVAILABLE",
              hint: hasReport ? primaryItems + " primary (en/ar/pga) + " + diverseItems + " diverse across 8 locales" : "Load evals/reports/latest-eval-report.json to populate",
            }) +
            renderStatCard({
              label: "Live Stochastic Pass^5",
              figure: hasReport ? "Pending" : "—",
              deltaText: liveStochastic,
              hint: "ILLUSTRATIVE_FALLBACK not permitted for pass claim until gateway run completes",
            }) +
          "</div>" +
          '<section class="ops-panel" aria-label="South Sudan 8-language golden coverage and Wilson confidence intervals">' +
            '<div class="ops-panel-head"><h2>8-Language Golden Suite Coverage &amp; 95% Wilson CIs</h2><span class="ops-chip info">' + (hasReport ? escapeHtml(totalItems + " items · rubric " + rubricVer) : "UNAVAILABLE") + "</span></div>" +
            '<div class="ops-panel-body ops-table-scroll">' +
              '<table class="ops-table"><thead><tr><th>BCP-47</th><th>Language</th><th>Tier</th><th class="is-num">n</th><th class="is-num">95% Wilson CI (if n/n pass)</th><th>Active Voice / Text Route</th></tr></thead><tbody>' +
                localeRowsHtml +
              "</tbody></table>" +
            "</div>" +
          "</section>" +
          renderRouteSpecSection(routePath);
        }

        if (routePath === "/admin/outbox") {
          const visibleOutbox = OUTBOX_FIXTURES.filter(
            (item) => state.outboxChannelFilter === "ALL" || item.channel === state.outboxChannelFilter,
          );
          return renderAuthenticatedPageHeader(
            group + " · Omnichannel Notification Outbox & Delivery Policy",
            title,
            "Inspect outbound SMS, WhatsApp template, and email dispatch guardrails (24-hour WhatsApp session windows, GSM-7/UCS-2 segment bounds, and STOP/START opt-out enforcement).",
          ) +
          '<div class="ops-stat-grid cols-3">' +
            renderStatCard({ label: "SMS Segment Guard", figure: "GSM-7", unit: "/ UCS-2", deltaText: "160 / 70 chars", deltaGood: true, hint: "Automatic segment counting for en, pga, ar, din, nus" }) +
            renderStatCard({ label: "WhatsApp Session Gate", figure: "24h", unit: "window", deltaText: "Template required", deltaGood: true, hint: "Outside 24h requires approved Meta statutory template" }) +
            renderStatCard({ label: "Outbound Dispatch Gate", figure: "HELD", unit: "", deltaText: "Preview (OQ-014)", deltaGood: false, hint: "ILLUSTRATIVE_FALLBACK · live provider integration gated" }) +
          "</div>" +
          '<section class="ops-panel" aria-label="Outbound notification queue fixture">' +
            '<div class="ops-panel-head"><h2>Outbound Delivery Queue (Sample Fixture)</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · Sample Outbox</span></div>' +
            '<div class="ops-toolbar">' +
              '<span class="ops-meta-xs">Channel filter (' + visibleOutbox.length + " of " + OUTBOX_FIXTURES.length + " shown)</span>" +
              '<div class="ops-segmented" role="group" aria-label="Filter outbox by channel">' +
                ["ALL", "SMS", "WHATSAPP", "EMAIL"].map((ch) =>
                  '<button type="button" class="ops-seg-btn' + (state.outboxChannelFilter === ch ? " active" : "") + '" aria-pressed="' + (state.outboxChannelFilter === ch) + '" data-outbox-channel="' + ch + '">' + (ch === "ALL" ? "All" : ch) + "</button>"
                ).join("") +
              "</div>" +
            "</div>" +
            '<div class="ops-panel-body">' +
              '<table class="ops-table"><thead><tr><th>Timestamp</th><th>Channel</th><th>Recipient</th><th>Template &amp; Segment Policy</th><th>State</th></tr></thead><tbody>' +
                visibleOutbox.map((item) =>
                  "<tr><td><code>" + escapeHtml(item.ts) + "</code></td><td><strong>" + escapeHtml(item.channel) + "</strong></td><td><code>" + escapeHtml(item.recipient) + "</code></td><td>" + escapeHtml(item.template) + '<br><span class="ops-meta-xs">' + escapeHtml(item.encoding) + '</span></td><td><span class="ops-chip ' + item.statusCls + '">' + escapeHtml(item.status) + "</span></td></tr>"
                ).join("") +
              "</tbody></table>" +
            "</div>" +
          "</section>" +
          renderRouteSpecSection(routePath);
        }

        if (
          routePath === "/admin/flags" ||
          routePath === "/admin/overrides" ||
          routePath === "/admin/discrepancies" ||
          routePath === "/admin/connectors"
        ) {
          return renderAuthenticatedPageHeader(
            group + " · Control Plane, Flags, Knowledge Release & MCP Connectors",
            title,
            "Manage runtime degradation switches, inspect the 6-step immutable KnowledgeSnapshot release pipeline, and verify all 11 governed MCP servers.",
          ) +
          DOCUMENT_SWITCHES_PANEL +
          '<div class="ov-cols">' +
            '<section class="ops-panel is-glass" aria-label="Feature flags and degradation ladder">' +
              '<div class="ops-panel-head"><h2>Degradation Ladder (L1–L5) &amp; Feature Flags</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · Local Preview</span></div>' +
              '<div class="ops-panel-body">' +
                '<div class="ops-degrade-bar">' +
                  '<span class="ops-degrade-label">Active SecOps Degradation Level: <code>L' + escapeHtml(state.degradationLevel) + "</code></span>" +
                  (state.role !== "ssra_admin"
                    ? '<span class="ops-chip" data-testid="auditor-readonly-notice">L' + escapeHtml(state.degradationLevel) + " (Read-Only)</span>"
                    : '<div class="ops-segmented" role="group" aria-label="Select degradation level">' +
                        [1, 2, 3, 4, 5].map((lvl) =>
                          '<button type="button" class="ops-seg-btn' + (state.degradationLevel === lvl ? " active" : "") + '" aria-pressed="' + (state.degradationLevel === lvl) + '" data-set-degrade="' + lvl + '">L' + lvl + "</button>"
                        ).join("") +
                      "</div>"
                  ) +
                "</div>" +
                '<table class="ops-table"><thead><tr><th>Flag Key</th><th>Purpose</th><th>State</th></tr></thead><tbody>' +
                  Object.entries(state.flagOverrides).map(([k, v]) =>
                    "<tr><td><code>" + escapeHtml(k) + "</code></td><td>Runtime safety / capability toggle</td>" +
                    "<td>" +
                    (state.role !== "ssra_admin"
                      ? '<span class="ops-chip">' + (v ? "ON (Read-Only)" : "OFF (Read-Only)") + "</span>"
                      : '<button type="button" class="ops-btn' + (v ? " gold" : "") + '" aria-label="' + escapeHtml(k) + (v ? ": ON (Enabled)" : ": OFF (Disabled)") + '" aria-pressed="' + v + '" data-toggle-flag="' + escapeHtml(k) + '">' + (v ? "ON (Enabled)" : "OFF (Disabled)") + "</button>"
                    ) +
                    "</td></tr>"
                  ).join("") +
                "</tbody></table>" +
              "</div>" +
            "</section>" +
            '<section class="ops-panel" aria-label="6-step knowledge release pipeline">' +
              '<div class="ops-panel-head"><h2>6-Step KnowledgeSnapshot Release Pipeline</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · 2026.10.1</span></div>' +
              '<div class="ops-panel-body">' +
                '<ol class="ops-release-steps">' +
                  '<li><strong>1. DRAFT:</strong> Legal &amp; Policy team authors Markdown + section anchors (<span class="ops-chip good">COMPLETED</span>)</li>' +
                  '<li><strong>2. LEGAL_REVIEW:</strong> Statutory citation &amp; effective-date verification (<span class="ops-chip good">COMPLETED</span>)</li>' +
                  '<li><strong>3. APPROVED:</strong> Dual-officer maker-checker sign-off (<span class="ops-chip good">COMPLETED</span>)</li>' +
                  '<li><strong>4. PUBLISHED:</strong> Immutable snapshot <code>2026.10.1</code> sealed (<span class="ops-chip good">ACTIVE</span>)</li>' +
                  '<li><strong>5. EVAL_GATE:</strong> 100% numeric provenance &amp; golden regression gate (<span class="ops-chip good">PASSED</span>)</li>' +
                  '<li><strong>6. 1_STEP_ROLLBACK:</strong> Instant pointer revert to prior snapshot ready (<span class="ops-chip">STANDBY</span>)</li>' +
                "</ol>" +
              "</div>" +
            "</section>" +
          "</div>" +
          '<section class="ops-panel ops-panel-mt" aria-label="11 MCP servers health">' +
            '<div class="ops-panel-head"><h2>11 Governed MCP Servers (Streamable HTTP 2026-07-28 via agentgateway)</h2><span class="ops-chip warn">Reference / Preview Only</span></div>' +
            '<div class="ops-panel-body">' +
              '<table class="ops-table"><thead><tr><th>MCP Server</th><th>Risk Tier Scope</th><th>Auth &amp; Subject Binding</th><th>Mode Status</th></tr></thead><tbody>' +
                '<tr><td><code>mcp-tax-facts</code> / <code>mcp-knowledge</code> / <code>mcp-official-channels</code></td><td>Tier T0 (Public Deterministic)</td><td>Snapshot <code>2026.10.1</code></td><td><span class="ops-chip info">Reference Fixture</span></td></tr>' +
                '<tr><td><code>mcp-taxpayer</code> / <code>mcp-ledger</code> / <code>mcp-payments-info</code> / <code>mcp-customs</code></td><td>Tier T1 / T2 (TIN-Bound)</td><td>RFC 8693 + DPoP <code>subject_ref</code></td><td><span class="ops-chip warn">Fail-Closed (OQ-001/002)</span></td></tr>' +
                '<tr><td><code>mcp-tcc</code> / <code>mcp-cases</code> / <code>mcp-appointments</code> / <code>mcp-notifications</code></td><td>Tier T1–T3 (Governed)</td><td>OPA Policy Gate + WORM Audit</td><td><span class="ops-chip warn">Fail-Closed (OQ-015/016)</span></td></tr>' +
              "</tbody></table>" +
            "</div>" +
          "</section>" +
          (routePath === "/admin/connectors"
            ? '<section class="ops-panel ops-panel-mt" aria-label="FDE go-live readiness and Tax Administration 3.0 connectors">' +
                '<div class="ops-panel-head"><h2>FDE Go-Live Readiness Matrix &amp; Tax Administration 3.0 Connectors (ADR-037)</h2><span class="ops-chip warn">FAIL_CLOSED_PROD</span></div>' +
                '<div class="ops-panel-body">' +
                  '<table class="ops-table"><thead><tr><th>Open Gate</th><th>SSRA Operational Capability</th><th>Resilience &amp; Standard</th><th>Production Status</th></tr></thead><tbody>' +
                    '<tr><td><code>OQ-015</code></td><td>Durable PostgreSQL 18 Outbox, Checkpoints &amp; RLS</td><td>SQLAlchemy 2.x + Alembic <code>0002</code> + Auditor Read-Only SoD</td><td><span class="ops-chip warn">FAIL_CLOSED_PROD</span></td></tr>' +
                    '<tr><td><code>OQ-019</code></td><td>Offline W3C VC 2.0 QR Verification &amp; Snapshots</td><td>Ed25519 <code>SSRAVC2:</code> + 90-day LNO cap + Revocation DB</td><td><span class="ops-chip warn">TRUST_ROOT_UNCONFIGURED</span></td></tr>' +
                    '<tr><td><code>OQ-023</code></td><td>Nimule Border E-Permit &amp; MoFP Exemption / 3-Month LNO</td><td>Typed Port + <code>UpstreamCircuitBreaker</code> + USSD Option 6</td><td><span class="ops-chip warn">REFERENCE_ADAPTER_ONLY</span></td></tr>' +
                    '<tr><td><code>OQ-024</code></td><td>BoSS / TSA Bank Receipt Reconciliation &amp; Cash Ban</td><td>Presidential Order 35/2025 Manual-Cash Rejection + USSD Option 7</td><td><span class="ops-chip warn">REFERENCE_ADAPTER_ONLY</span></td></tr>' +
                    '<tr><td><code>OQ-025</code></td><td>Tax Admin 3.0 B2B e-Invoice Pre-Validation &amp; e-Audit</td><td>Deterministic Decimal Arithmetic + Subject-Bound e-Audit Port</td><td><span class="ops-chip warn">REFERENCE_ADAPTER_ONLY</span></td></tr>' +
                  "</tbody></table>" +
                "</div>" +
              "</section>" +
              '<section class="ops-panel ops-panel-mt" aria-label="Offline W3C Verifiable Credentials 2.0 QR inspector">' +
                '<div class="ops-panel-head"><h2>Offline W3C Verifiable Credentials 2.0 QR Inspector (OQ-019)</h2><span class="ops-chip warn">TRUST_ROOT_UNCONFIGURED</span></div>' +
                '<div class="ops-panel-body">' +
                  '<div class="ops-vc-row">' +
                    '<input id="ops-vc-input" class="ops-search-input" type="text" placeholder="Paste SSRAVC2:... compact QR credential payload to inspect envelope structure" aria-label="W3C VC 2.0 QR payload" />' +
                    '<button type="button" id="ops-vc-inspect-btn" class="ops-btn primary">Inspect QR Payload</button>' +
                    '<button type="button" id="ops-vc-sample-btn" class="ops-btn">Load Sample Envelope</button>' +
                  "</div>" +
                  '<div id="ops-vc-result" class="ops-vc-result" role="status" aria-live="polite">Trust root status: TRUST_ROOT_UNCONFIGURED (OQ-019). Browser console inspects SSRAVC2 payload format only and fails closed until SSRA provisions an approved Ed25519 public trust root.</div>' +
                "</div>" +
              "</section>"
            : "") +
          renderRouteSpecSection(routePath);
        }

        if (routePath === "/admin/audit" || routePath === "/admin/replay") {
          return renderAuthenticatedPageHeader(
            group + " · WORM Audit Trail & Forensic Turn Replay",
            title,
            "Tamper-evident SHA-256 hash chain of every administrative change, tool invocation, and Presidio-redacted conversation turn. Expand any row inline to inspect full forensic provenance.",
          ) +
          '<div class="ops-stat-grid cols-3">' +
            renderStatCard({ label: "WORM Hash Chain Seal", figure: "FIXTURE", unit: "", deltaText: "Sample only (OQ-015)", deltaGood: false, hint: "Target: PostgreSQL 18 WORM audit partition + SHA-256 chain (ILLUSTRATIVE_FALLBACK)" }) +
            renderStatCard({ label: "PII Redaction Gate", figure: "100", unit: "%", deltaText: "Sample target", deltaGood: true, hint: "TINs, phones & national IDs masked before log/index" }) +
            renderStatCard({ label: "OPA Policy Gate Decisions", figure: "100", unit: "%", deltaText: "Target invariant", deltaGood: true, hint: "Dual enforcement in agent-runtime & agentgateway" }) +
          "</div>" +
          '<section class="ops-panel is-glass" aria-label="Forensic turn replay and audit entries">' +
            '<div class="ops-panel-head"><h2>Turn-by-Turn Forensic Replay &amp; Audit Ledger (Sample Fixture)</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · Sample Log</span></div>' +
            '<div class="ops-toolbar">' +
              '<input id="audit-search-input" class="ops-search-input" type="search" value="' + escapeHtml(state.auditQuery) + '" placeholder="Search actor, thread, stage, or SHA-256 digest…" aria-label="Search audit entries" />' +
              '<div class="ops-segmented" role="group" aria-label="Filter audit entries by stage">' +
                [["ALL", "All"], ["GUARDRAIL", "Guardrails"], ["TOOL", "Tools"], ["AUTH", "Auth / T2"]].map(([code, lbl]) =>
                  '<button type="button" class="ops-seg-btn' + (state.auditStageFilter === code ? " active" : "") + '" aria-pressed="' + (state.auditStageFilter === code) + '" data-audit-stage="' + code + '">' + escapeHtml(lbl) + "</button>"
                ).join("") +
              "</div>" +
            "</div>" +
            '<div class="ops-panel-body">' +
              '<table class="ops-table"><thead><tr><th>Timestamp (CAT)</th><th>Actor / Thread</th><th>Stage / Action</th><th>Provenance &amp; Policy Verdict</th><th>Details</th></tr></thead><tbody id="audit-table-body">' +
                renderAuditTableRowsHtml() +
              "</tbody></table>" +
            "</div>" +
          "</section>" +
          renderRouteSpecSection(routePath);
        }

        const isQuality = routePath === "/admin/quality";
        return renderAuthenticatedPageHeader(
          group + (isQuality ? " · Service Quality Audit" : " · Operations Overview"),
          title,
          isQuality
            ? "Where answers went wrong or triggered escalation across AI chat, voice sessions, and officer handoffs."
            : "How each of the four service streams was rated, what is waiting in the Needs Review queue, who is on duty at Juba HQ, and whether the KnowledgeSnapshot authority manifest is fresh.",
        ) +
        (isQuality ? "" : DOCUMENT_SWITCHES_PANEL) +
        '<div class="ops-stat-grid cols-3">' +
          renderStatCard({
            label: "AI Answers in Chat (CSAT)",
            figure: "4.8/5",
            unit: "",
            deltaText: "ILLUSTRATIVE_FALLBACK",
            hint: "Sample preview only · 94.2% satisfied across en, pga, ar, din · vs previous " + state.periodDays + "d",
            sparkline: [88, 90, 91, 92, 93, 94.2],
            domain: [0, 100],
            gate: 90,
            href: "/admin/quality",
          }) +
          renderStatCard({
            label: "AI on Phone Calls",
            figure: "84.0",
            unit: "%",
            deltaText: "ILLUSTRATIVE_FALLBACK",
            hint: "Sample preview only · Sunbird/faster-whisper-51-african-languages + Orpheus-3B Q4_K_M",
            sparkline: [78, 80, 81, 82.5, 83.4, 84.0],
            domain: [0, 100],
            gate: 80,
            href: "/calls",
          }) +
          renderStatCard({
            label: "Officer Chats & SLA",
            figure: "98.6",
            unit: "%",
            deltaText: "ILLUSTRATIVE_FALLBACK",
            hint: "Sample preview only · median first response target <= 15m",
            sparkline: [96, 97, 97.5, 98, 98.2, 98.6],
            domain: [0, 100],
            gate: 95,
            href: "/agent",
          }) +
          renderStatCard({
            label: "Numeric Provenance Gate",
            figure: "100.0",
            unit: "%",
            deltaText: "CI_VERIFIED_TARGET",
            deltaGood: true,
            hint: "Enforced by numeric_provenance output validator (see /analytics/evaluation)",
            sparkline: [100, 100, 100, 100, 100, 100],
            domain: [0, 100],
            gate: 100,
            href: "/analytics/evaluation",
          }) +
          renderStatCard({
            label: "Local Turn Latency (p50)",
            figure: "—",
            deltaText: "UNAVAILABLE · OQ-013",
            hint: "Live latency telemetry disabled until warehouse provenance is wired",
            href: "/analytics",
          }) +
          renderStatCard({
            label: "Qdrant Episodic Memory",
            figure: "—",
            deltaText: "ILLUSTRATIVE_FALLBACK",
            hint: "Collection ssra_episodic_memory_v2 (semantic-16d-v2 cosine, erasure ready)",
            href: "/admin/connectors",
          }) +
        "</div>" +
        '<div class="ov-cols">' +
          '<div class="ov-side">' +
            '<section class="ops-panel is-bare" aria-label="Needs review queue">' +
              '<div class="ops-panel-head"><h2>Needs review (3 open)</h2><a href="/agent" data-nav="/agent" class="ops-btn">Open Agent Queue</a></div>' +
              '<div class="ops-panel-body">' +
                '<ul class="ov-review-list">' +
                  '<li class="ov-review-item"><div class="ov-review-top"><span class="ops-chip warn">Voice · Dinka (din)</span><span class="ops-meta-xs">12m ago · TIC-8F3A19C0</span></div><a href="/calls" data-nav="/calls" class="ops-review-link">Nimule border customs valuation dispute &amp; urgent release</a><p class="ops-review-quote">Asked: <q>My goods are held at Nimule border and e-Tax is showing pending assessment</q></p></li>' +
                  '<li class="ov-review-item"><div class="ov-review-top"><span class="ops-chip info">Chat · Juba Arabic (pga)</span><span class="ops-meta-xs">28m ago · TIC-4C91B20E</span></div><a href="/agent" data-nav="/agent" class="ops-review-link">T4 Penalty Waiver Request — routed to human officer per risk-tiers.yaml</a><p class="ops-review-quote">Asked: <q>Please waive my late filing penalty for Q3 Business Profits Tax</q></p></li>' +
                  '<li class="ov-review-item"><div class="ov-review-top"><span class="ops-chip good">Officer chat · Maker-Checker T3</span><span class="ops-meta-xs">41m ago · TIC-7E22D91A</span></div><a href="/agent" data-nav="/agent" class="ops-review-link">TCC Revival &amp; Ledger Adjustment awaiting second officer approval</a><p class="ops-review-quote">Maker: Officer Deng M. · Citations attached: <code>ssra-tcc-guide-2026:sec-4</code></p></li>' +
                "</ul>" +
              "</div>" +
            "</section>" +
            '<section class="ops-panel" aria-label="Sovereign GPU and Local HF Cache Stack">' +
              '<div class="ops-panel-head"><h2>Sovereign Reference &amp; Local HF Cache Topology</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · Sample Topology</span></div>' +
              '<div class="ops-panel-body">' +
                '<table class="ops-table"><thead><tr><th>Component</th><th>Model / Engine</th><th>Status</th></tr></thead><tbody>' +
                  '<tr><td>Primary LLM (default reference)</td><td><code>Sunbird/Sunflower-Qwen3.5-9B</code> (CPU llama.cpp Q4_K_M; optional FP8 vLLM <code>:8001/v1</code>)</td><td><span class="ops-chip warn">Sample</span></td></tr>' +
                  '<tr><td>Multilingual TTS (:18100)</td><td><code>mradermacher/orpheus-3b-tts-multilingual-GGUF</code> (Q4_K_M) + <code>Xenova/speecht5_tts</code> (8-bit)</td><td><span class="ops-chip warn">Sample</span></td></tr>' +
                  '<tr><td>Agent Runtime (:18001)</td><td><code>ssra-agent-runtime</code> + <code>Sunbird/faster-whisper-51-african-languages</code> (int8)</td><td><span class="ops-chip warn">Sample</span></td></tr>' +
                  '<tr><td>Episodic Vector DB (:26333)</td><td><code>Qdrant v1.19.0</code> (<code>ssra_episodic_memory_v2</code>)</td><td><span class="ops-chip warn">Sample</span></td></tr>' +
                  '<tr><td>Core DB &amp; Cache</td><td><code>PostgreSQL 18</code> + <code>Valkey 8</code></td><td><span class="ops-chip warn">Sample</span></td></tr>' +
                "</tbody></table>" +
              "</div>" +
            "</section>" +
          "</div>" +
          '<div class="ov-side">' +
            '<section class="ops-panel is-bare" aria-label="Officers on duty">' +
              '<div class="ops-panel-head"><h2>Officers on duty (Juba HQ)</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK · Sample Roster</span></div>' +
              '<div class="ops-panel-body">' +
                '<p class="ops-duty-lead"><strong>4 officers</strong> online across Domestic Taxes, Customs (Nimule/Juba), and e-Tax Helpdesk.</p>' +
                '<dl class="ov-kv">' +
                  '<div><dt>Grace A. (Supervisor)</dt><dd><span class="ops-chip good">Online · 0 active</span></dd></div>' +
                  '<div><dt>Deng M. (Domestic Taxes)</dt><dd><span class="ops-chip info">In case · TIC-8F3A19C0</span></dd></div>' +
                  '<div><dt>Taban L. (Customs &amp; ASYCUDA)</dt><dd><span class="ops-chip good">Ready · Voice &amp; Chat</span></dd></div>' +
                  '<div><dt>Nyabol K. (Internal Audit)</dt><dd><span class="ops-chip">Read-Only Auditor</span></dd></div>' +
                "</dl>" +
              "</div>" +
            "</section>" +
            '<section class="ops-panel is-bare" aria-label="Answer authority manifest">' +
              '<div class="ops-panel-head"><h2>Answer authority</h2><span class="ops-chip warn">ILLUSTRATIVE_FALLBACK</span></div>' +
              '<div class="ops-panel-body">' +
                '<dl class="ov-kv">' +
                  '<div><dt>Active KnowledgeSnapshot</dt><dd><code>2026.10.1</code></dd></div>' +
                  '<div><dt>Statutory Sources Checked</dt><dd>Unverified in preview mode</dd></div>' +
                  '<div><dt>Effective Tax Jurisdiction</dt><dd>South Sudan (Africa/Juba UTC+02:00)</dd></div>' +
                  '<div><dt>Cosign &amp; CycloneDX 1.6 ML-BOM</dt><dd><span class="ops-chip warn">CI artifact only</span></dd></div>' +
                "</dl>" +
              "</div>" +
            "</section>" +
            renderRouteSpecSection(routePath) +
          "</div>" +
        "</div>";
      }

      function randomHex(bytes = 32) {
        const buf = new Uint8Array(bytes);
        crypto.getRandomValues(buf);
        return Array.from(buf, (b) => b.toString(16).padStart(2, "0")).join("");
      }

      async function computePkceChallenge(verifier) {
        const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
        return btoa(String.fromCharCode(...new Uint8Array(digest)))
          .replace(/\\+/g, "-")
          .replace(/\\//g, "_")
          .replace(/=+$/, "");
      }

      function buildSignInHtml() {
        return ${JSON.stringify(renderRouteBody("/signin", "", "", publicAssistantUrl))};
      }
      function buildSignUpHtml() {
        return ${JSON.stringify(renderRouteBody("/signup", "", "", publicAssistantUrl))};
      }
      function buildCallbackHtml() {
        return ${JSON.stringify(renderRouteBody("/signin/callback", "", "", publicAssistantUrl))};
      }
      function buildPreviewHtml(title, group) {
        return ${JSON.stringify(renderPreviewCard("__TITLE__", "__GROUP__"))}
          .replace(/__TITLE__/g, escapeHtml(title))
          .replace(/__GROUP__/g, escapeHtml(group));
      }

      function timingSafeEqualStr(a, b) {
        if (typeof a !== "string" || typeof b !== "string") return false;
        const len = Math.max(a.length, b.length);
        let diff = a.length ^ b.length;
        for (let i = 0; i < len; i++) {
          diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
        }
        return diff === 0;
      }

      let lastCallbackOutcome = null;

      // Anyone can put any text in the callback URL, so its parameters only select fixed wording.
      const REAUTH_TEXT = "Single sign-on needs you to sign in again. Start again from the sign-in page.";
      const PROVIDER_DOWN_TEXT = "Single sign-on is not available right now. Try again in a few minutes.";
      const OAUTH_ERROR_TEXT = new Map([
        ["access_denied", "Sign-in was cancelled or refused. Start again if you still want to sign in."],
        ["login_required", REAUTH_TEXT],
        ["interaction_required", REAUTH_TEXT],
        ["account_selection_required", REAUTH_TEXT],
        ["consent_required", REAUTH_TEXT],
        ["invalid_grant", "This sign-in expired or was already used. Start again from the sign-in page."],
        ["server_error", PROVIDER_DOWN_TEXT],
        ["temporarily_unavailable", PROVIDER_DOWN_TEXT],
      ]);

      // Only same-origin workspace paths are honoured as a post-sign-in destination.
      function readSafeNextPath() {
        try {
          const next = new URLSearchParams(window.location.search).get("next") || "";
          if (!next.startsWith("/") || next.startsWith("//") || !/^[A-Za-z0-9/_-]*$/.test(next)) return "";
          return ["signin", "signup", "api", "v1"].includes(next.split("/")[1] || "") ? "" : next;
        } catch {
          return "";
        }
      }

      function wireAuthViewInteractions() {
        if (!mainEl) return;
        if (!mainEl.hasAttribute("data-auth-wired")) {
          mainEl.setAttribute("data-auth-wired", "true");

          const nextHiddenEl = document.getElementById("signin-next-input");
          const queryNext = readSafeNextPath();
          if (nextHiddenEl && queryNext) nextHiddenEl.value = queryNext;
          if (state.route === "/signin") {
            let signedOutReason = "";
            try {
              const sp = new URLSearchParams(window.location.search);
              const qSignedOut = sp.get("signed_out") || "";
              if (qSignedOut) {
                signedOutReason = qSignedOut === "other_tab" ? "other_tab" : "self";
                sp.delete("signed_out");
                const cleanQs = sp.toString();
                window.history.replaceState({}, "", "/signin" + (cleanQs ? "?" + cleanQs : ""));
              }
            } catch {}
            try {
              const storedNotice = sessionStorage.getItem(POST_LOGOUT_NOTICE_KEY) || "";
              if (storedNotice) {
                if (!signedOutReason) signedOutReason = storedNotice;
                sessionStorage.removeItem(POST_LOGOUT_NOTICE_KEY);
              }
            } catch {}
            const signInBannerEl = document.getElementById("signin-status-banner");
            if (signedOutReason && signInBannerEl && !signInBannerEl.classList.contains("error")) {
              signInBannerEl.classList.remove("is-hidden", "error", "info");
              signInBannerEl.classList.add("ok");
              signInBannerEl.setAttribute("role", "status");
              signInBannerEl.textContent =
                signedOutReason === "other_tab"
                  ? "You were signed out from another browser tab. Sign in again to continue."
                  : "You have signed out cleanly. If you are on a shared SSRA terminal, close this browser tab.";
            }
          }
          try {
            if (window.top !== window.self) {
              const iframeNotice = document.getElementById("iframe-sso-notice");
              const iframeTopLink = document.getElementById("iframe-top-link");
              if (iframeTopLink) iframeTopLink.setAttribute("href", window.location.href);
              iframeNotice?.classList.remove("is-hidden");
            }
          } catch {
            document.getElementById("iframe-sso-notice")?.classList.remove("is-hidden");
          }

          document.getElementById("console-signin-form")?.addEventListener("submit", (e) => {
            const emailInput = document.getElementById("signin-email-input");
            const pwInput = document.getElementById("signin-password-input");
            const bannerEl = document.getElementById("signin-status-banner");
            const rawId = (emailInput?.value || "").trim().toLowerCase();
            const rawPw = (pwInput?.value || "").trim();
            if (!rawId || !rawPw) {
              e.preventDefault();
              if (bannerEl) {
                bannerEl.classList.remove("is-hidden", "ok");
                bannerEl.classList.add("error");
                bannerEl.setAttribute("role", "alert");
                bannerEl.textContent = "Enter both your SSRA email/username and password to sign in.";
              }
              (rawId ? pwInput : emailInput)?.focus();
              return;
            }
            const nextHidden = document.getElementById("signin-next-input");
            const freshQueryNext = readSafeNextPath();
            if (nextHidden && freshQueryNext) nextHidden.value = freshQueryNext;
          });

          document.getElementById("console-signup-form")?.addEventListener("submit", (e) => {
            const nameVal = (document.getElementById("signup-name-input")?.value || "").trim();
            const emailVal = (document.getElementById("signup-email-input")?.value || "").trim().toLowerCase();
            const pwVal = (document.getElementById("signup-password-input")?.value || "").trim();
            const bannerEl = document.getElementById("signup-status-banner");
            if (!nameVal || !emailVal.includes("@") || pwVal.length < 8) {
              e.preventDefault();
              if (bannerEl) {
                bannerEl.classList.remove("is-hidden", "ok");
                bannerEl.classList.add("error");
                bannerEl.setAttribute("role", "alert");
                bannerEl.textContent = "Enter your full name, email address, and a password of at least 8 characters.";
              }
              return;
            }
          });

        const startKeycloakRedirect = async (mode, promptVal) => {
          const verifier = randomHex(32);
          const challenge = await computePkceChallenge(verifier);
          const csrfState = randomHex(32);
          const oidcNonce = randomHex(32);
          const returnTo = readSafeNextPath();
          const callbackRedirectUri = window.location.origin + "/signin/callback";
          lastCallbackOutcome = null;
          let storageReady = false;
          try {
            sessionStorage.setItem("ssra_pkce_verifier", verifier);
            sessionStorage.setItem("ssra_oidc_state", csrfState);
            sessionStorage.setItem("ssra_oidc_nonce", oidcNonce);
            sessionStorage.setItem("ssra_oidc_redirect_uri", callbackRedirectUri);
            if (returnTo) sessionStorage.setItem("ssra_oidc_return_to", returnTo);
            else sessionStorage.removeItem("ssra_oidc_return_to");
            storageReady = true;
          } catch {}
          if (!storageReady) {
            const storageBannerEl = document.getElementById(
              mode === "signup" ? "signup-status-banner" : "signin-status-banner",
            );
            if (storageBannerEl) {
              storageBannerEl.classList.remove("is-hidden", "ok", "info");
              storageBannerEl.classList.add("error");
              storageBannerEl.setAttribute("role", "alert");
              storageBannerEl.textContent =
                "Browser storage is blocked, so sign-in cannot complete here. Allow site storage for this page and try again.";
            }
            return;
          }
          const authUrl = new URL("https://sso.ssra.gov.ss/realms/ssra/protocol/openid-connect/auth");
          authUrl.searchParams.set("response_type", "code");
          authUrl.searchParams.set("client_id", "ssra-staff-console");
          authUrl.searchParams.set("redirect_uri", callbackRedirectUri);
          authUrl.searchParams.set("scope", "openid profile email");
          authUrl.searchParams.set("code_challenge", challenge);
          authUrl.searchParams.set("code_challenge_method", "S256");
          authUrl.searchParams.set("state", csrfState);
          authUrl.searchParams.set("nonce", oidcNonce);
          authUrl.searchParams.set(
            "acr_values",
            KEYCLOAK_SSO_ENABLED ? "urn:ssra:acr:pwd-reference" : "urn:ssra:acr:passkey",
          );
          if (mode === "signup") {
            new URLSearchParams("prompt=create&screen_hint=signup").forEach((value, key) => authUrl.searchParams.set(key, value));
          } else if (promptVal) {
            authUrl.searchParams.set("prompt", promptVal);
          }
          const bannerId = mode === "signup" ? "signup-status-banner" : "signin-status-banner";
          const bannerEl = document.getElementById(bannerId);
          if (bannerEl) {
            bannerEl.classList.remove("is-hidden", "error", "ok");
            bannerEl.classList.add("info");
            bannerEl.setAttribute("role", "status");
            bannerEl.setAttribute("data-auth-url", authUrl.toString());
            bannerEl.textContent = KEYCLOAK_SSO_ENABLED
              ? mode === "signup"
                ? "Redirecting to SSRA Keycloak registration…"
                : "Redirecting to SSRA Keycloak single sign-on…"
              : mode === "signup"
                ? "SSRA single sign-on isn't connected in this preview yet. Create your account with the form above."
                : "SSRA single sign-on isn't connected in this preview yet. Sign in with your email and password.";
          }
          if (KEYCLOAK_SSO_ENABLED) {
            const localKcUrl = new URL(
              "/realms/ssra/protocol/openid-connect/auth",
              window.location.origin,
            );
            localKcUrl.search = authUrl.search;
            window.location.assign(localKcUrl.toString());
          }
        };

        const runKeycloakRedirect = (mode, promptVal) => {
          startKeycloakRedirect(mode, promptVal).catch(() => {
            const bannerId = mode === "signup" ? "signup-status-banner" : "signin-status-banner";
            const bannerEl = document.getElementById(bannerId);
            if (!bannerEl) return;
            bannerEl.classList.remove("is-hidden", "ok", "info");
            bannerEl.classList.add("error");
            bannerEl.setAttribute("role", "alert");
            bannerEl.textContent =
              "Could not prepare the sign-in request. A secure (HTTPS) browser context is required for Web Crypto PKCE S256.";
          });
        };

          document.getElementById("keycloak-signin-btn")?.addEventListener("click", () => {
            runKeycloakRedirect("signin", undefined);
          });
          document.getElementById("keycloak-signup-btn")?.addEventListener("click", () => {
            runKeycloakRedirect("signup", undefined);
          });
        }

        if (state.route === "/signin/callback") {
          const cbBanner = document.getElementById("callback-status-banner");
          if (!lastCallbackOutcome) {
            const rawSearch = window.location.search;
            const params = new URLSearchParams(rawSearch);
            const err = params.get("error");
            const code = params.get("code");
            const st = params.get("state");
            const iss = params.get("iss");
            let expectedState = null;
            let verifier = null;
            let returnTo = "";
            let redirectUri = "";
            try {
              expectedState = sessionStorage.getItem("ssra_oidc_state");
              verifier = sessionStorage.getItem("ssra_pkce_verifier");
              returnTo = sessionStorage.getItem("ssra_oidc_return_to") || "";
              redirectUri = sessionStorage.getItem("ssra_oidc_redirect_uri") || "";
              sessionStorage.removeItem("ssra_oidc_state");
              sessionStorage.removeItem("ssra_pkce_verifier");
              sessionStorage.removeItem("ssra_oidc_nonce");
              sessionStorage.removeItem("ssra_oidc_return_to");
              sessionStorage.removeItem("ssra_oidc_redirect_uri");
            } catch {}
            if (rawSearch) {
              try {
                window.history.replaceState({}, "", "/signin/callback");
              } catch {}
            }
            const cleanIss = iss;
            const expectedIss = "https://sso.ssra.gov.ss/realms/ssra";
            const localIss = window.location.origin + "/realms/ssra";
            const issValid =
              Boolean(cleanIss) &&
              (timingSafeEqualStr(cleanIss, expectedIss) || timingSafeEqualStr(cleanIss, localIss));
            if (err) {
              lastCallbackOutcome = {
                ok: false,
                text: OAUTH_ERROR_TEXT.get(err) || "Sign-in did not complete. Start again from the sign-in page.",
              };
            } else if (!code) {
              lastCallbackOutcome = {
                ok: false,
                text: "The identity provider returned no authorization code.",
              };
            } else if (!st || !expectedState || !timingSafeEqualStr(st, expectedState)) {
              lastCallbackOutcome = {
                ok: false,
                text: "State mismatch — this sign-in did not start in this browser tab. Start again from /signin.",
              };
            } else if (!issValid) {
              lastCallbackOutcome = {
                ok: false,
                text: "Issuer mismatch (RFC 9207) — callback issuer does not match the configured SSRA Keycloak realm.",
              };
            } else if (!verifier || !/^[A-Za-z0-9._~-]{43,128}$/.test(verifier)) {
              lastCallbackOutcome = {
                ok: false,
                text: "The PKCE S256 code_verifier is missing. Start the sign-in again from /signin.",
              };
            } else {
              lastCallbackOutcome = {
                ok: true,
                text: KEYCLOAK_SSO_ENABLED
                  ? "Keycloak PKCE S256 & CSRF state verified. Completing session exchange…"
                  : "Keycloak PKCE S256 & CSRF state verified. Server-side token exchange requires live Keycloak connectivity (OQ-005 / OQ-014).",
                code,
                verifier,
                state: st,
                returnTo,
                redirectUri: redirectUri || window.location.origin + "/signin/callback",
              };
            }
          }
          if (cbBanner && lastCallbackOutcome) {
            cbBanner.classList.toggle("ok", lastCallbackOutcome.ok);
            cbBanner.classList.toggle("error", !lastCallbackOutcome.ok);
            cbBanner.setAttribute("role", lastCallbackOutcome.ok ? "status" : "alert");
            cbBanner.textContent = lastCallbackOutcome.text;
            if (
              KEYCLOAK_SSO_ENABLED &&
              lastCallbackOutcome.ok &&
              lastCallbackOutcome.code &&
              lastCallbackOutcome.verifier &&
              lastCallbackOutcome.state &&
              !document.getElementById("kc-session-exchange-form")
            ) {
              const exchForm = document.createElement("form");
              exchForm.id = "kc-session-exchange-form";
              exchForm.method = "POST";
              exchForm.action = "/realms/ssra/protocol/openid-connect/session-exchange";
              for (const [k, v] of [
                ["code", lastCallbackOutcome.code],
                ["code_verifier", lastCallbackOutcome.verifier],
                ["state", lastCallbackOutcome.state],
                ["client_id", "ssra-staff-console"],
                ["redirect_uri", lastCallbackOutcome.redirectUri || window.location.origin + "/signin/callback"],
                ["return_to", lastCallbackOutcome.returnTo || ""],
              ]) {
                const inp = document.createElement("input");
                inp.type = "hidden";
                inp.name = k;
                inp.value = v;
                exchForm.appendChild(inp);
              }
              document.body.appendChild(exchForm);
              exchForm.submit();
            }
          }
        }
      }

      function renderCurrentRoute() {
        if (state.route !== "/signin/callback") {
          lastCallbackOutcome = null;
        }
        const isAuthRoute = state.route === "/signin" || state.route === "/signup" || state.route === "/signin/callback";
        if (state.session && ROLE_META[state.session.role]) {
          state.role = state.session.role;
        }
        if (!isAuthRoute) {
          const matchedDest = DESTINATIONS.find((destination) => destination.href === state.route);
          if ((matchedDest && !matchedDest.roles.includes(state.role)) || (state.session && !matchedDest)) {
            state.route = ROLE_META[state.role]?.landing || "/admin";
            try {
              window.history.replaceState({}, "", state.route);
            } catch {}
          }
        }
        document.getElementById("ssra-staff-shell")?.setAttribute("data-layout", isAuthRoute ? "auth" : "app");
        applyChrome();
        if (!mainEl) return;
        mainEl.setAttribute("data-route", state.route);
        if (state.route === "/signin") {
          document.title = "Sign in — SSRA Assist";
          if (!document.getElementById("keycloak-signin-btn")) {
            setSafeHtml(mainEl, buildSignInHtml());
          }
          wireAuthViewInteractions();
          return;
        }
        if (state.route === "/signup") {
          document.title = "Create an account — SSRA Assist";
          if (!document.getElementById("keycloak-signup-btn")) {
            setSafeHtml(mainEl, buildSignUpHtml());
          }
          wireAuthViewInteractions();
          return;
        }
        if (state.route === "/signin/callback") {
          document.title = "Signing you in — SSRA Assist";
          if (!document.getElementById("callback-status-banner")) {
            setSafeHtml(mainEl, buildCallbackHtml());
          }
          wireAuthViewInteractions();
          return;
        }
        const route = DESTINATIONS.find((destination) => destination.href === state.route);
        const title = route?.label || "Operations overview";
        const group = route?.group || "Work";
        if (state.session) {
          document.title = "SSRA Operations Console — " + title;
          setSafeHtml(mainEl, renderAuthenticatedDashboard(state.route, title, group));
          if (document.getElementById("document-switches")) {
            showDocumentSwitches();
            if (!documentSwitches.saving) callDocumentSwitches();
          }
          return;
        }
        document.title = "SSRA Operations Console Preview — " + title;
        if (!document.getElementById("nr-h")) {
          setSafeHtml(mainEl, buildPreviewHtml(title, group));
        } else {
          const titleEl = document.getElementById("preview-title");
          if (titleEl) titleEl.textContent = title;
          const eyebrowEl = document.getElementById("preview-eyebrow");
          if (eyebrowEl) eyebrowEl.textContent = group + " · Preview only";
        }
        const spec = ROUTE_SPECS[state.route] || ROUTE_SPECS["/admin"];
        if (spec) {
          const rolesEl = document.getElementById("spec-roles");
          const stdEl = document.getElementById("spec-standard");
          const surfEl = document.getElementById("spec-surface");
          const gateEl = document.getElementById("spec-gate");
          if (rolesEl) rolesEl.textContent = spec.roles;
          if (stdEl) stdEl.textContent = spec.standard;
          if (surfEl) surfEl.textContent = spec.surface;
          if (gateEl) gateEl.textContent = spec.gate;
        }
      }

      function navigateTo(href) {
        if (!href) return;
        if (href === PUBLIC_ASSISTANT_URL || href === "/en" || href.startsWith("/en") || /^https?:\\/\\//i.test(href)) {
          window.location.assign(href === "/en" || href.startsWith("/en") ? PUBLIC_ASSISTANT_URL : href);
          return;
        }
        let targetPathname = href;
        let targetSearch = "";
        try {
          const parsedHref = new URL(href, window.location.origin);
          targetPathname = parsedHref.pathname || "/admin";
          targetSearch = parsedHref.search || "";
        } catch {}
        if (targetSearch) {
          lastCallbackOutcome = null;
        }
        state.route = targetPathname;
        try { window.history.pushState({}, "", targetPathname + targetSearch); } catch {}
        railEl?.classList.remove("is-drawer-open");
        document.getElementById("ops-mobile-backdrop")?.classList.remove("open");
        syncStaffRailA11y(false);
        renderCurrentRoute();
        window.scrollTo(0, 0);
        mainEl?.focus({ preventScroll: true });
      }

      window.addEventListener("popstate", () => {
        state.route = window.location.pathname || "/admin";
        renderCurrentRoute();
      });

      document.body.addEventListener("input", (e) => {
        if (e.target?.id === "ticket-search-input") {
          state.ticketQuery = e.target.value || "";
          const listEl = document.getElementById("ticket-queue-list");
          if (listEl) setSafeHtml(listEl, renderTicketListItemsHtml());
          const countEl = document.getElementById("ticket-visible-count");
          if (countEl) countEl.textContent = String(getFilteredTickets().length);
          return;
        }
        if (e.target?.id === "audit-search-input") {
          state.auditQuery = e.target.value || "";
          const tbodyEl = document.getElementById("audit-table-body");
          if (tbodyEl) setSafeHtml(tbodyEl, renderAuditTableRowsHtml());
          return;
        }
        if (e.target?.id === "copilot-draft-box") {
          const tid = e.target.getAttribute("data-ticket-id");
          const ticket = TICKET_FIXTURES.find((t) => t.id === tid);
          if (ticket) {
            const val = e.target.value;
            if (val === ticket.draftReply) delete state.draftOverrides[tid];
            else state.draftOverrides[tid] = val;
            const dirtyBar = document.getElementById("copilot-dirty-bar");
            if (dirtyBar) dirtyBar.classList.toggle("is-hidden", val === ticket.draftReply);
            const listEl = document.getElementById("ticket-queue-list");
            if (listEl) setSafeHtml(listEl, renderTicketListItemsHtml());
          }
        }
      });

      function setDensity(nextDensity, announce = true) {
        state.density = normalizeDensity(nextDensity);
        writeUiPreference(DENSITY_STORAGE_KEY, state.density);
        applyChrome();
        if (announce) {
          showToast("Layout density switched to " + state.density + ".");
        }
      }

      document.body.addEventListener("click", (e) => {
        const signOutTrigger = e.target.closest('[data-action="signout"]');
        if (signOutTrigger) {
          e.preventDefault();
          requestSignOut(signOutTrigger);
          return;
        }
        const densityTrigger = e.target.closest('[data-action="toggle-density"]');
        if (densityTrigger) {
          e.preventDefault();
          setDensity(nextDensityMode(state.density), true);
          return;
        }
        const navLink = e.target.closest("[data-nav]");
        if (navLink) {
          e.preventDefault();
          closeNotifDrawer(false);
          navigateTo(navLink.getAttribute("data-nav"));
          return;
        }
        const periodBtn = e.target.closest("[data-period]");
        if (periodBtn) {
          state.periodDays = Number(periodBtn.getAttribute("data-period")) || 30;
          renderCurrentRoute();
          return;
        }
        const ticketFilterBtn = e.target.closest("[data-ticket-filter]");
        if (ticketFilterBtn) {
          state.ticketFilter = ticketFilterBtn.getAttribute("data-ticket-filter") || "ALL";
          const visible = getFilteredTickets();
          if (visible.length && !visible.some((v) => v.idx === state.selectedTicketIdx)) {
            state.selectedTicketIdx = visible[0].idx;
          }
          renderCurrentRoute();
          return;
        }
        const resetDraftBtn = e.target.closest("[data-reset-draft]");
        if (resetDraftBtn) {
          const tid = resetDraftBtn.getAttribute("data-reset-draft");
          if (tid) {
            delete state.draftOverrides[tid];
            renderCurrentRoute();
            showToast("Copilot draft restored to verified citation baseline.");
          }
          return;
        }
        const ticketRow = e.target.closest("[data-ticket-idx]");
        if (ticketRow) {
          state.selectedTicketIdx = Number(ticketRow.getAttribute("data-ticket-idx")) || 0;
          renderCurrentRoute();
          return;
        }
        const auditStageBtn = e.target.closest("[data-audit-stage]");
        if (auditStageBtn) {
          state.auditStageFilter = auditStageBtn.getAttribute("data-audit-stage") || "ALL";
          renderCurrentRoute();
          return;
        }
        const expandAuditBtn = e.target.closest("[data-expand-audit]");
        if (expandAuditBtn) {
          const aid = expandAuditBtn.getAttribute("data-expand-audit");
          state.expandedAuditId = state.expandedAuditId === aid ? null : aid;
          const tbodyEl = document.getElementById("audit-table-body");
          if (tbodyEl) {
            setSafeHtml(tbodyEl, renderAuditTableRowsHtml());
            tbodyEl.querySelector('[data-expand-audit="' + aid + '"]')?.focus();
          }
          return;
        }
        const outboxChBtn = e.target.closest("[data-outbox-channel]");
        if (outboxChBtn) {
          state.outboxChannelFilter = outboxChBtn.getAttribute("data-outbox-channel") || "ALL";
          renderCurrentRoute();
          return;
        }
        if (e.target.closest("#ops-vc-sample-btn")) {
          const vcInput = document.getElementById("ops-vc-input");
          if (vcInput) vcInput.value = "SSRAVC2:REFERENCE_ENVELOPE_PREVIEW_ONLY";
          inspectOfflineVcInput();
          return;
        }
        if (e.target.closest("#ops-vc-inspect-btn")) {
          inspectOfflineVcInput();
          return;
        }
        const documentSwitch = e.target.closest("[data-document-switch]");
        if (documentSwitch) {
          if (documentSwitches.saving) return;
          callDocumentSwitches({
            name: documentSwitch.getAttribute("data-document-switch"),
            on: documentSwitch.getAttribute("aria-checked") !== "true",
          });
          return;
        }
        if (e.target.closest("[data-document-switches-retry]")) {
          documentSwitches.problem = "";
          showDocumentSwitches();
          callDocumentSwitches();
          return;
        }
        const degBtn = e.target.closest("[data-set-degrade]");
        if (degBtn && state.role === "ssra_admin") {
          state.degradationLevel = Number(degBtn.getAttribute("data-set-degrade")) || 1;
          renderCurrentRoute();
          return;
        }
        const flagBtn = e.target.closest("[data-toggle-flag]");
        if (flagBtn && state.role === "ssra_admin") {
          const k = flagBtn.getAttribute("data-toggle-flag");
          if (k) {
            state.flagOverrides[k] = !state.flagOverrides[k];
            renderCurrentRoute();
          }
          return;
        }
        if (e.target.closest("#approve-send-btn")) {
          const st = document.getElementById("agent-action-status");
          if (st) st.textContent = "Preview blocked: live taxpayer reply dispatch requires a server-verified staff OIDC session and backend ticket API (OQ-014).";
          return;
        }
        if (e.target.closest("#maker-checker-btn")) {
          const st = document.getElementById("agent-action-status");
          if (st) st.textContent = "Preview blocked: T3 Maker-Checker cryptographic WORM countersignature requires a server-verified dual-control API (OQ-015).";
          return;
        }
        if (e.target.closest("#takeover-call-btn")) {
          const st = document.getElementById("call-action-status");
          if (st) st.textContent = "Preview blocked: claiming a live telephony audio stream requires a server-verified officer session and SIP/WebRTC trunk (OQ-014).";
          return;
        }
      });

      // Rail pin toggle, mobile drawer & hover expand
      const mobileBackdrop = document.getElementById("ops-mobile-backdrop");
      const mobileNavBtn = document.getElementById("mobile-ops-nav-btn");
      const focusAfterStaffRailStateSync = (target) => {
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
      const syncStaffRailA11y = (moveFocus = false) => {
        const isMobile = window.matchMedia?.("(max-width: 820px)")?.matches ?? false;
        const isOpen = railEl?.classList.contains("is-drawer-open") ?? false;
        railEl?.toggleAttribute("inert", isMobile && !isOpen);
        mobileNavBtn?.setAttribute("aria-expanded", String(isMobile && isOpen));
        if (moveFocus) {
          if (isMobile && isOpen) focusAfterStaffRailStateSync(railGroupsEl?.querySelector("a"));
          else focusAfterStaffRailStateSync(mobileNavBtn);
        }
      };
      const closeStaffRail = () => {
        railEl?.classList.remove("is-drawer-open");
        mobileBackdrop?.classList.remove("open");
        syncStaffRailA11y(true);
      };
      mobileNavBtn?.addEventListener("click", () => {
        const isOpen = railEl?.classList.toggle("is-drawer-open");
        mobileBackdrop?.classList.toggle("open", Boolean(isOpen));
        syncStaffRailA11y(true);
      });
      mobileBackdrop?.addEventListener("click", closeStaffRail);
      window.addEventListener("resize", () => syncStaffRailA11y(false));
      window.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && railEl?.classList.contains("is-drawer-open")) closeStaffRail();
      });
      syncStaffRailA11y(false);
      pinBtn?.addEventListener("click", () => {
        state.railMode = state.railMode === "always-open" ? "hover" : "always-open";
        writeUiPreference("ssra-ops-rail-mode", state.railMode);
        applyChrome();
      });
      railEl?.addEventListener("mouseenter", () => {
        if (state.railMode === "hover") {
          railEl.classList.add("is-expanded");
          railEl.classList.remove("is-collapsed");
        }
      });
      railEl?.addEventListener("mouseleave", () => {
        if (
          state.railMode === "hover" &&
          !acctMenu?.classList.contains("open") &&
          !railEl.contains(document.activeElement)
        ) {
          railEl.classList.remove("is-expanded");
          railEl.classList.add("is-collapsed");
        }
      });
      railEl?.addEventListener("focusin", () => {
        if (state.railMode === "hover") {
          railEl.classList.add("is-expanded");
          railEl.classList.remove("is-collapsed");
        }
      });
      railEl?.addEventListener("focusout", (e) => {
        const focusMovedOutsideRail = !(e.relatedTarget instanceof Node) || !railEl.contains(e.relatedTarget);
        if (
          state.railMode === "hover" &&
          focusMovedOutsideRail &&
          !railEl.matches(":hover") &&
          !acctMenu?.classList.contains("open")
        ) {
          railEl.classList.remove("is-expanded");
          railEl.classList.add("is-collapsed");
        }
      });

      // AccountMenu (APG menu button): arrow keys move, Escape closes and returns focus.
      const menuItems = () =>
        Array.from(acctMenu?.querySelectorAll('[role^="menuitem"]') || []).filter(
          (item) => !item.closest(".is-hidden"),
        );
      function openAcctMenu() {
        acctMenu?.classList.add("open");
        acctTrigger?.setAttribute("aria-expanded", "true");
        menuItems()[0]?.focus();
      }
      function closeAcctMenu(returnFocus) {
        if (!acctMenu?.classList.contains("open")) return;
        acctMenu.classList.remove("open");
        acctTrigger?.setAttribute("aria-expanded", "false");
        if (returnFocus) acctTrigger?.focus();
        applyChrome();
      }
      function setPreviewPersona(role) {
        if (state.session) return;
        state.role = ROLE_META[role] ? role : "ssra_admin";
        writeUiPreference("ssra-ops-preview-persona", state.role);
        const isAuthRoute = state.route === "/signin" || state.route === "/signup" || state.route === "/signin/callback";
        const currentDest = DESTINATIONS.find((d) => d.href === state.route);
        if (!isAuthRoute && (!currentDest || !currentDest.roles.includes(state.role))) {
          state.route = ROLE_META[state.role]?.landing || "/admin";
          try { window.history.replaceState({}, "", state.route); } catch {}
        }
        renderCurrentRoute();
      }
      acctTrigger?.addEventListener("click", (e) => {
        e.stopPropagation();
        if (acctMenu?.classList.contains("open")) closeAcctMenu(false);
        else openAcctMenu();
      });
      acctTrigger?.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          openAcctMenu();
          if (e.key === "ArrowUp") menuItems().at(-1)?.focus();
        }
      });
      acctMenu?.addEventListener("keydown", (e) => {
        const items = menuItems();
        const current = items.indexOf(document.activeElement);
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          closeAcctMenu(true);
        } else if (e.key === "Tab") {
          closeAcctMenu(false);
        } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key) && items.length > 0) {
          e.preventDefault();
          const next = e.key === "Home" ? 0
            : e.key === "End" ? items.length - 1
              : (current + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
          items[next]?.focus();
        }
      });
      document.addEventListener("click", (e) => {
        if (!e.target.closest(".staff-rail-foot")) closeAcctMenu(false);
      });
      acctMenu?.addEventListener("click", (e) => {
        const roleBtn = e.target.closest("[data-set-role]");
        if (roleBtn) {
          closeAcctMenu(true);
          setPreviewPersona(roleBtn.getAttribute("data-set-role"));
          return;
        }
        const themeBtn = e.target.closest("[data-set-theme]");
        if (themeBtn) {
          state.themeChoice = themeBtn.getAttribute("data-set-theme") || "system";
          writeThemeChoice(state.themeChoice);
          closeAcctMenu(true);
          applyChrome();
          return;
        }
        const densityMenuBtn = e.target.closest("[data-set-density]");
        if (densityMenuBtn) {
          closeAcctMenu(true);
          setDensity(densityMenuBtn.getAttribute("data-set-density") || "default", true);
        }
      });

      // Enterprise Notification Center Slide-Over Drawer (role-scoped, accessible, keyboard-navigable)
      const notifBackdrop = document.getElementById("ops-notif-backdrop");
      const notifBtn = document.getElementById("ops-notif-btn");
      const notifTabsEl = document.getElementById("ops-notif-tabs");
      const notifBulkEl = document.getElementById("ops-notif-bulk");
      const notifBodyEl = document.getElementById("ops-notif-body");
      let notifReturnFocusEl = null;

      function getRoleScopedNotifications() {
        if (!state.session) return [];
        return SAMPLE_NOTIFICATIONS.filter((n) => n.roles.includes(state.role));
      }

      function isNotifRead(id) {
        return state.notifReadIds.includes(id);
      }

      function isNotifArchived(id) {
        return state.notifArchivedIds.includes(id);
      }

      function getUnreadNotificationCount() {
        return getRoleScopedNotifications().filter(
          (n) => !isNotifArchived(n.id) && !isNotifRead(n.id),
        ).length;
      }

      function updateNotificationBadge() {
        const badgeEl = document.getElementById("ops-notif-badge");
        const count = getUnreadNotificationCount();
        if (badgeEl) {
          badgeEl.textContent = count > 99 ? "99+" : String(count);
          badgeEl.classList.toggle("is-zero", count === 0);
        }
        if (notifBtn) {
          notifBtn.setAttribute(
            "aria-label",
            !state.session
              ? "Notifications (preview only, sign in required)"
              : count > 0
                ? "Notifications, " + count + " unread"
                : "Notifications, all caught up",
          );
        }
      }

      function markNotifRead(id, readState) {
        const nextSet = new Set(state.notifReadIds);
        if (readState) nextSet.add(id);
        else nextSet.delete(id);
        state.notifReadIds = Array.from(nextSet);
        writeNotifState();
        updateNotificationBadge();
      }

      function setNotifArchived(id, archivedState) {
        const nextSet = new Set(state.notifArchivedIds);
        if (archivedState) nextSet.add(id);
        else nextSet.delete(id);
        state.notifArchivedIds = Array.from(nextSet);
        writeNotifState();
        updateNotificationBadge();
      }

      function renderNotificationDrawer() {
        const subEl = document.getElementById("ops-notif-sub");
        const footEl = document.getElementById("ops-notif-foot-provenance");
        if (!state.session) {
          if (subEl) subEl.textContent = "Preview only · live operational alerts require a verified staff session.";
          if (footEl) footEl.textContent = "Preview mode · OQ-013/OQ-014";
          if (notifTabsEl) setSafeHtml(notifTabsEl, "");
          if (notifBulkEl) setSafeHtml(notifBulkEl, "");
          if (notifBodyEl) {
            setSafeHtml(
              notifBodyEl,
              '<div class="ops-empty">' +
                '<span class="ops-empty-mark" aria-hidden="true">' + ICONS.bellOff + "</span>" +
                '<p class="ops-empty-title">No live notification feed connected</p>' +
                '<p class="ops-empty-body">Sign in to inspect role-scoped sample operational alerts. Live taxpayer escalations require server-verified sessions (OQ-014).</p>' +
                '<a href="/signin" data-nav="/signin" class="ops-btn primary">Sign in</a>' +
              "</div>",
            );
          }
          return;
        }
        const scoped = getRoleScopedNotifications();
        const activeItems = scoped.filter((n) => !isNotifArchived(n.id));
        const unreadItems = activeItems.filter((n) => !isNotifRead(n.id));
        const escItems = activeItems.filter((n) => n.category === "escalations");
        const govItems = activeItems.filter((n) => n.category === "governance");
        const archItems = scoped.filter((n) => isNotifArchived(n.id));
        const readActiveCount = activeItems.length - unreadItems.length;

        if (subEl) {
          subEl.textContent = "ILLUSTRATIVE_FALLBACK · Sample role-scoped operational notices (not live telemetry).";
        }
        if (footEl) footEl.textContent = "ILLUSTRATIVE_FALLBACK · CAT";

        const tabs = [
          { id: "all", label: "All", count: activeItems.length },
          { id: "unread", label: "Unread", count: unreadItems.length },
          { id: "escalations", label: "Escalations", count: escItems.length },
          ...(govItems.length > 0 || state.role !== "ssra_staff"
            ? [{ id: "governance", label: "Governance", count: govItems.length }]
            : []),
          { id: "archived", label: "Archived", count: archItems.length },
        ];
        if (!tabs.some((t) => t.id === state.notifTab)) state.notifTab = "all";
        if (notifTabsEl) {
          setSafeHtml(
            notifTabsEl,
            tabs.map((t) =>
              '<button type="button" class="ops-notif-tab" role="tab" aria-selected="' + (state.notifTab === t.id) + '" tabindex="' + (state.notifTab === t.id ? "0" : "-1") + '" data-notif-tab="' + t.id + '">' +
                escapeHtml(t.label) +
                ' <span class="ops-tab-count">' + t.count + "</span>" +
              "</button>"
            ).join(""),
          );
        }
        if (notifBulkEl) {
          setSafeHtml(
            notifBulkEl,
            '<div class="ops-notif-row-actions">' +
              '<button type="button" class="ops-notif-bulk-btn" data-notif-bulk="read-all"' + (unreadItems.length === 0 ? " disabled" : "") + ">" + ICONS.checkCheck + " Mark all read</button>" +
              '<button type="button" class="ops-notif-bulk-btn" data-notif-bulk="archive-read"' + (readActiveCount === 0 ? " disabled" : "") + ">" + ICONS.archive + " Archive read</button>" +
            "</div>" +
            (archItems.length > 0
              ? '<button type="button" class="ops-notif-bulk-btn" data-notif-bulk="restore">' + ICONS.rotateCcw + " Restore all</button>"
              : '<span class="ops-meta-xs">' + unreadItems.length + " unread</span>"),
          );
        }

        const listItems =
          state.notifTab === "unread" ? unreadItems
            : state.notifTab === "escalations" ? escItems
              : state.notifTab === "governance" ? govItems
                : state.notifTab === "archived" ? archItems
                  : activeItems;

        if (notifBodyEl) {
          if (!listItems.length) {
            const emptyTitle =
              state.notifTab === "unread"
                ? "All caught up"
                : state.notifTab === "archived"
                  ? "No archived notices"
                  : "Inbox clear";
            const emptyBody =
              state.notifTab === "unread"
                ? "Every active operational notice for your role has been read."
                : state.notifTab === "archived"
                  ? "Archived notices stay here so historical triage context is never lost."
                  : "No notices match this filter right now.";
            setSafeHtml(
              notifBodyEl,
              '<div class="ops-empty">' +
                '<span class="ops-empty-mark" aria-hidden="true">' + ICONS.checkCheck + "</span>" +
                '<p class="ops-empty-title">' + escapeHtml(emptyTitle) + "</p>" +
                '<p class="ops-empty-body">' + escapeHtml(emptyBody) + "</p>" +
              "</div>",
            );
            return;
          }
          setSafeHtml(
            notifBodyEl,
            '<ul class="ops-notif-list" aria-label="Operational notifications">' +
              listItems.map((n) => {
                const unread = !isNotifRead(n.id);
                const archived = isNotifArchived(n.id);
                const expanded = state.notifExpandedId === n.id;
                return '<li class="ops-notif-row' + (unread ? " is-unread" : "") + (expanded ? " is-expanded" : "") + '" data-notif-id="' + escapeHtml(n.id) + '">' +
                  '<button type="button" class="ops-notif-trigger" data-notif-open="' + escapeHtml(n.id) + '" aria-expanded="' + expanded + '">' +
                    '<span class="ops-notif-top">' +
                      '<span class="ops-notif-actor">' +
                        (unread ? '<span class="ops-unread-dot" aria-hidden="true"></span><span class="ops-sr-only">Unread: </span>' : "") +
                        '<span class="ops-chip ' + n.severity + '">' + escapeHtml(n.severityLabel) + "</span>" +
                        "<span>" + escapeHtml(n.actor) + " " + escapeHtml(n.action) + "</span>" +
                      "</span>" +
                      '<span class="ops-notif-time">' + escapeHtml(n.timeCat) + "</span>" +
                    "</span>" +
                    '<span class="ops-notif-title">' + escapeHtml(n.title) + "</span>" +
                    '<span class="ops-notif-preview">' + escapeHtml(n.preview) + "</span>" +
                  "</button>" +
                  (expanded
                    ? '<div class="ops-notif-detail">' +
                        "<p>" + escapeHtml(n.detail) + "</p>" +
                        '<div class="ops-notif-meta-row">' +
                          "<span>Standard: " + escapeHtml(n.standard) + "</span>" +
                          "<span>Sample fixture</span>" +
                        "</div>" +
                        '<div class="ops-notif-row-actions">' +
                          '<a href="' + escapeHtml(n.route) + '" data-nav="' + escapeHtml(n.route) + '" class="ops-notif-bulk-btn">' + escapeHtml(n.routeLabel) + " " + ICONS.arrowUpRight + "</a>" +
                          '<button type="button" class="ops-notif-bulk-btn" data-notif-toggle-read="' + escapeHtml(n.id) + '">' + (unread ? "Mark read" : "Mark unread") + "</button>" +
                          '<button type="button" class="ops-notif-bulk-btn" data-notif-toggle-archive="' + escapeHtml(n.id) + '">' + (archived ? "Move to inbox" : "Archive") + "</button>" +
                        "</div>" +
                      "</div>"
                    : "") +
                "</li>";
              }).join("") +
            "</ul>",
          );
        }
      }

      function openNotifDrawer(triggerEl) {
        if (document.getElementById("ssra-staff-shell")?.getAttribute("data-layout") === "auth") return;
        closeAcctMenu(false);
        closeCmdk(false);
        closeShortcutsDialog(false);
        notifReturnFocusEl = triggerEl || document.activeElement;
        renderNotificationDrawer();
        notifBackdrop?.classList.add("open");
        notifBtn?.setAttribute("aria-expanded", "true");
        document.getElementById("ssra-staff-shell")?.setAttribute("inert", "");
        const firstFocus =
          notifTabsEl?.querySelector('[aria-selected="true"]') ||
          document.getElementById("ops-notif-close-btn");
        firstFocus?.focus();
      }

      function closeNotifDrawer(returnFocus = true) {
        if (!notifBackdrop?.classList.contains("open")) return;
        notifBackdrop.classList.remove("open");
        notifBtn?.setAttribute("aria-expanded", "false");
        document.getElementById("ssra-staff-shell")?.removeAttribute("inert");
        if (returnFocus) {
          if (notifReturnFocusEl && notifReturnFocusEl.isConnected && typeof notifReturnFocusEl.focus === "function") {
            notifReturnFocusEl.focus();
          } else {
            notifBtn?.focus();
          }
        }
      }

      notifBtn?.addEventListener("click", () => {
        if (notifBackdrop?.classList.contains("open")) closeNotifDrawer(true);
        else openNotifDrawer(notifBtn);
      });
      document.getElementById("ops-notif-close-btn")?.addEventListener("click", () => closeNotifDrawer(true));
      notifBackdrop?.addEventListener("click", (e) => {
        if (e.target === notifBackdrop) closeNotifDrawer(true);
      });
      notifTabsEl?.addEventListener("keydown", (e) => {
        const tabs = Array.from(notifTabsEl.querySelectorAll('[role="tab"]'));
        const cur = tabs.indexOf(document.activeElement);
        if (cur < 0 || !tabs.length) return;
        const isRtl = document.documentElement.getAttribute("dir") === "rtl";
        let next = -1;
        if (e.key === "ArrowRight") next = (cur + (isRtl ? -1 : 1) + tabs.length) % tabs.length;
        else if (e.key === "ArrowLeft") next = (cur + (isRtl ? 1 : -1) + tabs.length) % tabs.length;
        else if (e.key === "Home") next = 0;
        else if (e.key === "End") next = tabs.length - 1;
        if (next >= 0) {
          e.preventDefault();
          state.notifTab = tabs[next].getAttribute("data-notif-tab") || "all";
          renderNotificationDrawer();
          notifTabsEl.querySelector('[data-notif-tab="' + state.notifTab + '"]')?.focus();
        }
      });
      notifBackdrop?.addEventListener("click", (e) => {
        const tabBtn = e.target.closest("[data-notif-tab]");
        if (tabBtn) {
          state.notifTab = tabBtn.getAttribute("data-notif-tab") || "all";
          renderNotificationDrawer();
          return;
        }
        const bulkBtn = e.target.closest("[data-notif-bulk]");
        if (bulkBtn) {
          const action = bulkBtn.getAttribute("data-notif-bulk");
          const scoped = getRoleScopedNotifications();
          if (action === "read-all") {
            const activeIds = scoped.filter((n) => !isNotifArchived(n.id)).map((n) => n.id);
            state.notifReadIds = Array.from(new Set([...state.notifReadIds, ...activeIds]));
            writeNotifState();
            updateNotificationBadge();
            renderNotificationDrawer();
            showToast("All active notifications marked as read.");
          } else if (action === "archive-read") {
            const toArchive = scoped.filter((n) => !isNotifArchived(n.id) && isNotifRead(n.id)).map((n) => n.id);
            state.notifArchivedIds = Array.from(new Set([...state.notifArchivedIds, ...toArchive]));
            if (toArchive.includes(state.notifExpandedId)) state.notifExpandedId = null;
            writeNotifState();
            updateNotificationBadge();
            renderNotificationDrawer();
            showToast("Archived " + toArchive.length + " read " + (toArchive.length === 1 ? "notification." : "notifications."));
          } else if (action === "restore") {
            state.notifArchivedIds = [];
            writeNotifState();
            updateNotificationBadge();
            renderNotificationDrawer();
            showToast("Restored archived sample notifications to inbox.");
          }
          return;
        }
        const openBtn = e.target.closest("[data-notif-open]");
        if (openBtn) {
          const nid = openBtn.getAttribute("data-notif-open");
          if (nid) {
            const wasUnread = !isNotifRead(nid);
            const willExpand = state.notifExpandedId !== nid;
            state.notifExpandedId = willExpand ? nid : null;
            if (wasUnread) markNotifRead(nid, true);
            renderNotificationDrawer();
            notifBodyEl?.querySelector('[data-notif-open="' + nid + '"]')?.focus();
            if (wasUnread) {
              const announcer = document.getElementById("ops-live-announcer");
              if (announcer) announcer.textContent = "Notification marked as read.";
            }
          }
          return;
        }
        const toggleReadBtn = e.target.closest("[data-notif-toggle-read]");
        if (toggleReadBtn) {
          const nid = toggleReadBtn.getAttribute("data-notif-toggle-read");
          if (nid) {
            const nextRead = !isNotifRead(nid);
            markNotifRead(nid, nextRead);
            renderNotificationDrawer();
            showToast(nextRead ? "Notification marked as read." : "Notification marked as unread.");
          }
          return;
        }
        const toggleArchBtn = e.target.closest("[data-notif-toggle-archive]");
        if (toggleArchBtn) {
          const nid = toggleArchBtn.getAttribute("data-notif-toggle-archive");
          if (nid) {
            const nextArch = !isNotifArchived(nid);
            setNotifArchived(nid, nextArch);
            if (nextArch && state.notifExpandedId === nid) state.notifExpandedId = null;
            renderNotificationDrawer();
            showToast(nextArch ? "Notification archived." : "Notification moved back to inbox.");
          }
        }
      });
      notifBodyEl?.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
        const triggers = Array.from(notifBodyEl.querySelectorAll("[data-notif-open]"));
        const cur = triggers.indexOf(document.activeElement);
        if (cur < 0 || !triggers.length) return;
        e.preventDefault();
        const next = (cur + (e.key === "ArrowDown" ? 1 : -1) + triggers.length) % triggers.length;
        triggers[next]?.focus();
      });

      // Unsaved-Work Sign-Out Confirmation Modal
      const signOutBackdrop = document.getElementById("ops-signout-backdrop");
      let signOutReturnFocusEl = null;

      function openSignOutDialog(triggerEl) {
        signOutReturnFocusEl = triggerEl || document.activeElement;
        const dirtyIds = getDirtyDraftTicketIds();
        const descEl = document.getElementById("ops-signout-desc");
        if (descEl) {
          descEl.textContent =
            "You have unsaved edits in " +
            (dirtyIds.length ? dirtyIds.join(", ") : "the current Copilot draft") +
            ". Signing out will discard unsaved text and terminate your session across all open browser tabs.";
        }
        signOutBackdrop?.classList.add("open");
        document.getElementById("ssra-staff-shell")?.setAttribute("inert", "");
        document.getElementById("ops-signout-cancel-btn")?.focus();
      }

      function closeSignOutDialog(returnFocus = true) {
        if (!signOutBackdrop?.classList.contains("open")) return;
        signOutBackdrop.classList.remove("open");
        document.getElementById("ssra-staff-shell")?.removeAttribute("inert");
        if (returnFocus && signOutReturnFocusEl && signOutReturnFocusEl.isConnected && typeof signOutReturnFocusEl.focus === "function") {
          signOutReturnFocusEl.focus();
        }
      }

      document.getElementById("ops-signout-close-btn")?.addEventListener("click", () => closeSignOutDialog(true));
      document.getElementById("ops-signout-cancel-btn")?.addEventListener("click", () => closeSignOutDialog(true));
      document.getElementById("ops-signout-confirm-btn")?.addEventListener("click", () => {
        clearAuthenticatedSession({ reason: "self", broadcast: true });
      });
      signOutBackdrop?.addEventListener("click", (e) => {
        if (e.target === signOutBackdrop) closeSignOutDialog(true);
      });

      function inspectOfflineVcInput() {
        const vcInput = document.getElementById("ops-vc-input");
        const vcOut = document.getElementById("ops-vc-result");
        if (!vcInput || !vcOut) return;
        const raw = String(vcInput.value || "").trim();
        if (!raw.startsWith("SSRAVC2:") || raw.length > 4096) {
          vcOut.textContent = "INVALID_FORMAT: Payload must start with SSRAVC2: and stay within 4096 characters.";
          return;
        }
        const body = raw.slice(8);
        if (!body || !/^[A-Za-z0-9_-]+$/.test(body)) {
          vcOut.textContent = "INVALID_FORMAT: Encoded SSRAVC2 body contains non-base64url characters.";
          return;
        }
        vcOut.textContent =
          "TRUST_ROOT_UNCONFIGURED (OQ-019): Valid SSRAVC2 envelope shape detected (" +
          body.length +
          " chars), but cryptographic Ed25519 verification fails closed until SSRA provisions an official offline public trust root.";
      }

      // Keyboard Shortcuts & Governance Help Dialog (WCAG 2.2 SC 3.2.6)
      const shortcutsBackdrop = document.getElementById("ops-shortcuts-backdrop");
      const shortcutsBtn = document.getElementById("ops-shortcuts-btn");
      let shortcutsReturnFocusEl = null;

      function openShortcutsDialog(triggerEl) {
        if (document.getElementById("ssra-staff-shell")?.getAttribute("data-layout") === "auth") return;
        closeAcctMenu(false);
        closeNotifDrawer(false);
        closeCmdk(false);
        shortcutsReturnFocusEl = triggerEl || document.activeElement;
        shortcutsBackdrop?.classList.add("open");
        shortcutsBtn?.setAttribute("aria-expanded", "true");
        document.getElementById("ssra-staff-shell")?.setAttribute("inert", "");
        document.getElementById("ops-shortcuts-done-btn")?.focus();
      }

      function closeShortcutsDialog(returnFocus = true) {
        if (!shortcutsBackdrop?.classList.contains("open")) return;
        shortcutsBackdrop.classList.remove("open");
        shortcutsBtn?.setAttribute("aria-expanded", "false");
        document.getElementById("ssra-staff-shell")?.removeAttribute("inert");
        if (returnFocus) {
          if (shortcutsReturnFocusEl && shortcutsReturnFocusEl.isConnected && typeof shortcutsReturnFocusEl.focus === "function") {
            shortcutsReturnFocusEl.focus();
          } else {
            shortcutsBtn?.focus();
          }
        }
      }

      shortcutsBtn?.addEventListener("click", () => {
        if (shortcutsBackdrop?.classList.contains("open")) closeShortcutsDialog(true);
        else openShortcutsDialog(shortcutsBtn);
      });
      document.getElementById("ops-shortcuts-close-btn")?.addEventListener("click", () => closeShortcutsDialog(true));
      document.getElementById("ops-shortcuts-done-btn")?.addEventListener("click", () => closeShortcutsDialog(true));
      shortcutsBackdrop?.addEventListener("click", (e) => {
        if (e.target === shortcutsBackdrop) closeShortcutsDialog(true);
      });

      // Command Palette (⌘K / Ctrl+K)
      const cmdkBackdrop = document.getElementById("cmdk-backdrop");
      const cmdkInput = document.getElementById("cmdk-input");
      const cmdkList = document.getElementById("cmdk-list");
      let cmdkActiveIdx = 0;

      function getFilteredCommands(q) {
        const needle = (q || "").trim().toLowerCase();
        const unreadCount = getUnreadNotificationCount();
        const base = [
          ...DESTINATIONS.filter((d) => d.roles.includes(state.role)).map((d) => ({
            label: d.navLabel + " — " + d.label,
            hint: d.group,
            run: () => navigateTo(d.href),
          })),
          {
            label: "Open Notification Center" + (unreadCount > 0 ? " (" + unreadCount + " unread)" : ""),
            hint: "Alerts · n",
            run: () => openNotifDrawer(notifBtn),
          },
          {
            label: "Cycle Layout Density (" + state.density + " -> " + nextDensityMode(state.density) + ")",
            hint: "View · d",
            run: () => setDensity(nextDensityMode(state.density), true),
          },
          {
            label: "Keyboard Shortcuts & Help",
            hint: "Help · ?",
            run: () => openShortcutsDialog(shortcutsBtn),
          },
          ...(state.session
            ? [
                {
                  label: "Sign out — end session across tabs",
                  hint: "Account",
                  run: () => requestSignOut(document.getElementById("ops-signout-btn")),
                },
              ]
            : [
                { label: "Sign in — Keycloak 26 OIDC + Passkey (/signin)", hint: "Auth", run: () => navigateTo("/signin") },
                { label: "Create an account — Keycloak Registration (/signup)", hint: "Auth", run: () => navigateTo("/signup") },
                { label: "Preview persona: Administrator", hint: "Preview", run: () => setPreviewPersona("ssra_admin") },
                { label: "Preview persona: Tax Agent", hint: "Preview", run: () => setPreviewPersona("ssra_staff") },
                { label: "Preview persona: Auditor", hint: "Preview", run: () => setPreviewPersona("ssra_auditor") },
              ]),
          { label: "Open Taxpayer MainChat (/en)", hint: "Surface", run: () => window.location.assign(PUBLIC_ASSISTANT_URL) },
          { label: "Cycle Theme (Dark / Light / High-Contrast)", hint: "Appearance", run: () => {
            state.themeChoice = state.theme === "dark" ? "light" : state.theme === "light" ? "high-contrast" : "dark";
            writeThemeChoice(state.themeChoice);
            applyChrome();
          } },
        ];
        if (!needle) return base;
        return base.filter((c) => c.label.toLowerCase().includes(needle) || c.hint.toLowerCase().includes(needle));
      }

      let cmdkReturnFocusEl = null;

      function renderCmdkList() {
        const cmds = getFilteredCommands(cmdkInput?.value || "");
        if (cmdkActiveIdx >= cmds.length) cmdkActiveIdx = 0;
        if (cmdkList) {
          setSafeHtml(
            cmdkList,
            cmds.map((c, idx) =>
              '<li id="cmdk-opt-' + idx + '" class="ops-cmdk-item" role="option" aria-selected="' + (idx === cmdkActiveIdx) + '" data-cmd-idx="' + idx + '" data-active="' + (idx === cmdkActiveIdx) + '">' +
                "<span>" + escapeHtml(c.label) + "</span>" +
                '<span class="ops-kbd">' + escapeHtml(c.hint) + "</span>" +
              "</li>"
            ).join("")
          );
          cmdkList.querySelector('[data-active="true"]')?.scrollIntoView({ block: "nearest" });
        }
        if (cmds.length > 0) cmdkInput?.setAttribute("aria-activedescendant", "cmdk-opt-" + cmdkActiveIdx);
        else cmdkInput?.removeAttribute("aria-activedescendant");
        const countEl = document.getElementById("cmdk-count");
        if (countEl) countEl.textContent = cmds.length === 0 ? "No matching destinations" : cmds.length + (cmds.length === 1 ? " destination" : " destinations");
        return cmds;
      }

      function openCmdk() {
        closeAcctMenu(false);
        closeNotifDrawer(false);
        closeShortcutsDialog(false);
        cmdkReturnFocusEl = document.activeElement;
        cmdkBackdrop?.classList.add("open");
        document.getElementById("ssra-staff-shell")?.setAttribute("inert", "");
        if (cmdkInput) {
          cmdkInput.value = "";
          cmdkActiveIdx = 0;
          renderCmdkList();
          cmdkInput.focus();
        }
      }
      function closeCmdk(returnFocus = true) {
        if (!cmdkBackdrop?.classList.contains("open")) return;
        cmdkBackdrop.classList.remove("open");
        document.getElementById("ssra-staff-shell")?.removeAttribute("inert");
        if (!returnFocus) return;
        if (
          cmdkReturnFocusEl &&
          cmdkReturnFocusEl.isConnected &&
          typeof cmdkReturnFocusEl.focus === "function"
        ) {
          cmdkReturnFocusEl.focus();
        } else if (mainEl && typeof mainEl.focus === "function") {
          mainEl.focus();
        }
      }

      document.getElementById("cmdk-open-btn")?.addEventListener("click", openCmdk);
      cmdkBackdrop?.addEventListener("click", (e) => {
        if (e.target === cmdkBackdrop) closeCmdk();
      });
      cmdkInput?.addEventListener("input", () => {
        cmdkActiveIdx = 0;
        renderCmdkList();
      });
      cmdkList?.addEventListener("click", (e) => {
        const li = e.target.closest("[data-cmd-idx]");
        if (li) {
          const idx = Number(li.getAttribute("data-cmd-idx")) || 0;
          const cmds = getFilteredCommands(cmdkInput?.value || "");
          closeCmdk();
          cmds[idx]?.run();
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
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
          if (document.getElementById("ssra-staff-shell")?.getAttribute("data-layout") === "auth") return;
          e.preventDefault();
          if (cmdkBackdrop?.classList.contains("open")) closeCmdk();
          else openCmdk();
          return;
        }
        if (signOutBackdrop?.classList.contains("open")) {
          if (e.key === "Tab") {
            trapModalTabFocus(e, signOutBackdrop);
            return;
          }
          if (e.key === "Escape") { e.preventDefault(); closeSignOutDialog(true); }
          return;
        }
        if (shortcutsBackdrop?.classList.contains("open")) {
          if (e.key === "Tab") {
            trapModalTabFocus(e, shortcutsBackdrop);
            return;
          }
          if (e.key === "Escape") { e.preventDefault(); closeShortcutsDialog(true); }
          return;
        }
        if (notifBackdrop?.classList.contains("open")) {
          if (e.key === "Tab") {
            trapModalTabFocus(e, notifBackdrop);
            return;
          }
          if (e.key === "Escape") { e.preventDefault(); closeNotifDrawer(true); }
          return;
        }
        if (cmdkBackdrop?.classList.contains("open")) {
          if (e.key === "Tab") {
            trapModalTabFocus(e, cmdkBackdrop);
            return;
          }
          const cmds = getFilteredCommands(cmdkInput?.value || "");
          if (e.key === "Escape") { e.preventDefault(); closeCmdk(); }
          else if (e.key === "ArrowDown" && cmds.length) { e.preventDefault(); cmdkActiveIdx = (cmdkActiveIdx + 1) % cmds.length; renderCmdkList(); }
          else if (e.key === "ArrowUp" && cmds.length) { e.preventDefault(); cmdkActiveIdx = (cmdkActiveIdx - 1 + cmds.length) % cmds.length; renderCmdkList(); }
          else if (e.key === "Home" && cmds.length) { e.preventDefault(); cmdkActiveIdx = 0; renderCmdkList(); }
          else if (e.key === "End" && cmds.length) { e.preventDefault(); cmdkActiveIdx = cmds.length - 1; renderCmdkList(); }
          else if (e.key === "Enter" && cmds.length) { e.preventDefault(); closeCmdk(); cmds[cmdkActiveIdx]?.run(); }
          return;
        }
        const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
        if (tag === "input" || tag === "textarea" || tag === "select") return;
        if (e.ctrlKey || e.metaKey || e.altKey) return;
        const isAuthLayout = document.getElementById("ssra-staff-shell")?.getAttribute("data-layout") === "auth";
        if (!isAuthLayout && e.key === "n") {
          e.preventDefault();
          openNotifDrawer(notifBtn);
          return;
        }
        if (!isAuthLayout && e.key === "d") {
          e.preventDefault();
          setDensity(nextDensityMode(state.density), true);
          return;
        }
        if (!isAuthLayout && e.key === "?") {
          e.preventDefault();
          openShortcutsDialog(shortcutsBtn);
          return;
        }
        if (state.session && (state.route === "/agent" || state.route === "/admin/tickets")) {
          if (e.key === "j") { e.preventDefault(); state.selectedTicketIdx = (state.selectedTicketIdx + 1) % TICKET_FIXTURES.length; renderCurrentRoute(); }
          else if (e.key === "k") { e.preventDefault(); state.selectedTicketIdx = (state.selectedTicketIdx + TICKET_FIXTURES.length - 1) % TICKET_FIXTURES.length; renderCurrentRoute(); }
          else if (e.key === "r") { e.preventDefault(); document.getElementById("copilot-draft-box")?.focus(); }
        }
      });

      // Follow the device while "System" is chosen, and synchronize theme, density, notifications & logout across browser tabs.
      ["(prefers-color-scheme: light)", "(prefers-contrast: more)"].forEach((query) => {
        window.matchMedia?.(query)?.addEventListener?.("change", () => {
          if (state.themeChoice === "system") applyChrome();
        });
      });
      if (authSyncChannel) {
        authSyncChannel.addEventListener("message", (ev) => {
          if (ev?.data?.type === "LOGOUT" && state.session) {
            clearAuthenticatedSession({ reason: "other_tab", broadcast: false });
          }
        });
      }
      window.addEventListener("storage", (e) => {
        if (e.key === THEME_STORAGE_KEY) {
          state.themeChoice = VALID_THEMES.includes(e.newValue) ? e.newValue : "system";
          applyChrome();
          return;
        }
        if (e.key === DENSITY_STORAGE_KEY) {
          state.density = normalizeDensity(e.newValue);
          applyChrome();
          return;
        }
        if (e.key === NOTIF_STORAGE_KEY) {
          const syncedNotifs = readNotifState();
          state.notifReadIds = syncedNotifs.readIds;
          state.notifArchivedIds = syncedNotifs.archivedIds;
          updateNotificationBadge();
          if (notifBackdrop?.classList.contains("open")) renderNotificationDrawer();
          return;
        }
        if (e.key === null || e.key === AUTH_SESSION_STORAGE_KEY) {
          if (!e.newValue && state.session) {
            clearAuthenticatedSession({ reason: "other_tab", broadcast: false });
          } else if (e.key === AUTH_SESSION_STORAGE_KEY && e.newValue && !state.session) {
            const nextSess = readStoredSession();
            if (nextSess) {
              state.session = nextSess;
              state.role = nextSess.role;
              const landing = ROLE_META[nextSess.role]?.landing || "/admin";
              if (state.route === "/signin" || state.route === "/signup") {
                navigateTo(landing);
              } else {
                renderCurrentRoute();
              }
            }
          }
        }
      });

      function syncOpsKeyboardInset() {
        const vv = window.visualViewport;
        if (!vv) {
          document.documentElement.style.setProperty("--keyboard-inset", "0px");
          return;
        }
        const inset = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
        document.documentElement.style.setProperty("--keyboard-inset", inset + "px");
      }
      if (window.visualViewport) {
        window.visualViewport.addEventListener("resize", syncOpsKeyboardInset);
        window.visualViewport.addEventListener("scroll", syncOpsKeyboardInset);
        syncOpsKeyboardInset();
      }

      function syncTopbarActualHeight() {
        const bar = document.getElementById("call-console-bar");
        if (!bar) return;
        const pos = window.getComputedStyle?.(bar).position;
        if (pos !== "sticky" && pos !== "fixed") {
          document.documentElement.style.setProperty("--ops-topbar-actual-h", "0px");
          return;
        }
        const h = Math.round(bar.getBoundingClientRect().height);
        if (h > 0) document.documentElement.style.setProperty("--ops-topbar-actual-h", h + "px");
      }
      if (typeof window.ResizeObserver === "function") {
        const bar = document.getElementById("call-console-bar");
        if (bar) new ResizeObserver(syncTopbarActualHeight).observe(bar);
      }
      syncTopbarActualHeight();
      renderCurrentRoute();
    })();
  `)}</script>
</body>
</html>`;
  return rawHtml;
}
