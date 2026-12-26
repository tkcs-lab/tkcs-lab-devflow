"""Docker calls of the launcher (plan 153, section 3.7).

Only argument lists are built, never a shell string. The daemon does not cancel a submitted operation, so a
container is always `create` followed by `start` with the ID that `create` returned, never `run`, never `--rm`.
Every removal is confirmed by listing, never assumed.
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import LauncherConfig
from .request import Refused, Request
from .wire import MIB

LABEL = "tld.verify-runner"
JOB_LABEL = "tld.verify-runner.job"
CALL_TIMEOUT = 30
# `docker start -a -i` returns before the container runs: the holder gets this long (attempts x seconds) to appear.
START_ATTEMPTS, START_STEP = 200, 0.05
MIN_ENGINE = 26
SO_PEERPIDFD = 77
_FULL_ID = re.compile(r"[0-9a-f]{64}")
_JOB_ID = re.compile(r"[0-9a-f]{12}")
_NAME = re.compile(r"tvr-[0-9a-f]{12}(-hold|-run)?")
_VOLUME = re.compile(r"tvr-[0-9a-f]{12}")
_ZERO_TIME = "0001-01-01T00:00:00Z"
_HOLDER_CODE = ('import sys; sys.path.insert(0, "/opt/tvr"); '
                'from tld_verify_runner.holder import main; sys.exit(main())')
_IMPORT_CODE = 'import sys; sys.path.insert(0, "/opt/tvr"); import tld_verify_runner.holder'
_PERIOD = 100000
PACKAGE = "tld_verify_runner"
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.py")


class EngineError(Exception):
    """A Docker call failed, timed out or answered something unexpected. The message is a fixed string (the launcher
    logs it): it holds no path, content or request data."""


class CleanupFailed(Exception):
    """A container or volume could not be confirmed gone."""


def _overlap(first: str, second: str) -> bool:
    return (first == second or first == "/" or second == "/" or first.startswith(second + "/")
            or second.startswith(first + "/"))


def _peerpidfd_available() -> bool:
    """Ask the kernel: a socket pair answers `SO_PEERPIDFD` on Linux 6.5 or later."""
    first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        os.close(first.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD))
    except (OSError, ValueError):
        return False
    finally:
        first.close()
        second.close()
    return True


class Engine:
    def __init__(self, config: LauncherConfig, run: Callable[..., Any] = subprocess.run,
                 popen: Callable[..., Any] = subprocess.Popen, *, cgroup_root: Path = Path("/sys/fs/cgroup"),
                 proc: Path = Path("/proc"), sleep: Callable[[float], None] = time.sleep,
                 package_owner: int = 0) -> None:
        self.config = config
        self._package_owner = package_owner
        self._sleep = sleep
        self._run = run
        self._popen = popen
        self._cgroup_root = Path(cgroup_root)
        self._proc = Path(proc)
        # An empty client configuration directory: no proxy or credential setting is injected.
        self._config_dir = tempfile.TemporaryDirectory(prefix="tvr-docker-")
        self._env = {"DOCKER_CONFIG": self._config_dir.name}
        if "DOCKER_HOST" in os.environ:
            self._env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]

    # -- calls ------------------------------------------------------------------------------------------------

    def _call(self, args: list[str], *, timeout: int = CALL_TIMEOUT, env: dict[str, str] | None = None) -> Any:
        try:
            return self._run([self.config.docker, *args], capture_output=True, text=True, errors="replace",
                             stdin=subprocess.DEVNULL, timeout=timeout, env=self._env if env is None else env,
                             check=False)
        except subprocess.TimeoutExpired:
            raise EngineError("a docker call timed out") from None
        except (OSError, ValueError):
            raise EngineError("a docker call could not be started") from None

    def _start_process(self, args: list[str], **kwargs: Any) -> Any:
        try:
            return self._popen([self.config.docker, *args], env=self._env, bufsize=0, close_fds=True, **kwargs)
        except (OSError, ValueError):
            raise EngineError("a docker process could not be started") from None

    def _lines(self, args: list[str]) -> list[str]:
        result = self._call(args)
        if result.returncode != 0:
            raise EngineError("a docker listing failed")
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def _container_names(self, name: str) -> set[str]:
        return {item for item in self._lines(["ps", "-a", "--no-trunc", "--format", "{{.Names}}", "--filter",
                                              f"name={name}"])}

    def _volume_names(self, name: str) -> set[str]:
        return set(self._lines(["volume", "ls", "--format", "{{.Name}}", "--filter", f"name={name}"]))

    def _inspect(self, ref: str, template: str) -> str:
        result = self._call(["inspect", "--type", "container", "--format", template, ref])
        if result.returncode != 0:
            raise EngineError("a container could not be inspected")
        return result.stdout.strip()

    def _create(self, args: list[str]) -> str:
        """`create`; the ID it returns, or EngineError. An unknown outcome is an error: nothing is started."""
        result = self._call(args)
        cid = result.stdout.strip()
        if result.returncode != 0 or _FULL_ID.fullmatch(cid) is None:
            raise EngineError("a container could not be created")
        return cid

    def _remove_container(self, name: str, cid: str | None) -> None:
        """Remove by ID (by name when no ID is known) and confirm with a listing; EngineError otherwise."""
        result = self._call(["rm", "-f", "-v", cid or name])
        if result.returncode != 0 and "No such container" not in (result.stderr or ""):
            raise EngineError("a container could not be removed")
        if name in self._container_names(name):
            raise EngineError("a container is still present after its removal")

    def _remove_volume(self, name: str) -> None:
        result = self._call(["volume", "rm", "-f", name])
        if result.returncode != 0 and "No such volume" not in (result.stderr or ""):
            raise EngineError("a volume could not be removed")
        if name in self._volume_names(name):
            raise EngineError("a volume is still present after its removal")

    # -- configuration and preflight -------------------------------------------------------------------------

    def _systemctl_slice(self) -> list[str]:
        config = self.config
        props = ("LoadState", "MemoryMax", "MemorySwapMax", "TasksMax", "CPUQuotaPerSecUSec")
        try:
            result = self._run(["systemctl", "show", config.slice, *(f"--property={item}" for item in props)],
                               capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                               timeout=CALL_TIMEOUT, env=self._env, check=False)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return ["the slice unit cannot be queried"]
        if result.returncode != 0:
            return ["the slice unit cannot be queried"]
        values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        if values.get("LoadState") != "loaded":
            return ["the slice unit is not loaded"]
        problems = []
        quota = values.get("CPUQuotaPerSecUSec", "")
        try:
            cpus = float(quota[:-1]) if quota.endswith("s") and not quota.endswith("ms") else None
        except ValueError:
            cpus = None
        expected = {"MemoryMax": str(config.unit.memory_bytes), "MemorySwapMax": "0",
                    "TasksMax": str(config.unit.processes)}
        for key, want in expected.items():
            if values.get(key) != want:
                problems.append(f"the slice unit limit {key} differs from the configured unit")
        if cpus != config.unit.cpus:
            problems.append("the slice unit limit CPUQuota differs from the configured unit")
        return problems

    def _configuration_problems(self) -> list[str]:
        config = self.config
        problems = []
        if _overlap(config.worktree_root, config.scratch_root):
            problems.append("worktree_root and scratch_root overlap")
        for mount in config.ro_mounts:
            for what, path in (("/tmp", "/tmp"), ("scratch_root", config.scratch_root),
                               ("worktree_root", config.worktree_root)):
                if _overlap(mount.target, path):
                    problems.append(f"an ro_mounts target overlaps {what}")
        return problems

    def _package_problems(self) -> list[str]:
        """The holder code runs inside the containers, with `package_dir` first on its `sys.path`: the directory, its
        parents and everything in it must be plain items of root (or of the expected owner) that nobody else can
        write, laid out as the installer lays it out. `package_dir` holds only `bin/` (only the launcher) and
        `tld_verify_runner/`, which holds only regular `.py` files: no subdirectory, bytecode, extension module or
        other name that Python could import ahead of a module. A parent that others can write is fine only with
        the sticky bit. The line names no path."""
        base = Path(self.config.package_dir)
        package = base / PACKAGE
        unsafe = ["the package directory, its parents or its files are not plain items of root that only root can "
                  "write"]
        unreadable = ["the package directory or one of its files cannot be inspected"]
        layout = ["the package directory holds an item that the installer does not put there"]
        try:
            for item in reversed(base.parents):
                if not self._plain(item, directory=True, parent=True):
                    return unsafe
            for path in (base, package):
                if not self._plain(path, directory=True, parent=False):
                    return unsafe
            top = sorted(os.listdir(base))
            names = sorted(os.listdir(package))
            launchers = sorted(os.listdir(base / "bin")) if "bin" in top else []
        except OSError:
            return unreadable
        if not set(top) <= {"bin", PACKAGE} or not set(launchers) <= {"tld-verify-launcher"}:
            return layout
        if any(_MODULE.fullmatch(name) is None for name in names):
            return layout
        if not names:
            return ["the package directory holds no module"]
        checks = [(package / name, False) for name in names]
        if "bin" in top:
            checks += [(base / "bin", True)] + [(base / "bin" / name, False) for name in launchers]
        try:
            for path, directory in checks:
                if not self._plain(path, directory=directory, parent=False):
                    return unsafe
        except OSError:
            return unreadable
        return []

    def _plain(self, path: Path, *, directory: bool, parent: bool) -> bool:
        """A directory or regular file (never a link) of root or the expected owner that group and others cannot
        write; a parent directory may be writable by others only with the sticky bit. OSError when it is missing."""
        info = path.lstat()
        kind_ok = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        writable = bool(info.st_mode & 0o022) and not (parent and info.st_mode & stat.S_ISVTX)
        return kind_ok and info.st_uid in {0, self._package_owner} and not writable

    def core_problem(self) -> str | None:
        """The core dump rule of the preflight, read again before every job: None when dumps are not piped to a
        handler (or the administrator accepts it), else the problem line. An unreadable setting is a problem."""
        try:
            pattern = (self._proc / "sys/kernel/core_pattern").read_text(errors="replace").strip()
        except OSError:
            return "the core dump setting cannot be read"
        if pattern[:1] in ("|", "@") and not self.config.accept_piped_core:
            return "core dumps are piped to a handler"
        return None

    def preflight(self) -> list[str]:
        """Every problem found, as one line each; an empty list means the host and the image are usable."""
        problems = self._configuration_problems()
        problems.extend(self._package_problems())
        info: dict[str, Any] = {}
        try:
            result = self._call(["info", "--format", "{{json .}}"])
            info = json.loads(result.stdout) if result.returncode == 0 else {}
            if not isinstance(info, dict) or not info:
                raise ValueError
        except (EngineError, ValueError):
            info = {}
            problems.append("the Docker daemon cannot be queried")
        if info:
            match = re.match(r"(\d+)\.", str(info.get("ServerVersion", "")))
            if match is None or int(match.group(1)) < MIN_ENGINE:
                problems.append(f"Docker Engine {MIN_ENGINE} or later is required")
            if str(info.get("CgroupVersion")) != "2":
                problems.append("cgroup v2 is required")
            if info.get("CgroupDriver") != "systemd":
                problems.append("the systemd cgroup driver is required")
            options = [str(item) for item in info.get("SecurityOptions") or []]
            seccomp = [item for item in options if item.split(",")[0] == "name=seccomp"]
            if not seccomp or any("profile=unconfined" in item.split(",") for item in seccomp):
                problems.append("the daemon needs a seccomp profile, not an unconfined one")
            if any(item.split(",")[0] == "name=userns" for item in options):
                problems.append("user-namespace remapping is not supported")
            if info.get("MemoryLimit") is not True or info.get("SwapLimit") is not True:
                problems.append("memory and swap limits are not supported")
        problems.extend(self._systemctl_slice())
        core = self.core_problem()
        if core is not None:
            problems.append(core)
        if not _peerpidfd_available():
            problems.append("SO_PEERPIDFD is not available (Linux 6.5 or later is required)")
        # The probe executes code from the image and the package directory: it runs only when every check above
        # passed, so a rejected package, slice or host setting never reaches a container.
        problems.extend(self._image_problems(probe=not problems))
        return problems

    def _image_problems(self, *, probe: bool) -> list[str]:
        config = self.config
        try:
            result = self._call(["image", "inspect", "--format", "{{json .Config}}", config.image])
            if result.returncode != 0:
                return ["the image does not exist"]
            image = json.loads(result.stdout)
        except (EngineError, ValueError):
            return ["the image cannot be inspected"]
        if isinstance(image, dict) and image.get("Volumes"):
            # No probe: removing its container would leave an anonymous volume that reconcile cannot find.
            return ["the image declares a volume"]
        if not probe:
            return []
        return self._probe()

    def probe_args(self, job: str) -> list[str]:
        """The probe container: the flags of a command container within the configured unit, below the slice."""
        config = self.config
        memory = str(config.unit.memory_bytes)
        args = ["create", "--name", f"tvr-{job}-run", *self._labels(job), "--cgroup-parent", config.slice,
                "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only", "--user", f"{config.workload_uid}:{config.workload_gid}", "--ipc", "private",
                "--cgroupns", "private", "--pids-limit", str(config.unit.processes), "--cpus", str(config.unit.cpus),
                "--memory", memory, "--memory-swap", memory, "--log-driver", "none", "--no-healthcheck",
                "--ulimit", "core=1", "--ulimit", "nofile=1024:1024"]
        for mount in config.ro_mounts:
            args += ["--mount", f"type=bind,source={mount.source},target={mount.target},readonly"]
        args += ["--mount", f"type=bind,source={config.package_dir},target=/opt/tvr,readonly"]
        args += ["--entrypoint", "/usr/bin/env", config.image, "timeout", "10", config.python, "-I", "-c",
                 _IMPORT_CODE]
        return args

    def _probe(self) -> list[str]:
        job = os.urandom(6).hex()
        name = f"tvr-{job}-run"
        problems = []
        cid = None
        try:
            cid = self._create(self.probe_args(job))
            try:
                # Only the status counts: the output is discarded, so the probe cannot fill the launcher's memory.
                result = self._run([self.config.docker, "start", "-a", cid], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=CALL_TIMEOUT,
                                   env=self._env, check=False)
            except subprocess.TimeoutExpired:
                raise EngineError("a docker call timed out") from None
            except (OSError, ValueError):
                raise EngineError("a docker call could not be started") from None
            if result.returncode != 0:
                problems.append("a probe container cannot run env, timeout and python, mount the package and the "
                                "ro_mounts and import the holder")
        except EngineError:
            problems.append("a probe container cannot be created or run")
        finally:
            try:
                self._remove_container(name, cid)
            except EngineError:
                problems.append("a probe container could not be removed")
        return problems

    # -- caller and reconcile -------------------------------------------------------------------------------

    def caller_container(self) -> str:
        """The one running container of the configured Compose project and service; Refused for none or several."""
        config = self.config
        try:
            found = self._lines(["ps", "--no-trunc", "-q",
                                 "--filter", f"label=com.docker.compose.project={config.compose_project}",
                                 "--filter", f"label=com.docker.compose.service={config.compose_service}",
                                 "--filter", "label=com.docker.compose.oneoff=False"])
        except EngineError as error:
            raise Refused("caller: the container lookup failed") from error
        if len(found) != 1 or _FULL_ID.fullmatch(found[0]) is None:
            raise Refused("caller: not exactly one controller container")
        return found[0]

    def container_pid(self, cid: str) -> int:
        """`State.Pid` of a running container (the host pid of its init); EngineError when it does not run."""
        if _FULL_ID.fullmatch(cid) is None:
            raise EngineError("not a container id")
        try:
            pid = int(self._inspect(cid, "{{.State.Pid}}"))
        except ValueError as error:
            raise EngineError("a container has no process id") from error
        if pid <= 0:
            raise EngineError("a container is not running")
        return pid

    def _leftovers(self) -> tuple[dict[str, str], set[str]]:
        containers: dict[str, str] = {}
        for selector in (f"label={LABEL}=1", "name=tvr-"):
            for line in self._lines(["ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}",
                                     "--filter", selector]):
                cid, _, names = line.partition(" ")
                if selector.startswith("label=") or any(_NAME.fullmatch(item) for item in names.split(",")):
                    containers[cid] = names
        volumes: set[str] = set()
        for selector in (f"label={LABEL}=1", "name=tvr-"):
            for name in self._lines(["volume", "ls", "--format", "{{.Name}}", "--filter", selector]):
                if selector.startswith("label=") or _VOLUME.fullmatch(name):
                    volumes.add(name)
        return containers, volumes

    def reconcile(self) -> None:
        """Remove every object of an earlier job (by label or by name pattern) and fail unless none is left."""
        try:
            containers, volumes = self._leftovers()
            if containers:
                self._call(["rm", "-f", *sorted(containers)])
            if volumes:
                self._call(["volume", "rm", "-f", *sorted(volumes)])
            containers, volumes = self._leftovers()
        except EngineError as error:
            raise CleanupFailed("cleanup could not be confirmed") from error
        if containers or volumes:
            raise CleanupFailed("objects of an earlier job are still present")

    # -- one job ---------------------------------------------------------------------------------------------

    def _running_pid(self, cid: str) -> int:
        """`container_pid`, waiting a bounded time for a container that was started but does not run yet."""
        for attempt in range(START_ATTEMPTS):
            try:
                return self.container_pid(cid)
            except EngineError as error:
                if str(error) != "a container is not running" or attempt == START_ATTEMPTS - 1:
                    raise
            self._sleep(START_STEP)
        raise EngineError("a container is not running")

    def check_unit(self, job: Job) -> None:
        """Refuse the job unless the live slice holds the configured limits and the holder runs below it."""
        config = self.config
        directory = self._cgroup_root / config.slice
        # First the holder (it may take a moment to run), then the limits, so they are read right before the holder
        # is confirmed.
        pid = self._running_pid(job.holder_id) if job.holder_id else 0

        def read(name: str) -> str:
            try:
                return (directory / name).read_text().strip()
            except OSError as error:
                raise EngineError("the slice cgroup cannot be read") from error

        quota, _, period = read("cpu.max").partition(" ")
        try:
            cpu_ok = int(period) > 0 and int(quota) == config.unit.cpus * int(period)
        except ValueError:
            cpu_ok = False
        if (read("memory.max") != str(config.unit.memory_bytes) or read("memory.swap.max") != "0"
                or read("pids.max") != str(config.unit.processes) or not cpu_ok):
            raise EngineError("the slice limits differ from the configured unit")
        try:
            lines = (self._proc / str(pid) / "cgroup").read_text().splitlines()
        except OSError as error:
            raise EngineError("the holder cgroup cannot be read") from error
        paths = [line.split(":", 2)[2] for line in lines if line.startswith("0::")]
        if len(paths) != 1 or not paths[0].startswith(f"/{config.slice}/") or ".." in paths[0].split("/"):
            raise EngineError("the holder runs outside the slice")

    def start_job(self, request: Request, job_id: str, cancelled: Any) -> Job:
        """Create the volume and the holder and start the holder. On failure everything made is removed first."""
        if _JOB_ID.fullmatch(job_id) is None:
            raise EngineError("not a job id")
        job = Job(self, request, job_id, cancelled)
        try:
            job._begin()
        except BaseException as error:
            try:
                job.close()
            except CleanupFailed as cleanup:
                raise cleanup from error
            raise
        return job

    # -- argument lists (no value comes from the request except paths, argv, env and limits) ---------------------

    def _labels(self, job_id: str) -> list[str]:
        return ["--label", f"{LABEL}=1", "--label", f"{JOB_LABEL}={job_id}"]

    def volume_args(self, request: Request, job_id: str) -> list[str]:
        config = self.config
        size = request.limits.scratch_bytes - 16 * MIB
        options = (f"size={size},nr_inodes=200000,mode=0700,uid={config.workload_uid},"
                   f"gid={config.workload_gid},nosuid,nodev")
        return ["volume", "create", "--driver", "local", "--opt", "type=tmpfs", "--opt", "device=tmpfs",
                "--opt", f"o={options}", *self._labels(job_id), f"tvr-{job_id}"]

    def holder_args(self, request: Request, job_id: str) -> list[str]:
        config = self.config
        limits = request.limits
        return ["create", "-i", "--name", f"tvr-{job_id}-hold", *self._labels(job_id),
                "--cgroup-parent", config.slice, "--oom-score-adj=-500", "--pull", "never", "--network", "none",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
                "--user", f"{config.workload_uid}:{config.workload_gid}", "--pids-limit", "64", "--cpus", "1",
                "--memory", str(limits.scratch_bytes + 256 * MIB), "--log-driver", "none", "--no-healthcheck",
                "--ipc", "private", "--cgroupns", "private", "--ulimit", "core=1", "--ulimit", "nofile=1024:1024",
                "--mount", f"type=volume,source=tvr-{job_id},target=/stage",
                "--mount", f"type=bind,source={config.package_dir},target=/opt/tvr,readonly",
                "--entrypoint", "timeout", config.image, "-s", "KILL", str(limits.seconds + 60), config.python,
                "-I", "-c", _HOLDER_CODE, str(limits.scratch_bytes)]

    def command_args(self, request: Request, job_id: str, image_env: list[str]) -> list[str]:
        config = self.config
        limits = request.limits
        memory = str(limits.memory_bytes)
        volume = f"tvr-{job_id}"
        args = ["create", "--name", f"tvr-{job_id}-run", *self._labels(job_id),
                "--cgroup-parent", config.slice, "--pull", "never", "--init",
                "--user", f"{config.workload_uid}:{config.workload_gid}", "--network", "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--read-only", "--ipc", "private", "--cgroupns", "private",
                "--pids-limit", str(limits.processes), "--cpus", str(limits.cpus), "--memory", memory,
                "--memory-swap", memory, "--shm-size", "16m", "--log-driver", "none", "--no-healthcheck",
                "--ulimit", "core=1", "--ulimit", "msgqueue=0", "--ulimit", "nofile=1024:1024"]
        for subpath, target in (("tmp", "/tmp"), ("project", request.project), ("home", request.home)):
            args += ["--mount", (f"type=volume,source={volume},target={target},volume-subpath={subpath},"
                                 "volume-nocopy")]
        for mount in config.ro_mounts:
            args += ["--mount", f"type=bind,source={mount.source},target={mount.target},readonly"]
        args += ["-w", request.project]
        for name in image_env:
            args += ["-e", name]
        args += ["--entrypoint", "/usr/bin/env", config.image, "-i",
                 *(f"{name}={value}" for name, value in sorted(request.env.items())),
                 "timeout", "-s", "KILL", str(limits.seconds + 30), *request.argv]
        return args

    def image_env_names(self) -> list[str]:
        result = self._call(["image", "inspect", "--format", "{{json .Config.Env}}", self.config.image])
        if result.returncode != 0:
            raise EngineError("the image cannot be inspected")
        try:
            entries = json.loads(result.stdout) or []
        except ValueError as error:
            raise EngineError("the image environment is unreadable") from error
        if not isinstance(entries, list) or not all(isinstance(item, str) for item in entries):
            raise EngineError("the image environment is unreadable")
        names = sorted({item.split("=", 1)[0] for item in entries if item.split("=", 1)[0]})
        if any(name in self._env for name in names):
            # `-e NAME` would copy the launcher's own value into the container: refuse, never pass it on.
            raise EngineError("the image environment collides with the launcher environment")
        return names


class Job:
    """One verification: a volume, a holder (attached) and later the command container."""

    def __init__(self, engine: Engine, request: Request, job_id: str, cancelled: Any) -> None:
        self._engine = engine
        self.request = request
        self.id = job_id
        self._cancelled_source = cancelled
        self.volume = f"tvr-{job_id}"
        self.holder_name = f"tvr-{job_id}-hold"
        self.command_name = f"tvr-{job_id}-run"
        self.holder: Any = None
        self.holder_id: str | None = None
        self.command_id: str | None = None
        self.command: Any = None
        # Set by the launcher; `command_result` refuses an outcome while one of them is set.
        self.deadline_passed = threading.Event()
        self.output_exceeded = threading.Event()
        self._killed = threading.Event()
        self._lock = threading.Lock()

    def _cancelled(self) -> bool:
        source = self._cancelled_source
        flag = source() if callable(source) else bool(source and source.is_set())
        return bool(flag) or self._killed.is_set()

    def _check_cancel(self) -> None:
        if self._cancelled():
            raise EngineError("the job was cancelled")

    def _begin(self) -> None:
        engine = self._engine
        self._check_cancel()
        result = engine._call(engine.volume_args(self.request, self.id))
        if result.returncode != 0:
            raise EngineError("the volume could not be created")
        self._check_cancel()
        holder_id = engine._create(engine.holder_args(self.request, self.id))
        with self._lock:
            self.holder_id = holder_id
        self._check_cancel()
        process = engine._start_process(["start", "-a", "-i", holder_id], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        with self._lock:
            self.holder = process
        if process.poll() is not None:
            raise EngineError("the holder did not start")
        self._check_cancel()

    def start_command(self) -> Any:
        engine = self._engine
        self._check_cancel()
        command_id = engine._create(engine.command_args(self.request, self.id, engine.image_env_names()))
        with self._lock:
            self.command_id = command_id
        self._check_cancel()
        process = engine._start_process(["start", "-a", command_id], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with self._lock:
            self.command = process
        return process

    def command_result(self) -> tuple[int, bool]:
        """Status and OOM flag, only for a container that ran to its end with no cancel, deadline or flood."""
        if self._cancelled() or self.deadline_passed.is_set() or self.output_exceeded.is_set():
            raise EngineError("the command was cancelled or exceeded a limit")
        if self.command_id is None:
            raise EngineError("the command did not run")
        text = self._engine._inspect(self.command_id, "{{json .State}}")
        if self._cancelled() or self.deadline_passed.is_set() or self.output_exceeded.is_set():
            raise EngineError("the command was cancelled or exceeded a limit")
        try:
            state = json.loads(text)
        except ValueError as error:
            raise EngineError("the command state is unreadable") from error
        if (not isinstance(state, dict) or state.get("Status") != "exited" or state.get("StartedAt") in (None, _ZERO_TIME)
                or state.get("Error") or type(state.get("ExitCode")) is not int
                or type(state.get("OOMKilled")) is not bool):
            raise EngineError("the command did not run to its end")
        return state["ExitCode"], state["OOMKilled"]

    def remove_command(self) -> None:
        self._engine._remove_container(self.command_name, self.command_id)

    def kill_command(self) -> None:
        if self.command_id is None:
            return
        result = self._engine._call(["kill", self.command_id])
        stderr = result.stderr or ""
        if result.returncode != 0 and "No such container" not in stderr and "is not running" not in stderr:
            raise EngineError("the command could not be killed")

    def _end_local(self) -> None:
        with self._lock:
            processes = [item for item in (self.holder, self.command) if item is not None]
        for process in processes:
            try:
                process.kill()
            except (OSError, ValueError):
                pass

    def kill(self) -> None:
        """Thread-safe and repeatable: end the local docker processes and remove both containers by ID."""
        self._killed.set()
        self._end_local()
        with self._lock:
            targets = [self.holder_id or self.holder_name, self.command_id or self.command_name]
        for ref in targets:
            try:
                self._engine._call(["rm", "-f", ref], timeout=10)
            except EngineError:
                pass

    def close(self) -> None:
        """Remove containers and volume and confirm; CleanupFailed when anything is left."""
        self._killed.set()
        self._end_local()
        with self._lock:
            processes = [item for item in (self.holder, self.command) if item is not None]
        for process in processes:
            for stream in (getattr(process, "stdin", None), getattr(process, "stdout", None),
                           getattr(process, "stderr", None)):
                try:
                    if stream is not None:
                        stream.close()
                except (OSError, ValueError):
                    pass
            try:
                process.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
        engine = self._engine
        failed = False
        for remove in (lambda: engine._remove_container(self.command_name, self.command_id),
                       lambda: engine._remove_container(self.holder_name, self.holder_id),
                       lambda: engine._remove_volume(self.volume)):
            try:
                remove()
            except EngineError:
                failed = True
        if failed:
            raise CleanupFailed("cleanup could not be confirmed")
