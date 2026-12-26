"""The runner client: runs in the controller container, one `worker-verify` call per process (plan 153, section 3.5).

It packs the trees of the call, sends them to the launcher over its socket, relays the command's output and takes
back the result. The result comes from an untrusted verifier: it is received into an unnamed spool file, checked
completely and only then applied, after the launcher has confirmed that its containers and volume are gone (`C`).
Every failure of the runner itself ends with status 197 and one line `tld-verify-runner: <reason>` on stderr.
"""
from __future__ import annotations

import ctypes
import dataclasses
import errno
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import socket
import stat
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, BinaryIO, Mapping, Sequence

from . import RUNNER_FAILED, tree, wire
from .config import PATH_CHARS, ClientConfig
from .request import LIMIT_KEYS

PREFIX = "tld-verify-runner: "
VENV = ".venv"
PARTIAL = ".venv.partial-verify"
MEMORY_LINE = "memory limit reached"
RESERVED_LINE = "command exit status 197 is reserved"
FILE_CAP = 1 << 20               # `.gitignore` and `tests/requirements.txt` of a worktree
STAND_IN_MTIME = 0
STAND_IN_FILES = {".git/HEAD": b"ref: refs/heads/main\n",
                  ".git/config": b"[core]\n\trepositoryformatversion = 0\n\tbare = false\n"}
STAND_IN_DIRS = (".git", ".git/objects", ".git/refs", ".git/refs/heads")
NO_MARKER = ("project", ".tld-no-marker")   # a worktree result has no exit marker: `apply` is given a name that is never there
WORKTREE_SCRIPT = 'cd -- "$1" && exec "$2"'
_WORD = r"[A-Za-z0-9_]+"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_RENAME_NOREPLACE = 1
_ABORT_FRAME = wire.ABORT + (0).to_bytes(4, "big")


class RunnerFailure(Exception):
    """The runner itself failed: status 197 with this one-line reason."""


@dataclass(frozen=True)
class Call:
    """One parsed `worker-verify` call. `kind` is verify, retire, final or worktree."""
    shape: str
    kind: str
    project: str
    home: str
    argv: tuple[str, ...]
    env: Mapping[str, str]
    limits: Mapping[str, int]
    project_parts: tuple[str, ...]   # below `base`, the tree or worktree root
    home_parts: tuple[str, ...]      # below the scratch root
    base: str

    def header(self) -> dict[str, Any]:
        return {"v": 1, "shape": self.shape, "project": self.project, "home": self.home, "argv": list(self.argv),
                "env": dict(self.env), "limits": dict(self.limits)}


def _fail(reason: str):
    raise RunnerFailure(reason)


# --- the call ---

def _limits(env: Mapping[str, str]) -> dict[str, int]:
    raw = env.get("TLD_WORKER_LIMITS")
    try:
        data = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or set(data) != set(LIMIT_KEYS):
        _fail("limits: TLD_WORKER_LIMITS is missing or has unknown or missing keys")
    if not all(type(data[key]) is int and data[key] > 0 for key in LIMIT_KEYS):
        _fail("limits: not positive integers")
    return {key: data[key] for key in LIMIT_KEYS}


def _component(name: str) -> bool:
    return PATH_CHARS.fullmatch(name) is not None and name not in (".", "..")


def parse_call(argv: Sequence[str], env: Mapping[str, str], config: ClientConfig) -> Call:
    """The call `worker-verify PROJECT HOME - - -- ARGV...` and its shape, or `RunnerFailure`."""
    argv = list(argv)
    if len(argv) < 7 or argv[0] != "worker-verify" or argv[3:6] != ["-", "-", "--"]:
        _fail("unsupported invocation: expected worker-verify PROJECT HOME - - -- ARGV...")
    project, home, command = argv[1], argv[2], tuple(argv[6:])
    if not all(posixpath.isabs(path) and posixpath.normpath(path) == path and PATH_CHARS.fullmatch(path)
               for path in (project, home)):
        _fail("unsupported invocation: paths must be absolute, normalized and use plain characters")
    limits = _limits(env)
    scratch = re.escape(config.scratch_root)
    found = re.fullmatch(rf"{scratch}/(tld-(verify|retire|final)-{_WORD})/(project|tree)", project)
    if found:
        group, kind, leaf = found.group(1), found.group(2), found.group(3)
        if kind == "verify" and leaf == "project" and home == f"{config.scratch_root}/{group}/runtime":
            home_parts = (group, "runtime")
        elif re.fullmatch(rf"{scratch}/tld-offline-{_WORD}", home):
            home_parts = (home[len(config.scratch_root) + 1:],)
        else:
            _fail("unsupported invocation: home is not the home of a tree call")
        return Call("tree", kind, project, home, command, dict(env), limits, (group, leaf), home_parts,
                    config.scratch_root)
    prefix = config.worktree_root + "/"
    parts = tuple(project[len(prefix):].split("/")) if project.startswith(prefix) else ()
    if len(parts) != 2 or not all(_component(part) for part in parts):
        _fail("unsupported invocation: project is not a tree or worktree path of the runner")
    if re.fullmatch(rf"{scratch}/tld-worktree-seed-{_WORD}", home) is None:
        _fail("unsupported invocation: home is not the home of a worktree call")
    expected = ("/bin/sh", "-ec", WORKTREE_SCRIPT, "prepare", project, home + "/seed/bin/prepare-env")
    if command != expected:
        _fail("unsupported invocation: not the worktree preparation call")
    return Call("worktree", "worktree", project, home, command, dict(env), limits, parts,
                (home[len(config.scratch_root) + 1:],), config.worktree_root)


# --- opening trees without following links ---

def _open_below(base: str, parts: Sequence[str], what: str) -> int:
    """The directory `base/parts...`: `base` is administrator configuration, every other component must be no link."""
    try:
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as error:
        _fail(f"{what}: cannot open the root ({errno.errorcode.get(error.errno, error.errno)})")
    try:
        for part in parts:
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except OSError as error:
                _fail(f"{what}: {part!r} is missing, a link or not a directory ({errno.errorcode.get(error.errno, error.errno)})")
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _present(dir_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _read_small(dir_fd: int, name: str, path: str) -> tuple[tree.Entry, bytes] | None:
    """`name` below `dir_fd` as a stream record with its bytes; None when absent. A link or other type is refused."""
    try:
        before = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        _fail(f"worktree: {path} is not a regular file")
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=dir_fd)
    except OSError as error:
        _fail(f"worktree: cannot read {path} ({errno.errorcode.get(error.errno, error.errno)})")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            _fail(f"worktree: {path} changed while it was opened")
        if info.st_nlink != 1:
            _fail(f"worktree: {path} is a hard link")
        if info.st_size > FILE_CAP:
            _fail(f"worktree: {path} is larger than {FILE_CAP} bytes")
        chunks, size = [], 0
        while chunk := os.read(fd, FILE_CAP + 1 - size):
            chunks.append(chunk)
            size += len(chunk)
            if size > FILE_CAP:
                _fail(f"worktree: {path} is larger than {FILE_CAP} bytes")
    finally:
        os.close(fd)
    data = b"".join(chunks)
    entry = tree.Entry("project", path, "file", stat.S_IMODE(info.st_mode), info.st_mtime_ns, len(data),
                       hashlib.sha256(data).hexdigest(), "", True)
    return entry, data


def worktree_extra(project_fd: int) -> list[tuple[tree.Entry, bytes]]:
    """What a worktree preparation gets of the project: the ignore rules, the requirements file and a stand-in Git
    directory. Refuses an existing `.venv` or `.venv.partial-verify` and a link or wrong type among the three paths."""
    for name in (VENV, PARTIAL):
        if _present(project_fd, name):
            _fail(f"worktree: {name} exists already")
    extra: list[tuple[tree.Entry, bytes]] = []
    found = _read_small(project_fd, ".gitignore", ".gitignore")
    if found:
        extra.append(found)
    try:
        info = os.stat("tests", dir_fd=project_fd, follow_symlinks=False)
    except FileNotFoundError:
        info = None
    if info is not None:
        if not stat.S_ISDIR(info.st_mode):
            _fail("worktree: tests is not a directory")
        try:
            tests_fd = os.open("tests", _DIR_FLAGS, dir_fd=project_fd)
        except OSError as error:
            _fail(f"worktree: cannot open tests ({errno.errorcode.get(error.errno, error.errno)})")
        try:
            opened = os.fstat(tests_fd)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                _fail("worktree: tests changed while it was opened")
            requirements = _read_small(tests_fd, "requirements.txt", "tests/requirements.txt")
        finally:
            os.close(tests_fd)
        if requirements:
            extra.append((tree.Entry("project", "tests", "dir", stat.S_IMODE(opened.st_mode), opened.st_mtime_ns, 0, "",
                                     "", True), b""))
            extra.append(requirements)
    for path in STAND_IN_DIRS:
        extra.append((tree.Entry("project", path, "dir", 0o755, STAND_IN_MTIME, 0, "", "", True), b""))
    for path, data in STAND_IN_FILES.items():
        extra.append((tree.Entry("project", path, "file", 0o644, STAND_IN_MTIME, len(data),
                                 hashlib.sha256(data).hexdigest(), "", True), data))
    return extra


# --- the result of a worktree preparation ---

def link_allowed(target: str, interpreters: Sequence[str]) -> bool:
    """A link inside `.venv` names one entry of its own directory, or is exactly one of the configured interpreters."""
    return target in interpreters or (target not in ("", ".", "..") and "/" not in target)


def worktree_accept(config: ClientConfig):
    """`accept(entry)` for a worktree result: only `.venv` below the project, link rules inside it; `home` is discarded."""
    def accept(entry: tree.Entry) -> bool:
        if entry.root == "home":
            return True
        if entry.path == VENV:
            return entry.type == "dir"
        if not entry.path.startswith(VENV + "/") or entry.path == f"{VENV}/{NO_MARKER[1]}":
            return False   # the second is the name `apply` is given as its marker: the result may not use it
        if entry.type == "symlink":
            return link_allowed(entry.target, config.interpreters)
        return True
    return accept


def venv_plan(plan: tree.Plan) -> tuple[tree.Plan, tree.Entry | None]:
    """The plan of the `.venv` content, with paths relative to it, and the `.venv` entry itself; `home` is dropped."""
    def inside(entry: tree.Entry) -> tree.Entry | None:
        if entry.root != "project" or not entry.path.startswith(VENV + "/"):
            return None
        return dataclasses.replace(entry, path=entry.path[len(VENV) + 1:])
    root = next((entry for entry, _ in plan.puts if (entry.root, entry.path) == ("project", VENV)), None)
    puts = tuple((moved, offset) for entry, offset in plan.puts if (moved := inside(entry)) is not None)
    meta = tuple(moved for entry in plan.meta if (moved := inside(entry)) is not None)
    return tree.Plan(deletions=(), puts=puts, unchanged=(), meta=meta), root


def _renameat2(old_fd: int, old: str, new_fd: int, new: str) -> None:
    """`renameat2(RENAME_NOREPLACE)`; there is no fallback."""
    try:
        function = ctypes.CDLL(None, use_errno=True).renameat2
    except (OSError, AttributeError):
        raise OSError(errno.ENOSYS, "renameat2 is not available") from None
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(old_fd, os.fsencode(old), new_fd, os.fsencode(new), _RENAME_NOREPLACE) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))


def _same(first: os.stat_result, second: os.stat_result) -> bool:
    return (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _created(project_fd: int, partial_fd: int) -> os.stat_result:
    """The identity of the directory just made by the exclusive `mkdir`, or a runner failure. The opened directory
    must be a directory of this user with no permission beyond the owner's, empty, and the one the name leads to.
    A process of the same user can still swap the name in the moment between `mkdir` and `open` (and change the
    content later): these checks refuse a swap they can see, they cannot exclude one of an equal."""
    opened = os.fstat(partial_fd)
    try:
        named = os.stat(PARTIAL, dir_fd=project_fd, follow_symlinks=False)
    except OSError as error:
        _fail(f"worktree: {PARTIAL} was replaced ({errno.errorcode.get(error.errno, error.errno)})")
    if not _same(opened, named):
        _fail(f"worktree: {PARTIAL} was replaced")
    if (not stat.S_ISDIR(opened.st_mode) or opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) & ~0o700
            or os.listdir(partial_fd)):
        _fail(f"worktree: {PARTIAL} is not the directory this run created")
    return opened


def _leads_to(project_fd: int, name: str, identity: os.stat_result) -> bool:
    try:
        return _same(os.stat(name, dir_fd=project_fd, follow_symlinks=False), identity)
    except OSError:
        return False


def _discard_partial(project_fd: int, partial_fd: int, identity: os.stat_result | None) -> None:
    """Best effort after a failed publication: empty the directory this run created and verified (`identity`), by
    its descriptor, and remove the name only while it still leads to that same directory. A directory that was not
    verified as ours (`identity` None, or a descriptor that now names another directory) is never touched. A
    leftover would block every later preparation; no failure here may hide the first one."""
    if identity is None:
        return
    try:
        if not _same(os.fstat(partial_fd), identity):
            return
        os.fchmod(partial_fd, 0o700)
        for child in os.listdir(partial_fd):
            if stat.S_ISDIR(os.stat(child, dir_fd=partial_fd, follow_symlinks=False).st_mode):
                tree._rmtree(partial_fd, child)
            else:
                os.unlink(child, dir_fd=partial_fd)
        if _leads_to(project_fd, PARTIAL, identity):
            os.rmdir(PARTIAL, dir_fd=project_fd)
    except Exception:  # noqa: BLE001 - OSError, tree.TreeError, RecursionError or anything else: best effort
        pass


def publish_venv(project_fd: int, plan: tree.Plan, spool: BinaryIO) -> None:
    """Write the `.venv` of a result into a new `.venv.partial-verify` and publish it without replacing anything.

    The directory is checked to be the one this run created after `open`, again right before `renameat2`, and the
    published `.venv` afterwards; any difference is a runner failure."""
    inner, root = venv_plan(plan)
    if root is None:
        return
    try:
        os.mkdir(PARTIAL, 0o700, dir_fd=project_fd)
    except FileExistsError:
        _fail(f"worktree: {PARTIAL} exists already")
    try:
        partial_fd = os.open(PARTIAL, _DIR_FLAGS, dir_fd=project_fd)
    except OSError as error:
        _fail(f"worktree: {PARTIAL} was replaced ({errno.errorcode.get(error.errno, error.errno)})")
    identity = None
    try:
        try:
            identity = _created(project_fd, partial_fd)
            tree.apply(inner, spool, {"project": partial_fd}, last=NO_MARKER)
            os.fchmod(partial_fd, root.mode)
            os.utime(partial_fd, ns=(root.mtime_ns, root.mtime_ns))
            if not _leads_to(project_fd, PARTIAL, identity):
                _fail(f"worktree: {PARTIAL} was replaced before publication")
            try:
                _renameat2(project_fd, PARTIAL, project_fd, VENV)
            except OSError as error:
                _fail(f"worktree: {VENV} cannot be published ({errno.errorcode.get(error.errno, error.errno)})")
        except BaseException:
            _discard_partial(project_fd, partial_fd, identity)
            raise
        if not _leads_to(project_fd, VENV, identity):
            # The name now holds another directory: it is not ours to remove, and ours is not at a known name.
            _fail(f"worktree: the published {VENV} is not the directory this run wrote")
    finally:
        os.close(partial_fd)


# --- state of one run ---

class _Run:
    def __init__(self):
        self.call: Call | None = None
        self.fds: list[int] = []
        self.project_fd: int | None = None
        self.home_fd: int | None = None
        self.sock: socket.socket | None = None
        self.files: list[Any] = []
        self.finished = False       # the exchange ended with C
        self.marker_at_risk = False

    def keep(self, fd: int) -> int:
        self.fds.append(fd)
        return fd

    def drop_marker(self) -> bool:
        """Remove `home/exit-code` of a tree call, whatever it is. Never raises; True when it is confirmed absent."""
        if self.home_fd is None or self.call is None or self.call.shape != "tree":
            return True
        try:
            tree._remove_if_present(self.home_fd, "exit-code")
            os.stat("exit-code", dir_fd=self.home_fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        except (OSError, tree.TreeError):
            pass
        return False

    def abort(self) -> None:
        sock = self.sock
        if sock is None:
            return
        if not self.finished:
            try:
                sock.send(_ABORT_FRAME, socket.MSG_DONTWAIT)
            except OSError:
                pass
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self) -> None:
        for handle in self.files:
            try:
                handle.close()
            except OSError:
                pass
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass


def _install_signals(run: _Run) -> dict[int, Any]:
    def handler(number, frame):
        try:
            run.abort()
            if run.marker_at_risk:
                run.drop_marker()
        except BaseException:
            pass
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)

    previous: dict[int, Any] = {}
    for number in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[number] = signal.signal(number, handler)
        except ValueError:  # not the main thread
            break
    return previous


# --- output ---

_open_line = [False]   # the relayed stderr ended inside a line


def _write(stream: BinaryIO, data: bytes) -> None:
    if stream is sys.stderr.buffer:
        _open_line[0] = not data.endswith(b"\n")
    try:
        stream.write(data)
        stream.flush()
    except (OSError, ValueError):
        _fail("cannot relay the command's output")


def say(reason: str) -> None:
    line = (b"\n" if _open_line[0] else b"") + PREFIX.encode() + wire.one_line(reason).encode("ascii") + b"\n"
    _open_line[0] = False
    try:
        sys.stderr.buffer.write(line)
        sys.stderr.buffer.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _relayed(payload: bytes) -> str:
    return wire.one_line(payload)


# --- free space ---

def _free(fd: int) -> int:
    info = os.fstatvfs(fd)
    return info.f_bavail * info.f_frsize


def spool_free(path: str) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return _free(fd)
    finally:
        os.close(fd)


def target_free(fd: int) -> int:
    return _free(fd)


def _check_target_space(run: _Run, plan: tree.Plan, roots: Mapping[str, int]) -> None:
    need: dict[int, int] = {}
    free: dict[int, int] = {}
    for entry, offset in plan.puts:
        if entry.root in roots and entry.type == "file" and offset >= 0:
            device = os.fstat(roots[entry.root]).st_dev
            need[device] = need.get(device, 0) + entry.size
            free.setdefault(device, target_free(roots[entry.root]))
    if any(need[device] > free[device] for device in need):
        _fail("not enough free space to apply the result")


# --- the exchange ---

class _ExportStream:
    """The export data frames as a byte stream; `F` is a runner failure, the end frame the end of the stream."""

    def __init__(self, source: BinaryIO, first: tuple[bytes, bytes]):
        self._source = source
        self._buffer = bytearray()
        self._done = False
        self._take(first)

    def _take(self, frame: tuple[bytes, bytes]) -> None:
        kind, payload = frame
        if kind == wire.EXPORT_DATA:
            if not payload:
                raise wire.ProtocolError("empty data frame")
            self._buffer += payload
        elif kind == wire.EXPORT_END:
            self._done = True
        elif kind == wire.FAILURE:
            _fail(_relayed(payload))
        else:
            raise wire.ProtocolError("unexpected frame type in the export")

    def read(self, size: int = -1) -> bytes:
        while not self._done and (size < 0 or len(self._buffer) < size):
            frame = wire.recv(self._source)
            if frame is None:
                raise wire.ProtocolError("stream ended before the end frame")
            self._take(frame)
        if size < 0 or size > len(self._buffer):
            size = len(self._buffer)
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data


def _next(source: BinaryIO, what: str) -> tuple[bytes, bytes]:
    frame = wire.recv(source)
    if frame is None:
        _fail(f"the launcher closed the connection {what}")
    if frame[0] == wire.FAILURE:
        _fail(_relayed(frame[1]))
    return frame


def _result(payload: bytes) -> tuple[int, bool]:
    try:
        data = json.loads(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        data = None
    if (not isinstance(data, dict) or set(data) != {"code", "oom"} or type(data["code"]) is not int
            or type(data["oom"]) is not bool or not 0 <= data["code"] <= 255):
        raise wire.ProtocolError("malformed result")
    return data["code"], data["oom"]


def _send_import(run: _Run, writer: BinaryIO, spool: BinaryIO) -> None:
    spool.seek(0)
    shutil.copyfileobj(spool, wire.FrameWriter(writer, wire.IMPORT_DATA), tree.CHUNK)
    wire.send(writer, wire.IMPORT_END)


def _public_status(code: int) -> int:
    if code == RUNNER_FAILED:
        say(RESERVED_LINE)
        return 1
    return code


def _accept_for(call: Call, config: ClientConfig):
    if call.shape == "worktree":
        return worktree_accept(config)
    if call.kind in ("retire", "final"):
        return lambda entry: entry.type != "symlink"
    return None


def _execute(run: _Run, argv: Sequence[str], env: Mapping[str, str], config: ClientConfig) -> int:
    call = run.call = parse_call(argv, env, config)
    caps = tree.Caps(bytes=call.limits["scratch_bytes"])
    project_fd = run.project_fd = run.keep(_open_below(call.base, call.project_parts, "project"))
    home_fd = run.home_fd = run.keep(_open_below(config.scratch_root, call.home_parts, "home"))
    roots = {"project": project_fd, "home": home_fd}
    extra: list[tuple[tree.Entry, bytes]] = []
    only = None
    if call.shape == "worktree":
        extra, only = worktree_extra(project_fd), {"project": []}
    if spool_free(config.scratch_root) < call.limits["scratch_bytes"]:
        _fail("not enough free space for the spool file")
    # The input is packed before any connection: a tree that cannot travel starts no container.
    outgoing = tempfile.TemporaryFile(dir=config.scratch_root)
    run.files.append(outgoing)
    sent = tree.pack(outgoing, roots, caps, only=only, extra=extra)
    if call.kind in ("retire", "final") and any(entry.type == "symlink" for entry in sent.values()):
        _fail("a link in a retirement or final-check tree")
    outgoing.flush()

    run.sock = sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(config.socket)
    except OSError as error:
        _fail(f"cannot reach the launcher ({errno.errorcode.get(error.errno, error.errno)})")
    reader, writer = sock.makefile("rb"), sock.makefile("wb", buffering=0)
    run.files += [reader, writer]
    wire.send(writer, wire.HEADER, json.dumps(call.header(), ensure_ascii=True, separators=(",", ":")).encode("ascii"))
    ready = _next(reader, "before it was ready")
    if ready[0] != wire.READY:
        raise wire.ProtocolError("expected the ready frame")
    _send_import(run, writer, outgoing)
    outgoing.close()

    while True:
        kind, payload = _next(reader, "before the result")
        if kind == wire.STDOUT:
            _write(sys.stdout.buffer, payload)
        elif kind == wire.STDERR:
            _write(sys.stderr.buffer, payload)
        elif kind == wire.RESULT:
            code, oom = _result(payload)
            break
        else:
            raise wire.ProtocolError("unexpected frame before the result")
    if oom:
        say(MEMORY_LINE)

    first = _next(reader, "before the export")
    incoming = tempfile.TemporaryFile(dir=config.scratch_root)
    run.files.append(incoming)
    records, plan, reason, broken = None, None, "", False
    if first[0] == wire.EXPORT_REFUSED:
        reason = _relayed(first[1])
    elif first[0] in (wire.EXPORT_DATA, wire.EXPORT_END):
        try:
            records = tree.spool(_ExportStream(reader, first), incoming, caps)
        except tree.TreeError as error:
            reason, broken = f"export invalid: {error}", True
    else:
        raise wire.ProtocolError("unexpected frame after the result")
    while True:  # the rest of an export that was refused half way is read, not used, up to the cleanup
        kind, _ = _next(reader, "before it confirmed the cleanup")
        if kind == wire.CLEANED:
            break
        if not (broken and kind in (wire.EXPORT_DATA, wire.EXPORT_END)):
            raise wire.ProtocolError("expected the cleaned frame")
    run.finished = True

    if records is not None:
        try:
            plan = tree.validate(records, incoming, sent, caps, accept=_accept_for(call, config))
        except tree.TreeError as error:
            reason = f"export refused: {error}"
    if plan is None:
        gone = run.drop_marker()  # an old marker must not answer for this run
        if code == 0 or not gone:
            _fail(reason if gone else "an old exit marker cannot be removed")
        say(reason)
        return _public_status(code)

    run.marker_at_risk = call.shape == "tree"
    if call.shape == "tree":
        used = {"project": project_fd, "home": home_fd}
        _check_target_space(run, plan, used)
        tree.apply(plan, incoming, used)
    else:
        _check_target_space(run, venv_plan(plan)[0], {"project": project_fd})
        publish_venv(project_fd, plan, incoming)
    return _public_status(code)


def main(argv: Sequence[str], env: Mapping[str, str], config: ClientConfig) -> int:
    """Run one call; `argv` is the command line without the program name. Returns the exit status."""
    run = _Run()
    previous = _install_signals(run)
    try:
        try:
            return _execute(run, argv, env, config)
        except RunnerFailure as error:
            reason = str(error)
        except wire.ProtocolError as error:
            reason = f"launcher protocol error: {error}"
        except tree.TreeError as error:
            reason = f"tree error: {error}"
        except OSError as error:
            reason = f"{type(error).__name__}: {error.strerror or error}"
        except Exception as error:  # every failure inside the client is a runner failure, never Python's own 1
            reason = f"unexpected failure: {type(error).__name__}"
        run.drop_marker()
        run.abort()
        say(reason)
        return RUNNER_FAILED
    finally:
        run.close()
        for number, handler in previous.items():
            signal.signal(number, handler)
