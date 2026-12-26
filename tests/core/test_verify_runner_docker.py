"""The verify runner against a real Docker daemon (plan 153, phase p6-docker-tests): the three call shapes, the
confinement seen from inside, and what a call leaves behind.

Skipped unless `VERIFY_RUNNER_IMAGE` names the verifier image of `tests/fixtures/verify-runner`; fails instead when
`VERIFY_RUNNER_REQUIRED=1` (the CI job). Limits, cleanup after faults and authentication are the tests of phase p6b.
"""
import errno
import json
import os
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import verify_runner_docker_support as support
from conftest import ROOT
from tld.implementation import finish
from tld.workers.process import State

TOOL = ("node", f"{support.PACKAGE_TARGET}/bin/openspec.js")
PROBE_TARGETS = ["/", "/usr", support.TOOLS_TARGET, support.PACKAGE_TARGET]
THIS_FILE = Path(__file__).resolve()


@pytest.fixture(scope="module")
def host():
    found = support.Host()
    try:
        yield found
    finally:
        found.close()


def text(done):
    return done.stdout.decode(errors="replace") + done.stderr.decode(errors="replace")


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def make_source(tmp_path):
    """A repository whose base commit holds an active change and whose head commit holds it archived."""
    project = tmp_path / "source"
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / "a.txt").write_text("before\n")
    (project / ".gitignore").write_text(".venv/\n")
    (project / "tests").mkdir()
    (project / "tests" / "requirements.txt").write_text("tinypkg==1.0\n")
    change = project / "openspec" / "changes" / "local-plan"
    change.mkdir(parents=True)
    (change / "proposal.md").write_text("Fixture proposal\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    archive = project / "openspec" / "changes" / "archive"
    archive.mkdir()
    git(project, "mv", "openspec/changes/local-plan", f"openspec/changes/archive/{support.SPEC_DATE}-local-plan")
    git(project, "commit", "-qm", "archived")
    return SimpleNamespace(path=project, base=base, head=git(project, "rev-parse", "HEAD"))


def make_seed(tmp_path):
    return support.seed_helpers().make_seed(tmp_path)


def probe(host, tree):
    """One call that reports what the command sees from inside; the paths to write are its arguments."""
    targets = [*PROBE_TARGETS, "/tmp", str(tree.project), str(tree.home)]
    done = host.call(tree.project, tree.home, ["python", "-I", "-c", support.INSIDE_PROBE, *targets])
    assert done.returncode == 0, text(done)
    return json.loads(done.stdout)


@pytest.fixture(scope="module")
def inside(host):
    tree = host.verify_tree()
    return probe(host, tree), tree


# -- the environment variables: skipped or failed, never silently missing ----------------------------------------


def pytest_in_a_subprocess(tmp_path, **env):
    """One Docker test of this file in a clean interpreter; no VERIFY_RUNNER or PYTEST_XDIST variable is inherited."""
    clean = {key: value for key, value in os.environ.items()
             if not key.startswith(("VERIFY_RUNNER_", "PYTEST_XDIST_"))}
    clean.update(env)
    node = f"{THIS_FILE}::test_the_versions_of_python_git_and_node_equal_the_images"
    return subprocess.run([sys.executable, "-m", "pytest", node, "-q", "-rs", "-p", "no:cacheprovider",
                           "--basetemp", str(tmp_path / "base")], cwd=ROOT, env=clean, capture_output=True,
                          text=True, timeout=300)


def test_verify_runner_docker_tests_are_skipped_without_an_image(tmp_path):
    done = pytest_in_a_subprocess(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 skipped" in done.stdout and "VERIFY_RUNNER_IMAGE is not set" in done.stdout


def test_verify_runner_required_fails_instead_of_skipping_without_an_image(tmp_path):
    done = pytest_in_a_subprocess(tmp_path, VERIFY_RUNNER_REQUIRED="1")
    assert done.returncode != 0, done.stdout + done.stderr
    assert "VERIFY_RUNNER_REQUIRED=1 but VERIFY_RUNNER_IMAGE is not set" in done.stdout
    assert "skipped" not in done.stdout


def test_verify_runner_docker_tests_refuse_an_xdist_worker(tmp_path):
    done = pytest_in_a_subprocess(tmp_path, VERIFY_RUNNER_IMAGE="absent:latest", PYTEST_XDIST_WORKER="gw0")
    assert done.returncode != 0, done.stdout + done.stderr
    assert "run them without -n" in done.stdout
    assert "skipped" not in done.stdout


def test_verify_runner_required_fails_instead_of_skipping_without_docker(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    done = pytest_in_a_subprocess(tmp_path, VERIFY_RUNNER_REQUIRED="1", VERIFY_RUNNER_IMAGE="absent:latest",
                                  PATH=str(empty))
    assert done.returncode != 0, done.stdout + done.stderr
    assert "VERIFY_RUNNER_REQUIRED=1 but Docker is not available" in done.stdout
    assert "skipped" not in done.stdout


# -- the host -----------------------------------------------------------------------------------------------------


def test_the_preflight_finds_no_problem(host):
    assert host.engine.preflight() == []


# -- the call shapes ----------------------------------------------------------------------------------------------


def test_a_verification_call_returns_the_output_and_the_changed_trees(host):
    script = ('echo out; echo err >&2; printf data > "$HOME/note"; printf new > added.txt; mkdir sub; '
              'ln -s added.txt sub/link; chmod 640 added.txt; printf kept > kept.txt')
    tree = host.verify_tree()
    (tree.project / "kept.txt").write_text("old")
    done = host.call(tree.project, tree.home, ["/bin/sh", "-ec", f'cd -- "$1"; {script}', "verify", str(tree.project)])
    assert (done.returncode, done.stdout, done.stderr) == (0, b"out\n", b"err\n"), text(done)
    assert (tree.home / "note").read_text() == "data"
    assert (tree.project / "added.txt").read_text() == "new"
    assert (tree.project / "added.txt").stat().st_mode & 0o777 == 0o640
    assert os.readlink(tree.project / "sub" / "link") == "added.txt"
    assert (tree.project / "kept.txt").read_text() == "kept"


def test_a_failing_command_returns_its_own_status_and_the_exit_marker_is_readable(host):
    tree = host.verify_tree()
    command = ('cd -- "$1" || exit 126; /bin/sh -ec "$2"; code=$?; printf "%s" "$code" > "$3/exit-code"; exit "$code"')
    done = host.call(tree.project, tree.home, ["/bin/sh", "-c", command, "verify", str(tree.project), "exit 3",
                                                str(tree.home)])
    assert done.returncode == 3, text(done)
    assert (tree.home / "exit-code").read_text() == "3"


def test_the_reserved_status_is_never_the_status_of_a_command(host):
    done, tree = host.run(["/bin/sh", "-c", "exit 197"])
    assert done.returncode == 1
    assert b"command exit status 197 is reserved" in done.stderr


def test_state_persists_across_calls_through_the_callers_trees(host):
    tree = host.verify_tree()
    write = ['/bin/sh', '-ec', 'cd -- "$1"; printf one > project-file; printf two > "$HOME/home-file"', "x", str(tree.project)]
    assert host.call(tree.project, tree.home, write).returncode == 0
    append = ['/bin/sh', '-ec', 'cd -- "$1"; test "$(cat project-file)" = one; test "$(cat "$HOME/home-file")" = two; '
              'printf 1 >> project-file; printf 2 >> "$HOME/home-file"', "x", str(tree.project)]
    assert host.call(tree.project, tree.home, append).returncode == 0
    check = ['/bin/sh', '-ec', 'cd -- "$1"; test "$(cat project-file)" = one1; test "$(cat "$HOME/home-file")" = two2',
             "x", str(tree.project)]
    done = host.call(tree.project, tree.home, check)
    assert done.returncode == 0, text(done)


def test_a_seeded_verification_prepares_the_tree_and_runs_every_command(host, tmp_path, monkeypatch):
    source = make_source(tmp_path)
    seed = make_seed(tmp_path)
    command = ("test -d .git && test \"$(git rev-list --count HEAD)\" = 1 && "
               ".venv/bin/python -c 'import tinypkg; assert tinypkg.VALUE == 7'")
    with host.controller(tmp_path, monkeypatch, seed=seed, source=source.path) as controller:
        rows = controller.verify_commands(source.base, "fast", [command, {"run": "exit 3", "expect_exit": 3}])
    assert [row.exit.state for row in rows] == [State.COMPLETED, State.COMPLETED], [row.exit for row in rows]


def test_the_retirement_moves_a_change_directory_in_the_verifier(host, tmp_path, monkeypatch):
    source = make_source(tmp_path)
    record = {"approved_at": support.APPROVED_AT}
    assert datetime.fromtimestamp(support.APPROVED_AT, timezone.utc).date().isoformat() == support.SPEC_DATE
    with host.controller(tmp_path, monkeypatch, source=source.path) as controller:
        changes = finish.retire(controller, source.base, SimpleNamespace(touches=["openspec/**"]),
                                {"spec_change": "local-plan"}, record, TOOL)
    paths = {change.path if hasattr(change, "path") else change[0] for change in changes}
    assert f"openspec/changes/archive/{support.SPEC_DATE}-local-plan/proposal.md" in paths
    assert "openspec/changes/local-plan/proposal.md" in paths


def test_the_final_check_validates_an_unchanged_tree(host, tmp_path, monkeypatch):
    source = make_source(tmp_path)
    candidate = {"files": {"openspec/changes/local-plan/proposal.md": "Fixture proposal\n"}}
    with host.controller(tmp_path, monkeypatch, source=source.path) as controller:
        checks = finish.structural_checks(controller, source.base, source.head, {"spec_change": "local-plan"},
                                          candidate, TOOL)
    assert [row["check"] for row in checks] == ["OpenSpec archive and validation"]


def prepare_worktree(host, tmp_path, monkeypatch, name):
    """A worktree with the two files a preparation needs, prepared by the real controller through the runner."""
    source = make_source(tmp_path)
    seed = make_seed(tmp_path)
    worktree = host.trees / name / "main"
    (worktree / "tests").mkdir(parents=True)
    (worktree / "tests" / "requirements.txt").write_text("tinypkg==1.0\n")
    (worktree / ".gitignore").write_text(".venv/\n")
    (worktree / "source.py").write_text("print('source')\n")
    git(worktree, "init", "-q", "-b", "main")
    (worktree / ".git" / "objects" / "canary").write_text("never sent\n")
    with host.controller(tmp_path, monkeypatch, seed=seed, source=source.path) as controller:
        run = controller._register()
        try:
            assert controller._prepare_worktree(run, worktree) is None
        finally:
            controller._release(run)
    return worktree


def test_a_worktree_preparation_returns_only_the_environment(host, tmp_path, monkeypatch):
    worktree = prepare_worktree(host, tmp_path, monkeypatch, "run1")
    assert (worktree / ".venv" / "pyvenv.cfg").is_file() and (worktree / ".venv" / "bin" / "python").is_symlink()
    assert not (worktree / ".venv.partial-verify").exists()
    assert (worktree / ".git" / "objects" / "canary").read_text() == "never sent\n"
    assert (worktree / "source.py").read_text() == "print('source')\n"
    assert sorted(path.name for path in worktree.iterdir()) == [".git", ".gitignore", ".venv", "source.py", "tests"]


def test_a_prepared_environment_is_used_elsewhere(host, tmp_path, monkeypatch):
    worktree = prepare_worktree(host, tmp_path, monkeypatch, "run2")
    mounts = (f"{worktree}:{worktree}:ro",)
    second = host.image_run(f"{worktree}/.venv/bin/python", "-c", "import sys, tinypkg; print(sys.prefix, tinypkg.VALUE)",
                            mounts=mounts)
    assert second.returncode == 0, second.stdout + second.stderr
    assert second.stdout.split() == [f"{worktree}/.venv", "7"]
    pip = host.image_run(f"{worktree}/.venv/bin/python", "-m", "pip", "--version", mounts=mounts)
    assert pip.returncode == 0 and str(worktree / ".venv") in pip.stdout


def test_the_versions_of_python_git_and_node_equal_the_images(host):
    done, _ = host.run(["/bin/sh", "-c", "python --version; git --version; node --version"])
    assert done.returncode == 0, text(done)
    expected = host.image_run("/bin/sh", "-c", "python --version; git --version; node --version").stdout
    assert done.stdout.decode() == expected and expected.count("\n") == 3


# -- confinement seen from inside --------------------------------------------------------------------------------


def test_no_capability_no_privilege_gain_and_a_seccomp_filter(inside):
    report, _ = inside
    zero = "0000000000000000"
    assert report["caps"] == dict.fromkeys(("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"), zero)
    assert report["no_new_privs"] == "1"
    assert report["seccomp"] == "2"


def test_the_command_runs_as_the_configured_user_and_group(inside):
    report, _ = inside
    uid, gid = os.getuid(), os.getgid()
    assert report["ids"] == [uid, uid, gid, gid]
    assert set(report["groups"]) <= {gid}


def test_the_root_and_the_read_only_mounts_cannot_be_written_but_the_three_directories_can(inside):
    report, tree = inside
    writes = report["writes"]
    for path in PROBE_TARGETS:
        assert writes[path] == "EROFS", f"{path}: {writes[path]}"
    for path in ("/tmp", str(tree.project), str(tree.home)):
        assert writes[path] == 0, f"{path}: {writes[path]}"


def test_the_image_environment_is_absent_and_only_the_requested_variables_exist(host, inside):
    report, tree = inside
    image = json.loads(support.docker("image", "inspect", "--format", "{{json .Config.Env}}", host.image).stdout)
    image_names = {item.split("=", 1)[0] for item in image}
    assert {"PYTHON_VERSION", "GPG_KEY"} <= image_names, "the image no longer sets what this test looks for"
    assert report["environ"] == sorted(host.env(tree.home))


def test_only_the_loopback_interface_exists(inside):
    report, _ = inside
    assert report["interfaces"] == ["lo"]
    assert report["outside"] == errno.errorcode[errno.ENETUNREACH]


def test_loopback_works(inside):
    report, _ = inside
    assert report["loopback"] is True


def test_controller_files_stay_out_of_reach(host):
    secret = host.private / "state.txt"
    outside = host.scratch / "canary.txt"
    value = f"canary-{os.urandom(8).hex()}"
    for path in (secret, outside):
        path.write_text(value)
        path.chmod(0o600)
    docker_socket = "/var/run/docker.sock"
    assert os.path.exists(docker_socket), "the positive control needs the daemon socket at its usual path"
    script = ("import errno, json, os, sys\nout = {}\n"
              "for path in sys.argv[1:]:\n"
              "    try:\n        out[path] = open(path).read()\n"
              "    except OSError as error:\n        out[path] = errno.errorcode[error.errno]\n"
              "print(json.dumps(out))\n")
    paths = [str(secret), str(outside), str(host.private), docker_socket, str(host.base / "launcher.json")]
    assert secret.read_text() == outside.read_text() == value                        # readable before
    done, _ = host.run(["python", "-I", "-c", script, *paths])
    assert done.returncode == 0, text(done)
    seen = json.loads(done.stdout)
    assert set(seen.values()) == {"ENOENT"}, seen
    assert value not in text(done)
    assert secret.read_text() == outside.read_text() == value                        # and readable after


def test_a_listener_on_the_bridge_gateway_is_reached_from_a_plain_container_and_not_from_the_verifier(host):
    gateway = support.docker("network", "inspect", "bridge", "--format",
                             "{{(index .IPAM.Config 0).Gateway}}").stdout.strip()
    accepted = []
    listener = socket.socket()
    listener.bind((gateway, 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    listener.settimeout(0.2)
    stop = threading.Event()

    def accept():
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except OSError:
                continue
            accepted.append(connection)

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    connect = (f"import errno, socket\ntry:\n    socket.create_connection(({gateway!r}, {port}), timeout=5).close()\n"
               "    print('connected')\nexcept OSError as error:\n    print(errno.errorcode[error.errno])")
    try:
        plain = host.image_run("python", "-c", connect, network="bridge")
        assert plain.returncode == 0 and plain.stdout.strip() == "connected", plain.stdout + plain.stderr
        assert len(accepted) == 1, "the positive control did not reach the listener"
        done, _ = host.run(["python", "-I", "-c", connect])
        assert done.returncode == 0 and done.stdout.strip() == b"ENETUNREACH", text(done)
        assert len(accepted) == 1, "the verifier reached the listener"
    finally:
        stop.set()
        thread.join(timeout=5)
        for connection in accepted:
            connection.close()
        listener.close()


def test_the_launcher_logged_every_job_with_its_outcome_and_nothing_else(host):
    assert host.run(["/bin/sh", "-c", "exit 0"])[0].returncode == 0
    lines = [line for line in host.thread.lines if "job=" in line]
    assert lines and all(" outcome=" in line and " shape=" in line and " seconds=" in line for line in lines)
    assert not any(str(host.base) in line or "tld-verify" in line for line in host.thread.lines)
