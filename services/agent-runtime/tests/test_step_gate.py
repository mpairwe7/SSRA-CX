"""The gateway lets a tool call pass only if a plan names it and the turn has a call left (ADR-062)."""

from __future__ import annotations

import contextlib
import copy
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from identity_issuer import ISSUER, SyntheticIssuer, write_jwks
from ssra_core import AuthLevel, IntentName, McpErrorCode, RiskTier, SSRAError, metrics
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.field_officer import FieldOfficerAssistRequest, execute_field_officer_assist
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.nodes import ingress, planner
from ssra_runtime.schemas import TurnBudget
from ssra_runtime.step_gate import StepGate, step_grants_mode
from ssra_runtime.step_policy import StepFacts
from ssra_runtime.tools import GovernedMcpGatewayClient, mcp_client
from ssra_security import (
    STEP_GRANT_META_KEY,
    HashChainedAuditLedger,
    InMemorySecurityReplayStore,
    PlannedCall,
    StepGrants,
)
from ssra_testing import AsgiTestClient, make_conversation_event

THREAD = "thr_owner_1"
OWNER = "sub_taxpayer_amina_01"
SERVICE_TOKEN = "s" * 32
SEARCH: dict[str, Any] = {
    "server_name": "knowledge",
    "tool_name": "search_knowledge",
    "arguments": {"query": "PAYE"},
}


class _SilentStore(InMemorySecurityReplayStore):
    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        if namespace == "step":
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)
        return super().add_until_quiet(namespace, key, amount, quiet_seconds)


class _ToGateway(httpx.BaseTransport):
    """Carries requests to the gateway app. `change` may alter the body on the way."""

    def __init__(self, store: InMemorySecurityReplayStore | None = None) -> None:
        self.gateway = AsgiTestClient(create_agentgateway_app(replay_store=store))
        self.bodies: list[dict[str, Any]] = []
        self.change: Callable[[dict[str, Any]], None] = lambda _: None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.change(body)
        self.bodies.append(copy.deepcopy(body))
        return self.send(body, dict(request.headers))

    def send(self, body: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        headers.pop("content-length", None)
        answer = self.gateway.request("POST", "/mcp", headers=headers, content=json.dumps(body))
        return httpx.Response(answer.status_code, content=answer.content)


@pytest.fixture(autouse=True)
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyntheticIssuer:
    issuer = SyntheticIssuer()
    jwks = write_jwks(tmp_path / "jwks.json", issuer.jwk())
    monkeypatch.setenv("SSRA_IDENTITY_JWKS_FILE", str(jwks))
    monkeypatch.setenv("SSRA_IDENTITY_ISSUER", ISSUER)
    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("SSRA_AUDIT_LOG_PATH", str(tmp_path / "gateway-audit.jsonl"))
    monkeypatch.setenv("SSRA_STEP_GRANTS", "enforce")
    return issuer


def client_of(link: httpx.BaseTransport) -> GovernedMcpGatewayClient:
    return GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=link,
        allow_env_http_transport=False,
    )


def ask(runtime: SSRAConversationRuntime, message: str, **more: Any) -> Any:
    return runtime.run_turn(
        make_conversation_event(message, thread_id=THREAD),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=OWNER,
        **more,
    )


def decisions(decision: str, reason: str) -> float:
    name = f'step_decisions_total{{decision="{decision}",reason="{reason}"}} '
    lines = metrics.to_prometheus().splitlines()
    return sum(float(line.rpartition(" ")[2]) for line in lines if name in line)


def test_a_planned_question_read_and_write_pass(issuer: SyntheticIssuer) -> None:
    link = _ToGateway()
    runtime = SSRAConversationRuntime(gateway=client_of(link))
    proof = {"identity_token": issuer.token(sub=OWNER, thread_id=THREAD)}
    assert ask(runtime, "How do I register for a TIN?", **proof).answer.citations
    assert ask(runtime, "What is my balance?", **proof).artifacts
    message = "Please open a support case for my eTax receipt"
    pending = ask(runtime, message, **proof).pending_confirmation
    agreed = {"confirmation_token": pending.token, "idempotency_key": pending.idempotency_key}
    done = ask(runtime, message, **proof, **agreed)
    assert done.artifacts[0].structured_content["record_id"]
    assert {body["params"]["name"] for body in link.bodies} == {
        "search_knowledge",
        "get_balance",
        "create_case",
    }
    assert all(STEP_GRANT_META_KEY in body["_meta"] for body in link.bodies)


def test_an_officer_task_without_a_plan_passes() -> None:
    answer = execute_field_officer_assist(
        FieldOfficerAssistRequest(
            officer_id="staff_officer_01",
            task_type="VERIFY_CHANNEL",
            candidate_channel="https://etax.nra.gov.ss/",
        ),
        auth_level=AuthLevel.STAFF_PASSKEY,
        gateway=client_of(_ToGateway()),
        audit_ledger=HashChainedAuditLedger(),
    )
    assert answer.cited_guidance


def _no_grant(body: dict[str, Any]) -> None:
    del body["_meta"][STEP_GRANT_META_KEY]


def _other_arguments(body: dict[str, Any]) -> None:
    body["params"]["arguments"]["query"] = "the accounts of everybody"


def _other_tool(body: dict[str, Any]) -> None:
    body["params"]["name"] = "get_section"


def _own_signature(body: dict[str, Any]) -> None:
    body["_meta"][STEP_GRANT_META_KEY] = StepGrants("x" * 32).sign(
        PlannedCall.alone(),
        tool="knowledge.search_knowledge",
        tier=RiskTier.T0,
        arguments=body["params"]["arguments"],
        subject_ref=None,
    )


def _old_grant(body: dict[str, Any]) -> None:
    a_minute_ago = time.time() - 60
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("time.time", lambda: a_minute_ago)
        body["_meta"][STEP_GRANT_META_KEY] = StepGrants(SERVICE_TOKEN).sign(
            PlannedCall.alone(),
            tool="knowledge.search_knowledge",
            tier=RiskTier.T0,
            arguments=body["params"]["arguments"],
            subject_ref=None,
        )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_no_grant, "missing"),
        (_other_arguments, "other_call"),
        (_other_tool, "other_call"),
        (_own_signature, "not_genuine"),
        (_old_grant, "expired"),
    ],
)
def test_a_call_that_no_plan_names_reaches_no_tool(
    change: Callable[[dict[str, Any]], None], reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = _ToGateway()
    link.change = change
    before = decisions("DENY", reason)
    with pytest.raises(SSRAError) as refused:
        client_of(link).invoke_tool(**SEARCH, call=PlannedCall.alone())
    # Our services disagree. That is a fault of ours, and no missing right of the person.
    assert refused.value.code is McpErrorCode.UPSTREAM_UNAVAILABLE
    assert refused.value.status_code == 503
    attempts = len(link.bodies)
    assert decisions("DENY", reason) == before + attempts

    monkeypatch.setenv("SSRA_STEP_GRANTS", "observe")
    with contextlib.suppress(SSRAError):  # The other tool refuses these arguments itself.
        client_of(link).invoke_tool(**SEARCH, call=PlannedCall.alone())
    assert len(link.bodies) == attempts + 1
    assert decisions("DENY", reason) == before + attempts + 1, "it is still counted"


def test_two_gateways_count_the_calls_of_a_plan_together() -> None:
    store, plan = InMemorySecurityReplayStore(), PlannedCall.alone()
    clients = [client_of(_ToGateway(store)) for _ in range(2)]
    for number in range(TurnBudget().max_tool_calls):
        clients[number % 2].invoke_tool(**SEARCH, call=plan)
    for client in clients:
        with pytest.raises(SSRAError) as refused:
            client.invoke_tool(**SEARCH, call=plan)
        assert refused.value.code is McpErrorCode.RATE_LIMITED
    assert clients[0].invoke_tool(**SEARCH, call=PlannedCall.alone()), "another turn has its own"


def test_the_alert_sees_the_first_refusal_of_each_kind() -> None:
    _gate()
    exported = metrics.to_prometheus()
    for reason in ("missing", "not_genuine", "expired", "other_call", "over_limit"):
        assert f'step_decisions_total{{decision="DENY",reason="{reason}"}} ' in exported


def _gate(store: InMemorySecurityReplayStore | None = None) -> Callable[..., None]:
    gate = StepGate(store or InMemorySecurityReplayStore())

    def admit(signed: object, *, tier: RiskTier, is_read: bool) -> None:
        gate.admit(
            signed,
            tool="a.b",
            tier=tier,
            is_read=is_read,
            arguments={},
            auth_level=AuthLevel.T1_TIN_BOUND,
            subject_ref=OWNER,
            is_approved=True,
        )

    return admit


def _grant(tier: RiskTier, plan: PlannedCall | None = None) -> str:
    return StepGrants(SERVICE_TOKEN).sign(
        plan or PlannedCall.alone(), tool="a.b", tier=tier, arguments={}, subject_ref=OWNER
    )


@pytest.mark.parametrize(
    ("tier", "is_read", "uses"), [(RiskTier.T1, True, 2), (RiskTier.T2, False, 1)]
)
def test_a_copied_grant_is_good_for_one_more_read_and_for_no_write(
    tier: RiskTier, is_read: bool, uses: int
) -> None:
    admit, signed = _gate(), _grant(tier)
    for _ in range(uses):
        admit(signed, tier=tier, is_read=is_read)
    with pytest.raises(SSRAError) as refused:
        admit(signed, tier=tier, is_read=is_read)
    assert refused.value.code is McpErrorCode.RATE_LIMITED


def test_a_second_attempt_at_a_read_is_no_second_call() -> None:
    admit, plan = _gate(), PlannedCall.alone()
    for _ in range(TurnBudget().max_tool_calls):
        signed = _grant(RiskTier.T1, plan)
        admit(signed, tier=RiskTier.T1, is_read=True)
        admit(signed, tier=RiskTier.T1, is_read=True)
    one_too_many = _grant(RiskTier.T1, plan)
    for _ in range(2):
        with pytest.raises(SSRAError) as refused:
            admit(one_too_many, tier=RiskTier.T1, is_read=True)
        assert refused.value.code is McpErrorCode.RATE_LIMITED, "also when it is sent again"


def test_a_fault_of_the_store_lets_no_call_pass_uncounted() -> None:
    class Once(InMemorySecurityReplayStore):
        fails = False

        def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
            if self.fails and key.startswith("plan:"):
                self.fails = False
                raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)
            return super().add_until_quiet(namespace, key, amount, quiet_seconds)

    store, plan = Once(), PlannedCall.alone()
    admit = _gate(store)
    for _ in range(TurnBudget().max_tool_calls - 1):
        admit(_grant(RiskTier.T1, plan), tier=RiskTier.T1, is_read=True)
    last, one_too_many = _grant(RiskTier.T1, plan), _grant(RiskTier.T1, plan)
    for signed, answer_to_the_second in ((last, None), (one_too_many, McpErrorCode.RATE_LIMITED)):
        store.fails = True
        with pytest.raises(SSRAError, match="no answer"):
            admit(signed, tier=RiskTier.T1, is_read=True)
        if answer_to_the_second is None:
            admit(signed, tier=RiskTier.T1, is_read=True)
            continue
        with pytest.raises(SSRAError) as refused:
            admit(signed, tier=RiskTier.T1, is_read=True)
        assert refused.value.code is answer_to_the_second


def test_without_the_store_only_public_reads_go_on() -> None:
    admit = _gate(_SilentStore())
    admit(_grant(RiskTier.T0), tier=RiskTier.T0, is_read=True)
    with pytest.raises(SSRAError) as refused:
        admit(_grant(RiskTier.T1), tier=RiskTier.T1, is_read=True)
    assert refused.value.status_code == 503
    with pytest.raises(SSRAError, match="without a good grant"):
        admit(None, tier=RiskTier.T0, is_read=True)


def test_public_reads_do_not_wait_one_after_the_other_for_a_silent_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, asked = 100.0, 0

    class Slow(_SilentStore):
        def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
            nonlocal now, asked
            now += 2.0
            asked += 1
            return super().add_until_quiet(namespace, key, amount, quiet_seconds)

    monkeypatch.setattr("time.monotonic", lambda: now)
    admit = _gate(Slow())
    for _ in range(10):
        admit(_grant(RiskTier.T0), tier=RiskTier.T0, is_read=True)
    assert asked == 1
    now += 6.0
    admit(_grant(RiskTier.T0), tier=RiskTier.T0, is_read=True)
    assert asked == 2, "after a while the store is asked again"


@pytest.mark.parametrize(
    ("value", "runtime_mode", "expected"),
    [
        (None, "reference", "observe"),
        ("observe", "reference", "observe"),
        ("enforce", "reference", "enforce"),
        ("off", "reference", "enforce"),
        ("observe", "production", "enforce"),
        (None, "production", "enforce"),
    ],
)
def test_outside_reference_mode_nothing_turns_the_check_off(
    value: str | None, runtime_mode: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", runtime_mode)
    if value is None:
        monkeypatch.delenv("SSRA_STEP_GRANTS")
    else:
        monkeypatch.setenv("SSRA_STEP_GRANTS", value)
    assert step_grants_mode() == expected


@pytest.mark.parametrize(
    ("runtime_mode", "value"),
    [("reference", "observe"), ("reference", "enforce"), ("production", "observe")],
)
def test_without_a_service_token_only_an_observing_gateway_serves(
    runtime_mode: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSRA_GATEWAY_INTERNAL_TOKEN")
    monkeypatch.setenv("SSRA_RUNTIME_MODE", runtime_mode)
    monkeypatch.setenv("SSRA_STEP_GRANTS", value)
    if (runtime_mode, value) == ("reference", "observe"):
        _gate()(None, tier=RiskTier.T1, is_read=True)
        return
    with pytest.raises(SSRAError) as refused:
        _gate()(None, tier=RiskTier.T1, is_read=True)
    assert refused.value.status_code == 503


# --- The same policy before the call, in the runtime ------------------------------------------------
def test_the_runtime_asks_the_step_policy_before_each_call(
    monkeypatch: pytest.MonkeyPatch, issuer: SyntheticIssuer
) -> None:
    link = _ToGateway()
    runtime = SSRAConversationRuntime(gateway=client_of(link))

    def deny(_: StepFacts) -> str:
        return "DENY"

    monkeypatch.setattr(planner, "decide_step", deny)
    with pytest.raises(SSRAError, match="DENY"):
        ask(
            runtime, "What is my balance?", identity_token=issuer.token(sub=OWNER, thread_id=THREAD)
        )
    assert link.bodies == []


def test_a_confirmation_does_not_outlive_the_rules_it_was_given_under(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    message = "Please open a support case for my eTax receipt"
    pending = ask(runtime, message).pending_confirmation
    record = runtime.gateway.confirmation_manager.get_record(pending.token)
    assert record is not None
    assert record.approved_step is not None
    agreed = {"confirmation_token": pending.token, "idempotency_key": pending.idempotency_key}
    policy = planner._POLICY  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(planner, "_POLICY", policy._replace(version="f" * 64))
    with pytest.raises(SSRAError, match="needs a new confirmation"):
        ask(runtime, message, **agreed)
    monkeypatch.setattr(planner, "_POLICY", policy)
    assert ask(runtime, message, **agreed).artifacts, "nothing was done before, so it still counts"


def test_a_confirmation_that_names_no_policy_is_asked_for_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A card from a version that did not write the policy down."""
    runtime = SSRAConversationRuntime()
    message = "Please open a support case for my eTax receipt"
    manager = runtime.gateway.confirmation_manager
    issue = manager.issue_token

    def issue_as_before(*, approved_step: object, **fields: Any) -> Any:
        return issue(**fields)

    with monkeypatch.context() as patch:
        patch.setattr(manager, "issue_token", issue_as_before)
        old = ask(runtime, message).pending_confirmation
    with pytest.raises(SSRAError, match="needs a new confirmation"):
        ask(runtime, message, confirmation_token=old.token, idempotency_key=old.idempotency_key)
    new = ask(runtime, message).pending_confirmation
    agreed = {"confirmation_token": new.token, "idempotency_key": new.idempotency_key}
    assert ask(runtime, message, **agreed).artifacts


# --- Time -------------------------------------------------------------------------------------------
def test_each_part_leaves_time_for_the_parts_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr("time.monotonic", lambda: now)
    budget = TurnBudget(deadline_monotonic=112.0)
    budget.begin_part(3)
    assert budget.ends_monotonic == 104.0
    now = 101.0
    budget.begin_part(2)
    assert budget.ends_monotonic == 106.5, "what the first part left goes to the others"
    now = 106.6
    assert not budget.has_room
    budget.begin_part(1)
    assert budget.ends_monotonic == 112.0
    assert budget.has_room


def test_a_slow_source_for_one_question_leaves_time_for_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first tool takes all the time it gets. The second question still has its answer."""
    runtime = SSRAConversationRuntime()
    now = 0.0
    monkeypatch.setattr("time.monotonic", lambda: now)
    ledger = runtime.gateway.servers["ledger"]
    call = ledger.handle_call_tool

    def slow(**arguments: Any) -> dict[str, Any]:
        nonlocal now
        now += 6.4
        call(**arguments)
        raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)

    monkeypatch.setattr(ledger, "handle_call_tool", slow)
    turn = ask(runtime, "What is my balance? Calculate PAYE on 500,000 SSP.")
    assert turn.plan is not None
    assert {goal.intent for goal in turn.plan.goals} >= {
        IntentName.GET_BALANCE,
        IntentName.CALCULATE_PAYE,
    }
    assert [artifact.tool for artifact in turn.artifacts] == ["calculate_paye_estimate"]
    assert turn.verdict["status"] == "partial"


class _SlowGateway(_ToGateway):
    """Each answer takes `seconds`. The caller gives up when its limit ends before."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
        super().__init__()
        self.now, self.seconds = 1000.0, seconds
        monkeypatch.setattr("time.monotonic", lambda: self.now)

    def pass_time(self, seconds: float) -> str:
        self.now += seconds
        return "ALLOW"

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        limit = request.extensions["timeout"]["read"]
        self.now += min(limit, self.seconds) + 0.001
        if limit < self.seconds:
            raise httpx.ReadTimeout("no answer in time", request=request)
        return super().handle_request(request)


def test_a_source_that_is_slow_but_answers_still_gives_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A question needs a search and the rates. Half of each answer would be no answer at all."""
    runtime = SSRAConversationRuntime(gateway=client_of(_SlowGateway(monkeypatch, 3.5)))
    turn = runtime.run_turn(
        make_conversation_event(
            "What excise rate applies to beer? What is the PAYE filing deadline?"
        )
    )
    assert turn.answer.citations
    assert turn.verdict is not None
    (left_open,) = turn.verdict["open_goals"]
    assert left_open["open_because"] == "failed", "it was asked, and the source was too slow"
    assert "asked for more than" not in " ".join(s.text for s in turn.answer.segments)


@pytest.mark.parametrize("slow_step", ["decide_step", "stop_switches"])
def test_a_call_that_was_never_sent_is_over_the_limit_and_no_fault_of_its_source(
    slow_step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time ends while the policy or the switches are asked, before the call."""
    link = _SlowGateway(monkeypatch, 0.1)
    runtime = SSRAConversationRuntime(gateway=client_of(link))

    def take_long(_: StepFacts) -> str:
        return link.pass_time(20.0)

    switches = runtime.gateway.stop_switches
    current = switches.current

    def read_switches_slowly() -> Any:
        link.pass_time(20.0)
        return current()

    if slow_step == "decide_step":
        monkeypatch.setattr(planner, "decide_step", take_long)
    else:
        monkeypatch.setattr(switches, "current", read_switches_slowly)
    turn = runtime.run_turn(
        make_conversation_event("What is the PAYE filing deadline? How do I register for a TIN?")
    )
    assert link.bodies == []
    assert turn.verdict is not None
    assert {goal["open_because"] for goal in turn.verdict["open_goals"]} == {"over_budget"}


def test_an_early_end_of_our_own_is_no_fault_of_the_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = _SlowGateway(monkeypatch, 0.3)
    client = client_of(link)

    def search(seconds_left: float) -> Any:
        budget = TurnBudget(deadline_monotonic=link.now + seconds_left)
        return client.invoke_tool(**SEARCH, budget=budget, call=PlannedCall.alone())

    for _ in range(5):
        with pytest.raises(SSRAError, match=r"transport error|time of this turn is over"):
            search(0.1)
    assert search(13.0)


def test_a_turn_without_time_is_not_told_that_it_asked_too_often(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def late(**_limits: Any) -> TurnBudget:
        return TurnBudget(deadline_monotonic=0.0)

    monkeypatch.setattr(ingress, "TurnBudget", late)
    with pytest.raises(SSRAError, match="time of this turn is over") as refused:
        ask(SSRAConversationRuntime(), "What is my balance?")
    assert refused.value.status_code == 503


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("knowledge.search_knowledge", {"query": "PAYE"}, 4.0),
        (
            "cases.create_case",
            {"summary": "x", "confirmation_token": "c", "idempotency_key": "i"},
            10.0,
        ),
    ],
)
def test_a_read_is_given_up_when_its_time_ends_and_a_write_is_not(
    tool: str, arguments: dict[str, Any], expected: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []

    def note(request: httpx.Request) -> httpx.Response:
        waits.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={"structuredContent": {"ok": True}, "provenance": {}})

    monkeypatch.setattr(mcp_client.time, "monotonic", lambda: 8.0)
    server, name = tool.split(".")
    client_of(httpx.MockTransport(note)).invoke_tool(
        server_name=server,
        tool_name=name,
        arguments=arguments,
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=OWNER,
        budget=TurnBudget(deadline_monotonic=12.0),
    )
    assert waits == [expected]
