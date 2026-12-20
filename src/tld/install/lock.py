"""The exclusive writer lock of the install target: one file, no daemon."""

import fcntl
import json
import os
import socket
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from tld.install import assets

_RETRIES = 5
_UNREADABLE = "unreadable lock file: remove it by hand once no install is running"
_DENIED = "locked (the lock file is not readable): the holder is probably another user's install"


class Locked(Exception):
    """The lock is held, stale or unreadable."""


def _parse(text: str) -> dict | None:
    try:
        obj = json.loads(text)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    pid, host, since = obj.get("pid"), obj.get("host"), obj.get("since")
    if type(pid) is not int or not 0 < pid <= 2**31 - 1 or not isinstance(host, str) or not isinstance(since, str):
        return None
    return obj


def _read_once(path: Path):
    """Return ("absent"|"denied"|"bad"|"ok", content)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            data = os.read(fd, 4096)
        finally:
            os.close(fd)
        text = data.decode("utf-8")
    except FileNotFoundError:
        return "absent", None
    except PermissionError:
        return "denied", None
    except (OSError, UnicodeDecodeError):
        return "bad", None
    info = _parse(text)
    return ("ok", info) if info else ("bad", None)


def _read(path: Path):
    for attempt in range(_RETRIES + 1):
        kind, info = _read_once(path)
        if kind != "bad":
            return kind, info
        if attempt < _RETRIES:
            time.sleep(0.1)
    return "bad", None


def read(target) -> dict | None:
    kind, info = _read(Path(target) / assets.LOCK)
    if kind == "absent":
        return None
    return info if kind == "ok" else {"unreadable": True}


def _create(path: Path) -> dict:
    info = {
        "pid": os.getpid(),
        "host": socket.gethostname(),
        "since": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    fd = os.open(path, assets.CREATE_FLAGS, 0o644)
    try:
        os.fchmod(fd, 0o644)
        os.write(fd, json.dumps(info).encode())
    except BaseException:
        os.close(fd)
        _unlink(path)
        raise
    os.close(fd)
    return info


def _unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _break(path: Path, stale: dict) -> None:
    """Remove the stale lock, once, even when several runs break it at the same time.

    The breakers take an advisory flock on the target folder (the kernel drops it when the process dies, so it
    never goes stale), re-read the lock and delete it only when it still is the stale one they saw. A breaker
    that finds another lock there (a run that broke it first and took it) reports that holder and deletes nothing.
    """
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        kind, now = _read(path)
        if kind == "absent":
            return
        if kind == "ok" and now == stale:
            _unlink(path)
            return
        raise Locked(_holder(now) if kind == "ok" else _DENIED if kind == "denied" else _UNREADABLE)
    finally:
        os.close(fd)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _holder(info: dict) -> str:
    return f"locked by pid {info['pid']} on {info['host']} since {info['since']}"


def _acquire(path: Path, break_lock: bool) -> dict:
    try:
        return _create(path)
    except FileExistsError:
        pass
    kind, info = _read(path)
    if kind == "absent":
        try:
            return _create(path)
        except FileExistsError:
            raise Locked("locked: another install is starting") from None
    if kind == "denied":
        raise Locked(_DENIED)
    if kind == "bad":
        raise Locked(_UNREADABLE)
    if info["host"] != socket.gethostname() or _alive(info["pid"]):
        raise Locked(_holder(info))
    if not break_lock:
        raise Locked(
            f"stale lock from pid {info['pid']} on {info['host']} since {info['since']} (not running): "
            "confirm no install is running, then rerun with --break-lock"
        )
    _break(path, info)
    try:
        return _create(path)
    except FileExistsError:
        kind, now = _read(path)
        raise Locked(_holder(now) if kind == "ok" else _UNREADABLE) from None


@contextmanager
def held(target, *, break_lock: bool = False):
    path = Path(target) / assets.LOCK
    mine = _acquire(path, break_lock)
    try:
        yield
    finally:
        kind, info = _read_once(path)
        if kind == "ok" and info == mine:
            _unlink(path)
