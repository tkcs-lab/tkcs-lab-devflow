"""Bounded subprocess execution for a trusted local sandbox runner."""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Event


class State(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


OUTPUT_LIMIT = "worker output exceeded its byte limit"
UNSUCCESSFUL = "sandbox command exited unsuccessfully"


@dataclass(frozen=True)
class Limits:
    seconds: int = 300
    log_bytes: int = 1024 * 1024
    memory_bytes: int = 2 * 1024**3
    scratch_bytes: int = 512 * 1024**2
    processes: int = 64
    cpus: int = 1

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in vars(self).values()):
            raise ValueError("worker resource limits must be positive integers")


@dataclass(frozen=True)
class Invocation:
    argv: tuple[str, ...]
    env: dict[str, str]
    relay_port: int | None = None


@dataclass(frozen=True)
class Exit:
    state: State
    code: int | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    reason: str = ""


def _signal_group(process, sig):
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        pass


def _exited(process):
    # Keep the leader unreaped until after the final signal. Its PGID cannot be recycled.
    return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


IDLE_WATCH = 1.0  # seconds between the empty idle calls of `watch`


def _watched(watch, chunk):
    """The answer of `watch`, or "" when it raises: a failing observer never costs the process."""
    try:
        answer = watch(chunk)
    except Exception:
        return ""
    return answer if isinstance(answer, str) else ""


def run(argv, home: Path, env, limits: Limits, cancel: Event, started, *, stall: int | None = None,
        watch=None) -> Exit:
    """Supervise a Linux runner and cap combined stdout/stderr without deadlocking pipes.

    `watch(chunk: bytes) -> str` sees every stdout chunk, the last one before the pipes close included, `b""` about
    once a second while the process is idle, and `b""` once more after the end of output. A non-empty answer ends the
    process: the exit is `FAILED` with the answer as its reason."""
    if cancel.is_set():
        return Exit(State.CANCELLED)
    deadline = time.monotonic() + limits.seconds
    logs = {"stdout": bytearray(), "stderr": bytearray()}
    state, reason = State.COMPLETED, ""
    watched = time.monotonic()
    with subprocess.Popen(argv, cwd=home, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
        try:
            started()
            last = time.monotonic()
            with selectors.DefaultSelector() as pipes:
                pipes.register(process.stdout, selectors.EVENT_READ, "stdout")
                pipes.register(process.stderr, selectors.EVENT_READ, "stderr")
                while True:
                    if cancel.is_set():
                        state = State.CANCELLED
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        state = State.TIMED_OUT
                        break
                    if stall is not None and time.monotonic() - last > stall:
                        state, reason = State.TIMED_OUT, "no output for the stall limit"
                        break
                    exited = _exited(process)
                    if exited:
                        _signal_group(process, signal.SIGKILL)
                    if not pipes.get_map() and exited:
                        break
                    ready = pipes.select(min(remaining, 0.05))
                    for key, _ in ready:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            pipes.unregister(key.fd)
                            continue
                        last = time.monotonic()
                        available = limits.log_bytes - sum(map(len, logs.values()))
                        logs[key.data].extend(chunk[:available])
                        if watch is not None and key.data == "stdout" and (stop := _watched(watch, chunk)):
                            state, reason = State.FAILED, stop
                            break
                        if len(chunk) > available:
                            state, reason = State.FAILED, OUTPUT_LIMIT
                            break
                    if state == State.FAILED:
                        break
                    if watch is not None and not ready and time.monotonic() - watched >= IDLE_WATCH:
                        watched = time.monotonic()
                        if stop := _watched(watch, b""):
                            state, reason = State.FAILED, stop
                            break
            if watch is not None and (stop := _watched(watch, b"")) and state == State.COMPLETED:
                state, reason = State.FAILED, stop  # the last call: an unterminated final line is judged only now
        finally:
            # The runner owns cleanup of the OS isolation unit, including descendants
            # that started another session. SIGTERM allows its cleanup handler to run.
            if not _exited(process):
                _signal_group(process, signal.SIGTERM)
                until = time.monotonic() + 0.5
                while not _exited(process) and time.monotonic() < until:
                    time.sleep(0.01)
            _signal_group(process, signal.SIGKILL)
            code = process.wait()
    if state == State.COMPLETED and code:
        state, reason = State.FAILED, UNSUCCESSFUL
    return Exit(state, code, bytes(logs["stdout"]), bytes(logs["stderr"]), reason)
