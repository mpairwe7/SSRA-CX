"""Structured JSON logging, W3C trace correlation, and PII sanitization (`libs/ssra_core/src/ssra_core/logging_config.py`).

Transferred and adapted from `FinalYearProject/App/backend/app/logging_config.py` and `tracing.py`
for SSRA Assist (October 2026 OpenTelemetry Log Data Model & OWASP ASVS 5.0 V16).
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
import json
import logging
import os
import re
import traceback
import unicodedata
from collections.abc import Generator
from typing import Any

from ssra_core.telemetry import ensure_w3c_traceparent

REQUEST_ID: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
ACTIVE_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="")
ACTIVE_SPAN_ID: contextvars.ContextVar[str] = contextvars.ContextVar("span_id", default="")
ACTIVE_TRACE_FLAGS: contextvars.ContextVar[str] = contextvars.ContextVar(
    "trace_flags", default="01"
)

_HANDLER_MARK = "_ssra_log_handler"
_SEVERITY_NUMBER: dict[int, int] = {
    logging.DEBUG: 5,
    logging.INFO: 9,
    logging.WARNING: 13,
    logging.ERROR: 17,
    logging.CRITICAL: 21,
}
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("x", logging.INFO, "x", 0, "", None, None)).keys()
) | {
    "message",
    "asctime",
    "request_id",
    "trace_id",
    "span_id",
    "otelSpanID",
    "otelTraceID",
    "otelTraceSampled",
    "otelServiceName",
}
_NOISY_LOGGERS = ("httpx", "httpcore", "urllib3", "hpack", "multipart")

_ARABIC_INDIC_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_VARIATION_SELECTOR_RE = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_VALID_REQ_ID_CTX_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_MAX_LOG_SCRUB_DEPTH = 8
_LOG_BEARER_TOKEN_RE = re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/=-]{1,}\b", re.IGNORECASE)
# One dot can be a decimal point (211912.345678), so 211 without a plus and "0." need two dots, and
# only a 9 may follow, because 211.100.200.123 is an IP address. Without a plus, a dot and a space
# never mix in the last six digits: "0.0912 345.678" is two figures.
_LOG_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+211[\s.-]?(?:\(0\)[\s.-]?)?0?[19]\d{2}[\s.-]?\d{3}[\s.-]?\d{3}|"
    r"211[\s-]?(?:\(0\)[\s-]?)?0?[19]\d{2}[\s-]?\d{3}[\s-]?\d{3}|"
    r"0[179]\d{2}(?:[\s-]?\d{3}[\s-]?|\.?\d{3}\.?)\d{3}|"
    r"(?:211|0)(?:\.9\d{2}\.\d{3}\.?|[\s-]?9\d{2}\.\d{3}\.)\d{3})(?!\w)"
)
_LOG_TIN_RE = re.compile(r"\b(?:\d{9,12}|\d{3}[\s-]\d{3}[\s-]?\d{4})\b")
_LOG_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]{1,64})@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_LOG_OTP_RE = re.compile(r"\b(otp|passcode|verification\s+code)\s*[:=]?\s*\d{4,8}\b", re.IGNORECASE)
_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|[_-])(?:otp|passcode|password|secret|authorization|cookie|api[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|bearer[_-]?token|"
    r"client[_-]?secret|token)(?:$|[_-])",
    re.IGNORECASE,
)
_NON_SENSITIVE_METRIC_KEYS = frozenset(
    {
        "token_count",
        "tokens",
        "input_tokens",
        "output_tokens",
        "max_tokens",
        "cached_tokens",
        "cached_input_tokens",
        "tokens_used",
    }
)
_ALLOWED_OFFICIAL_EMAIL_DOMAINS = frozenset({"nra.gov.ss", "ssra.gov.ss", "etax.nra.gov.ss"})


def _is_sensitive_key_value(key: str, value: Any) -> bool:
    norm_key = str(key).strip().lower()
    if (
        norm_key in _NON_SENSITIVE_METRIC_KEYS
        or norm_key.endswith("_tokens")
        or norm_key.endswith("_count")
    ):
        return False
    if not _SENSITIVE_KEY_RE.search(norm_key):
        return False
    if isinstance(value, bool):
        return False
    return isinstance(value, (str, bytes)) or ("otp" in norm_key or "passcode" in norm_key)


def redact_log_pii_text(text: str) -> str:
    """Scrub TINs, phones, emails, OTPs, and Bearer tokens both before and after stripping Cf/VS chars."""
    if not text:
        return text

    def _email_repl(match: re.Match[str]) -> str:
        domain = match.group(2).lower()
        if domain in _ALLOWED_OFFICIAL_EMAIL_DOMAINS:
            return match.group(0)
        return "[REDACTED_EMAIL]"

    def _scrub_non_bearer(src: str) -> str:
        norm = src.translate(_ARABIC_INDIC_TRANS)
        out = _LOG_EMAIL_RE.sub(_email_repl, norm)
        out = _LOG_OTP_RE.sub(r"\1=[REDACTED_OTP]", out)
        out = _LOG_PHONE_RE.sub("[REDACTED_PHONE]", out)
        return _LOG_TIN_RE.sub("[REDACTED_TIN]", out)

    # Pass 1 scrubs TIN/phone/email/OTP before removing format chars so "TIN\u200b1002001234" keeps its boundary.
    pass1 = _scrub_non_bearer(text)
    # Pass 2 strips invisible Cf/Variation Selectors, then scrubs Bearer tokens and all PII completely.
    no_vs = _VARIATION_SELECTOR_RE.sub("", pass1)
    no_cf = "".join(ch for ch in no_vs if unicodedata.category(ch) != "Cf")
    pass2 = _LOG_BEARER_TOKEN_RE.sub(r"\1 [REDACTED_TOKEN]", no_cf.translate(_ARABIC_INDIC_TRANS))
    return _scrub_non_bearer(pass2)


def _scrub_value(value: Any, *, _depth: int = 0) -> Any:
    if _depth >= _MAX_LOG_SCRUB_DEPTH:
        return "[TRUNCATED_DEPTH]"
    if isinstance(value, str):
        return redact_log_pii_text(value)
    if isinstance(value, dict):
        return {
            k: "[REDACTED]"
            if _is_sensitive_key_value(str(k), v)
            else _scrub_value(v, _depth=_depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_value(item, _depth=_depth + 1) for item in value)
    if isinstance(value, (set, frozenset)):
        return [_scrub_value(item, _depth=_depth + 1) for item in sorted(value, key=str)]
    return value


def extract_w3c_trace_context(traceparent: str | None = None) -> tuple[str, str, str]:
    """Validate or mint a W3C `traceparent`, bind `trace_id` and `span_id` to contextvars, and return `(traceparent, trace_id, span_id)`."""
    resolved = ensure_w3c_traceparent(traceparent)
    parts = resolved.split("-")
    trace_id = parts[1] if len(parts) >= 3 else ""
    span_id = parts[2] if len(parts) >= 3 else ""
    ACTIVE_TRACE_ID.set(trace_id)
    ACTIVE_SPAN_ID.set(span_id)
    return resolved, trace_id, span_id


def get_current_trace_id() -> str:
    """Return the active W3C 32-hex `trace_id` for the current execution context."""
    return ACTIVE_TRACE_ID.get()


def get_current_span_id() -> str:
    """Return the active W3C 16-hex `span_id` for the current execution context."""
    return ACTIVE_SPAN_ID.get()


def get_current_request_id() -> str:
    """Return the active `X-Request-ID` for the current execution context."""
    return REQUEST_ID.get()


def get_active_traceparent() -> str | None:
    """Return the active W3C `traceparent` from contextvars preserving bound trace flags, else None."""
    trace_id = ACTIVE_TRACE_ID.get()
    span_id = ACTIVE_SPAN_ID.get()
    if trace_id and span_id:
        flags = ACTIVE_TRACE_FLAGS.get() or "01"
        return f"00-{trace_id}-{span_id}-{flags}"
    return None


@contextlib.contextmanager
def bind_w3c_trace_context(
    traceparent: str | None = None,
    *,
    request_id: str | None = None,
) -> Generator[tuple[str, str, str]]:
    """Bind W3C traceparent (preserving flags) and request_id to contextvars and reset on exit."""
    resolved = ensure_w3c_traceparent(traceparent)
    parts = resolved.split("-")
    trace_id = parts[1]
    span_id = parts[2]
    trace_flags = parts[3] if len(parts) >= 4 else "01"
    raw_req = (request_id or "").strip()
    resolved_req_id = raw_req if _VALID_REQ_ID_CTX_RE.match(raw_req) else f"req-{trace_id[:16]}"
    trace_tok = ACTIVE_TRACE_ID.set(trace_id)
    span_tok = ACTIVE_SPAN_ID.set(span_id)
    flags_tok = ACTIVE_TRACE_FLAGS.set(trace_flags)
    req_tok = REQUEST_ID.set(resolved_req_id)
    try:
        yield resolved, trace_id, span_id
    finally:
        REQUEST_ID.reset(req_tok)
        ACTIVE_TRACE_FLAGS.reset(flags_tok)
        ACTIVE_SPAN_ID.reset(span_tok)
        ACTIVE_TRACE_ID.reset(trace_tok)


class RequestContextFilter(logging.Filter):
    """Stamp `request_id`, `trace_id`, and `span_id` from contextvars onto every LogRecord."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            req_id = REQUEST_ID.get()
            if req_id:
                record.request_id = req_id
        if not getattr(record, "trace_id", None):
            tr_id = ACTIVE_TRACE_ID.get()
            if tr_id:
                record.trace_id = tr_id
        if not getattr(record, "span_id", None):
            sp_id = ACTIVE_SPAN_ID.get()
            if sp_id:
                record.span_id = sp_id
        return True


class PIISanitizingFilter(logging.Filter):
    """Redact PII from the log message, its arguments, `extra=` fields, and exception tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_log_pii_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = _scrub_value(record.args)
            elif isinstance(record.args, tuple):
                record.args = tuple(_scrub_value(arg) for arg in record.args)
        for key, value in list(vars(record).items()):
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                setattr(
                    record,
                    key,
                    "[REDACTED]" if _is_sensitive_key_value(key, value) else _scrub_value(value),
                )
        if record.exc_info and not record.exc_text:
            record.exc_text = redact_log_pii_text(
                "".join(traceback.format_exception(*record.exc_info)).strip()
            )
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Single-line JSON formatter adhering to the OpenTelemetry Log Data Model."""

    def __init__(self, service_name: str = "ssra-assist-api") -> None:
        super().__init__()
        self.service_name = service_name
        self.service_version = os.getenv("APP_VERSION", "2026.10.1")
        self.environment = os.getenv("SSRA_RUNTIME_MODE", "production")

    def format(self, record: logging.LogRecord) -> str:
        try:
            message = redact_log_pii_text(record.getMessage())
        except Exception:
            message = redact_log_pii_text(str(record.msg))

        log_data: dict[str, Any] = {
            "timestamp": datetime.datetime.fromtimestamp(
                record.created, tz=datetime.UTC
            ).isoformat(),
            "level": record.levelname,
            "severity_text": record.levelname,
            "severity_number": _SEVERITY_NUMBER.get(record.levelno, 9),
            "logger": record.name,
            "message": message,
            "service": self.service_name,
            "service.version": self.service_version,
            "deployment.environment": self.environment,
        }

        trace_id = getattr(record, "trace_id", None) or get_current_trace_id()
        if trace_id:
            log_data["trace_id"] = trace_id
            log_data["span_id"] = getattr(record, "span_id", None) or get_current_span_id()

        request_id = getattr(record, "request_id", None) or get_current_request_id()
        if request_id:
            log_data["request_id"] = request_id

        attributes = {
            key: value
            for key, value in vars(record).items()
            if key not in _STANDARD_ATTRS and not key.startswith("_")
        }
        if attributes:
            log_data["attributes"] = attributes

        if record.exc_info or record.exc_text:
            raw_exc = (
                record.exc_text
                if record.exc_text
                else "".join(traceback.format_exception(*record.exc_info)).strip()
                if record.exc_info
                else ""
            )
            log_data["exception"] = redact_log_pii_text(raw_exc)

        return json.dumps(log_data, default=lambda o: redact_log_pii_text(str(o)))


def _use_json() -> bool:
    log_format = os.getenv("LOG_FORMAT", "").lower()
    runtime_mode = os.getenv("SSRA_RUNTIME_MODE", "production").lower()
    return log_format == "json" or (log_format != "text" and runtime_mode == "production")


def configure_structured_logging(service_name: str | None = None) -> logging.Handler:
    """Build the stdout handler with `RequestContextFilter`, `PIISanitizingFilter`, and JSON/text formatter."""
    log_level = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.addFilter(RequestContextFilter())
    handler.addFilter(PIISanitizingFilter())
    resolved_service = service_name or os.getenv("OTEL_SERVICE_NAME", "ssra-assist-api")
    if _use_json():
        handler.setFormatter(StructuredJsonFormatter(service_name=resolved_service))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.setLevel(log_level)
    setattr(handler, _HANDLER_MARK, True)
    return handler


def install_logging(service_name: str | None = None) -> logging.Handler:
    """Route every logger through one structured, PII-sanitized handler; idempotent per process."""
    root = logging.getLogger()
    for existing in root.handlers:
        if getattr(existing, _HANDLER_MARK, False):
            return existing
    handler = configure_structured_logging(service_name=service_name)
    root.addHandler(handler)
    level = getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    for app_pkg in ("ssra", "ssra_api", "ssra_runtime", "ssra_voice", "ssra_security"):
        pkg_logger = logging.getLogger(app_pkg)
        pkg_logger.setLevel(level)
        pkg_logger.propagate = True
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return handler
