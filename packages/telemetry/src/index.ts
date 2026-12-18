/**
 * Performance budget and OpenTelemetry W3C traceparent helpers (Sections 9.5, 13, 14.3).
 */

export const PERFORMANCE_BUDGETS = {
  maxFirstLoadJsGzipKb: 150,
  targetFirstLoadJsGzipKb: 120,
  maxLcpMs: 2500,
  maxInpMs: 200,
  maxCls: 0.1,
  maxWebTtftP95Ms: 1500,
} as const;

export interface WebVitalsSample {
  readonly firstLoadJsGzipKb: number;
  readonly lcpMs: number;
  readonly inpMs: number;
  readonly cls: number;
  readonly webTtftP95Ms?: number;
}

/**
 * Check Web Vitals and first-load JS gzip size against Section 9.5 low-bandwidth budgets.
 */
export function checkPerformanceBudgets(sample: WebVitalsSample): {
  readonly passed: boolean;
  readonly violations: string[];
} {
  const violations: string[] = [];
  if (
    !Number.isFinite(sample.firstLoadJsGzipKb) ||
    sample.firstLoadJsGzipKb < 0 ||
    sample.firstLoadJsGzipKb > PERFORMANCE_BUDGETS.maxFirstLoadJsGzipKb
  ) {
    violations.push(
      `firstLoadJsGzipKb ${sample.firstLoadJsGzipKb} > ${PERFORMANCE_BUDGETS.maxFirstLoadJsGzipKb}`,
    );
  }
  if (
    !Number.isFinite(sample.lcpMs) ||
    sample.lcpMs < 0 ||
    sample.lcpMs > PERFORMANCE_BUDGETS.maxLcpMs
  ) {
    violations.push(`lcpMs ${sample.lcpMs} > ${PERFORMANCE_BUDGETS.maxLcpMs}`);
  }
  if (
    !Number.isFinite(sample.inpMs) ||
    sample.inpMs < 0 ||
    sample.inpMs > PERFORMANCE_BUDGETS.maxInpMs
  ) {
    violations.push(`inpMs ${sample.inpMs} > ${PERFORMANCE_BUDGETS.maxInpMs}`);
  }
  if (!Number.isFinite(sample.cls) || sample.cls < 0 || sample.cls > PERFORMANCE_BUDGETS.maxCls) {
    violations.push(`cls ${sample.cls} > ${PERFORMANCE_BUDGETS.maxCls}`);
  }
  if (
    sample.webTtftP95Ms !== undefined &&
    (!Number.isFinite(sample.webTtftP95Ms) ||
      sample.webTtftP95Ms < 0 ||
      sample.webTtftP95Ms > PERFORMANCE_BUDGETS.maxWebTtftP95Ms)
  ) {
    violations.push(`webTtftP95Ms ${sample.webTtftP95Ms} > ${PERFORMANCE_BUDGETS.maxWebTtftP95Ms}`);
  }
  return {
    passed: violations.length === 0,
    violations,
  };
}

const W3C_TRACEPARENT_PATTERN = /^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$/;

/**
 * Validate a W3C Trace Context `traceparent` header (`00-<32hex>-<16hex>-<2hex>`).
 */
export function isValidW3cTraceparent(candidate: string): boolean {
  const m = W3C_TRACEPARENT_PATTERN.exec(candidate.trim().toLowerCase());
  if (!m) {
    return false;
  }
  return m[1] !== "0".repeat(32) && m[2] !== "0".repeat(16);
}

/**
 * Reuse an existing valid W3C `traceparent` or generate a fresh cryptographic `traceparent` in the browser.
 */
export function createBrowserTraceparent(existing?: string): string {
  if (existing && isValidW3cTraceparent(existing)) {
    return existing.trim().toLowerCase();
  }
  const bytes = new Uint8Array(24);
  globalThis.crypto.getRandomValues(bytes);
  const hex = Array.from(bytes)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  return `00-${hex.slice(0, 32)}-${hex.slice(32, 48)}-01`;
}

export interface WebVitalBeaconMetric {
  readonly name: "LCP" | "INP" | "CLS" | "FCP" | "TTFB";
  readonly value: number;
  readonly rating: "good" | "needs-improvement" | "poor";
  readonly route?: string;
  readonly navigation_type?: string;
}

export interface ClientErrorBeaconPayload {
  readonly kind: "error" | "unhandledrejection" | "boundary" | "global-boundary";
  readonly route: string;
  readonly name?: string;
  readonly digest?: string;
  readonly source?: string;
}

/**
 * Send anonymous Core Web Vitals beacons to `/v1/telemetry/vitals` matching `WebVitalsBatch`.
 */
export function sendWebVitalsBeacon(
  endpoint: string,
  metrics: readonly WebVitalBeaconMetric[],
  sender?: (url: string, body: string) => boolean,
): boolean {
  if (metrics.length === 0) {
    return false;
  }
  const bounded = metrics.slice(0, 20).map((m) => ({
    name: m.name,
    value: m.value,
    rating: m.rating,
    ...(m.route !== undefined ? { route: m.route.slice(0, 200) } : {}),
    ...(m.navigation_type !== undefined ? { navigation_type: m.navigation_type.slice(0, 32) } : {}),
  }));
  const body = JSON.stringify({ metrics: bounded });
  if (sender) {
    return sender(endpoint, body);
  }
  if (
    typeof globalThis.navigator !== "undefined" &&
    typeof globalThis.navigator.sendBeacon === "function"
  ) {
    return globalThis.navigator.sendBeacon(
      endpoint,
      new Blob([body], { type: "application/json" }),
    );
  }
  return false;
}

/**
 * Send message-free anonymous client error telemetry to `/v1/telemetry/errors` matching `ClientError`.
 */
export function sendClientErrorBeacon(
  endpoint: string,
  report: ClientErrorBeaconPayload,
  sender?: (url: string, body: string) => boolean,
): boolean {
  const body = JSON.stringify({
    kind: report.kind,
    route: report.route.slice(0, 200),
    ...(report.name !== undefined ? { name: report.name.slice(0, 80) } : {}),
    ...(report.digest !== undefined ? { digest: report.digest.slice(0, 64) } : {}),
    ...(report.source !== undefined ? { source: report.source.slice(0, 200) } : {}),
  });
  if (sender) {
    return sender(endpoint, body);
  }
  if (
    typeof globalThis.navigator !== "undefined" &&
    typeof globalThis.navigator.sendBeacon === "function"
  ) {
    return globalThis.navigator.sendBeacon(
      endpoint,
      new Blob([body], { type: "application/json" }),
    );
  }
  return false;
}
