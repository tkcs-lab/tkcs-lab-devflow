"""verify_runner_deploy: the unit files, the Compose override, the examples and the installer (plan 153, 3.8)."""
from __future__ import annotations

import configparser
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import ROOT
from verify_runner_support import EXAMPLE_LAUNCHER, RUNNER

SYSTEMD = RUNNER / "systemd"
INSTALL = RUNNER / "install.sh"


def _unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    parser.read_string(f"{(SYSTEMD / name).read_text()}")
    return parser


def _lines(name: str) -> list[str]:
    return [x for x in (SYSTEMD / name).read_text().splitlines() if x and not x.startswith("#")]


def test_socket_unit() -> None:
    socket = _unit("tld-verify-launcher.socket")["Socket"]
    assert socket["ListenStream"] == "/run/tld-verify/launcher.sock"
    assert socket["SocketUser"] == "root"
    assert socket["SocketGroup"] == "@CLIENT_GROUP@"
    assert socket["SocketMode"] == "0660"
    assert socket["DirectoryMode"] == "0750"
    assert not socket["ListenStream"].startswith("@")  # never an abstract socket


def test_service_unit() -> None:
    unit = _unit("tld-verify-launcher.service")
    service = unit["Service"]
    assert unit["Unit"]["StartLimitIntervalSec"] == "0"
    assert "StartLimitIntervalSec" not in service
    expected = {
        "User": "tld-verify", "SupplementaryGroups": "docker", "Restart": "always", "RestartSec": "2",
        "ReadWritePaths": "/run/tld-verify-launcher", "NoNewPrivileges": "yes", "ProtectSystem": "strict",
        "ProtectHome": "yes", "PrivateTmp": "yes", "PrivateDevices": "yes", "CapabilityBoundingSet": "",
        "RestrictAddressFamilies": "AF_UNIX", "ProtectKernelTunables": "yes", "ProtectControlGroups": "yes",
        "UMask": "0077",
    }
    for key, value in expected.items():
        assert service[key] == value, key
    assert "ProtectProc" not in service  # the peer's /proc entry must stay readable
    start = service["ExecStart"].split()
    stop = service["ExecStopPost"].split()
    assert stop[:-1] == start and stop[-1] == "--reconcile"
    assert "tld-verify-launcher.socket" in unit["Unit"]["Requires"]


def test_slice_unit_holds_the_four_limits() -> None:
    slice_ = _unit("tldverify.slice")["Slice"]
    assert dict(slice_) == {"MemoryMax": "2G", "MemorySwapMax": "0", "TasksMax": "64", "CPUQuota": "100%"}
    assert EXAMPLE_LAUNCHER["slice"] == "tldverify.slice"
    assert EXAMPLE_LAUNCHER["unit"] == {"memory_bytes": 2 * 1024**3, "processes": 64, "cpus": 1}


def test_tmpfiles() -> None:
    assert _lines("tmpfiles.conf") == ["d /run/tld-verify 0750 root @CLIENT_GROUP@ -",
                                       "d /run/tld-verify-launcher 0700 tld-verify tld-verify -"]


UNITS = ("tld-verify-launcher.socket", "tld-verify-launcher.service", "tldverify.slice")


def _analyze(tmp_path: Path, edit=None) -> list[str]:
    """The lines `systemd-analyze verify` prints about our own units: it also loads units of the host and reports
    their problems, which are not ours; a line is ours when it names one of these files (by path or by name only)."""
    for name in UNITS:
        text = (SYSTEMD / name).read_text().replace("@CLIENT_GROUP@", "root")
        (tmp_path / name).write_text(edit(name, text) if edit else text)
    result = subprocess.run(["systemd-analyze", "verify", "--man=no", str(tmp_path / "tldverify.slice"),
                             str(tmp_path / "tld-verify-launcher.socket")],
                            capture_output=True, text=True, check=False, timeout=60)
    return _ours(result.stderr)


def _ours(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if any(name in line for name in UNITS)]


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not installed")
def test_units_pass_systemd_analyze_verify(tmp_path: Path) -> None:
    problems = _analyze(tmp_path)
    assert not problems, problems


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze is not installed")
def test_systemd_analyze_verify_reports_a_bad_directive_of_our_own_unit(tmp_path: Path) -> None:
    def bad(name: str, text: str) -> str:
        return text.replace("[Slice]\n", "[Slice]\nNoSuchDirectiveOfTheRunner=yes\n") if name == "tldverify.slice" else text

    problems = _analyze(tmp_path, bad)
    assert any("NoSuchDirectiveOfTheRunner" in line and "tldverify.slice" in line for line in problems), problems


def test_the_analyze_filter_keeps_a_message_that_names_a_unit_by_file_name_only() -> None:
    names_only = "tld-verify-launcher.service: Failed to create unit file"
    foreign = "/usr/lib/systemd/system/other.service:26: Support for option CPUAccounting= has been removed"
    assert _ours(f"{names_only}\n{foreign}\nFailed to connect to bus: no such file") == [names_only]


def test_override_names_only_the_controller() -> None:
    doc = yaml.safe_load((RUNNER / "compose.verify-runner.yml").read_text())
    assert list(doc) == ["services"] and list(doc["services"]) == ["controller"]
    controller = doc["services"]["controller"]
    assert list(controller) == ["volumes"]
    assert controller["volumes"] == [
        "/run/tld-verify:/run/tld-verify:ro",
        "${VERIFY_RUNNER_CLIENT_DIR:-/usr/local/share/tld-verify-runner/client}:/opt/tld-verify-runner:ro",
    ]


def test_no_docker_socket_anywhere() -> None:
    for path in RUNNER.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            assert "docker.sock" not in path.read_text(errors="replace"), path


def test_examples_load_and_match_the_plan_values(tmp_path: Path) -> None:
    runner_config = importlib.import_module("tld_verify_runner.config")  # on sys.path via verify_runner_support
    launcher = json.loads((RUNNER / "config" / "launcher.example.json").read_text())
    assert launcher == EXAMPLE_LAUNCHER
    path = tmp_path / "launcher.json"
    path.write_text(json.dumps(launcher))
    path.chmod(0o644)
    config = runner_config.load(path, require_root=False)
    assert config.unit.memory_bytes == 2 * 1024**3 and config.max.seconds == 7200
    client = tmp_path / "client.json"
    client.write_text((RUNNER / "config" / "client.example.json").read_text())
    loaded = runner_config.load_client(client)
    assert loaded.socket == "/run/tld-verify/launcher.sock"
    assert loaded.worktree_root == launcher["worktree_root"] and loaded.scratch_root == launcher["scratch_root"]


# ---- architecture model ----

def test_the_architecture_model_makes_the_runner_provide_the_worker_sandbox() -> None:
    delivery = (ROOT / "sysml" / "model" / "delivery.sysml").read_text()
    adapter = (ROOT / "sysml" / "model" / "adapter.sysml").read_text()
    assert "part def VerificationRunner {" in delivery
    assert "dependency from VerificationRunner to Adapter::WorkerSandbox;" in delivery
    assert "package Adapter" in adapter and "part def WorkerSandbox {" in adapter


# ---- installer ----

def _stub_path(tmp_path: Path, systemctl_active: set[str] | None = None, name: str = "stubbin") -> tuple[dict[str, str], Path]:
    """A PATH whose systemctl logs its calls; units in `systemctl_active` report as active."""
    bin_dir = tmp_path / name
    bin_dir.mkdir()
    log = tmp_path / "systemctl.log"
    active = " ".join(sorted(systemctl_active or ()))
    stub = bin_dir / "systemctl"
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n'
                    f'if [ "$1" = is-active ]; then for u in {active}; do [ "$u" = "$3" ] && exit 0; done; exit 3; fi\n'
                    'exit 0\n')
    stub.chmod(0o755)
    for tool_name in ("groupadd", "useradd"):
        tool = bin_dir / tool_name
        tool.write_text(f'#!/bin/sh\necho "{tool_name} $*" >> "{tmp_path}/identity.log"\nexit 0\n')
        tool.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "TMPDIR": str(tmp_path)}
    return env, log


def _run(env: dict[str, str], prefix: Path, action: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", str(INSTALL), "--prefix-root", str(prefix), "--client-gid", "4242", *extra, action],
                          capture_output=True, text=True, env=env, check=False, timeout=60)


def _files(prefix: Path) -> list[str]:
    return sorted(str(p.relative_to(prefix)) for p in prefix.rglob("*") if p.is_file())


def test_install_puts_the_package_under_the_example_package_dir(tmp_path: Path) -> None:
    env, _log = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    result = _run(env, prefix, "install", "--client-python", "/usr/bin/python3")
    assert result.returncode == 0, result.stderr
    package_dir = json.loads((RUNNER / "config" / "launcher.example.json").read_text())["package_dir"]
    assert package_dir == EXAMPLE_LAUNCHER["package_dir"] == "/usr/local/lib/tld-verify-runner"
    assert (prefix / package_dir.lstrip("/") / "tld_verify_runner" / "holder.py").is_file()


def test_install_is_idempotent_and_uninstall_leaves_the_json_files(tmp_path: Path) -> None:
    env, log = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    first = _run(env, prefix, "install", "--client-python", "/usr/bin/python3")
    assert first.returncode == 0, first.stderr
    after_first = _files(prefix)
    launcher_json = prefix / "etc/tld-verify-runner/launcher.json"
    client_dir = prefix / "usr/local/share/tld-verify-runner/client"
    launcher_json.write_text('{"edited": true}')
    second = _run(env, prefix, "install", "--client-python", "/usr/bin/python3")
    assert second.returncode == 0, second.stderr
    assert _files(prefix) == after_first
    assert launcher_json.read_text() == '{"edited": true}'  # never overwritten
    assert (client_dir / "client.json").read_text() == (RUNNER / "config/client.example.json").read_text()
    assert (client_dir / "bin/tld-verify-runner").read_text().splitlines()[0] == "#!/usr/bin/python3 -I"
    units = prefix / "etc/systemd/system"
    assert "@CLIENT_GROUP@" not in (units / "tld-verify-launcher.socket").read_text()
    assert "SocketGroup=tld-verify-client" in (units / "tld-verify-launcher.socket").read_text()
    assert "tld-verify-client" in (prefix / "etc/tmpfiles.d/tld-verify-runner.conf").read_text()
    assert not (tmp_path / "identity.log").exists()  # a prefix root creates no user and no group

    # the installed trees are complete and the modes are safe
    assert (prefix / "usr/local/lib/tld-verify-runner/bin/tld-verify-launcher").is_file()
    for rel in after_first:
        mode = (prefix / rel).stat().st_mode
        assert not mode & (stat.S_IWGRP | stat.S_IWOTH), rel
    for directory in [p for p in prefix.rglob("*") if p.is_dir()]:
        assert not directory.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH), directory

    stub = prefix / "usr/local/lib/tld-verify-runner/bin/tld-verify-launcher"
    stub.write_text("#!/bin/sh\nexit 0\n")  # the real launcher would need Docker
    removed = _run(env, prefix, "uninstall")
    assert removed.returncode == 0, removed.stderr
    assert _files(prefix) == ["etc/tld-verify-runner/launcher.json",
                              "usr/local/share/tld-verify-runner/client/client.json"]
    calls = log.read_text().splitlines() if log.exists() else []
    assert calls and all(c.startswith("is-active") for c in calls)  # nothing is enabled, started or stopped


def test_install_copies_accept_py_when_the_source_exists(tmp_path: Path) -> None:
    source = RUNNER / "acceptance" / "accept.py"
    env, _ = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    installed = prefix / "usr/local/share/tld-verify-runner/client/acceptance/accept.py"
    assert installed.exists() == source.exists()
    if source.exists():
        assert installed.read_bytes() == source.read_bytes()


def test_install_starts_and_enables_nothing(tmp_path: Path) -> None:
    env, log = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    assert not log.exists() or not any(w in log.read_text() for w in ("enable", "start", "restart"))
    text = INSTALL.read_text()
    assert "systemctl enable" not in text and "systemctl start" not in text


@pytest.mark.parametrize("unit", ["tld-verify-launcher.service", "tld-verify-launcher.socket"])
def test_uninstall_with_an_active_unit_removes_nothing(tmp_path: Path, unit: str) -> None:
    env, _ = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    before = _files(prefix)
    active_env, _ = _stub_path(tmp_path, {unit}, name="activebin")
    refused = _run(active_env, prefix, "uninstall")
    assert refused.returncode != 0 and "active" in refused.stderr
    assert _files(prefix) == before


def test_uninstall_reconciles_before_it_removes(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    launcher = prefix / "usr/local/lib/tld-verify-runner/bin/tld-verify-launcher"
    seen = tmp_path / "reconcile.log"
    launcher.write_text(f'#!/bin/sh\necho "$*" >> "{seen}"\nls "{launcher.parent.parent}" >> "{seen}"\n'
                        f'[ -f "{tmp_path}/fail" ] && exit 1\nexit 0\n')
    launcher.chmod(0o755)
    before = _files(prefix)
    (tmp_path / "fail").write_text("x")
    failed = _run(env, prefix, "uninstall")
    assert failed.returncode != 0 and _files(prefix) == before  # a failed reconcile removes nothing
    (tmp_path / "fail").unlink()
    ok = _run(env, prefix, "uninstall")
    assert ok.returncode == 0, ok.stderr
    first = seen.read_text().splitlines()[0]
    assert first == f"--config {prefix}/etc/tld-verify-runner/launcher.json --reconcile"
    assert "bin" in seen.read_text()  # the installed tree was still there when it ran
    assert not (prefix / "usr/local/lib/tld-verify-runner").exists()


def test_install_removes_stale_modules_and_subdirectories(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    for package in ("usr/local/lib/tld-verify-runner/tld_verify_runner",
                    "usr/local/share/tld-verify-runner/client/tld_verify_runner"):
        directory = prefix / package
        before = _files(prefix)
        (directory / "old_module.py").write_text("x = 1\n")
        (directory / ".hidden").write_text("x")
        (directory / "__pycache__").mkdir()
        (directory / "__pycache__" / "wire.pyc").write_text("x")
        (directory / "linked.py").symlink_to(directory / "wire.py")
        (directory / "wire.py").write_text("# tampered\n")
        assert _run(env, prefix, "install").returncode == 0
        assert _files(prefix) == before
        assert sorted(p.name for p in directory.iterdir() if p.is_dir() or p.is_symlink()) == []
        assert (directory / "wire.py").read_text() == (RUNNER / "tld_verify_runner/wire.py").read_text()


@pytest.mark.parametrize("entry", ["tld-verify:x:0:0::/root:/usr/sbin/nologin",
                                   "tld-verify:x:998:998::/home/x:/bin/bash"])
def test_install_refuses_an_existing_account_that_is_not_a_service_account(tmp_path: Path, entry: str) -> None:
    env, _ = _stub_path(tmp_path)
    getent = tmp_path / "stubbin" / "getent"
    getent.write_text(f'#!/bin/sh\n[ "$1 $2" = "passwd tld-verify" ] && echo "{entry}"\nexit 0\n')
    getent.chmod(0o755)
    prefix = tmp_path / "root"
    prefix.mkdir()
    result = _run(env, prefix, "install")
    assert result.returncode != 0 and "tld-verify" in result.stderr
    assert _files(prefix) == []


def test_install_accepts_an_existing_service_account(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    getent = tmp_path / "stubbin" / "getent"
    getent.write_text('#!/bin/sh\n[ "$1 $2" = "passwd tld-verify" ] && echo "tld-verify:x:998:998::/nonexistent:/usr/sbin/nologin"\nexit 0\n')
    getent.chmod(0o755)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0


def test_uninstall_as_root_reconciles_as_the_service_user(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    bin_dir = tmp_path / "stubbin"
    for name, body in {
        "id": '#!/bin/sh\n[ "$1" = -u ] && echo 0\n[ "$1" = -gn ] && echo tld-verify\nexit 0\n',
        "getent": '#!/bin/sh\n[ "$1 $2" = "passwd tld-verify" ] && echo "tld-verify:x:998:998::/nonexistent:/sbin/nologin"\nexit 0\n',
        "runuser": f'#!/bin/sh\necho "runuser $*" >> "{tmp_path}/runuser.log"\nshift 7\nexec "$@"\n',
    }.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    launcher = prefix / "usr/local/lib/tld-verify-runner/bin/tld-verify-launcher"
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    assert _run(env, prefix, "uninstall").returncode == 0, "uninstall failed"
    logged = (tmp_path / "runuser.log").read_text().splitlines()
    assert logged == [f"runuser -u tld-verify -g tld-verify -G docker -- {launcher} --config {prefix}/etc/tld-verify-runner/launcher.json --reconcile"]
    (bin_dir / "runuser").unlink()
    assert _run(env, prefix, "install").returncode == 0
    assert "runuser" in _run(env, prefix, "uninstall").stderr  # no runuser: nothing is removed, and it says so


@pytest.mark.parametrize("args", [[], ["--client-gid", "x", "install"], ["--client-gid", "1"],
                                  ["--client-gid", "1", "--client-python", "python3", "install"],
                                  ["--client-gid", "1", "--prefix-root", "rel", "install"]])
def test_install_refuses_bad_arguments(args: list[str]) -> None:
    result = subprocess.run(["sh", str(INSTALL), *args], capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode != 0


def test_install_is_posix_sh() -> None:
    lines = INSTALL.read_text().splitlines()
    assert lines[0] == "#!/bin/sh" and "set -eu" in lines
    assert os.access(INSTALL, os.X_OK)
    assert sys.platform  # keeps the import used on every platform
    assert (ROOT / "deploy" / "verify-runner" / "install.sh") == INSTALL


def test_install_refuses_a_group_with_another_id(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    getent = tmp_path / "stubbin" / "getent"
    getent.write_text('#!/bin/sh\n[ "$2" = tld-verify-client ] && echo "tld-verify-client:x:777:"\nexit 0\n')
    getent.chmod(0o755)
    prefix = tmp_path / "root"
    prefix.mkdir()
    result = _run(env, prefix, "install")
    assert result.returncode != 0 and "777" in result.stderr
    assert _files(prefix) == []


@pytest.mark.parametrize("value", ["", "/", "//"])
def test_install_refuses_an_empty_prefix_root(value: str) -> None:
    result = subprocess.run(["sh", str(INSTALL), "--prefix-root", value, "--client-gid", "1", "install"],
                            capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode != 0


def test_uninstall_refuses_when_reconcile_cannot_run(tmp_path: Path) -> None:
    env, _ = _stub_path(tmp_path)
    prefix = tmp_path / "root"
    prefix.mkdir()
    assert _run(env, prefix, "install").returncode == 0
    (prefix / "etc/tld-verify-runner/launcher.json").unlink()
    before = _files(prefix)
    assert _run(env, prefix, "uninstall").returncode != 0
    assert _files(prefix) == before
