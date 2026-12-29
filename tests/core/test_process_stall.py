import os
import time
from threading import Event

import pytest

from tld.workers import process
from tld.workers.process import Limits, State


def _run(tmp_path, script, **kw):
    return process.run(("/bin/sh", "-c", script), tmp_path, dict(os.environ), Limits(seconds=30), Event(),
                       lambda: None, **kw)


def _gone(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):  # reaped before the open, or between the open and the read
        return True


@pytest.mark.slow
def test_process_stall_kills_group(tmp_path):
    t0 = time.monotonic()
    out = _run(tmp_path, "sleep 60 & echo $! > pid; wait", stall=1)
    assert time.monotonic() - t0 < 10
    assert out.state == State.TIMED_OUT
    assert out.reason == "no output for the stall limit"
    pid = int((tmp_path / "pid").read_text())
    end = time.monotonic() + 5
    while not _gone(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert _gone(pid)


@pytest.mark.slow
def test_process_steady_output_is_not_a_stall(tmp_path):
    out = _run(tmp_path, "for i in 1 2 3 4 5 6 7 8 9 10; do echo $i; sleep 0.3; done", stall=2)
    assert out.state == State.COMPLETED
    assert out.code == 0


@pytest.mark.slow
def test_process_without_stall_is_unchanged(tmp_path):
    out = _run(tmp_path, "sleep 1")
    assert out.state == State.COMPLETED
    assert out.code == 0


# -- watch: every stdout chunk, an idle call, a last call, a stop ---------------------------------------------


class Watcher:
    def __init__(self, stop_on=None, raises=False):
        self.calls, self.stop_on, self.raises = [], stop_on, raises

    def __call__(self, chunk):
        self.calls.append(chunk)
        if self.raises:
            raise RuntimeError("observer bug")
        return "stop_now" if self.stop_on is not None and self.stop_on in chunk else ""


def test_process_watch_sees_every_stdout_chunk_and_a_last_empty_call(tmp_path):
    watch = Watcher()
    out = _run(tmp_path, "printf 'one\\n'; printf 'two' >&2; printf 'three'", watch=watch)
    assert out.state == State.COMPLETED and out.stdout == b"one\nthree"
    assert b"".join(watch.calls) == b"one\nthree"  # stderr is not watched
    assert watch.calls[-1] == b""  # after the end of output: an unterminated last line is judged only now


def test_process_watch_gets_the_last_chunk_when_the_process_exits_at_once(tmp_path):
    watch = Watcher(stop_on=b"FORBIDDEN")
    out = _run(tmp_path, "printf 'a\\nFORBIDDEN\\nb'; exit 0", watch=watch)
    assert out.state == State.FAILED and out.reason == "stop_now"
    assert any(b"FORBIDDEN" in chunk for chunk in watch.calls)


def test_process_watch_stop_kills_the_group(tmp_path):
    watch = Watcher(stop_on=b"go")
    t0 = time.monotonic()
    out = _run(tmp_path, "sleep 60 & echo $! > pid; echo go; wait", watch=watch)
    assert time.monotonic() - t0 < 10
    assert out.state == State.FAILED and out.reason == "stop_now"
    pid = int((tmp_path / "pid").read_text())
    end = time.monotonic() + 5
    while not _gone(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert _gone(pid)


@pytest.mark.slow
def test_process_watch_is_called_with_an_empty_chunk_while_idle(tmp_path):
    watch = Watcher()
    out = _run(tmp_path, "sleep 2.5", watch=watch)
    assert out.state == State.COMPLETED
    assert watch.calls.count(b"") >= 2 and all(chunk == b"" for chunk in watch.calls)


@pytest.mark.slow
def test_process_watch_empty_call_can_stop_an_idle_process(tmp_path):
    calls = []

    def watch(chunk):
        calls.append(chunk)
        return "idle_stop" if len(calls) == 2 else ""

    t0 = time.monotonic()
    out = _run(tmp_path, "sleep 30", watch=watch)
    assert time.monotonic() - t0 < 10
    assert out.state == State.FAILED and out.reason == "idle_stop"


@pytest.mark.slow
def test_process_watch_that_raises_costs_nothing(tmp_path):
    watch = Watcher(raises=True)
    out = _run(tmp_path, "echo hello; sleep 1.2", watch=watch)
    assert out.state == State.COMPLETED and out.code == 0 and out.stdout == b"hello\n"
    assert len(watch.calls) >= 2  # it keeps being called


def test_process_watch_last_call_may_stop_a_completed_process(tmp_path):
    calls = []

    def watch(chunk):
        calls.append(chunk)
        return "late" if chunk == b"" and len(calls) > 1 and b"tail" in b"".join(calls) else ""

    out = _run(tmp_path, "printf tail", watch=watch)
    assert out.state == State.FAILED and out.reason == "late"
