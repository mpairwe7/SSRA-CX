---
status: Accepted (repository safety & analytics governance baseline)
date: 2026-12-20
decision-makers: SSRA Engineering, QA, Security, Design Systems
consulted: Forward Deployed Engineering, Data Privacy
---

# ADR-040: Enterprise Analytics Governance, Statistical Privacy Controls & W3C DTCG 2025.10 Design System

## Context and Problem Statement

High-stakes tax administration dashboards risk four failure modes when analytics and visual tokens are ad hoc:
1. **Misleading telemetry and automation bias (EU AI Act Art. 14(4)):** Conflating CI golden evaluation scores with live production telemetry, rounding `< 100%` pass rates up to `100.00%`, hiding small-`N` uncertainty, or silently swapping chart domains.
2. **Small-`N` taxpayer re-identification and differencing:** Exposing stratum counts `< k` or unguarded complementary cells in analytics exports enables inferring individuals in sparse regional or language cohorts; unsanitized CSV exports allow spreadsheet formula injection (CWE-1236).
3. **Token drift and contrast regressions:** Maintaining separate hex palettes across CSS templates, JavaScript theme maps, and documentation causes light/dark polarity failures and WCAG/APCA regressions.
4. **Unbounded in-memory operational state:** Growing feedback lists in process memory invites resource exhaustion during deadline peaks.

## Decision Drivers

- Keep live `/v1/analytics/{summary,insights,drift-monitors,cx-scorecard}` strictly fail-closed (`HTTP 503`, `OQ-013`) until an approved warehouse and freshness SLA exist.
- Enforce deterministic statistical privacy (`k`-anonymity with complementary suppression), exact Wilson 95% intervals, and CSV formula-injection neutralization at the domain layer.
- Maintain a single machine-readable W3C DTCG `2025.10` token source compiled into CSS, ESM, and `isolatedDeclarations`-clean TypeScript types, gated by dual WCAG 2.2 AA and signed APCA `0.0.98G-4g` checks.
- Provide audit-ready observability covering EU AI Act Art. 14(4) & Art. 72 human-override tracking (pending `OQ-013`), Qdrant backup/restore heartbeats, gateway spend ratios, speech-engine backend mix, Core Web Vitals by metric/route, and prompt-injection/security trends.

## Considered Options

1. **Ad hoc inline CSS and unguarded analytics helpers:** Fast initially, but guarantees palette drift, contrast bugs, rounded-up gate inflation, and sparse-cohort re-identification risk.
2. **External SaaS BI / CDN design tokens:** Violates sovereign in-country hosting, introduces external egress and CSP risk, and conflicts with `OQ-013` and low-bandwidth budgets (`<= 150 KB` gzip).
3. **Repository-native semantic metrics registry + deterministic privacy/stats domain module + W3C DTCG `2025.10` build gate (chosen):** Zero new runtime dependencies, reproducible offline CI enforcement, and strict alignment with `evals/rubrics/launch-gates.yaml`.

## Decision Outcome

Chosen option: **Option 3**.

- **Semantic Metrics Registry (`analytics/metrics-registry.yaml`):** Canonical definitions for launch gates and operational KPIs aligned with `evals/rubrics/launch-gates.yaml`, `Africa/Juba` time zone, `OQ-013` fail-closed posture, and `k_anonymity_min`.
- **Statistical Privacy & Audit-Pack Domain (`services/api/src/ssra_api/analytics_api/domain/privacy_and_stats.py`):** Deterministic `wilson_score_interval_95` (strict `int`, precision-scaled `Decimal` `max(64, 2*digits + 32)`, outward `ROUND_FLOOR`/`ROUND_CEILING` so finite `passes == total` never collapses to `1.0000`), `suppress_small_cells` (strict non-negative unique `(region, locale)` cells, primary `BELOW_K_THRESHOLD` plus iterative cross-margin & bipartite bridge-cell `COMPLEMENTARY_SUPPRESSION` across normalized `(region, locale)` margins; full LP/MILP non-negativity interval protection remains required before publishing raw row+column margins under `OQ-013`), and `build_hashed_audit_pack` with CWE-1236 NFKC/whitespace/BOM/control CSV formula-injection neutralization across text headers and cells (preserving native numeric values), delimiter-free single-line preamble metadata validation, `Decimal`-safe `allow_nan=False` canonical JSON, and SHA-256 content digests.
- **Warehouse Port & Bounded Feedback State (`infrastructure/ports.py`, `application/__init__.py`, `api/__init__.py`):** Typed `AnalyticsWarehousePort` backed by fail-closed `UnconfiguredAnalyticsWarehouseAdapter` (`503`, wired into `/v1/analytics/insights`), plus `threading.Lock`-protected LRU `OrderedDict` feedback storage (`MAX_FEEDBACK_ITEMS = 4096`, `SubmitFeedbackRequest` `max_length` caps) with idempotent deduplication.
- **Enterprise Observability Dashboard (`infra/observability/dashboards/ssra-cx-overview.json`):** 24-column Grafana layout with 13 panels backed strictly by exported Prometheus metrics and `recording-rules.yml`, truthfully flagging metrics pending `OQ-013` or a real runtime producer (human-override rate per EU AI Act Art. 14(4) & Art. 72, Qdrant backup/restore fields which currently default to `False`/`0.0`, audit-chain heartbeat, token cost/turn) alongside live availability, latency, faithfulness, Qdrant index freshness/drift, gateway spend, ASR/TTS backend mix, RUM Core Web Vitals by metric/route, and prompt-injection/security trends.
- **W3C DTCG `2025.10` Design System:** Single source of truth in `packages/ui/tokens/ssra-design-tokens.tokens.json`, compiled by `tools/build_design_tokens.py` with dual WCAG 2.2 AA + signed APCA `0.0.98G-4g` checks, accessible locked-domain `renderSloTrendChart` with gap splitting and data tables, and separate `/analytics` vs `/analytics/evaluation` routes.

## Consequences

- **Positive:** Eliminates palette/contrast drift, blocks small-`N` single-row, group-sum, and bridge-cell differencing as well as header/cell/metadata CSV formula injection in the export helper, prevents false-green `100%` rounding and unbadged preview KPIs, and caps feedback memory growth.
- **Negative / Trade-offs:** Requires running `tools/build_design_tokens.py` whenever tokens change (enforced by CI via `--check`), suppresses sparse cohort cells until cohort sizes meet `k_anonymity_min`, and still requires full LP/MILP interval protection plus live backup/restore producers before `OQ-013` closes.
- **Reversal Cost:** Low–Medium (purely additive governance files, zero runtime dependencies, backwards-compatible fail-closed `503` analytics APIs).
