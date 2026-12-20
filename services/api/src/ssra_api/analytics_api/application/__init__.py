from __future__ import annotations

import threading
from collections import OrderedDict

from ssra_core import new_id

from ssra_api.analytics_api.domain import UserFeedbackItem

MAX_FEEDBACK_ITEMS = 4096

_lock = threading.Lock()
_feedback_by_key: OrderedDict[tuple[str, int, str, str], UserFeedbackItem] = OrderedDict()


def reset_reference_feedback_store() -> None:
    with _lock:
        _feedback_by_key.clear()


def record_user_feedback_use_case(
    *, conversation_id: str, csat: int, reason: str, locale: str
) -> UserFeedbackItem:
    key = (conversation_id, csat, reason, locale)
    with _lock:
        existing = _feedback_by_key.get(key)
        if existing is not None:
            _feedback_by_key.move_to_end(key)
            return existing

        item = UserFeedbackItem(
            feedback_id=new_id("fbk"),
            conversation_id=conversation_id,
            csat=csat,
            reason=reason,
            locale=locale,
        )
        _feedback_by_key[key] = item
        while len(_feedback_by_key) > MAX_FEEDBACK_ITEMS:
            _feedback_by_key.popitem(last=False)
        return item
