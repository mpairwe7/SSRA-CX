"""Who a request acts for (ADR-051).

A signed identity token is the proof. In reference mode without a key file, the request is taken at
its word, because the demo, the tests and the evaluations have no identity provider.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ssra_core import AuthLevel, McpErrorCode, SSRAError, utc_now
from ssra_security import (
    RUNTIME_AUDIENCE,
    IdentityRefusedError,
    IdentityTokenVerifier,
    IdentityVerifier,
    VerifiedIdentity,
    identity_tokens_required,
)

from ssra_runtime.graphs import SubjectAccessError, validate_safe_subject_ref

_BEARER = "Bearer "


@dataclass(frozen=True)
class CallerIdentity:
    auth_level: AuthLevel = AuthLevel.ANONYMOUS
    subject_ref: str | None = None
    step_up_verified_at: datetime | None = None
    # The proof itself. The gateway checks it again before it lets a tool act for the taxpayer.
    identity_token: str | None = field(default=None, repr=False)


class CallerIdentityPolicy:
    """Decides who a request acts for, and refuses a claim that nothing proves."""

    def __init__(self, verifier: IdentityVerifier | None, *, trusts_request: bool) -> None:
        self._verifier = verifier
        self.trusts_request = trusts_request

    @classmethod
    def from_env(cls) -> CallerIdentityPolicy:
        return cls(
            IdentityTokenVerifier.from_env(RUNTIME_AUDIENCE),
            trusts_request=not identity_tokens_required(),
        )

    def identify(
        self,
        *,
        authorization: str | None,
        thread_id: str | None,
        auth_level: AuthLevel,
        subject_ref: str | None,
        header_subject: str | None,
    ) -> CallerIdentity:
        """Return who a conversation request acts for. The last three arguments are its claims."""
        if self.trusts_request:
            return _as_claimed(auth_level, subject_ref, header_subject)
        claims_a_taxpayer = (
            auth_level != AuthLevel.ANONYMOUS
            or subject_ref is not None
            or header_subject is not None
        )
        if authorization is None:
            if claims_a_taxpayer:
                raise IdentityRefusedError("NO_TOKEN")
            return CallerIdentity()
        # A request without a conversation cannot match the one in the token.
        proven = self._verify(authorization, thread_id=thread_id or "")
        body_differs = (auth_level, subject_ref) not in (
            (AuthLevel.ANONYMOUS, None),
            (proven.auth_level, proven.subject_ref),
        )
        if body_differs or header_subject not in (None, proven.subject_ref):
            raise IdentityRefusedError("CLAIM_MISMATCH")
        return CallerIdentity(
            auth_level=proven.auth_level,
            subject_ref=proven.subject_ref,
            step_up_verified_at=proven.step_up_verified_at,
            identity_token=authorization.removeprefix(_BEARER),
        )

    def require_subject(
        self, subject_ref: str, *, authorization: str | None, header_subject: str | None
    ) -> str:
        """Return *subject_ref* if the request acts for that taxpayer, and refuse it otherwise."""
        safe_ref = validate_safe_subject_ref(subject_ref, auth_level=AuthLevel.T1_TIN_BOUND)
        if self.trusts_request:
            caller = (header_subject or "").strip()
            if not caller:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "Authenticated matching X-SSRA-Subject-Ref header required (ASI03)",
                    status_code=401,
                )
        elif authorization is None:
            raise IdentityRefusedError("NO_TOKEN")
        else:
            caller = self._verify(authorization, thread_id=None).subject_ref
            if header_subject not in (None, caller):
                raise IdentityRefusedError("CLAIM_MISMATCH")
        if caller != safe_ref:
            raise SubjectAccessError("SUBJECT", "This is not allowed for this taxpayer")
        return safe_ref

    def reader_of_thread(
        self, *, authorization: str | None, thread_id: str, header_subject: str | None
    ) -> str | None:
        """Return the taxpayer who asks for the record of a conversation, or None for nobody."""
        if self.trusts_request:
            return (header_subject or "").strip() or None
        return self.identify(
            authorization=authorization,
            thread_id=thread_id,
            auth_level=AuthLevel.ANONYMOUS,
            subject_ref=None,
            header_subject=header_subject,
        ).subject_ref

    def _verify(self, authorization: str, *, thread_id: str | None) -> VerifiedIdentity:
        if self._verifier is None:
            raise IdentityRefusedError("NO_VERIFIER")
        if not authorization.startswith(_BEARER):
            raise IdentityRefusedError("SCHEME")
        return self._verifier.verify(authorization.removeprefix(_BEARER), thread_id=thread_id)


def _as_claimed(
    auth_level: AuthLevel, subject_ref: str | None, header_subject: str | None
) -> CallerIdentity:
    """Take the claims of a reference request, which must at least agree with each other."""
    if subject_ref is not None:
        validate_safe_subject_ref(subject_ref, auth_level=auth_level)
    body_subject = (subject_ref or "").strip()
    if header_subject is not None and (not body_subject or header_subject.strip() != body_subject):
        raise SubjectAccessError(
            "SUBJECT_HEADER_MISMATCH",
            "X-SSRA-Subject-Ref header mismatch with body subject_ref (ASI03)",
        )
    return CallerIdentity(
        auth_level=auth_level,
        subject_ref=subject_ref,
        step_up_verified_at=utc_now() if auth_level == AuthLevel.T3_STEP_UP else None,
    )
