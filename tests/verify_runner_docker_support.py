"""Docker fixtures of the verify runner tests (plan 153, phase p6-docker-tests).

The tests run the real client, a launcher in a thread of the test process and the real `Engine` against a Docker
daemon. They are skipped unless `VERIFY_RUNNER_IMAGE` names a built verifier image (`tests/fixtures/verify-runner`);
with `VERIFY_RUNNER_REQUIRED=1` a missing image, Docker, cgroup v2 or slice fails the tests instead. The variables
carry no `TLD_` prefix because the test suite removes every `TLD_*` variable from its environment.

The module never changes the host beyond a systemd slice that it installs with `sudo` and removes again, and only
when no unit of that name exists. Its launcher reconciles like the real one, so the tests refuse to start when
containers or volumes of a runner (`tvr-` names) already exist. It does not touch `kernel.core_pattern`: `accept_piped_core` stays false and the CI
job sets the pattern itself on its throwaway runner.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import verify_runner_support as base
from conftest import ROOT
from tld_verify_runner import config as config_module
from tld_verify_runner import launcher
from tld_verify_runner.config import ClientConfig, LauncherConfig
from tld_verify_runner.engine import Engine

IMAGE_VARIABLE = "VERIFY_RUNNER_IMAGE"
REQUIRED_VARIABLE = "VERIFY_RUNNER_REQUIRED"
SLICE = "tldverify.slice"
SLICE_UNIT = (f"[Unit]\nDescription=Slice of the verify runner Docker tests\n\n"
              f"[Slice]\nMemoryMax={base.GIB * 2}\nMemorySwapMax=0\nTasksMax=64\nCPUQuota=100%\n")
SLICE_PATH = Path("/etc/systemd/system") / SLICE
VERIFY_PATH = "/usr/local/bin:/usr/bin:/bin"
INTERPRETERS = ("/usr/local/bin/python", "/usr/local/bin/python3", "/usr/local/bin/python3.13")
TOOLS_TARGET = "/opt/tools"
PACKAGE_TARGET = "/opt/pkg"
SPEC_DATE = "2026-08-06"          # the date of `approved_at` 1786000000 in UTC
APPROVED_AT = 1_786_000_000
SECONDS = 300


def required() -> bool:
    return os.environ.get(REQUIRED_VARIABLE) == "1"


def unavailable(reason: str) -> None:
    """Skip, or fail when VERIFY_RUNNER_REQUIRED=1: this evidence must never be silently missing in CI."""
    if required():
        pytest.fail(f"{REQUIRED_VARIABLE}=1 but {reason}")
    pytest.skip(reason)


def docker(*args: str, check: bool = True, timeout: int = 300, **kwargs) -> subprocess.CompletedProcess:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, **kwargs)
    if check and done.returncode != 0:
        raise AssertionError(f"docker {' '.join(args[:3])} failed: {done.stdout}{done.stderr}")
    return done


def cgroup2_available() -> bool:
    return Path("/sys/fs/cgroup/cgroup.controllers").is_file()


def _sudo(*args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *args], capture_output=True, text=True, timeout=120, **kwargs)


def install_slice():
    """Install and start the slice with the limits of the example configuration; returns the undo function.

    A unit of the same name with other content is never replaced: that host is not the throwaway runner."""
    if shutil.which("sudo") is None or _sudo("true").returncode != 0:
        unavailable("sudo without a password is needed to install the slice")
    created = False
    if os.path.lexists(SLICE_PATH):
        if SLICE_PATH.is_symlink() or SLICE_PATH.read_text() != SLICE_UNIT:
            unavailable(f"{SLICE_PATH} exists with other content")
    else:
        created = True
        if _sudo("tee", str(SLICE_PATH), input=SLICE_UNIT).returncode != 0:
            _sudo("rm", "-f", str(SLICE_PATH))
            unavailable(f"{SLICE_PATH} cannot be written")
    for command in (["systemctl", "daemon-reload"], ["systemctl", "start", SLICE]):
        done = _sudo(*command)
        if done.returncode != 0:
            if created:
                _sudo("rm", "-f", str(SLICE_PATH))
                _sudo("systemctl", "daemon-reload")
            unavailable(f"{' '.join(command)} failed: {done.stderr.strip()}")

    def undo():
        if created:
            _sudo("systemctl", "stop", SLICE)
            _sudo("rm", "-f", str(SLICE_PATH))
            _sudo("systemctl", "daemon-reload")
    return undo


def leftovers() -> list[str]:
    """Every container and volume of the runner that is still present."""
    found = docker("ps", "-a", "--no-trunc", "--format", "{{.Names}}", "--filter", "name=tvr-").stdout.split()
    found += docker("volume", "ls", "--format", "{{.Name}}", "--filter", "name=tvr-").stdout.split()
    return found


def install_package(directory: Path) -> Path:
    """A package directory laid out as the installer lays it out (`bin/tld-verify-launcher` and the `.py` files of
    `tld_verify_runner`, nothing else), so the preflight's layout check applies unchanged."""
    source = ROOT / "deploy" / "verify-runner"
    (directory / "bin").mkdir(parents=True)
    shutil.copyfile(source / "bin" / "tld-verify-launcher", directory / "bin" / "tld-verify-launcher")
    (directory / "bin" / "tld-verify-launcher").chmod(0o755)
    (directory / "tld_verify_runner").mkdir()
    for module in sorted((source / "tld_verify_runner").glob("*.py")):
        shutil.copyfile(module, directory / "tld_verify_runner" / module.name)
    return directory


def seed_helpers():
    """`make_seed` and `tiny_wheel` of the seed tool tests: the same stub seed, built from the real scripts."""
    path = ROOT / "tests" / "core" / "test_verify_seed_tools.py"
    spec = importlib.util.spec_from_file_location("verify_seed_tools_helpers", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _accept_everyone(sock, config, engine):
    """The peer check needs the controller container; the socket directory of the test is the boundary here."""


class LauncherThread(threading.Thread):
    """The real launcher with the real engine, serving one connection at a time on a socket file."""

    def __init__(self, config: LauncherConfig, engine: Engine, path: Path) -> None:
        super().__init__(daemon=True, name="verify-runner-launcher")
        self.engine = engine
        self.lines: list[str] = []
        self.error: BaseException | None = None
        self.stop_event = threading.Event()
        self.listener = launcher.listener_from(str(path), {})
        self.listener.settimeout(0.2)
        self.launcher = launcher.Launcher(config, engine, _accept_everyone, self.listener,
                                          timeouts=launcher.Timeouts(interval=0.05), log=self._log)

    def _log(self, line: str) -> None:
        self.lines.append(line)
        print(line, file=sys.stderr, flush=True)  # shown with a failing test

    def run(self) -> None:
        try:
            self.engine.reconcile()
            while not self.stop_event.is_set():
                self.launcher.serve_one()
        except BaseException as error:  # noqa: BLE001 - reported by the fixture
            self.error = error

    def stop(self) -> None:
        self.stop_event.set()
        self.join(timeout=60)
        self.listener.close()


class Host:
    """Everything one test module shares: the image, the directories, the launcher thread and the client."""

    def __init__(self) -> None:
        self.image = os.environ.get(IMAGE_VARIABLE)
        if not self.image:
            unavailable(f"{IMAGE_VARIABLE} is not set")
        if "PYTEST_XDIST_WORKER" in os.environ:
            pytest.fail("the Docker tests of the verify runner share one slice: run them without -n")
        self._undo = None
        self.base = None
        self.thread = None
        if shutil.which("docker") is None or docker("version", "--format", "{{.Server.Version}}", check=False).returncode:
            unavailable("Docker is not available")
        shown = docker("image", "inspect", "--format", "{{.Id}}", self.image, check=False)
        self.image_id = shown.stdout.strip()
        if shown.returncode != 0 or re.fullmatch(r"sha256:[0-9a-f]{64}", self.image_id) is None:
            unavailable(f"the image {self.image} does not exist")
        if not cgroup2_available():
            unavailable("cgroup v2 is not available")
        if leftovers():
            unavailable("containers or volumes of a runner exist; the test launcher would remove them")
        self._undo = install_slice()
        try:
            self._build()
        except BaseException:
            self.close()
            raise

    def _build(self) -> None:
        self.base = root = Path(tempfile.mkdtemp(prefix="tvr-docker-"))
        self.scratch, self.trees = root / "scratch", root / "trees"
        self.tools, self.package = root / "tools", root / "pkg"
        self.private = root / "private"
        for path in (self.scratch, self.trees, self.tools, self.package / "bin", self.private):
            path.mkdir(parents=True)
        (self.tools / "marker.txt").write_text("read-only tools\n")
        (self.package / "package.json").write_text('{"name": "stub"}\n')
        (self.package / "bin" / "openspec.js").write_text(OPENSPEC_STUB.replace("@DATE@", SPEC_DATE))
        uid, gid = os.getuid(), os.getgid()
        data = base.launcher_config(
            image=self.image_id, workload_uid=uid, workload_gid=gid, worktree_root=str(self.trees),
            scratch_root=str(self.scratch), slice=SLICE, python="/usr/local/bin/python", docker=shutil.which("docker"),
            package_dir=str(install_package(root / "package")),
            ro_mounts=[{"source": str(self.tools), "target": TOOLS_TARGET},
                       {"source": str(self.package), "target": PACKAGE_TARGET}])
        self.config = config_module.load(base.write_config(root / "launcher.json", data), require_root=False)
        self.socket = root / "launcher.sock"
        self.engine = Engine(self.config, package_owner=os.getuid())
        # The client as an administrator installs it: the script, the package beside it and client.json.
        client_dir = root / "client"
        (client_dir / "bin").mkdir(parents=True)
        self.runner = client_dir / "bin" / "tld-verify-runner"
        source = (ROOT / "deploy" / "verify-runner" / "bin" / "tld-verify-runner").read_text().splitlines(keepends=True)
        self.runner.write_text(f"#!{sys.executable} -I\n" + "".join(source[1:]))
        self.runner.chmod(0o755)
        (client_dir / "tld_verify_runner").symlink_to(ROOT / "deploy" / "verify-runner" / "tld_verify_runner")
        client_json = client_dir / "client.json"
        client_json.write_text(json.dumps({"socket": str(self.socket), "worktree_root": str(self.trees),
                                           "scratch_root": str(self.scratch), "interpreters": list(INTERPRETERS)}))
        self.client = config_module.load_client(client_json)
        self.thread = LauncherThread(self.config, self.engine, self.socket)
        self.thread.start()

    def close(self) -> None:
        try:
            if self.thread is not None:
                self.thread.stop()
        finally:
            try:
                if self._undo is not None:
                    self._undo()
            finally:
                if self.base is not None:
                    shutil.rmtree(self.base, ignore_errors=True)

    # -- trees and calls ---------------------------------------------------------------------------------------

    def verify_tree(self) -> SimpleNamespace:
        group = self.scratch / f"tld-verify-{secrets.token_hex(4)}"
        project, home = group / "project", group / "runtime"
        project.mkdir(parents=True)
        home.mkdir(mode=0o700)
        return SimpleNamespace(group=group, project=project, home=home)

    def env(self, home: Path, **extra: str) -> dict[str, str]:
        limits = {**base.LIMITS, "seconds": SECONDS}
        return base.env_for(str(home), PATH=VERIFY_PATH, TLD_WORKER_LIMITS=json.dumps(limits), **extra)

    def call(self, project: Path, home: Path, argv: list[str], *, timeout: int = 600, **extra: str):
        """One `worker-verify` call through `bin/tld-verify-runner`, as the controller makes it; nothing may be left."""
        command = [str(self.runner), "worker-verify", str(project), str(home), "-", "-", "--", *argv]
        done = subprocess.run(command, cwd=home, env=self.env(home, **extra), capture_output=True, timeout=timeout)
        assert self.thread.error is None, f"the launcher thread ended: {self.thread.error!r}"
        assert leftovers() == [], "a container or volume of the runner is left after the call"
        return done

    def run(self, argv: list[str], **extra: str):
        """A call in a fresh verification tree; returns the result and the tree."""
        tree = self.verify_tree()
        return self.call(tree.project, tree.home, argv, **extra), tree

    def image_run(self, *argv: str, mounts: tuple[str, ...] = (), network: str = "none") -> subprocess.CompletedProcess:
        """A plain container of the image, as a second container that uses what a call prepared."""
        args = ["run", "--rm", "--pull", "never", "--network", network, "--user", f"{os.getuid()}:{os.getgid()}"]
        for mount in mounts:
            args += ["-v", mount]
        return docker(*args, self.image, *argv, check=False)

    # -- the real controller -----------------------------------------------------------------------------------

    def controller(self, tmp_path: Path, monkeypatch, *, seed: Path | None = None, source: Path | None = None):
        """A NativeController that makes its calls through the real client; temporary directories lie in `scratch`."""
        from tld.workers import verify_seed
        from tld.workers.native import NativeController
        from tld.workers.native_config import NativeConfig
        from tld.workers.repository import Repository

        monkeypatch.setattr(tempfile, "tempdir", str(self.scratch))
        state = tmp_path / "state"
        state.mkdir()
        data = dict(version=1, server="http://127.0.0.1:1", executable="/bin/true", opencode_version="2.6.4",
                    models=dict.fromkeys(("fast", "standard", "strong"), "m/x"), local_models=("m/x",),
                    agents={"implement": "i", "review": "r"}, worktree_root=self.trees, assets_dir=tmp_path / "assets",
                    verify_path=VERIFY_PATH, deadline_seconds=SECONDS, stall_seconds=SECONDS,
                    verify_seconds=SECONDS, output_bytes=1048576, max_parallel=1, dir_flag=False, runner=self.runner)
        if seed is not None:
            data.update(verify_seed=seed, verify_seed_sha256=verify_seed.digest(seed))
        repo = Repository(source, {"docs": {}, "spec": {"version": "2.1.0"}})
        return NativeController(repo, NativeConfig(**data), state=state, run_id="run1", parallelism=1, feature="feature")


OPENSPEC_STUB = """\
// A stand-in for the preinstalled OpenSpec package: it only archives and validates a change.
const fs = require("fs");
const [command, id] = process.argv.slice(2);
if (command === "archive") {
  fs.mkdirSync("openspec/changes/archive", { recursive: true });
  fs.renameSync(`openspec/changes/${id}`, `openspec/changes/archive/@DATE@-${id}`);
} else if (command !== "validate") {
  process.exit(2);
}
console.log(`stub ${command} ok`);
"""

# One run inside the verifier that reports what it sees; its arguments are the paths to try to write.
INSIDE_PROBE = r"""
import errno, json, os, socket, sys

def status():
    found = {}
    for line in open("/proc/self/status"):
        key, _, value = line.partition(":")
        found[key] = value.strip()
    return found

def create(directory):
    try:
        fd = os.open(os.path.join(directory, "tvr-probe"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        return errno.errorcode.get(error.errno, error.errno)
    os.close(fd)
    os.unlink(os.path.join(directory, "tvr-probe"))
    return 0

def loopback():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.create_connection(server.getsockname(), timeout=5)
    peer, _ = server.accept()
    client.sendall(b"ping")
    return peer.recv(4) == b"ping"

def outside():
    try:
        socket.create_connection(("192.0.2.1", 9), timeout=3).close()
    except OSError as error:
        return errno.errorcode.get(error.errno, error.errno)
    return 0

st = status()
print(json.dumps({
    "caps": {key: st[key] for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")},
    "no_new_privs": st["NoNewPrivs"], "seccomp": st["Seccomp"],
    "ids": [os.getuid(), os.geteuid(), os.getgid(), os.getegid()], "groups": os.getgroups(),
    "environ": sorted(os.environ),
    "writes": {path: create(path) for path in sys.argv[1:]},
    "interfaces": [line.split(":")[0].strip() for line in open("/proc/net/dev").read().splitlines()[2:]],
    "loopback": loopback(), "outside": outside(),
}))
"""
