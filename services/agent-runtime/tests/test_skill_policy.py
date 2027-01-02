"""Policy data decides what each skill may do, in the runtime and again at the gateway (ADR-067)."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from identity_issuer import ISSUER, SyntheticIssuer, write_jwks
from ssra_core import AuthLevel, IntentName, McpErrorCode, RiskTier, SSRAError, metrics
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.nodes import planner
from ssra_runtime.personal_totals import READS_SETTING, WRITES_SETTING
from ssra_runtime.skill_policy import (
    POLICY_FILES,
    ROOT,
    SKILL_POLICY,
    SKILLS_FILE,
    TIERS_FILE,
    SkillPolicy,
    load_skill_policy,
    policy_version,
)
from ssra_runtime.step_gate import StepGate
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.gateway_link import service_authorization
from ssra_security import (
    STEP_GRANT_META_KEY,
    ArgumentSource,
    InMemorySecurityReplayStore,
    PlannedCall,
    StepGrants,
    TokenExchangeService,
)
from ssra_testing import AsgiTestClient, make_conversation_event

OWNER, THREAD = "sub_taxpayer_amina_01", "thr_owner_1"
SERVICE_TOKEN = "s" * 32
SKILLS = (ROOT / SKILLS_FILE).read_text(encoding="utf-8")
SEARCH, BALANCE, CASE = "knowledge.search_knowledge", "ledger.get_balance", "cases.create_case"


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


# --- The file ---------------------------------------------------------------------------------------
def _policy(text: str) -> SkillPolicy:
    tiers = planner._POLICY  # pyright: ignore[reportPrivateUsage]
    return SkillPolicy(
        text,
        tool_tiers=tiers.tool_tiers,
        intent_tiers=tiers.intent_tiers,
        data_classes=dict.fromkeys(tiers.tool_tiers, "PUBLIC"),
    )


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("# What each skill", "# The Tier of each skill", "names a tier"),
        ("intents: [create_case]", "intents: [create_case, get_balance]", "get_balance"),
        ("guided_filing_and_payment, guided_tcc", "guided_filing_and_payment", "guided_tcc"),
        ("  - tcc.request_tcc\n", "", r"tcc\.request_tcc"),
        ("  - tcc.request_tcc\n", "  - tcc.request_tcc\n" * 2, r"tcc\.request_tcc"),
        ("closed:\n", f"closed:\n  - {BALANCE}\n", r"ledger\.get_balance"),
        ("closed:\n", "closed:\n  - ledger.pay_out\n", r"ledger\.pay_out"),
        (f"{CASE}: 1", f"{CASE}: 1\n      tcc.request_tcc: 1", "request_tcc|one tool"),
        ("target: tax-facts.list_tax_facts", f"target: {BALANCE}", "flow"),
        (f"{BALANCE}: 1", f"{BALANCE}: 0", "greater than or equal to 1"),
        (f"{BALANCE}: 1", f"{BALANCE}: many", "valid integer"),
        ("intents: [create_case]", "intents: [pay_out]", "pay_out|Input should be"),
        ("tcc.get_tcc_status: 1", f"tcc.get_tcc_status: 1\n      {SEARCH}: 1", "search_knowledge"),
        (f"      {BALANCE}: 1\n", f"      {BALANCE}: 1\n      {BALANCE}: 6\n", "stands twice"),
        ("  decline:\n", "  open_case: {}\n  decline:\n", "stands twice"),
        ("closed:\n", "closed: []\nclosed:\n", "stands twice"),
    ],
)
def test_a_file_that_breaks_a_rule_is_not_loaded(old: str, new: str, error: str) -> None:
    assert SKILLS.count(old) == 1
    _policy(SKILLS)
    with pytest.raises(ValueError, match=error):
        _policy(SKILLS.replace(old, new))


def _copy_of_the_files(folder: Path) -> Path:
    for name in POLICY_FILES:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, folder / name)
    return folder


@pytest.mark.parametrize(
    ("line", "second"),
    [
        ('  ledger.get_balance: "T1"\n', '  ledger.get_balance: "T0"\n'),
        ('  create_case: "T2"\n', '  create_case: "T0"\n'),
        ("    requires_confirmation: true\n", "    requires_confirmation: false\n"),
    ],
)
def test_a_key_that_stands_twice_in_the_tiers_is_not_loaded(
    line: str, second: str, tmp_path: Path
) -> None:
    """YAML keeps the last value, and somebody who reviews the file may see only the first."""
    tiers = _copy_of_the_files(tmp_path) / TIERS_FILE
    text = tiers.read_text(encoding="utf-8")
    assert line in text
    load_skill_policy(tmp_path)
    tiers.write_text(text.replace(line, line + second, 1), encoding="utf-8")
    with pytest.raises(ValueError, match="stands twice"):
        load_skill_policy(tmp_path)


def test_a_skill_that_writes_has_no_second_tool() -> None:
    text = SKILLS.replace("  - tcc.request_tcc\n", "")
    text = text.replace(f"{CASE}: 1", f"{CASE}: 1\n      tcc.request_tcc: 1")
    with pytest.raises(ValueError, match="may have one tool"):
        _policy(text)


def test_the_version_covers_every_file_that_decides(tmp_path: Path) -> None:
    assert {path.name for path in POLICY_FILES} == {
        "risk-tiers.yaml",
        "capabilities.yaml",
        "policy_gate.rego",
        "plan_step.rego",
        "capability.rego",
        "mcp-tool-hashes.lock.json",
    }
    version = policy_version(_copy_of_the_files(tmp_path))
    turn = SSRAConversationRuntime().run_turn(make_conversation_event("What is a TIN?"))
    assert turn.plan is not None
    assert turn.plan.policy_version == version
    for name in POLICY_FILES:
        text = (tmp_path / name).read_bytes()
        (tmp_path / name).write_bytes(text + b"\n")
        assert policy_version(tmp_path) != version, f"{name} does not count"
        (tmp_path / name).write_bytes(text)


# --- Before the call, in the runtime ----------------------------------------------------------------
def _ask(runtime: SSRAConversationRuntime, message: str, **more: Any) -> Any:
    event = make_conversation_event(message, thread_id=THREAD)
    return runtime.run_turn(event, auth_level=AuthLevel.T1_TIN_BOUND, subject_ref=OWNER, **more)


def test_the_runtime_makes_no_call_that_the_skill_may_not_make(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    assert _ask(runtime, "What is my balance?").artifacts
    closed = SKILLS.replace(f"      {BALANCE}: 1\n", "").replace(
        "closed:\n", f"closed:\n  - {BALANCE}\n"
    )
    monkeypatch.setattr(planner, "SKILL_POLICY", _policy(closed))

    def never(**_: Any) -> Any:
        raise AssertionError("the tool was called")

    monkeypatch.setattr(runtime.gateway.servers["ledger"], "handle_call_tool", never)
    with pytest.raises(SSRAError, match="TOOL_OF_THE_SKILL") as refused:
        _ask(runtime, "What is my balance?")
    assert refused.value.code is McpErrorCode.NOT_AUTHORIZED


def test_a_closed_tool_does_not_run_inside_the_runtime_either(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The demo and a local runtime have no gateway in front of their tools."""
    tools = GovernedMcpGatewayClient()

    def never(*_: Any, **__: Any) -> Any:
        raise AssertionError("the tool was called")

    for server in tools.servers.values():
        monkeypatch.setattr(server, "handle_call_tool", never)
    for tool in sorted(SKILL_POLICY.closed):
        server_name, tool_name = tool.split(".")
        with pytest.raises(SSRAError, match="No skill may use") as refused:
            tools.invoke_tool(
                server_name=server_name,
                tool_name=tool_name,
                arguments={},
                auth_level=AuthLevel.T3_STEP_UP,
                subject_ref=OWNER,
            )
        assert refused.value.status_code == 403


def _sources_of_a_call(
    message: str, monkeypatch: pytest.MonkeyPatch, **caller: Any
) -> dict[str, str]:
    """Return the origin of each argument of the first call, or of the card if there is one."""
    runtime, calls = SSRAConversationRuntime(), list[PlannedCall]()
    invoke_tool = runtime.gateway.invoke_tool

    def note(*, call: PlannedCall, **given: Any) -> Any:
        calls.append(call)
        return invoke_tool(call=call, **given)

    monkeypatch.setattr(runtime.gateway, "invoke_tool", note)
    turn = runtime.run_turn(make_conversation_event(message, thread_id=THREAD), **caller)
    card = turn.pending_confirmation
    return {s.name: s.origin for s in (card.sources if card is not None else calls[0].arguments)}


@pytest.mark.parametrize(
    ("message", "origins"),
    [
        ("Book an appointment", {"office_code": "code", "slot_id": "code"}),
        ("Book an appointment at Juba HQ", {"office_code": "person", "slot_id": "code"}),
        (
            "Book an appointment in Wau on 2099-03-02",
            {"office_code": "person", "slot_id": "person"},
        ),
        ("I want to report a scam", {"suspected_identifier": "code", "summary": "person"}),
        (
            "Report a scam: +211 999 000 111 asked me for cash",
            {"suspected_identifier": "person", "summary": "person"},
        ),
        (
            "Calculate withholding tax on 200,000 SSP",
            {"gross_amount_ssp": "person", "category": "code"},
        ),
        (
            "Calculate withholding tax on 200,000 SSP of rent",
            {"gross_amount_ssp": "person", "category": "person"},
        ),
        ("A man called me and asked for cash. Is this legitimate?", {"sender_id_or_url": "code"}),
        ("Is https://etax.nra.gov.ss/ an official portal?", {"account_or_portal": "person"}),
    ],
)
def test_a_value_that_the_person_did_not_name_is_not_called_theirs(
    message: str, origins: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = {"auth_level": AuthLevel.T1_TIN_BOUND, "subject_ref": OWNER}
    assert _sources_of_a_call(message, monkeypatch, **caller) == origins


@pytest.mark.parametrize(("message", "origin"), [("   ", "code"), ("What is PAYE?", "person")])
def test_what_is_searched_for_an_empty_message_is_not_called_theirs(
    message: str, origin: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _sources_of_a_call(message, monkeypatch)["query"] == origin


def test_staff_get_no_record_through_the_assistant_of_a_taxpayer() -> None:
    runtime = SSRAConversationRuntime()
    for message in ("What is my balance?", "Please open a support case for my eTax receipt"):
        event = make_conversation_event(message, thread_id=THREAD)
        staff: dict[str, Any] = {"auth_level": AuthLevel.STAFF_PASSKEY, "subject_ref": OWNER}
        try:
            turn = runtime.run_turn(event, **staff)
            pending = turn.pending_confirmation
            assert pending is not None, "a read gives no answer"
            staff |= {
                "confirmation_token": pending.token,
                "idempotency_key": pending.idempotency_key,
            }
            runtime.run_turn(event, **staff)
        except SSRAError as refused:
            assert refused.code is McpErrorCode.NOT_AUTHORIZED
            assert "CALLER_OF_THE_SKILL" in refused.message
        else:
            pytest.fail(f"staff got an answer to {message!r}")


# --- At the gateway, which does not take the word of the runtime ------------------------------------
def source(name: str, origin: str = "person", data_class: Any = "PUBLIC") -> ArgumentSource:
    return ArgumentSource(name=name, origin=origin, data_class=data_class)


class Gateway:
    """Sends the calls of a runtime that is faulty or taken over. It has the key for the grants."""

    def __init__(self, store: InMemorySecurityReplayStore | None = None) -> None:
        self.gate = StepGate(store or InMemorySecurityReplayStore())

    def call(
        self,
        intent: IntentName,
        tool: str,
        arguments: dict[str, Any] | None = None,
        sources: tuple[ArgumentSource, ...] = (),
        *,
        step: PlannedCall | None = None,
        level: AuthLevel = AuthLevel.T1_TIN_BOUND,
        who: str = OWNER,
        thread: str = THREAD,
        is_approved: bool = True,
        grant: str | None = None,
    ) -> str:
        """Make a call, and return its grant."""
        tier = planner._POLICY.tool_tiers[tool]  # pyright: ignore[reportPrivateUsage]
        call: dict[str, Any] = {"tool": tool, "tier": tier, "arguments": arguments or {}}
        grant = grant or StepGrants(SERVICE_TOKEN).sign(
            step or PlannedCall.alone(intent, sources), **call, subject_ref=who
        )
        self.gate.admit(
            grant,
            **call,
            is_read=tier in {RiskTier.T0, RiskTier.T1},
            auth_level=level,
            subject_ref=who,
            conversation_id=thread,
            is_approved=is_approved,
        )
        return grant

    def press(self, card: str, **who: Any) -> None:
        """Send the action of a card that the person confirmed."""
        sources = (source("confirmation_token"),)
        self.call(IntentName.CREATE_CASE, CASE, {"confirmation_token": card}, sources, **who)


def refused_checks(call: Callable[[], object]) -> set[str]:
    with pytest.raises(SSRAError) as refused:
        call()
    assert refused.value.code is McpErrorCode.NOT_AUTHORIZED
    assert refused.value.status_code == 403
    return set(refused.value.message.rpartition(": ")[2].split(", "))


def test_a_question_about_tax_gets_no_personal_record() -> None:
    """The record is the caller's own, the grant is signed, and no skill for this request reads it."""
    gateway = Gateway()
    gateway.call(IntentName.GET_BALANCE, BALANCE)
    checks = refused_checks(lambda: gateway.call(IntentName.KNOWLEDGE_QA, BALANCE))
    assert {"TOOL_OF_THE_SKILL", "TIER_OF_THE_REQUEST"} <= checks


CASE_WORDS = {"case_type": "INQUIRY", "summary": "my receipt is missing"}


@pytest.mark.parametrize(
    ("sources", "check"),
    [
        ((source("case_type", "code"),), "EACH_ARGUMENT_ONCE"),
        ((source("case_type", "code"), source("text")), "EACH_ARGUMENT_ONCE"),
        ((source("case_type"), source("summary"), source("summary")), "EACH_ARGUMENT_ONCE"),
        ((source("case_type", "code"), source("summary", "attachment")), "ORIGIN_OF_ARGUMENTS"),
        ((source("case_type", "code"), source("summary", "model")), "ORIGIN_OF_ARGUMENTS"),
        ((source("case_type"), source("summary", f"tool:{SEARCH}")), "ORIGIN_OF_ARGUMENTS"),
    ],
)
def test_a_write_needs_a_good_origin_for_each_argument_of_the_real_call(
    sources: tuple[ArgumentSource, ...], check: str
) -> None:
    gateway = Gateway()
    good = (source("case_type", "code"), source("summary", data_class="CONFIDENTIAL_TAXPAYER"))
    gateway.call(IntentName.CREATE_CASE, CASE, CASE_WORDS, good)
    checks = refused_checks(lambda: gateway.call(IntentName.CREATE_CASE, CASE, CASE_WORDS, sources))
    assert checks == {check}


def test_a_personal_record_does_not_go_into_a_public_search() -> None:
    gateway, words = Gateway(), {"query": "PAYE"}
    gateway.call(IntentName.KNOWLEDGE_QA, SEARCH, words, (source("query"),))
    secret = (source("query", data_class="CONFIDENTIAL_TAXPAYER"),)
    checks = refused_checks(lambda: gateway.call(IntentName.KNOWLEDGE_QA, SEARCH, words, secret))
    assert checks == {"CLASS_OF_ARGUMENTS"}


def test_a_step_makes_only_the_calls_that_its_skill_has() -> None:
    """The plan has 16 calls. The skill says how many of them may be searches of one step."""
    gateway, plan = Gateway(), PlannedCall.alone(IntentName.KNOWLEDGE_QA, ())
    for _ in range(2):
        gateway.call(IntentName.KNOWLEDGE_QA, SEARCH, step=plan)
    checks = refused_checks(lambda: gateway.call(IntentName.KNOWLEDGE_QA, SEARCH, step=plan))
    assert checks == {"CALLS_LEFT"}
    gateway.call(IntentName.KNOWLEDGE_QA, SEARCH, step=plan._replace(step_id="s2"))


@pytest.mark.parametrize(
    ("intent", "tool"), [(IntentName.GET_BALANCE, BALANCE), (IntentName.CREATE_CASE, CASE)]
)
def test_staff_with_the_reference_of_a_taxpayer_get_nothing(intent: IntentName, tool: str) -> None:
    staff = AuthLevel.STAFF_PASSKEY
    checks = refused_checks(lambda: Gateway().call(intent, tool, level=staff))
    assert checks == {"CALLER_OF_THE_SKILL"}


def test_in_observe_mode_a_call_outside_its_skill_is_counted_and_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused() -> float:
        name = 'step_decisions_total{decision="DENY",reason="outside_skill"} '
        return sum(
            float(line.rpartition(" ")[2])
            for line in metrics.to_prometheus().splitlines()
            if name in line
        )

    monkeypatch.setenv("SSRA_STEP_GRANTS", "observe")
    before = refused()
    Gateway().call(IntentName.KNOWLEDGE_QA, BALANCE)
    assert refused() == before + 1


# --- The gateway as a service -----------------------------------------------------------------------
class Service:
    def __init__(self, store: InMemorySecurityReplayStore | None = None) -> None:
        app = create_agentgateway_app(replay_store=store or InMemorySecurityReplayStore())
        self.client = AsgiTestClient(app)

    def send(
        self,
        method: str,
        server: str,
        params: dict[str, Any] | None = None,
        *,
        identity: str | None = None,
        grant: str | None = None,
        **headers: str,
    ) -> tuple[int, dict[str, Any]]:
        sent = {"Mcp-Method": method, "Mcp-Name": server, **headers}
        if service_authorization():
            sent["Authorization"] = f"Bearer {SERVICE_TOKEN}"
        if identity is not None:
            sent["X-SSRA-Identity-Token"] = identity
        answer = self.client.post(
            "/mcp",
            headers=sent,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": method,
                "params": params or {},
                "_meta": {STEP_GRANT_META_KEY: grant} if grant is not None else {},
            },
        )
        return answer.status_code, answer.json()


@pytest.mark.parametrize("mode", ["observe", "enforce", "observe without a service token"])
def test_a_closed_tool_answers_nobody_in_any_mode(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSRA_STEP_GRANTS", mode.split()[0])
    if "without" in mode:
        for name in ("SSRA_GATEWAY_INTERNAL_TOKEN", "SSRA_IDENTITY_JWKS_FILE"):
            monkeypatch.delenv(name)
    service = Service()
    for tool in sorted(SKILL_POLICY.closed):
        server, name = tool.split(".")
        grant = StepGrants(SERVICE_TOKEN).sign(
            PlannedCall.alone(IntentName.KNOWLEDGE_QA, ()),
            tool=tool,
            tier=RiskTier.T0,
            arguments={},
            subject_ref=None,
        )
        status, answer = service.send(
            "tools/call", server, {"name": name, "arguments": {}}, grant=grant
        )
        assert (status, answer["error"]["code"]) == (403, "NOT_AUTHORIZED"), tool
        assert "No skill may use" in answer["error"]["message"]


def test_two_hundred_plans_do_not_make_two_hundred_reads(issuer: SyntheticIssuer) -> None:
    store = InMemorySecurityReplayStore()
    services = [Service(store), Service(store)]
    identity = issuer.token(sub=OWNER, thread_id=THREAD)
    statuses: list[int] = []
    for number in range(200):
        grant = StepGrants(SERVICE_TOKEN).sign(
            PlannedCall.alone(IntentName.GET_BALANCE, ()),
            tool=BALANCE,
            tier=RiskTier.T1,
            arguments={},
            subject_ref=OWNER,
        )
        status, _ = services[number % 2].send(
            "tools/call",
            "ledger",
            {"name": "get_balance", "arguments": {}},
            identity=identity,
            grant=grant,
        )
        statuses.append(status)
    assert statuses == [200] * 40 + [429] * 160


PUBLIC_TOOLS = {
    "knowledge.search_knowledge",
    "tax-facts.list_tax_facts",
    "tax-facts.calculate_paye_estimate",
    "tax-facts.calculate_withholding_estimate",
    "customs.lookup_tariff",
    "customs.estimate_duties",
    "official-channels.verify_payment_account",
    "official-channels.verify_sender",
}
TOOLS_OF_A_TAXPAYER = {
    "ledger.get_balance",
    "ledger.get_filing_status",
    "tcc.get_tcc_status",
    "customs.get_declaration_status",
    "official-channels.report_scam",
    "cases.create_case",
    "appointments.book_appointment",
}


def _listed(service: Service, *, identity: str | None = None) -> set[str]:
    registered = planner._POLICY.tool_tiers  # pyright: ignore[reportPrivateUsage]
    tools: set[str] = set()
    for server in sorted({tool.split(".")[0] for tool in registered}):
        status, answer = service.send("tools/list", server, identity=identity)
        assert status == 200
        tools |= {f"{server}.{tool['name']}" for tool in answer["tools"]}
    return tools


def test_the_list_shows_the_open_tools_that_this_caller_may_use(issuer: SyntheticIssuer) -> None:
    service = Service()
    identity = issuer.token(sub=OWNER, thread_id=THREAD)
    # Twice, because the second list comes out of the store of the first.
    for _ in range(2):
        assert _listed(service) == PUBLIC_TOOLS
        assert _listed(service, identity=identity) == PUBLIC_TOOLS | TOOLS_OF_A_TAXPAYER


def test_the_list_believes_no_level_that_nobody_proved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSRA_IDENTITY_JWKS_FILE")
    monkeypatch.delenv("SSRA_IDENTITY_ISSUER")
    client = AsgiTestClient(create_agentgateway_app())

    def listed(**headers: str) -> list[str]:
        answer = client.post(
            "/mcp",
            headers={"Mcp-Method": "tools/list", "Mcp-Name": "ledger", **headers},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert answer.status_code == 200
        return [tool["name"] for tool in answer.json()["tools"]]

    def bearer(level: AuthLevel) -> str:
        token = TokenExchangeService().mint_exchanged_token(
            audience="mcp-ledger", auth_level=level, subject_ref=OWNER, conversation_id=THREAD
        )
        return f"Bearer {token}"

    assert listed(Authorization=bearer(AuthLevel.T1_TIN_BOUND)) == [
        "get_balance",
        "get_filing_status",
    ]
    assert listed(**{"X-SSRA-Auth-Level": "T1_TIN_BOUND"}) == []
    for level in (AuthLevel.STAFF_PASSKEY, AuthLevel.OTP_PHONE):
        assert listed(Authorization=bearer(level)) == []


@pytest.mark.parametrize(
    "method",
    [
        *("tasks/create", "tasks/get", "tasks/update", "tasks/cancel", "tasks/anything"),
        "elicitation/create",
    ],
)
def test_a_method_that_no_skill_uses_is_refused(method: str, issuer: SyntheticIssuer) -> None:
    status, answer = Service().send(
        method,
        "ledger",
        {"operation": "audit_export", "requestedSchema": {"type": "object", "properties": {}}},
        identity=issuer.token(sub=OWNER, thread_id=THREAD),
    )
    assert status == 400
    assert answer["error"]["code"] == "VALIDATION_FAILED"
    assert "no skill uses it" in answer["error"]["message"]


def test_the_gateway_does_not_offer_what_it_refuses() -> None:
    status, answer = Service().send("server/discover", "ledger")
    assert status == 200
    assert set(answer["capabilities"]) == {"tools"}


# --- Totals -----------------------------------------------------------------------------------------
def _is_over(call: Callable[[], object]) -> bool:
    try:
        call()
    except SSRAError as refused:
        assert refused.code is McpErrorCode.RATE_LIMITED
        assert refused.status_code == 429
        return True
    return False


@pytest.mark.parametrize(
    ("intent", "tool", "setting", "start"),
    [
        (IntentName.GET_BALANCE, BALANCE, READS_SETTING, 40),
        (IntentName.CREATE_CASE, CASE, WRITES_SETTING, 5),
    ],
)
def test_the_total_counts_the_person_and_the_conversation(
    intent: IntentName, tool: str, setting: str, start: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def calls_until_refused(gateway: Gateway, **who: Any) -> int:
        number = 0
        while number <= 50 and not _is_over(lambda: gateway.call(intent, tool, **who)):
            number += 1
        return number

    gateway = Gateway()
    assert calls_until_refused(gateway) == start
    assert calls_until_refused(gateway, thread="thr_other_1") == 0, "the same person"
    assert calls_until_refused(gateway, who="sub_other") == 0, "the same conversation"
    assert calls_until_refused(gateway, who="sub_other", thread="thr_other_2") == start
    gateway.call(IntentName.KNOWLEDGE_QA, SEARCH)

    monkeypatch.setenv(setting, "2")
    assert calls_until_refused(Gateway()) == 2
    for wrong in ("0", "-1", "many", "2.5"):
        monkeypatch.setenv(setting, wrong)
        with pytest.raises(SSRAError, match=setting):
            Gateway()


def test_no_ten_minutes_hold_more_reads_than_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2027, 1, 2, 9, 4, 50).timestamp()
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setenv(READS_SETTING, "3")
    gateway = Gateway()
    passed: list[float] = []
    for _ in range(400):  # A caller who tries every ten seconds, also while they are refused.
        if not _is_over(lambda: gateway.call(IntentName.GET_BALANCE, BALANCE)):
            passed.append(now)
        now += 10
    assert all(later - first > 600 for first, later in zip(passed, passed[3:], strict=False))
    assert len(passed) >= 3 * 4, "refused calls do not count, so the caller is served again"


def test_a_call_that_a_policy_refuses_leaves_the_total_as_it_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(READS_SETTING, "2")
    monkeypatch.setenv(WRITES_SETTING, "1")
    gateway, plan = Gateway(), PlannedCall.alone(IntentName.GET_BALANCE, ())
    gateway.call(IntentName.GET_BALANCE, BALANCE, step=plan)
    for _ in range(3):
        refused_checks(lambda: gateway.call(IntentName.KNOWLEDGE_QA, BALANCE))
        assert refused_checks(lambda: gateway.call(IntentName.GET_BALANCE, BALANCE, step=plan)) == {
            "CALLS_LEFT"
        }
        with pytest.raises(SSRAError, match="AWAIT_APPROVAL"):
            gateway.call(IntentName.CREATE_CASE, CASE, is_approved=False)
    gateway.call(IntentName.GET_BALANCE, BALANCE)
    gateway.call(IntentName.CREATE_CASE, CASE)
    assert _is_over(lambda: gateway.call(IntentName.GET_BALANCE, BALANCE))
    assert _is_over(lambda: gateway.call(IntentName.CREATE_CASE, CASE))


def test_calls_at_the_same_time_do_not_pass_the_total_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(READS_SETTING, "5")
    gateway = Gateway()
    with ThreadPoolExecutor(8) as threads:
        tries = [
            threads.submit(_is_over, lambda: gateway.call(IntentName.GET_BALANCE, BALANCE))
            for _ in range(40)
        ]
    assert sum(not refused.result() for refused in tries) == 5


def test_a_call_that_a_later_one_overtakes_is_counted_with_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first call reads the clock, and the next piece of time begins before it is counted."""
    now = datetime(2027, 1, 2, 9, 4, 59).timestamp()
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setenv(READS_SETTING, "1")

    class Slow(InMemorySecurityReplayStore):
        overtake: Callable[[], object] | None = None

        def count_within(self, *args: Any, **limits: Any) -> bool:
            if (overtake := self.overtake) is not None:
                self.overtake = None
                overtake()
            return super().count_within(*args, **limits)

    store = Slow()
    gateway = Gateway(store)

    def a_second_later() -> None:
        nonlocal now
        now += 1
        assert not _is_over(lambda: gateway.call(IntentName.GET_BALANCE, BALANCE))

    store.overtake = a_second_later
    assert _is_over(lambda: gateway.call(IntentName.GET_BALANCE, BALANCE))
    assert store.overtake is None


def test_a_card_that_is_pressed_again_counts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WRITES_SETTING, "2")
    gateway = Gateway()
    for _ in range(5):
        gateway.press("first card")
    gateway.press("second card")
    assert _is_over(lambda: gateway.press("third card"))
    gateway.press("first card")
    assert _is_over(lambda: gateway.press("first card", who="sub_other")), "another person"
    assert _is_over(lambda: gateway.press("first card", thread="thr_other_1")), "another place"


def test_presses_of_one_card_at_the_same_time_count_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(WRITES_SETTING, "2")
    gateway = Gateway()
    with ThreadPoolExecutor(8) as threads:
        tries = [threads.submit(_is_over, lambda: gateway.press("first card")) for _ in range(40)]
    assert not any(refused.result() for refused in tries)
    gateway.press("second card")
    assert _is_over(lambda: gateway.press("third card"))


def test_a_grant_is_good_for_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway tries a read again itself, so a grant that comes twice is no second attempt."""
    gateway, passed = Gateway(), 0
    for _ in range(50):
        try:
            grant = gateway.call(IntentName.GET_BALANCE, BALANCE)
        except SSRAError:
            break
        passed += 1
        for thread in (THREAD, "thr_other_1"):
            assert _is_over(
                lambda grant=grant, thread=thread: gateway.call(
                    IntentName.GET_BALANCE, BALANCE, grant=grant, thread=thread
                )
            )
    assert passed == 40


def test_without_the_store_of_the_totals_only_public_reads_go_on() -> None:
    class NoTotals(InMemorySecurityReplayStore):
        def count_within(self, *_: object, **__: object) -> bool:
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)

    gateway = Gateway(NoTotals())
    gateway.call(IntentName.KNOWLEDGE_QA, SEARCH)
    for intent, tool in ((IntentName.GET_BALANCE, BALANCE), (IntentName.CREATE_CASE, CASE)):
        with pytest.raises(SSRAError) as refused:
            gateway.call(intent, tool)
        assert refused.value.status_code == 503


def test_in_observe_mode_a_total_is_counted_and_stops_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_STEP_GRANTS", "observe")
    monkeypatch.setenv(READS_SETTING, "1")
    gateway = Gateway()
    for _ in range(3):
        gateway.call(IntentName.GET_BALANCE, BALANCE)
