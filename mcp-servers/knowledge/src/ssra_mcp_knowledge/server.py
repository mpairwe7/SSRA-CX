"""Stateless MCP 2026-07-28 server for SSRA knowledge."""

from __future__ import annotations

from ssra_core.deployment import is_reference_mode
from ssra_mcp import StatelessMcpServer

from ssra_mcp_knowledge.adapters import KnowledgeCorpusAdapter
from ssra_mcp_knowledge.settings import KnowledgeServerSettings
from ssra_mcp_knowledge.tools import build_knowledge_tools


def create_knowledge_mcp_server() -> StatelessMcpServer:
    settings = KnowledgeServerSettings()
    adapter = KnowledgeCorpusAdapter()
    # Reference mode is exempt because `task gen`, which signs a new manifest, runs in it.
    if not is_reference_mode() and not adapter.verify_manifest_integrity():
        raise RuntimeError(
            "Knowledge files differ from the published manifest; restore them, or run `task gen`"
        )
    server = StatelessMcpServer(server_name=settings.server_name, adapter=adapter)
    for tool in build_knowledge_tools(adapter):
        server.register_tool(tool)
    return server


mcp_server = create_knowledge_mcp_server()
app = mcp_server.create_fastapi_app()
