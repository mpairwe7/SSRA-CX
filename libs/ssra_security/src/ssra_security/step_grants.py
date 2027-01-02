"""The signed note that a tool call belongs to one step of one plan (ADR-062, ADR-067).

The runtime signs it and the gateway checks it. It gives no right to anything: who the taxpayer is, and
that a person confirmed a write, are proven as before. It keeps a call that no plan names, and a call
with other arguments, from a tool, and it lets the gateway count the calls of a turn. It also says which
intent the call serves and where each argument comes from, so that the gateway can ask the skill policy.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from enum import StrEnum
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ssra_core import IntentName, RiskTier, new_id

from ssra_security.base64url import b64url_decode_strict, b64url_encode

STEP_GRANT_META_KEY = "ss.gov.ssra/step-grant"
# A turn has 13 seconds. The clocks of the two processes may differ by the second number.
GRANT_SECONDS = 15
CLOCK_DIFFERENCE_SECONDS = 5

_KEY_CONTEXT = b"ssra step grant v2"
_CALL_CONTEXT = b"call:"
_SHA256 = r"^[0-9a-f]{64}$"


type DataClass = Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL_TAXPAYER"]


class ArgumentSource(BaseModel):
    """Where one argument of a call comes from, and how far its value may travel.

    The code that builds the call states it. `person` is a value out of the message of the person,
    `code` is one that fixed code sets, and `tool:<server>.<tool>` is a result of that tool.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)
    origin: str = Field(
        pattern=r"^(person|code|attachment|model|tool:[a-z][a-z-]*\.[a-z][a-z0-9_]*)$",
        max_length=128,
    )
    data_class: DataClass


class PlannedCall(NamedTuple):
    """The step of a plan that a tool call belongs to, and what the skill policy has to know."""

    plan_digest: str
    step_id: str
    intent: IntentName
    arguments: tuple[ArgumentSource, ...]

    @classmethod
    def alone(cls, intent: IntentName, arguments: tuple[ArgumentSource, ...]) -> PlannedCall:
        """For a task of fixed calls, which has no plan. Each call then counts by itself."""
        plan_digest = hashlib.sha256(new_id("pln").encode()).hexdigest()
        return cls(plan_digest, "s1", intent, arguments)


class StepGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    grant_id: str = Field(min_length=8, max_length=64)
    plan_digest: str = Field(pattern=_SHA256)
    step_id: str = Field(pattern=r"^s\d{1,2}$")
    intent: IntentName
    arguments: Annotated[tuple[ArgumentSource, ...], Field(max_length=32)]
    tool: str = Field(max_length=128)
    tier: RiskTier
    call_digest: str = Field(pattern=_SHA256)
    expires_at: int


class GrantFault(StrEnum):
    MISSING = "missing"
    NOT_GENUINE = "not_genuine"
    EXPIRED = "expired"
    OTHER_CALL = "other_call"


class GrantRefusedError(Exception):
    def __init__(self, fault: GrantFault) -> None:
        super().__init__(fault.value)
        self.fault = fault


class StepGrants:
    """Signs and checks grants with a key that follows from the token of the calling service."""

    def __init__(self, service_token: str) -> None:
        if not service_token:
            raise ValueError("a grant needs the token of the service")
        self._key = hmac.new(service_token.encode(), _KEY_CONTEXT, hashlib.sha256).digest()

    def _mac(self, data: bytes) -> bytes:
        return hmac.new(self._key, data, hashlib.sha256).digest()

    def _call_digest(
        self, tool: str, tier: RiskTier, arguments: dict[str, Any], subject_ref: str | None
    ) -> str:
        """Return a digest with the key. Without it, a TIN or an amount could be found by trying."""
        # A public tool gets no taxpayer, also if the person is signed in.
        subject = None if tier == RiskTier.T0 else subject_ref
        call = json.dumps([tool, arguments, subject], sort_keys=True, separators=(",", ":"))
        return self._mac(_CALL_CONTEXT + call.encode()).hex()

    def sign(
        self,
        call: PlannedCall,
        *,
        tool: str,
        tier: RiskTier,
        arguments: dict[str, Any],
        subject_ref: str | None,
    ) -> str:
        grant = StepGrant(
            grant_id=new_id("grt"),
            plan_digest=call.plan_digest,
            step_id=call.step_id,
            intent=call.intent,
            arguments=call.arguments,
            tool=tool,
            tier=tier,
            call_digest=self._call_digest(tool, tier, arguments, subject_ref),
            expires_at=int(time.time()) + GRANT_SECONDS,
        )
        body = grant.model_dump_json().encode()
        return f"{b64url_encode(body)}.{b64url_encode(self._mac(body))}"

    def check(
        self,
        signed: object,
        *,
        tool: str,
        tier: RiskTier,
        arguments: dict[str, Any],
        subject_ref: str | None,
    ) -> StepGrant:
        """Return the grant of exactly this call, or raise `GrantRefusedError`."""
        if signed is None:
            raise GrantRefusedError(GrantFault.MISSING)
        try:
            body, mac = map(b64url_decode_strict, str(signed).split("."))
            if not hmac.compare_digest(mac, self._mac(body)):
                raise GrantRefusedError(GrantFault.NOT_GENUINE)
            grant = StepGrant.model_validate_json(body)
        except (ValueError, ValidationError) as exc:
            raise GrantRefusedError(GrantFault.NOT_GENUINE) from exc
        left = grant.expires_at - time.time()
        if not -CLOCK_DIFFERENCE_SECONDS <= left <= GRANT_SECONDS + CLOCK_DIFFERENCE_SECONDS:
            raise GrantRefusedError(GrantFault.EXPIRED)
        digest = self._call_digest(tool, tier, arguments, subject_ref)
        if (grant.tool, grant.tier) != (tool, tier) or not hmac.compare_digest(
            grant.call_digest, digest
        ):
            raise GrantRefusedError(GrantFault.OTHER_CALL)
        return grant
