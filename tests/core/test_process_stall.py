import os
import time
from threading import Event

from tld.workers import process
from tld.workers.process import Limits, State


def _run(tmp_path, script, **kw):
    return process.run(("/bin/sh", "-c", script), tmp_path, dict(os.environ), Limits(seconds=30), Event(),
                       lambda: None, **kw)


def _gone(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except FileNotFoundError:
        return True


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


def test_process_steady_output_is_not_a_stall(tmp_path):
    out = _run(tmp_path, "for i in 1 2 3 4 5 6 7 8 9 10; do echo $i; sleep 0.3; done", stall=2)
    assert out.state == State.COMPLETED
    assert out.code == 0


def test_process_without_stall_is_unchanged(tmp_path):
    out = _run(tmp_path, "sleep 1")
    assert out.state == State.COMPLETED
    assert out.code == 0
