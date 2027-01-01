"""The operator's command. It changes a real store only, never the memory of its own process."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from ssra_core import McpErrorCode, SSRAError
from ssra_security import InMemorySecurityReplayStore, StopSwitches, ValkeySecurityReplayStore
from ssra_security.operate_switches import main


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> InMemorySecurityReplayStore:
    store = InMemorySecurityReplayStore()

    def from_env(**_more: object) -> InMemorySecurityReplayStore:
        return store

    monkeypatch.setattr(ValkeySecurityReplayStore, "from_env", from_env)
    return store


ROOT = Path(__file__).resolve().parents[3]
WHY = ["--by", "officer 7", "--reason", "wrong balances"]


def test_what_is_switched_off_can_be_switched_on_again(
    store: InMemorySecurityReplayStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["off", "tool", "ledger.*", *WHY]) == 0
    assert main(["level", "4", *WHY]) == 0
    assert "officer 7: wrong balances" in capsys.readouterr().out
    stops = StopSwitches(store).current()
    assert sorted(stops.records) == ["level:service", "tool:ledger.*"]
    assert stops.service_level == 4
    assert main(["on", "tool", "ledger.*"]) == 0
    assert main(["level", "1", *WHY]) == 0
    assert main(["list"]) == 0
    assert "0 switch(es) set, service level 1.\nNobody has confirmed" in capsys.readouterr().out
    assert main(["confirm", "--by", "officer 7"]) == 0
    assert capsys.readouterr().out.endswith("0 switch(es) set, service level 1.\n")
    assert StopSwitches(store).current().records == {}


@pytest.mark.parametrize(
    ("kind", "name"), [("tool", "leger.get_balance"), ("tool", "ledger"), ("channel", "sns")]
)
def test_a_misspelled_name_is_refused(
    kind: str, name: str, store: InMemorySecurityReplayStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["off", kind, name, *WHY]) == 2
    assert f"There is no {kind} '{name}'" in capsys.readouterr().err
    assert StopSwitches(store).current().records == {}


def test_any_model_can_be_stopped(
    store: InMemorySecurityReplayStore, capsys: pytest.CaptureFixture[str]
) -> None:
    """The names of the models are settings of a stack, so the command does not know them."""
    assert main(["off", "model", "some/model-1", *WHY]) == 0
    assert "Nobody checks the name of a model" in capsys.readouterr().err
    assert StopSwitches(store).current().stops_model("some/model-1")
    assert not StopSwitches(store).current().stops_model("another")
    assert main(["off", "model", "*", *WHY]) == 0
    assert capsys.readouterr().err == ""
    assert StopSwitches(store).current().stops_model("another")


def test_a_list_that_can_no_longer_be_read_is_not_shown_as_empty(
    store: InMemorySecurityReplayStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The store answers once, for the confirmation, and then no more."""
    answers = [dict[str, str]()]

    def read_fields(_namespace: str, _key: str) -> dict[str, str]:
        if not answers:
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)
        return answers.pop()

    monkeypatch.setattr(store, "read_fields", read_fields)
    assert main(["list"]) == 1
    shown = capsys.readouterr()
    assert shown.out == ""
    assert "cannot be read" in shown.err


def test_a_missing_answer_is_not_called_no_change(
    store: InMemorySecurityReplayStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def silent(_namespace: str, _key: str) -> dict[str, str]:
        raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)

    with monkeypatch.context() as patch:
        patch.setattr(store, "read_fields", silent)
        assert main(["off", "channel", "sms", *WHY]) == 1
    shown = capsys.readouterr().err
    assert "Nobody knows whether this worked" in shown
    assert "Nothing was changed" not in shown
    assert StopSwitches(store).current().stops_channel("sms")


def test_every_command_of_the_runbook_works(store: InMemorySecurityReplayStore) -> None:
    text = (ROOT / "docs/runbooks/README.md").read_text(encoding="utf-8")
    commands = re.findall(r"`task switches -- ([^`]+)`", text)
    assert {line.split()[0] for line in commands} == {"off", "on", "level", "list", "confirm"}
    for line in commands:
        assert main(shlex.split(line)) == 0, line


def test_a_stop_without_a_reason_is_refused(store: InMemorySecurityReplayStore) -> None:
    with pytest.raises(SystemExit):
        main(["off", "tool", "writes", "--by", "officer 7"])
    assert main(["off", "tool", "writes", "--by", "officer 7", "--reason", ""]) == 1
    assert StopSwitches(store).current().records == {}


def test_without_the_store_of_a_stack_nothing_is_claimed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("SSRA_VALKEY_URL", raising=False)
    assert main(["off", "tool", "writes", *WHY]) == 2
    monkeypatch.setenv("SSRA_VALKEY_URL", "redis://127.0.0.1:1")
    assert main(["off", "tool", "writes", *WHY]) == 1
    assert main(["list"]) == 1
    assert capsys.readouterr().out == ""
