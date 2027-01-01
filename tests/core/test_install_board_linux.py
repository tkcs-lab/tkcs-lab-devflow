"""install.sh board-linux: offline, against a release directory built here with a fake docker."""
from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT, need_tool

pytestmark = pytest.mark.slow

INSTALL = ROOT / "deploy" / "install.sh"
COMPOSE = ROOT / "deploy" / "board-linux" / "compose.yaml"

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$(dirname "$0")/docker.log"
case "$1" in
  compose)
    if [ "$2" = version ]; then exit 0; fi
    exit 0 ;;
  inspect) exit 1 ;;
esac
exit 0
"""


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """A stamped v9.9.9 release holding only the board-linux assets."""
    d = tmp_path / "v9.9.9"
    d.mkdir(parents=True)
    stamped = subprocess.run(["sed", "s/@TLD_VERSION@/9.9.9/", str(INSTALL)],
                             capture_output=True, text=True, check=True).stdout
    (d / "install.sh").write_text(stamped)
    compose = subprocess.run(["sed", "s#@TLD_IMAGE@#registry.invalid/tld-board@sha256:abc#", str(COMPOSE)],
                             capture_output=True, text=True, check=True).stdout
    (d / "compose-linux.yaml").write_text(compose)
    (d / "SHA256SUMS").write_text("".join(f"{_sha(d / n)}  {n}\n"
                                          for n in ("install.sh", "compose-linux.yaml")))
    return tmp_path


def _run(tmp_path: Path, release: Path, *args: str, **overrides) -> subprocess.CompletedProcess:
    tools = tmp_path / "fake-tools"
    tools.mkdir(exist_ok=True)
    docker = tools / "docker"
    if not docker.exists():
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
    env = {
        "PATH": f"{tools}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path / "tmp"),
        "TLD_BOARD_DIR": str(tmp_path / "board-linux"),
        "TLD_RELEASE_BASE": f"file://{release}",
    }
    env.update(overrides)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run(["sh", str(release / "v9.9.9" / "install.sh"), *args],
                          env=env, capture_output=True, text=True, timeout=120)


def _docker_log(tmp_path: Path) -> str:
    log = tmp_path / "fake-tools" / "docker.log"
    return log.read_text() if log.exists() else ""


def test_board_linux_installs_split_compose_and_private_env(tmp_path, release):
    r = _run(tmp_path, release, "board-linux")
    assert r.returncode == 0, r.stderr
    board = tmp_path / "board-linux"
    compose = (board / "compose.yaml").read_text()
    assert "registry.invalid/tld-board@sha256:abc" in compose
    assert '"127.0.0.1:8787:8787"' in compose and '"127.0.0.1:8788:8788"' in compose
    env_file = board / ".env"
    assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600
    lines = dict(line.split("=", 1) for line in env_file.read_text().splitlines() if "=" in line)
    assert len(lines["TLD_BOARD_TOKEN"]) == 64 and all(c in "0123456789abcdef" for c in lines["TLD_BOARD_TOKEN"])
    assert lines["TLD_BOARD_API_PORT"] == "8788"
    assert lines["TLD_BOARD_OWNER_PASSPHRASE"] == "" and lines["TLD_BOARD_PUBLIC_ORIGIN"] == ""
    # Empty passphrase/origin: pulled but not started.
    assert "not started" in r.stdout
    assert "compose pull" in _docker_log(tmp_path)
    assert "compose up" not in _docker_log(tmp_path)


def test_board_linux_second_run_starts_and_preserves_env_and_override(tmp_path, release):
    assert _run(tmp_path, release, "board-linux").returncode == 0
    board = tmp_path / "board-linux"
    env_file = board / ".env"
    first = env_file.read_text()
    (board / "compose.override.yaml").write_text("# operator override\n")
    filled = first.replace("TLD_BOARD_OWNER_PASSPHRASE=\n",
                           "TLD_BOARD_OWNER_PASSPHRASE=an-operator-passphrase\n").replace(
                           "TLD_BOARD_PUBLIC_ORIGIN=\n", "TLD_BOARD_PUBLIC_ORIGIN=https://board.example.org\n")
    env_file.write_text(filled)
    env_file.chmod(0o600)
    r = _run(tmp_path, release, "board-linux")
    assert r.returncode == 0, r.stderr
    assert "board started" in r.stdout
    assert "compose up -d" in _docker_log(tmp_path)
    assert env_file.read_text() == filled, ".env must never be rewritten"
    assert (board / "compose.override.yaml").read_text() == "# operator override\n"


def test_board_linux_refuses_an_unstamped_compose(tmp_path, release):
    asset = release / "v9.9.9" / "compose-linux.yaml"
    asset.write_text(COMPOSE.read_text())  # unstamped @TLD_IMAGE@
    sums = "".join(f"{_sha(release / 'v9.9.9' / n)}  {n}\n" for n in ("install.sh", "compose-linux.yaml"))
    (release / "v9.9.9" / "SHA256SUMS").write_text(sums)
    r = _run(tmp_path, release, "board-linux")
    assert r.returncode == 1 and "not stamped" in r.stderr


@pytest.fixture(autouse=True)
def _tools():
    for name in ("sh", "curl", "sed", "od"):
        need_tool(name)
