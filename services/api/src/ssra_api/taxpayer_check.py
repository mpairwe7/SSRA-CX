"""Who may change the consents and preferences of a taxpayer (ADR-052)."""

from __future__ import annotations

from typing import Annotated

from fastapi import Header, Request
from ssra_core import McpErrorCode, SSRAError
from ssra_security import (
    CORE_API_AUDIENCE,
    HashChainedAuditLedger,
    IdentityRefusedError,
    IdentityTokenVerifier,
    identity_tokens_required,
    record_refusal,
)

_BEARER = "Bearer "


class TaxpayerCheck:
    """Lets a request through only with an identity token of the taxpayer that it names.

    In reference mode without a key file, the request is taken at its word.
    """

    def __init__(self) -> None:
        self._verifier = IdentityTokenVerifier.from_env(CORE_API_AUDIENCE)
        self._trusts_request = not identity_tokens_required()
        self.audit_ledger = HashChainedAuditLedger()

    def require(self, subject_ref: str, *, authorization: str | None) -> None:
        """Raise unless the request acts for *subject_ref*."""
        if self._trusts_request:
            return
        try:
            if self._proven_subject(authorization) != subject_ref:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "This is not allowed for this taxpayer",
                    status_code=403,
                )
        except SSRAError as exc:
            self._record(exc, path="/v1/consent", stage="consent")
            raise

    def refusal_to_repeat(self, authorization: str, *, path: str) -> SSRAError | None:
        """Return why an answer given before is not repeated, or None if the token is still good."""
        if self._trusts_request:
            return None
        try:
            self._proven_subject(authorization)
        except IdentityRefusedError as exc:
            self._record(exc, path=path, stage="repeated_answer")
            return exc
        return None

    def _record(self, exc: SSRAError, *, path: str, stage: str) -> None:
        record_refusal(
            self.audit_ledger,
            actor="ssra-core-api",
            action="identity.access.refused",
            resource=f"route:/{path}",
            payload={
                "error_code": exc.code.value,
                "status_code": exc.status_code,
                "stage": stage,
                "reason_code": exc.reason_code
                if isinstance(exc, IdentityRefusedError)
                else "SUBJECT",
            },
        )

    def _proven_subject(self, authorization: str | None) -> str:
        if self._verifier is None:
            raise IdentityRefusedError("NO_VERIFIER")
        if authorization is None:
            raise IdentityRefusedError("NO_TOKEN")
        if not authorization.startswith(_BEARER):
            raise IdentityRefusedError("SCHEME")
        token = authorization.removeprefix(_BEARER)
        return self._verifier.verify(token, thread_id=None).subject_ref


class RequestingTaxpayer:
    """The proof that came with a request. A route asks it about the taxpayer that it changes."""

    def __init__(
        self,
        request: Request,
        authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    ) -> None:
        self._check: TaxpayerCheck = request.app.state.taxpayer_check
        self._authorization = authorization

    def must_be(self, subject_ref: str) -> None:
        self._check.require(subject_ref, authorization=self._authorization)
