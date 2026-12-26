"""The host launcher of the verify runner (plan 153, section 3.6): peer authentication, deadlines, caller loss and
cleanup, against a fake engine whose jobs run real subprocesses over pipes. No Docker daemon is needed."""
from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

import pytest
import verify_runner_support as support
from tld_verify_runner import config as config_module
from tld_verify_runner import launcher as launcher_module
from tld_verify_runner import wire
from tld_verify_runner.engine import CleanupFailed, Engine, EngineError
from tld_verify_runner.launcher import Launcher, Timeouts, authenticate
from tld_verify_runner.request import Refused

CID = "c" * 64
OTHER_CID = "d" * 64
BIN = support.RUNNER / "bin" / "tld-verify-launcher"

# A stand-in holder: it speaks the frames of plan 3.2 over its stdin and stdout, as the real holder does.
HOLDER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from tld_verify_runner import wire
mode, marker = sys.argv[2], sys.argv[3]
inp, out = sys.stdin.buffer.raw, sys.stdout.buffer.raw
data = bytearray()
while True:
    frame = wire.recv(inp)
    if frame is None:
        sys.exit(3)
    if frame[0] == wire.IMPORT_DATA:
        data += frame[1]
        continue
    if frame[0] == wire.IMPORT_END:
        break
    sys.exit(4)
if mode == "stall-ready":
    time.sleep(60)
if mode == "fail-import":
    wire.send(out, wire.FAILURE, b"import refused\nsecond line")
    time.sleep(60)
wire.send(out, wire.READY)
frame = wire.recv(inp)
if frame is None or frame[0] != wire.EXPORT_NOW:
    sys.exit(5)
open(marker, "w").close()
if mode == "ok":
    wire.send(out, wire.EXPORT_DATA, b"export:" + bytes(data))
    wire.send(out, wire.EXPORT_END)
    sys.exit(0)
if mode == "refuse":
    wire.send(out, wire.EXPORT_REFUSED, b"export: a FIFO \x1b[31m" + b"x" * 300 + b"\nsecond line")
    sys.exit(0)
if mode == "send-R":
    wire.send(out, wire.RESULT, b'{"code": 0, "oom": false}')
elif mode == "send-C":
    wire.send(out, wire.CLEANED)
elif mode == "unknown":
    out.write(b"Z\x00\x00\x00\x00")
elif mode == "big-export":
    for _ in range(64):
        wire.send(out, wire.EXPORT_DATA, b"p" * wire.MAX_PAYLOAD)
    wire.send(out, wire.EXPORT_END)
time.sleep(60)
'''


class StopServing(BaseException):
    """Ends `serve_forever` in a test; a BaseException, so the launcher does not treat it as a failed connection."""


class Events(list):
    """The order of engine calls and sent frames, shared by the fakes."""


class RecordingStdin:
    """The holder's stdin; records each `G` frame the launcher writes."""

    def __init__(self, raw, events):
        self._raw = raw
        self._events = events

    def write(self, data):
        if bytes(data[:1]) == wire.EXPORT_NOW and len(data) == 5:
            self._events.append("G")
        return self._raw.write(data)

    def close(self):
        self._raw.close()


class HolderView:
    def __init__(self, proc, events):
        self.proc = proc
        self.stdin = RecordingStdin(proc.stdin, events)
        self.stdout = proc.stdout


def end(proc):
    """Kill a fake process and anything it started (the command runs in its own session)."""
    try:
        os.killpg(proc.pid, 9)
    except (ProcessLookupError, PermissionError):
        proc.kill()


class FakeJob:
    def __init__(self, engine, request, job_id):
        self.engine = engine
        self.request = request
        self.id = job_id
        self.deadline_passed = threading.Event()
        self.output_exceeded = threading.Event()
        self.holder = None
        self.command = None
        self.kills = 0
        self.marker = engine.tmp / f"export-asked-{job_id}"

    def start_holder(self):
        proc = subprocess.Popen([sys.executable, "-I", "-c", HOLDER, str(support.RUNNER), self.engine.holder_mode,
                                 str(self.marker)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                                start_new_session=True)
        self.holder = HolderView(proc, self.engine.events)

    def start_command(self):
        self.engine.record("start_command")
        if self.engine.fail_start_command:
            raise EngineError("the command could not be started")
        self.command = subprocess.Popen(["/bin/sh", "-c", self.engine.script], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                        start_new_session=True)
        return self.command

    def command_result(self):
        self.engine.record("command_result")
        if self.deadline_passed.is_set() or self.output_exceeded.is_set():
            raise EngineError("flagged")
        if self.command is None or self.command.returncode is None or self.command.returncode < 0:
            raise EngineError("did not run to its end")
        return self.command.returncode, False

    def remove_command(self):
        self.engine.record("remove_command")
        if self.engine.fail_remove:
            raise EngineError("still present")

    def kill_command(self):
        self.engine.record("kill_command")
        if self.command is not None:
            end(self.command)

    def _processes(self):
        return [item for item in (self.holder.proc if self.holder else None, self.command) if item is not None]

    def kill(self):
        self.kills += 1
        self.engine.record("kill")
        if self.engine.first_kill_noop and self.kills == 1:
            return
        for proc in self._processes():
            end(proc)

    def close(self):
        self.engine.record("close")
        for proc in self._processes():
            end(proc)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            proc.wait()
        if self.engine.close_hook is not None:
            self.engine.close_hook()
        self.engine.close_gate.wait(10)
        if self.engine.close_fails:
            self.engine.close_fails = False
            self.engine.reconcile_failures = self.engine.leftover_failures
            raise CleanupFailed("cleanup could not be confirmed")
        self.engine.record("closed")


class FakeEngine:
    def __init__(self, tmp, events):
        self.tmp = tmp
        self.events = events
        self.holder_mode = "ok"
        self.script = "printf out; printf err >&2; exit 3"
        self.reconcile_failures = 0
        self.leftover_failures = 0
        self.close_fails = False
        self.close_gate = threading.Event()
        self.close_gate.set()
        self.first_kill_noop = False
        self.fail_remove = False
        self.fail_start_command = False
        self.final_check = True
        self.hook = None
        self.close_hook = None
        self.jobs = []
        self.problems = []
        self.core = None

    def record(self, what):
        self.events.append(what)

    def preflight(self):
        self.record("preflight")
        return list(self.problems)

    def core_problem(self):
        self.record("core_problem")
        if isinstance(self.core, BaseException):
            raise self.core
        return self.core

    def reconcile(self):
        self.record("reconcile")
        if self.reconcile_failures > 0:
            self.reconcile_failures -= 1
            raise CleanupFailed("objects of an earlier job are still present")

    def _check(self, job, cancelled):
        if cancelled.is_set():
            self.record("cancel-seen")
            job.close()
            raise EngineError("the job was cancelled")

    def _hook(self, point, cancelled):
        if self.hook is not None:
            self.hook(point, cancelled)

    def start_job(self, request, job_id, cancelled):
        """The order of Engine.start_job: a cancel check before every call, a hook while each call runs."""
        self.record("start_job")
        job = FakeJob(self, request, job_id)
        self.jobs.append(job)
        self._check(job, cancelled)
        self._hook("volume", cancelled)
        self.record("volume")
        self._check(job, cancelled)
        self._hook("create", cancelled)
        self.record("holder-create")
        self._hook("between", cancelled)
        self._check(job, cancelled)
        self.record("holder-start")
        job.start_holder()
        self._hook("started", cancelled)
        if self.final_check:
            self._check(job, cancelled)
        return job

    def check_unit(self, job):
        self.record("check_unit")


class RecordingConn:
    """The server end of a connection; records the type of every frame the launcher sends."""

    def __init__(self, sock, events):
        self._sock = sock
        self._events = events

    def sendall(self, data):
        self._events.append("send:" + bytes(data[:1]).decode())
        return self._sock.sendall(data)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class FakeListener:
    def __init__(self, events):
        self.events = events
        self.pending = queue.Queue()
        self.servers = []

    def connect(self):
        server, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.servers.append(server)
        self.pending.put(RecordingConn(server, self.events))
        return Client(client)

    def accept(self):
        self.events.append("accept")
        try:
            conn = self.pending.get(timeout=10)
        except queue.Empty:
            raise StopServing() from None
        if conn is None:
            raise StopServing()
        return conn, None


class Client:
    def __init__(self, sock):
        self.sock = sock
        self.sock.settimeout(20)
        self.reader = sock.makefile("rb", buffering=0)

    def write(self, data):
        self.sock.sendall(data)
        return len(data)

    def send(self, type, payload=b""):
        wire.send(self, type, payload)

    def recv(self):
        try:
            return wire.recv(self.reader)
        except (OSError, wire.ProtocolError):
            return None

    def frames(self):
        """Every frame up to and including C or F, or until the stream ends."""
        found = []
        while True:
            frame = self.recv()
            if frame is None:
                return found
            found.append(frame)
            if frame[0] in (wire.CLEANED, wire.FAILURE):
                return found

    def start(self, header):
        self.send(wire.HEADER, json.dumps(header).encode())
        return self.recv()

    def exchange(self, header, data=b"payload"):
        ready = self.start(header)
        if ready is None or ready[0] != wire.READY:
            return [ready] if ready else []
        self.send(wire.IMPORT_DATA, data)
        self.send(wire.IMPORT_END)
        return [ready, *self.frames()]

    def close(self):
        self.reader.close()
        self.sock.close()


def types(frames):
    return [frame[0] for frame in frames]


def header(**limits):
    data = support.verify_request()
    data["limits"].update(limits)
    return data


def make_config(tmp_path, **changes):
    path = tmp_path / "launcher.json"
    support.write_config(path, support.launcher_config(**changes))
    return config_module.load(path, require_root=False)


def accept_all(sock, config, engine):
    return None


class Rig:
    def __init__(self, tmp_path, timeouts=None):
        self.events = Events()
        self.config = make_config(tmp_path)
        self.engine = FakeEngine(tmp_path, self.events)
        self.listener = FakeListener(self.events)
        self.logs = []
        self.launcher = Launcher(self.config, self.engine, accept_all, self.listener,
                                 timeouts=timeouts or Timeouts(header=5, grace=0, interval=0.05, job=10),
                                 log=self.logs.append)

    def serve(self, count=1):
        thread = threading.Thread(target=lambda: [self.launcher.serve_one() for _ in range(count)], daemon=True)
        thread.start()
        return thread

    def run(self, header_data=None, data=b"payload"):
        client = self.listener.connect()
        thread = self.serve()
        frames = client.exchange(header_data or header(), data)
        thread.join(20)
        assert not thread.is_alive()
        client.close()
        return frames

    def outcomes(self):
        return [line.split("outcome=")[1].split()[0] for line in self.logs]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def fast_rig(tmp_path, **timeouts):
    values = {"header": 5, "grace": 0, "interval": 0.05, "job": 10, **timeouts}
    return Rig(tmp_path, Timeouts(**values))


# -- the success path ----------------------------------------------------------------------------------------


def test_success_sends_result_before_export_and_cleans_before_cleaned(rig):
    frames = rig.run()
    assert types(frames)[0] == wire.READY
    assert types(frames)[-4:] == [wire.RESULT, wire.EXPORT_DATA, wire.EXPORT_END, wire.CLEANED]
    output = {frame[0]: frame[1] for frame in frames if frame[0] in (wire.STDOUT, wire.STDERR)}
    assert output == {wire.STDOUT: b"out", wire.STDERR: b"err"}
    assert json.loads(frames[-4][1]) == {"code": 3, "oom": False}
    assert frames[-3][1] == b"export:payload"
    events = rig.events
    assert events.index("reconcile") < events.index("start_job")
    assert events.index("check_unit") < events.index("start_command")
    assert events.index("remove_command") < events.index("send:R") < events.index("G")
    assert events.index("closed") < events.index("send:C")
    assert rig.outcomes() == ["done"]


def test_log_line_names_job_shape_outcome_and_seconds_only(rig):
    rig.run()
    (line,) = rig.logs
    assert line.startswith("launcher: job=")
    assert " shape=tree outcome=done seconds=" in line
    assert "/tmp" not in line and "pytest" not in line and "PATH" not in line


def test_a_refused_unit_check_logs_its_fixed_reason_and_fails_the_job(rig):
    def refuse(job):
        raise EngineError("the slice limits differ from the configured unit")

    rig.engine.check_unit = refuse
    frames = rig.run()
    assert types(frames)[-1] == wire.FAILURE
    assert frames[-1][1] == b"runner: the unit limits could not be confirmed"
    assert "launcher: unit check refused: the slice limits differ from the configured unit" in rig.logs
    assert "start_command" not in rig.events


def test_command_container_is_removed_before_the_export_is_asked(rig):
    rig.run()
    assert rig.events.index("remove_command") < rig.events.index("G")


def test_a_failed_command_removal_never_sends_export_now(rig):
    rig.engine.fail_remove = True
    frames = rig.run()
    assert types(frames)[-1] == wire.FAILURE
    assert wire.RESULT not in types(frames)
    assert "G" not in rig.events
    assert not rig.engine.jobs[0].marker.exists()
    assert "closed" in rig.events


def test_holder_refusal_gives_result_refusal_cleanup_then_cleaned(rig):
    rig.engine.holder_mode = "refuse"
    frames = rig.run()
    assert types(frames)[-3:] == [wire.RESULT, wire.EXPORT_REFUSED, wire.CLEANED]
    reason = frames[-2][1]
    assert len(reason) <= 200 and b"\n" not in reason and b"\x1b" not in reason
    assert reason.startswith(b"export: a FIFO")
    assert all(32 <= byte < 127 for byte in reason)
    assert rig.events.index("closed") < rig.events.index("send:C")


@pytest.mark.parametrize("mode", ["send-R", "send-C", "unknown"])
def test_holder_frame_other_than_export_is_a_runner_failure_and_never_relayed(rig, mode):
    rig.engine.holder_mode = mode
    frames = rig.run()
    assert types(frames).count(wire.RESULT) == 1
    assert wire.CLEANED not in types(frames)
    assert types(frames)[-1] == wire.FAILURE
    assert all(frame[0] in (wire.READY, wire.STDOUT, wire.STDERR, wire.RESULT, wire.FAILURE) for frame in frames)
    assert "closed" in rig.events


def test_holder_failure_during_import_is_relayed_as_one_line(rig):
    rig.engine.holder_mode = "fail-import"
    frames = rig.run()
    assert types(frames)[-1] == wire.FAILURE
    assert frames[-1][1] == b"holder: import refused second line"
    assert "start_command" not in rig.events


def test_output_relay_stops_at_log_bytes_plus_one(rig):
    rig.engine.script = "printf '%01000d' 0; sleep 30"
    started = time.monotonic()
    frames = rig.run(header(log_bytes=100))
    relayed = b"".join(frame[1] for frame in frames if frame[0] in (wire.STDOUT, wire.STDERR))
    assert len(relayed) == 101
    assert types(frames)[-1] == wire.FAILURE and wire.RESULT not in types(frames)
    assert "kill_command" in rig.events
    assert rig.engine.jobs[0].output_exceeded.is_set()
    assert time.monotonic() - started < 15


# -- deadlines -----------------------------------------------------------------------------------------------


def test_deadline_kills_a_running_command_and_closes_the_job(tmp_path):
    rig = fast_rig(tmp_path, job=0.5)
    rig.engine.script = "sleep 30"
    started = time.monotonic()
    frames = rig.run()
    assert wire.RESULT not in types(frames) and wire.CLEANED not in types(frames)
    assert rig.engine.jobs[0].deadline_passed.is_set()
    assert "kill" in rig.events and "closed" in rig.events
    assert time.monotonic() - started < 10
    assert rig.outcomes() == ["deadline"]


@pytest.mark.parametrize("behaviour", ["no-header", "one-byte-at-a-time"])
def test_slow_header_is_dropped_at_the_deadline_and_the_next_client_is_served(tmp_path, behaviour):
    rig = fast_rig(tmp_path, header=0.3)
    slow = rig.listener.connect()
    stop = threading.Event()

    def trickle():
        payload = struct.pack(">cI", wire.HEADER, 1000) + b"x" * 1000
        for byte in payload:
            if stop.wait(0.05):
                return
            try:
                slow.sock.sendall(bytes([byte]))
            except OSError:
                return

    if behaviour == "one-byte-at-a-time":
        threading.Thread(target=trickle, daemon=True).start()
    thread = rig.serve(2)
    assert slow.frames() == []
    stop.set()
    frames = rig.listener.connect().exchange(header())
    thread.join(20)
    assert types(frames)[-1] == wire.CLEANED
    assert rig.events.count("start_job") == 1
    assert rig.outcomes()[0] == "deadline"


@pytest.mark.slow
def test_import_that_stalls_after_ready_is_dropped_and_the_next_client_is_served(tmp_path):
    rig = fast_rig(tmp_path, job=1.5)
    stalled = rig.listener.connect()
    thread = rig.serve(2)
    assert types([stalled.start(header())]) == [wire.READY]
    assert stalled.frames() == []
    frames = rig.listener.connect().exchange(header())
    thread.join(20)
    assert types(frames)[-1] == wire.CLEANED
    assert rig.events.count("closed") == 2
    assert rig.outcomes() == ["deadline", "done"]


@pytest.mark.slow
@pytest.mark.parametrize("where", ["output", "export"])
def test_client_that_stops_reading_is_dropped_at_the_deadline(tmp_path, where):
    rig = fast_rig(tmp_path, job=1.5)
    if where == "output":
        rig.engine.script = "while :; do printf '%065536d' 0; done"
    else:
        rig.engine.script = "exit 0"
        rig.engine.holder_mode = "big-export"
    deaf = rig.listener.connect()
    thread = rig.serve(2)
    assert types([deaf.start(header(log_bytes=60 * support.MIB))]) == [wire.READY]
    deaf.send(wire.IMPORT_DATA, b"payload")
    deaf.send(wire.IMPORT_END)
    started = time.monotonic()
    busy = "start_command" if where == "output" else "G"
    while busy not in rig.events and time.monotonic() - started < 10:
        time.sleep(0.01)
    rig.engine.script, rig.engine.holder_mode = "exit 0", "ok"
    frames = rig.listener.connect().exchange(header())
    thread.join(20)
    assert time.monotonic() - started < 15
    assert types(frames)[-1] == wire.CLEANED
    assert rig.engine.jobs[0].deadline_passed.is_set()
    assert rig.events.count("closed") == 2
    deaf.close()


def fill(sock):
    """Fill the send buffer of `sock`, so that its next send blocks while the peer does not read."""
    sock.setblocking(False)
    try:
        while True:
            sock.send(b"\0" * 4096)
    except BlockingIOError:
        pass
    finally:
        sock.setblocking(True)


@pytest.mark.parametrize("ending", ["cleaned", "failure"])
def test_client_that_stops_reading_cannot_block_the_last_frame(tmp_path, ending):
    rig = fast_rig(tmp_path, header=0.5)
    rig.engine.close_fails = ending == "failure"
    deaf = rig.listener.connect()
    filled = threading.Event()

    def hook():
        fill(rig.listener.servers[0])
        filled.set()

    rig.engine.close_hook = hook
    thread = rig.serve(2)
    assert types([deaf.start(header())]) == [wire.READY]
    deaf.send(wire.IMPORT_DATA, b"payload")
    deaf.send(wire.IMPORT_END)
    started = time.monotonic()
    # the hook runs inside close(), after it recorded "close": wait for the hook itself, or the test could remove it first
    assert filled.wait(10), "the send buffer was never filled"
    rig.engine.close_hook = None
    frames = rig.listener.connect().exchange(header())
    thread.join(20)
    assert not thread.is_alive()
    assert time.monotonic() - started < 10
    assert types(frames)[-1] == wire.CLEANED
    assert rig.outcomes() == ["lost" if ending == "cleaned" else "cleanup-failed", "done"]
    deaf.close()


def test_listener_socket_file_is_not_world_accessible(tmp_path):
    directory = tempfile.mkdtemp(prefix="tvr", dir="/tmp")
    try:
        listener = launcher_module.listener_from(os.path.join(directory, "s"), {})
        assert os.stat(os.path.join(directory, "s")).st_mode & 0o777 <= 0o660
        assert os.stat(os.path.join(directory, "s")).st_mode & 0o007 == 0
        listener.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_holder_that_ignores_the_first_kill_is_killed_again(tmp_path):
    rig = fast_rig(tmp_path, job=0.5)
    rig.engine.holder_mode = "stall-ready"
    rig.engine.first_kill_noop = True
    started = time.monotonic()
    frames = rig.run()
    assert types(frames)[-1:] != [wire.CLEANED]
    assert rig.engine.jobs[0].kills >= 2
    assert rig.events.index("kill") < rig.events.index("close")
    assert "start_command" not in rig.events
    assert time.monotonic() - started < 10


# -- caller loss ---------------------------------------------------------------------------------------------


def _lose(client, how):
    if how == "eof":
        client.sock.shutdown(socket.SHUT_RDWR)
    else:
        client.send(wire.ABORT)


@pytest.mark.parametrize("how", ["eof", "abort"])
@pytest.mark.parametrize("phase", ["import", "run", "export"])
def test_the_caller_disappears_and_the_job_is_closed(tmp_path, phase, how):
    rig = fast_rig(tmp_path)
    if phase == "run":
        rig.engine.script = "sleep 30"
    if phase == "export":
        rig.engine.script = "exit 0"
        rig.engine.holder_mode = "stall-export"
    client = rig.listener.connect()
    thread = rig.serve()
    started = time.monotonic()
    assert types([client.start(header())]) == [wire.READY]
    client.send(wire.IMPORT_DATA, b"payload")
    if phase != "import":
        client.send(wire.IMPORT_END)
    if phase == "export":
        while (frame := client.recv()) is not None and frame[0] != wire.RESULT:
            pass
        assert frame is not None
    _lose(client, how)
    thread.join(20)
    assert not thread.is_alive()
    assert time.monotonic() - started < 10
    assert "closed" in rig.events and "send:C" not in rig.events
    if phase == "import":
        assert "start_command" not in rig.events
    assert rig.outcomes() == ["lost" if how == "eof" else "aborted"]
    client.close()


def test_a_closed_waiting_connection_creates_nothing(rig):
    client = rig.listener.connect()
    client.close()
    rig.serve().join(20)
    assert "reconcile" not in rig.events and "start_job" not in rig.events
    assert rig.outcomes() == ["closed"]


@pytest.mark.parametrize("trigger", ["eof", "abort", "deadline"])
@pytest.mark.parametrize("point", ["volume", "between", "started", "returned"])
def test_cancel_while_the_job_starts_reaches_close_and_starts_nothing_further(tmp_path, point, trigger):
    rig = fast_rig(tmp_path, job=0.4 if trigger == "deadline" else 10)
    rig.engine.first_kill_noop = True
    client = rig.listener.connect()
    seen = []

    def hook(where, cancelled):
        if where != ("started" if point == "returned" else point):
            return
        if trigger != "deadline":
            _lose(client, trigger)
        seen.append(cancelled.wait(5))

    rig.engine.hook = hook
    rig.engine.final_check = point != "returned"
    thread = rig.serve(2)
    started = time.monotonic()
    client.send(wire.HEADER, json.dumps(header()).encode())
    # the reason may get out before the connection closes: the loss sets `cancel` before it shuts the connection down
    late = [(wire.FAILURE, b"runner: the job could not be started")]
    assert client.frames() in (([], late) if point != "returned" and trigger != "eof" else ([],))
    second = rig.listener.connect()
    rig.engine.hook = None
    frames = second.exchange(header())
    thread.join(20)
    assert seen == [True]
    assert time.monotonic() - started < 10
    first = rig.events[:rig.events.index("closed") + 1]
    assert "close" in first
    if point in ("volume", "between"):
        assert "holder-start" not in first
    assert "check_unit" not in first and "start_command" not in first
    assert types(frames)[-1] == wire.CLEANED
    client.close()


# -- one job at a time, reconcile and cleanup ----------------------------------------------------------------


def test_two_live_clients_are_served_one_after_the_other(rig):
    rig.engine.script = "sleep 0.3; exit 0"
    first, second = rig.listener.connect(), rig.listener.connect()
    rig.listener.pending.put(None)
    results = {}
    clients = [threading.Thread(target=lambda name=name, client=client: results.update({name: client.exchange(header())}))
               for name, client in (("first", first), ("second", second))]
    for thread in clients:
        thread.start()
    with pytest.raises(StopServing):
        rig.launcher.serve_forever()
    for thread in clients:
        thread.join(20)
    assert types(results["first"])[-1] == wire.CLEANED and types(results["second"])[-1] == wire.CLEANED
    starts = [index for index, item in enumerate(rig.events) if item == "start_job"]
    assert rig.events.index("closed") < starts[1]


def test_the_launcher_restarts_and_reconciles_before_the_first_request(rig):
    rig.listener.connect()
    rig.listener.pending.put(None)
    with pytest.raises(StopServing):
        rig.launcher.serve_forever()
    assert rig.events[0] == "reconcile"
    assert rig.events.index("reconcile") < rig.events.index("accept")


def test_failed_reconcile_at_start_keeps_the_launcher_serving(rig):
    rig.engine.reconcile_failures = 1
    client = rig.listener.connect()
    rig.listener.pending.put(None)
    results = []
    thread = threading.Thread(target=lambda: results.append(client.exchange(header())))
    thread.start()
    with pytest.raises(StopServing):
        rig.launcher.serve_forever()
    thread.join(20)
    assert types(results[0])[-1] == wire.CLEANED
    assert rig.events.count("reconcile") == 2


def test_reconcile_runs_before_every_job_and_while_it_fails_nothing_starts(rig):
    rig.engine.reconcile_failures = 2
    for _ in range(2):
        frames = rig.run()
        assert frames == [(wire.FAILURE, b"cleanup unresolved")]
    assert "start_job" not in rig.events
    frames = rig.run()
    assert types(frames)[-1] == wire.CLEANED
    assert rig.events.count("reconcile") == 3
    assert rig.events.index("reconcile", rig.events.index("send:F", rig.events.index("send:F") + 1)) \
        < rig.events.index("start_job")


@pytest.mark.parametrize("problem", ["core dumps are piped to a handler", "the core dump setting cannot be read",
                                     OSError("unreadable")], ids=["piped", "unreadable", "exception"])
def test_the_core_dump_setting_is_checked_again_before_every_job_and_fails_closed(rig, problem):
    assert types(rig.run())[-1] == wire.CLEANED          # acceptable at the first job
    rig.engine.core = problem                            # a crash handler service set the value back meanwhile
    started = rig.events.count("start_job")
    frames = rig.run()
    assert frames == [(wire.FAILURE, b"runner: the core dump setting is not acceptable")]
    assert rig.events.count("start_job") == started and rig.events[-2:] == ["core_problem", "send:F"]
    assert any("core dump check refused" in line for line in rig.logs)
    rig.engine.core = None
    assert types(rig.run())[-1] == wire.CLEANED
    assert [line.split("outcome=")[1].split()[0] for line in rig.logs if "outcome=" in line] == ["done", "refused",
                                                                                                "done"]
    assert rig.events.index("core_problem") < rig.events.index("reconcile") < rig.events.index("start_job")


def test_cleanup_cannot_be_confirmed_and_the_launcher_stays_up_refusing(rig):
    rig.engine.close_fails = True
    rig.engine.leftover_failures = 1
    frames = rig.run()
    assert types(frames)[-2:] == [wire.EXPORT_END, wire.FAILURE]
    assert frames[-1][1] == b"cleanup unresolved"
    frames = rig.run()
    assert frames == [(wire.FAILURE, b"cleanup unresolved")]
    assert rig.events.count("start_job") == 1
    frames = rig.run()
    assert types(frames)[-1] == wire.CLEANED
    assert rig.outcomes() == ["cleanup-failed", "cleanup-failed", "done"]


def test_while_close_blocks_the_client_has_the_export_but_no_cleaned(rig):
    rig.engine.close_gate.clear()
    client = rig.listener.connect()
    thread = rig.serve()
    ready = client.start(header())
    client.send(wire.IMPORT_DATA, b"payload")
    client.send(wire.IMPORT_END)
    while (frame := client.recv()) is not None and frame[0] != wire.EXPORT_END:
        assert frame[0] != wire.CLEANED
    assert ready[0] == wire.READY and frame[0] == wire.EXPORT_END
    client.sock.settimeout(0.3)
    with pytest.raises(socket.timeout):
        client.sock.recv(1)
    assert "send:C" not in rig.events
    client.sock.settimeout(20)
    rig.engine.close_gate.set()
    assert client.recv() == (wire.CLEANED, b"")
    thread.join(20)
    assert rig.events.index("closed") < rig.events.index("send:C")


def test_job_start_failure_is_a_runner_failure(rig, monkeypatch):
    def broken(request, job_id, cancelled):
        rig.engine.record("start_job")
        raise EngineError("the volume could not be created")

    monkeypatch.setattr(rig.engine, "start_job", broken)
    assert rig.run() == [(wire.FAILURE, b"runner: the job could not be started")]


def test_command_start_failure_closes_the_job(rig):
    rig.engine.fail_start_command = True
    frames = rig.run()
    assert types(frames)[-1] == wire.FAILURE and wire.RESULT not in types(frames)
    assert "closed" in rig.events


# -- the header and the peer ---------------------------------------------------------------------------------


@pytest.mark.parametrize("payload, reason", [
    (b"{not json", b"header: not valid JSON"),
    (b'{"v": 1, "v": 1}', b"header: not valid JSON"),
    (b"[" * 100000 + b"]" * 100000, b"header: not valid JSON"),
    (b"\xff\xfe", b"header: not valid JSON"),
    (b'{"v": 1}', b"header: unknown or missing keys"),
])
def test_bad_header_is_refused_and_starts_nothing(rig, payload, reason):
    client = rig.listener.connect()
    thread = rig.serve()
    client.send(wire.HEADER, payload)
    assert client.frames() == [(wire.FAILURE, reason)]
    thread.join(20)
    assert "reconcile" not in rig.events and "start_job" not in rig.events


def test_a_limit_above_the_maximum_is_refused_before_any_docker_call(rig):
    assert rig.run(header(seconds=7201)) == [(wire.FAILURE, b"limits: seconds above the configured maximum")]
    assert "reconcile" not in rig.events


def test_another_process_connects_and_is_refused_without_a_docker_call(tmp_path):
    rig = Rig(tmp_path)
    config = make_config(tmp_path, workload_uid=os.getuid() + 1)
    rig.launcher = Launcher(config, rig.engine, authenticate, rig.listener, log=rig.logs.append)
    client = rig.listener.connect()
    thread = rig.serve()
    assert client.frames() == [(wire.FAILURE, b"peer: wrong user or group")]
    thread.join(20)
    assert "reconcile" not in rig.events and "start_job" not in rig.events
    assert rig.outcomes() == ["refused"]


# -- authenticate --------------------------------------------------------------------------------------------


class PeerSocket:
    """Answers SO_PEERCRED and SO_PEERPIDFD like a connected socket would."""

    def __init__(self, pid, uid, gid, pidfd):
        self.creds = (pid, uid, gid)
        self.pidfd = pidfd

    def getsockopt(self, level, option, size=None):
        assert level == socket.SOL_SOCKET
        if option == socket.SO_PEERCRED:
            return struct.pack("3i", *self.creds)
        if option == launcher_module.SO_PEERPIDFD:
            return os.dup(self.pidfd)
        raise OSError("unexpected option")


class Docker:
    """Answers the two calls authenticate makes through the real Engine: `ps` with label filters and `inspect`."""

    def __init__(self, containers, pid=4242, on_inspect=None):
        self.containers = containers
        self.pid = pid
        self.on_inspect = on_inspect

    def __call__(self, argv, **kwargs):
        args = argv[1:]
        if args[0] == "ps":
            filters = [args[index + 1][len("label="):] for index, item in enumerate(args) if item == "--filter"]
            found = [item["id"] for item in self.containers if item.get("running", True)
                     and all(item["labels"].get(key) == value for key, value in
                             (entry.split("=", 1) for entry in filters))]
            return subprocess.CompletedProcess(argv, 0, "".join(f"{cid}\n" for cid in found), "")
        if args[0] == "inspect":
            if self.on_inspect is not None:
                self.on_inspect()
            return subprocess.CompletedProcess(argv, 0, f"{self.pid}\n", "")
        raise AssertionError(f"unexpected docker call {args[0]}")


def controller(cid=CID, oneoff="False", project="example", service="controller"):
    return {"id": cid, "labels": {"com.docker.compose.project": project, "com.docker.compose.service": service,
                                  "com.docker.compose.oneoff": oneoff}}


class Peer:
    def __init__(self, tmp_path):
        self.child = subprocess.Popen(["sleep", "60"])
        self.pidfd = os.pidfd_open(self.child.pid)
        self.proc = tmp_path / "proc"
        self.config = make_config(tmp_path)

    def cgroups(self, peer, container):
        for pid, path in ((self.child.pid, peer), (4242, container)):
            directory = self.proc / str(pid)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "cgroup").write_text(f"0::{path}\n")

    def check(self, containers=None, uid=1000, gid=1000, on_inspect=None):
        engine = Engine(self.config, run=Docker([controller()] if containers is None else containers,
                                                on_inspect=on_inspect))
        sock = PeerSocket(self.child.pid, uid, gid, self.pidfd)
        return authenticate(sock, self.config, engine, proc=self.proc)

    def close(self):
        self.child.kill()
        self.child.wait()
        os.close(self.pidfd)


@pytest.fixture
def peer(tmp_path):
    item = Peer(tmp_path)
    yield item
    item.close()


@pytest.mark.parametrize("path", [f"/system.slice/docker-{CID}.scope", f"/docker/{CID}"])
def test_authenticate_accepts_both_cgroup_forms(peer, path):
    peer.cgroups(path, path)
    assert peer.check() is None


@pytest.mark.parametrize("uid, gid", [(1001, 1000), (0, 1000), (1000, 1001), (1000, 0)])
def test_authenticate_refuses_a_wrong_uid_or_gid(peer, uid, gid):
    peer.cgroups(f"/docker/{CID}", f"/docker/{CID}")
    with pytest.raises(Refused, match="wrong user or group"):
        peer.check(uid=uid, gid=gid)


@pytest.mark.parametrize("path", [
    "/user.slice/user-1000.slice/session-1.scope",
    f"/system.slice/docker-{OTHER_CID}.scope",
    f"/system.slice/docker-{CID[:12]}.scope",
    f"/docker/{CID[:12]}",
    f"/system.slice/xdocker-{CID}.scope",
    f"/system.slice/docker-{CID}.scope.x",
    f"/notdocker/{CID}",
    f"/{CID}",
    f"/system.slice/docker-{CID}.scope/inner",
])
def test_authenticate_refuses_a_wrong_cgroup(peer, path):
    peer.cgroups(path, path)
    with pytest.raises(Refused, match="not in the controller container"):
        peer.check()


@pytest.mark.parametrize("peer_path, container_path", [
    (f"/user.slice/user-1000.slice/user@1000.service/docker-{CID}.scope", f"/system.slice/docker-{CID}.scope"),
    (f"/other.slice/docker-{CID}.scope", f"/system.slice/docker-{CID}.scope"),
    (f"/docker/{CID}", f"/system.slice/docker/{CID}"),
    (f"/docker/{CID}", f"/docker/{CID}/init"),
])
def test_authenticate_refuses_any_difference_from_the_container_process_path(peer, peer_path, container_path):
    peer.cgroups(peer_path, container_path)
    with pytest.raises(Refused, match="not in the controller container"):
        peer.check()


@pytest.mark.parametrize("containers", [
    [],
    [controller(), controller(OTHER_CID)],
    [controller(oneoff="True")],
    [{**controller(), "running": False}],
    [controller(project="other")],
    [controller(service="worker")],
], ids=["none", "two", "oneoff", "stopped", "other-project", "other-service"])
def test_authenticate_refuses_unless_exactly_one_controller_container_runs(peer, containers):
    peer.cgroups(f"/docker/{CID}", f"/docker/{CID}")
    with pytest.raises(Refused, match="caller"):
        peer.check(containers)


def test_authenticate_refuses_a_peer_gone_before_the_last_pidfd_check(peer):
    peer.cgroups(f"/docker/{CID}", f"/docker/{CID}")

    def end_peer():
        peer.child.kill()
        peer.child.wait()

    with pytest.raises(Refused, match="process ended"):
        peer.check(on_inspect=end_peer)


def test_authenticate_refuses_an_unreadable_or_v1_cgroup(peer):
    with pytest.raises(Refused, match="cgroup cannot be read"):
        peer.check()
    directory = peer.proc / str(peer.child.pid)
    directory.mkdir(parents=True)
    (directory / "cgroup").write_text(f"4:memory:/docker/{CID}\n")
    with pytest.raises(Refused, match="not a cgroup v2 process"):
        peer.check()


def test_authenticate_closes_the_peer_descriptor(peer):
    peer.cgroups(f"/docker/{CID}", f"/docker/{CID}")
    before = set(os.listdir("/proc/self/fd"))
    peer.check()
    with pytest.raises(Refused):
        peer.check(uid=1)
    peer.cgroups(f"/docker/{OTHER_CID}", f"/docker/{OTHER_CID}")
    with pytest.raises(Refused):
        peer.check()
    assert set(os.listdir("/proc/self/fd")) <= before


# -- the command line ----------------------------------------------------------------------------------------


@pytest.fixture
def config_file(tmp_path):
    return support.write_config(tmp_path / "launcher.json", support.launcher_config())


def load_any_owner(path):
    return config_module.load(path, require_root=False)


@pytest.mark.parametrize("action", ["--preflight", "--reconcile"])
def test_lock_held_by_another_process_exits_1_without_a_docker_call(tmp_path, config_file, action, capsys):
    holder = subprocess.Popen([sys.executable, "-I", "-c", (
        "import fcntl, os, sys, time; fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); "
        "fcntl.flock(fd, fcntl.LOCK_EX); print('locked', flush=True); time.sleep(60)"), str(tmp_path / "lock")],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        made = []
        code = launcher_module.main(["--config", str(config_file), "--runtime-dir", str(tmp_path), action],
                                    load_config=load_any_owner, engine_factory=made.append)
        assert code == 1 and made == []
        assert "another launcher holds the lock" in capsys.readouterr().err
    finally:
        holder.kill()
        holder.wait()


def test_preflight_prints_each_problem_and_exits_1(tmp_path, config_file, capsys):
    engine = FakeEngine(tmp_path, Events())
    engine.problems = ["cgroup v2 is required", "the image does not exist"]
    code = launcher_module.main(["--config", str(config_file), "--runtime-dir", str(tmp_path), "--preflight"],
                                load_config=load_any_owner, engine_factory=lambda config: engine)
    assert code == 1
    assert capsys.readouterr().out.splitlines() == ["problem: cgroup v2 is required",
                                                    "problem: the image does not exist"]
    engine.problems = []
    assert launcher_module.main(["--config", str(config_file), "--runtime-dir", str(tmp_path), "--preflight"],
                                load_config=load_any_owner, engine_factory=lambda config: engine) == 0
    assert capsys.readouterr().out.strip() == "preflight: ok"


def test_reconcile_exits_1_when_cleanup_cannot_be_confirmed(tmp_path, config_file):
    engine = FakeEngine(tmp_path, Events())
    engine.reconcile_failures = 1
    argv = ["--config", str(config_file), "--runtime-dir", str(tmp_path), "--reconcile"]
    assert launcher_module.main(argv, load_config=load_any_owner, engine_factory=lambda config: engine) == 1
    assert launcher_module.main(argv, load_config=load_any_owner, engine_factory=lambda config: engine) == 0
    assert engine.events == ["reconcile", "reconcile"]


def test_serve_refuses_to_start_after_a_preflight_problem(tmp_path, config_file):
    engine = FakeEngine(tmp_path, Events())
    engine.problems = ["cgroup v2 is required"]
    argv = ["--config", str(config_file), "--runtime-dir", str(tmp_path), "--socket", str(tmp_path / "s")]
    assert launcher_module.main(argv, load_config=load_any_owner, engine_factory=lambda config: engine) == 1
    assert engine.events == ["preflight"]
    assert not (tmp_path / "s").exists()


def test_config_requires_root_ownership_by_default(tmp_path, config_file, capsys):
    if os.getuid() == 0:
        os.chown(config_file, 1, 1)
    code = launcher_module.main(["--config", str(config_file), "--runtime-dir", str(tmp_path), "--preflight"],
                                engine_factory=lambda config: pytest.fail("no engine without a configuration"))
    assert code == 1
    assert "not owned by root" in capsys.readouterr().err


def test_the_file_owner_rule_still_applies_when_the_parents_are_fine(tmp_path, monkeypatch):
    path = support.write_config(tmp_path / "launcher.json", support.launcher_config())
    if os.getuid() == 0:
        os.chown(path, 1, 1)
    monkeypatch.setattr(config_module, "_parents_problem", lambda path, owners: None)
    with pytest.raises(config_module.ConfigError, match="the configuration file is not owned by root"):
        config_module.load(path)


def _config_below(directory):
    directory.mkdir(parents=True, exist_ok=True)
    return support.write_config(directory / "launcher.json", support.launcher_config())


def test_a_config_below_a_symlinked_directory_is_refused(tmp_path):
    path = _config_below(tmp_path / "real" / "etc")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(config_module.ConfigError, match="a link or not a directory"):
        config_module.load(tmp_path / "link" / "etc" / "launcher.json", require_root=False)
    assert config_module.load(path, require_root=False).slice == "tldverify.slice"


@pytest.mark.parametrize("mode", [0o775, 0o757, 0o777])
def test_a_config_below_a_directory_that_others_can_write_is_refused(tmp_path, mode):
    path = _config_below(tmp_path / "etc")
    (tmp_path / "etc").chmod(mode)
    with pytest.raises(config_module.ConfigError, match="group- or world-writable"):
        config_module.load(path, require_root=False)


def test_a_sticky_parent_that_others_can_write_is_accepted(tmp_path):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared").chmod(0o1777)
    path = _config_below(tmp_path / "shared" / "etc")
    assert config_module.load(path, require_root=False).slice == "tldverify.slice"


def test_a_config_below_a_directory_of_another_user_is_refused(tmp_path, monkeypatch):
    path = _config_below(tmp_path / "etc")
    target, real = str(tmp_path / "etc"), os.lstat

    def lstat(name, *args, **kwargs):
        info = real(name, *args, **kwargs)
        if str(name) == target:
            fields = list(info)
            fields[4] = 4242
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(config_module.os, "lstat", lstat)
    with pytest.raises(config_module.ConfigError, match="parent directory of the configuration file is not owned"):
        config_module.load(path, require_root=False)


def connect_when_listening(path, timeout=10):
    """Connect to a socket file once the server accepts. The file exists after bind(), before listen(), so wait for
    a connection instead of for the file; a refused connect never reaches the server's authenticator."""
    deadline = time.monotonic() + timeout
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(path)
            return sock
        except (FileNotFoundError, ConnectionRefusedError):
            sock.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def test_main_serves_on_a_socket_file_after_reconcile(tmp_path, config_file):
    directory = tempfile.mkdtemp(prefix="tvr", dir="/tmp")
    path = os.path.join(directory, "launcher.sock")
    events = Events()
    engine = FakeEngine(tmp_path, events)
    calls = []

    def authenticator(sock, config, engine):
        calls.append(sock)
        if len(calls) > 1:
            raise StopServing()

    errors = []

    def serve():
        try:
            launcher_module.main(["--config", str(config_file), "--runtime-dir", str(tmp_path), "--socket", path],
                                 load_config=load_any_owner, engine_factory=lambda config: engine,
                                 authenticator=authenticator)
        except StopServing:
            errors.append("stopped")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        sock = connect_when_listening(path)
        frames = Client(sock).exchange(header())
        assert types(frames)[-1] == wire.CLEANED
        sock.close()
        stopper = connect_when_listening(path)
        thread.join(20)
        stopper.close()
        assert errors == ["stopped"]
        assert events[:2] == ["preflight", "reconcile"]
        assert events.index("reconcile", 2) < events.index("start_job")
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_listener_from_uses_the_inherited_socket(tmp_path):
    directory = tempfile.mkdtemp(prefix="tvr", dir="/tmp")
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(os.path.join(directory, "s"))
        sock.listen(1)
        listener = launcher_module.listener_from(None, {"LISTEN_FDS": "1", "LISTEN_PID": str(os.getpid())},
                                                 fd=os.dup(sock.fileno()))
        assert listener.getsockname() == os.path.join(directory, "s")
        listener.close()
        for env in ({"LISTEN_FDS": "2"}, {"LISTEN_FDS": "1", "LISTEN_PID": "1"}, {"LISTEN_FDS": "1"}):
            with pytest.raises(ValueError):
                launcher_module.listener_from(None, env, fd=sock.fileno())
        with pytest.raises(ValueError):
            launcher_module.listener_from(os.path.join(directory, "t"), {"LISTEN_FDS": "1"}, fd=sock.fileno())
        sock.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_listener_from_refuses_an_abstract_or_idle_socket():
    abstract = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    abstract.bind("\0tvr-test-" + os.urandom(4).hex())
    abstract.listen(1)
    with pytest.raises(ValueError, match="not a socket file"):
        launcher_module.listener_from(None, {"LISTEN_FDS": "1", "LISTEN_PID": str(os.getpid())}, fd=os.dup(abstract.fileno()))
    abstract.close()
    directory = tempfile.mkdtemp(prefix="tvr", dir="/tmp")
    try:
        idle = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        idle.bind(os.path.join(directory, "s"))
        with pytest.raises(ValueError, match="does not listen"):
            launcher_module.listener_from(None, {"LISTEN_FDS": "1", "LISTEN_PID": str(os.getpid())}, fd=os.dup(idle.fileno()))
        idle.close()
        with pytest.raises(ValueError):
            launcher_module.listener_from(None, {})
        with pytest.raises(ValueError):
            launcher_module.listener_from("relative.sock", {})
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_no_command_line_option_turns_authentication_or_the_owner_check_off():
    result = subprocess.run([sys.executable, "-I", str(BIN), "--help"], capture_output=True, text=True, check=True)
    options = {word.strip("[],") for word in result.stdout.split() if word.startswith(("--", "[--"))}
    assert {item.split("=")[0] for item in options} == {"--help", "--config", "--socket", "--runtime-dir",
                                                         "--preflight", "--reconcile"}


def test_bin_script_is_executable_and_isolated():
    assert BIN.read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    assert BIN.stat().st_mode & 0o777 == 0o755


def test_one_line_keeps_printable_ascii_within_the_limit():
    assert launcher_module.one_line(b"a\nb\x1b[31mc\xff") == "a b [31mc"
    assert len(launcher_module.one_line("x" * 500)) == 200
