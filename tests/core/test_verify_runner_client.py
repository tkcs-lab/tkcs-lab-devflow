"""The runner client (plan 153, section 3.5, phase p5-client) against a fake launcher.

The fake launcher is a thread behind a Unix socket. It validates the header with `request.validate`, runs the real
holder (`holder.serve`) on a temporary stage, runs the command there with the paths rewritten (or runs a Python
function on the stage), and answers in the frame order of section 3.2. No Docker is involved.
"""
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
from pathlib import Path

import pytest

import verify_runner_support as support
from tld_verify_runner import RUNNER_FAILED, client, holder, request, tree, wire
from tld_verify_runner import config as config_module
from tld_verify_runner.config import ClientConfig

MIB = 1024**2
LIMITS = {**support.LIMITS, "scratch_bytes": 64 * MIB}
INTERPRETER = "/usr/bin/python3.11"
NOW = 1_700_000_000_123_456_789
CAPS = tree.Caps(bytes=64 * MIB)
PREFIX = "tld-verify-runner: "
RUNNER = support.RUNNER
BIN = RUNNER / "bin" / "tld-verify-runner"


# --- trees ---

def write(path, data=b"", mode=0o644, mtime=NOW):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)
    os.utime(path, ns=(mtime, mtime))
    return path


def snap(base):
    """Type, mode, bytes or link target of every entry below base (no times: a directory's time follows its children)."""
    result = {}
    for directory, dirs, files in os.walk(base):
        for name in dirs + files:
            path = os.path.join(directory, name)
            info = os.lstat(path)
            rel = os.path.relpath(path, base)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISLNK(info.st_mode):
                result[rel] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                result[rel] = ("dir", mode)
            else:
                result[rel] = ("file", mode, Path(path).read_bytes())
    return result


class World:
    """Scratch root, worktree root, the launcher directory and the two configurations."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.scratch = tmp_path / "scratch"
        self.worktrees = tmp_path / "worktrees"
        self.scratch.mkdir()
        self.worktrees.mkdir()
        self.sock_dir = Path(tempfile.mkdtemp(prefix="tvr", dir="/tmp"))
        self.socket = str(self.sock_dir / "s")
        self.stages = tmp_path / "stages"
        self.stages.mkdir()
        self.client = ClientConfig(socket=self.socket, worktree_root=str(self.worktrees), scratch_root=str(self.scratch),
                                   interpreters=(INTERPRETER,))
        path = support.write_config(tmp_path / "launcher.json", support.launcher_config(
            scratch_root=str(self.scratch), worktree_root=str(self.worktrees)))
        self.launcher = config_module.load(path, require_root=False)
        self.client_json = tmp_path / "client.json"
        self.client_json.write_text(json.dumps({"socket": self.socket, "worktree_root": str(self.worktrees),
                                                "scratch_root": str(self.scratch), "interpreters": [INTERPRETER]}))

    def verify_tree(self, files=None, home_files=None, group="tld-verify-ab12_cd"):
        project, home = self.scratch / group / "project", self.scratch / group / "runtime"
        project.mkdir(parents=True)
        home.mkdir()
        for name, data in {"a.txt": "alpha\n", "sub/b.txt": "bravo\n", **(files or {})}.items():
            write(project / name, data)
        for name, data in (home_files or {}).items():
            write(home / name, data)
        return project, home

    def offline_tree(self, kind, files=None):
        project, home = self.scratch / f"tld-{kind}-xy_9" / "tree", self.scratch / "tld-offline-q1w2"
        project.mkdir(parents=True)
        home.mkdir()
        for name, data in {"a.txt": "alpha\n", **(files or {})}.items():
            write(project / name, data)
        return project, home

    def worktree(self, run="run1", label="main"):
        project = self.worktrees / run / label
        write(project / ".gitignore", ".venv\n")
        write(project / "tests" / "requirements.txt", "pytest\n")
        write(project / "src" / "app.py", "CANARY_SOURCE_1\n")
        write(project / ".git" / "HEAD", "ref: refs/heads/CANARY_REAL_GIT\n")
        write(project / ".git" / "objects" / "pack" / "p1", "CANARY_GIT_OBJECT\n")
        home = self.scratch / "tld-worktree-seed-k3j4"
        write(home / "seed" / "bin" / "prepare-env", PREPARE_ENV, 0o755)
        write(home / "seed" / "wheels" / "a.whl", "wheel")
        return project, home


PREPARE_ENV = textwrap.dedent("""\
    #!/bin/sh
    set -eu
    [ -f tests/requirements.txt ] || exit 0
    mkdir .venv .venv/bin .venv/lib
    printf 'one' > .venv/lib/one.txt
    printf '[global]\\n' > .venv/pip.conf
    ln -s python3 .venv/bin/python
    ln -s %s .venv/bin/python3
    ln -s lib .venv/lib64
    printf 'note' > "$HOME/note"
    """) % INTERPRETER


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def env_for(home, limits=None, **extra):
    return support.env_for(str(home), **{"TLD_WORKER_LIMITS": json.dumps(limits or LIMITS), **extra})


def args_for(project, home, command):
    return ["worker-verify", str(project), str(home), "-", "-", "--", *command]


def plain(project, command):
    return ["/bin/sh", "-ec", 'cd -- "$1"; exec /bin/sh -ec "$2"', "verify", str(project), command]


def marked(project, home, command):
    return ["/bin/sh", "-c", 'cd -- "$1" || exit 126; /bin/sh -ec "$2"; code=$?; printf "%s" "$code" > "$3/exit-code"; '
            'exit "$code"', "verify", str(project), command, str(home)]


def prepare_argv(project, home):
    return ["/bin/sh", "-ec", 'cd -- "$1" && exec "$2"', "prepare", str(project), str(home) + "/seed/bin/prepare-env"]


# --- the fake launcher ---

class FakeLauncher:
    """One connection per instance. `command(stage_project, stage_home) -> int` replaces running argv on the stage.

    fault: None, "header" (F instead of K), "result" (F instead of R), "close_after_result", "close_after_export",
    "export_then_failure" (a complete export, then F in place of C), "corrupt_export", "hang" (answers nothing after
    the import and records what the client sends).
    """

    def __init__(self, world, command=None, fault=None, oom=False, status=None, reason=b"cleanup unresolved"):
        self.world, self.command, self.fault, self.oom, self.status = world, command, fault, oom, status
        self.reason = reason
        self.header = None
        self.request = None
        self.import_bytes = b""
        self.tail = []              # frame types the client sent after its import, in the hang fault
        self.import_done = threading.Event()
        self.connections = 0
        self.error = None
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if os.path.exists(world.socket):  # an earlier launcher of the same test
            os.unlink(world.socket)
        self.listener.bind(world.socket)
        self.listener.listen(4)
        self.listener.settimeout(15)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        try:
            self.listener.shutdown(socket.SHUT_RDWR)  # wakes an accept that nobody answered
        except OSError:
            pass
        self.listener.close()
        self.thread.join(30)
        if self.error:
            raise self.error

    def _serve(self):
        try:
            conn, _ = self.listener.accept()
        except OSError:
            return
        self.connections += 1
        try:
            with conn:
                try:
                    self._handle(conn)
                finally:  # the makefile objects keep the descriptor open: end the connection explicitly
                    try:
                        conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
        except (OSError, wire.ProtocolError):
            pass
        except BaseException as error:  # a bug of the fake, reported by close()
            self.error = error

    def _handle(self, conn):
        reader, writer = conn.makefile("rb"), conn.makefile("wb", buffering=0)
        frame = wire.recv(reader)
        if frame is None or frame[0] != wire.HEADER:  # a client that gave up before its header
            self.tail.append(frame[0] if frame else None)
            return
        self.header = json.loads(frame[1])
        self.request = request.validate(self.header, self.world.launcher)
        if self.fault == "header":
            wire.send(writer, wire.FAILURE, self.reason)
            return
        wire.send(writer, wire.READY)
        stage = self.world.stages / f"stage-{self.world.stages.stat().st_nlink}-{len(os.listdir(self.world.stages))}"
        stage.mkdir()
        hin_r, hin_w = os.pipe()
        hout_r, hout_w = os.pipe()
        holder_in, holder_out = os.fdopen(hin_r, "rb"), os.fdopen(hout_w, "wb", buffering=0)
        to_holder, from_holder = os.fdopen(hin_w, "wb", buffering=0), os.fdopen(hout_r, "rb")

        def serve():
            try:
                holder.serve(stage, holder_in, holder_out, tree.Caps(bytes=self.request.limits.scratch_bytes))
            finally:
                holder_out.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            self._relay(reader, writer, stage, to_holder, from_holder)
        finally:
            to_holder.close()
            thread.join(30)
            holder_in.close()
            from_holder.close()

    def _relay(self, reader, writer, stage, to_holder, from_holder):
        while True:
            frame = wire.recv(reader)
            if frame is None or frame[0] == wire.ABORT:
                return
            if frame[0] == wire.IMPORT_DATA:
                self.import_bytes += frame[1]
                wire.send(to_holder, wire.IMPORT_DATA, frame[1])
            elif frame[0] == wire.IMPORT_END:
                wire.send(to_holder, wire.IMPORT_END)
                break
        ready = wire.recv(from_holder)
        self.import_done.set()
        if ready is None or ready[0] != wire.READY:
            wire.send(writer, wire.FAILURE, ready[1] if ready else b"holder ended")
            return
        if self.fault == "hang":
            while True:
                frame = wire.recv(reader)
                self.tail.append(frame[0] if frame else None)
                if frame is None or frame[0] == wire.ABORT:
                    return
        code, out, err = self._run(stage)
        if self.fault == "result":
            wire.send(writer, wire.FAILURE, b"no result")
            return
        for kind, data in ((wire.STDOUT, out), (wire.STDERR, err)):
            if data:
                wire.send(writer, kind, data)
        wire.send(writer, wire.RESULT, json.dumps({"code": code if self.status is None else self.status,
                                                   "oom": self.oom}).encode())
        if self.fault == "close_after_result":
            return
        wire.send(to_holder, wire.EXPORT_NOW)
        first = True
        while True:
            frame = wire.recv(from_holder)
            if frame is None:
                wire.send(writer, wire.FAILURE, b"holder ended")
                return
            kind, payload = frame
            if kind == wire.EXPORT_DATA and first and self.fault == "corrupt_export":
                payload = bytes([payload[0] ^ 0xFF]) + payload[1:]
            first = False
            wire.send(writer, kind, payload)
            if kind in (wire.EXPORT_END, wire.EXPORT_REFUSED, wire.FAILURE):
                break
        if self.fault == "close_after_export":
            return
        if self.fault == "export_then_failure":
            wire.send(writer, wire.FAILURE, b"cleanup unresolved")
            return
        wire.send(writer, wire.CLEANED)

    def _run(self, stage):
        project, home = stage / "project", stage / "home"
        if self.command is not None:
            return self.command(project, home), b"", b""

        def rewrite(text):
            return text.replace(self.request.project, str(project)).replace(self.request.home, str(home))
        done = subprocess.run([rewrite(item) for item in self.request.argv], cwd=project, timeout=60, capture_output=True,
                              env={name: rewrite(value) for name, value in self.request.env.items()})
        return done.returncode, done.stdout, done.stderr


@pytest.fixture
def launch(world):
    made = []

    def make(command=None, **options):
        launcher = FakeLauncher(world, command, **options)
        made.append(launcher)
        return launcher
    yield make
    for launcher in made:
        launcher.close()


def reasons(capture):
    return [line[len(PREFIX):] for line in capture.err.decode().splitlines() if line.startswith(PREFIX)]


def invoke(world, capfdbinary, project, home, argv, **env):
    status = client.main(args_for(project, home, argv), env_for(home, **env), world.client)
    return status, capfdbinary.readouterr()


# --- harness for the tests that need a real process (signals, SIGKILL, the executable) ---

def spawn(world, project, home, argv, hook="", executable=None):
    """The client as its own process, with `hook` (Python source) run before it starts."""
    script = world.tmp / "harness.py"
    script.write_text(f"import os, sys, signal\nsys.path.insert(0, {str(RUNNER)!r})\n{hook}\n"
                      "from tld_verify_runner import client, config\n"
                      f"settings = config.load_client({str(world.client_json)!r})\n"
                      "sys.exit(client.main(sys.argv[1:], dict(os.environ), settings))\n")
    command = [sys.executable, "-I", str(executable or script), *args_for(project, home, argv)]
    return subprocess.Popen(command, env=env_for(home), stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def finish(process):
    out, err = process.communicate(timeout=60)
    return process.returncode, out, err.decode()


def lines(err):
    return [line[len(PREFIX):] for line in err.splitlines() if line.startswith(PREFIX)]


# ============================ tree shape ============================

def test_a_command_exits_with_its_own_status(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch()
    status, out = invoke(world, capfdbinary, project, home,
                         marked(project, home, "echo out; echo err >&2; echo new > b2.txt; rm sub/b.txt; exit 3"))
    assert status == 3
    assert (home / "exit-code").read_bytes() == b"3"
    assert out.out == b"out\n" and out.err == b"err\n"
    assert (project / "b2.txt").read_bytes() == b"new\n" and not (project / "sub" / "b.txt").exists()
    assert reasons(out) == []


@pytest.mark.parametrize("code", [0, 1, 3, 125, 126, 137, 196, 198, 255])
def test_the_exit_status_passes_through_unchanged(world, launch, capfdbinary, code):
    project, home = world.verify_tree()
    launch()
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, f"echo x > c.txt; exit {code}"))
    assert status == code
    assert (home / "exit-code").read_bytes() == str(code).encode()
    assert (project / "c.txt").read_bytes() == b"x\n"
    assert reasons(out) == []


def test_a_command_exiting_197_is_reported_as_1_with_its_changes_applied_and_its_marker_197(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch()
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, "echo x > c.txt; exit 197"))
    assert status == 1
    assert reasons(out) == ["command exit status 197 is reserved"]
    assert (project / "c.txt").read_bytes() == b"x\n" and (home / "exit-code").read_bytes() == b"197"


def test_a_command_exiting_197_with_a_refused_export_also_returns_1(world, launch, capfdbinary):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launch()
    status, out = invoke(world, capfdbinary, project, home,
                         marked(project, home, "ln a.txt hard.txt; echo x > c.txt; exit 197"))
    assert status == 1
    assert len(reasons(out)) == 2 and reasons(out)[1] == "command exit status 197 is reserved"
    assert "hard link" in reasons(out)[0]
    assert snap(world.scratch) == before


def test_the_memory_line_is_added_when_the_command_ran_out_of_memory(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch(oom=True)
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, "exit 137"))
    assert status == 137 and reasons(out) == ["memory limit reached"]


def test_the_header_carries_the_call_and_the_whole_environment(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launcher = launch()
    argv = plain(project, "true")
    status, _ = invoke(world, capfdbinary, project, home, argv, TLD_VERIFY_SEED=str(home / "seed"))
    assert status == 0
    assert launcher.header == {"v": 1, "shape": "tree", "project": str(project), "home": str(home), "argv": argv,
                               "env": env_for(home, TLD_VERIFY_SEED=str(home / "seed")), "limits": LIMITS}


def test_a_changed_input_is_visible_after_the_run(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch()
    status, _ = invoke(world, capfdbinary, project, home, plain(project, "printf Z >> a.txt; chmod 600 sub/b.txt; rm sub/b.txt; "
                                                                  'mkdir -p d/e; ln -s ../a.txt d/e/l; : > "$HOME/made"'))
    assert status == 0
    assert (project / "a.txt").read_bytes() == b"alpha\nZ" and not (project / "sub" / "b.txt").exists()
    assert os.readlink(project / "d" / "e" / "l") == "../a.txt" and (home / "made").exists()


def test_an_unchanged_marker_stays(world, launch, capfdbinary):
    project, home = world.verify_tree(home_files={"exit-code": "7"})
    launch()
    status, _ = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == 0 and (home / "exit-code").read_bytes() == b"7"


@pytest.mark.parametrize("kind", ["retire", "final"])
def test_the_retirement_and_final_check_trees_travel_and_come_back(world, launch, capfdbinary, kind):
    project, home = world.offline_tree(kind)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home,
                         ["/bin/sh", "-c", "echo seen > a2.txt"])
    assert status == 0 and (project / "a2.txt").read_bytes() == b"seen\n"
    assert launcher.header["shape"] == "tree" and launcher.header["home"] == str(home)


@pytest.mark.parametrize("kind", ["retire", "final"])
def test_a_retirement_or_final_tree_with_a_link_is_refused_before_any_connection(world, launch, capfdbinary, kind):
    project, home = world.offline_tree(kind)
    (project / "l").symlink_to("a.txt")
    before = snap(world.scratch)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, ["/bin/true"])
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and launcher.connections == 0
    assert snap(world.scratch) == before


@pytest.mark.parametrize("kind", ["retire", "final"])
def test_a_retirement_or_final_tree_that_comes_back_with_a_symlink_is_a_runner_failure(world, launch, capfdbinary, kind):
    project, home = world.offline_tree(kind)
    before = snap(world.scratch)
    launch()
    status, out = invoke(world, capfdbinary, project, home, ["/bin/sh", "-c", "echo x > new.txt; ln -s a.txt link"])
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and "not accepted" in reasons(out)[0]
    assert snap(world.scratch) == before


# --- unsupported invocations ---

@pytest.mark.parametrize("make", [
    lambda a, p, h: ["worker", p, h, "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", p, h, "-", "-", "--"],
    lambda a, p, h: ["worker-verify", p, h, "-", "1", "--", "true"],
    lambda a, p, h: ["worker-verify", p, h, "-", "-", "true"],
    lambda a, p, h: ["worker-verify", "relative/path", h, "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", "/etc", h, "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", p, "/etc", "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", p + "/../project", h, "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", p, h + "x", "-", "-", "--", "true"],
    lambda a, p, h: ["worker-verify", a.worktrees.as_posix() + "/run1", h, "-", "-", "--", "true"],
])
def test_an_unsupported_invocation_starts_nothing_and_fails_with_a_reason(world, launch, capfdbinary, make):
    project, home = world.verify_tree()
    launcher = launch()
    status = client.main(make(world, str(project), str(home)), env_for(home), world.client)
    out = capfdbinary.readouterr()
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and launcher.connections == 0


@pytest.mark.parametrize("limits", [None, "{", "[]", json.dumps({**LIMITS, "extra": 1}), json.dumps({**LIMITS, "cpus": 0}),
                                    json.dumps({**LIMITS, "cpus": True}), json.dumps({"seconds": 1})])
def test_missing_or_bad_limits_fail_before_any_connection(world, launch, capfdbinary, limits):
    project, home = world.verify_tree()
    launcher = launch()
    env = env_for(home)
    if limits is None:
        del env["TLD_WORKER_LIMITS"]
    else:
        env["TLD_WORKER_LIMITS"] = limits
    assert client.main(args_for(project, home, ["true"]), env, world.client) == RUNNER_FAILED
    assert len(reasons(capfdbinary.readouterr())) == 1 and launcher.connections == 0


def test_the_launcher_refusing_the_request_is_relayed_as_a_runner_failure(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch(fault="header")
    status, out = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == RUNNER_FAILED and reasons(out) == ["cleanup unresolved"]


def test_a_linked_tree_directory_is_refused(world, launch, capfdbinary):
    real = world.scratch / "real"
    project, home = world.verify_tree()
    (world.scratch / "tld-verify-ab12_cd" / "project").rename(real)
    (world.scratch / "tld-verify-ab12_cd" / "project").symlink_to(real)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and launcher.connections == 0


# --- unsupported files and inconsistent results ---

@pytest.mark.parametrize("command, word", [
    ("ln a.txt hard.txt", "hard link"),
    ("mkfifo pipe", "fifo"),
    ("python3 -c \"import socket; socket.socket(socket.AF_UNIX).bind('sock')\"", "socket"),
    ("chmod u+s a.txt", "setuid"),
    ("chmod g+s sub", "setgid"),
    ("chmod +t sub", "sticky"),
])
def test_an_unsupported_file_in_the_export_applies_nothing_and_fails(world, launch, capfdbinary, command, word):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launch()
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, f"echo changed > a.txt; {command}"))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and word in reasons(out)[0]
    assert snap(world.scratch) == before and not (home / "exit-code").exists()


def test_an_unsupported_file_in_the_input_fails_before_any_connection(world, launch, capfdbinary):
    project, home = world.verify_tree()
    os.mkfifo(project / "pipe")
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == RUNNER_FAILED and "fifo" in reasons(out)[0] and launcher.connections == 0


def test_a_refused_export_with_a_status_returns_that_status_and_removes_the_old_marker(world, launch, capfdbinary):
    project, home = world.verify_tree(home_files={"exit-code": "3"})
    before = snap(project)
    launch()
    status, out = invoke(world, capfdbinary, project, home, ["/bin/sh", "-c", 'cd "$1"; ln a.txt hard.txt; echo x > z; exit 3', "x", str(project)])
    assert status == 3 and len(reasons(out)) == 1 and "hard link" in reasons(out)[0]
    assert not (home / "exit-code").exists() and snap(project) == before


def test_a_refused_export_with_status_0_is_a_runner_failure(world, launch, capfdbinary):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launch()
    status, out = invoke(world, capfdbinary, project, home, plain(project, "ln a.txt hard.txt"))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and snap(world.scratch) == before


@pytest.mark.parametrize("fault", ["header", "result", "close_after_result", "close_after_export",
                                   "export_then_failure", "corrupt_export"])
def test_a_launcher_failure_is_197_with_one_reason_and_unchanged_trees(world, launch, capfdbinary, fault):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launch(fault=fault)
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, "echo x > c.txt; rm a.txt"))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1
    assert snap(world.scratch) == before and not (home / "exit-code").exists()


def test_a_missing_socket_is_197_with_unchanged_trees(world, capfdbinary):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    status, out = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and "launcher" in reasons(out)[0]
    assert snap(world.scratch) == before


def test_a_corrupt_export_with_a_command_status_returns_that_status(world, launch, capfdbinary):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launch(fault="corrupt_export")
    status, out = invoke(world, capfdbinary, project, home, marked(project, home, "echo x > c.txt; exit 4"))
    assert status == 4 and len(reasons(out)) == 1 and snap(world.scratch) == before


def test_a_relayed_reason_is_one_printable_line_of_at_most_200_bytes(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch(fault="header", reason=("x" * 500 + "\n\x1b[31mred\xff").encode("latin-1"))
    status, out = invoke(world, capfdbinary, project, home, plain(project, "true"))
    assert status == RUNNER_FAILED
    assert out.err.endswith(b"\n") and out.err.count(b"\n") == 1 and len(out.err) <= len(PREFIX) + 200 + 1
    assert all(32 <= byte < 127 for byte in out.err[:-1]) and out.err.startswith(PREFIX.encode() + b"xxx")


# --- apply failures ---

def valid_run(world, launch, capfdbinary, command=None):
    project, home = world.verify_tree(files={"m1.txt": "1", "m2.txt": "2", "m3.txt": "3"})
    launch()
    argv = marked(project, home, command or "echo n1 > m1.txt; echo n2 > m2.txt; echo n3 > m3.txt; chmod 600 sub/b.txt; exit 0")
    return project, home, argv


def test_apply_failure_is_197(world, launch, capfdbinary, monkeypatch):
    """A valid export with status 0, then ENOSPC on a middle file, on the marker and on a mode change."""
    import errno
    for where in ("middle", "marker", "mode"):
        project, home, argv = valid_run(world, launch, capfdbinary)
        write(home / "exit-code", "old")
        original_copy, original_meta = tree._copy_spooled, tree._set_meta

        def copy(spool_file, offset, entry, fd, original=original_copy, where=where):
            if (where == "middle" and entry.path == "m2.txt") or (where == "marker" and entry.path == "exit-code"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return original(spool_file, offset, entry, fd)

        def meta(fd, entry, original=original_meta, where=where):
            if where == "mode" and entry.path == "sub/b.txt":
                raise OSError(errno.ENOSPC, "No space left on device")
            return original(fd, entry)
        monkeypatch.setattr(tree, "_copy_spooled", copy)
        monkeypatch.setattr(tree, "_set_meta", meta)
        status, out = invoke(world, capfdbinary, project, home, argv)
        assert status == RUNNER_FAILED, where
        assert len(reasons(out)) == 1 and "No space left" in reasons(out)[0], where
        assert not (home / "exit-code").exists(), where
        monkeypatch.undo()
        for path in (world.scratch / "tld-verify-ab12_cd", world.stages):
            subprocess.run(["rm", "-rf", str(path)], check=True)
        world.stages.mkdir()


def test_apply_exceptions_remove_an_old_marker(world, launch, capfdbinary, monkeypatch):
    project, home, argv = valid_run(world, launch, capfdbinary)
    write(home / "exit-code", "9")

    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(tree, "apply", boom)
    status, out = invoke(world, capfdbinary, project, home, argv)
    assert status == RUNNER_FAILED and reasons(out) == ["unexpected failure: RuntimeError"]
    assert not (home / "exit-code").exists()


def test_too_little_free_space_on_the_target_or_the_spool_system_is_197_with_unchanged_trees(world, launch, capfdbinary,
                                                                                         monkeypatch):
    for patched in ("target_free", "spool_free"):
        project, home, argv = valid_run(world, launch, capfdbinary)
        before = snap(world.scratch)
        monkeypatch.setattr(client, patched, lambda *args: 1)
        status, out = invoke(world, capfdbinary, project, home, argv)
        assert status == RUNNER_FAILED and len(reasons(out)) == 1 and "free space" in reasons(out)[0], patched
        assert snap(world.scratch) == before, patched
        monkeypatch.undo()
        subprocess.run(["rm", "-rf", str(world.scratch / "tld-verify-ab12_cd")], check=True)


def test_exceptions_in_packing_the_connection_and_apply_are_197(world, launch, capfdbinary, monkeypatch):
    for target, name in ((tree, "pack"), (wire, "send"), (tree, "apply")):
        project, home, argv = valid_run(world, launch, capfdbinary)
        monkeypatch.setattr(target, name, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        status, out = invoke(world, capfdbinary, project, home, argv)
        assert status == RUNNER_FAILED and reasons(out) == ["unexpected failure: RuntimeError"], name
        monkeypatch.undo()
        subprocess.run(["rm", "-rf", str(world.scratch / "tld-verify-ab12_cd")], check=True)


# ============================ worktree shape ============================

def worktree_run(world, launch, capfdbinary, command=None, **options):
    project, home = world.worktree()
    launcher = launch(command, **options)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    return project, home, launcher, status, out


def test_a_worktree_preparation_returns_only_the_new_virtual_environment(world, launch, capfdbinary):
    project, home = world.worktree()
    before_project, before_home = snap(project), snap(home)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == 0 and reasons(out) == []
    after = snap(project)
    assert {path: value for path, value in after.items() if not path.startswith(".venv")} == before_project
    assert after[".venv/lib/one.txt"] == ("file", 0o644, b"one") and after[".venv/lib64"] == ("link", "lib")
    assert after[".venv/bin/python3"] == ("link", INTERPRETER) and after[".venv/bin/python"] == ("link", "python3")
    assert snap(home) == before_home                        # the preparation wrote $HOME/note: discarded
    assert launcher.header["shape"] == "worktree" and not (project / ".venv.partial-verify").exists()


def decoded(stream):
    with tempfile.TemporaryFile() as spool:
        return [(entry.root, entry.path, entry.type) for entry, _ in tree.spool(_Bytes(stream), spool, CAPS)]


class _Bytes:
    def __init__(self, data):
        self.data, self.at = data, 0

    def read(self, size=-1):
        size = len(self.data) - self.at if size < 0 else size
        chunk = self.data[self.at:self.at + size]
        self.at += len(chunk)
        return chunk


def test_the_worktree_import_holds_only_two_files_a_stand_in_git_directory_and_the_home(world, launch, capfdbinary):
    project, home = world.worktree()
    launcher = launch()
    status, _ = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == 0
    entries = decoded(launcher.import_bytes)
    assert {path for root, path, _ in entries if root == "project"} == {
        ".gitignore", "tests", "tests/requirements.txt", ".git", ".git/HEAD", ".git/config", ".git/objects",
        ".git/refs", ".git/refs/heads"}
    assert {path for root, path, _ in entries if root == "home"} >= {"seed", "seed/bin/prepare-env", "seed/wheels/a.whl"}
    for canary in (b"CANARY_SOURCE_1", b"CANARY_REAL_GIT", b"CANARY_GIT_OBJECT", b"src/app.py"):
        assert canary not in launcher.import_bytes
    assert b"ref: refs/heads/main\\n" not in launcher.import_bytes  # data travels raw, the path list is JSON
    assert b"ref: refs/heads/main\n" in launcher.import_bytes


def test_a_worktree_without_ignore_rules_or_requirements_sends_only_the_stand_in(world, launch, capfdbinary):
    project, home = world.worktree()
    (project / ".gitignore").unlink()
    subprocess.run(["rm", "-rf", str(project / "tests")], check=True)
    launcher = launch()
    status, _ = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == 0 and not (project / ".venv").exists()
    assert {path for root, path, _ in decoded(launcher.import_bytes) if root == "project"} == {
        ".git", ".git/HEAD", ".git/config", ".git/objects", ".git/refs", ".git/refs/heads"}


def make_exist(kind):
    def build(project):
        target = project / ".venv"
        {"dir": target.mkdir, "file": lambda: target.write_text("x"), "link": lambda: target.symlink_to("src"),
         "partial-dir": (project / ".venv.partial-verify").mkdir,
         "partial-link": lambda: (project / ".venv.partial-verify").symlink_to("src"),
         "partial-file": lambda: (project / ".venv.partial-verify").write_text("x")}[kind]()
    return build


def link_tests(project):
    subprocess.run(["rm", "-rf", str(project / "tests")], check=True)
    (project / "tests").symlink_to("src")


def link_requirements(project):
    (project / "tests" / "requirements.txt").unlink()
    (project / "tests" / "requirements.txt").symlink_to("../src/app.py")


def link_gitignore(project):
    (project / ".gitignore").unlink()
    (project / ".gitignore").symlink_to("src/app.py")


def requirements_is_a_directory(project):
    (project / "tests" / "requirements.txt").unlink()
    (project / "tests" / "requirements.txt").mkdir()


def hard_linked_gitignore(project):
    os.link(project / ".gitignore", project / "src" / "ignore-copy")


def huge_gitignore(project):
    (project / ".gitignore").write_bytes(b"x" * (client.FILE_CAP + 1))


@pytest.mark.parametrize("prepare", [make_exist(kind) for kind in ("dir", "file", "link", "partial-dir", "partial-link",
                                                                    "partial-file")] +
                         [link_tests, link_requirements, link_gitignore, requirements_is_a_directory,
                          hard_linked_gitignore, huge_gitignore],
                         ids=["venv-dir", "venv-file", "venv-link", "partial-dir", "partial-link", "partial-file",
                              "tests-link", "requirements-link", "gitignore-link", "requirements-dir", "gitignore-hard-link",
                              "gitignore-huge"])
def test_a_worktree_with_a_leftover_or_a_link_is_refused_before_any_connection(world, launch, capfdbinary, prepare):
    project, home = world.worktree()
    prepare(project)
    before_project, before_home = snap(project), snap(home)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and launcher.connections == 0
    assert snap(project) == before_project and snap(home) == before_home


@pytest.mark.parametrize("which", ["run", "label"])
def test_a_linked_run_or_label_directory_is_refused_before_any_connection(world, launch, capfdbinary, which):
    project, home = world.worktree()
    outside = world.tmp / "outside"
    if which == "label":
        project.rename(outside)
        project.symlink_to(outside)
    else:
        project.parent.rename(outside)
        project.parent.symlink_to(outside)
    launcher = launch()
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and launcher.connections == 0
    assert not (outside / "main" / ".venv").exists() and not (outside / ".venv").exists()


def venv(project, extra=None):
    """A valid small `.venv`, then `extra(project)`."""
    (project / ".venv" / "bin").mkdir(parents=True)
    write(project / ".venv" / "bin" / "tool", "t", 0o755)
    if extra:
        extra(project)
    return 0


def outside_change(name):
    def command(project, home):
        venv(project)
        {"new-source": lambda: write(project / "src" / "new.py", "x"),
                "edit-source-in-stand-in": lambda: write(project / ".gitignore", "changed\n"),
                "delete-requirements": lambda: (project / "tests" / "requirements.txt").unlink(),
                "delete-git-head": lambda: (project / ".git" / "HEAD").unlink(),
                "new-git-entry": lambda: write(project / ".git" / "extra", "x"),
                "touch-ignore-time": lambda: os.utime(project / ".gitignore", ns=(5, 5)),
                "mode-change": lambda: (project / ".gitignore").chmod(0o600),
                "venv-as-file": lambda: (subprocess.run(["rm", "-rf", str(project / ".venv")]), write(project / ".venv", "x")),
                "venv-as-link": lambda: (subprocess.run(["rm", "-rf", str(project / ".venv")]),
                                         (project / ".venv").symlink_to("src")),
                }[name]()
        return 0
    return command


def link_change(target, name="bad"):
    def command(project, home):
        venv(project, lambda p: (p / ".venv" / name).symlink_to(target))
        return 0
    return command


def chain_leaving(project, home):
    venv(project, lambda p: ((p / ".venv" / "a").symlink_to("b"), (p / ".venv" / "b").symlink_to("c"),
                             (p / ".venv" / "c").symlink_to("/etc/passwd")))
    return 0


def chain_to_parent(project, home):
    venv(project, lambda p: ((p / ".venv" / "a").symlink_to("b"), (p / ".venv" / "b").symlink_to("..")))
    return 0


def hard_link_in_venv(project, home):
    venv(project, lambda p: os.link(p / ".venv" / "bin" / "tool", p / ".venv" / "bin" / "tool2"))
    return 0


def fifo_in_venv(project, home):
    venv(project, lambda p: os.mkfifo(p / ".venv" / "pipe"))
    return 0


CASES = {
    **{name: outside_change(name) for name in ("new-source", "edit-source-in-stand-in", "delete-requirements",
                                              "delete-git-head", "new-git-entry", "touch-ignore-time", "mode-change",
                                              "venv-as-file", "venv-as-link")},
    "link-to-dot-dot": link_change(".."), "link-to-dot": link_change("."), "link-outside": link_change("/etc/passwd"),
    "link-into-subdirectory": link_change("bin/tool"), "link-to-parent-name": link_change("../src/app.py"),
    "link-to-other-interpreter": link_change("/usr/bin/python3.12"), "link-chain-leaving": chain_leaving,
    "link-chain-to-dot-dot": chain_to_parent, "hard-link": hard_link_in_venv, "fifo": fifo_in_venv,
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_preparation_writes_elsewhere_the_runner_fails_and_the_worktree_is_unchanged(world, launch, capfdbinary, name):
    project, home = world.worktree()
    before_project, before_home = snap(project), snap(home)
    launch(CASES[name])
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1
    assert snap(project) == before_project and snap(home) == before_home


@pytest.mark.parametrize("status_code, expected", [(0, RUNNER_FAILED), (5, 5), (197, 1)])
def test_a_refused_worktree_export_returns_a_non_zero_status_and_197_for_zero(world, launch, capfdbinary, status_code,
                                                                              expected):
    project, home = world.worktree()
    before_project, before_home = snap(project), snap(home)

    def command(stage_project, stage_home):
        venv(stage_project, lambda p: os.mkfifo(p / ".venv" / "pipe"))
        return status_code
    launch(command)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == expected and "fifo" in reasons(out)[0]
    assert snap(project) == before_project and snap(home) == before_home


def test_a_valid_link_and_an_interpreter_link_are_accepted(world, launch, capfdbinary):
    project, home = world.worktree()

    def command(stage_project, stage_home):
        venv(stage_project, lambda p: ((p / ".venv" / "bin" / "python").symlink_to("tool"),
                                       (p / ".venv" / "bin" / "py").symlink_to(INTERPRETER)))
        return 0
    launch(command)
    status, _ = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == 0 and os.readlink(project / ".venv" / "bin" / "py") == INTERPRETER


def test_link_allowed_names_one_entry_of_its_own_directory_or_an_interpreter():
    allowed = ("/usr/bin/python3.11",)
    assert client.link_allowed("python3", allowed) and client.link_allowed("/usr/bin/python3.11", allowed)
    for bad in ("", ".", "..", "a/b", "../x", "/usr/bin/python3.12", "/etc/passwd"):
        assert not client.link_allowed(bad, allowed)


# --- publication ---

def test_publication_races(world, launch, capfdbinary, monkeypatch):
    """Each swap is triggered from a hook on the exact system call, and the hook must have fired."""
    import errno
    canary = world.tmp / "canary"
    write(canary / "keep", "canary")
    fired = []

    # 1. .venv.partial-verify replaced by a symlink between mkdir and open
    project, home = world.worktree()
    before_canary, before_home = snap(canary), snap(home)
    real_open = os.open

    def open_hook(path, flags, *args, **kwargs):
        if path == client.PARTIAL and kwargs.get("dir_fd") is not None and not fired:
            fired.append("open")
            os.rmdir(project / client.PARTIAL)
            os.symlink(canary, project / client.PARTIAL)
        return real_open(path, flags, *args, **kwargs)
    launch(lambda p, h: venv(p))
    monkeypatch.setattr(os, "open", open_hook)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired == ["open"] and status == RUNNER_FAILED and len(reasons(out)) == 1
    assert snap(canary) == before_canary and not (project / ".venv").exists() and snap(home) == before_home

    # 2. renameat2 answering ENOSYS or EINVAL: no .venv, and no other rename of the directory
    for number in (errno.ENOSYS, errno.EINVAL):
        subprocess.run(["rm", "-rf", str(world.worktrees / "run1"), str(world.scratch / "tld-worktree-seed-k3j4")], check=True)
        project, home = world.worktree()
        renames, called = [], []
        real_rename = os.rename

        def rename_spy(src, dst, *args, **kwargs):
            renames.append((src, dst))
            return real_rename(src, dst, *args, **kwargs)

        def refuse(old_fd, old, new_fd, new, number=number):
            called.append((old, new))
            raise OSError(number, os.strerror(number))
        launch(lambda p, h: venv(p))
        monkeypatch.setattr(os, "rename", rename_spy)
        monkeypatch.setattr(client, "_renameat2", refuse)
        status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
        monkeypatch.undo()
        assert called == [(client.PARTIAL, client.VENV)], number
        assert status == RUNNER_FAILED and len(reasons(out)) == 1 and not (project / ".venv").exists(), number
        assert not any(client.VENV in (src, dst) or client.PARTIAL in (src, dst) for src, dst in renames), number
        assert not os.path.lexists(project / client.PARTIAL), number   # a failed publication leaves no partial

    # 3. an empty .venv created just before publication survives and the run fails
    subprocess.run(["rm", "-rf", str(world.worktrees / "run1"), str(world.scratch / "tld-worktree-seed-k3j4")], check=True)
    project, home = world.worktree()
    real_rename2, fired3 = client._renameat2, []

    def appear(old_fd, old, new_fd, new):
        fired3.append(1)
        os.mkdir(project / ".venv")
        return real_rename2(old_fd, old, new_fd, new)
    launch(lambda p, h: venv(p))
    monkeypatch.setattr(client, "_renameat2", appear)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired3 == [1] and status == RUNNER_FAILED and len(reasons(out)) == 1
    assert (project / ".venv").is_dir() and os.listdir(project / ".venv") == []
    assert not os.path.lexists(project / client.PARTIAL)


def _impostor(path, mode=0o700, content=True):
    """Put another directory at `path` (made by the same user, as the worker could)."""
    path.mkdir(mode)
    path.chmod(mode)
    if content:
        write(path / "planted", "impostor")


def _replace_after_mkdir(project, mode, content):
    """An `os.open` hook: the partial directory is replaced by another one right before the client opens it."""
    real_open, fired = os.open, []

    def hook(path, flags, *args, **kwargs):
        if path == client.PARTIAL and kwargs.get("dir_fd") is not None and not fired:
            fired.append(1)
            os.rmdir(project / client.PARTIAL)
            _impostor(project / client.PARTIAL, mode, content)
        return real_open(path, flags, *args, **kwargs)
    return hook, fired


@pytest.mark.parametrize("mode,content", [(0o755, False), (0o700, True), (0o1700, False)],
                         ids=["wider-mode", "not-empty", "sticky"])
def test_a_partial_directory_replaced_between_mkdir_and_open_is_refused_and_left_alone(world, launch, capfdbinary,
                                                                                        monkeypatch, mode, content):
    project, home = world.worktree()
    launch(lambda p, h: venv(p))
    hook, fired = _replace_after_mkdir(project, mode, content)
    monkeypatch.setattr(os, "open", hook)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired == [1] and status == RUNNER_FAILED and reasons(out) == [f"worktree: {client.PARTIAL} is not the "
                                                                         "directory this run created"]
    partial = project / client.PARTIAL
    assert stat.S_IMODE(partial.stat().st_mode) == mode & 0o7777       # never touched: not verified as ours
    assert (partial / "planted").exists() == content and not (project / ".venv").exists()


def test_a_partial_directory_swapped_after_open_is_refused_by_identity(world, launch, capfdbinary, monkeypatch):
    """The name leads elsewhere once the directory is open: the opened directory is not the one at the name."""
    project, home = world.worktree()
    launch(lambda p, h: venv(p))
    real_fstat, fired = os.fstat, []

    def fstat_hook(fd):
        info = real_fstat(fd)
        if not fired and stat.S_ISDIR(info.st_mode) and os.path.lexists(project / client.PARTIAL):
            fired.append(1)
            os.rename(project / client.PARTIAL, project / "moved")
            _impostor(project / client.PARTIAL, 0o700, content=False)
        return info
    monkeypatch.setattr(client.os, "fstat", fstat_hook)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired == [1] and status == RUNNER_FAILED and reasons(out) == [f"worktree: {client.PARTIAL} was replaced"]
    assert (project / client.PARTIAL).is_dir() and not (project / ".venv").exists()


def test_a_partial_directory_replaced_before_publication_is_not_published_or_removed(world, launch, capfdbinary,
                                                                                     monkeypatch):
    project, home = world.worktree()
    launch(lambda p, h: venv(p))
    real_apply, fired = client.tree.apply, []

    def apply_hook(*args, **kwargs):
        result = real_apply(*args, **kwargs)
        fired.append(1)
        os.rename(project / client.PARTIAL, project / "ours")
        _impostor(project / client.PARTIAL)
        return result
    monkeypatch.setattr(client.tree, "apply", apply_hook)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired == [1] and status == RUNNER_FAILED
    assert reasons(out) == [f"worktree: {client.PARTIAL} was replaced before publication"]
    assert not (project / ".venv").exists()
    assert (project / client.PARTIAL / "planted").read_text() == "impostor"     # the impostor is left alone
    assert os.listdir(project / "ours") == []                                  # ours is emptied by descriptor


def test_a_venv_swapped_right_after_publication_is_a_runner_failure_and_left_alone(world, launch, capfdbinary,
                                                                                  monkeypatch):
    project, home = world.worktree()
    launch(lambda p, h: venv(p))
    real_rename, fired = client._renameat2, []

    def publish_then_swap(old_fd, old, new_fd, new):
        real_rename(old_fd, old, new_fd, new)
        fired.append(1)
        os.rename(project / client.VENV, project / "ours")
        _impostor(project / client.VENV)
    monkeypatch.setattr(client, "_renameat2", publish_then_swap)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert fired == [1] and status == RUNNER_FAILED
    assert reasons(out) == [f"worktree: the published {client.VENV} is not the directory this run wrote"]
    assert (project / client.VENV / "planted").read_text() == "impostor"
    assert (project / "ours" / "bin" / "tool").exists()                        # what was published stays as it was


@pytest.mark.parametrize("error", [lambda: client.tree.TreeError("deep"), lambda: RecursionError("deep"),
                                   lambda: OSError(5, "io")], ids=["tree-error", "recursion", "os-error"])
def test_cleanup_after_a_failed_publication_survives_any_error_and_keeps_the_first_reason(world, launch, capfdbinary,
                                                                                        monkeypatch, error):
    import errno
    project, home = world.worktree()
    launch(lambda p, h: venv(p))
    calls = []

    def broken_rmtree(*args):
        calls.append(args)
        raise error()

    def refuse(old_fd, old, new_fd, new):
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
    monkeypatch.setattr(client.tree, "_rmtree", broken_rmtree)
    monkeypatch.setattr(client, "_renameat2", refuse)
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    monkeypatch.undo()
    assert calls and status == RUNNER_FAILED
    assert reasons(out) == [f"worktree: {client.VENV} cannot be published (EINVAL)"]
    assert not (project / ".venv").exists()


def test_discard_partial_never_touches_a_directory_that_was_not_verified(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    _impostor(project / client.PARTIAL)
    project_fd = os.open(project, os.O_RDONLY | os.O_DIRECTORY)
    partial_fd = os.open(project / client.PARTIAL, os.O_RDONLY | os.O_DIRECTORY)
    try:
        client._discard_partial(project_fd, partial_fd, None)
        assert (project / client.PARTIAL / "planted").exists()
        other = tmp_path / "other"
        other.mkdir()
        client._discard_partial(project_fd, partial_fd, os.stat(other))     # the descriptor names another directory
        assert (project / client.PARTIAL / "planted").exists()
        client._discard_partial(project_fd, partial_fd, os.fstat(partial_fd))
        assert not (project / client.PARTIAL).exists()
    finally:
        os.close(partial_fd)
        os.close(project_fd)


def test_the_real_renameat2_publishes_without_replacing(tmp_path):
    base = tmp_path / "b"
    (base / "src").mkdir(parents=True)
    (base / "dst").mkdir()
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError) as raised:
            client._renameat2(fd, "src", fd, "dst")
        assert raised.value.errno == 17
        os.rmdir(base / "dst")
        client._renameat2(fd, "src", fd, "dst")
        assert (base / "dst").is_dir() and not (base / "src").exists()
    finally:
        os.close(fd)


def test_sigkill_during_a_large_venv_apply_leaves_no_venv(world, launch):
    project, home = world.worktree()
    before = snap(project)

    def command(stage_project, stage_home):
        (stage_project / ".venv").mkdir()
        for index in range(30):
            write(stage_project / ".venv" / f"f{index}", f"data{index}")
        return 0
    launch(command)
    hook = textwrap.dedent(f"""
        from tld_verify_runner import tree
        calls = []
        real = tree._copy_spooled
        def copy(spool_file, offset, entry, fd):
            calls.append(entry.path)
            if len(calls) == 6:
                partial = {str(project / ".venv.partial-verify")!r}
                if not any(os.listdir(partial)):
                    os._exit(99)       # the test needs a file inside the partial directory first
                os.kill(os.getpid(), signal.SIGKILL)
            return real(spool_file, offset, entry, fd)
        tree._copy_spooled = copy
    """)
    code, _, err = finish(spawn(world, project, home, prepare_argv(project, home), hook))
    assert code == -signal.SIGKILL, err
    assert not (project / ".venv").exists() and any(os.listdir(project / ".venv.partial-verify"))
    after = snap(project)
    assert {path: value for path, value in after.items() if not path.startswith(".venv.partial-verify")} == before


# ============================ signals and the executable ============================

@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_sends_abort_and_the_client_dies_of_it(world, launch, number):
    project, home = world.verify_tree()
    before = snap(world.scratch)
    launcher = launch(fault="hang")
    process = spawn(world, project, home, plain(project, "true"))
    assert launcher.import_done.wait(30)
    process.send_signal(number)
    code, out, err = finish(process)
    assert code == -number, err
    launcher.thread.join(30)
    assert launcher.tail == [wire.ABORT]
    assert snap(world.scratch) == before


def test_sigterm_during_a_tree_apply_ends_the_client_by_the_signal_and_leaves_no_marker(world, launch):
    project, home = world.verify_tree(home_files={"exit-code": "9"})
    launch()
    hook = textwrap.dedent("""
        real = os.rename
        def rename(*args, **kwargs):
            if kwargs.get("src_dir_fd") is not None:
                os.kill(os.getpid(), signal.SIGTERM)
            return real(*args, **kwargs)
        os.rename = rename
    """)
    code, out, err = finish(spawn(world, project, home, marked(project, home, "echo n > new.txt; exit 0"), hook))
    assert code == -signal.SIGTERM, err
    assert not (home / "exit-code").exists()


def test_the_executable_runs_a_call_with_the_configuration_next_to_it(world, launch, tmp_path):
    project, home = world.verify_tree()
    install = tmp_path / "install"
    (install / "bin").mkdir(parents=True)
    os.symlink(RUNNER / "tld_verify_runner", install / "tld_verify_runner")
    (install / "bin" / "tld-verify-runner").write_bytes(BIN.read_bytes())
    (install / "bin" / "tld-verify-runner").chmod(0o755)
    (install / "client.json").write_bytes(world.client_json.read_bytes())
    launch()
    process = subprocess.Popen([sys.executable, "-I", str(install / "bin" / "tld-verify-runner"),
                                *args_for(project, home, marked(project, home, "echo hi; echo x > c.txt; exit 3"))],
                               env=env_for(home), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    code, out, err = finish(process)
    assert (code, out) == (3, b"hi\n") and err == "" and (project / "c.txt").read_bytes() == b"x\n"


def test_the_executable_has_the_documented_shape():
    text = BIN.read_text()
    assert text.splitlines()[0] == "#!/usr/bin/env -S python3 -I"
    assert stat.S_IMODE(BIN.stat().st_mode) == 0o755
    assert "client.json" in text


@pytest.mark.parametrize("broken", ["import", "config", "missing"])
def test_a_failing_import_or_configuration_in_the_executable_is_197(world, tmp_path, broken):
    install = tmp_path / "install"
    (install / "bin").mkdir(parents=True)
    (install / "bin" / "tld-verify-runner").write_bytes(BIN.read_bytes())
    if broken != "import":
        os.symlink(RUNNER / "tld_verify_runner", install / "tld_verify_runner")
    if broken == "config":
        (install / "client.json").write_text("{}")
    process = subprocess.run([sys.executable, "-I", str(install / "bin" / "tld-verify-runner"), "worker-verify"],
                             capture_output=True, timeout=60)
    assert process.returncode == RUNNER_FAILED
    assert len([line for line in process.stderr.decode().splitlines() if line.startswith(PREFIX)]) == 1
    assert b"Traceback" not in process.stderr


# --- findings of the security review ---

def test_the_result_may_not_use_the_name_apply_gets_as_its_marker(world, launch, capfdbinary):
    project, home = world.worktree()
    before = snap(project)
    launch(lambda p, h: venv(p, lambda q: write(q / ".venv" / client.NO_MARKER[1], "x")))
    status, out = invoke(world, capfdbinary, project, home, prepare_argv(project, home))
    assert status == RUNNER_FAILED and len(reasons(out)) == 1 and snap(project) == before


def test_a_refused_export_with_a_status_fails_when_the_old_marker_cannot_be_removed(world, launch, capfdbinary, monkeypatch):
    project, home = world.verify_tree(home_files={"exit-code": "3"})
    launch()
    monkeypatch.setattr(tree, "_remove_if_present", lambda *args: None)
    status, out = invoke(world, capfdbinary, project, home,
                         ["/bin/sh", "-c", 'cd "$1"; ln a.txt hard.txt; exit 3', "x", str(project)])
    assert status == RUNNER_FAILED and reasons(out) == ["an old exit marker cannot be removed"]


def test_the_reason_starts_on_its_own_line_after_unterminated_stderr(world, launch, capfdbinary):
    project, home = world.verify_tree()
    launch()
    status, out = invoke(world, capfdbinary, project, home, plain(project, "printf partial >&2; ln a.txt h"))
    assert status == RUNNER_FAILED and out.err.startswith(b"partial\n" + PREFIX.encode())


def test_a_failing_output_stream_still_ends_the_executable_with_197(world, launch, tmp_path):
    project, home = world.verify_tree()
    launch()
    install = tmp_path / "install"
    (install / "bin").mkdir(parents=True)
    os.symlink(RUNNER / "tld_verify_runner", install / "tld_verify_runner")
    (install / "bin" / "tld-verify-runner").write_bytes(BIN.read_bytes())
    (install / "client.json").write_bytes(world.client_json.read_bytes())
    with open("/dev/full", "wb") as full:
        process = subprocess.run([sys.executable, "-I", str(install / "bin" / "tld-verify-runner"),
                                  *args_for(project, home, plain(project, "echo out"))], env=env_for(home), stdout=full,
                                 stderr=subprocess.PIPE, timeout=60)
    assert process.returncode == RUNNER_FAILED
