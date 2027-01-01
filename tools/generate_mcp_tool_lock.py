#!/usr/bin/env python3
"""Generate or verify the OWASP MCP02/03/09 tool-hash supply-chain lockfile.

Pins every registered MCP tool across all 11 governed SSRA MCP servers by:
- `tier` (canonical risk tier), `data_classification` and `annotations`
- `description_sha256`
- `input_schema_sha256`
- `output_schema_sha256`
- `combined_sha256` over all of them

Run `uv run python tools/generate_mcp_tool_lock.py` (or `task gen`) after any reviewed
tool change. Pass `--check` in CI to fail closed on drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ssra_mcp import MCP_PROTOCOL_VERSION, StatelessMcpServer
from ssra_mcp_appointments import create_appointments_mcp_server
from ssra_mcp_cases import create_cases_mcp_server
from ssra_mcp_customs import create_customs_mcp_server
from ssra_mcp_knowledge import create_knowledge_mcp_server
from ssra_mcp_ledger import create_ledger_mcp_server
from ssra_mcp_notifications import create_notifications_mcp_server
from ssra_mcp_official_channels import create_official_channels_mcp_server
from ssra_mcp_payments_info import create_payments_info_mcp_server
from ssra_mcp_tax_facts import create_tax_facts_mcp_server
from ssra_mcp_taxpayer import create_taxpayer_mcp_server
from ssra_mcp_tcc import create_tcc_mcp_server

ROOT = Path(__file__).resolve().parents[1]
MCP_TOOL_LOCK_PATH = ROOT / "infra" / "gateway" / "mcp-tool-hashes.lock.json"


def _mount_all_mcp_servers() -> dict[str, StatelessMcpServer]:
    """Instantiate the 11 canonical SSRA MCP servers directly without reading the existing lockfile."""
    return {
        "appointments": create_appointments_mcp_server(),
        "cases": create_cases_mcp_server(),
        "customs": create_customs_mcp_server(),
        "knowledge": create_knowledge_mcp_server(),
        "ledger": create_ledger_mcp_server(),
        "notifications": create_notifications_mcp_server(),
        "official-channels": create_official_channels_mcp_server(),
        "payments-info": create_payments_info_mcp_server(),
        "tax-facts": create_tax_facts_mcp_server(),
        "taxpayer": create_taxpayer_mcp_server(),
        "tcc": create_tcc_mcp_server(),
    }


def build_mcp_tool_lock_payload() -> dict[str, Any]:
    """Build the deterministic OWASP MCP02/03/09 lockfile payload for all 11 servers."""
    servers = _mount_all_mcp_servers()
    tools_manifest: dict[str, dict[str, Any]] = {}
    for srv_name in sorted(servers):
        srv = servers[srv_name]
        for tool_name in sorted(srv.tools):
            tool = srv.tools[tool_name]
            tool_key = f"{srv_name}.{tool_name}"
            tools_manifest[tool_key] = tool.manifest_entry(srv_name)
    return {
        "schema_version": "1.0.0",
        "mcp_protocol_version": MCP_PROTOCOL_VERSION,
        "server_count": len(servers),
        "tool_count": len(tools_manifest),
        "tools": tools_manifest,
    }


def render_mcp_tool_lock_json() -> str:
    """Serialize the deterministic lockfile payload to canonical pretty JSON."""
    payload = build_mcp_tool_lock_payload()
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Generate or check `infra/gateway/mcp-tool-hashes.lock.json`."""
    parser = argparse.ArgumentParser(description="Generate or verify MCP tool-hash lockfile.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify that the committed lockfile matches the live MCP tool catalog without writing.",
    )
    args = parser.parse_args(argv)
    rendered = render_mcp_tool_lock_json()
    if args.check:
        if not MCP_TOOL_LOCK_PATH.is_file():
            print(f"ERROR: missing MCP tool-hash lockfile at {MCP_TOOL_LOCK_PATH}", file=sys.stderr)
            return 1
        existing = MCP_TOOL_LOCK_PATH.read_text(encoding="utf-8")
        if existing != rendered:
            print(
                "ERROR: infra/gateway/mcp-tool-hashes.lock.json drifted from mcp-servers/* "
                "(re-run `uv run python tools/generate_mcp_tool_lock.py` and review ADR/diff).",
                file=sys.stderr,
            )
            return 1
        payload = json.loads(rendered)
        print(
            f"MCP tool-hash lockfile verified: {payload['tool_count']} tools across "
            f"{payload['server_count']} servers."
        )
        return 0

    MCP_TOOL_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    MCP_TOOL_LOCK_PATH.write_text(rendered, encoding="utf-8")
    payload = json.loads(rendered)
    print(
        f"Wrote {MCP_TOOL_LOCK_PATH.relative_to(ROOT)}: {payload['tool_count']} tools across "
        f"{payload['server_count']} servers."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
