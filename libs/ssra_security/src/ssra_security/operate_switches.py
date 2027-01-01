"""Stop or start a tool, a channel or a model of a running stack, or lower the service level.

Every process obeys within seconds, and nothing has to start again (ADR-055):

    task switches -- list
    task switches -- off tool 'ledger.*' --by "name" --reason "wrong balances"
    task switches -- off tool writes --by "name" --reason "suspected attack"
    task switches -- level 4 --by "name" --reason "the model invents things"
    task switches -- on tool 'ledger.*'
    task switches -- confirm --by "name"

A store that is new or has lost its data needs `confirm` once. Until then, production gives public
answers only. Stop again first what has to stay stopped.

It writes to the Valkey at SSRA_VALKEY_URL. In production only the operator's account may do that.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from ssra_core import ChannelName, SSRAError

from ssra_security.replay_store import ValkeySecurityReplayStore
from ssra_security.stop_switches import (
    EVERYTHING,
    LOWEST_LEVEL,
    SERVICE,
    STOP_KEY_PREFIX,
    WRITES,
    StopKind,
    StopSwitches,
)

_TOOL_LOCK = Path(__file__).resolve().parents[4] / "infra/gateway/mcp-tool-hashes.lock.json"


def _known_names(kind: StopKind) -> set[str] | None:
    """Return the names that a switch of this kind can have, or None if any name can be right."""
    if kind is StopKind.CHANNEL:
        return {EVERYTHING, *(channel.value for channel in ChannelName)}
    if kind is StopKind.TOOL:
        tools = json.loads(_TOOL_LOCK.read_text(encoding="utf-8"))["tools"]
        servers = {f"{tool.split('.')[0]}.{EVERYTHING}" for tool in tools}
        return {EVERYTHING, WRITES, *tools, *servers}
    return None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="switches", description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show what is stopped")
    off = commands.add_parser("off", help="stop something")
    on = commands.add_parser("on", help="let it work again")
    level = commands.add_parser("level", help="1 is the full service, 5 a fixed text")
    for command in (off, on):
        command.add_argument("kind", choices=("tool", "channel", "model"))
        command.add_argument("name")
    level.add_argument("level", type=int, choices=range(1, LOWEST_LEVEL + 1))
    confirm = commands.add_parser("confirm", help="say that the list of stops is complete")
    for command in (off, level, confirm):
        command.add_argument("--by", required=True, help="your name or staff number")
    for command in (off, level):
        command.add_argument("--reason", required=True)
    return parser


def _apply(switches: StopSwitches, args: argparse.Namespace) -> None:
    if args.command == "off":
        switches.stop(StopKind(args.kind), args.name, reason=args.reason, by=args.by)
    elif args.command == "on":
        switches.resume(StopKind(args.kind), args.name)
    elif args.command == "level" and args.level == 1:
        switches.resume(StopKind.LEVEL, SERVICE)
    elif args.command == "level":
        switches.set_service_level(args.level, reason=args.reason, by=args.by)
    elif args.command == "confirm":
        switches.confirm(by=args.by)


def main(argv: Sequence[str] | None = None) -> int:
    """Carry out one command and print what is stopped after it."""
    args = _parser().parse_args(argv)
    if args.command in ("off", "on"):
        known = _known_names(StopKind(args.kind))
        if known is not None and args.name not in known:
            print(f"There is no {args.kind} '{args.name}'. Known: {sorted(known)}", file=sys.stderr)
            return 2
        if known is None and args.command == "off" and args.name != EVERYTHING:
            print(
                "Nobody checks the name of a model. Compare it with SSRA_LLM_MODEL of the gateway, "
                "or stop every model with '*'.",
                file=sys.stderr,
            )
    try:
        store = ValkeySecurityReplayStore.from_env(key_prefix=STOP_KEY_PREFIX)
        if store is None:
            print("Set SSRA_VALKEY_URL to the Valkey of the stack.", file=sys.stderr)
            return 2
        switches = StopSwitches(store, needs_confirmation=False)
        _apply(switches, args)
        is_confirmed = switches.is_confirmed()
    except ValueError as exc:
        print(f"Nothing was changed: {exc}", file=sys.stderr)
        return 1
    except SSRAError as exc:
        # The answer is missing, and a change may have arrived all the same.
        print(f"Nobody knows whether this worked: {exc}", file=sys.stderr)
        print("Look with `list` as soon as Valkey answers again.", file=sys.stderr)
        return 1
    stops = switches.current()
    if not stops.is_known:
        print("The switches cannot be read.", file=sys.stderr)
        return 1
    for name, record in sorted(stops.records.items()):
        level = f" = {record.level}" if record.level else ""
        print(f"{name}{level}  {record.at:%Y-%m-%d %H:%M} UTC  {record.by}: {record.reason}")
    print(f"{len(stops.records)} switch(es) set, service level {stops.service_level}.")
    if not is_confirmed:
        print("Nobody has confirmed this list. Until then, production gives public answers only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
