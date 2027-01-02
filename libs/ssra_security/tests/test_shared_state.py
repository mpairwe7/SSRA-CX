"""The counters and switches that all processes share, in memory and in Valkey.

Set `SSRA_TEST_VALKEY_URL` to run the same tests against a real server:

    podman run --rm -p 127.0.0.1:6390:6379 <the valkey image of docker-compose.yml>
    SSRA_TEST_VALKEY_URL=redis://127.0.0.1:6390 uv run pytest libs/ssra_security/tests/test_shared_state.py
"""

from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from ssra_core import SSRAError
from ssra_security import InMemorySecurityReplayStore, SharedState, ValkeySecurityReplayStore

_VALKEY_URL = os.environ.get("SSRA_TEST_VALKEY_URL", "")


@pytest.fixture(
    params=[
        "memory",
        pytest.param(
            "valkey", marks=pytest.mark.skipif(not _VALKEY_URL, reason="no SSRA_TEST_VALKEY_URL")
        ),
    ]
)
def state(request: pytest.FixtureRequest) -> SharedState:
    if request.param == "memory":
        return InMemorySecurityReplayStore()
    return ValkeySecurityReplayStore(url=_VALKEY_URL, key_prefix=f"test:{uuid.uuid4().hex}:")


def test_a_sum_grows_until_nothing_was_added_for_a_while(state: SharedState) -> None:
    assert [state.add_until_quiet("budget", "a", n, 1) for n in (3, 0, 4)] == [3, 3, 7]
    assert state.add_until_quiet("budget", "b", 1, 1) == 1, "another key has its own sum"
    time.sleep(0.6)
    assert state.add_until_quiet("budget", "a", 1, 1) == 8
    time.sleep(0.6)
    assert state.add_until_quiet("budget", "a", 0, 1) == 8, "an event makes the time longer"
    time.sleep(0.6)
    assert state.add_until_quiet("budget", "a", 0, 1) == 0, "reading does not make it longer"
    assert state.add_until_quiet("budget", "a", 1, 1) == 1


def test_one_more_counts_in_every_group_or_in_none(state: SharedState) -> None:
    def one_more(*groups: tuple[str, ...], once: str | None = None) -> bool:
        return state.count_within("totals", groups, limit=2, quiet_seconds=1, once=once)

    def sums(*keys: str) -> list[int]:
        return [state.add_until_quiet("totals", key, 0, 1) for key in keys]

    assert one_more(("person:1", "person:0"), ("place:1", "place:0"))
    assert one_more(("person:2", "person:1"), ("other:2", "other:1"))
    assert not one_more(("new:2", "new:1"), ("person:2", "person:1")), "the older piece counts too"
    assert sums("person:1", "person:2", "place:1", "other:2", "new:2") == [1, 1, 1, 1, 0]

    assert one_more(("a", "b"), once="card")
    assert one_more(("a", "b"), once="card"), "the same card again"
    assert sums("a") == [1]
    assert one_more(("a", "b"))
    assert one_more(("a", "b"), once="card"), "it was counted before the limit was reached"
    assert not one_more(("a", "b"), once="another card")
    assert sums("a") == [2]
    time.sleep(1.1)
    assert one_more(("a", "b"), once="another card"), "a refused card was not remembered"
    assert sums("a") == [1]


def test_two_at_the_same_time_are_not_both_the_last_one(state: SharedState) -> None:
    """Also when one of them already counts in the next piece of time."""

    def one_more(number: int) -> bool:
        piece = number % 2
        group = (f"p:{piece}", f"p:{1 - piece}")
        return state.count_within("totals", [group], limit=5, quiet_seconds=60, once=None)

    with ThreadPoolExecutor(8) as threads:
        assert sum(threads.map(one_more, range(40))) == 5


def test_a_field_stays_until_it_is_removed(state: SharedState) -> None:
    assert state.read_fields("stop", "switches") == {}
    state.write_field("stop", "switches", "tool:a", "reason with spaces\r\nand a line")
    state.write_field("stop", "switches", "tool:b", "Türkçe")
    assert state.read_fields("stop", "switches") == {
        "tool:a": "reason with spaces\r\nand a line",
        "tool:b": "Türkçe",
    }
    state.write_field("stop", "switches", "tool:a", None)
    state.write_field("stop", "switches", "tool:a", None)
    assert state.read_fields("stop", "switches") == {"tool:b": "Türkçe"}


def test_a_full_memory_store_refuses_new_windows_and_keeps_the_old_ones() -> None:
    state = InMemorySecurityReplayStore(max_entries=1)
    state.add_until_quiet("budget", "a", 1, 60)
    with pytest.raises(SSRAError):
        state.add_until_quiet("budget", "b", 1, 60)
    assert state.add_until_quiet("budget", "a", 1, 60) == 2
    with pytest.raises(SSRAError):
        state.count_within("budget", [("a",), ("b",)], limit=9, quiet_seconds=60, once=None)
    assert state.add_until_quiet("budget", "a", 0, 60) == 2, "nothing was counted"


def test_an_unreachable_server_is_an_error_and_not_a_zero() -> None:
    state = ValkeySecurityReplayStore(url="redis://127.0.0.1:1", timeout_seconds=0.2)
    for call in (
        lambda: state.add_until_quiet("budget", "a", 1, 60),
        lambda: state.count_within("totals", [("a",)], limit=1, quiet_seconds=60, once=None),
        lambda: state.read_fields("stop", "switches"),
        lambda: state.write_field("stop", "switches", "tool:a", "x"),
    ):
        with pytest.raises(SSRAError) as refused:
            call()
        assert refused.value.status_code == 503


@contextmanager
def _server_that_says(*parts: bytes) -> Generator[ValkeySecurityReplayStore]:
    """Give a store whose server answers the first command with these bytes, part by part."""
    with socket.create_server(("127.0.0.1", 0)) as server:

        def answer() -> None:
            connection, _ = server.accept()
            with connection:
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                connection.recv(4096)
                for part in parts:
                    connection.sendall(part)
                    time.sleep(0.02)

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        yield ValkeySecurityReplayStore(url=f"redis://127.0.0.1:{server.getsockname()[1]}")
        thread.join(timeout=5)


def test_a_record_is_read_also_when_it_arrives_in_parts() -> None:
    whole = "*4\r\n$6\r\ntool:a\r\n$8\r\nTürkçe\r\n$6\r\ntool:b\r\n$0\r\n\r\n".encode()
    with _server_that_says(whole[:3], whole[3:30], whole[30:]) as state:
        assert state.read_fields("stop", "switches") == {"tool:a": "Türkçe", "tool:b": ""}


@pytest.mark.parametrize(
    "answer",
    [
        b"*1\r\n$1\r\na\r\n",
        b":1\r\n",
        b"$-1\r\n",
        b"*-1\r\n",
        b"*99999999\r\n",
        b"*2\r\n$1\r\na\r\n",
    ],
)
def test_an_answer_that_is_no_record_does_not_read_as_nothing_stopped(answer: bytes) -> None:
    with _server_that_says(answer) as state, pytest.raises(SSRAError) as refused:
        state.read_fields("stop", "switches")
    assert refused.value.status_code == 503


@pytest.mark.parametrize("answer", [b"$1\r\n7\r\n", b"$-1\r\n", b"*0\r\n"])
def test_an_answer_that_is_no_number_does_not_count_as_zero(answer: bytes) -> None:
    with _server_that_says(answer) as state, pytest.raises(SSRAError) as refused:
        state.add_until_quiet("budget", "a", 1, 60)
    assert refused.value.status_code == 503


@pytest.mark.parametrize(
    ("answer", "is_answering"),
    [(b"+PONG\r\n", True), (b"-NOAUTH Authentication required.\r\n", False), (b"", False)],
)
def test_a_server_answers_only_if_this_service_may_ask_it(
    answer: bytes, is_answering: bool
) -> None:
    with _server_that_says(answer) as state:
        assert state.is_answering() is is_answering


def test_a_missing_right_is_named_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    """Valkey is there and refuses. The log must not make that look like an outage."""
    says = b"-NOPERM User ssra has no permissions to run 'hgetall'\r\n"
    with _server_that_says(says) as state, pytest.raises(SSRAError) as refused:
        state.read_fields("stop", "switches")
    assert refused.value.status_code == 503
    assert caplog.messages == ["valkey_refused_command command=HGETALL code=NOPERM"]
