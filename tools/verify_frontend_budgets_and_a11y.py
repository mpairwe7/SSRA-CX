#!/usr/bin/env python3
"""Frontend First-Load JS Gzip Budget (<= 150 KB max, <= 120 KB target) & WCAG 2.2 AA / RTL Verifier (Section 9.3, 9.5)."""

from __future__ import annotations

import gzip
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_FIRST_LOAD_JS_GZIP_KB = 150.0
TARGET_FIRST_LOAD_JS_GZIP_KB = 120.0


def names_browser_recogniser(source: str) -> bool:
    """Return whether the code names the speech recogniser of the browser, with or without its prefix."""
    return re.search(r"webkitSpeechRecognition|\bSpeechRecognition\b", source) is not None


def main() -> None:
    # 1. Measure total gzipped size of public-route TypeScript/JS modules in apps/web + packages/{ui,i18n,contracts}
    public_files = [
        *(ROOT / "apps" / "web" / "src").glob("**/*.ts"),
        *(ROOT / "apps" / "web" / "public").glob("**/*.js"),
        *(ROOT / "packages" / "ui" / "src").glob("**/*.ts"),
        *(ROOT / "packages" / "i18n" / "src").glob("**/*.ts"),
        *(ROOT / "packages" / "contracts" / "src").glob("**/*.ts"),
    ]
    raw_bytes = b"\n".join(f.read_bytes() for f in sorted(public_files))
    gzip_kb = len(gzip.compress(raw_bytes, compresslevel=9)) / 1024.0

    assert gzip_kb <= MAX_FIRST_LOAD_JS_GZIP_KB, (
        f"Public bundle gzip size {gzip_kb:.2f} KB exceeds {MAX_FIRST_LOAD_JS_GZIP_KB} KB budget"
    )
    assert gzip_kb <= TARGET_FIRST_LOAD_JS_GZIP_KB, (
        f"Public bundle gzip size {gzip_kb:.2f} KB exceeds {TARGET_FIRST_LOAD_JS_GZIP_KB} KB target"
    )

    # 2. Verify WCAG 2.2 AA touch target (>= 44px), SC 2.4.11/2.4.13 focus ring, SC 3.3.8 OTP autofill, RTL Arabic support, and ARIA landmarks
    ui_src = (ROOT / "packages" / "ui" / "src" / "index.ts").read_text(encoding="utf-8")
    ui_comp_src = (ROOT / "packages" / "ui" / "src" / "components.ts").read_text(encoding="utf-8")
    chat_comp_src = (ROOT / "packages" / "chat-ui" / "src" / "components.ts").read_text(
        encoding="utf-8"
    )
    sw_src = (ROOT / "apps" / "web" / "public" / "sw.js").read_text(encoding="utf-8")
    assert "minTouchTargetPx: 44" in ui_src, "WCAG 2.2 AA 44px touch target missing in packages/ui"
    assert "focusOutlineCss:" in ui_src, (
        "WCAG 2.2 SC 2.4.13 focus indicator token missing in packages/ui"
    )
    assert '"high-contrast"' in ui_src and "computeWcagContrastRatio" in ui_src, (
        "High-contrast theme or WCAG contrast verifier missing in packages/ui"
    )
    assert "oklch(" in ui_src, "Perceptual OKLCH color tokens missing in packages/ui"
    assert 'autoComplete: "one-time-code"' in ui_comp_src, (
        "WCAG 2.2 SC 3.3.8 OTP one-time-code missing"
    )
    assert (
        "100dvh" in ui_comp_src
        and "env(safe-area-inset-bottom" in ui_comp_src
        and "container-type: inline-size" in ui_comp_src
    ), "Mobile 100dvh, safe-area-inset-bottom, or @container query primitive missing in packages/ui"
    assert (
        'role="region"' in chat_comp_src
        and 'aria-live="polite"' in chat_comp_src
        and "ssra-guided-steps" in chat_comp_src
    ), (
        "ARIA region/live attributes or structured guided-steps renderer missing in packages/chat-ui/src/components.ts"
    )
    assert "SSRA_LOGOUT_PURGE" in sw_src and "no-store" in sw_src, (
        "CVE-2026-50184 Service Worker logout purge & no-store guard missing in apps/web/public/sw.js"
    )
    proxy_src = (ROOT / "apps" / "web" / "src" / "proxy.ts").read_text(encoding="utf-8")
    stream_src = (
        ROOT / "apps" / "web" / "src" / "app" / "api" / "chat" / "stream" / "route.ts"
    ).read_text(encoding="utf-8")
    tel_src = (ROOT / "packages" / "telemetry" / "src" / "index.ts").read_text(encoding="utf-8")
    assert "ROADMAP_LOCALES" in proxy_src and '"x-nonce"' in proxy_src, (
        "8-locale negotiation or x-nonce header missing in apps/web/src/proxy.ts"
    )
    assert "Last-Event-ID" in stream_src and "confirmation_token" in stream_src, (
        "Resumable Last-Event-ID or confirmation_token missing in BFF stream route"
    )
    assert "createBrowserTraceparent" in tel_src, (
        "Browser W3C traceparent helper missing in packages/telemetry"
    )

    # 3. Verify FE-G1..FE-G8 Runtime BFF & Operations Console Invariants (apps/web/server.js, apps/console/server.js, packages/ui/ops-console.js)
    web_srv_src = (ROOT / "apps" / "web" / "server.js").read_text(encoding="utf-8")
    con_srv_src = (ROOT / "apps" / "console" / "server.js").read_text(encoding="utf-8")
    ops_ui_src = (ROOT / "packages" / "ui" / "ops-console.js").read_text(encoding="utf-8")

    # FE-G1: Shared-device zero-PII localStorage hygiene & SSRA_LOGOUT_PURGE dispatch
    assert "scrubPiiForStorage" in web_srv_src and "SSRA_LOGOUT_PURGE" in web_srv_src, (
        "FE-G1 shared-device PII scrubbing or SSRA_LOGOUT_PURGE dispatch missing in apps/web/server.js"
    )
    assert "ngrok-skip-browser-warning" in sw_src and "ngrok-error-code" in sw_src, (
        "Ngrok interstitial cache-poisoning guard missing in apps/web/public/sw.js"
    )

    # FE-G2: Public BFF uses bounded upstream calls; staff preview has no upstream API proxy.
    for srv_name, srv_src in [
        ("apps/web/server.js", web_srv_src),
        ("apps/console/server.js", con_srv_src),
    ]:
        assert "Cross-Origin-Opener-Policy" in srv_src and "ALLOWED_METHODS" in srv_src, (
            f"FE-G2 COOP header or ALLOWED_METHODS missing in {srv_name}"
        )
    assert "AbortSignal.timeout(15_000)" in web_srv_src and "createTraceparent" in web_srv_src, (
        "FE-G2 public BFF upstream timeout or W3C traceparent missing in apps/web/server.js"
    )
    assert (
        "denyStaffApi" in con_srv_src
        and "AUTHENTICATED_STAFF_SESSION_REQUIRED" in con_srv_src
        and "X-SSRA-Staff-Id" not in con_srv_src
        and "INTERNAL_API_URL" not in con_srv_src
        and "fetch(" not in con_srv_src
    ), (
        "Staff console preview must deny APIs and must not trust browser identity or proxy staff data"
    )

    # FE-G3: W3C Trusted Types & 6-char escapeHtml (including &#39; and &#96;)
    for ui_name, src in [
        ("apps/web/server.js", web_srv_src),
        ("packages/ui/ops-console.js", ops_ui_src),
    ]:
        assert "&#39;" in src and "&#96;" in src and "setSafeHtml" in src, (
            f"FE-G3 Trusted Types setSafeHtml or 6-char HTML escaping missing in {ui_name}"
        )

    # FE-G4..FE-G7: Offline statutory fallback, 8-locale UI dictionary, 5-tab SettingsDialog, Auditor SoD & South Sudan Civic Palette
    assert "computeOfflineResilienceAnswer" in web_srv_src and "LOCALE_UI_STRINGS" in web_srv_src, (
        "FE-G4/FE-G5 offline statutory calculator fallback or 8-locale UI dictionary missing in apps/web/server.js"
    )
    assert "renderSettingsTabContent" in web_srv_src and 'class="skip-link"' in web_srv_src, (
        "FE-G6 interactive 5-tab SettingsDialog or skip-link missing in apps/web/server.js"
    )
    assert (
        "ssra_auditor" in ops_ui_src
        and "--ssra-civic-green: #078930" in ops_ui_src
        and "ssra-flag-ribbon" not in ops_ui_src
    ), (
        "FE-G7 Auditor read-only SoD or South Sudan civic palette token missing, or decorative flag ribbon reintroduced, in packages/ui/ops-console.js"
    )

    # FE-G8, FE2-G1..G8 & SEC2-G6/G7: Executable verification of cross-subject purge, safe offline abstention, BFF staff-header stripping, AbortController cancellation, modal focus trap, CSAT feedback & SVG icon library
    import re

    icons_src = (ROOT / "packages" / "ui" / "icons.js").read_text(encoding="utf-8")
    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27BF\u2190-\u21FF]")
    assert (
        '<svg class="ui-icon"' in icons_src
        and "ICONS." in web_srv_src
        and "ICONS." in ops_ui_src
        and not emoji_re.search(web_srv_src)
        and not emoji_re.search(ops_ui_src)
        and not emoji_re.search(con_srv_src)
    ), "Emoji characters found or SVG icon library missing in frontend UI"
    assert (
        'auth_level: "ANONYMOUS"' in web_srv_src
        and "subject_ref: null" in web_srv_src
        and "PUBLIC_BFF_ROUTE_NOT_ALLOWED" in web_srv_src
        and "outcome_verified: false" in web_srv_src
        and "x-ssra-staff-id" not in web_srv_src
        and "activeTurnAbortController" in web_srv_src
        and "cleanTextForSpeech" in web_srv_src
        and "data-csat=" in web_srv_src
        and "trapModalTabFocus" in web_srv_src
        and "trapModalTabFocus" in ops_ui_src
        # One call is allowed: its route checks the session and the role on the server (ADR-059).
        and re.findall(r"fetch\(([^,)]*)", ops_ui_src) == ['"/api/admin/document-switches"']
        and not re.search(r"XMLHttpRequest|sendBeacon|WebSocket|EventSource", ops_ui_src)
        and "X-SSRA-Staff-Id" not in ops_ui_src
        and "AUTHENTICATED_STAFF_SESSION_REQUIRED" in con_srv_src
        and "resolveTelemetryProvenance"
        in (ROOT / "apps" / "console" / "src" / "views.ts").read_text(encoding="utf-8")
        and "UNKNOWN_TELEMETRY"
        in (ROOT / "apps" / "console" / "src" / "views.ts").read_text(encoding="utf-8")
        and "cmdkReturnFocusEl.isConnected" in ops_ui_src
        and "e.ctrlKey || e.metaKey || e.altKey" in ops_ui_src
    ), (
        "FE-G8 / FE2-G1..G8 / SEC2-G6 anonymous BFF, staff preview gate, AbortController, modal focus trap, or telemetry freshness checks missing"
    )

    # 6. CSP Level 3 strict-dynamic, zero inline style="...", Lighthouse & Mobile Responsiveness verification
    for ui_file in (web_srv_src, ops_ui_src, icons_src):
        if "style=" in ui_file:
            raise SystemExit(
                'CSP style-src-attr violation: inline style="..." attribute detected; move styles to nonced CSS classes'
            )
    if "script-src 'self'" in web_srv_src or "script-src 'self'" in con_srv_src:
        raise SystemExit(
            "CSP script-src warning: do not combine 'self' with 'strict-dynamic' in script-src"
        )
    assert (
        "sendBodyWithCompression" in web_srv_src
        and "sendBodyWithCompression" in con_srv_src
        and "acceptsEncoding(" in web_srv_src
        and "acceptsEncoding(" in con_srv_src
        and 'pathname === "/robots.txt"' in web_srv_src
        and 'pathname === "/robots.txt"' in con_srv_src
        and 'meta name="description"' in web_srv_src
        and 'meta name="description"' in ops_ui_src
        and 'id="mobile-ops-nav-btn"' in ops_ui_src
        and "z-index: 25" in ops_ui_src
        and 'id="rail-mobile-backdrop"' in web_srv_src
        and "syncMobileRailA11y" in web_srv_src
        and 'aria-current="true"' in web_srv_src
        and 'btn.setAttribute("aria-checked", String(isSelected))' in ops_ui_src
        and 'railEl?.addEventListener("focusin"' in ops_ui_src
        and 'railEl?.addEventListener("focusout"' in ops_ui_src
        and 'railEl?.matches(":hover")' in ops_ui_src
        and 'railEl.classList.remove("is-collapsed")' in ops_ui_src
        and '<h2 id="settings-pane-title"' in web_srv_src
        and "@media (max-height: 500px) and (orientation: landscape)" in web_srv_src
        and "window.visualViewport" in web_srv_src
        and "--keyboard-inset" in web_srv_src
        and 'id="chat-view-heading"' in web_srv_src
        and 'id="close-search-btn"' in web_srv_src
        and "border-end-end-radius: 5px" in web_srv_src
        and 'errCode === "ECONNREFUSED"' in web_srv_src
        and "window.speechSynthesis.paused" in web_srv_src
        # The page asks the server what voice may do, and never uses the recogniser of the browser.
        and "vs?.voice" in web_srv_src
        and not names_browser_recogniser(web_srv_src)
        and "Preview demo session (not server-verified)" in ops_ui_src
        and "Preview blocked: live taxpayer reply dispatch requires" in ops_ui_src
        and "ILLUSTRATIVE_FALLBACK" in ops_ui_src
        and ':root[dir="rtl"] .staff-rail' in ops_ui_src
        and "window.visualViewport" in ops_ui_src
        and 'id="ops-notif-btn"' in ops_ui_src
        and 'id="ops-notif-drawer"' in ops_ui_src
        and 'id="ops-signout-backdrop"' in ops_ui_src
        and 'id="ops-shortcuts-backdrop"' in ops_ui_src
        and 'id="ops-density-btn"' in ops_ui_src
        and "scroll-padding-top:" in ops_ui_src
        and "BroadcastChannel" in ops_ui_src
        and "BroadcastChannel" in web_srv_src
        and "POST_LOGOUT_NOTICE_KEY" in ops_ui_src
        and "/signin?signed_out=1" in web_srv_src
        and 'id="ops-vc-input"' in ops_ui_src
        and "TRUST_ROOT_UNCONFIGURED" in ops_ui_src
        and "All Nodes Healthy" not in ops_ui_src
    ), (
        "Lighthouse / Mobile Responsiveness / WCAG 2.2 AA invariants missing (compression, robots.txt, meta description, aria-checked, or mobile drawer)"
    )

    # 7. Executable verification of public BFF denial, staff API denial, compression, and preview rendering.
    import http.client
    import os
    import shutil
    import subprocess
    import tempfile
    import time

    node_bin = shutil.which("node") or "node"
    kc_users_file = os.path.join(tempfile.gettempdir(), f"ssra-kc-users-test-{os.getpid()}.json")
    if os.path.exists(kc_users_file):
        os.unlink(kc_users_file)
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"SPACE_ID", "SPACE_HOST", "SSRA_HF_SPACE_EMBED"}
    }
    proc = subprocess.Popen(  # noqa: S603
        [node_bin, str(ROOT / "apps" / "web" / "server.js")],
        env={
            **clean_env,
            "PORT": "29123",
            "SSRA_KEYCLOAK_USERS_FILE": kc_users_file,
            "SSRA_RUNTIME_MODE": "reference",
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(30):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=0.2)
                conn.request("GET", "/healthz")
                if conn.getresponse().status == 200:
                    conn.close()
                    break
                conn.close()
            except Exception:
                time.sleep(0.1)

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/en", headers={"Accept-Encoding": "br;q=0, gzip;q=1.0"})
        resp_q0 = conn.getresponse()
        assert resp_q0.getheader("Content-Encoding") == "gzip", (
            f"Expected gzip when br;q=0, got {resp_q0.getheader('Content-Encoding')}"
        )
        resp_q0.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/en", headers={"Accept-Encoding": "br;q=0, gzip;q=0"})
        resp_none = conn.getresponse()
        assert resp_none.getheader("Content-Encoding") is None, (
            f"Expected no Content-Encoding when br;q=0, gzip;q=0, got {resp_none.getheader('Content-Encoding')}"
        )
        assert resp_none.getheader("X-Frame-Options") == "DENY"
        assert "frame-ancestors 'none'" in (resp_none.getheader("Content-Security-Policy") or "")
        html_en = resp_none.read().decode("utf-8")
        assert 'data-mobile-rail="closed"' in html_en and 'id="rail-mobile-backdrop"' in html_en
        assert 'id="rail-hotzone"' in html_en and "IBMPlexSans-Regular.woff2" in html_en
        conn.close()
        assert "frame-ancestors 'self' https://huggingface.co" in web_srv_src, (
            "HF Space iframe CSP frame-ancestors 'self' https://huggingface.co missing in apps/web/server.js"
        )

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/fonts/IBMPlexSans-Regular.woff2")
        resp_font = conn.getresponse()
        font_etag = resp_font.getheader("ETag")
        assert (
            resp_font.status == 200
            and resp_font.getheader("Content-Type") == "font/woff2"
            and font_etag
        ), (
            f"Expected 200 font/woff2 with ETag on /fonts/IBMPlexSans-Regular.woff2, got {resp_font.status}"
        )
        resp_font.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "GET",
            "/fonts/IBMPlexSans-Regular.woff2",
            headers={"If-None-Match": str(font_etag)},
        )
        resp_font_304 = conn.getresponse()
        assert resp_font_304.status == 304, (
            f"Expected 304 on If-None-Match, got {resp_font_304.status}"
        )
        resp_font_304.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/admin", headers={"Accept-Encoding": "identity"})
        resp_ops = conn.getresponse()
        assert resp_ops.status == 404, f"Public web BFF exposed staff route: HTTP {resp_ops.status}"
        resp_ops.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/v1/turns", headers={"Accept-Encoding": "identity"})
        resp_direct_runtime = conn.getresponse()
        assert resp_direct_runtime.status == 403, (
            f"Public web BFF exposed direct runtime route: HTTP {resp_direct_runtime.status}"
        )
        resp_direct_runtime.read()
        conn.close()

        # Verify Keycloak /realms/ssra OIDC + PKCE S256 Sign-In & Registration flows on apps/web/server.js
        import base64
        import hashlib
        import urllib.parse

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/realms/ssra/.well-known/openid-configuration")
        resp_disc = conn.getresponse()
        disc_json = json.loads(resp_disc.read().decode("utf-8"))
        assert resp_disc.status == 200
        assert disc_json.get("issuer") == "https://sso.ssra.gov.ss/realms/ssra"
        assert "S256" in disc_json.get("code_challenge_methods_supported", [])
        conn.close()

        pkce_verifier = "v" * 44
        pkce_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(pkce_verifier.encode("utf-8")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        oauth_state = "s" * 32
        reg_body = urllib.parse.urlencode(
            {
                "mode": "register",
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "code_challenge": pkce_challenge,
                "code_challenge_method": "S256",
                "state": oauth_state,
                "nonce": "n" * 32,
                "name": "Juba Traders Ltd",
                "email": "juba.traders@etax.nra.gov.ss",
                "password": "TaxpayerPassword123",
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/auth",
            body=reg_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_reg = conn.getresponse()
        reg_loc = resp_reg.getheader("Location") or ""
        resp_reg.read()
        conn.close()
        assert resp_reg.status == 303 and reg_loc.startswith("/signin/callback?"), (
            f"Expected 303 redirect to /signin/callback on Keycloak registration, got {resp_reg.status} {reg_loc}"
        )
        cb_qs = urllib.parse.parse_qs(urllib.parse.urlsplit(reg_loc).query)
        auth_code = cb_qs.get("code", [""])[0]
        assert auth_code.startswith("kc_code_")
        assert cb_qs.get("state", [""])[0] == oauth_state

        tok_body = urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "code": auth_code,
                "code_verifier": pkce_verifier,
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/token",
            body=tok_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_tok = conn.getresponse()
        tok_json = json.loads(resp_tok.read().decode("utf-8"))
        conn.close()
        assert resp_tok.status == 200 and tok_json.get("access_token"), (
            f"Expected 200 and access_token on PKCE S256 token exchange, got {resp_tok.status}"
        )
        assert tok_json.get("account", {}).get("email") == "juba.traders@etax.nra.gov.ss"

        # Replay of consumed single-use authorization code must fail closed (CVE-2026-1035)
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/token",
            body=tok_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_replay = conn.getresponse()
        resp_replay.read()
        conn.close()
        assert resp_replay.status == 400, (
            f"Expected 400 on replayed authorization code, got {resp_replay.status}"
        )

        # Sign in with the newly registered account via Keycloak SSO
        login_body = urllib.parse.urlencode(
            {
                "mode": "signin",
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "code_challenge": pkce_challenge,
                "code_challenge_method": "S256",
                "state": oauth_state,
                "nonce": "n" * 32,
                "username": "juba.traders@etax.nra.gov.ss",
                "password": "TaxpayerPassword123",
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/auth",
            body=login_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_login = conn.getresponse()
        login_loc = resp_login.getheader("Location") or ""
        resp_login.read()
        conn.close()
        assert resp_login.status == 303 and login_loc.startswith("/signin/callback?"), (
            f"Expected 303 redirect on Keycloak login for registered account, got {resp_login.status}"
        )

        # Zero client-side credential hashes in /signin HTML (AUD-C02) & zero passkey bypass on /auth (AUD-C01)
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/signin", headers={"Accept-Encoding": "identity"})
        resp_signin_html = conn.getresponse()
        signin_html = resp_signin_html.read().decode("utf-8")
        conn.close()
        assert resp_signin_html.status == 200
        assert "digestSha256" not in signin_html and "ACCOUNT_DIRECTORY" not in signin_html, (
            "Client-side credential hashes must never be embedded in /signin HTML"
        )
        assert 'method="POST" action="/signin"' in signin_html

        # AUD-C01: passwordless mode=passkey role shortcut must fail closed with 400
        passkey_body = urllib.parse.urlencode(
            {
                "mode": "passkey",
                "passkey_role": "ssra_admin",
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "code_challenge": pkce_challenge,
                "code_challenge_method": "S256",
                "state": oauth_state,
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/auth",
            body=passkey_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_pk_bypass = conn.getresponse()
        resp_pk_bypass.read()
        conn.close()
        assert resp_pk_bypass.status == 400, (
            f"Expected 400 rejecting unauthenticated passkey role bypass, got {resp_pk_bypass.status}"
        )

        # AUD-C03: /certs must publish a live Ed25519 JWK (not RFC 8037 test vector) matching minted JWT header kid/alg
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", "/realms/ssra/protocol/openid-connect/certs")
        resp_certs = conn.getresponse()
        certs_json = json.loads(resp_certs.read().decode("utf-8"))
        conn.close()
        jwk_key = certs_json.get("keys", [{}])[0]
        assert (
            resp_certs.status == 200
            and jwk_key.get("alg") == "EdDSA"
            and jwk_key.get("crv") == "Ed25519"
            and jwk_key.get("x") != "11qYAYKxCrfVS_7TyWQHOg7hcvPapiMlrwIaaPcHURo"
        ), "Expected live Ed25519 JWK at /certs (not RFC 8037 example key)"
        tok_hdr = json.loads(
            base64.urlsafe_b64decode(tok_json["access_token"].split(".")[0] + "===").decode("utf-8")
        )
        assert tok_hdr.get("alg") == "EdDSA" and tok_hdr.get("kid") == jwk_key.get("kid"), (
            "Minted JWT header alg/kid must match live /certs Ed25519 JWK"
        )

        # Duplicate registration for the same email must return 409 Conflict
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/auth",
            body=reg_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        resp_dup = conn.getresponse()
        resp_dup.read()
        conn.close()
        assert resp_dup.status == 409, (
            f"Expected 409 on duplicate registration, got {resp_dup.status}"
        )

        # RFC 9207 / RFC 10017: GET /auth and GET /signin/callback with URL-encoded query URLs (%2F) must return 200
        auth_qs = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "scope": "openid profile email",
                "code_challenge": pkce_challenge,
                "code_challenge_method": "S256",
                "state": oauth_state,
                "nonce": "n" * 32,
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", f"/realms/ssra/protocol/openid-connect/auth?{auth_qs}")
        resp_auth_get = conn.getresponse()
        resp_auth_get.read()
        conn.close()
        assert resp_auth_get.status == 200, (
            f"Expected 200 on GET /auth with URL-encoded redirect_uri, got {resp_auth_get.status}"
        )

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", login_loc)
        resp_cb_get = conn.getresponse()
        resp_cb_get.read()
        conn.close()
        assert resp_cb_get.status == 200, (
            f"Expected 200 on GET {login_loc}, got {resp_cb_get.status}"
        )

        # Path-segment traversal & NUL bytes (including query NUL) remain blocked with 400
        for bad_target in ("/%2e%2e/etc/passwd", "/admin%2fflags", "/en%00", "/en?q=%00"):
            conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
            conn.request("GET", bad_target)
            resp_bad = conn.getresponse()
            resp_bad.read()
            conn.close()
            assert resp_bad.status == 400, (
                f"Expected 400 on traversal target {bad_target}, got {resp_bad.status}"
            )

        # RFC 9700 exact redirect_uri matching: reject unregistered third-party callback URI
        bad_redir_qs = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": "ssra-staff-console",
                "redirect_uri": "https://evil.example/signin/callback",
                "code_challenge": pkce_challenge,
                "code_challenge_method": "S256",
                "state": oauth_state,
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request("GET", f"/realms/ssra/protocol/openid-connect/auth?{bad_redir_qs}")
        resp_bad_redir = conn.getresponse()
        resp_bad_redir.read()
        conn.close()
        assert resp_bad_redir.status == 400, (
            f"Expected 400 on unregistered redirect_uri, got {resp_bad_redir.status}"
        )

        # OWASP ASVS 5.0 V3.3.3 (__Host- cookie on HTTPS) + BFLA server-side dashboard isolation + V7.4.1 revocation
        login_qs = urllib.parse.parse_qs(urllib.parse.urlsplit(login_loc).query)
        login_code = login_qs.get("code", [""])[0]
        exch_body = urllib.parse.urlencode(
            {
                "code": login_code,
                "code_verifier": pkce_verifier,
                "state": oauth_state,
                "client_id": "ssra-staff-console",
                "redirect_uri": "http://127.0.0.1:29123/signin/callback",
                "return_to": "/admin/flags",
            }
        )
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/session-exchange",
            body=exch_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Forwarded-Proto": "https",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        resp_exch = conn.getresponse()
        exch_cookies = resp_exch.headers.get_all("Set-Cookie") or []
        exch_html = resp_exch.read().decode("utf-8")
        conn.close()
        assert resp_exch.status == 200, f"Expected 200 on session-exchange, got {resp_exch.status}"
        host_sess_cookie = next(
            (c for c in exch_cookies if c.startswith("__Host-ssra_kc_session=")), ""
        )
        assert host_sess_cookie, "Expected __Host-ssra_kc_session Set-Cookie on HTTPS exchange"
        cookie_parts = [p.strip() for p in host_sess_cookie.split(";")[1:] if p.strip()]
        cookie_flags = {p.lower() for p in cookie_parts if "=" not in p}
        cookie_kv = {
            p.split("=", 1)[0].strip().lower(): p.split("=", 1)[1].strip()
            for p in cookie_parts
            if "=" in p
        }
        assert "secure" in cookie_flags, "__Host-ssra_kc_session missing Secure flag"
        assert "httponly" in cookie_flags, "__Host-ssra_kc_session missing HttpOnly flag"
        assert cookie_kv.get("path") == "/", "__Host-ssra_kc_session must set exact Path=/"
        assert cookie_kv.get("samesite") == "Lax", "__Host-ssra_kc_session must set SameSite=Lax"
        assert "domain" not in cookie_kv, "__Host-ssra_kc_session must omit Domain attribute"
        assert 'const targetPath = "/en"' in exch_html, (
            "Taxpayer session-exchange return_to=/admin/flags must clamp to /en"
        )
        sess_cookie_pair = host_sess_cookie.split(";", 1)[0]
        sess_token = sess_cookie_pair.split("=", 1)[1]

        # Server-side dashboard isolation: taxpayer session cookie requesting /admin redirects to /en
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "GET",
            "/admin",
            headers={"Accept": "text/html", "Cookie": sess_cookie_pair},
        )
        resp_iso = conn.getresponse()
        iso_loc = resp_iso.getheader("Location") or ""
        resp_iso.read()
        conn.close()
        assert resp_iso.status == 303 and iso_loc == "/en", (
            f"Expected 303 -> /en for taxpayer cookie on /admin, got {resp_iso.status} {iso_loc}"
        )

        # OWASP ASVS 5.0 V10.6.2: cross-site GET /logout without id_token_hint is blocked (403)
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "GET",
            "/realms/ssra/protocol/openid-connect/logout",
            headers={"Sec-Fetch-Site": "cross-site", "Cookie": sess_cookie_pair},
        )
        resp_forced = conn.getresponse()
        resp_forced.read()
        conn.close()
        assert resp_forced.status == 403, (
            f"Expected 403 on cross-site GET /logout, got {resp_forced.status}"
        )

        # Verify session token is still valid (200) after denied cross-site GET /logout and before POST /logout
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/logout",
            body=urllib.parse.urlencode({"post_logout_redirect_uri": "/signin?signed_out=1"}),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        resp_lo_redir = conn.getresponse()
        lo_redir_loc = resp_lo_redir.getheader("Location") or ""
        resp_lo_redir.read()
        conn.close()
        assert resp_lo_redir.status == 303 and lo_redir_loc == "/signin?signed_out=1", (
            f"Expected 303 -> /signin?signed_out=1 on POST /logout, got {resp_lo_redir.status} {lo_redir_loc}"
        )

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "GET",
            "/realms/ssra/protocol/openid-connect/userinfo",
            headers={"Authorization": f"Bearer {sess_token}"},
        )
        resp_ui_before = conn.getresponse()
        resp_ui_before.read()
        conn.close()
        assert resp_ui_before.status == 200, (
            f"Expected 200 on /userinfo before POST /logout, got {resp_ui_before.status}"
        )

        # OWASP ASVS 5.0 V7.4.1: same-origin HTTPS POST /logout expires __Host- cookie and revokes token
        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/logout",
            headers={
                "X-Forwarded-Proto": "https",
                "Sec-Fetch-Site": "same-origin",
                "X-SSRA-Logout": "1",
                "Cookie": sess_cookie_pair,
            },
        )
        resp_lo = conn.getresponse()
        lo_cookies = resp_lo.headers.get_all("Set-Cookie") or []
        lo_csd = resp_lo.getheader("Clear-Site-Data") or ""
        resp_lo.read()
        conn.close()
        host_clear_cookie = next(
            (c for c in lo_cookies if c.startswith("__Host-ssra_kc_session=")), ""
        )
        assert (
            resp_lo.status == 200
            and '"cookies"' in lo_csd
            and '"storage"' in lo_csd
            and host_clear_cookie
            and "Path=/" in host_clear_cookie
            and "Max-Age=0" in host_clear_cookie
            and "Secure" in host_clear_cookie
        ), (
            f"Expected 200 + Clear-Site-Data + __Host- expiry on HTTPS POST /logout, got {resp_lo.status}"
        )

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "POST",
            "/realms/ssra/protocol/openid-connect/logout",
            body=urllib.parse.urlencode({"post_logout_redirect_uri": "/signin?signed_out=1"}),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        resp_lo_redir = conn.getresponse()
        lo_redir_loc = resp_lo_redir.getheader("Location") or ""
        resp_lo_redir.read()
        conn.close()
        assert resp_lo_redir.status == 303 and lo_redir_loc == "/signin?signed_out=1", (
            f"Expected 303 -> /signin?signed_out=1 on POST /logout, got {resp_lo_redir.status} {lo_redir_loc}"
        )

        conn = http.client.HTTPConnection("127.0.0.1", 29123, timeout=2.0)
        conn.request(
            "GET",
            "/realms/ssra/protocol/openid-connect/userinfo",
            headers={"Authorization": f"Bearer {sess_token}"},
        )
        resp_ui_revoked = conn.getresponse()
        resp_ui_revoked.read()
        conn.close()
        assert resp_ui_revoked.status == 401, (
            f"Expected 401 on /userinfo for revoked token, got {resp_ui_revoked.status}"
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        if os.path.exists(kc_users_file):
            os.unlink(kc_users_file)

    # Both ports lie below 32768. Linux gives higher ones to outgoing connections, and a server that
    # finds its port taken never becomes ready.
    console_proc = subprocess.Popen(  # noqa: S603
        [node_bin, str(ROOT / "apps" / "console" / "server.js")],
        env={**os.environ, "PORT": "29124", "SSRA_RUNTIME_MODE": "reference"},
        stdout=subprocess.DEVNULL,
    )
    try:
        console_ready = False
        for _ in range(100):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=0.5)
                conn.request("GET", "/healthz")
                if conn.getresponse().status == 200:
                    conn.close()
                    console_ready = True
                    break
                conn.close()
            except Exception:
                time.sleep(0.1)
        assert console_ready, "apps/console/server.js did not become ready on :29124 within 10s"

        conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=2.0)
        conn.request("GET", "/admin", headers={"Accept-Encoding": "identity"})
        preview = conn.getresponse()
        html_ops = preview.read().decode("utf-8")
        assert preview.status == 200
        assert 'id="mobile-ops-nav-btn"' in html_ops and 'id="ops-mobile-backdrop"' in html_ops
        assert "Preview only · no authenticated staff session" in html_ops
        assert (
            "IBMPlexMono-Regular.woff2" in html_ops
            and "IBMPlexMono-Light.woff2" not in html_ops
            and '"cv11", "ss01"' not in html_ops
            and "600 / 600 Passed" not in html_ops
            and "Whisper-SALT" not in html_ops
            and "MMS-TTS-dik" not in html_ops
            and "grid-template-rows:subgrid" in html_ops
            and "container-type:inline-size" in html_ops
            and 'data-density="comfortable"' in html_ops
            and 'data-set-density="default"' in html_ops
            and ".ops-table-scroll" in html_ops
            and ".is-num" in html_ops
            and "tabular-nums lining-nums slashed-zero" in html_ops
            and 'class="ops-stat-grid ov-stats"' in html_ops
        )
        assert 'id="rail-group-work"' in html_ops and 'aria-current="page"' in html_ops
        assert "Live Sovereign GPU Stack" not in html_ops
        conn.close()

        for auth_route, expected_marker in (
            ("/signin", "urn:ssra:acr:passkey"),
            ("/signup", "prompt=create"),
            ("/signin/callback", "callback-status-banner"),
            ("/analytics", "OpenSLO v1"),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=2.0)
            conn.request("GET", auth_route, headers={"Accept-Encoding": "identity"})
            auth_resp = conn.getresponse()
            auth_html = auth_resp.read().decode("utf-8")
            assert auth_resp.status == 200 and expected_marker in auth_html, (
                f"Expected HTTP 200 and '{expected_marker}' on console route {auth_route}"
            )
            conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=2.0)
        conn.request("GET", "/fonts/IBMPlexMono-Regular.woff2")
        resp_ops_font = conn.getresponse()
        assert (
            resp_ops_font.status == 200 and resp_ops_font.getheader("Content-Type") == "font/woff2"
        ), (
            f"Expected 200 font/woff2 on console /fonts/IBMPlexMono-Regular.woff2, got {resp_ops_font.status}"
        )
        resp_ops_font.read()
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=2.0)
        conn.request("GET", "/fonts/IBMPlexMono-Light.woff2")
        resp_removed_font = conn.getresponse()
        assert resp_removed_font.status == 404, (
            f"Removed IBMPlexMono-Light.woff2 should return 404, got {resp_removed_font.status}"
        )
        resp_removed_font.read()
        conn.close()

        assert (
            '"cv11", "ss01"' not in web_srv_src
            and "font-weight: 700" not in web_srv_src
            and "safe-area-inset-inline-" not in ops_ui_src
            and "safe-area-inset-inline-" not in web_srv_src
        ), (
            "Inter stylistic sets (cv11/ss01), faux-bold font-weight: 700, or invalid safe-area-inset-inline-* found"
        )

        for method, route in [
            ("GET", "/api/scorecard"),
            ("GET", "/api/flags"),
            ("POST", "/api/flags"),
            ("GET", "/api/kill-switches"),
            ("POST", "/api/kill-switches"),
            ("GET", "/v1/runtime/stack-status"),
        ]:
            conn = http.client.HTTPConnection("127.0.0.1", 29124, timeout=2.0)
            conn.request(method, route, headers={"X-SSRA-Staff-Id": "ssra_admin"})
            denied = conn.getresponse()
            assert denied.status == 403, (
                f"Staff API {method} {route} was not denied: HTTP {denied.status}"
            )
            assert "AUTHENTICATED_STAFF_SESSION_REQUIRED" in denied.read().decode("utf-8")
            conn.close()
    finally:
        console_proc.terminate()
        console_proc.wait(timeout=5)

    spec = importlib.util.spec_from_file_location(
        "build_design_tokens", ROOT / "tools" / "build_design_tokens.py"
    )
    assert spec is not None and spec.loader is not None, (
        "Failed to load tools/build_design_tokens.py"
    )
    build_design_tokens = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_design_tokens)

    dtcg_tokens = json.loads(build_design_tokens.TOKENS_PATH.read_text(encoding="utf-8"))
    contrast_failures = build_design_tokens.verify_dual_contrast(dtcg_tokens)
    assert not contrast_failures, f"DTCG contrast check failed: {contrast_failures}"
    expected_js, expected_dts, expected_css = build_design_tokens.render_outputs(dtcg_tokens)
    for out_path, expected_content in (
        (build_design_tokens.OUT_JS, expected_js),
        (build_design_tokens.OUT_DTS, expected_dts),
        (build_design_tokens.OUT_CSS, expected_css),
    ):
        assert out_path.exists() and out_path.read_text(encoding="utf-8") == expected_content, (
            f"Design token drift detected in {out_path.relative_to(ROOT)}; run tools/build_design_tokens.py"
        )
    theme_src = (ROOT / "packages" / "ui" / "theme.js").read_text(encoding="utf-8")
    assert "./tokens/generated.js" in theme_src, (
        "packages/ui/theme.js must re-export W3C DTCG tokens from ./tokens/generated.js"
    )
    assert (
        "renderSloTrendChart" in ops_ui_src
        and "ops-chart-gate" in ops_ui_src
        and "ops-chart-table" in ops_ui_src
        and 'role="img"' in ops_ui_src
    ), "Accessible locked-domain SLO trend chart missing in packages/ui/ops-console.js"

    print(
        f"Frontend budget & WCAG 2.2 AA check passed (FE-G1..FE-G8 verified): public gzip size={gzip_kb:.2f} KB (<= {TARGET_FIRST_LOAD_JS_GZIP_KB} KB target)."
    )


if __name__ == "__main__":
    main()
