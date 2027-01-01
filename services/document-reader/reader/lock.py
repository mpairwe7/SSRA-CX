"""Takes from the process that opens a file all that it does not need to read one (ADR-059).

A hostile file may take over a parser. After `lock()` such a process can compute, and read and write
what is already open: the document and the pages. It cannot open a file, connect to anything, start a
program, or look into another process. So it finds no key of a service that runs beside it, which
matters most where all services share one container, as in the public demo.

`fcntl` and `ioctl` are left out on purpose: with them a process can make the system send a signal to
another one (`F_SETOWN` with `O_ASYNC`), although `kill` is refused.

The list names what is allowed, and everything else fails like a file that is not there. A computer
for which there is no list opens no document.
"""

from __future__ import annotations

import ctypes
import errno
import platform
import struct

_ALLOWED = (
    "read readv pread64 write writev close fstat lseek poll ppoll "
    "mmap mprotect munmap mremap brk madvise futex sched_yield sched_getaffinity membarrier rseq "
    "rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack set_robust_list restart_syscall "
    "clock_gettime clock_getres clock_nanosleep nanosleep gettimeofday time getrandom "
    "getpid gettid getuid geteuid getgid getegid uname sysinfo getrusage getcwd exit exit_group"
).split()
# From the headers of Linux: the numbers of these calls, in the order above. 32-bit ARM and others have
# other numbers. `poll` and `time` do not exist on 64-bit ARM.
_NUMBERS = {
    "x86_64": (
        0xC000003E,
        317,
        "0 19 17 1 20 3 5 8 7 271 9 10 11 25 12 28 202 24 204 324 334 13 14 15 131 273 219 "
        "228 229 230 35 96 201 318 39 186 102 107 104 108 63 99 98 79 60 231",
    ),
    "aarch64": (
        0xC00000B7,
        277,
        "63 65 67 64 66 57 80 62 - 73 222 226 215 216 214 233 98 124 123 283 293 134 135 139 "
        "132 99 128 113 114 115 101 169 - 278 172 178 174 175 176 177 160 179 165 17 93 94",
    ),
}
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_SET_MODE_FILTER = 1
_FOR_ALL_THREADS = 1
# The program of the filter: load a word, compare and jump, or end with an answer.
_LOAD, _JUMP_IF_EQUAL, _RETURN = 0x20, 0x15, 0x06
_WORD_OF_CALL, _WORD_OF_MACHINE = 0, 4
_ALLOW, _KILL = 0x7FFF0000, 0x80000000
_REFUSE = 0x00050000 | errno.EPERM


class LockError(Exception):
    """The process could not be locked, so it must not open a document."""


class _Program(ctypes.Structure):
    _fields_ = (("length", ctypes.c_ushort), ("steps", ctypes.c_char_p))


def _filter(machine: int, calls: list[int]) -> bytes:
    def step(code: int, value: int, if_true: int = 0, if_false: int = 0) -> bytes:
        return struct.pack("HBBI", code, if_true, if_false, value)

    return b"".join(
        [
            step(_LOAD, _WORD_OF_MACHINE),
            step(_JUMP_IF_EQUAL, machine, if_true=1),
            step(_RETURN, _KILL),
            step(_LOAD, _WORD_OF_CALL),
            # Each match jumps over the rest of the list and the refusal behind it.
            *(
                step(_JUMP_IF_EQUAL, call, if_true=len(calls) - place)
                for place, call in enumerate(calls)
            ),
            step(_RETURN, _REFUSE),
            step(_RETURN, _ALLOW),
        ]
    )


def lock() -> None:
    """Lock this process for good. Everything that it needs has to be loaded before."""
    if platform.machine() not in _NUMBERS:
        raise LockError(f"no list of system calls for {platform.machine()}")
    machine, seccomp, numbers = _NUMBERS[platform.machine()]
    steps = _filter(machine, [int(number) for number in numbers.split() if number != "-"])
    program = _Program(len(steps) // 8, steps)
    libc = ctypes.CDLL(None, use_errno=True)
    no, yes = ctypes.c_ulong(0), ctypes.c_ulong(1)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, yes, no, no, no) != 0 or (
        libc.syscall(
            ctypes.c_long(seccomp),
            ctypes.c_ulong(_SECCOMP_SET_MODE_FILTER),
            ctypes.c_ulong(_FOR_ALL_THREADS),
            ctypes.byref(program),
        )
        != 0
    ):
        raise LockError(f"the system refused the lock: errno {ctypes.get_errno()}")
