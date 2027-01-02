"""Say where each argument of a tool call comes from, at the place that builds the call (ADR-067).

A value cannot be put into a planned call without an origin, so nobody has to guess one later. The skill
policy decides which origins a tool accepts (`skill_policy.py`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from ssra_security import ArgumentSource, DataClass


class Argument(NamedTuple):
    value: Any
    origin: str
    data_class: DataClass


def from_person(value: Any, data_class: DataClass = "PUBLIC") -> Argument:
    """Return what fixed code read out of a message of the person.

    What stands there because the message names nothing is no word of the person: `from_code`.
    What goes into a record of the taxpayer is `CONFIDENTIAL_TAXPAYER`. What a public tool is asked is
    `PUBLIC`, because the tool is not told who asks.
    """
    return Argument(value, "person", data_class)


def from_code(value: Any) -> Argument:
    """Return a value that fixed code sets, whatever the person wrote, or because they wrote nothing."""
    return Argument(value, "code", "PUBLIC")


def from_tool(tool: str, value: Any) -> Argument:
    """Return a value that the result of a public tool led to."""
    return Argument(value, f"tool:{tool}", "PUBLIC")


def values_of(arguments: Mapping[str, Argument]) -> dict[str, Any]:
    return {name: argument.value for name, argument in arguments.items()}


def sources_of(arguments: Mapping[str, Argument]) -> tuple[ArgumentSource, ...]:
    return tuple(
        ArgumentSource(name=name, origin=argument.origin, data_class=argument.data_class)
        for name, argument in arguments.items()
    )


def rejoin(values: Mapping[str, Any], sources: Iterable[ArgumentSource]) -> dict[str, Argument]:
    """Put the values and the sources of an action together again that waited for the person."""
    return {
        source.name: Argument(values[source.name], source.origin, source.data_class)
        for source in sources
    }
