"""Base class for HTTP request bodies, and the text check it shares with MCP."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, model_validator

_NUL_RE = re.compile("\x00")
_UNUSABLE_TEXT_RE = re.compile("[\x00\ud800-\udfff]")


def contains_nul(value: Any) -> bool:
    """Tell whether any key or value holds a NUL (GHSA-q382-vc8q-7jhj)."""
    return _any_text_matches(value, _NUL_RE)


def contains_unusable_text(value: Any) -> bool:
    """Tell whether any key or value holds a NUL or half a surrogate pair.

    JSON can spell the second one, "\\ud83d", but it is no character and cannot be written as UTF-8.
    """
    return _any_text_matches(value, _UNUSABLE_TEXT_RE)


def _any_text_matches(value: Any, pattern: re.Pattern[str]) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if pattern.search(item):
                return True
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)
    return False


class RequestModel(BaseModel):
    """An HTTP request body. Text that no store or response could hold is refused with a 422."""

    @model_validator(mode="before")
    @classmethod
    def _refuse_unusable_text(cls, data: Any) -> Any:
        if contains_unusable_text(data):
            raise ValueError("text contains a NUL or half a surrogate pair")
        return data
