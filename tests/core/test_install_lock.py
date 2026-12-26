import json
import os
import select
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ROOT
from tld.install import assets, lock

CHILD = """
import sys
from tld.install import lock
with lock.held(sys.argv[1]):
    print("ready", flush=True)
    sys.stdin.readline()
"""
STALE = """
import sys, time
from tld.install import lock
cm = lock.held(sys.argv[1])
cm.__enter__()
print("ready", flush=True)
time.sleep(60)
"""


def _spawn(code, target):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    p = subprocess.Popen(
        [sys.executable, "-c", code, str(target)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env,
    )
    ready, _, _ = select.select([p.stdout], [], [], 20)
    assert ready, "child did not start"
    assert p.stdout.readline().strip() == "ready"
    return p


def _lock_file(target):
    return Path(target) / assets.LOCK


def _put(target, **fields):
    info = {"pid": os.getpid(), "host": socket.gethostname(), "since": "2026-01-01T00:00:00Z", **fields}
    _lock_file(target).write_text(json.dumps(info))
    return info


def test_install_lock_exclusive_and_released(tmp_path):
    with lock.held(tmp_path):
        assert _lock_file(tmp_path).exists()
        with pytest.raises(lock.Locked, match=f"locked by pid {os.getpid()} on {socket.gethostname()} since "):
            with lock.held(tmp_path):
                pytest.fail("second holder entered")
        assert _lock_file(tmp_path).exists()
    assert not _lock_file(tmp_path).exists()
    with pytest.raises(RuntimeError):
        with lock.held(tmp_path):
            raise RuntimeError("boom")
    assert not _lock_file(tmp_path).exists()


def test_install_lock_live_holder_refused(tmp_path):
    p = _spawn(CHILD, tmp_path)
    try:
        for flag in (False, True):
            with pytest.raises(lock.Locked) as e:
                with lock.held(tmp_path, break_lock=flag):
                    pass
            assert f"locked by pid {p.pid} on {socket.gethostname()} since " in str(e.value)
        assert _lock_file(tmp_path).exists()
    finally:
        p.stdin.write("\n")
        p.stdin.flush()
        p.wait(timeout=20)
        p.stdin.close()
        p.stdout.close()
    assert not _lock_file(tmp_path).exists()


def test_install_lock_stale_needs_break(tmp_path):
    p = _spawn(STALE, tmp_path)
    p.send_signal(signal.SIGKILL)
    p.wait()
    p.stdin.close()
    p.stdout.close()
    info = json.loads(_lock_file(tmp_path).read_text())
    assert info["pid"] == p.pid
    stale = (
        f"stale lock from pid {p.pid} on {socket.gethostname()} since {info['since']} (not running): "
        "confirm no install is running, then rerun with --break-lock"
    )
    with pytest.raises(lock.Locked) as e:
        with lock.held(tmp_path):
            pass
    assert str(e.value) == stale
    with lock.held(tmp_path, break_lock=True):
        assert json.loads(_lock_file(tmp_path).read_text())["pid"] == os.getpid()
    assert not _lock_file(tmp_path).exists()


@pytest.mark.slow
def test_install_lock_foreign_host_and_unreadable_refuse_even_with_break(tmp_path):
    _put(tmp_path, host="some-other-host", pid=2**22 + 12345)
    with pytest.raises(lock.Locked, match=r"locked by pid \d+ on some-other-host since 2026-01-01T00:00:00Z"):
        with lock.held(tmp_path, break_lock=True):
            pass
    assert _lock_file(tmp_path).exists()
    _lock_file(tmp_path).write_text("{not json")
    for flag in (False, True):
        with pytest.raises(lock.Locked, match="unreadable lock file: remove it by hand once no install is running"):
            with lock.held(tmp_path, break_lock=flag):
                pass
    assert _lock_file(tmp_path).read_text() == "{not json"


def test_install_lock_empty_file_window(tmp_path, monkeypatch):
    full = json.dumps({"pid": os.getpid(), "host": socket.gethostname(), "since": "2026-01-01T00:00:00Z"})
    _lock_file(tmp_path).write_text("")
    calls = []

    def sleep(seconds):
        calls.append(seconds)
        if len(calls) == 1:
            _lock_file(tmp_path).write_text(full)

    monkeypatch.setattr(lock.time, "sleep", sleep)
    with pytest.raises(lock.Locked, match=f"locked by pid {os.getpid()} on "):
        with lock.held(tmp_path):
            pass
    assert calls == [0.1]

    calls.clear()
    _lock_file(tmp_path).write_text("")
    monkeypatch.setattr(lock.time, "sleep", lambda s: calls.append(s))
    with pytest.raises(lock.Locked, match="unreadable lock file"):
        with lock.held(tmp_path):
            pass
    assert calls == [0.1] * 5
    assert lock.read(tmp_path) == {"unreadable": True}


def test_install_lock_permission_error_is_locked(tmp_path, monkeypatch):
    _put(tmp_path)

    def denied(*a, **k):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(lock.os, "read", denied)
    for flag in (False, True):
        with pytest.raises(lock.Locked) as e:
            with lock.held(tmp_path, break_lock=flag):
                pass
        assert str(e.value) == "locked (the lock file is not readable): the holder is probably another user's install"
    assert lock.read(tmp_path) == {"unreadable": True}


def test_install_lock_mode_ignores_umask(tmp_path):
    old = os.umask(0o077)
    try:
        with lock.held(tmp_path):
            assert _lock_file(tmp_path).stat().st_mode & 0o777 == 0o644
    finally:
        os.umask(old)


def test_install_lock_release_keeps_foreign_lock(tmp_path):
    with lock.held(tmp_path):
        other = _put(tmp_path, pid=os.getpid() + 1, host="elsewhere")
    assert json.loads(_lock_file(tmp_path).read_text()) == other


def test_install_lock_read(tmp_path):
    assert lock.read(tmp_path) is None
    info = _put(tmp_path)
    assert lock.read(tmp_path) == info
    _lock_file(tmp_path).write_text(json.dumps({"pid": "x"}))
    assert lock.read(tmp_path) == {"unreadable": True}


@pytest.mark.slow
@pytest.mark.parametrize("pid", [2**31, 2**63, 10**30])
def test_install_lock_pid_beyond_c_int_is_unreadable_not_a_traceback(tmp_path, pid):
    _put(tmp_path, pid=pid)
    assert lock.read(tmp_path) == {"unreadable": True}
    for flag in (False, True):
        with pytest.raises(lock.Locked, match="unreadable lock file"):
            with lock.held(tmp_path, break_lock=flag):
                pass
    assert _lock_file(tmp_path).exists()


def test_install_lock_break_never_deletes_a_lock_another_run_just_took(tmp_path, monkeypatch):
    _put(tmp_path, pid=2**22 + 777)  # stale: no such process
    mine = {"pid": os.getpid(), "host": socket.gethostname(), "since": "2026-02-02T00:00:00Z"}
    real_alive = lock._alive

    def other_run_breaks_first(pid):
        result = real_alive(pid)
        if pid == 2**22 + 777:  # between our read and our break, another run replaced the lock
            _lock_file(tmp_path).write_text(json.dumps(mine))
        return result

    monkeypatch.setattr(lock, "_alive", other_run_breaks_first)
    with pytest.raises(lock.Locked, match=f"locked by pid {os.getpid()} on .* since 2026-02-02T00:00:00Z"):
        with lock.held(tmp_path, break_lock=True):
            pytest.fail("took a lock that another run holds")
    assert json.loads(_lock_file(tmp_path).read_text()) == mine
    assert sorted(p.name for p in tmp_path.iterdir()) == [assets.LOCK]


def test_install_lock_break_when_already_gone_creates_a_new_lock(tmp_path, monkeypatch):
    _put(tmp_path, pid=2**22 + 778)
    real_alive = lock._alive

    def gone(pid):
        result = real_alive(pid)
        _lock_file(tmp_path).unlink()
        return result

    monkeypatch.setattr(lock, "_alive", gone)
    with lock.held(tmp_path, break_lock=True):
        assert json.loads(_lock_file(tmp_path).read_text())["pid"] == os.getpid()
    assert list(tmp_path.iterdir()) == []


RACER = """
import os, sys, time
from tld.install import lock

target, go, marker = sys.argv[1:4]
real_alive = lock._alive


def slow_alive(pid):  # every racer has read the stale lock before any of them breaks it
    result = real_alive(pid)
    time.sleep(0.2)
    return result


lock._alive = slow_alive
while not os.path.exists(go):
    time.sleep(0.0005)
try:
    with lock.held(target, break_lock=True):
        try:
            fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            print("OVERLAP", flush=True)
            raise SystemExit(0)
        time.sleep(0.4)
        os.close(fd)
        os.unlink(marker)
        print("held", flush=True)
except lock.Locked:
    print("locked", flush=True)
"""


@pytest.mark.parametrize("round_", range(5))
def test_install_lock_concurrent_break_lock_never_gives_two_holders(tmp_path, round_):
    target = tmp_path / "t"
    target.mkdir()
    _put(target, pid=2**22 + 4242)  # a stale lock of a process that does not exist
    go, marker = tmp_path / "go", tmp_path / "in-critical-section"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", RACER, str(target), str(go), str(marker)],
            stdout=subprocess.PIPE, text=True, env=env,
        )
        for _ in range(4)
    ]
    go.write_text("go")
    results = []
    for p in procs:
        out, _ = p.communicate(timeout=60)
        assert p.returncode == 0
        results.append(out.strip())
    assert "OVERLAP" not in results, results
    assert set(results) <= {"held", "locked"} and "held" in results, results
    assert not marker.exists() and not _lock_file(target).exists()
    assert [p.name for p in target.iterdir()] == []
