"""The Docker engine of the verify runner against a fake docker (plan 153, section 3.7): argument lists, failure
at every step, confirmed removal, reconcile, unit check and preflight. No Docker daemon is needed."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import threading

import pytest
import verify_runner_support as support
from tld_verify_runner import config as config_module
from tld_verify_runner import engine as engine_module
from tld_verify_runner import request as request_module
from tld_verify_runner.engine import CleanupFailed, Engine, EngineError
from tld_verify_runner.request import Refused

JOB = "0123456789ab"
HOLDER = "a" * 64
COMMAND = "b" * 64
CALLER = "c" * 64
GOOD_INFO = {"ServerVersion": "27.1.0", "CgroupVersion": "2", "CgroupDriver": "systemd",
             "SecurityOptions": ["name=seccomp,profile=builtin", "name=cgroupns"], "MemoryLimit": True,
             "SwapLimit": True}
GOOD_SLICE = "LoadState=loaded\nMemoryMax=2147483648\nMemorySwapMax=0\nTasksMax=64\nCPUQuotaPerSecUSec=1s\n"


def make_config(**changes):
    data = support.launcher_config(**changes)
    path = support_tmp / "launcher.json"
    path.write_text(json.dumps(data))
    path.chmod(0o644)
    return config_module.load(path, require_root=False)


support_tmp = None


@pytest.fixture(autouse=True)
def _tmp(tmp_path):
    global support_tmp
    support_tmp = tmp_path
    yield


def request(**changes):
    data = support.verify_request()
    data.update(changes)
    return request_module.validate(data, make_config())


class FakeProc:
    def __init__(self, argv, exit_code=None):
        self.argv = argv
        self.returncode = exit_code
        self.killed = False
        self.stdin = None
        self.stdout = None
        self.stderr = None

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class FakeDocker:
    """Containers and volumes in memory; `fail` maps a call key to "error" or "timeout"."""

    def __init__(self):
        self.calls = []
        self.run_kwargs = []
        self.procs = []
        self.containers = {}   # id -> dict(name, labels, state)
        self.volumes = {}      # name -> labels
        self.fail = {}
        self.info = copy.deepcopy(GOOD_INFO)
        self.slice_output = GOOD_SLICE
        self.image = {"Env": ["PATH=/usr/bin", "LANG=C", "PYTHON_VERSION=3.13"], "Volumes": None}
        self.rm_keeps = False          # rm exits 0 but the object stays
        self.rm_no_such = False        # rm answers "No such container" (and removes nothing)
        self.list_fails = False
        self.holder_exits = False
        self.popen_error = None
        self.next_ids = iter([HOLDER, COMMAND, "d" * 64, "e" * 64])
        self.compose = [CALLER]
        self.start_failures = {}

    # -- helpers
    def key(self, argv):
        words = argv[1:]
        if words[:1] == ["volume"]:
            return "volume " + words[1]
        if words[:2] == ["image", "inspect"]:
            return "image inspect"
        if words[:1] == ["create"]:
            name = words[words.index("--name") + 1]
            return "create " + name.rsplit("-", 1)[-1]
        return words[0]

    def result(self, code=0, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err)

    def run(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.run_kwargs.append(kwargs)
        if argv[0] == "systemctl":
            return self.result(out=self.slice_output)
        key = self.key(argv)
        mode = self.fail.get(key)
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        if mode == "error":
            return self.result(1, err="boom")
        if mode == "oserror":
            raise OSError("exec")
        words = argv[1:]
        if key == "info":
            return self.result(out=json.dumps(self.info))
        if key == "image inspect":
            if "{{json .Config.Env}}" in words:
                return self.result(out=json.dumps(self.image["Env"]))
            return self.result(out=json.dumps(self.image))
        if key == "volume create":
            name = words[-1]
            self.volumes[name] = {words[i + 1] for i, w in enumerate(words) if w == "--label"}
            return self.result(out=name)
        if key == "volume rm":
            for name in words[3:]:
                if not self.rm_keeps:
                    self.volumes.pop(name, None)
            return self.result()
        if key == "volume ls":
            if self.list_fails:
                return self.result(1, err="no")
            selector = words[words.index("--filter") + 1]
            names = []
            for name, labels in self.volumes.items():
                if selector.startswith("label=") and selector[6:] in labels or selector.startswith("name=") and selector[5:] in name:
                    names.append(name)
            return self.result(out="\n".join(names))
        if key.startswith("create "):
            name = words[words.index("--name") + 1]
            cid = next(self.next_ids)
            labels = {words[i + 1] for i, w in enumerate(words) if w == "--label"}
            self.containers[cid] = {"name": name, "labels": labels, "state": {
                "Status": "created", "StartedAt": engine_module._ZERO_TIME, "Error": "", "ExitCode": 0,
                "OOMKilled": False, "Pid": 0}}
            return self.result(out=cid + "\n")
        if key == "rm":
            if self.rm_no_such:
                return self.result(1, err="Error: No such container: x")
            if not self.rm_keeps:
                for ref in words[2:]:
                    for cid in [c for c, v in self.containers.items() if c == ref or v["name"] == ref]:
                        del self.containers[cid]
            return self.result()
        if key == "kill":
            return self.result()
        if key == "ps":
            if "--filter" in words and any(w.startswith("label=com.docker.compose") for w in words):
                return self.result(out="\n".join(self.compose))
            if self.list_fails:
                return self.result(1, err="no")
            selector = words[words.index("--filter") + 1]
            fmt = words[words.index("--format") + 1]
            lines = []
            for cid, item in self.containers.items():
                if selector.startswith("label=") and selector[6:] in item["labels"] or selector.startswith("name=") and selector[5:] in item["name"]:
                    lines.append(f"{cid} {item['name']}" if "ID" in fmt else item["name"])
            return self.result(out="\n".join(lines))
        if key == "inspect":
            ref = words[-1]
            template = words[words.index("--format") + 1]
            item = self.containers.get(ref)
            if item is None:
                return self.result(1, err="No such container")
            if template == "{{.State.Pid}}":
                return self.result(out=str(item["state"]["Pid"]))
            return self.result(out=json.dumps(item["state"]))
        if key == "start":
            cid = words[-1]
            item = self.containers.get(cid)
            if item is None or self.start_failures.get(item["name"]):
                return self.result(125, err="start failed")
            return self.result()
        raise AssertionError(f"unexpected call {argv}")

    def popen(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.run_kwargs.append(kwargs)
        if self.popen_error is not None:
            raise self.popen_error
        cid = argv[-1]
        key = "start " + (self.containers.get(cid, {}).get("name", "?").rsplit("-", 1)[-1])
        if self.fail.get(key) == "error":
            proc = FakeProc(argv, 125)
        else:
            proc = FakeProc(argv, 1 if self.holder_exits and cid == HOLDER else None)
            if cid in self.containers:
                self.containers[cid]["state"].update(Status="running", StartedAt="2026-01-01T00:00:00Z", Pid=4242)
        self.procs.append(proc)
        return proc


@pytest.fixture
def docker(tmp_path):
    return FakeDocker()


@pytest.fixture
def engine(docker, tmp_path):
    cgroup = tmp_path / "cgroup"
    proc = tmp_path / "proc"
    return Engine(make_config(), docker.run, docker.popen, cgroup_root=cgroup, proc=proc)


def verbs(docker):
    return [call[1:3] if call[1] in ("volume", "image") else call[1:2] for call in docker.calls if call[0] != "systemctl"]


def started(docker):
    return [call for call in docker.calls if call[1] == "start"]


def settle(docker, engine, job):
    """After close(): nothing is left in the fake daemon."""
    job.close()
    assert docker.containers == {} and docker.volumes == {}


# -- exact argument lists -------------------------------------------------------------------------------------

LABELS = ["--label", "tld.verify-runner=1", "--label", f"tld.verify-runner.job={JOB}"]


def test_volume_holder_and_command_argument_lists_are_exact(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    process = job.start_command()
    volume, holder, start_holder, image_env, command, start_command = docker.calls
    docker_bin = "/usr/bin/docker"
    assert volume == [docker_bin, "volume", "create", "--driver", "local", "--opt", "type=tmpfs", "--opt",
                      "device=tmpfs", "--opt",
                      "o=size=520093696,nr_inodes=200000,mode=0700,uid=1000,gid=1000,nosuid,nodev", *LABELS,
                      f"tvr-{JOB}"]
    assert holder == [docker_bin, "create", "-i", "--name", f"tvr-{JOB}-hold", *LABELS,
                      "--cgroup-parent", "tldverify.slice", "--oom-score-adj=-500", "--pull", "never",
                      "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                      "--read-only", "--user", "1000:1000", "--pids-limit", "64", "--cpus", "1",
                      "--memory", str(512 * 1024**2 + 256 * 1024**2), "--log-driver", "none", "--no-healthcheck",
                      "--ipc", "private", "--cgroupns", "private", "--ulimit", "core=1",
                      "--ulimit", "nofile=1024:1024",
                      "--mount", f"type=volume,source=tvr-{JOB},target=/stage",
                      "--mount", "type=bind,source=/usr/local/lib/tld-verify-runner,target=/opt/tvr,readonly",
                      "--entrypoint", "timeout", "sha256:" + "ab" * 32, "-s", "KILL", "3660", "/usr/bin/python3",
                      "-I", "-c", engine_module._HOLDER_CODE, str(512 * 1024**2)]
    assert start_holder == [docker_bin, "start", "-a", "-i", HOLDER]
    assert image_env[1:3] == ["image", "inspect"]
    project, home = "/tmp/tld-verify-ab12_cd/project", "/tmp/tld-verify-ab12_cd/runtime"
    env = sorted(support.verify_request()["env"].items())
    assert command == [
        docker_bin, "create", "--name", f"tvr-{JOB}-run", *LABELS, "--cgroup-parent", "tldverify.slice",
        "--pull", "never", "--init", "--user", "1000:1000", "--network", "none", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--read-only", "--ipc", "private", "--cgroupns", "private",
        "--pids-limit", "64", "--cpus", "1", "--memory", "2147483648", "--memory-swap", "2147483648",
        "--shm-size", "16m", "--log-driver", "none", "--no-healthcheck", "--ulimit", "core=1",
        "--ulimit", "msgqueue=0", "--ulimit", "nofile=1024:1024",
        "--mount", f"type=volume,source=tvr-{JOB},target=/tmp,volume-subpath=tmp,volume-nocopy",
        "--mount", f"type=volume,source=tvr-{JOB},target={project},volume-subpath=project,volume-nocopy",
        "--mount", f"type=volume,source=tvr-{JOB},target={home},volume-subpath=home,volume-nocopy",
        "--mount", "type=bind,source=/opt/tools,target=/opt/tools,readonly", "-w", project,
        "-e", "LANG", "-e", "PATH", "-e", "PYTHON_VERSION",
        "--entrypoint", "/usr/bin/env", "sha256:" + "ab" * 32, "-i", *(f"{k}={v}" for k, v in env),
        "timeout", "-s", "KILL", "3630", project + "/.venv/bin/python", "-m", "pytest"]
    assert start_command == [docker_bin, "start", "-a", COMMAND]
    assert process.argv == start_command
    assert docker.procs[0].argv == start_holder


def test_image_variables_are_bare_and_removed_from_the_child_environment(docker, engine, monkeypatch):
    monkeypatch.setenv("PYTHON_VERSION", "host")
    monkeypatch.setenv("DOCKER_HOST", "unix:///x.sock")
    fresh = Engine(make_config(), docker.run, docker.popen, cgroup_root=support_tmp, proc=support_tmp)
    job = fresh.start_job(request(), JOB, threading.Event())
    job.start_command()
    create = next(call for call in docker.calls if call[1] == "create" and f"tvr-{JOB}-run" in call)
    index = docker.calls.index(create)
    env = docker.run_kwargs[index]["env"]
    assert set(env) == {"DOCKER_CONFIG", "DOCKER_HOST"}
    assert all(not item.startswith("-e") or item == "-e" for item in create)
    assert [create[i + 1] for i, item in enumerate(create) if item == "-e"] == ["LANG", "PATH", "PYTHON_VERSION"]
    assert "=" not in "".join(create[i + 1] for i, item in enumerate(create) if item == "-e")


@pytest.mark.parametrize("name", ["DOCKER_CONFIG", "DOCKER_HOST"])
def test_an_image_variable_that_the_launcher_itself_uses_is_refused(docker, monkeypatch, name):
    monkeypatch.setenv("DOCKER_HOST", "unix:///x.sock")
    fresh = Engine(make_config(), docker.run, docker.popen)
    docker.image["Env"] = [f"{name}=from-image"]
    job = fresh.start_job(request(), JOB, threading.Event())
    with pytest.raises(EngineError):
        job.start_command()
    assert not any(c[1] == "create" and f"tvr-{JOB}-run" in c for c in docker.calls)
    settle(docker, fresh, job)


def test_the_docker_config_directory_is_empty(engine):
    import os
    assert os.listdir(engine._env["DOCKER_CONFIG"]) == []


def test_run_and_rm_never_occur_and_no_shell_is_used(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    job.start_command()
    job.kill_command()
    job.remove_command()
    job.close()
    engine.reconcile()
    engine.preflight()
    for call in docker.calls:
        assert call[1] != "run" and "--rm" not in call
    for kwargs in docker.run_kwargs:
        assert not kwargs.get("shell")
    assert all(isinstance(call, list) for call in docker.calls)


def test_only_paths_argv_env_and_limits_come_from_the_request(docker, engine):
    other = support.verify_request()
    other["project"] = "/tmp/tld-verify-zz99/project"
    other["home"] = "/tmp/tld-verify-zz99/runtime"
    other["argv"] = ["/usr/bin/true", "x"]
    other["env"] = support.env_for(other["home"], CI="0")
    other["limits"] = dict(support.LIMITS, seconds=100, log_bytes=1000, scratch_bytes=100 * 1024**2)
    first = request()
    second = request_module.validate(other, make_config())
    allowed_after = {"--mount", "-w", "--memory", "--memory-swap", "--pids-limit", "--cpus"}
    for builder in (lambda r: engine.volume_args(r, JOB), lambda r: engine.holder_args(r, JOB),
                    lambda r: engine.command_args(r, JOB, ["PATH"])):
        a, b = builder(first), builder(second)
        image = a.index("sha256:" + "ab" * 32) if "sha256:" + "ab" * 32 in a else len(a)
        for index, (left, right) in enumerate(zip(a, b)):
            if left != right and index < image:
                assert a[index - 1] in allowed_after | {"--opt"}, (a[index - 1], left)


# -- failure at every step ------------------------------------------------------------------------------------

STAGES = ["volume create", "create hold", "start hold", "create run"]


CASES = [(stage, mode) for stage in STAGES for mode in ("error", "timeout", "oserror")
         if stage != "start hold" or mode == "error"]   # a start is a local process: only an immediate exit shows


@pytest.mark.parametrize("stage,mode", CASES)
def test_a_failure_at_any_step_starts_nothing_more_and_leaves_nothing(docker, engine, stage, mode):
    docker.fail[stage] = mode
    job = None
    with pytest.raises(EngineError):
        job = engine.start_job(request(), JOB, threading.Event())
        job.start_command()
    names = [c[1] for c in docker.calls]
    if stage.startswith("volume"):
        assert "create" not in names and "start" not in names
    if stage == "create hold":
        assert "start" not in names
    if stage == "create run":
        assert not any(c[1:2] == ["start"] and c[-1] == COMMAND for c in docker.calls)
    if job is None:
        assert docker.containers == {} and docker.volumes == {}
    else:
        settle(docker, engine, job)
    # Whatever happened, nothing runs: no process is left and no `run` verb was used.
    assert all(p.killed or p.returncode is not None for p in docker.procs) or stage == "create run"


def test_a_command_whose_start_failed_is_a_runner_failure_not_a_status(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    docker.fail["start run"] = "error"
    process = job.start_command()
    assert process.returncode == 125
    with pytest.raises(EngineError):
        job.command_result()      # the container is still `created`: it never ran
    settle(docker, engine, job)


def test_a_holder_that_exits_at_once_is_an_engine_error_and_is_removed(docker, engine):
    docker.holder_exits = True
    with pytest.raises(EngineError):
        engine.start_job(request(), JOB, threading.Event())
    assert docker.containers == {} and docker.volumes == {}


@pytest.mark.parametrize("error", [OSError("exec"), ValueError("embedded null")])
def test_a_process_that_cannot_be_started_is_an_engine_error(docker, engine, error):
    docker.popen_error = error
    with pytest.raises(EngineError):
        engine.start_job(request(), JOB, threading.Event())
    assert docker.containers == {} and docker.volumes == {}


def test_a_command_that_cannot_be_started_is_an_engine_error(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    docker.popen_error = OSError("argument list too long")
    with pytest.raises(EngineError):
        job.start_command()
    settle(docker, engine, job)


def test_cleanup_that_fails_during_start_raises_cleanup_failed(docker, engine):
    docker.fail["create hold"] = "error"
    docker.rm_keeps = True
    docker.volumes.clear()
    with pytest.raises(CleanupFailed):
        engine.start_job(request(), JOB, threading.Event())


def test_no_call_is_made_once_cancelled_and_nothing_is_started(docker, engine):
    flag = threading.Event()
    flag.set()
    with pytest.raises(EngineError):
        engine.start_job(request(), JOB, flag)
    assert not any(c[1] in ("create", "start") for c in docker.calls)
    cancelled_later = {"value": False}
    job = engine.start_job(request(), JOB, lambda: cancelled_later["value"])
    cancelled_later["value"] = True
    with pytest.raises(EngineError):
        job.start_command()
    assert not any(c[1] == "create" and f"tvr-{JOB}-run" in c for c in docker.calls)
    job.close()


def test_a_cancel_between_create_and_start_of_the_command_starts_nothing(docker, engine):
    state = {"flag": False}
    job = engine.start_job(request(), JOB, lambda: state["flag"])
    real = docker.run

    def trip(argv, **kwargs):
        result = real(argv, **kwargs)
        if argv[1] == "create":
            state["flag"] = True
        return result
    engine._run = trip
    with pytest.raises(EngineError):
        job.start_command()
    assert not any(c[1:2] == ["start"] and c[-1] == COMMAND for c in docker.calls)
    settle(docker, engine, job)


def test_a_job_id_must_be_twelve_hex_digits(engine):
    with pytest.raises(EngineError):
        engine.start_job(request(), "../x", threading.Event())


# -- kill ----------------------------------------------------------------------------------------------------

def test_kill_ends_the_attached_processes_even_when_the_daemon_knows_no_container(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    process = job.start_command()
    docker.rm_no_such = True
    job.kill()
    job.kill()
    assert docker.procs[0].killed and process.killed
    docker.rm_no_such = False
    docker.fail["rm"] = "timeout"
    job.kill()
    assert docker.procs[0].killed
    docker.fail.clear()
    settle(docker, engine, job)


def test_kill_before_anything_is_created_removes_by_name(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    job.command_id = None
    job.kill()
    assert any(c[1] == "rm" and c[-1] == f"tvr-{JOB}-run" for c in docker.calls)
    job.close()


# -- command_result ------------------------------------------------------------------------------------------

def run_command(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    job.start_command()
    return job


def test_command_result_returns_status_and_oom_of_an_exited_container(docker, engine):
    job = run_command(docker, engine)
    docker.containers[COMMAND]["state"].update(Status="exited", ExitCode=3, OOMKilled=True)
    assert job.command_result() == (3, True)
    docker.containers[COMMAND]["state"].update(ExitCode=0, OOMKilled=False)
    assert job.command_result() == (0, False)


@pytest.mark.parametrize("changes", [
    {"Status": "created", "StartedAt": engine_module._ZERO_TIME},
    {"Status": "exited", "StartedAt": engine_module._ZERO_TIME},
    {"Status": "exited", "Error": "OCI runtime create failed"},
    {"Status": "dead"},
    {"Status": "running"},
    {"Status": "exited", "ExitCode": "0"},
], ids=["created", "never-started", "start-error", "dead", "running", "bad-code"])
def test_command_result_refuses_a_container_that_did_not_run_to_its_end(docker, engine, changes):
    job = run_command(docker, engine)
    docker.containers[COMMAND]["state"].update(Status="exited", StartedAt="2026-01-01T00:00:00Z")
    docker.containers[COMMAND]["state"].update(changes)
    with pytest.raises(EngineError):
        job.command_result()


def test_command_result_refuses_a_missing_container_and_a_command_that_never_started(docker, engine):
    job = engine.start_job(request(), JOB, threading.Event())
    with pytest.raises(EngineError):
        job.command_result()
    job.start_command()
    del docker.containers[COMMAND]
    with pytest.raises(EngineError):
        job.command_result()


@pytest.mark.parametrize("flag", ["cancel", "deadline", "output"])
def test_command_result_refuses_when_a_flag_is_set(docker, engine, flag):
    cancel = threading.Event()
    job = engine.start_job(request(), JOB, cancel)
    job.start_command()
    docker.containers[COMMAND]["state"].update(Status="exited")
    {"cancel": cancel, "deadline": job.deadline_passed, "output": job.output_exceeded}[flag].set()
    with pytest.raises(EngineError):
        job.command_result()


# -- removal is confirmed ------------------------------------------------------------------------------------

@pytest.mark.parametrize("trouble", ["stays-listed", "rm-timeout", "listing-fails"])
def test_removal_is_confirmed_not_assumed(docker, engine, trouble):
    job = run_command(docker, engine)
    if trouble == "stays-listed":
        docker.rm_keeps = True
    elif trouble == "rm-timeout":
        docker.fail["rm"] = "timeout"
    else:
        docker.list_fails = True
    with pytest.raises(EngineError):
        job.remove_command()
    with pytest.raises(CleanupFailed):
        job.close()


def test_a_missing_container_with_an_empty_listing_counts_as_removed(docker, engine):
    job = run_command(docker, engine)
    docker.containers.pop(COMMAND)
    docker.rm_no_such = True
    job.remove_command()
    docker.containers.pop(HOLDER)
    docker.volumes.clear()
    job.close()


def test_a_volume_that_stays_makes_close_fail(docker, engine):
    job = run_command(docker, engine)
    docker.fail["volume rm"] = "error"
    with pytest.raises(CleanupFailed):
        job.close()
    docker.fail.clear()
    job.close()
    assert docker.containers == {} and docker.volumes == {}


def test_close_removes_all_three_objects_and_raises_when_one_fails(docker, engine):
    job = run_command(docker, engine)
    assert len(docker.containers) == 2 and len(docker.volumes) == 1
    job.close()
    assert docker.containers == {} and docker.volumes == {}
    again = FakeDocker()
    other = Engine(make_config(), again.run, again.popen)
    second = other.start_job(request(), JOB, threading.Event())
    second.start_command()
    again.fail["rm"] = "error"
    with pytest.raises(CleanupFailed):
        second.close()


def test_kill_command_kills_by_id_and_tolerates_a_stopped_container(docker, engine):
    job = run_command(docker, engine)
    job.kill_command()
    assert docker.calls[-1][1:] == ["kill", COMMAND]
    docker.fail["kill"] = "error"
    with pytest.raises(EngineError):
        job.kill_command()


# -- reconcile (scenario: The launcher restarts) --------------------------------------------------------------

def test_reconcile_removes_every_labelled_object(docker, engine):
    for cid, name in (("1" * 64, "tvr-111111111111-hold"), ("2" * 64, "tvr-111111111111-run")):
        docker.containers[cid] = {"name": name, "labels": {"tld.verify-runner=1"}, "state": {}}
    docker.volumes["tvr-111111111111"] = {"tld.verify-runner=1"}
    docker.volumes["odd-labelled"] = {"tld.verify-runner=1"}
    engine.reconcile()
    assert docker.containers == {} and docker.volumes == {}


def test_reconcile_removes_an_unlabelled_volume_and_container_with_a_job_name(docker, engine):
    docker.volumes["tvr-aaaaaaaaaaaa"] = set()
    docker.containers["3" * 64] = {"name": "tvr-aaaaaaaaaaaa-run", "labels": set(), "state": {}}
    docker.volumes["tvr-short"] = set()
    docker.containers["4" * 64] = {"name": "tvr-notahexjobname-run", "labels": set(), "state": {}}
    docker.containers["5" * 64] = {"name": "web", "labels": set(), "state": {}}
    engine.reconcile()
    assert set(docker.volumes) == {"tvr-short"}
    assert set(docker.containers) == {"4" * 64, "5" * 64}


def test_the_launcher_restarts_and_reconcile_clears_what_it_made_before(docker, engine):
    run_command(docker, engine)
    assert docker.containers and docker.volumes
    restarted = Engine(make_config(), docker.run, docker.popen)
    restarted.reconcile()
    assert docker.containers == {} and docker.volumes == {}


@pytest.mark.parametrize("trouble", ["stays", "listing"])
def test_reconcile_fails_unless_the_listing_is_empty_afterwards(docker, engine, trouble):
    docker.volumes["tvr-bbbbbbbbbbbb"] = set()
    if trouble == "stays":
        docker.rm_keeps = True
    else:
        docker.list_fails = True
    with pytest.raises(CleanupFailed):
        engine.reconcile()


def test_reconcile_with_nothing_left_is_quiet(docker, engine):
    engine.reconcile()
    assert not any(c[1] == "rm" or c[1:3] == ["volume", "rm"] for c in docker.calls)


# -- check_unit ----------------------------------------------------------------------------------------------

@pytest.fixture
def unit(tmp_path, docker, engine):
    cgroup = tmp_path / "cgroup" / "tldverify.slice"
    cgroup.mkdir(parents=True)
    for name, value in (("memory.max", "2147483648"), ("memory.swap.max", "0"), ("pids.max", "64"),
                        ("cpu.max", "100000 100000")):
        (cgroup / name).write_text(value + "\n")
    (tmp_path / "proc" / "4242").mkdir(parents=True)
    (tmp_path / "proc" / "4242" / "cgroup").write_text("0::/tldverify.slice/docker-" + HOLDER + ".scope\n")
    return cgroup


def test_check_unit_accepts_a_matching_slice_and_a_holder_below_it(docker, engine, unit):
    job = engine.start_job(request(), JOB, threading.Event())
    engine.check_unit(job)


@pytest.mark.parametrize("name,value", [("memory.max", "max"), ("memory.max", "1073741824"),
                                        ("memory.swap.max", "max"), ("pids.max", "128"),
                                        ("cpu.max", "200000 100000"), ("cpu.max", "max 100000")])
def test_check_unit_refuses_a_differing_value(docker, engine, unit, name, value):
    (unit / name).write_text(value + "\n")
    job = engine.start_job(request(), JOB, threading.Event())
    with pytest.raises(EngineError):
        engine.check_unit(job)


def test_check_unit_refuses_a_missing_slice(docker, engine, unit):
    for item in unit.iterdir():
        item.unlink()
    unit.rmdir()
    job = engine.start_job(request(), JOB, threading.Event())
    with pytest.raises(EngineError):
        engine.check_unit(job)


@pytest.mark.parametrize("path", ["/system.slice/docker-x.scope", "/tldverify.slice", "/tldverify.slicex/a",
                                  "/tldverify.slice/../system.slice/a"])
def test_check_unit_refuses_a_holder_outside_the_slice(tmp_path, docker, engine, unit, path):
    (tmp_path / "proc" / "4242" / "cgroup").write_text(f"0::{path}\n")
    job = engine.start_job(request(), JOB, threading.Event())
    with pytest.raises(EngineError):
        engine.check_unit(job)


def test_check_unit_refuses_a_holder_that_does_not_run(docker, engine, unit):
    job = engine.start_job(request(), JOB, threading.Event())
    docker.containers[HOLDER]["state"]["Pid"] = 0
    waits = []
    engine._sleep = waits.append
    with pytest.raises(EngineError, match="not running"):
        engine.check_unit(job)
    assert len(waits) == engine_module.START_ATTEMPTS - 1  # bounded: it gave up


def test_check_unit_waits_for_a_holder_that_is_started_but_does_not_run_yet(docker, engine, unit):
    """`docker start -a -i` returns before the container runs (a real host): the check waits, then confirms."""
    job = engine.start_job(request(), JOB, threading.Event())
    state = docker.containers[HOLDER]["state"]
    state["Pid"] = 0

    def sleep(seconds):
        state["Pid"] = 4242

    engine._sleep = sleep
    engine.check_unit(job)


def test_check_unit_does_not_wait_for_a_holder_outside_the_slice(tmp_path, docker, engine, unit):
    (tmp_path / "proc" / "4242" / "cgroup").write_text("0::/system.slice/a\n")
    job = engine.start_job(request(), JOB, threading.Event())
    engine._sleep = lambda seconds: pytest.fail("no wait expected")
    with pytest.raises(EngineError):
        engine.check_unit(job)


# -- caller container ------------------------------------------------------------------------------------------

def test_caller_container_returns_the_one_container(docker, engine):
    assert engine.caller_container() == CALLER
    call = docker.calls[-1]
    assert "label=com.docker.compose.project=example" in call
    assert "label=com.docker.compose.service=controller" in call
    assert "label=com.docker.compose.oneoff=False" in call
    assert engine.container_pid  # exists for the authenticator


@pytest.mark.parametrize("found", [[], [CALLER, "d" * 64], ["nothex"]])
def test_caller_container_refuses_none_and_several(docker, engine, found):
    docker.compose = found
    with pytest.raises(Refused):
        engine.caller_container()


def test_caller_container_refuses_when_docker_fails(docker, engine):
    docker.fail["ps"] = "error"
    with pytest.raises(Refused):
        engine.caller_container()


# -- preflight -------------------------------------------------------------------------------------------------

@pytest.fixture
def host(tmp_path, monkeypatch):
    (tmp_path / "proc" / "sys" / "kernel").mkdir(parents=True)
    (tmp_path / "proc" / "sys" / "kernel" / "core_pattern").write_text("core\n")
    monkeypatch.setattr(engine_module, "_peerpidfd_available", lambda: True)
    package = tmp_path / "pkg" / "tld_verify_runner"
    package.mkdir(parents=True)
    (package / "holder.py").write_text("")
    (package / "wire.py").write_text("")


def preflight(docker, tmp_path, **config):
    config.setdefault("package_dir", str(tmp_path / "pkg"))
    return Engine(make_config(**config), docker.run, docker.popen, cgroup_root=tmp_path / "cgroup",
                  proc=tmp_path / "proc", package_owner=os.getuid()).preflight()


def test_a_good_host_has_no_preflight_problem(docker, host, tmp_path):
    assert preflight(docker, tmp_path) == []
    assert not any(c[1] == "run" for c in docker.calls)
    assert docker.containers == {}


def test_the_probe_container_runs_env_timeout_and_python_with_the_mounts(docker, host, tmp_path):
    preflight(docker, tmp_path)
    create = next(c for c in docker.calls if c[1] == "create")
    assert "type=bind,source=/opt/tools,target=/opt/tools,readonly" in create
    assert create[create.index("--entrypoint") + 1] == "/usr/bin/env"
    assert create[-6:-1] == ["timeout", "10", "/usr/bin/python3", "-I", "-c"]
    assert create[-1] == engine_module._IMPORT_CODE and "tld_verify_runner.holder" in create[-1]
    assert f"type=bind,source={tmp_path / 'pkg'},target=/opt/tvr,readonly" in create


PROBLEMS = {
    "engine-version": (lambda d, t: d.info.update(ServerVersion="25.0.3"), {}),
    "engine-version-unreadable": (lambda d, t: d.info.update(ServerVersion=""), {}),
    "cgroup-v1": (lambda d, t: d.info.update(CgroupVersion="1"), {}),
    "cgroupfs-driver": (lambda d, t: d.info.update(CgroupDriver="cgroupfs"), {}),
    "seccomp-unconfined": (lambda d, t: d.info.update(SecurityOptions=["name=seccomp,profile=unconfined"]), {}),
    "seccomp-missing": (lambda d, t: d.info.update(SecurityOptions=["name=cgroupns"]), {}),
    "userns": (lambda d, t: d.info.update(SecurityOptions=["name=seccomp,profile=builtin", "name=userns"]), {}),
    "no-memory-limit": (lambda d, t: d.info.update(MemoryLimit=False), {}),
    "no-swap-limit": (lambda d, t: d.info.update(SwapLimit=False), {}),
    "slice-limit": (lambda d, t: setattr(d, "slice_output", GOOD_SLICE.replace("TasksMax=64", "TasksMax=infinity")), {}),
    "slice-cpu": (lambda d, t: setattr(d, "slice_output", GOOD_SLICE.replace("=1s", "=2s")), {}),
    "slice-swap": (lambda d, t: setattr(d, "slice_output", GOOD_SLICE.replace("SwapMax=0", "SwapMax=infinity")), {}),
    "slice-not-loaded": (lambda d, t: setattr(d, "slice_output", "LoadState=not-found\n"), {}),
    "core-pipe": (lambda d, t: (t / "proc/sys/kernel/core_pattern").write_text("|/usr/lib/systemd/systemd-coredump %P\n"), {}),
    "core-socket": (lambda d, t: (t / "proc/sys/kernel/core_pattern").write_text("@/run/crash\n"), {}),
    "image-missing": (lambda d, t: d.fail.update({"image inspect": "error"}), {}),
    "image-volume": (lambda d, t: d.image.update(Volumes={"/data": {}}), {}),
    "probe-fails": (lambda d, t: d.start_failures.update({}) or d.fail.update({"start": "error"}), {}),
    "ro-mount-in-tmp": (lambda d, t: None, {"scratch_root": "/var/scratch",
                                             "ro_mounts": [{"source": "/opt/x", "target": "/tmp/x"}]}),
    "ro-mount-is-tmp": (lambda d, t: None, {"scratch_root": "/var/scratch",
                                             "ro_mounts": [{"source": "/opt/x", "target": "/tmp"}]}),
    "ro-mount-in-scratch": (lambda d, t: None, {"scratch_root": "/var/scratch",
                                                  "ro_mounts": [{"source": "/opt/x", "target": "/var/scratch/tool"}]}),
    "ro-mount-in-worktrees": (lambda d, t: None, {"ro_mounts": [{"source": "/opt/x", "target": "/srv/worktrees/x"}]}),
    "worktree-in-scratch": (lambda d, t: None, {"worktree_root": "/tmp/worktrees"}),
    "scratch-in-worktree": (lambda d, t: None, {"scratch_root": "/srv/worktrees/tmp"}),
}


def _package_group_writable(d, t):
    (t / "pkg").chmod(0o775)


def _package_file_world_writable(d, t):
    (t / "pkg" / "tld_verify_runner" / "wire.py").chmod(0o666)


def _package_file_symlink(d, t):
    (t / "pkg" / "tld_verify_runner" / "wire.py").unlink()
    (t / "pkg" / "tld_verify_runner" / "wire.py").symlink_to(t / "elsewhere.py")


def _package_symlink(d, t):
    (t / "real").mkdir()
    (t / "pkg" / "tld_verify_runner").rename(t / "real" / "tld_verify_runner")
    (t / "pkg").rmdir()
    (t / "pkg").symlink_to(t / "real")


def _package_subdir_world_writable(d, t):
    (t / "pkg" / "tld_verify_runner").chmod(0o757)


def _package_without_modules(d, t):
    for item in (t / "pkg" / "tld_verify_runner").iterdir():
        item.unlink()


def _package_item(relative, directory=False):
    def change(d, t):
        path = t / "pkg" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            path.mkdir()
        else:
            path.write_text("")
    return change


PROBLEMS.update({
    # S1: anything Python could import ahead of a module of the package, or that the installer never puts there
    "package-has-a-subdirectory": (_package_item("tld_verify_runner/sub", directory=True), {}),
    "package-has-a-bytecode-cache": (_package_item("tld_verify_runner/__pycache__/wire.cpython-313.pyc"), {}),
    "package-has-a-bytecode-file": (_package_item("tld_verify_runner/wire.pyc"), {}),
    "package-has-an-extension-module": (_package_item("tld_verify_runner/wire.cpython-313-x86_64-linux-gnu.so"), {}),
    "package-has-a-hidden-file": (_package_item("tld_verify_runner/.wire.py"), {}),
    "package-dir-has-a-module": (_package_item("json.py"), {}),
    "package-dir-has-a-directory": (_package_item("tld_verify_runner.d", directory=True), {}),
    "package-bin-has-another-file": (_package_item("bin/other"), {}),
    "package-has-no-module": (_package_without_modules, {}),
    "package-group-writable": (_package_group_writable, {}),
    "package-subdir-world-writable": (_package_subdir_world_writable, {}),
    "package-file-world-writable": (_package_file_world_writable, {}),
    "package-file-is-a-symlink": (_package_file_symlink, {}),
    "package-dir-is-a-symlink": (_package_symlink, {}),
    "package-dir-missing": (lambda d, t: None, {"package_dir": "/nonexistent/tld-verify-runner"}),
})


@pytest.mark.parametrize("name", sorted(PROBLEMS))
def test_each_preflight_rule_reports_exactly_one_problem(docker, host, tmp_path, name):
    change, config = PROBLEMS[name]
    change(docker, tmp_path)
    problems = preflight(docker, tmp_path, **config)
    assert len(problems) == 1, problems
    assert docker.containers == {}


def _probe_calls(docker):
    return [call for call in docker.calls if call[0] != "systemctl" and call[1] in ("create", "start", "run")]


REJECTED_BEFORE_PROBE = sorted(name for name in PROBLEMS if name.startswith(("package-", "slice-", "core-", "ro-mount",
                                                                             "worktree-", "scratch-", "seccomp",
                                                                             "userns", "cgroup", "no-", "engine-")))


@pytest.mark.parametrize("name", REJECTED_BEFORE_PROBE)
def test_a_rejected_configuration_never_initiates_a_probe_container(docker, host, tmp_path, name):
    """Regression (S2): the probe runs code from the package directory and the image, so a rejected package (or any
    other failed check) must stop the preflight before Docker is asked to create or run anything."""
    change, config = PROBLEMS[name]
    change(docker, tmp_path)
    problems = preflight(docker, tmp_path, **config)
    assert problems
    assert _probe_calls(docker) == [] and docker.containers == {}


def test_a_package_layout_problem_alone_still_initiates_no_probe(docker, host, tmp_path):
    (tmp_path / "pkg" / "tld_verify_runner" / "__pycache__").mkdir()
    assert preflight(docker, tmp_path) == ["the package directory holds an item that the installer does not put "
                                           "there"]
    assert _probe_calls(docker) == []


def test_an_installed_layout_with_the_launcher_passes(docker, host, tmp_path):
    (tmp_path / "pkg" / "bin").mkdir()
    (tmp_path / "pkg" / "bin" / "tld-verify-launcher").write_text("")
    assert preflight(docker, tmp_path) == []
    assert [call[1] for call in _probe_calls(docker)] == ["create", "start"]


def test_the_probe_runs_within_the_unit_below_the_slice_and_discards_its_output(docker, host, tmp_path):
    preflight(docker, tmp_path)
    create = next(c for c in docker.calls if c[1] == "create")
    words = create[:create.index("--entrypoint")]

    def value(flag):
        return words[words.index(flag) + 1]
    assert value("--cgroup-parent") == "tldverify.slice"
    assert value("--memory") == value("--memory-swap") == str(2 * support.GIB)
    assert value("--pids-limit") == "64" and value("--cpus") == "1"
    assert value("--log-driver") == "none" and "--no-healthcheck" in words
    assert value("--ipc") == "private" and value("--cgroupns") == "private"
    assert value("--network") == "none" and value("--cap-drop") == "ALL" and "--read-only" in words
    assert [words[i + 1] for i, word in enumerate(words) if word == "--ulimit"] == ["core=1", "nofile=1024:1024"]
    start = next(i for i, c in enumerate(docker.calls) if c[1] == "start")
    kwargs = docker.run_kwargs[start]
    assert kwargs["stdout"] is subprocess.DEVNULL and kwargs["stderr"] is subprocess.DEVNULL
    assert "capture_output" not in kwargs and kwargs["timeout"] == engine_module.CALL_TIMEOUT


def test_the_core_rule_is_the_preflight_rule(docker, host, tmp_path):
    def engine(**config):
        return Engine(make_config(**config), docker.run, docker.popen, proc=tmp_path / "proc")
    pattern = tmp_path / "proc/sys/kernel/core_pattern"
    assert engine().core_problem() is None
    for piped in ("|/usr/lib/handler %P\n", "@/run/crash\n"):
        pattern.write_text(piped)
        assert engine().core_problem() == "core dumps are piped to a handler"
        assert engine(accept_piped_core=True).core_problem() is None
    pattern.unlink()
    assert engine(accept_piped_core=True).core_problem() == "the core dump setting cannot be read"


def test_a_package_item_of_another_owner_is_a_problem(docker, host, tmp_path, monkeypatch):
    target = tmp_path / "pkg" / "tld_verify_runner" / "holder.py"
    real = engine_module.Path.lstat

    def lstat(self, *args, **kwargs):
        info = real(self, *args, **kwargs)
        if self == target:
            fields = list(info)
            fields[4] = 4242
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(engine_module.Path, "lstat", lstat)
    problems = preflight(docker, tmp_path)
    assert len(problems) == 1 and "plain items of root" in problems[0]


def test_a_piped_core_handler_is_accepted_only_when_the_administrator_says_so(docker, host, tmp_path):
    (tmp_path / "proc/sys/kernel/core_pattern").write_text("|/handler\n")
    assert preflight(docker, tmp_path, accept_piped_core=True) == []


def test_a_missing_peer_pidfd_is_a_problem(docker, host, tmp_path, monkeypatch):
    monkeypatch.setattr(engine_module, "_peerpidfd_available", lambda: False)
    assert len(preflight(docker, tmp_path)) == 1


def test_an_unreachable_daemon_is_a_problem_not_an_exception(docker, host, tmp_path):
    docker.fail["info"] = "timeout"
    problems = preflight(docker, tmp_path)
    assert any("daemon" in item for item in problems)


def test_the_peer_pidfd_probe_answers_on_this_kernel_without_raising():
    assert engine_module._peerpidfd_available() in (True, False)


def test_a_problem_never_names_a_value_from_the_configuration(docker, host, tmp_path):
    problems = preflight(docker, tmp_path, ro_mounts=[{"source": "/opt/secretsrc", "target": "/tmp/secrettarget"}])
    assert problems and not any("secret" in item for item in problems)


def test_a_flag_set_during_the_inspect_is_still_a_runner_failure(docker, engine):
    job = run_command(docker, engine)
    docker.containers[COMMAND]["state"].update(Status="exited", ExitCode=137)
    real = docker.run

    def trip(argv, **kwargs):
        if argv[1] == "inspect":
            job.deadline_passed.set()
        return real(argv, **kwargs)
    engine._run = trip
    with pytest.raises(EngineError):
        job.command_result()


def test_a_timeout_error_does_not_carry_the_command_line(docker, engine):
    docker.fail["ps"] = "timeout"
    try:
        engine.caller_container()
    except Refused as error:
        text = repr(error.__cause__) + repr(error.__cause__.__cause__) + str(error.__cause__.__suppress_context__)
    assert "/usr/bin/docker" not in text
