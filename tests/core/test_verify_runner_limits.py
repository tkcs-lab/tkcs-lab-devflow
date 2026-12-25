"""The verify runner's limits, cleanup after faults and peer authentication against a real Docker daemon (plan 153,
phase p6b-docker-limits). The call shapes and the confinement seen from inside are the tests of p6
(`test_verify_runner_docker.py`).

Skipped unless `VERIFY_RUNNER_IMAGE` names the verifier image of `tests/fixtures/verify-runner`; fails instead when
`VERIFY_RUNNER_REQUIRED=1` (the CI job). The slice is the shipped `systemd/tldverify.slice`. Faults are produced with
a Unix-socket proxy between the Docker CLI and the daemon (a request is held and released later) and with the real
`bin/tld-verify-launcher` code, started as a subprocess through the test-only wrapper
`tests/verify_runner_launcher_wrapper.py`.
"""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import inspect
import json
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import verify_runner_docker_support as support
import verify_runner_support as base
from conftest import ROOT
from tld_verify_runner import config as config_module

RUNNER = ROOT / "deploy" / "verify-runner"
WRAPPER = ROOT / "tests" / "verify_runner_launcher_wrapper.py"
SHIPPED_SLICE = RUNNER / "systemd" / "tldverify.slice"
EXAMPLE = json.loads((RUNNER / "config" / "launcher.example.json").read_text())
SLICE_DIR = Path("/sys/fs/cgroup") / support.SLICE
MIB = 1024 * 1024
DOCKER_SOCKET = "/var/run/docker.sock"
EXPECTED_SLICE = {
    "cpu.max": f"{EXAMPLE['unit']['cpus'] * 100000} 100000",
    "memory.max": str(EXAMPLE["unit"]["memory_bytes"]),
    "memory.swap.max": "0",
    "pids.max": str(EXAMPLE["unit"]["processes"]),
}
# Test timings: the deadline of a call is `seconds + 10` s (launcher), the in-container timeout `seconds + 30` s.
SHORT = 5
CALL = 12          # the timeout of one Docker call of a launcher in the proxy tests (the engine's own is 30 s)
BOUND = 90


@pytest.fixture(scope="module")
def host():
    # these tests stop and remove the slice unit and reconcile away every `tvr-` object: never on a host that has the
    # runner installed (the shipped slice is the file that install.sh puts at this very path)
    for installed in (support.SLICE_PATH, Path("/etc/tld-verify-runner"), Path("/usr/local/lib/tld-verify-runner")):
        if os.path.lexists(installed):
            support.unavailable(f"{installed} exists: this is not a throwaway host")
    with pytest.MonkeyPatch.context() as patch:
        # the slice of these tests is the shipped unit file, not the stand-in of the p6 module
        patch.setattr(support, "SLICE_UNIT", SHIPPED_SLICE.read_text())
        found = support.Host()
    try:
        yield found
    finally:
        found.close()


# -- small helpers --------------------------------------------------------------------------------------------------


def text(done) -> str:
    return done.stdout.decode(errors="replace") + done.stderr.decode(errors="replace")


def wait_for(predicate, timeout: float = BOUND, interval: float = 0.2, what: str = "the condition"):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(interval)


def names(*args: str) -> list[str]:
    return support.docker(*args).stdout.split()


def running() -> list[str]:
    return names("ps", "--format", "{{.Names}}", "--filter", "name=tvr-")


def snapshot(root: Path) -> dict:
    """Type, mode, size, content hash and link target of everything below `root` (nothing is followed)."""
    found = {}
    for directory, folders, files in os.walk(root):
        for name in sorted(folders + files):
            path = Path(directory) / name
            info = path.lstat()
            entry = [stat.S_IFMT(info.st_mode), info.st_mode & 0o7777]
            if stat.S_ISREG(info.st_mode):
                entry += [info.st_size, hashlib.sha256(path.read_bytes()).hexdigest()]
            elif stat.S_ISLNK(info.st_mode):
                entry.append(os.readlink(path))
            found[str(path.relative_to(root))] = entry
    return found


def new_tree(scratch: Path):
    group = Path(scratch) / f"tld-verify-{os.urandom(4).hex()}"
    project, home = group / "project", group / "runtime"
    project.mkdir(parents=True)
    home.mkdir(mode=0o700)
    return SimpleNamespace(group=group, project=project, home=home)


def client_environment(host, home: Path, seconds: int = support.SECONDS) -> dict[str, str]:
    env = dict(host.env(home))
    env["TLD_WORKER_LIMITS"] = json.dumps({**base.LIMITS, "seconds": seconds})
    return env


def client_command(runner, tree, argv: list[str]) -> list[str]:
    return [str(runner), "worker-verify", str(tree.project), str(tree.home), "-", "-", "--", *argv]


def client_call(host, runner, tree, argv, *, seconds: int = support.SECONDS, timeout: int = 900):
    return subprocess.run(client_command(runner, tree, argv), cwd=tree.home, capture_output=True, timeout=timeout,
                          env=client_environment(host, tree.home, seconds))


def call(host, argv, *, seconds: int = support.SECONDS, tree=None, timeout: int = 900):
    """A call through the launcher thread of the module host; nothing of the runner may be left afterwards."""
    tree = tree or host.verify_tree()
    done = client_call(host, host.runner, tree, argv, seconds=seconds, timeout=timeout)
    assert host.thread.error is None, f"the launcher thread ended: {host.thread.error!r}"
    wait_for(lambda: support.leftovers() == [], 30, what="the removal of every container and volume")
    return done, tree


def next_call_succeeds(host):
    done, _ = call(host, ["/bin/sh", "-c", "echo next"])
    assert (done.returncode, done.stdout) == (0, b"next\n"), text(done)


class Background:
    """A client call that runs while the test looks at the daemon; its output is collected by threads."""

    def __init__(self, host, argv, *, seconds: int = support.SECONDS, runner=None, tree=None) -> None:
        self.tree = tree or host.verify_tree()
        self.out, self.err = bytearray(), bytearray()
        self.process = subprocess.Popen(client_command(runner or host.runner, self.tree, argv), cwd=self.tree.home,
                                        env=client_environment(host, self.tree.home, seconds),
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.threads = [threading.Thread(target=self._pump, args=(stream, sink), daemon=True)
                        for stream, sink in ((self.process.stdout, self.out), (self.process.stderr, self.err))]
        for thread in self.threads:
            thread.start()

    @staticmethod
    def _pump(stream, sink) -> None:
        while chunk := stream.read1(65536):
            sink.extend(chunk)

    def finish(self, timeout: float = BOUND):
        try:
            self.process.wait(timeout=timeout)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            for thread in self.threads:
                thread.join(timeout=5)
        return SimpleNamespace(returncode=self.process.returncode, stdout=bytes(self.out), stderr=bytes(self.err))


# -- the slice ------------------------------------------------------------------------------------------------------


def slice_limits() -> dict[str, str]:
    return {name: (SLICE_DIR / name).read_text().strip() for name in EXPECTED_SLICE}


def counters(name: str = "memory.events") -> dict[str, int]:
    return {key: int(value) for key, value in (line.split() for line in (SLICE_DIR / name).read_text().splitlines())}


def container_cgroup(name: str) -> str:
    pid = support.docker("inspect", "--format", "{{.State.Pid}}", name).stdout.strip()
    lines = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    return [line[3:] for line in lines if line.startswith("0::")][0]


def test_the_shipped_slice_unit_is_the_live_slice_with_the_unit_of_the_example_configuration(host):
    assert support.SLICE_PATH.read_text() == SHIPPED_SLICE.read_text()
    assert slice_limits() == EXPECTED_SLICE
    assert host.engine.preflight() == []


def test_the_holder_and_the_command_run_below_the_slice(host):
    job = Background(host, ["/bin/sh", "-c", "echo up; sleep 600"])
    try:
        wait_for(lambda: b"up" in job.out, what="the command")
        containers = running()
        assert any(name.endswith("-hold") for name in containers) and any(name.endswith("-run") for name in containers)
        for name in containers:
            path = container_cgroup(name)
            assert path.startswith(f"/{support.SLICE}/"), f"{name} runs in {path}"
        assert slice_limits() == EXPECTED_SLICE
    finally:
        job.process.kill()
        job.finish()
    wait_for(lambda: support.leftovers() == [], what="the cleanup")


def run_with_a_damaged_slice(host, damage, restore):
    """The slice differs from the configuration: the job is refused with 197 and nothing is left."""
    try:
        damage()
        done, tree = call(host, ["/bin/sh", "-c", "echo must-not-run > ran.txt"])
    finally:
        restore()
    assert done.returncode == 197, text(done)
    assert b"tld-verify-runner:" in done.stderr and b"must-not-run" not in done.stdout
    assert not (tree.project / "ran.txt").exists()
    assert slice_limits() == EXPECTED_SLICE


def test_a_changed_slice_limit_refuses_the_job(host):
    def damage():
        support._sudo("systemctl", "set-property", "--runtime", support.SLICE, "MemoryMax=1G")
        assert (SLICE_DIR / "memory.max").read_text().strip() == str(1024**3)

    def restore():
        support._sudo("systemctl", "revert", support.SLICE)
        support._sudo("systemctl", "set-property", "--runtime", support.SLICE, "MemoryMax=2G")
        support._sudo("systemctl", "revert", support.SLICE)
        wait_for(lambda: (SLICE_DIR / "memory.max").read_text().strip() == EXPECTED_SLICE["memory.max"], 30,
                 what="the restored limit")

    run_with_a_damaged_slice(host, damage, restore)
    next_call_succeeds(host)


def test_a_removed_slice_unit_refuses_the_job(host):
    def damage():
        support._sudo("systemctl", "stop", support.SLICE)
        support._sudo("rm", "-f", str(support.SLICE_PATH))
        support._sudo("systemctl", "daemon-reload")

    def restore():
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(support, "SLICE_UNIT", SHIPPED_SLICE.read_text())
            support.install_slice()
        wait_for(lambda: SLICE_DIR.is_dir() and slice_limits() == EXPECTED_SLICE, 30, what="the restored slice")

    run_with_a_damaged_slice(host, damage, restore)
    next_call_succeeds(host)


# -- limits ---------------------------------------------------------------------------------------------------------

ALLOCATE = "import sys; data = b'x' * (int(sys.argv[1]) * 1048576); print('allocated', len(data) // 1048576)"
FILL = r"""
import errno, json, os, sys
MIB = 1 << 20
block = b"x" * MIB
dirs = sys.argv[1:]
fds = {d: os.open(os.path.join(d, "fill"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600) for d in dirs}
written = dict.fromkeys(dirs, 0)
refused = set()
for size in (MIB, 4096):
    open_dirs = set(dirs)
    while open_dirs:
        for d in sorted(open_dirs):
            try:
                n = os.write(fds[d], block[:size])
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                refused.add(d)
                n = 0
            written[d] += n
            if n < size:
                open_dirs.discard(d)
for d in dirs:
    os.close(fds[d])
    os.unlink(os.path.join(d, "fill"))
print(json.dumps({"written": written, "refused": sorted(refused), "total": sum(written.values())}))
"""
FORK = r"""
import errno, os, signal, time
children = []
try:
    while len(children) < 200:
        pid = os.fork()
        if pid == 0:
            time.sleep(60)
            os._exit(0)
        children.append(pid)
    reason = "NONE"
except OSError as error:
    reason = errno.errorcode[error.errno]
for pid in children:
    os.kill(pid, signal.SIGKILL)
for pid in children:
    os.waitpid(pid, 0)
print(len(children), reason)
"""


def write_ballast(path: Path, size: int) -> None:
    chunk = b"\0" * MIB
    with open(path, "wb") as out:
        for _ in range(size // MIB):
            out.write(chunk)


def test_holder_memory_counts_in_the_unit(host):
    big = 1800
    # an empty import: the same allocation fits below the unit
    done, _ = call(host, ["python", "-I", "-c", ALLOCATE, str(big)])
    assert (done.returncode, done.stdout) == (0, f"allocated {big}\n".encode()), text(done)
    # about 400 MiB imported: the tmpfs pages are charged to the holder, so the unit has less left for the command
    tree = host.verify_tree()
    write_ballast(tree.project / "ballast", 400 * MIB)
    before = counters()
    done, _ = call(host, ["python", "-I", "-c", ALLOCATE, str(big)], tree=tree)
    after = counters()
    assert done.returncode not in (0, 197), text(done)            # the command was killed; the holder still exported
    assert after["oom_kill"] > before["oom_kill"], (before, after)
    assert after["max"] > before["max"]
    assert (tree.project / "ballast").stat().st_size == 400 * MIB
    next_call_succeeds(host)


def test_the_command_cannot_reach_the_task_limit_because_the_holders_tasks_count_too(host):
    done, _ = call(host, ["python", "-I", "-c", FORK])
    assert done.returncode == 0, text(done)
    forked, reason = done.stdout.split()
    # 64 tasks in the unit, minus the holder's `timeout` and interpreter, the command's init, `timeout` and interpreter
    assert reason == b"EAGAIN" and 20 < int(forked) <= 64 - 2 - 3, done.stdout
    assert counters("pids.events").get("max", 0) >= 1
    next_call_succeeds(host)


def test_writes_split_over_home_project_tmp_and_shm_fail_with_enospc_at_the_scratch_limit(host):
    tree = host.verify_tree()
    targets = [str(tree.home), str(tree.project), "/tmp", "/dev/shm"]
    done, _ = call(host, ["python", "-I", "-c", FILL, *targets], tree=tree)
    assert done.returncode == 0, text(done)
    report = json.loads(done.stdout)
    scratch = base.LIMITS["scratch_bytes"]
    assert report["total"] <= scratch, report
    assert report["total"] >= scratch - 8 * MIB, report            # and it succeeds just under it
    assert sorted(report["refused"]) == sorted(targets), report     # every directory ended with ENOSPC
    assert not (tree.project / "fill").exists()
    next_call_succeeds(host)


def test_a_sleeping_command_is_gone_by_the_deadline(host):
    started = time.monotonic()
    done, _ = call(host, ["/bin/sleep", "600"], seconds=SHORT)
    assert done.returncode == 197 and b"tld-verify-runner:" in done.stderr, text(done)
    assert time.monotonic() - started < SHORT + 10 + 40
    assert support.leftovers() == []
    next_call_succeeds(host)


def test_a_fork_loop_is_gone_by_the_deadline(host):
    loop = "import os, time\nwhile True:\n    try:\n        os.fork() or time.sleep(600)\n    except OSError:\n        time.sleep(0.05)\n"
    started = time.monotonic()
    done, _ = call(host, ["python", "-I", "-c", loop], seconds=SHORT)
    assert done.returncode == 197 and b"tld-verify-runner:" in done.stderr, text(done)
    assert time.monotonic() - started < SHORT + 10 + 40
    assert support.leftovers() == []
    next_call_succeeds(host)


REWRITER = r"""
import os, sys, time
project, home = sys.argv[1:3]
if os.fork() == 0:
    os.setsid()
    n = 0
    while True:
        n += 1
        for path in (os.path.join(project, "rewrite.txt"), os.path.join(home, "rewrite.txt")):
            with open(path, "w") as out:
                out.write(f"{n}\n")
        time.sleep(0.005)
time.sleep(1)
"""


def test_a_setsid_child_that_keeps_rewriting_files_cannot_change_the_export(host):
    tree = host.verify_tree()
    done, _ = call(host, ["python", "-I", "-c", REWRITER, str(tree.project), str(tree.home)], tree=tree)
    assert done.returncode == 0, text(done)
    seen = {name: (path / "rewrite.txt").read_text() for name, path in (("project", tree.project), ("home", tree.home))}
    assert all(re.fullmatch(r"[0-9]+\n", value) for value in seen.values()), seen
    time.sleep(2)
    assert seen == {name: (path / "rewrite.txt").read_text() for name, path in
                    (("project", tree.project), ("home", tree.home))}
    assert support.leftovers() == []


# -- the caller disappears --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL], ids=["cancel", "client-kill"])
def test_a_cancelled_or_killed_client_leaves_nothing_behind(host, sig):
    job = Background(host, ["/bin/sh", "-c", "sleep 600 & echo up; wait"])
    try:
        wait_for(lambda: b"up" in job.out, what="the command and its child")
        wait_for(lambda: any(n.endswith("-hold") for n in running()) and any(n.endswith("-run") for n in running()),
                 what="the holder and the command container")
        assert any(volume.startswith("tvr-") for volume in names("volume", "ls", "--format", "{{.Name}}"))
        job.process.send_signal(sig)
        result = job.finish(30)
    finally:
        job.process.kill()
    assert result.returncode == -sig, text(result)
    wait_for(lambda: support.leftovers() == [], BOUND, what="the removal of the holder, the command and the volume")
    assert host.thread.error is None
    next_call_succeeds(host)


# -- a Docker daemon whose requests can be held --------------------------------------------------------------------


class Hold:
    """One request that the proxy keeps until `release()`: the Nth one whose `METHOD target` matches the pattern."""

    def __init__(self, pattern: str, nth: int = 1) -> None:
        self.pattern, self.nth, self.count = re.compile(pattern), nth, 0
        self.held, self.forwarded, self.answered = threading.Event(), threading.Event(), threading.Event()
        self._release = threading.Event()
        self.request: str | None = None
        self.status: str | None = None
        self.released_at: float | None = None
        self.forwarded_at: float | None = None

    def takes(self, line: str) -> bool:
        if self.held.is_set() or not self.pattern.search(line):
            return False
        self.count += 1
        return self.count == self.nth

    def release(self) -> None:
        self.released_at = time.monotonic()
        self._release.set()

    def wait_answer(self, timeout: float = 30) -> str:
        assert self.answered.wait(timeout), "the daemon did not answer the released request"
        return self.status


def _request_end(buffer: bytes) -> int:
    return buffer.find(b"\r\n\r\n")


class Proxy:
    """A Unix socket that relays the Docker CLI's HTTP requests to the daemon and can keep one request back."""

    def __init__(self, directory: Path) -> None:
        self.path = str(directory / "docker-proxy.sock")
        host = os.environ.get("DOCKER_HOST", "")
        self.upstream = host[len("unix://"):] if host.startswith("unix://") else DOCKER_SOCKET
        self.hold: Hold | None = None
        self.stopped = False
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(64)
        self.server.settimeout(0.2)
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"unix://{self.path}"

    def arm(self, hold: Hold) -> Hold:
        self.hold = hold
        return hold

    def close(self) -> None:
        self.stopped = True
        if self.hold is not None:
            self.hold.release()
        self.server.close()

    def _accept(self) -> None:
        while not self.stopped:
            try:
                client, _ = self.server.accept()
            except OSError:
                continue
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        waiting: list[Hold] = []
        try:
            upstream.connect(self.upstream)
        except OSError:
            client.close()
            return
        threading.Thread(target=self._down, args=(upstream, client, waiting), daemon=True).start()
        buffer = b""
        try:
            while True:
                end = _request_end(buffer)
                while end < 0:
                    chunk = client.recv(65536)
                    if not chunk:
                        # no half-close towards the daemon: it takes a closed request stream for a client that is
                        # gone and cancels the request (status 499), which a held request must not suffer
                        return
                    buffer += chunk
                    end = _request_end(buffer)
                head = buffer[:end + 4].decode("latin-1")
                lowered = head.lower()
                size = 0
                if "transfer-encoding: chunked" in lowered:
                    while not buffer.endswith(b"0\r\n\r\n"):
                        chunk = client.recv(65536)
                        if not chunk:
                            break
                        buffer += chunk
                    total = len(buffer)
                else:
                    found = re.search(r"content-length: *([0-9]+)", lowered)
                    size = int(found.group(1)) if found else 0
                    total = end + 4 + size
                    while len(buffer) < total:
                        chunk = client.recv(65536)
                        if not chunk:
                            break
                        buffer += chunk
                request, buffer = buffer[:total], buffer[total:]
                line = head.split("\r\n", 1)[0]
                hold = self.hold
                if hold is not None and hold.takes(line):
                    hold.request = line
                    hold.held.set()
                    hold._release.wait()
                    waiting.append(hold)
                upstream.sendall(request)
                if waiting and waiting[0].forwarded_at is None:
                    waiting[0].forwarded_at = time.monotonic()
                    waiting[0].forwarded.set()
                if "\r\nupgrade:" in lowered:      # a hijacked connection (attach): from here on only bytes
                    if buffer:
                        upstream.sendall(buffer)
                    while chunk := client.recv(65536):
                        upstream.sendall(chunk)
                    upstream.shutdown(socket.SHUT_WR)
                    return
        except OSError:
            return

    def _down(self, upstream: socket.socket, client: socket.socket, waiting: list[Hold]) -> None:
        open_client = True
        try:
            while chunk := upstream.recv(65536):
                if waiting and not waiting[0].answered.is_set():
                    waiting[0].status = chunk.split(b"\r\n", 1)[0].decode("latin-1")
                    waiting[0].answered.set()
                if open_client:
                    try:
                        client.sendall(chunk)
                    except OSError:
                        open_client = False       # the CLI is gone (killed); the daemon's answer is still recorded
        except OSError:
            pass
        finally:
            for sock in (client, upstream):
                try:
                    sock.close()
                except OSError:
                    pass


class Events:
    """`docker events` over a whole test: what the daemon did to a container is read from here, never polled."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "events.jsonl"
        self.sink = open(self.path, "wb")
        self.process = subprocess.Popen(["docker", "events", "--format", "{{json .}}"], stdout=self.sink,
                                        stderr=subprocess.DEVNULL)
        time.sleep(1.5)

    def read(self) -> list[dict]:
        time.sleep(1)
        found = []
        for line in self.path.read_text().splitlines():
            try:
                found.append(json.loads(line))
            except ValueError:
                pass
        return found

    def actions(self, cid: str) -> list[str]:
        return [item["Action"] for item in self.read() if item.get("Type") == "container"
                and item.get("Actor", {}).get("ID") == cid]

    def close(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=10)
        self.sink.close()


# -- the real launcher as a subprocess --------------------------------------------------------------------------------


def make_client(root: Path, socket_path: str, scratch: str, trees: str, *, copy: bool = False) -> Path:
    """The client as an administrator installs it: the script, the package beside it, `client.json`."""
    directory = root / "client"
    (directory / "bin").mkdir(parents=True)
    runner = directory / "bin" / "tld-verify-runner"
    source = (RUNNER / "bin" / "tld-verify-runner").read_text().splitlines(keepends=True)
    runner.write_text(f"#!{sys.executable} -I\n" + "".join(source[1:]))
    runner.chmod(0o755)
    package = RUNNER / "tld_verify_runner"
    if copy:
        shutil.copytree(package, directory / "tld_verify_runner", ignore=shutil.ignore_patterns("__pycache__"))
    else:
        (directory / "tld_verify_runner").symlink_to(package)
    (directory / "client.json").write_text(json.dumps({"socket": socket_path, "worktree_root": trees,
                                                       "scratch_root": scratch,
                                                       "interpreters": list(support.INTERPRETERS)}))
    return runner


class RealLauncher:
    """`launcher.main` of `bin/tld-verify-launcher` in its own process, its listener inherited on descriptor 3 with
    LISTEN_FDS=1, through the test-only wrapper. The listener belongs to the test, so a restarted launcher serves the
    same socket and a client that is already connected waits in its queue."""

    def __init__(self, host, root: Path | None = None, *, overrides: dict | None = None, env: dict | None = None,
                 auth: str = "none", call_timeout: float | None = None, copy_client: bool = False) -> None:
        self.host = host
        self.root = root or Path(tempfile.mkdtemp(prefix="tvr-launcher-"))
        data = json.loads((host.base / "launcher.json").read_text())
        data.update(overrides or {})
        self.data = data
        self.config = base.write_config(self.root / "launcher.json", data)
        self.runtime = self.root / "run"
        self.runtime.mkdir()
        self.socket_path = str(self.root / "launcher.sock")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(self.socket_path)
        os.chmod(self.socket_path, 0o660)
        self.listener.listen(16)
        self.runner = make_client(self.root, self.socket_path, data["scratch_root"], data["worktree_root"],
                                  copy=copy_client)
        self.env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LISTEN_FDS": "1", **(env or {})}
        self.env["VERIFY_RUNNER_WRAPPER_AUTH"] = auth
        if call_timeout is not None:
            self.env["VERIFY_RUNNER_WRAPPER_CALL_TIMEOUT"] = str(call_timeout)
        self.logs = []
        self.process = None

    def start(self) -> "RealLauncher":
        fd = self.listener.fileno()

        def inherit():
            os.dup2(fd, 3)
            os.set_inheritable(3, True)

        log = open(self.root / f"launcher-{len(self.logs)}.log", "wb")
        self.logs.append(log.name)
        self.process = subprocess.Popen([sys.executable, str(WRAPPER), "--config", str(self.config),
                                         "--runtime-dir", str(self.runtime)], env=self.env, pass_fds=(fd, 3),
                                        preexec_fn=inherit, stdout=log, stderr=subprocess.STDOUT)
        log.close()
        time.sleep(0.5)
        assert self.process.poll() is None, self.log_text()
        return self

    def log_text(self) -> str:
        return "\n".join(Path(name).read_text(errors="replace") for name in self.logs)

    def kill(self) -> None:
        self.process.kill()
        self.process.wait(timeout=10)

    def stop(self) -> None:
        try:
            if self.process is not None and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=10)
        finally:
            self.listener.close()
            if self.log_text().strip():
                print(self.log_text(), file=sys.stderr)
            shutil.rmtree(self.root, ignore_errors=True)

    def tree(self):
        return new_tree(self.data["scratch_root"])

    def call(self, tree, argv, *, seconds: int = support.SECONDS, timeout: int = 900):
        return client_call(self.host, self.runner, tree, argv, seconds=seconds, timeout=timeout)

    def background(self, argv, *, seconds: int = support.SECONDS, tree=None) -> Background:
        return Background(self.host, argv, seconds=seconds, runner=self.runner, tree=tree or self.tree())


@pytest.fixture
def launchers(host):
    """Real launchers of one test, stopped (and every leftover removed) when the test ends."""
    started: list[RealLauncher] = []

    def make(**options) -> RealLauncher:
        found = RealLauncher(host, **options)
        started.append(found)
        return found

    try:
        yield make
    finally:
        for found in started:
            found.stop()
        for name in support.leftovers():
            support.docker("rm", "-f", "-v", name, check=False)
            support.docker("volume", "rm", "-f", name, check=False)


@pytest.fixture
def proxy(tmp_path_factory):
    found = Proxy(Path(tempfile.mkdtemp(prefix="tvr-proxy-")))
    try:
        yield found
    finally:
        found.close()
        shutil.rmtree(Path(found.path).parent, ignore_errors=True)


@pytest.fixture
def events():
    found = Events(Path(tempfile.mkdtemp(prefix="tvr-events-")))
    try:
        yield found
    finally:
        found.close()
        shutil.rmtree(found.path.parent, ignore_errors=True)


def hold_ids() -> dict[str, str]:
    """Every container and volume of a runner by the `tvr-` name, with its ID where it has one."""
    found = {}
    for line in names("ps", "-a", "--no-trunc", "--format", "{{.ID}}={{.Names}}", "--filter", "name=tvr-"):
        cid, _, name = line.partition("=")
        found[name] = cid
    for name in names("volume", "ls", "--format", "{{.Name}}", "--filter", "name=tvr-"):
        found[name] = ""
    return found


# -- a request that the daemon receives late -----------------------------------------------------------------------


def test_a_create_released_after_the_cli_was_killed_leaves_a_container_that_never_ran(host, launchers, proxy, events):
    launcher = launchers(env={"DOCKER_HOST": proxy.url}, call_timeout=CALL).start()
    hold = proxy.arm(Hold(r"^POST /[^ ]*/containers/create"))
    done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "exit 0"])
    assert hold.held.is_set(), launcher.log_text()
    failed_at = time.monotonic()
    assert done.returncode == 197 and b"tld-verify-runner:" in done.stderr, text(done)
    assert support.leftovers() == [], "the job left an object behind although its create was not answered"
    hold.release()
    assert hold.forwarded.wait(30) and hold.forwarded_at > failed_at
    answer = hold.wait_answer()
    assert " 201 " in answer, answer                  # the daemon did create it, late
    late = wait_for(lambda: [name for name in hold_ids() if name.endswith("-hold")], 30, what="the late container")
    cid = hold_ids()[late[0]]
    assert "create" in events.actions(cid) and "start" not in events.actions(cid)     # created, never started
    # the next job reconciles first and removes it, by its name, whatever its labels
    done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "exit 0"])
    assert done.returncode == 0, text(done)
    assert support.leftovers() == []
    assert "destroy" in events.actions(cid) and "start" not in events.actions(cid)


def test_a_start_released_after_the_confirmed_removal_is_answered_not_found(host, launchers, proxy, events):
    launcher = launchers(env={"DOCKER_HOST": proxy.url}).start()
    hold = proxy.arm(Hold(r"^POST /[^ ]*/containers/[0-9a-f]{64}/start"))
    job = launcher.background(["/bin/sh", "-c", "sleep 600"])
    try:
        assert hold.held.wait(BOUND), launcher.log_text()
        cid = re.search(r"/containers/([0-9a-f]{64})/start", hold.request).group(1)
        job.process.kill()
        job.finish(30)
        killed_at = time.monotonic()
        wait_for(lambda: support.leftovers() == [], BOUND, what="the removal after the client was killed")
    finally:
        hold.release()
    assert hold.forwarded.wait(30) and hold.forwarded_at > killed_at
    answer = hold.wait_answer()
    assert " 404 " in answer, answer
    assert support.leftovers() == []
    assert "start" not in events.actions(cid) and "destroy" in events.actions(cid)


def test_a_start_released_after_a_launcher_kill_is_gone_before_the_next_job(host, launchers, proxy, events):
    launcher = launchers(env={"DOCKER_HOST": proxy.url}).start()
    hold = proxy.arm(Hold(r"^POST /[^ ]*/containers/[0-9a-f]{64}/start"))
    tree = launcher.tree()
    before = snapshot(tree.group)
    job = launcher.background(["/bin/sh", "-c", "sleep 600"], tree=tree)
    try:
        assert hold.held.wait(BOUND), launcher.log_text()
        cid = re.search(r"/containers/([0-9a-f]{64})/start", hold.request).group(1)
        launcher.kill()
        killed_at = time.monotonic()
        result = job.finish(60)
        assert result.returncode == 197, text(result)
        assert snapshot(tree.group) == before
    finally:
        hold.release()
    assert hold.forwarded.wait(30) and hold.forwarded_at > killed_at
    answer = hold.wait_answer()
    assert re.search(r" (204|304) ", answer), answer       # the late start did execute the holder
    proxy.hold = None
    # no job is served while the launcher is down; the restart reconciles before it accepts the next request
    launcher.start()
    wait_for(lambda: support.leftovers() == [], BOUND, what="the reconcile of the restarted launcher")
    done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "echo again"])
    assert (done.returncode, done.stdout) == (0, b"again\n"), text(done)
    assert "destroy" in events.actions(cid)


def test_a_create_released_between_the_reconcile_and_the_next_job_is_inert_and_gone_at_the_following_reconcile(
        host, launchers, proxy, events):
    launcher = launchers(env={"DOCKER_HOST": proxy.url}, call_timeout=CALL).start()
    hold = proxy.arm(Hold(r"^POST /[^ ]*/containers/create"))
    assert launcher.call(launcher.tree(), ["/bin/sh", "-c", "exit 0"]).returncode == 197
    assert hold.held.is_set()
    # the next job reconciles (nothing is there yet) and runs; the held create is still on its way
    done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "echo between"])
    assert (done.returncode, done.stdout) == (0, b"between\n"), text(done)
    assert support.leftovers() == []
    released_at = time.monotonic()
    hold.release()
    assert hold.forwarded.wait(30) and hold.forwarded_at >= released_at
    assert " 201 " in hold.wait_answer()
    late = wait_for(lambda: [name for name in hold_ids() if name.endswith("-hold")], 30, what="the late container")
    cid = hold_ids()[late[0]]
    assert "create" in events.actions(cid) and "start" not in events.actions(cid)
    done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "echo after"])
    assert (done.returncode, done.stdout) == (0, b"after\n"), text(done)
    assert support.leftovers() == []
    assert "start" not in events.actions(cid)


# -- runner failures ------------------------------------------------------------------------------------------------


def test_a_removed_image_after_the_preflight_is_a_runner_failure_not_125(host, launchers):
    tag = f"tvr-derived:{os.urandom(4).hex()}"
    scratch = f"derived-{os.urandom(4).hex()}"
    try:
        # a copy of the image with another ID, so that removing it leaves the test image alone
        support.docker("create", "--name", scratch, "--pull", "never", host.image, "true")
        support.docker("commit", "--change", "LABEL tvr.derived=1", scratch, tag)
        support.docker("rm", "-f", "-v", scratch)
        image_id = support.docker("image", "inspect", "--format", "{{.Id}}", tag).stdout.strip()
        assert image_id != host.image_id
        launcher = launchers(overrides={"image": image_id}).start()
        assert launcher.call(launcher.tree(), ["/bin/sh", "-c", "exit 0"]).returncode == 0   # the preflight passed
        support.docker("rmi", "--force", tag)
        tree = launcher.tree()
        before = snapshot(tree.group)
        done = launcher.call(tree, ["/bin/sh", "-c", "echo must-not-run > ran.txt"])
        assert done.returncode == 197, text(done)
        assert b"tld-verify-runner:" in done.stderr
        assert snapshot(tree.group) == before
        assert support.leftovers() == []
    finally:
        support.docker("rm", "-f", "-v", scratch, check=False)
        support.docker("rmi", "--force", tag, check=False)


def test_a_failing_docker_start_is_a_runner_failure_not_125(host, launchers):
    wrapper = Path(tempfile.mkdtemp(prefix="tvr-docker-wrapper-")) / "docker"
    broken = wrapper.parent / "broken"          # the preflight starts containers too: `start` fails once this exists
    real = host.config.docker
    wrapper.write_text(f'#!/bin/sh\nif [ "$1" = start ] && [ -e {shlex.quote(str(broken))} ]; then echo "start failed" >&2; exit 125; fi\n'
                       f'exec {shlex.quote(real)} "$@"\n')
    wrapper.chmod(0o755)
    try:
        launcher = launchers(overrides={"docker": str(wrapper)}).start()
        broken.write_text("")
        tree = launcher.tree()
        before = snapshot(tree.group)
        done = launcher.call(tree, ["/bin/sh", "-c", "echo must-not-run > ran.txt"])
        assert done.returncode == 197 and done.returncode != 125, text(done)
        assert b"tld-verify-runner:" in done.stderr
        assert snapshot(tree.group) == before
        wait_for(lambda: support.leftovers() == [], 30, what="the cleanup")
    finally:
        shutil.rmtree(wrapper.parent, ignore_errors=True)


# -- the real launcher process --------------------------------------------------------------------------------------


def test_the_launcher_has_no_option_that_turns_authentication_off_or_skips_the_owner_check():
    script = RUNNER / "bin" / "tld-verify-launcher"
    done = subprocess.run([sys.executable, "-I", str(script), "--help"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert set(re.findall(r"--[a-z-]+", done.stdout)) == {"--help", "--config", "--socket", "--runtime-dir",
                                                          "--preflight", "--reconcile"}
    for option in ("--no-auth", "--no-authentication", "--insecure", "--allow-any-user", "--no-root-check"):
        refused = subprocess.run([sys.executable, "-I", str(script), option], capture_output=True, text=True, timeout=60)
        assert refused.returncode == 2, (option, refused.stderr)
    source = script.read_text()
    assert "require_root" not in source and "authenticator" not in source and "VERIFY_RUNNER_WRAPPER" not in source
    from tld_verify_runner import launcher
    main = inspect.signature(launcher.main).parameters
    assert main["authenticator"].default is launcher.authenticate and main["load_config"].default is config_module.load
    assert inspect.signature(config_module.load).parameters["require_root"].default is True


def test_a_killed_launcher_is_reconciled_at_restart_and_only_runner_objects_are_removed(host, launchers):
    launcher = launchers().start()
    unrelated = f"unrelated-{os.urandom(4).hex()}"
    support.docker("volume", "create", unrelated)
    support.docker("create", "--name", unrelated, "--pull", "never", host.image, "true")
    try:
        tree = launcher.tree()
        before = snapshot(tree.group)
        job = launcher.background(["/bin/sh", "-c", "echo up; sleep 600"], tree=tree)
        wait_for(lambda: b"up" in job.out, what="the command")
        assert support.leftovers()
        launcher.kill()
        result = job.finish(60)
        assert result.returncode == 197 and b"tld-verify-runner:" in result.stderr, text(result)   # the waiting client
        assert snapshot(tree.group) == before
        launcher.start()
        wait_for(lambda: support.leftovers() == [], BOUND, what="the reconcile at the start of the launcher")
        assert unrelated in names("ps", "-a", "--format", "{{.Names}}")
        assert unrelated in names("volume", "ls", "--format", "{{.Name}}")
        done = launcher.call(launcher.tree(), ["/bin/sh", "-c", "echo served"])
        assert (done.returncode, done.stdout) == (0, b"served\n"), text(done)
    finally:
        support.docker("rm", "-f", "-v", unrelated, check=False)
        support.docker("volume", "rm", "-f", unrelated, check=False)


# -- who may connect ------------------------------------------------------------------------------------------------

CONTROLLER_LABELS = ["--label", f"com.docker.compose.project={EXAMPLE['compose_project']}",
                     "--label", f"com.docker.compose.service={EXAMPLE['compose_service']}",
                     "--label", "com.docker.compose.oneoff=False"]


class Container:
    """A long-running container of the image that can `exec` the client, with the paths a client needs mounted."""

    def __init__(self, host, launcher: RealLauncher, labels: list[str]) -> None:
        self.host, self.launcher = host, launcher
        self.name = f"authtest-{os.urandom(4).hex()}"
        data = launcher.data
        arguments = ["run", "-d", "--name", self.name, "--pull", "never", "--network", "none",
                     "--user", f"{os.getuid()}:{os.getgid()}", *labels,
                     "-v", f"{launcher.root / 'client'}:/opt/client:ro", "-v", f"{launcher.root}:{launcher.root}",
                     "-v", f"{data['scratch_root']}:{data['scratch_root']}",
                     "-v", f"{data['worktree_root']}:{data['worktree_root']}", host.image, "sleep", "600"]
        self.cid = support.docker(*arguments).stdout.strip()

    def client(self, tree, argv):
        env = client_environment(self.host, tree.home)
        # `env -i`: the client forwards its whole environment and the launcher refuses names it does not know, so
        # nothing of the container's own environment may come along (the controller's wrapper does the same)
        command = ["docker", "exec", "--workdir", str(tree.home), self.name, "env", "-i",
                   *(f"{k}={v}" for k, v in env.items()), "python", "-I", "/opt/client/bin/tld-verify-runner", "worker-verify", str(tree.project),
                   str(tree.home), "-", "-", "--", *argv]
        return subprocess.run(command, capture_output=True, timeout=300)

    def remove(self) -> None:
        support.docker("rm", "-f", "-v", self.name, check=False)


def refused_by_the_peer_check(done) -> bool:
    """Status 197 with the launcher's refusal of the peer (not a later failure, which would also be a 197)."""
    return (done.returncode == 197 and re.search(rb"tld-verify-runner: (peer|caller):", done.stderr) is not None
            and b"hello" not in done.stdout)


def test_only_the_labelled_controller_container_may_connect(host, launchers, capsys):
    launcher = launchers(auth="real", copy_client=True).start()
    controller = Container(host, launcher, CONTROLLER_LABELS)
    other = Container(host, launcher, [])
    argv = ["/bin/sh", "-c", "echo hello"]
    try:
        # the positive control: a process of the labelled container passes the real `authenticate`
        done = controller.client(launcher.tree(), argv)
        assert (done.returncode, done.stdout) == (0, b"hello\n"), text(done)
        # an unlabelled container of the same image and user, while the controller container runs
        refused = other.client(launcher.tree(), argv)
        assert refused_by_the_peer_check(refused), text(refused)
        # a host process with the workload user and group
        tree = launcher.tree()
        before = snapshot(tree.group)
        refused = launcher.call(tree, argv)
        assert refused_by_the_peer_check(refused), text(refused)
        assert snapshot(tree.group) == before
        # a host process in a user scope named like the controller container's own scope, where a user manager exists
        scope = f"docker-{controller.cid}.scope"
        clean = [f"{k}={v}" for k, v in client_environment(host, tree.home).items()]
        try:
            available = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--", "true"],
                                       capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            available = False
        with capsys.disabled():       # shown in the log of a passing run too
            print(f"\nverify-runner scope case: {'ran' if available else 'not run (no user manager)'}",
                  file=sys.stderr, flush=True)
        if available:
            command = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={scope}", "--", "env", "-i", *clean,
                       *client_command(launcher.runner, tree, argv)]
            outcome = subprocess.run(command, cwd=tree.home, capture_output=True, timeout=120)
            assert refused_by_the_peer_check(outcome), text(outcome)
            assert snapshot(tree.group) == before
        # and the labelled container still passes afterwards
        done = controller.client(launcher.tree(), argv)
        assert (done.returncode, done.stdout) == (0, b"hello\n"), text(done)
    finally:
        controller.remove()
        other.remove()


# -- the acceptance script ------------------------------------------------------------------------------------------


def accept_module():
    spec = importlib.util.spec_from_file_location("verify_runner_accept", RUNNER / "acceptance" / "accept.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_acceptance_script_passes_every_check_through_the_real_runner(host, launchers):
    trees = tempfile.mkdtemp(prefix="tvr-accept-", dir="/var/tmp")      # the roots must not overlap: /tmp is the scratch
    try:
        launcher = launchers(overrides={"scratch_root": "/tmp", "worktree_root": trees}).start()
        done = subprocess.run([sys.executable, "-I", str(RUNNER / "acceptance" / "accept.py"), "--runner",
                               str(launcher.runner)], capture_output=True, text=True, timeout=1500,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(launcher.root)})
        print(done.stdout, done.stderr, file=sys.stderr)
        expected = [name for name, _, _ in accept_module().CHECKS]
        lines = done.stdout.splitlines()
        assert lines == [f"PASS {name}" for name in expected], done.stdout + done.stderr
        assert done.returncode == 0, done.stderr
        wait_for(lambda: support.leftovers() == [], 60, what="the cleanup after the checks")
    finally:
        shutil.rmtree(trees, ignore_errors=True)
