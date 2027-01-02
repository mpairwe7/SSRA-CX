"""Cross-replica atomic security replay, PAR, and monotonic WebAuthn counter stores (PT-10)."""

from __future__ import annotations

import logging
import math
import os
import socket
import ssl
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import unquote, urlparse

from ssra_core import McpErrorCode, SSRAError, utc_now

from ssra_security.readiness import is_allowed_sovereign_host, read_secret_file

_log = logging.getLogger("ssra.valkey")

DEFAULT_MAX_IN_MEMORY_ENTRIES = 4096
_MAX_RESP_LINE_BYTES = 65536
_MAX_RESP_ARRAY_ITEMS = 4096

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

_ADD_UNTIL_QUIET_LUA = """
if ARGV[1] == '0' then
  return tonumber(redis.call('GET', KEYS[1]) or '0')
end
local sum = redis.call('INCRBY', KEYS[1], ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return sum
""".strip()


# KEYS: a marker if ARGV[4] is '1', then groups of ARGV[3] counters. The first of a group is the one that
# grows. The server runs a script as one step, so nobody counts between the look and the change.
_COUNT_WITHIN_LUA = """
local limit, quiet, width = tonumber(ARGV[1]), ARGV[2], tonumber(ARGV[3])
local first = 1
if ARGV[4] == '1' then
  if redis.call('EXISTS', KEYS[1]) == 1 then
    return 1
  end
  first = 2
end
for group = first, #KEYS, width do
  local sum = 0
  for key = group, group + width - 1 do
    sum = sum + tonumber(redis.call('GET', KEYS[key]) or '0')
  end
  if sum >= limit then
    return 0
  end
end
for group = first, #KEYS, width do
  redis.call('INCRBY', KEYS[group], 1)
  redis.call('EXPIRE', KEYS[group], quiet)
end
if first == 2 then
  redis.call('SET', KEYS[1], '1', 'EX', quiet)
end
return 1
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

    def release_single_use(self, namespace: str, key: str) -> None:
        """Give a single use back. Only the request that took it may do this, when it did nothing."""
        ...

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


class SharedState(SecurityReplayStore, Protocol):
    """Counters and switches that all processes of the stack see.

    A sum is forgotten when nothing was added to it for *quiet_seconds*.
    Every method raises `SSRAError` (503) when the store does not answer. The caller decides what that
    means: a budget or a stop switch must not read it as "nothing is used" or "nothing is stopped".
    """

    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        """Add *amount* and return the sum. 0 only reads it."""
        ...

    def count_within(
        self,
        namespace: str,
        groups: Sequence[Sequence[str]],
        *,
        limit: int,
        quiet_seconds: int,
        once: str | None,
    ) -> bool:
        """Count one more in every group, or in none, and tell whether it was within the limit.

        A group is a list of counters whose sum may not pass *limit*. All groups have the same length,
        and the first counter of each one grows. Something that was counted under the key *once* counts
        as within the limit and is not counted again. All of it is one step for every other caller.
        """
        ...

    def write_field(self, namespace: str, key: str, field: str, value: str | None) -> None:
        """Keep *value* in this field of the record until it is replaced. None removes the field."""
        ...

    def read_fields(self, namespace: str, key: str) -> dict[str, str]:
        """Return the whole record as it is at one moment."""
        ...


class InMemorySecurityReplayStore:
    """Bounded, lock-guarded in-process reference store failing closed at capacity."""

    def __init__(self, *, max_entries: int = DEFAULT_MAX_IN_MEMORY_ENTRIES) -> None:
        self._max_entries = max(1, max_entries)
        self._lock = threading.Lock()
        self._consumed: dict[str, datetime] = {}
        self._ephemeral: dict[str, tuple[str, datetime]] = {}
        self._counters: dict[str, int] = {}
        self._sums: dict[str, tuple[int, datetime]] = {}
        self._records: dict[str, dict[str, str]] = {}

    @staticmethod
    def _scoped(namespace: str, key: str) -> str:
        return f"{namespace}:{key}"

    def _purge_expired_locked(self, current: datetime) -> None:
        for k in [k for k, exp in self._consumed.items() if current > exp]:
            del self._consumed[k]
        for k in [k for k, (_, exp) in self._ephemeral.items() if current > exp]:
            del self._ephemeral[k]
        for k in [k for k, (_, end) in self._sums.items() if current > end]:
            del self._sums[k]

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

    def release_single_use(self, namespace: str, key: str) -> None:
        with self._lock:
            self._consumed.pop(self._scoped(namespace, key), None)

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

    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        current = utc_now()
        full_key = self._scoped(namespace, key)
        with self._lock:
            self._purge_expired_locked(current)
            if amount == 0:
                return self._sum_locked(full_key)
            self._room_for_locked([full_key])
            return self._add_locked(full_key, amount, current, quiet_seconds)

    def _sum_locked(self, full_key: str) -> int:
        return self._sums[full_key][0] if full_key in self._sums else 0

    def _room_for_locked(self, full_keys: Iterable[str]) -> None:
        if len(self._sums.keys() | set(full_keys)) > max(self._max_entries, len(self._sums)):
            raise SSRAError(
                McpErrorCode.RATE_LIMITED,
                f"Shared state capacity ({self._max_entries}) saturated",
                status_code=429,
            )

    def _add_locked(self, full_key: str, amount: int, current: datetime, quiet_seconds: int) -> int:
        total = self._sum_locked(full_key) + amount
        self._sums[full_key] = (total, current + timedelta(seconds=max(1, quiet_seconds)))
        return total

    def count_within(
        self,
        namespace: str,
        groups: Sequence[Sequence[str]],
        *,
        limit: int,
        quiet_seconds: int,
        once: str | None,
    ) -> bool:
        current = utc_now()
        counters = [[self._scoped(namespace, key) for key in group] for group in groups]
        marker = None if once is None else self._scoped(namespace, once)
        with self._lock:
            self._purge_expired_locked(current)
            if marker is not None and self._sum_locked(marker):
                return True
            if any(sum(map(self._sum_locked, group)) >= limit for group in counters):
                return False
            growing = [group[0] for group in counters] + ([] if marker is None else [marker])
            self._room_for_locked(growing)
            for full_key in growing:
                self._add_locked(full_key, 1, current, quiet_seconds)
            return True

    def write_field(self, namespace: str, key: str, field: str, value: str | None) -> None:
        with self._lock:
            record = self._records.setdefault(self._scoped(namespace, key), {})
            if value is None:
                record.pop(field, None)
            else:
                record[field] = value

    def read_fields(self, namespace: str, key: str) -> dict[str, str]:
        with self._lock:
            return dict(self._records.get(self._scoped(namespace, key), {}))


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


type _RespReply = str | int | list[_RespReply] | None


class _CommandRefusedError(RuntimeError):
    """Valkey answered with an error. `args[0]` is its code, such as NOPERM for a missing right."""


def _read_resp_reply(sock: socket.socket, buf: bytearray) -> _RespReply:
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
        raise _CommandRefusedError(body.decode("utf-8", errors="replace").split(" ", 1)[0])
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
    if prefix == b"*":
        count = int(body)
        if not 0 <= count <= _MAX_RESP_ARRAY_ITEMS:
            raise ValueError(f"Invalid RESP array length: {count}")
        return [_read_resp_reply(sock, buf) for _ in range(count)]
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
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, key_prefix: str = "ssra:sec:"
    ) -> ValkeySecurityReplayStore | None:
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
            key_prefix=key_prefix,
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

    def _execute(self, *command: str, retryable: bool = False) -> _RespReply:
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
                    if isinstance(exc, _CommandRefusedError):
                        # Not an outage. Waiting does not help, and somebody has to repair it.
                        _log.error("valkey_refused_command command=%s code=%s", command[0], exc)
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

    def is_answering(self) -> bool:
        """Ask with the certificate and the password of this service, as every other command does."""
        try:
            return self._execute("PING", retryable=True) == "PONG"
        except SSRAError:
            return False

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

    def release_single_use(self, namespace: str, key: str) -> None:
        # GETDEL, because the access list of the store has no DEL.
        self._execute("GETDEL", self._full_key(namespace, key))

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

    def _counted(self, script: str, namespace: str, keys: Sequence[str], *arguments: str) -> int:
        full_keys = [self._full_key(namespace, key) for key in keys]
        reply = self._execute("EVAL", script, str(len(full_keys)), *full_keys, *arguments)
        if not isinstance(reply, int):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Valkey answered a counter with something else than a number",
                status_code=503,
            )
        return reply

    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        quiet = str(max(1, quiet_seconds))
        return self._counted(_ADD_UNTIL_QUIET_LUA, namespace, [key], str(amount), quiet)

    def count_within(
        self,
        namespace: str,
        groups: Sequence[Sequence[str]],
        *,
        limit: int,
        quiet_seconds: int,
        once: str | None,
    ) -> bool:
        keys = ([] if once is None else [once]) + [key for group in groups for key in group]
        quiet, width = str(max(1, quiet_seconds)), str(len(groups[0]))
        has_marker = "0" if once is None else "1"
        return bool(
            self._counted(_COUNT_WITHIN_LUA, namespace, keys, str(limit), quiet, width, has_marker)
        )

    def write_field(self, namespace: str, key: str, field: str, value: str | None) -> None:
        full_key = self._full_key(namespace, key)
        if value is None:
            self._execute("HDEL", full_key, field, retryable=True)
        else:
            self._execute("HSET", full_key, field, value, retryable=True)

    def read_fields(self, namespace: str, key: str) -> dict[str, str]:
        reply = self._execute("HGETALL", self._full_key(namespace, key), retryable=True)
        if not isinstance(reply, list) or len(reply) % 2:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Valkey answered a record with something else than fields and values",
                status_code=503,
            )
        return {str(reply[i]): str(reply[i + 1]) for i in range(0, len(reply), 2)}


def ceil_ttl_seconds(expires_at: datetime, current: datetime) -> int:
    """Round remaining TTL up to whole seconds with a 1-second floor to avoid pre-expiry replay windows."""
    return max(1, math.ceil((expires_at - current).total_seconds()))
