# ADR-038: December 2026 MCP Protocol, OWASP MCP02/03/09 Supply-Chain Lockfile & FDE Domain Tool Suite

- **Status:** Accepted (repository safety & MCP baseline; live upstream integrations remain fail-closed pending `OQ-010`, `OQ-015`, `OQ-019`, `OQ-023`, `OQ-024`, `OQ-025`)
- **Date:** 2026-12-18
- **Deciders:** SSRA Forward Deployed Engineering, SecOps, Architecture & ICT
- **Tags:** `mcp`, `mcp-2026-07-28`, `elicitation`, `tasks`, `owasp-mcp`, `supply-chain`, `fde`, `agentgateway`
- Amended by ADR-048

---

## Context and Problem Statement

Following the ADR-037 FDE operational resilience suite (offline W3C VC 2.0 verification, Nimule E-Permit / MoFP 3-month Letter of No Objection, BoSS TSA bank reconciliation, OECD Tax Administration 3.0 B2B e-Invoice/e-Audit ports, and durable persistence), a December 2026 FDE MCP architecture audit identified three remaining gaps across `libs/ssra_mcp/`, `agentgateway`, and `mcp-servers/*`:

1. **Protocol & State Gaps in `libs/ssra_mcp`:**
   - `StatelessMcpServer` lacked December 2026 **Form-Mode MCP Elicitation (`elicitation/create`)** bound to SSRA's closed Generative UI registry (`ConfirmActionSheet` / `CalculatorForm`) with flat-primitive JSON Schema 2020-12 enforcement.
   - `io.modelcontextprotocol/tasks` tracked only 3 states (`WORKING` / `INPUT_REQUIRED` / `CANCELLED`) in process-local memory dicts and lacked high-entropy capability task IDs, full 5-state lifecycle (`working`, `input_required`, `completed`, `failed`, `cancelled`) with terminal-state locks, and a restart-safe pluggable persistence store for tasks and idempotency records.
   - `ProvenanceEnvelope` and HTTP `/mcp` error paths did not carry explicit retryability or degraded-mode markers (`retryable`, `retry_after_seconds`, `stale_as_of`, `degraded_mode`, `Retry-After` on `429`/`503`).
2. **OWASP MCP02 / MCP03 / MCP09 Tool-Hash Supply-Chain Drift Gap:**
   - `GovernedMcpGatewayClient` pinned tool `description_sha256` at process startup only, without pinning `input_schema_sha256` / `output_schema_sha256` / `combined_sha256` against an immutable repository lockfile (`infra/gateway/mcp-tool-hashes.lock.json`) verified at startup, `tools/list`, `tools/call`, and CI.
3. **FDE Operational Capabilities Not Exposed as Governed MCP Tools:**
   - The ADR-037 offline W3C VC 2.0 verifier, Nimule E-Permit / MoFP 3-month Letter of No Objection port, BoSS/TSA receipt reconciliation port, B2B e-Invoice validator, e-Audit status port, and illegal-checkpoint escalation flow were available only in Python library/field-officer modules rather than as schema-validated MCP tools routed through `agentgateway`.

---

## Decision Drivers

- **Keep the 11-server MCP topology unchanged (`infra/gateway/routes.yaml`):** Mount the 8 new domain tools onto the existing 5 domain servers (`tcc`, `customs`, `payments-info`, `tax-facts`, `official-channels`) to keep gateway routing, container ports, and operational footprint minimal.
- **Preserve all 33 existing risk-tier assignments in `ai/policies/risk-tiers.yaml`:** Only append canonical risk tiers for the 8 new tools (`5 T0`, `2 T1`, `1 T2`; zero `T4` tools), governed explicitly by this ADR.
- **Fail closed in production (`AGENTS.md` Invariants #2 & #11):** Every tool backed by an unconfirmed upstream API (`OQ-010`, `OQ-023`, `OQ-024`, `OQ-025`) or unconfigured trust root (`OQ-019`) must fail closed (`503 UPSTREAM_UNAVAILABLE` or `TRUST_ROOT_UNCONFIGURED`) unless explicitly configured or running in `SSRA_RUNTIME_MODE=reference`.
- **Zero new external runtime dependencies:** Use Python stdlib `sqlite3` (WAL mode), existing `pydantic`, `jsonschema`, `ssra-adapters`, and `ssra-security`.

---

## Decision Outcome

Adopted a 4-phase MCP hardening and domain expansion:

1. **Phase 1 — MCP 2026 Protocol Core (`libs/ssra_mcp/`):**
   - Added `libs/ssra_mcp/src/ssra_mcp/elicitation.py`: Form-Mode `elicitation/create` request/response models and validator enforcing flat-primitive JSON Schema 2020-12 (`additionalProperties: false`), NUL-byte rejection, and closed UI binding (`ConfirmActionSheet` | `CalculatorForm`). A form has at most 64 properties, `pattern` is not an allowed keyword, and no regular expression is taken from a request.
   - Added `libs/ssra_mcp/src/ssra_mcp/stores.py`: typed `McpTaskStore` and `McpIdempotencyStore` protocols with thread-safe `InMemory*` defaults and a zero-dependency restart-safe WAL-mode `SqliteMcpStateStore`.
   - Upgraded `StatelessMcpServer` in `libs/ssra_mcp/src/ssra_mcp/server_base.py`: 5-state task lifecycle (`working`, `input_required`, `completed`, `failed`, `cancelled`), terminal-state transition lock (`409`), high-entropy `task_<secrets.token_urlsafe(18)>` IDs, `pollIntervalMs`, `elicitation/create` handler, `inputSchemaSha256`/`outputSchemaSha256`/`combinedSha256` digests in `tools/list`, resilience provenance fields (`retryable`, `retry_after_seconds`, `stale_as_of`, `degraded_mode`), and `Retry-After: 30` headers on `429`/`503`.
   - `elicitation/create` and every `tasks/*` method need a verified token (`401` otherwise). A request body must be a JSON-RPC 2.0 envelope: `jsonrpc` exactly `"2.0"`, a string `method`, only the keys `jsonrpc`, `id`, `method`, `params` and `_meta`, and `_meta` an object. Anything else is refused as Invalid Request (HTTP `400`) without echoing the body. `agentgateway` applies the same checks.
2. **Phase 2 — 8 FDE Domain MCP Tools Across Existing 5 Servers (33 -> 41 Governed Tools):**
   - `tcc.verify_offline_vc_qr` (`T0`): Offline `SSRAVC2:` W3C VC 2.0 Ed25519 verification (`OQ-019`, defaults to empty fail-closed `IssuerTrustRegistry()`).
   - `tcc.get_vc_revocation_status` (`T0`): Offline revocation registry check (`OQ-019`).
   - `customs.verify_epermit` (`T0`): Nimule/border E-Permit verification (`OQ-023`, fails closed `503` in production).
   - `customs.verify_exemption_no_objection` (`T0`): MoFP exemption certificate & SSRA 3-month Letter of No Objection verification (`OQ-023`, fails closed `503` in production).
   - `payments-info.reconcile_payment_receipt` (`T1`, subject-bound via `require_subject_ref(ctx)`): BoSS/TSA receipt reconciliation & prohibited manual-cash rejection (`OQ-024`, fails closed `503` in production).
   - `tax-facts.validate_b2b_einvoice` (`T0`): Offline deterministic OECD Tax Administration 3.0 B2B e-Invoice finite-Decimal & MoFP LNO pre-validation (`OQ-025`).
   - `tax-facts.get_eaudit_case_status` (`T1`, subject-bound via `require_subject_ref(ctx)`): Masked SSRA electronic tax-audit case status (`OQ-025`, fails closed `503` in production).
   - `official-channels.report_illegal_checkpoint` (`T2`, `confirmation_token` + `idempotency_key` + `require_subject_ref(ctx)`): Confirmed illegal roadblock / cash-demand intake (`OQ-010`/`OQ-024`, fails closed `503` in production).
3. **Phase 3 — OWASP MCP02/03/09 Tool-Hash Supply-Chain Lockfile & Gateway Guard:**
   - Added `tools/generate_mcp_tool_lock.py` (wired into `task gen`) generating `infra/gateway/mcp-tool-hashes.lock.json` across all 41 tools on 11 servers.
   - Wired `GovernedMcpGatewayClient.verify_tool_hash_lockfile()` on startup and combined-hash verification on `tools/list` and `tools/call` in `services/agent-runtime/src/ssra_runtime/tools/mcp_client.py` and `gateway_server.py`, plus `elicitation/create` routing and `Retry-After` error propagation at `agentgateway`.
   - Enforced 41-tool + lockfile parity across `tools/validate_schemas.py`, `tools/verify_supply_chain_and_signatures.py`, and `tools/run_sast_dast_sec_pipeline.py` (`SAST-PY-04`).

---

## Consequences

- **Positive:** Closes OWASP MCP02/03/09 schema-drift and shadow-tool supply-chain vectors; brings MCP servers into alignment with December 2026 Form-Mode elicitation and 5-state restart-safe tasks; exposes all ADR-037 FDE border/VC/reconciliation/e-Invoice/e-Audit/checkpoint capabilities through `agentgateway` under strict JSON Schema 2020-12 and OAuth 2.1 subject binding with zero new external dependencies.
- **Trade-offs & Reversal Cost (Low–Medium):** Any future change to an MCP tool's description, tier, or JSON Schema requires re-running `uv run python tools/generate_mcp_tool_lock.py` (or `task gen`) and reviewing the lockfile diff in PR review. Reverting individual tools requires removing their registration, `risk-tiers.yaml` entry, and regenerating the lockfile.
- **Residual Open Questions:** Live upstream production connectivity remains gated on `OQ-010` (SecOps checkpoint intake), `OQ-015` (PostgreSQL/Valkey shared production state), `OQ-019` (SSRA Ed25519 production trust root), and `OQ-023..025` (Nimule/MoFP, BoSS, Tax Admin 3.0 live APIs).
