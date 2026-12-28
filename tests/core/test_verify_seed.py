"""Seeded fresh-tree verification (plan 150, section 3.2): tiny shell scripts stand in for the real seed."""
import errno
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Timer

import pytest

from tld.workers import native_config, native_preflight, process, verify_seed
from tld.workers.local import Job, Kind
from tld.workers.native import NativeController
from tld.workers.native_config import NativeConfig
from tld.workers.process import Exit, State
from tld.workers.repository import Blocked, InfrastructureStop, NeedsHuman, Repository

RUNNER = Path(__file__).resolve().parents[1] / "fixtures" / "opencode-native" / "runner"
PREPARE_REPO = "#!/bin/sh\nset -eu\nprintf x >> \"$HOME/seed/touched\"\n: > .prepared-repo\n"
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
PREPARE_ENV = ("#!/bin/sh\nset -eu\nmkdir -p .venv/bin\n"
               "printf '#!/bin/sh\\nexit 0\\n' > .venv/bin/python\nchmod 755 .venv/bin/python\n")


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def make_seed(root, **scripts):
    for name, text in {"prepare-repo": PREPARE_REPO, "prepare-env": PREPARE_ENV, **scripts}.items():
        path = root / "bin" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
    (root / "wheels").mkdir(exist_ok=True)
    (root / "wheels" / "a.whl").write_text("wheel")
    (root / "cache").mkdir(exist_ok=True)
    (root / "cache" / "c").write_text("cache")
    return root


def pin(seed):
    return verify_seed.digest(seed)


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.project = tmp_path / "source"
        self.project.mkdir()
        git(self.project, "init", "-q")
        git(self.project, "config", "user.name", "Fixture")
        git(self.project, "config", "user.email", "fixture@example.invalid")
        (self.project / "a.txt").write_text("before\n")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "base")
        self.base = git(self.project, "rev-parse", "HEAD")
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.seed = make_seed(tmp_path / "seed")
        self.repo = Repository(self.project, {})

    def make(self, seed="default", sha=None, **over):
        seed = self.seed if seed == "default" else seed
        data = dict(version=1, server="http://127.0.0.1:1", executable=Path("/bin/true"), opencode_version="2.6.4",
                    models=dict.fromkeys(("fast", "standard", "strong"), "m/x"), local_models=("m/x",),
                    agents={"implement": "i", "review": "r"}, worktree_root=self.tmp / "trees",
                    assets_dir=self.tmp / "assets", verify_path="/usr/local/bin:/usr/bin:/bin", deadline_seconds=30,
                    stall_seconds=30, verify_seconds=30, output_bytes=1048576, max_parallel=1, dir_flag=False,
                    verify_seed=seed, verify_seed_sha256=(sha or pin(seed)) if seed else None,
                    runner=RUNNER)
        data.update(over)
        return NativeController(self.repo, NativeConfig(**data), state=self.state, run_id="run1", parallelism=1,
                                feature="feature")

    def verify(self, rows, **over):
        with self.make(**over) as controller:
            return controller.verify_commands(self.base, "fast", rows)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# -- digest and copy ---------------------------------------------------------------------------------------


def test_verify_seed_digest_is_stable_and_covers_content_and_mode(tmp_path):
    root = make_seed(tmp_path / "s")
    first = verify_seed.digest(root)
    assert first == verify_seed.digest(root) and len(first) == 64
    (root / "wheels" / "a.whl").write_text("other")
    changed = verify_seed.digest(root)
    assert changed != first
    (root / "wheels" / "a.whl").write_text("wheel")
    (root / "wheels" / "a.whl").chmod(0o755)
    assert verify_seed.digest(root) not in (first, changed)
    (root / "empty-dir").mkdir()  # directories alone do not count
    (root / "wheels" / "a.whl").chmod(0o600)
    assert verify_seed.digest(root) == first


def test_verify_seed_refuses_links_and_special_files(tmp_path):
    root = make_seed(tmp_path / "s")
    (root / "link").symlink_to("wheels")
    with pytest.raises(Blocked, match="link or special"):
        verify_seed.digest(root)
    with pytest.raises(Blocked):
        verify_seed.copy(root, tmp_path / "copy", "0" * 64)
    (root / "link").unlink()
    os.mkfifo(root / "pipe")
    with pytest.raises(Blocked, match="link or special"):
        verify_seed.digest(root)
    (root / "pipe").unlink()
    (root / "file-link").symlink_to("bin/prepare-env")
    with pytest.raises(Blocked):
        verify_seed.digest(root)


def test_verify_seed_copy_mismatch_needs_a_human(tmp_path):
    root = make_seed(tmp_path / "s")
    with pytest.raises(NeedsHuman, match="verify seed: digest differs from verify_seed_sha256"):
        verify_seed.copy(root, tmp_path / "copy", "0" * 64)
    verify_seed.copy(root, tmp_path / "ok", verify_seed.digest(root))
    assert (tmp_path / "ok" / "wheels" / "a.whl").read_text() == "wheel"


def test_verify_seed_read_only_source_gives_writable_copy(tmp_path):
    root = make_seed(tmp_path / "s")
    expected = verify_seed.digest(root)
    for path in sorted(root.rglob("*"), reverse=True):
        path.chmod(path.stat().st_mode & ~0o222)
    root.chmod(0o555)
    try:
        verify_seed.copy(root, tmp_path / "copy", expected)
        copy = tmp_path / "copy"
        for path in (copy, copy / "wheels", copy / "wheels" / "a.whl", copy / "bin" / "prepare-env"):
            assert os.access(path, os.W_OK)
        assert os.access(copy / "bin" / "prepare-env", os.X_OK) and not os.access(copy / "wheels" / "a.whl", os.X_OK)
        (copy / "wheels" / "new").write_text("x")
    finally:
        root.chmod(0o755)
        for path in root.rglob("*"):
            path.chmod(path.stat().st_mode | 0o700)


def test_verify_seed_digest_command_line(tmp_path):
    src = str(Path(verify_seed.__file__).resolve().parents[2])
    run = lambda *args: subprocess.run([sys.executable, "-m", "tld.workers.verify_seed", *args], capture_output=True,
                                       text=True, env={**os.environ, "PYTHONPATH": src})
    root = make_seed(tmp_path / "s")
    out = run("digest", str(root))
    assert out.returncode == 0 and out.stdout.strip() == verify_seed.digest(root)
    (root / "x").symlink_to("bin")
    bad = run("digest", str(root))
    assert bad.returncode == 1 and "link or special" in bad.stderr
    assert run().returncode == 2


# -- seeded verification -----------------------------------------------------------------------------------


def test_verify_seed_command_using_only_the_prepared_venv_passes(env):
    rows = env.verify([".venv/bin/python -c pass", "test -f .prepared-repo && .venv/bin/python -c pass"])
    assert [row.exit.state for row in rows] == [State.COMPLETED, State.COMPLETED]  # each tree is prepared on its own


def test_verify_seed_environment_of_preparation_and_command(env):
    env.seed = make_seed(env.tmp / "seed2", **{"prepare-env": PREPARE_ENV + "env > \"$HOME/prep-env.txt\"\n"})
    rows = env.verify(["env; cat \"$HOME/prep-env.txt\""], seed=env.seed)
    out = rows[0].exit.stdout.decode().splitlines()
    home = next(line for line in out if line.startswith("HOME=")).removeprefix("HOME=")
    for line in (f"TLD_VERIFY_SEED={home}/seed", f"TLD_CACHE_DIR={home}/seed/cache", "PIP_NO_INDEX=1",
                 f"PIP_FIND_LINKS={home}/seed/wheels", "GIT_ALLOW_PROTOCOL=file", "CI=1"):
        assert out.count(line) == 2, line  # the command and the preparation both see it


def test_verify_seed_commands_do_not_share_state(env):
    source_digest = pin(env.seed)
    first = ('echo dirty >> "$TLD_VERIFY_SEED/wheels/a.whl"; echo dirty > "$HOME/note"; '
             'echo dirty > .venv/marker; test -f "$TLD_VERIFY_SEED/touched"')
    second = ('test "$(cat "$TLD_VERIFY_SEED/wheels/a.whl")" = wheel && test ! -e "$HOME/note" && '
              'test ! -e .venv/marker && test "$(cat "$TLD_VERIFY_SEED/touched")" = x')
    rows = env.verify([first, second])
    assert [row.exit.state for row in rows] == [State.COMPLETED, State.COMPLETED], rows[1].exit.stderr
    assert pin(env.seed) == source_digest and not (env.seed / "touched").exists()


def test_verify_seed_digest_mismatch_stops_for_a_human(env):
    with pytest.raises(NeedsHuman, match="verify seed: digest differs from verify_seed_sha256"):
        env.verify(["true"], sha="0" * 64)


def test_verify_seed_seed_changed_since_pinned_stops(env):
    sha = pin(env.seed)
    (env.seed / "wheels" / "a.whl").write_text("tampered")
    with pytest.raises(NeedsHuman, match="digest differs"):
        env.verify(["true"], sha=sha)


def test_verify_seed_preparation_failure_stops_without_running_the_command(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": "#!/bin/sh\necho no wheel for pip >&2\nexit 7\n"})
    with pytest.raises(NeedsHuman, match=r"verification environment: prepare-env failed: no wheel for pip"):
        env.verify(["echo ran > ran.txt"], seed=seed)
    seed = make_seed(env.tmp / "s3", **{"prepare-repo": "#!/bin/sh\necho git broke >&2\nexit 1\n"})
    with pytest.raises(NeedsHuman, match=r"prepare-repo failed: git broke"):
        env.verify(["true"], seed=seed)


@pytest.mark.slow
def test_verify_seed_preparation_timeout_stops_for_a_human(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": "#!/bin/sh\nsleep 30\n"})
    with pytest.raises(NeedsHuman, match=r"prepare-env failed"):
        env.verify(["true"], seed=seed, verify_seconds=1)


@pytest.mark.slow
def test_verify_seed_command_timeout_stops_as_infrastructure(env):
    with pytest.raises(InfrastructureStop) as stopped:
        env.verify(["sleep 30"], verify_seconds=1)
    assert stopped.value.cause == "timeout"


def test_verify_seed_failed_command_is_a_failed_check_not_a_stop(env):
    rows = env.verify(["exit 3"])
    assert rows[0].exit.state == State.FAILED and rows[0].exit.code == 3


def test_verify_seed_preparation_failure_does_not_satisfy_expect_exit(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": "#!/bin/sh\nexit 1\n"})
    with pytest.raises(NeedsHuman):
        env.verify([{"run": "exit 1", "expect_exit": 1}], seed=seed)
    ok = env.verify([{"run": "exit 1", "expect_exit": 1}])
    assert ok[0].exit.state == State.COMPLETED


def test_verify_seed_preparation_cannot_leave_the_exit_marker(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": PREPARE_ENV + "printf 1 > \"$HOME/exit-code\"\n"})
    rows = env.verify([{"run": "exit 5", "expect_exit": 1}], seed=seed)
    assert rows[0].exit.state == State.FAILED


def test_verify_seed_exit_zero_inside_prepare_still_runs_the_command(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": "#!/bin/sh\nexit 0\n"})
    rows = env.verify(["echo ran > ran.txt; cat ran.txt"], seed=seed)
    assert rows[0].exit.state == State.COMPLETED and rows[0].exit.stdout == b"ran\n"


def test_verify_seed_cancel_gives_cancelled(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-env": "#!/bin/sh\nsleep 30\n"})
    with env.make(seed=seed) as controller:
        run_cancel = []
        original = controller._register

        def register(cancel=None):
            run = original(cancel)
            run_cancel.append(run.cancel)
            return run

        controller._register = register
        Timer(0.5, lambda: run_cancel[0].set()).start()
        rows = controller.verify_commands(env.base, "fast", ["true", "true"])
    assert len(rows) == 1 and rows[0].exit.state == State.CANCELLED


def test_verify_seed_changed_tracked_file_fails_the_check(env):
    seed = make_seed(env.tmp / "s2", **{"prepare-repo": PREPARE_REPO + "echo changed >> a.txt\n"})
    rows = env.verify(["true"], seed=seed)
    assert rows[0].exit.state == State.FAILED and rows[0].exit.reason == "verification changed its inputs"


def test_verify_seed_offline_command_prepares_nothing(env, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    with env.make() as controller:
        done = controller.offline_command(tree, ["/bin/sh", "-c", "env > env.txt; ls -A"])
    assert done.state == State.COMPLETED and done.stdout == b"env.txt\n"
    text = (tree / "env.txt").read_text()
    assert "TLD_VERIFY_SEED" not in text and "PIP_NO_INDEX" not in text and "GIT_ALLOW_PROTOCOL=\n" in text
    assert not (env.seed / "touched").exists()


def test_verify_seed_without_keys_the_environment_is_todays(env):
    rows = env.verify(["env; test ! -e .venv && test ! -e .git"], seed=None)
    lines = rows[0].exit.stdout.decode().splitlines()
    assert rows[0].exit.state == State.COMPLETED
    # TLD_WORKER_LIMITS is the runner's (docs/guides/opencode-workers.md); the stand-in runner passes it on
    assert "GIT_ALLOW_PROTOCOL=" in lines and not any(line.startswith(("TLD_", "PIP_")) for line in lines
                                                      if not line.startswith("TLD_WORKER_LIMITS="))


def test_verify_seed_preflight_checks_and_records_the_digest(env, monkeypatch):
    monkeypatch.setattr(native_preflight, "_assets", lambda config: __import__("tld").__version__)
    monkeypatch.setattr(native_preflight, "_opencode", lambda config: "2.6.4")
    monkeypatch.setattr(native_preflight, "_server", lambda config: None)
    with env.make() as controller:
        facts = native_preflight.check(controller.config, env.project)
        assert facts["verify_seed_sha256"] == pin(env.seed)
    with env.make(seed=None) as controller:
        assert "verify_seed_sha256" not in native_preflight.check(controller.config, env.project)
    with env.make(sha="0" * 64) as controller:
        with pytest.raises(NeedsHuman, match="digest differs"):
            native_preflight.check(controller.config, env.project)


def test_verify_seed_needs_human_is_a_blocked_and_humanrequired_is_one():
    from tld.implementation.controller import HumanRequired
    assert issubclass(NeedsHuman, Blocked) and issubclass(HumanRequired, NeedsHuman)
    assert native_config.NativeConfig.__dataclass_fields__["verify_seed"].default is None


def test_verify_seed_faults_during_verification_stop_for_a_human(env):
    (env.seed / "late-link").symlink_to("bin")
    with pytest.raises(NeedsHuman, match="verify seed"):
        env.verify(["true"], sha=verify_seed.digest(make_seed(env.tmp / "other")))
    (env.seed / "late-link").unlink()
    sha = pin(env.seed)
    (env.seed / "bin" / "prepare-env").unlink()
    with pytest.raises(NeedsHuman):
        env.verify(["true"], sha=sha)


@pytest.mark.slow
@pytest.mark.parametrize("failure", ["fails", "times out"])
def test_verify_seed_preparation_stop_is_never_retried(env, failure):
    from types import SimpleNamespace

    from tld.implementation.controller import Implementation
    body = "#!/bin/sh\nexit 7\n" if failure == "fails" else "#!/bin/sh\nsleep 30\n"
    seed = make_seed(env.tmp / "s2", **{"prepare-env": body})
    env.repo.profile["verify"] = {"fast": ["true"]}
    phase = SimpleNamespace(id="p1", edits=frozenset({"a.txt"}), retire=False, verify=())
    attempt = {"base": env.base, "result": env.base, "state": "running", "number": 1}
    starts = []
    with env.make(seed=seed, verify_seconds=1 if failure == "times out" else 30) as workers:
        turns = []
        original = workers.start
        workers.start = lambda job: turns.append(job) or original(job)
        stub = object.__new__(Implementation)
        stub.workers, stub.repo = workers, env.repo
        stub.ledger = SimpleNamespace(data={"head": env.base, "phases": {"p1": {}}}, save=lambda **kw: None)
        stub._start = lambda *args, **kwargs: starts.append(args) or pytest.fail("a retry started")
        with pytest.raises(NeedsHuman, match="verification environment: prepare-env failed"):
            stub._try_phase(None, phase, attempt, retry=True)
    state = "failed" if failure == "fails" else "infrastructure"
    assert starts == [] and turns == [] and attempt["state"] == state
    assert stub.ledger.data["phases"]["p1"]["state"] == state
    assert attempt.get("infrastructure") == (None if failure == "fails" else "timeout")


def reserved(tmp_path, condition="true"):
    """A runner that exits with the reserved status where `condition` holds and passes through otherwise."""
    runner = tmp_path / "reserved-runner"
    runner.write_text(f'#!/bin/sh\nif {condition}; then echo broken >&2; exit 197; fi\nexec {RUNNER} "$@"\n')
    runner.chmod(0o700)
    return runner


def test_verify_seed_reserved_status_in_preparation_stops_without_the_command(env):
    ran = env.tmp / "ran"
    runner = reserved(env.tmp, 'case "$*" in *prepare-repo*) true ;; *) false ;; esac')
    with pytest.raises(InfrastructureStop, match="prepare-repo") as stopped:
        env.verify([f"touch {ran}"], runner=runner)
    assert stopped.value.cause == "runner" and not ran.exists()


def test_verify_seed_offline_command_reports_a_runner_failure(env, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    with env.make(runner=reserved(env.tmp)) as controller:
        with pytest.raises(InfrastructureStop, match="status 197: broken"):
            controller.offline_command(tree, ["true"])


@pytest.mark.parametrize("error", [errno.EBUSY, errno.EACCES])
@pytest.mark.parametrize("place", ["verify_commands", "worktree"])
@pytest.mark.parametrize("stopping", [True, False], ids=["stop", "control"])
def test_a_failing_cleanup_does_not_hide_an_infrastructure_stop(env, monkeypatch, error, place, stopping):
    name = "stuck-file-of-this-test"
    plant = f'touch "$3/{name}"'  # $3 is the home of the call, inside the temporary tree
    runner = env.tmp / "cleanup-runner"
    runner.write_text(f'#!/bin/sh\n{plant}\n' + ("exit 197\n" if stopping else f'exec {RUNNER} "$@"\n'))
    runner.chmod(0o700)
    real = os.unlink

    def stuck(path, *args, **kwargs):
        if os.path.basename(os.fsdecode(path)) == name:
            raise OSError(error, os.strerror(error))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(tempfile, "tempdir", str(env.tmp))  # what cannot be removed stays under the test directory
    with env.make(runner=runner, seed=None if place == "verify_commands" else env.seed) as controller:
        tree = env.tmp / "worktree"
        tree.mkdir()
        monkeypatch.setattr(os, "unlink", stuck)
        if place == "verify_commands":
            if stopping:
                with pytest.raises(InfrastructureStop) as stopped:
                    controller.verify_commands(env.base, "fast", ["true"])
                assert stopped.value.cause == "runner"
            else:
                with pytest.raises(OSError) as raised:
                    controller.verify_commands(env.base, "fast", ["true"])
                assert raised.value.errno == error
        else:
            monkeypatch.setattr(controller.workspace, "provision", lambda label, base: tree)
            monkeypatch.setattr(controller.workspace, "shared_state", lambda cwd: None)
            monkeypatch.setattr(controller.workspace, "refs", lambda: None)
            result = controller.execute(Job(Kind.IMPLEMENT, env.base, "task", "standard", frozenset({"a.txt"}),
                                            label="p1-1"))
            if stopping:
                assert result.infrastructure == "runner"
            else:
                assert result.infrastructure == "" and "prepare-env cleanup failed" in result.stop


@pytest.mark.parametrize(("stderr", "expected"), [
    (b"noise\nreason", ": reason"),
    (b"noise\nreason\n\n  \n", ": reason"),
    (b"cleanup\ntoken " + TOKEN.encode(), ": " + NativeController.WITHHELD),
    (b"token " + TOKEN.encode() + b"\nharmless", ": " + NativeController.WITHHELD),
    (TOKEN.encode()[:12] + b"\x00" + TOKEN.encode()[12:], ": " + NativeController.WITHHELD),
    (b"", ""),
    (b"x" * 20000, ""),
    (b"why\n\x00", ""),
], ids=["last-line", "trailing-blank", "token-last", "token-earlier", "token-split", "empty", "too-long", "control-only"])
def test_runner_reason_never_shows_a_credential(stderr, expected):
    done = Exit(State.FAILED, 197, b"", stderr, process.UNSUCCESSFUL)
    assert NativeController._runner_reason(done) == expected
