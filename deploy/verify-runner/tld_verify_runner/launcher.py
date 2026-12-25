"""The host launcher (plan 153, section 3.6): peer authentication, one job at a time, deadlines and cleanup.

The launcher accepts one connection at a time. It authenticates the peer, reads and validates the header,
reconciles leftovers, starts the job, relays the import to the holder, relays the command's output, sends the
result, relays the export and removes everything before it sends `C`. A watcher thread enforces the deadline and
notices a lost caller; it never reads a frame. Nothing the caller sends reaches a log line.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import secrets
import select
import socket
import stat
import struct
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import wire
from .config import ConfigError, LauncherConfig, load
from .engine import SO_PEERPIDFD, CleanupFailed, Engine, EngineError
from .request import Limits, Refused, Request, validate

DEFAULT_CONFIG = "/etc/tld-verify-runner/launcher.json"
DEFAULT_RUNTIME_DIR = "/run/tld-verify-launcher"
REASON_BYTES = 200
CHUNK = 65536
MIB = 1024**2
# The caps of plan 3.4: at most 60000 records of four length bytes, 32 MiB of record JSON, a zero terminator.
RECORDS = 60000
RECORD_JSON = 32 * MIB
_UCRED = struct.Struct("3i")
_CGROUP_BYTES = 65536


def one_line(text: str | bytes, limit: int = REASON_BYTES) -> str:
    """One printable ASCII line of at most `limit` bytes; anything else becomes a space."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    cleaned = " ".join("".join(char if " " <= char <= "~" else " " for char in text).split())
    return cleaned[:limit]


def stream_cap(limits: Limits) -> int:
    """The largest tree stream the caps of 3.4 allow for these limits."""
    return limits.scratch_bytes + RECORD_JSON + 4 * RECORDS + 4


# -- authentication ------------------------------------------------------------------------------------------


def _cgroup_path(path: Path) -> str:
    """The cgroup v2 path of one process; Refused unless there is exactly one `0::` line with an absolute path."""
    try:
        with open(path, "rb") as handle:
            text = handle.read(_CGROUP_BYTES).decode("utf-8", "strict")
    except (OSError, ValueError):
        raise Refused("peer: the cgroup cannot be read") from None
    lines = [line[3:] for line in text.splitlines() if line.startswith("0::")]
    if len(lines) != 1 or not lines[0].startswith("/") or len(lines[0]) < 2:
        raise Refused("peer: not a cgroup v2 process")
    return lines[0]


def _alive(pidfd: int) -> bool:
    """A pidfd becomes readable when its process has exited."""
    poller = select.poll()
    poller.register(pidfd, select.POLLIN)
    return not poller.poll(0)


def authenticate(sock: Any, config: LauncherConfig, engine: Any, *, proc: Path = Path("/proc")) -> None:
    """Refused unless the peer is a live process of the one controller container with the workload ids."""
    try:
        pid, uid, gid = _UCRED.unpack(sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size))
    except (OSError, struct.error):
        raise Refused("peer: credentials unavailable") from None
    if uid != config.workload_uid or gid != config.workload_gid:
        raise Refused("peer: wrong user or group")
    if pid <= 0:
        raise Refused("peer: no process")
    try:
        pidfd = sock.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD)
    except OSError:
        raise Refused("peer: no process descriptor") from None
    if type(pidfd) is not int or pidfd < 0:
        raise Refused("peer: no process descriptor")
    try:
        peer_path = _cgroup_path(Path(proc) / str(pid) / "cgroup")
        cid = engine.caller_container()
        parts = peer_path.split("/")
        name, parent = parts[-1], (parts[-2] if len(parts) >= 3 else "")
        if name != f"docker-{cid}.scope" and not (name == cid and parent == "docker"):
            raise Refused("peer: not in the controller container")
        try:
            container_pid = engine.container_pid(cid)
        except EngineError:
            raise Refused("peer: the controller container has no process") from None
        if _cgroup_path(Path(proc) / str(container_pid) / "cgroup") != peer_path:
            raise Refused("peer: not in the controller container")
        # Both paths are read; only now does the descriptor tell whether `pid` still named the peer.
        if not _alive(pidfd):
            raise Refused("peer: the process ended")
    finally:
        os.close(pidfd)


# -- connection helpers ----------------------------------------------------------------------------------------


class _Stop(Exception):
    """Ends one connection: `outcome` for the log, `reason` for an `F` frame (None sends none)."""

    def __init__(self, outcome: str, reason: str | None = None) -> None:
        super().__init__(outcome)
        self.outcome = outcome
        self.reason = reason


class _Link:
    """Frames to and from the caller. Sending is serialized; any send error marks the link broken."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn
        self._lock = threading.Lock()
        self.broken = False

    def write(self, data: Any) -> int:
        self._conn.sendall(data)
        return len(data)

    def read(self, size: int) -> bytes:
        return self._conn.recv(size)

    def send(self, type: bytes, payload: bytes = b"") -> None:
        with self._lock:
            if self.broken:
                raise BrokenPipeError("the caller is gone")
            try:
                wire.send(self, type, payload)
            except OSError:
                self.broken = True
                raise

    def recv(self) -> tuple[bytes, bytes] | None:
        return wire.recv(self)

    def bound(self, seconds: float) -> None:
        """Every later send gives up after `seconds`: a peer that stops reading cannot hold the launcher."""
        try:
            self._conn.settimeout(seconds)
        except OSError:
            pass

    def fail(self, reason: str) -> None:
        try:
            self.send(wire.FAILURE, one_line(reason).encode())
        except (OSError, wire.ProtocolError):
            pass


@dataclass(frozen=True)
class Timeouts:
    header: float = 10.0          # to receive the header
    grace: float = 10.0           # added to limits.seconds for import, command and export
    interval: float = 0.5         # how often a lost job is killed again
    job: float | None = None      # tests only: replaces limits.seconds + grace


READ, WATCH, DONE = "read", "watch", "done"


class _Watch(threading.Thread):
    """Enforces the deadline and notices a lost caller. It polls the connection only while the main thread does
    not read it (mode WATCH), and never consumes a byte. On loss it sets `cancel`, shuts the connection down and
    calls `job.kill()` every interval until the main thread begins to close the job; kill and close never overlap."""

    def __init__(self, conn: Any, timeouts: Timeouts) -> None:
        super().__init__(name="tvr-watch", daemon=True)
        self._conn = conn
        self._timeouts = timeouts
        self._cond = threading.Condition()
        self._mode = READ
        self._epoch = 0               # counts mode changes, so a poll that spans one is never acted on
        self._deadline = time.monotonic() + timeouts.header
        self._stopped = False
        self._job: Any = None
        self._closing = False
        self._kill_lock = threading.Lock()
        self.cancel = threading.Event()
        self.reason: str | None = None

    # -- called by the main thread

    def set_mode(self, mode: str) -> None:
        with self._cond:
            self._mode = mode
            self._epoch += 1
            self._cond.notify_all()

    def set_deadline(self, seconds: float) -> None:
        with self._cond:
            self._deadline = time.monotonic() + seconds
            self._cond.notify_all()

    def set_job(self, job: Any) -> None:
        with self._cond:
            self._job = job
            deadline = self.reason == "deadline"
        if deadline:
            job.deadline_passed.set()

    def begin_close(self) -> None:
        with self._kill_lock:
            self._closing = True

    def check(self) -> None:
        if self.cancel.is_set():
            raise _Stop(self.reason or "lost")

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self.is_alive():
            self.join()

    def lose(self, reason: str) -> None:
        with self._cond:
            if self.cancel.is_set():
                return
            self.reason = reason
            self.cancel.set()
            job = self._job
            self._cond.notify_all()
        if reason == "deadline" and job is not None:
            job.deadline_passed.set()
        try:
            self._conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._kill_job()

    # -- the thread

    def _kill_job(self) -> None:
        with self._kill_lock:
            with self._cond:
                job = self._job
            if self._closing or job is None:
                return
            try:
                job.kill()
            except Exception:  # noqa: BLE001 - kill is retried; one failure must not end the watcher
                pass

    def _peek(self, wait: float) -> str | None:
        """'aborted' or 'lost' when the caller sent something or went away, None when nothing happened."""
        poller = select.poll()
        try:
            poller.register(self._conn.fileno(), select.POLLIN | select.POLLPRI)
            events = poller.poll(max(0, int(wait * 1000)))
        except (OSError, ValueError):
            return "lost"
        if not events:
            return None
        try:
            head = self._conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return None
        except OSError:
            return "lost"
        return "aborted" if head == wire.ABORT else "lost"

    def run(self) -> None:
        while True:
            with self._cond:
                if self._stopped:
                    return
                mode = self._mode
                epoch = self._epoch
                remaining = self._deadline - time.monotonic()
            if self.cancel.is_set():
                self._kill_job()
                with self._cond:
                    if not self._stopped:
                        self._cond.wait(self._timeouts.interval)
                continue
            if mode != DONE and remaining <= 0:
                self.lose("deadline")
                continue
            wait = self._timeouts.interval if mode == DONE else max(0.0, min(self._timeouts.interval, remaining))
            if mode == WATCH:
                found = self._peek(wait)
                if found is not None:
                    with self._cond:
                        still = self._epoch == epoch and not self._stopped
                    if still:
                        self.lose(found)
                continue
            with self._cond:
                if not self._stopped:
                    self._cond.wait(wait)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _log_stderr(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


# -- the launcher --------------------------------------------------------------------------------------------


class Launcher:
    """Serves one connection at a time on `listener`; `authenticate(sock, config, engine)` raises Refused."""

    def __init__(self, config: LauncherConfig, engine: Any, authenticate: Callable[..., Any], listener: Any, *,
                 timeouts: Timeouts | None = None, log: Callable[[str], None] = _log_stderr) -> None:
        self._config = config
        self._engine = engine
        self._authenticate = authenticate
        self._listener = listener
        self._timeouts = timeouts or Timeouts()
        self._log = log

    def serve_forever(self) -> None:
        """Reconcile once at start (a failure is retried before the first job), then serve until stopped."""
        try:
            self._engine.reconcile()
        except CleanupFailed:
            self._log("launcher: cleanup at start unresolved; it is retried before every job")
        while True:
            self.serve_one()

    def serve_one(self) -> None:
        try:
            conn, _ = self._listener.accept()
        except OSError:
            time.sleep(self._timeouts.interval)
            return
        try:
            self._handle(conn)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    # -- one connection

    def _handle(self, conn: Any) -> None:
        started = time.monotonic()
        job_id = secrets.token_hex(6)
        shape = "-"
        outcome = "failed"
        link = _Link(conn)
        watch = _Watch(conn, self._timeouts)
        try:
            try:
                self._authenticate(conn, self._config, self._engine)
            except Refused as error:
                raise _Stop("refused", str(error)) from None
            except Exception:  # noqa: BLE001 - any doubt about the peer is a refusal
                raise _Stop("refused", "peer: authentication failed") from None
            watch.set_deadline(self._timeouts.header)
            watch.start()
            request = self._read_header(link, watch)
            shape = request.shape
            watch.set_deadline(self._timeouts.job if self._timeouts.job is not None
                               else request.limits.seconds + self._timeouts.grace)
            outcome = self._run(request, job_id, link, watch)
        except _Stop as stop:
            outcome = stop.outcome if stop.outcome == "cleanup-failed" else (watch.reason or stop.outcome)
            if stop.reason is not None:
                link.bound(self._timeouts.header)
                link.fail(stop.reason)
        except Exception:  # noqa: BLE001 - the launcher must survive any one connection
            outcome = "failed"
            link.bound(self._timeouts.header)
            link.fail("runner: internal error")
        finally:
            watch.stop()
            self._log(f"launcher: job={job_id} shape={shape} outcome={outcome} "
                      f"seconds={time.monotonic() - started:.1f}")

    def _read_header(self, link: _Link, watch: _Watch) -> Request:
        try:
            frame = link.recv()
        except wire.ProtocolError:
            raise _Stop("failed", "protocol: malformed header frame") from None
        except OSError:
            raise _Stop("lost") from None
        if frame is None:
            raise _Stop("closed")
        type, payload = frame
        if type != wire.HEADER:
            raise _Stop("failed", "protocol: expected a header")
        try:
            data = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_duplicates)
        except (ValueError, RecursionError):
            raise _Stop("refused", "header: not valid JSON") from None
        try:
            return validate(data, self._config)
        except Refused as error:
            raise _Stop("refused", str(error)) from None

    def _run(self, request: Request, job_id: str, link: _Link, watch: _Watch) -> str:
        engine = self._engine
        watch.set_mode(WATCH)
        try:
            engine.reconcile()
        except CleanupFailed:
            raise _Stop("cleanup-failed", "cleanup unresolved") from None
        except EngineError:
            raise _Stop("cleanup-failed", "cleanup unresolved") from None
        watch.check()
        try:
            job = engine.start_job(request, job_id, watch.cancel)
        except CleanupFailed:
            raise _Stop("cleanup-failed", "cleanup unresolved") from None
        except EngineError:
            raise _Stop("failed", "runner: the job could not be started") from None
        watch.set_job(job)
        failure: _Stop | None = None
        try:
            self._exchange(job, request, link, watch)
        except _Stop as stop:
            failure = stop
        except Exception:  # noqa: BLE001 - the job is closed whatever happened
            failure = _Stop("failed", "runner: internal error")
        watch.set_mode(DONE)
        watch.begin_close()
        try:
            job.close()
        except Exception:  # noqa: BLE001 - CleanupFailed or anything else: nothing is confirmed
            raise _Stop("cleanup-failed", "cleanup unresolved") from None
        if failure is not None:
            raise failure
        # The deadline no longer runs (cleanup may take long); the last frame has its own bound.
        link.bound(self._timeouts.header)
        try:
            link.send(wire.CLEANED)
        except (OSError, wire.ProtocolError):
            raise _Stop("lost") from None
        return "done"

    def _exchange(self, job: Any, request: Request, link: _Link, watch: _Watch) -> None:
        watch.check()
        try:
            self._engine.check_unit(job)
        except EngineError as error:
            # The reason is a fixed string of the engine (no path, content or request data).
            self._log(f"launcher: unit check refused: {error}")
            raise _Stop("failed", "runner: the unit limits could not be confirmed") from None
        watch.check()
        cap = stream_cap(request.limits)
        watch.set_mode(READ)
        self._send(link, watch, wire.READY)
        self._relay_import(link, job, watch, cap)
        watch.set_mode(WATCH)
        self._holder_ready(job)
        watch.check()
        try:
            command = job.start_command()
        except EngineError:
            raise _Stop("failed", "runner: the command could not be started") from None
        self._relay_output(command, job, link, watch, request.limits.log_bytes)
        watch.check()
        try:
            code, oom = job.command_result()
        except EngineError:
            raise _Stop("failed", "runner: the command did not run to its end") from None
        try:
            job.remove_command()
        except EngineError:
            raise _Stop("failed", "runner: the command container could not be removed") from None
        watch.check()
        self._send(link, watch, wire.RESULT, json.dumps({"code": code, "oom": oom}).encode())
        try:
            wire.send(job.holder.stdin, wire.EXPORT_NOW)
        except (OSError, ValueError, wire.ProtocolError):
            raise _Stop("failed", "runner: the holder ended before the export") from None
        self._relay_export(job, link, watch, cap)

    def _send(self, link: _Link, watch: _Watch, type: bytes, payload: bytes = b"") -> None:
        try:
            link.send(type, payload)
        except (OSError, wire.ProtocolError):
            watch.lose("lost")
            raise _Stop("lost") from None

    def _relay_import(self, link: _Link, job: Any, watch: _Watch, cap: int) -> None:
        total = 0
        while True:
            try:
                frame = link.recv()
            except wire.ProtocolError:
                raise _Stop("failed", "protocol: malformed import frame") from None
            except OSError:
                frame = None
            if frame is None:
                watch.lose("lost")
                raise _Stop("lost")
            type, payload = frame
            if type == wire.ABORT:
                watch.lose("aborted")
                raise _Stop("aborted")
            if type not in (wire.IMPORT_DATA, wire.IMPORT_END) or (type == wire.IMPORT_DATA and not payload):
                raise _Stop("failed", "protocol: unexpected frame during the import")
            total += len(payload)
            if total > cap:
                raise _Stop("failed", "runner: the import exceeds its limits")
            try:
                wire.send(job.holder.stdin, type, payload)
            except (OSError, ValueError, wire.ProtocolError):
                raise _Stop("failed", "runner: the holder ended during the import") from None
            if type == wire.IMPORT_END:
                return

    def _holder_ready(self, job: Any) -> None:
        try:
            frame = wire.recv(job.holder.stdout)
        except (OSError, ValueError, wire.ProtocolError):
            frame = None
        if frame is not None and frame[0] == wire.READY:
            return
        if frame is not None and frame[0] == wire.FAILURE:
            raise _Stop("failed", "holder: " + one_line(frame[1], REASON_BYTES - 8))
        raise _Stop("failed", "runner: the holder did not take the import")

    def _relay_output(self, command: Any, job: Any, link: _Link, watch: _Watch, log_bytes: int) -> None:
        limit = log_bytes + 1
        state = {"total": 0}
        lock = threading.Lock()

        def pump(stream: Any, type: bytes) -> None:
            while True:
                try:
                    chunk = stream.read(CHUNK)
                except (OSError, ValueError):
                    return
                if not chunk:
                    return
                with lock:
                    room = limit - state["total"]
                    piece = chunk[:max(0, room)]
                    state["total"] += len(piece)
                    exceeded = bool(piece) and state["total"] >= limit
                if piece and not link.broken:
                    try:
                        link.send(type, piece)
                    except (OSError, wire.ProtocolError):
                        watch.lose("lost")
                if exceeded:
                    job.output_exceeded.set()
                    try:
                        job.kill_command()
                    except Exception:  # noqa: BLE001 - fall back to removing the containers
                        job.kill()

        threads = [threading.Thread(target=pump, args=(command.stdout, wire.STDOUT), daemon=True),
                   threading.Thread(target=pump, args=(command.stderr, wire.STDERR), daemon=True)]
        for thread in threads:
            thread.start()
        command.wait()
        for thread in threads:
            thread.join()
        if link.broken:
            watch.lose("lost")
        if job.output_exceeded.is_set():
            raise _Stop("failed", "runner: output limit exceeded")

    def _relay_export(self, job: Any, link: _Link, watch: _Watch, cap: int) -> None:
        total = 0
        while True:
            try:
                frame = wire.recv(job.holder.stdout)
            except (OSError, ValueError, wire.ProtocolError):
                raise _Stop("failed", "runner: the holder sent a malformed export") from None
            if frame is None:
                raise _Stop("failed", "runner: the holder ended during the export")
            type, payload = frame
            if type == wire.EXPORT_DATA and payload:
                total += len(payload)
                if total > cap:
                    raise _Stop("failed", "runner: the export exceeds its limits")
                self._send(link, watch, wire.EXPORT_DATA, payload)
            elif type == wire.EXPORT_END:
                self._send(link, watch, wire.EXPORT_END)
                return
            elif type == wire.EXPORT_REFUSED:
                self._send(link, watch, wire.EXPORT_REFUSED, one_line(payload).encode())
                return
            else:
                raise _Stop("failed", "runner: the holder sent an unexpected frame")


# -- command line --------------------------------------------------------------------------------------------


class LockHeld(Exception):
    """Another launcher, preflight or reconcile holds the runtime lock."""


def take_lock(runtime_dir: str | Path) -> int:
    """An exclusive, non-blocking `flock` on `<runtime_dir>/lock`; the descriptor stays open while it is held."""
    path = Path(runtime_dir) / "lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise LockHeld("another launcher holds the lock") from None
    except OSError:
        os.close(fd)
        raise
    return fd


def _check_listener(sock: socket.socket) -> socket.socket:
    name = sock.getsockname()
    if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
        raise ValueError("the listener is not a Unix stream socket")
    if not name or (isinstance(name, str) and name.startswith("\0")) or (isinstance(name, bytes) and name[:1] == b"\0"):
        raise ValueError("the listener is not a socket file")
    if not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        raise ValueError("the listener does not listen")
    return sock


def listener_from(socket_path: str | None, env: dict[str, str], *, fd: int = 3) -> socket.socket:
    """The inherited socket (`LISTEN_FDS=1`, descriptor 3) or a new socket file at `socket_path`."""
    inherited = env.get("LISTEN_FDS") is not None
    if inherited and socket_path is not None:
        raise ValueError("--socket and an inherited socket are both given")
    if inherited:
        if env.get("LISTEN_FDS") != "1" or env.get("LISTEN_PID") != str(os.getpid()):
            raise ValueError("expected exactly one inherited socket")
        return _check_listener(socket.socket(fileno=fd))
    if socket_path is None:
        raise ValueError("no socket: give --socket or start through the socket unit")
    if not os.path.isabs(socket_path):
        raise ValueError("--socket must be an absolute path")
    try:
        if stat.S_ISSOCK(os.lstat(socket_path).st_mode):
            os.unlink(socket_path)
    except FileNotFoundError:
        pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o117)  # the socket file is created with mode 0660 at most
    try:
        sock.bind(socket_path)
        sock.listen(16)
    except OSError:
        sock.close()
        raise
    finally:
        os.umask(previous)
    return _check_listener(sock)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tld-verify-launcher", description="Host launcher of the verify runner.")
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="launcher configuration (JSON, owned by root)")
    parser.add_argument("--socket", default=None, help="listen on this socket file instead of descriptor 3")
    parser.add_argument("--runtime-dir", default=DEFAULT_RUNTIME_DIR, help="directory of the lock file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--preflight", action="store_true", help="check the host and the image, then exit")
    action.add_argument("--reconcile", action="store_true", help="remove leftovers of earlier jobs, then exit")
    return parser


def main(argv: list[str] | None = None, *, load_config: Callable[[str], LauncherConfig] = load,
         engine_factory: Callable[[LauncherConfig], Any] = Engine,
         authenticator: Callable[..., Any] = authenticate, timeouts: Timeouts | None = None) -> int:
    """Exit 0 on success, 1 on a problem, 2 on a usage error. The keyword arguments exist for tests only."""
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(f"tld-verify-launcher: {error}", file=sys.stderr)
        return 1
    try:
        lock = take_lock(args.runtime_dir)
    except LockHeld as error:
        print(f"tld-verify-launcher: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"tld-verify-launcher: cannot open the lock file: {error.strerror}", file=sys.stderr)
        return 1
    try:
        engine = engine_factory(config)
        if args.reconcile:
            try:
                engine.reconcile()
            except CleanupFailed as error:
                print(f"tld-verify-launcher: {error}", file=sys.stderr)
                return 1
            return 0
        problems = engine.preflight()
        for problem in problems:
            print(f"problem: {problem}", file=sys.stderr if not args.preflight else sys.stdout)
        if args.preflight:
            if not problems:
                print("preflight: ok")
            return 1 if problems else 0
        if problems:
            return 1
        try:
            listener = listener_from(args.socket, dict(os.environ))
        except (OSError, ValueError) as error:
            print(f"tld-verify-launcher: {error}", file=sys.stderr)
            return 2 if isinstance(error, ValueError) else 1
        for name in ("LISTEN_FDS", "LISTEN_PID", "LISTEN_FDNAMES"):
            os.environ.pop(name, None)
        Launcher(config, engine, authenticator, listener, timeouts=timeouts).serve_forever()
        return 0
    finally:
        os.close(lock)
