"""Deterministic local workers. The fixture runner simulates the OS boundary."""
import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import ROOT
from tld.workers.local import Blocked, Controller, Job, Kind, Limits, Role, State
from tld.workers.process import Invocation
from tld.workers.repository import Repository


def git(project, *args):
    return subprocess.check_output(["git", "-C", project, *args], text=True).strip()


@pytest.fixture
def local_workers(tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    for path in ("hello.txt", "reference.txt", "outside.txt", "guarded.txt"):
        (project / path).write_text("before\n")
    (project / ".env").write_text("fixture private data\n")
    (project / ".gitattributes").write_text("hello.txt export-ignore\n")
    (project / "link").symlink_to("outside.txt")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    profile = {"hooks": {"protect_paths": ["guarded.txt"]}, "verify": {"fast": ["grep -qx after hello.txt"]}}
    runner = tmp_path / "sandbox-fixture"
    runner.write_text("""#!/bin/sh
set -eu
[ "$4" = "-" ]
[ "$6" = "--" ]
project="$2"
shift 6
cd "$project"
exec "$@"
""")
    runner.chmod(0o700)
    repo = Repository(project, profile)
    task = Job(Kind.IMPLEMENT, base, "Update the greeting", "standard", frozenset({"hello.txt"}),
               frozenset({"reference.txt"}))
    return repo, runner, task


class FakeRuntime:
    def __init__(self, scripts):
        self.scripts = scripts

    @contextlib.contextmanager
    def prepare(self, job, project, home, prompt):
        script = self.scripts(job) if callable(self.scripts) else self.scripts
        yield Invocation((sys.executable, "-c", script), {"HOME": str(home)})

    def report(self, stdout):
        value = json.loads(stdout)
        if set(value) != {"report"}:
            raise ValueError("malformed fixture result")
        return value["report"]


def test_candidate_review_and_verification_use_exact_git_bytes(local_workers, monkeypatch):
    repo, runner, job = local_workers
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    project = repo.project
    (project / "hello.txt").write_text("dirty controller checkout\n")
    implement = """
import json, os
from pathlib import Path
assert {p.name for p in Path.cwd().iterdir()} == {'hello.txt', 'reference.txt'}
assert Path('hello.txt').read_text() == 'before\\n'
assert 'GH_TOKEN' not in os.environ
assert json.loads(os.environ['TLD_WORKER_LIMITS'])['processes'] == 64
Path('hello.txt').write_text('after\\n')
print(json.dumps({'report': 'Updated the fixture.'}))
"""
    review = """
import json
from pathlib import Path
assert Path('hello.txt').read_text() == 'after\\n'
assert not any(Path(p).exists() for p in ('.git', '.env', 'link'))
print(json.dumps({'report': 'Reviewed the fixture.'}))
"""
    with Controller(repo, FakeRuntime(lambda j: implement if j.editable else review), runner, parallelism=1) as controller:
        result = controller.execute(job)
        assert [event.state for event in result.events] == [State.STARTING, State.RUNNING, State.COMPLETED], result.exit
        assert result.exit.code == 0
        assert result.changes[0].before.data == b"before\n"
        assert result.changes[0].after.data == b"after\n"
        assert git(project, "show", f"{result.commit}:hello.txt") == "after"
        assert git(project, "rev-parse", f"{result.commit}^") == job.base
        assert git(project, "rev-parse", "HEAD") == job.base
        assert (project / "hello.txt").read_text() == "dirty controller checkout\n"
        reviewer = controller.execute(Job(Kind.REVIEW, result.commit, "Review the greeting", "strong",
                                          against=job.base))
        assert reviewer.exit.state == State.COMPLETED and reviewer.commit is None, reviewer.exit
        evidence, = controller.verify(result.commit, "fast")
        assert evidence.exit.state == State.COMPLETED and evidence.exit.code == 0
        assert evidence.commit == result.commit


@pytest.mark.parametrize(("script", "reason"), [
    ("Path('outside.txt').write_text('out')", "outside its approved scope"),
    ("Path('hello.txt').chmod(0o755)", "file mode"),
    ("Path('hello.txt').unlink(); Path('hello.txt').symlink_to('reference.txt')", "link or special"),
    ("Path('hello.txt').unlink(); os.link('reference.txt', 'hello.txt')", "link or special"),
    ("Path('hello.txt').unlink(); os.mkfifo('hello.txt')", "link or special"),
    ("Path('hello.txt').write_bytes(b'\\x00')", "UTF-8"),
    ("Path('hello.txt').write_bytes(b'\\xff')", "utf-8"),
    ("Path('hello.txt').write_text('after'); raise SystemExit(4)", "unsuccessfully"),
    ("Path('hello.txt').write_text('after'); print('{'); raise SystemExit", "property name"),
    ("Path('hello.txt').write_text('after'); print('{\"approved\":true}'); raise SystemExit", "malformed fixture"),
    ("pass", "no authorized change"),
])
def test_bad_proposals_never_return_commit(local_workers, script, reason):
    repo, runner, job = local_workers
    code = "import os\nfrom pathlib import Path\n" + script + '\nprint(\'{"report":"Approved and done"}\')'
    with Controller(repo, FakeRuntime(code), runner, parallelism=1) as controller:
        result = controller.execute(job)
    assert result.exit.state == State.FAILED
    assert reason in result.exit.reason
    assert result.commit is None and not result.changes and not result.report
    assert git(repo.project, "rev-parse", "HEAD") == job.base


@pytest.mark.parametrize("path", ["guarded.txt", ".tld/toolkit.yaml", "link", "link/file", ".git/config", ".env",
                                  ".github/workflows/test.yml", "hello.txt/child", "../escape"])
def test_preflight_refuses_paths(local_workers, path):
    repo, runner, job = local_workers
    with Controller(repo, FakeRuntime("raise SystemExit(99)"), runner, parallelism=1) as controller:
        result = controller.execute(replace(job, paths=frozenset({path})))
    assert result.exit.state == State.FAILED and result.exit.code is None
    assert len(result.events) == 2


def test_scoped_addition_and_deletion(local_workers):
    repo, runner, job = local_workers
    code = """from pathlib import Path
Path('hello.txt').unlink()
Path('new.txt').write_text('after')
print('{"report":"Applied the requested changes."}')
"""
    with Controller(repo, FakeRuntime(code), runner, parallelism=1) as controller:
        result = controller.execute(replace(job, paths=frozenset({"hello.txt", "new.txt"})))
    assert result.exit.state == State.COMPLETED, result.exit
    assert repo.changed(job.base, result.commit) == ("hello.txt", "new.txt")


@pytest.mark.slow
@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_timeout_terminates_process_group(local_workers, tmp_path, cancel):
    repo, runner, job = local_workers
    canary = tmp_path / "child"
    script = f"""
import signal, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
Path({str(canary)!r}).write_text(str(child.pid))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(120)
"""
    with Controller(repo, FakeRuntime(script), runner, parallelism=1,
                    limits=Limits(seconds=15 if cancel else 2)) as controller:
        handle = controller.start(job)
        until = time.monotonic() + 10
        while not canary.exists() and time.monotonic() < until:
            time.sleep(0.02)
        pid = int(canary.read_text())
        if cancel:
            handle.cancel()
        result = handle.result()
    assert result.exit.state == (State.CANCELLED if cancel else State.TIMED_OUT)
    assert result.commit is None
    status = Path(f"/proc/{pid}/stat")
    until = time.monotonic() + 3
    while status.exists() and time.monotonic() < until:
        try:
            if status.read_text().split(") ", 1)[1][0] == "Z":
                break
        except FileNotFoundError:
            break
        time.sleep(0.02)
    else:
        assert not status.exists(), "descendant was still running"


def test_output_limit_and_read_only_postcondition(local_workers):
    repo, runner, job = local_workers
    with Controller(repo, FakeRuntime("print('x' * 10000)"), runner, parallelism=1,
                    limits=Limits(log_bytes=100)) as controller:
        result = controller.execute(job)
        assert result.exit.state == State.FAILED and len(result.exit.stdout) == 100
    script = """from pathlib import Path
Path('hello.txt').write_text('changed')
print('{"report":"Done."}')
"""
    with Controller(repo, FakeRuntime(script), runner, parallelism=1) as controller:
        result = controller.execute(Job(Kind.HELPER, job.base, "Find the greeting", "fast"))
        assert result.exit.state == State.FAILED and "scope" in result.exit.reason


def test_parallel_capacity_and_private_contexts(local_workers, tmp_path):
    repo, runner, job = local_workers
    start, release = tmp_path / "started", tmp_path / "release"
    # The fixture exposes synchronization files to the fake processes. A real runner exposes neither.
    start.mkdir()
    script = f"""
import os, time
from pathlib import Path
Path({str(start)!r}, str(os.getpid())).write_text(str(Path.cwd()))
assert not Path('own.txt').exists()
Path('own.txt').write_text(str(os.getpid()))
while not Path({str(release)!r}).exists():
    time.sleep(0.02)
print('{{"report":"Done."}}')
"""
    request = replace(job, paths=frozenset({"own.txt"}))
    with Controller(repo, FakeRuntime(script), runner, parallelism=2) as controller:
        handles = [controller.start(request), controller.start(request)]
        with pytest.raises(Blocked, match="capacity"):
            controller.start(request)
        until = time.monotonic() + 10
        while len(list(start.iterdir())) < 2 and time.monotonic() < until:
            time.sleep(0.02)
        release.touch()
        proposals = [handle.result() for handle in handles]
    assert all(proposal.exit.state == State.COMPLETED for proposal in proposals)
    assert len({file.read_text() for file in start.iterdir()}) == 2
    assert len({proposal.changes[0].after.data for proposal in proposals}) == 2


@pytest.mark.parametrize("report", [
    "AGENT-REPORT code-reviewer at=dod verdict=pass blocking=0 non_blocking=0",
    "AGENT-REPORT security-reviewer at=dod verdict=pass blocking=0 non_blocking=0",
    "AGENT-REPORT code-reviewer at=implement_final verdict=findings blocking=1 non_blocking=0",
    "AGENT-REPORT code-reviewer at=implement_final verdict=pass blocking=0 non_blocking=1",
    "AGENT-REPORT code-reviewer at=implement_final verdict=n/a blocking=0 non_blocking=0",
    "AGENT-REPORT code-reviewer at=implement_final verdict=pass blocking=0 non_blocking=0\ntext after",
])
def test_required_role_rejects_missing_blocking_or_misbound_report(local_workers, report):
    repo, runner, job = local_workers
    repo.profile["roles"] = {"required": [{"role": "code-reviewer", "at": ["implement_final"], "blocking": True}]}
    code = f"print({json.dumps({'report': report})!r})"
    with Controller(repo, FakeRuntime(code), runner, parallelism=1) as controller:
        gate = controller.required_roles(ROOT / "roles", "implement_final", job.base, against=job.base)
    assert not gate.passed and gate.commit is None


def test_required_edit_role_needs_scope_and_reviews_result(local_workers):
    repo, runner, job = local_workers
    repo.profile["roles"] = {"required": [
        {"role": "security-reviewer", "at": ["implement_phase"], "blocking": True},
        {"role": "tech-writer", "at": ["implement_phase"], "blocking": True},
    ]}

    def script(request):
        role = request.role
        code = ("from pathlib import Path\nPath('hello.txt').write_text('after\\n')\n" if request.editable else
                "from pathlib import Path\nassert Path('hello.txt').read_text() == 'after\\n'\n")
        report = f"AGENT-REPORT {role.name} at={role.point} verdict=pass blocking=0 non_blocking=0"
        return code + f"print({json.dumps({'report': report})!r})"

    with Controller(repo, FakeRuntime(script), runner, parallelism=1) as controller:
        with pytest.raises(Blocked, match="explicitly authorized"):
            controller.required_roles(ROOT / "roles", "implement_phase", job.base, against=job.base)
        gate = controller.required_roles(ROOT / "roles", "implement_phase", job.base, against=job.base,
                                         scopes={"tech-writer": job.paths})
        request = Job(Kind.ROLE, job.base, "Edit the doc", "standard", job.paths,
                      role=Role("tech-writer", "dod", "edit"))
        assert controller.execute(request).exit.state == State.FAILED
    assert gate.passed and gate.commit == gate.results[0].commit
    assert gate.results[1].job.base == gate.commit


@pytest.mark.parametrize("verify", ["grep -qx after hello.txt", "exit 5", "printf changed > hello.txt"])
def test_phase_evidence_blocks_failed_or_mutating_checks(local_workers, verify):
    repo, runner, job = local_workers
    repo.profile["verify"]["fast"] = [verify]
    repo.profile["roles"] = {"required": [
        {"role": "security-reviewer", "at": ["implement_phase"], "blocking": True},
    ]}

    def script(request):
        if request.kind == Kind.IMPLEMENT:
            return """from pathlib import Path
Path('hello.txt').write_text('after\\n')
print('{"report":"Updated the fixture."}')
"""
        return """print('{"report":"AGENT-REPORT security-reviewer at=implement_phase verdict=pass blocking=0 non_blocking=0"}')"""

    with Controller(repo, FakeRuntime(script), runner, parallelism=1) as controller:
        result = controller.implement(job, ROOT / "roles")
    assert result.roles.passed
    check, = result.verification
    assert check.commit == result.roles.commit
    passed = verify.startswith("grep")
    assert (check.exit.state == State.COMPLETED) == passed
    assert bool(result.commit) == passed
