"""TDD tests for December 2026 MCP protocol enhancements (Phase 1 & Phase 2).

Covers:
1. Form-Mode MCP Elicitation (`elicitation/create`, `accept`/`decline`/`cancel`, closed UI registry).
2. Full 5-state `io.modelcontextprotocol/tasks` lifecycle (`working`, `input_required`, `completed`,
   `failed`, `cancelled`), high-entropy task IDs, terminal-state lock, and hijack prevention.
3. Durable restart-safe `SqliteMcpStateStore` for tasks and T2/T3 idempotency deduplication.
4. `ProvenanceEnvelope` resilience metadata (`retryable`, `retry_after_seconds`, `stale_as_of`,
   `degraded_mode`) and HTTP `Retry-After` error headers.
5. Canonical tool-schema SHA-256 manifest digests (`OWASP MCP02/MCP03/MCP09`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ssra_core import AuthLevel, McpErrorCode, RiskTier, SSRAError
from ssra_mcp import (
    JSON_SCHEMA_2020_12,
    MCP_PROTOCOL_VERSION,
    ElicitationResponse,
    RegisteredTool,
    SqliteMcpStateStore,
    StatelessMcpServer,
    ToolAnnotations,
    ToolContext,
    build_elicitation_request,
    validate_elicitation_response,
)
from ssra_testing import AsgiTestClient


def _sample_schema() -> dict[str, Any]:
    return {
        "$schema": JSON_SCHEMA_2020_12,
        "type": "object",
        "additionalProperties": False,
        "required": ["confirm_submission", "corridor"],
        "properties": {
            "confirm_submission": {"type": "boolean"},
            "corridor": {"type": "string", "enum": ["JUBA_NIMULE", "JUBA_KAYA"]},
        },
    }


def test_mcp_elicitation_form_mode_accept_decline_cancel_and_schema_guards() -> None:
    req = build_elicitation_request(
        message="Confirm illegal checkpoint report details before filing.",
        requested_schema=_sample_schema(),
        ui_component="ConfirmActionSheet",
    )
    assert req.mode == "form"
    assert req.ui_component == "ConfirmActionSheet"

    # Accept valid content
    accepted = validate_elicitation_response(
        req,
        ElicitationResponse(
            action="accept",
            content={"confirm_submission": True, "corridor": "JUBA_NIMULE"},
        ),
    )
    assert accepted.accepted is True
    assert accepted.validated_content["corridor"] == "JUBA_NIMULE"

    # Decline & cancel reject execution without returning content
    declined = validate_elicitation_response(
        req,
        ElicitationResponse(action="decline", content={"corridor": "JUBA_NIMULE"}),
    )
    assert declined.accepted is False
    assert declined.validated_content == {}

    cancelled = validate_elicitation_response(req, ElicitationResponse(action="cancel"))
    assert cancelled.accepted is False
    assert cancelled.action == "cancel"

    # Accept missing/invalid/NUL-byte content raises 400 VALIDATION_FAILED
    with pytest.raises(SSRAError) as exc_none:
        validate_elicitation_response(req, ElicitationResponse(action="accept", content=None))
    assert exc_none.value.status_code == 400

    with pytest.raises(SSRAError) as exc_bad:
        validate_elicitation_response(
            req,
            ElicitationResponse(
                action="accept",
                content={"confirm_submission": "yes", "corridor": "INVALID"},
            ),
        )
    assert exc_bad.value.status_code == 400

    with pytest.raises(SSRAError) as exc_nul:
        validate_elicitation_response(
            req,
            ElicitationResponse(
                action="accept",
                content={"confirm_submission": True, "corridor": "JUBA_NIMULE\x00"},
            ),
        )
    assert exc_nul.value.status_code == 400

    # Nested object property, bad $schema, empty properties, or missing additionalProperties=False rejected
    for bad_schema in (
        {
            "$schema": "http://wrong",
            "type": "object",
            "additionalProperties": False,
            "properties": {"a": {"type": "string"}},
        },
        {
            "$schema": JSON_SCHEMA_2020_12,
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
        {
            "$schema": JSON_SCHEMA_2020_12,
            "type": "object",
            "additionalProperties": False,
            "properties": {"nested": {"type": "object"}},
        },
        {
            "$schema": JSON_SCHEMA_2020_12,
            "type": "object",
            "additionalProperties": True,
            "properties": {"x": {"type": "string"}},
        },
        {
            "$schema": JSON_SCHEMA_2020_12,
            "type": "object",
            "additionalProperties": False,
            "properties": {"x": {"type": "string", "minLength": -5}},
        },
    ):
        with pytest.raises(SSRAError):
            build_elicitation_request(message="Bad schema", requested_schema=bad_schema)


def test_mcp_5_state_tasks_lifecycle_and_http_elicitation_and_retry_headers() -> None:
    srv = StatelessMcpServer(server_name="tcc")

    def _failing_handler(_args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "Upstream e-Tax temporarily unavailable",
            status_code=503,
        )

    def _degraded_handler(_args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        return {
            "status": "OK",
            "record_id": "rec_deg_01",
            "as_of": "2026-12-18",
            "_provenance": {
                "retryable": True,
                "retry_after_seconds": 30,
                "stale_as_of": "2026-12-18T08:00:00Z",
                "degraded_mode": "REFERENCE_FIXTURE",
            },
        }

    for name, fn in (("upstream_down", _failing_handler), ("degraded_ok", _degraded_handler)):
        srv.register_tool(
            RegisteredTool(
                name=name,
                description=f"Test tool {name}",
                tier=RiskTier.T0,
                annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
                input_schema={
                    "$schema": JSON_SCHEMA_2020_12,
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {},
                },
                output_schema={
                    "$schema": JSON_SCHEMA_2020_12,
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["status", "record_id", "as_of"],
                    "properties": {
                        "status": {"type": "string"},
                        "record_id": {"type": "string"},
                        "as_of": {"type": "string"},
                    },
                },
                data_classification="PUBLIC",
                upstream_system="ssra-test",
                handler=fn,
            )
        )

    disc = srv.handle_server_discover()
    assert disc["capabilities"]["elicitation"] == {"form": {}}
    assert (
        "input_required"
        in disc["capabilities"]["extensions"]["io.modelcontextprotocol/tasks"]["states"]
    )

    listing = srv.handle_list_tools()
    t0 = listing["tools"][0]
    assert len(t0["inputSchemaSha256"]) == 64
    assert len(t0["outputSchemaSha256"]) == 64
    assert len(t0["combinedSha256"]) == 64

    # Resilience provenance envelope strips _provenance from structuredContent and populates provenance
    deg_res = srv.handle_call_tool(tool_name="degraded_ok", arguments={}, bearer_token=None)
    assert "_provenance" not in deg_res["structuredContent"]
    assert deg_res["provenance"]["degraded_mode"] == "REFERENCE_FIXTURE"
    assert deg_res["provenance"]["retryable"] is True
    assert deg_res["provenance"]["retry_after_seconds"] == 30
    assert deg_res["provenance"]["stale_as_of"] == "2026-12-18T08:00:00Z"

    # Full 5-state task lifecycle: working -> input_required -> working -> completed (terminal!)
    created = srv.handle_task_method(
        "tasks/create", {"operation": "audit_export"}, caller_sub="sub_1"
    )
    tid = created["task"]["taskId"]
    assert tid.startswith("task_") and len(tid) >= 24
    assert created["task"]["taskStatus"] == "working"
    assert created["task"]["pollIntervalMs"] == 1000

    inp_req = srv.handle_task_method(
        "tasks/update",
        {
            "taskId": tid,
            "targetStatus": "input_required",
            "inputRequests": {"corridor": _sample_schema()},
        },
        caller_sub="sub_1",
    )
    assert inp_req["task"]["taskStatus"] == "input_required"

    resumed = srv.handle_task_method(
        "tasks/update",
        {"taskId": tid, "inputResponses": {"corridor": "JUBA_NIMULE"}},
        caller_sub="sub_1",
    )
    assert resumed["task"]["taskStatus"] == "working"

    done = srv.handle_task_method(
        "tasks/update",
        {"taskId": tid, "targetStatus": "completed", "result": {"exported": True}},
        caller_sub="sub_1",
    )
    assert done["task"]["taskStatus"] == "completed"
    assert done["task"]["status"] == "COMPLETED"

    # Terminal state rejects further update or cancel
    with pytest.raises(SSRAError) as exc_term:
        srv.handle_task_method("tasks/cancel", {"taskId": tid}, caller_sub="sub_1")
    assert exc_term.value.status_code == 409

    # Failed terminal state also works and rejects invalid targetStatus
    created_2 = srv.handle_task_method("tasks/create", {"operation": "job2"}, caller_sub="sub_1")
    tid2 = created_2["task"]["taskId"]
    with pytest.raises(SSRAError) as exc_bad_st:
        srv.handle_task_method(
            "tasks/update", {"taskId": tid2, "targetStatus": "bogus"}, caller_sub="sub_1"
        )
    assert exc_bad_st.value.status_code == 400
    failed = srv.handle_task_method(
        "tasks/update",
        {"taskId": tid2, "targetStatus": "failed", "error": {"code": "UPSTREAM_UNAVAILABLE"}},
        caller_sub="sub_1",
    )
    assert failed["task"]["taskStatus"] == "failed"

    # HTTP /mcp elicitation/create + 503 Retry-After header
    client = AsgiTestClient(srv.create_fastapi_app())
    headers = {"Host": "localhost:8107", "MCP-Protocol-Version": MCP_PROTOCOL_VERSION}
    r_elicit = client.post(
        "/mcp",
        headers={**headers, "Mcp-Method": "elicitation/create", "Mcp-Name": "tcc"},
        json={
            "method": "elicitation/create",
            "params": {
                "message": "Confirm corridor",
                "requestedSchema": _sample_schema(),
                "ui_component": "ConfirmActionSheet",
                "response": {
                    "action": "accept",
                    "content": {"confirm_submission": True, "corridor": "JUBA_KAYA"},
                },
            },
            "_meta": {"protocolVersion": MCP_PROTOCOL_VERSION},
        },
    )
    assert r_elicit.status_code == 200
    assert r_elicit.json()["verdict"]["accepted"] is True

    # Missing requestedSchema returns 400
    r_elicit_bad = client.post(
        "/mcp",
        headers={**headers, "Mcp-Method": "elicitation/create", "Mcp-Name": "tcc"},
        json={
            "method": "elicitation/create",
            "params": {"message": "Missing schema"},
            "_meta": {"protocolVersion": MCP_PROTOCOL_VERSION},
        },
    )
    assert r_elicit_bad.status_code == 400

    r_503 = client.post(
        "/mcp",
        headers={**headers, "Mcp-Method": "tools/call", "Mcp-Name": "tcc"},
        json={
            "method": "tools/call",
            "params": {"name": "upstream_down", "arguments": {}},
            "_meta": {"protocolVersion": MCP_PROTOCOL_VERSION},
        },
    )
    assert r_503.status_code == 503
    assert r_503.headers.get("retry-after") == "30"
    assert r_503.json()["error"]["retryable"] is True


def test_sqlite_mcp_state_store_survives_restart_for_tasks_and_idempotency(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "mcp_state.sqlite3"
    store1 = SqliteMcpStateStore(db_path)

    calls = {"count": 0}

    def _write_handler(args: dict[str, Any], _ctx: ToolContext) -> dict[str, Any]:
        calls["count"] += 1
        return {
            "note": str(args["note"]),
            "call_seq": calls["count"],
            "record_id": f"rec_{calls['count']}",
            "as_of": "2026-12-18",
        }

    def _build_server(store: SqliteMcpStateStore) -> StatelessMcpServer:
        s = StatelessMcpServer(
            server_name="cases",
            task_store=store,
            idempotency_store=store,
        )
        s.register_tool(
            RegisteredTool(
                name="record_note",
                description="Record a test note",
                tier=RiskTier.T2,
                annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True),
                input_schema={
                    "$schema": JSON_SCHEMA_2020_12,
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["note"],
                    "properties": {"note": {"type": "string"}},
                },
                output_schema={
                    "$schema": JSON_SCHEMA_2020_12,
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["note", "call_seq", "record_id", "as_of"],
                    "properties": {
                        "note": {"type": "string"},
                        "call_seq": {"type": "integer"},
                        "record_id": {"type": "string"},
                        "as_of": {"type": "string"},
                    },
                },
                data_classification="CONFIDENTIAL_TAXPAYER",
                upstream_system="ssra-cases",
                handler=_write_handler,
            )
        )
        return s

    srv1 = _build_server(store1)
    task_res = srv1.handle_task_method(
        "tasks/create", {"operation": "durable_op"}, caller_sub="sub_amina"
    )
    tid = task_res["task"]["taskId"]

    tok = srv1.token_service.mint_exchanged_token(
        audience="mcp-cases",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_amina",
    )
    cfm = srv1.confirmation_manager.issue_token(
        conversation_id="thr_durable_1",
        tool_name="record_note",
        arguments={"note": "hello"},
        subject_ref="sub_amina",
    )
    res1 = srv1.handle_call_tool(
        tool_name="record_note",
        arguments={
            "note": "hello",
            "confirmation_token": cfm.token,
            "idempotency_key": cfm.idempotency_key,
        },
        bearer_token=f"Bearer {tok}",
    )
    assert res1["structuredContent"]["call_seq"] == 1
    store1.close()

    # Simulate process restart with brand-new StatelessMcpServer + SqliteMcpStateStore on same file
    store2 = SqliteMcpStateStore(db_path)
    srv2 = _build_server(store2)
    got_task = srv2.handle_task_method("tasks/get", {"taskId": tid}, caller_sub="sub_amina")
    assert got_task["task"]["operation"] == "durable_op"

    # Replaying identical idempotency key after restart returns cached response without re-running handler
    tok2 = srv2.token_service.mint_exchanged_token(
        audience="mcp-cases",
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_amina",
    )
    res2 = srv2.handle_call_tool(
        tool_name="record_note",
        arguments={
            "note": "hello",
            "confirmation_token": "already-consumed-replayed-key",
            "idempotency_key": cfm.idempotency_key,
        },
        bearer_token=f"Bearer {tok2}",
    )
    assert res2["structuredContent"]["call_seq"] == 1
    assert calls["count"] == 1

    # Replaying same idempotency key with mutated args after restart fails 422
    with pytest.raises(SSRAError) as exc_mut:
        srv2.handle_call_tool(
            tool_name="record_note",
            arguments={
                "note": "mutated",
                "confirmation_token": "already-consumed-replayed-key",
                "idempotency_key": cfm.idempotency_key,
            },
            bearer_token=f"Bearer {tok2}",
        )
    assert exc_mut.value.status_code == 422

    # Exercise SQLite task reclamation & idempotency max_entries eviction cleanly
    assert store2.reclaim_one_non_active_task() is False
    srv2.handle_task_method("tasks/cancel", {"taskId": tid}, caller_sub="sub_amina")
    assert store2.reclaim_one_non_active_task() is True
    assert store2.count_tasks() == 0
    store2.put_idempotent("k_evict_1", "d1", "2026-12-19T00:00:00+00:00", {"a": 1}, max_entries=1)
    store2.put_idempotent("k_evict_2", "d2", "2026-12-19T01:00:00+00:00", {"a": 2}, max_entries=1)
    assert store2.get_idempotent("k_evict_2") is not None
    assert store2.get_task("task_missing_000") is None
    store2.close()


def test_store_eviction_capacity_and_nul_list_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    from ssra_mcp import (
        InMemoryMcpIdempotencyStore,
        InMemoryMcpTaskStore,
        validate_elicitation_schema,
    )

    # 1. NUL byte nested inside a list in requestedSchema is rejected
    with pytest.raises(SSRAError):
        validate_elicitation_schema(
            {
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {"choice": {"type": "string", "enum": ["valid", "bad\x00item"]}},
            }
        )

    # 2. InMemoryMcpTaskStore reclaim_one_non_active_task + InMemoryMcpIdempotencyStore capacity eviction
    mem_tasks = InMemoryMcpTaskStore()
    mem_tasks.put_task("t_active", {"taskStatus": "working", "expiresAt": "2099-01-01T00:00:00Z"})
    assert mem_tasks.reclaim_one_non_active_task() is False
    mem_tasks.put_task("t_done", {"taskStatus": "completed", "expiresAt": "2099-01-01T00:00:00Z"})
    assert mem_tasks.reclaim_one_non_active_task() is True
    assert mem_tasks.count_tasks() == 1

    mem_idem = InMemoryMcpIdempotencyStore()
    mem_idem.put_idempotent("k1", "d1", "2099-01-01T00:00:00Z", {"v": 1}, max_entries=1)
    mem_idem.put_idempotent("k2", "d2", "2099-01-01T00:00:00Z", {"v": 2}, max_entries=1)
    assert mem_idem.get_idempotent("k1") is None
    assert mem_idem.get_idempotent("k2") is not None

    # 3. Server task capacity reclamation and 429 RATE_LIMITED when all slots are active
    monkeypatch.setattr("ssra_mcp.server_base.MAX_MCP_TASKS", 2)
    srv = StatelessMcpServer(server_name="cap-test")
    t1 = srv.handle_task_method("tasks/create", {"operation": "op1"}, caller_sub="sub_1")["task"][
        "taskId"
    ]
    srv.handle_task_method("tasks/create", {"operation": "op2"}, caller_sub="sub_1")
    with pytest.raises(SSRAError) as cap_err:
        srv.handle_task_method("tasks/create", {"operation": "op3"}, caller_sub="sub_1")
    assert cap_err.value.status_code == 429

    # Complete t1 -> terminal task cannot be cancelled again (409), and a 3rd task reclaims t1
    srv.handle_task_method(
        "tasks/update",
        {"taskId": t1, "targetStatus": "completed"},
        caller_sub="sub_1",
    )
    with pytest.raises(SSRAError) as term_err:
        srv.handle_task_method("tasks/cancel", {"taskId": t1}, caller_sub="sub_1")
    assert term_err.value.status_code == 409

    t3 = srv.handle_task_method("tasks/create", {"operation": "op3"}, caller_sub="sub_1")["task"][
        "taskId"
    ]
    assert t3.startswith("task_")


def test_elicitation_coderabbit_hardening_keywords_union_types_remote_ref_and_message_bounds() -> (
    None
):
    from ssra_mcp import ElicitationRequest, validate_elicitation_schema

    # 1. Unsupported root keywords such as patternProperties are rejected (no nested bypass)
    with pytest.raises(SSRAError) as pat_err:
        validate_elicitation_schema(
            {
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"type": "string"}},
                "patternProperties": {"^nested$": {"type": "object"}},
            }
        )
    assert pat_err.value.status_code == 400

    # 2. Union types (list) and non-dict property schemas raise controlled 400 SSRAError (never TypeError)
    with pytest.raises(SSRAError) as union_err:
        validate_elicitation_schema(
            {
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": {"type": ["string", "null"]}},
            }
        )
    assert union_err.value.status_code == 400

    with pytest.raises(SSRAError) as nondict_err:
        validate_elicitation_schema(
            {
                "$schema": JSON_SCHEMA_2020_12,
                "type": "object",
                "additionalProperties": False,
                "properties": {"x": "invalid"},
            }
        )
    assert nondict_err.value.status_code == 400

    # 3. Remote $ref rejected both at schema validation AND in validator registry defense-in-depth
    ref_schema = {
        "$schema": JSON_SCHEMA_2020_12,
        "type": "object",
        "additionalProperties": False,
        "properties": {"x": {"type": "string", "$ref": "http://127.0.0.1/internal"}},
    }
    with pytest.raises(SSRAError) as ref_schema_err:
        validate_elicitation_schema(ref_schema)
    assert ref_schema_err.value.status_code == 400

    # Even if an ElicitationRequest is constructed directly bypassing validate_elicitation_schema,
    # validate_elicitation_response refuses remote $ref retrieval without network I/O.
    direct_req = ElicitationRequest(message="Bypass test", requestedSchema=ref_schema)
    with pytest.raises(SSRAError) as ref_val_err:
        validate_elicitation_response(
            direct_req, ElicitationResponse(action="accept", content={"x": "hello"})
        )
    assert ref_val_err.value.status_code == 400

    # 4. NUL byte in message and too-short/too-long messages return controlled 400
    valid_schema = {
        "$schema": JSON_SCHEMA_2020_12,
        "type": "object",
        "additionalProperties": False,
        "properties": {"x": {"type": "string"}},
    }
    with pytest.raises(SSRAError) as nul_msg_err:
        build_elicitation_request(message="Bad\x00msg", requested_schema=valid_schema)
    assert nul_msg_err.value.status_code == 400

    srv = StatelessMcpServer(server_name="elicit-bounds")
    for bad_msg in ("   ", "x" * 600):
        with pytest.raises(SSRAError) as msg_err:
            srv.handle_elicitation_create({"message": bad_msg, "requestedSchema": valid_schema})
        assert msg_err.value.status_code == 400
