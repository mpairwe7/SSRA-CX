"""The stop switches: what they stop, how fast, and what happens when nobody can read them."""

from __future__ import annotations

import pytest
from ssra_core import McpErrorCode, RiskTier, SSRAError
from ssra_security import InMemorySecurityReplayStore, StopKind, StopSwitches
from ssra_security.stop_switches import Stops


class _Store(InMemorySecurityReplayStore):
    """A shared store that can become silent, and that counts how often it is asked."""

    def __init__(self) -> None:
        super().__init__()
        self.is_silent = False
        self.reads = 0

    def read_fields(self, namespace: str, key: str) -> dict[str, str]:
        self.reads += 1
        if self.is_silent:
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)
        return super().read_fields(namespace, key)


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store() -> _Store:
    return _Store()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def service(store: _Store, clock: _Clock) -> StopSwitches:
    """The switches as one service sees them."""
    return StopSwitches(store, clock=clock)


@pytest.fixture
def operator(store: _Store) -> StopSwitches:
    """The same switches in another process."""
    return StopSwitches(store)


def test_nothing_is_stopped_at_first(service: StopSwitches) -> None:
    stops = service.current()
    assert not stops.stops_tool("ledger", "get_balance", RiskTier.T1)
    assert not stops.stops_channel("web")
    assert not stops.stops_model("any")
    assert stops.service_level == 1


@pytest.mark.parametrize(
    ("name", "stopped"),
    [
        ("ledger.get_balance", {"ledger.get_balance"}),
        ("ledger.*", {"ledger.get_balance", "ledger.get_assessments"}),
        ("writes", {"cases.create_case", "appointments.book_appointment"}),
        (
            "*",
            {
                "ledger.get_balance",
                "ledger.get_assessments",
                "cases.create_case",
                "appointments.book_appointment",
                "knowledge.search",
            },
        ),
    ],
)
def test_a_tool_switch_stops_what_it_names(
    name: str, stopped: set[str], service: StopSwitches, operator: StopSwitches
) -> None:
    operator.stop(StopKind.TOOL, name, reason="drill", by="officer")
    tools = {
        "ledger.get_balance": RiskTier.T1,
        "ledger.get_assessments": RiskTier.T1,
        "cases.create_case": RiskTier.T3,
        "appointments.book_appointment": RiskTier.T2,
        "knowledge.search": RiskTier.T0,
    }
    stops = service.current()
    seen = {
        t for t, tier in tools.items() if stops.stops_tool(t.split(".")[0], t.split(".")[1], tier)
    }
    assert seen == stopped
    assert not stops.stops_channel("web")
    assert stops.service_level == 1


def test_another_process_sees_a_stop_and_its_end_within_two_seconds(
    service: StopSwitches, operator: StopSwitches, store: _Store, clock: _Clock
) -> None:
    service.current()
    operator.stop(StopKind.CHANNEL, "web", reason="drill", by="officer")
    operator.stop(StopKind.MODEL, "m1", reason="drill", by="officer")
    clock.now += 1.9
    reads = store.reads
    assert not service.current().stops_channel("web")
    assert store.reads == reads, "a busy service does not ask for every call"
    clock.now += 0.1
    stops = service.current()
    assert stops.stops_channel("web") and not stops.stops_channel("sms")
    assert stops.stops_model("m1") and not stops.stops_model("m2")
    operator.resume(StopKind.CHANNEL, "web")
    clock.now += 2
    assert not service.current().stops_channel("web")


def test_a_short_silence_changes_nothing_and_a_long_one_stops_the_taxpayer_tools(
    service: StopSwitches, operator: StopSwitches, store: _Store, clock: _Clock
) -> None:
    operator.stop(StopKind.TOOL, "ledger.get_balance", reason="drill", by="officer")
    service.current()
    store.is_silent = True
    clock.now += 60
    stops = service.current()
    assert stops.is_known
    assert stops.stops_tool("ledger", "get_balance", RiskTier.T1)
    assert not stops.stops_tool("tcc", "get_tcc_status", RiskTier.T1)
    clock.now += 2
    stops = service.current()
    assert not stops.is_known
    assert all(stops.stops_tool("x", "y", t) for t in (RiskTier.T1, RiskTier.T2, RiskTier.T3))
    assert not stops.stops_tool("knowledge", "search", RiskTier.T0)
    assert stops.stops_model("any")
    assert not stops.stops_channel("web")
    assert stops.service_level == 4
    store.is_silent = False
    clock.now += 2
    stops = service.current()
    assert stops.is_known
    assert not stops.stops_tool("tcc", "get_tcc_status", RiskTier.T1)
    assert stops.stops_tool("ledger", "get_balance", RiskTier.T1)


def test_a_silent_store_does_not_raise_a_lower_service_level(
    service: StopSwitches, operator: StopSwitches, store: _Store, clock: _Clock
) -> None:
    operator.set_service_level(5, reason="drill", by="officer")
    service.current()
    store.is_silent = True
    clock.now += 62
    assert service.current().service_level == 5


def test_a_service_that_never_read_the_switches_starts_careful(
    service: StopSwitches, store: _Store
) -> None:
    store.is_silent = True
    stops = service.current()
    assert not stops.is_known
    assert stops.stops_tool("ledger", "get_balance", RiskTier.T1)


def test_an_unconfirmed_list_leaves_only_public_answers(
    operator: StopSwitches, store: _Store, clock: _Clock
) -> None:
    service = StopSwitches(store, clock=clock, needs_confirmation=True)
    assert service.current().stops_tool("ledger", "get_balance", RiskTier.T1)
    assert not service.current().stops_tool("knowledge", "search", RiskTier.T0)
    operator.confirm(by="officer")
    clock.now += 2
    assert not service.current().stops_tool("ledger", "get_balance", RiskTier.T1)


def test_a_store_that_lost_its_data_lifts_no_stop(
    operator: StopSwitches, store: _Store, clock: _Clock
) -> None:
    service = StopSwitches(store, clock=clock, needs_confirmation=True)
    operator.stop(StopKind.CHANNEL, "web", reason="drill", by="officer")
    operator.confirm(by="officer")
    assert service.current().is_known
    for name in store.read_fields("stop", "switches"):
        store.write_field("stop", "switches", name, None)
    operator.stop(StopKind.CHANNEL, "sms", reason="drill", by="officer")
    clock.now += 2
    stops = service.current()
    assert not stops.is_known
    assert stops.stops_channel("web") and stops.stops_channel("sms")
    operator.confirm(by="officer")
    clock.now += 2
    assert service.current().is_known
    assert not service.current().stops_channel("web")


@pytest.mark.parametrize(("earlier", "later", "counts"), [(5, 4, 5), (4, 5, 5), (None, 4, 4)])
def test_until_the_list_is_confirmed_the_lower_service_counts(
    earlier: int | None,
    later: int,
    counts: int,
    operator: StopSwitches,
    store: _Store,
    clock: _Clock,
) -> None:
    service = StopSwitches(store, clock=clock, needs_confirmation=True)
    operator.confirm(by="officer")
    if earlier is not None:
        operator.set_service_level(earlier, reason="drill", by="officer")
    service.current()
    for name in store.read_fields("stop", "switches"):
        store.write_field("stop", "switches", name, None)
    operator.set_service_level(later, reason="drill", by="officer")
    clock.now += 2
    assert service.current().service_level == counts
    operator.confirm(by="officer")
    clock.now += 2
    assert service.current().service_level == later


def test_a_change_that_could_not_be_reported_is_reported_later_and_counts_at_once(
    service: StopSwitches, operator: StopSwitches, clock: _Clock
) -> None:
    reported: list[list[str]] = []
    is_full = True

    def report(stops: Stops) -> None:
        if is_full:
            raise OSError("no space left")
        reported.append(sorted(stops.records))

    service.on_change = report
    operator.stop(StopKind.CHANNEL, "sms", reason="drill", by="officer")
    assert service.current().stops_channel("sms")
    for number in range(1, 2000):
        if number % 2:
            operator.resume(StopKind.CHANNEL, "sms")
        else:
            operator.stop(StopKind.CHANNEL, "sms", reason="drill", by="officer")
        clock.now += 2
        assert service.current().stops_channel("sms") is (number % 2 == 0)
    assert reported == []
    is_full = False
    for _ in range(3):
        clock.now += 2
        service.current()
    assert reported == [["channel:sms"], []] * 1000, "also each stop that was lifted again"


def test_a_record_that_cannot_be_read_still_stops(service: StopSwitches, store: _Store) -> None:
    store.write_field("stop", "switches", "tool:ledger.get_balance", "{broken")
    store.write_field("stop", "switches", "level:service", "{broken")
    stops = service.current()
    assert stops.stops_tool("ledger", "get_balance", RiskTier.T1)
    assert stops.service_level == 5


def test_a_stop_keeps_its_reason_and_its_author(
    service: StopSwitches, operator: StopSwitches
) -> None:
    operator.stop(StopKind.MODEL, "m1", reason="wrong numbers", by="officer 7")
    record = service.current().records["model:m1"]
    assert (record.reason, record.by, record.level) == ("wrong numbers", "officer 7", None)
