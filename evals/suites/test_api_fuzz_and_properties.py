"""Hypothesis Property-Based API Fuzzing, Field-Officer Assist & Numeric Provenance Boundary Suite (Sections 3, 10.5, 14.1)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from types import NoneType
from typing import Any, get_args

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from hypothesis import given, settings
from hypothesis import strategies as st
from ssra_api import create_api_app
from ssra_channel_gateway import create_channel_gateway_app
from ssra_core import (
    Answer,
    AnswerSegment,
    Citation,
    NumericClaim,
    NumericUnit,
    RequestModel,
)
from ssra_runtime import create_runtime_app
from ssra_runtime.guardrails import validate_numeric_provenance
from ssra_testing import AsgiTestClient
from starlette.routing import BaseRoute

_api_client = AsgiTestClient(create_api_app())
_rt_client = AsgiTestClient(create_runtime_app())


@settings(max_examples=25)
@given(
    amount_int=st.integers(min_value=1, max_value=999_999_999),
    hallucinated_delta=st.integers(min_value=1, max_value=10_000),
)
def test_property_numeric_provenance_always_catches_any_deviating_number(
    amount_int: int, hallucinated_delta: int
) -> None:
    true_str = str(amount_int)
    fake_str = str(amount_int + hallucinated_delta)
    cit = Citation(
        id="cit_prop",
        snapshot_version="2026.10.1",
        doc_title="Taxation Act 2009",
        section_anchor="Part-IV-Sec-18",
        effective_from="2024-07-01",
    )

    # 1. Exact match with tool artifact passes
    good_ans = Answer(
        segments=[
            AnswerSegment(text=f"Estimated tax is {true_str} SSP.", citation_ids=["cit_prop"])
        ],
        citations=[cit],
        numbers=[NumericClaim(value=true_str, unit=NumericUnit.SSP, source_ref="calc.tax")],
        is_estimate=True,
        abstained=False,
    )
    assert (
        validate_numeric_provenance(
            good_ans, tool_artifacts=[{"estimated_tax_ssp": true_str}]
        ).passed
        is True
    )

    # 2. Any hallucinated deviation in prose is blocked
    bad_ans = Answer(
        segments=[
            AnswerSegment(text=f"Estimated tax is {fake_str} SSP.", citation_ids=["cit_prop"])
        ],
        citations=[cit],
        numbers=[NumericClaim(value=true_str, unit=NumericUnit.SSP, source_ref="calc.tax")],
        is_estimate=True,
        abstained=False,
    )
    assert (
        validate_numeric_provenance(
            bad_ans, tool_artifacts=[{"estimated_tax_ssp": true_str}]
        ).passed
        is False
    )


@pytest.mark.parametrize("claimed", [{}, {"auth_level": "STAFF_PASSKEY"}])
def test_field_officer_route_never_accepts_an_authorisation_level_from_the_caller(
    claimed: dict[str, str],
) -> None:
    response = _rt_client.post(
        "/v1/field-officer/assist",
        json={
            "officer_id": "off_nimule_01",
            "task_type": "TARIFF_CHECK",
            "hs_code": "8703.23",
            "cif_value_usd": "10000",
            **claimed,
        },
    )
    assert response.status_code in (403, 422)
    assert "cited_guidance" not in response.text


_HALF_A_PAIR = "\ud83d"


@pytest.mark.parametrize(
    ("client", "path", "body"),
    [
        (_api_client, "/v1/conversations", {"channel": _HALF_A_PAIR, "locale": "en"}),
        (_api_client, "/v1/cases", {"thread_id": "thr_1", "case_type": _HALF_A_PAIR}),
        (_rt_client, "/v1/turns", {"message": "hello", "thread_id": _HALF_A_PAIR}),
        (_rt_client, "/v1/turns", {"message": _HALF_A_PAIR}),
    ],
)
def test_half_a_surrogate_pair_is_a_client_error(
    client: AsgiTestClient, path: str, body: dict[str, str]
) -> None:
    response = client.post(
        path, content=json.dumps(body), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422, response.text
    assert response.headers["content-type"].startswith("application/problem+json")


def _body_models(routes: Iterable[BaseRoute]) -> set[Any]:
    models: set[Any] = set()
    for route in routes:
        if isinstance(route, APIRoute) and route.body_field is not None:
            annotation = route.body_field.field_info.annotation
            models.update(set(get_args(annotation) or (annotation,)) - {NoneType})
        elif router := getattr(route, "original_router", None):
            models |= _body_models(router.routes)
    return models


@pytest.mark.parametrize(
    ("create_app", "expected"),
    [(create_api_app, 10), (create_runtime_app, 6), (create_channel_gateway_app, 1)],
)
def test_every_request_body_refuses_unusable_text(
    create_app: Callable[[], FastAPI], expected: int
) -> None:
    bodies = _body_models(create_app().routes)
    assert len(bodies) >= expected
    assert [body for body in bodies if not issubclass(body, RequestModel)] == []


def test_a_voice_token_outside_ascii_is_refused() -> None:
    first = _rt_client.post("/v1/voice/receptionist/turn", json={"session_id": "voice_token_1"})
    assert first.status_code == 200, first.text
    second = _rt_client.post(
        "/v1/voice/receptionist/turn",
        json={"session_id": "voice_token_1", "session_token": "é", "transcript": "hello"},
    )
    assert second.status_code == 403


@settings(max_examples=20)
@given(
    channel=st.sampled_from(["web", "whatsapp", "sms", "ussd", "voice"]),
    locale=st.sampled_from(["en", "pga", "ar", "din", "nus", "bfa", "zne", "shk"]),
)
def test_api_fuzz_create_conversation_across_all_channels_and_locales(
    channel: str, locale: str
) -> None:
    res = _api_client.post(
        "/v1/conversations",
        json={"channel": channel, "locale": locale, "office_code": "JUBA_HQ"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["channel"] == channel
    assert data["locale"] == locale
    assert "traceparent" in res.headers
