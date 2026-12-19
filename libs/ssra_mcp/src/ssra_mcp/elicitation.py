"""MCP 2026 Form-Mode Elicitation (`elicitation/create`) bound to SSRA's closed Generative UI registry (ADR-038).

Allows an MCP server to pause or validate interactive human-in-the-loop input requests using
strict JSON Schema 2020-12 flat primitive forms and explicit `accept` / `decline` / `cancel` actions.
"""

from __future__ import annotations

from typing import Any, Literal

import jsonschema
from pydantic import BaseModel, ConfigDict, Field
from ssra_core import McpErrorCode, SSRAError

_JSON_SCHEMA_2020_12 = "https://json-schema.org/draft/2020-12/schema"
_ALLOWED_FORM_FIELD_TYPES = frozenset({"string", "integer", "number", "boolean"})

ElicitationAction = Literal["accept", "decline", "cancel"]
ElicitationUiComponent = Literal["ConfirmActionSheet", "CalculatorForm"]


class ElicitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["form"] = "form"
    message: str = Field(min_length=3, max_length=512)
    requestedSchema: dict[str, Any]
    ui_component: ElicitationUiComponent = "ConfirmActionSheet"


class ElicitationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: ElicitationAction
    content: dict[str, Any] | None = None


class ElicitationVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    accepted: bool
    action: ElicitationAction
    validated_content: dict[str, Any] = Field(default_factory=dict)
    message: str


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(k) or _contains_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_nul(item) for item in value)
    return False


def validate_elicitation_schema(schema: dict[str, Any]) -> None:
    """Enforce MCP Form-Mode flat-primitive JSON Schema 2020-12 constraints."""
    if _contains_nul(schema):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Elicitation requestedSchema contains prohibited NUL byte.",
            status_code=400,
        )
    if schema.get("$schema") != _JSON_SCHEMA_2020_12:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Elicitation requestedSchema must declare JSON Schema 2020-12.",
            status_code=400,
        )
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Elicitation requestedSchema must be an object with additionalProperties=false.",
            status_code=400,
        )
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Elicitation requestedSchema must declare at least one primitive property.",
            status_code=400,
        )
    for prop_name, prop_def in props.items():
        if not isinstance(prop_def, dict) or prop_def.get("type") not in _ALLOWED_FORM_FIELD_TYPES:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Elicitation Form-Mode property '{prop_name}' must use a flat primitive type {sorted(_ALLOWED_FORM_FIELD_TYPES)}.",
                status_code=400,
            )
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Invalid elicitation requestedSchema: {exc.message}",
            status_code=400,
        ) from exc


def build_elicitation_request(
    *,
    message: str,
    requested_schema: dict[str, Any],
    ui_component: ElicitationUiComponent = "ConfirmActionSheet",
) -> ElicitationRequest:
    """Validate and construct an MCP 2026 Form-Mode elicitation request."""
    validate_elicitation_schema(requested_schema)
    return ElicitationRequest(
        message=message,
        requestedSchema=dict(requested_schema),
        ui_component=ui_component,
    )


def validate_elicitation_response(
    request: ElicitationRequest,
    response: ElicitationResponse,
) -> ElicitationVerdict:
    """Validate a client elicitation response against `request.requestedSchema`."""
    if response.action != "accept":
        return ElicitationVerdict(
            accepted=False,
            action=response.action,
            validated_content={},
            message=f"User {response.action}ed elicitation request; no action was executed.",
        )
    if response.content is None:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Accepted elicitation response must supply structured content.",
            status_code=400,
        )
    if _contains_nul(response.content):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Elicitation content contains prohibited NUL byte.",
            status_code=400,
        )
    try:
        jsonschema.Draft202012Validator(request.requestedSchema).validate(response.content)
    except jsonschema.ValidationError as exc:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Elicitation content failed requestedSchema validation: {exc.message}",
            status_code=400,
        ) from exc
    return ElicitationVerdict(
        accepted=True,
        action="accept",
        validated_content=dict(response.content),
        message="Elicitation accepted and validated against requestedSchema.",
    )
