"""Cross-replica atomic security replay, PAR, and monotonic WebAuthn counter stores (PT-10)."""

from __future__ import annotations

import math
import os
import socket
import ssl
import threading
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import unquote, urlparse

from ssra_core import McpErrorCode, SSRAError, utc_now

from ssra_security.readiness import is_allowed_sovereign_host, read_secret_file

DEFAULT_MAX_IN_MEMORY_ENTRIES = 4096
_MAX_RESP_LINE_BYTES = 65536

_MONOTONIC_ADVANCE_LUA = """
local nxt = tonumber(ARGV[1])
if not nxt or nxt < 0 then
  return -1
end
local prev = redis.call('GET', KEYS[1])
if prev then
  local p = tonumber(prev)
  if nxt <= p and (p > 0 or nxt > 0) then
    return -1
  end
end
redis.call('SET', KEYS[1], tostring(nxt))
return nxt
""".strip()


class SecurityReplayStore(Protocol):
    """Atomic cross-replica store for single-use JTIs, confirmation tokens, PAR URIs, and WebAuthn signCounts."""

    def consume_single_use(
        self,
        namespace: str,
        key: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> bool: ...

    def is_consumed(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> bool: ...

    def store_once(
        self,
        namespace: str,
        key: str,
        payload: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> None: ...

    def pop_once(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> str | None: ...

    def advance_monotonic_counter(self, namespace: str, key: str, new_value: int) -> int: ...


class InMemorySecurityReplayStore:
    """Bounded, lock-guarded in-process reference store failing closed at capacity."""

    def __init__(self, *, max_entries: int = DEFAULT_MAX_IN_MEMORY_ENTRIES) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        self._consumed: dict[str, datetime] = {}
        self._ephemeral: dict[str, tuple[str, datetime]] = {}
        self._counters: dict[str, int] = {}

    @staticmethod
    def _scoped(namespace: str, key: str) -> str:
        return f"{namespace}:{key}"

    def _purge_expired_locked(self, current: datetime) -> None:
        for k in [k for k, exp in self._consumed.items() if current > exp]:
            del self._consumed[k]
        for k in [k for k, (_, exp) in self._ephemeral.items() if current > exp]:
            del self._ephemeral[k]

    def consume_single_use(
        self,
        namespace: str,
        key: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> bool:
        current = now or utc_now()
        full_key = self._scoped(namespace, key)
        with self._lock:
            self._purge_expired_locked(current)
            if full_key in self._consumed:
                return False
            if len(self._consumed) >= self._max_entries:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Replay store capacity ({self._max_entries}) saturated with unexpired entries",
                    status_code=429,
                )
            self._consumed[full_key] = current + timedelta(seconds=max(1, ttl_seconds))
            return True

    def is_consumed(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        current = now or utc_now()
        full_key = self._scoped(namespace, key)
        with self._lock:
            self._purge_expired_locked(current)
            return full_key in self._consumed

    def store_once(
        self,
        namespace: str,
        key: str,
        payload: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> None:
        current = now or utc_now()
        full_key = self._scoped(namespace, key)
        with self._lock:
            self._purge_expired_locked(current)
            if full_key in self._ephemeral:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Ephemeral key '{key}' already exists",
                    status_code=409,
                )
            if len(self._ephemeral) >= self._max_entries:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Ephemeral state store capacity ({self._max_entries}) saturated",
                    status_code=429,
                )
            self._ephemeral[full_key] = (payload, current + timedelta(seconds=max(1, ttl_seconds)))

    def pop_once(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> str | None:
        current = now or utc_now()
        full_key = self._scoped(namespace, key)
        with self._lock:
            self._purge_expired_locked(current)
            entry = self._ephemeral.pop(full_key, None)
            return entry[0] if entry is not None else None

    def advance_monotonic_counter(self, namespace: str, key: str, new_value: int) -> int:
        if new_value < 0:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Negative monotonic counter rejected for '{key}' ({new_value})",
                status_code=403,
            )
        full_key = self._scoped(namespace, key)
        with self._lock:
            prev = self._counters.get(full_key)
            if prev is None and len(self._counters) >= self._max_entries:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Counter store capacity ({self._max_entries}) saturated",
                    status_code=429,
                )
            if prev is not None and new_value <= prev and (prev > 0 or new_value > 0):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Monotonic counter regression detected for '{key}' ({new_value} <= {prev})",
                    status_code=403,
                )
            self._counters[full_key] = new_value
            return new_value


def _encode_resp_command(*args: str) -> bytes:
    parts = [f"*{len(args)}\r\n".encode("ascii")]
    for arg in args:
        raw = arg.encode("utf-8")
        parts.append(f"${len(raw)}\r\n".encode("ascii"))
        parts.append(raw + b"\r\n")
    return b"".join(parts)


def _read_resp_line(sock: socket.socket, buf: bytearray) -> bytes:
    while True:
        idx = buf.find(b"\r\n")
        if idx != -1:
            line = bytes(buf[:idx])
            del buf[: idx + 2]
            return line
        if len(buf) > _MAX_RESP_LINE_BYTES:
            raise ValueError("RESP reply line exceeded maximum length")
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("Valkey connection closed unexpectedly")
        buf.extend(chunk)


def _read_resp_reply(sock: socket.socket, buf: bytearray) -> str | int | None:
    line = _read_resp_line(sock, buf)
    if not line:
        raise ValueError("Empty RESP reply")
    prefix = line[:1]
    body = line[1:]
    if prefix == b"+":
        return body.decode("utf-8")
    if prefix == b":":
        return int(body)
    if prefix == b"-":
        raise RuntimeError(f"Valkey error: {body.decode('utf-8', errors='replace')}")
    if prefix == b"$":
        length = int(body)
        if length == -1:
            return None
        if length < 0 or length > 1_048_576:
            raise ValueError(f"Invalid RESP bulk length: {length}")
        needed = length + 2
        while len(buf) < needed:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("Valkey connection closed mid-bulk reply")
            buf.extend(chunk)
        if bytes(buf[length : length + 2]) != b"\r\n":
            raise ValueError("Malformed RESP bulk string terminator")
        data = bytes(buf[:length])
        del buf[:needed]
        return data.decode("utf-8")
    raise ValueError(f"Unsupported RESP reply prefix: {prefix!r}")


class ValkeySecurityReplayStore:
    """Fail-closed Valkey 8.1+ (RESP2 over pooled TCP/TLS 1.3) atomic store for multi-replica security state."""

    def __init__(
        self,
        *,
        url: str,
        username: str | None = None,
        password: str | None = None,
        password_file: str | None = None,
        ca_file: str | None = None,
        cert_file: str | None = None,
        key_file: str | None = None,
        timeout_seconds: float = 2.0,
        key_prefix: str = "ssra:sec:",
    ) -> None:
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "SSRA_VALKEY_URL must use redis:// or rediss:// with a valid host",
                status_code=500,
            )
        if not is_allowed_sovereign_host(parsed.hostname, allow_host_docker_internal=False):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "SSRA_VALKEY_URL must target a sovereign loopback or private-network host",
                status_code=403,
            )
        self._host = parsed.hostname
        self._port = parsed.port or 6379
        self._use_tls = parsed.scheme == "rediss"
        raw_user = (
            username
            if username is not None
            else (unquote(parsed.username) if parsed.username else "")
        )
        raw_pass = (
            password
            if password is not None
            else (unquote(parsed.password) if parsed.password else "")
        )
        self._username = raw_user.strip() or None
        self._password = raw_pass.strip() or None
        self._password_file = (password_file or "").strip() or None
        self._ca_file = (ca_file or "").strip() or None
        self._cert_file = (cert_file or "").strip() or None
        self._key_file = (key_file or "").strip() or None
        self._timeout = max(0.2, timeout_seconds)
        self._prefix = key_prefix
        self._io_lock = threading.Lock()
        self._conn: socket.socket | None = None
        self._buf = bytearray()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ValkeySecurityReplayStore | None:
        src = os.environ if env is None else env
        url = (src.get("SSRA_VALKEY_URL") or "").strip()
        if not url:
            return None
        return cls(
            url=url,
            username=(src.get("SSRA_VALKEY_USERNAME") or "").strip() or None,
            password=(src.get("SSRA_VALKEY_PASSWORD") or "").strip() or None,
            password_file=(src.get("SSRA_VALKEY_PASSWORD_FILE") or "").strip() or None,
            ca_file=src.get("SSRA_VALKEY_CA_FILE"),
            cert_file=src.get("SSRA_VALKEY_CLIENT_CERT_FILE"),
            key_file=src.get("SSRA_VALKEY_CLIENT_KEY_FILE"),
        )

    def _current_password(self) -> str | None:
        if self._password is not None:
            return self._password
        if self._password_file is not None:
            return read_secret_file(self._password_file) or None
        return None

    def _full_key(self, namespace: str, key: str) -> str:
        return f"{self._prefix}{namespace}:{key}"

    def _close_locked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None
        self._buf.clear()

    def close(self) -> None:
        with self._io_lock:
            self._close_locked()

    def _connect_locked(self) -> socket.socket:
        sock = socket.create_connection((self._host, self._port), timeout=self._timeout)
        try:
            if self._use_tls:
                ctx = ssl.create_default_context(cafile=self._ca_file)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
                if self._cert_file and self._key_file:
                    ctx.load_cert_chain(certfile=self._cert_file, keyfile=self._key_file)
                sock = ctx.wrap_socket(sock, server_hostname=self._host)
            buf = bytearray()
            pwd = self._current_password()
            if pwd is not None:
                auth_cmd = ("AUTH", self._username, pwd) if self._username else ("AUTH", pwd)
                sock.sendall(_encode_resp_command(*auth_cmd))
                _read_resp_reply(sock, buf)
            self._conn = sock
            self._buf = buf
            return sock
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _execute(self, *command: str, retryable: bool = False) -> str | int | None:
        payload = _encode_resp_command(*command)
        max_attempts = 2 if retryable else 1
        with self._io_lock:
            for attempt in range(max_attempts):
                reused = self._conn is not None
                try:
                    sock = self._conn if reused else self._connect_locked()
                    assert sock is not None
                    sock.sendall(payload)
                    return _read_resp_reply(sock, self._buf)
                except (OSError, RuntimeError, ValueError, ssl.SSLError) as exc:
                    self._close_locked()
                    if retryable and reused and attempt == 0 and isinstance(exc, OSError):
                        continue
                    raise SSRAError(
                        McpErrorCode.UPSTREAM_UNAVAILABLE,
                        f"Valkey security replay store unavailable: {type(exc).__name__}",
                        status_code=503,
                    ) from exc
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "Valkey security replay store unavailable",
            status_code=503,
        )

    def consume_single_use(
        self,
        namespace: str,
        key: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> bool:
        _ = now
        reply = self._execute(
            "SET", self._full_key(namespace, key), "1", "NX", "EX", str(max(1, ttl_seconds))
        )
        return reply == "OK"

    def is_consumed(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        _ = now
        return self._execute("EXISTS", self._full_key(namespace, key), retryable=True) == 1

    def store_once(
        self,
        namespace: str,
        key: str,
        payload: str,
        ttl_seconds: int,
        *,
        now: datetime | None = None,
    ) -> None:
        _ = now
        reply = self._execute(
            "SET", self._full_key(namespace, key), payload, "NX", "EX", str(max(1, ttl_seconds))
        )
        if reply != "OK":
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Ephemeral key '{key}' already exists",
                status_code=409,
            )

    def pop_once(
        self,
        namespace: str,
        key: str,
        *,
        now: datetime | None = None,
    ) -> str | None:
        _ = now
        reply = self._execute("GETDEL", self._full_key(namespace, key))
        return reply if isinstance(reply, str) else None

    def advance_monotonic_counter(self, namespace: str, key: str, new_value: int) -> int:
        if new_value < 0:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Negative monotonic counter rejected for '{key}' ({new_value})",
                status_code=403,
            )
        reply = self._execute(
            "EVAL", _MONOTONIC_ADVANCE_LUA, "1", self._full_key(namespace, key), str(new_value)
        )
        if not isinstance(reply, int) or reply < 0:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Monotonic counter regression detected for '{key}' (signCount={new_value})",
                status_code=403,
            )
        return reply


def ceil_ttl_seconds(expires_at: datetime, current: datetime) -> int:
    """Round remaining TTL up to whole seconds with a 1-second floor to avoid pre-expiry replay windows."""
    return max(1, math.ceil((expires_at - current).total_seconds()))
