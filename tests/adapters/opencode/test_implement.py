"""Exercise the attended entry point through real Git with fake workers and GitHub."""
import json
import sys
import time
from collections import Counter
from contextlib import contextmanager
from threading import Barrier, Lock
from types import SimpleNamespace

import pytest
import yaml

from test_plan import BRANCH, PLAN, Inference as Planner, candidate, repo, run as approve  # noqa: F401
from test_worker import runner_fixture

import implement
from plan import context, state_root
from tld.implementation import git as local_git
from tld.implementation.ledger import Ledger
from tld.implementation.publication import PullRequest, ci_state, publish
from tld.plan import local
from tld.workers.process import Invocation
from tld.workers.repository import Blocked, Change, File, InfrastructureStop, Repository
from test_plan import git


class FakeGitHub:
    def __init__(self):
        self.branch = self.pull = None
        self.actions = []
        self.pending = False
        self.uncertain_create = False

    def identity(self):
        return "fixture-bot"

    def inspect(self):
        return self.branch, self.pull

    def push(self, head):
        assert self.branch is None
        self.actions.append(("push", head))
        self.branch = head

    def create(self, head, title, body):
        assert self.branch == head and not self.pull
        self.actions.append(("create", head))
        assert "## Phases" in body and "## Deviations" in body
        self.pull = PullRequest(1, "https://github.com/example/fixture/pull/1", head)
        if self.uncertain_create:
            raise OSError("the connection dropped after the PR was created")
        return self.pull

    def request_review(self, number, reviewers):
        self.actions.append(("request_review", number, reviewers))

    def checks(self, number, head):
        assert number == 1 and head == self.branch == self.pull.head
        self.actions.append(("checks", head))
        return {"checks": [{"name": "tests", "status": "queued" if self.pending else "completed",
                            "conclusion": None if self.pending else "success"}], "statuses": []}


class Inference:
    def __init__(self, *, always_fail=False, finding=None):
        self.attempts = Counter()
        self.barrier = Barrier(2, timeout=10)
        self.lock = Lock()
        self.always_fail = always_fail
        self.finding = finding
        self.calls = []

    @contextmanager
    def prepare(self, job, project, home, prompt):
        with self.lock:
            self.calls.append(job)
        statements = []
        if job.editable:
            phase = json.loads(job.task)["phase"]
            with self.lock:
                self.attempts[phase] += 1
                attempt = self.attempts[phase]
            if phase in ("example", "parallel") and attempt == 1:
                self.barrier.wait()
            path = next(iter(job.paths))
            value = "after"
            if phase == "example" and (attempt == 1 or self.always_fail):
                value = "bad"
            if phase == "parallel" and attempt == 1:
                statements.append("Path('outside.txt').write_text('out of scope')")
            if phase == "retire":
                assert (project / "hello.txt").read_text() == "after"
                assert (project / "independent.txt").read_text() == "after"
            statements.append(f"Path({path!r}).write_text({value!r})")
            if phase == "parallel" and attempt == 3:
                statements[-1] = f"Path({path!r}).write_text('fixed')"
            report = "The change is ready."
        elif job.role:
            report = f"AGENT-REPORT {job.role.name} at={job.role.point} verdict=pass blocking=0 non_blocking=0"
        else:
            report = json.dumps({"verdict": "approve", "findings": [self.finding] if self.finding else []})
            self.finding = None
        statements.append(f"print({report!r})")
        script = "\n".join(["from pathlib import Path", *statements])
        yield Invocation((sys.executable, "-c", script), {"HOME": str(home)})

    def report(self, stdout):
        return stdout.decode().strip()


@pytest.fixture
def execution(repo, tmp_path):
    project, pin = repo
    path = project / ".tld/toolkit.yaml"
    profile = yaml.safe_load(path.read_text())
    profile["git"] = {"bot_login": "fixture-bot", "owner_login": "fixture-owner"}
    profile["verify"] = {"fast": ["! grep -q '^bad$' hello.txt"], "dod": ["test -f guide.md"],
                         "dod_manual": ["Read the fixture diff"],
                         "dod_conditional": [{"when": ["guide.md"], "do": "Confirm the guide can be opened"}]}
    profile["roles"]["required"] += [
        {"role": "security-reviewer", "at": ["implement_phase", "implement_final"], "blocking": True},
        {"role": "code-reviewer", "at": ["implement_final"], "blocking": True},
        {"role": "tech-writer", "at": ["dod"]},
    ]
    path.write_text(yaml.safe_dump(profile))
    git(project, "add", ".tld/toolkit.yaml")
    git(project, "commit", "-qm", "configure verification")
    pin[1] = git(project, "rev-parse", "HEAD")
    text = PLAN.replace("  - id: retire\n", """  - id: parallel
    title: Update an independent fixture
    complexity: S
    touches: [independent.txt]
    brief: "1. Add the independent fixture."
    acceptance: ["The independent fixture exists"]
  - id: retire
""").replace("depends_on: [example]", "depends_on: [example, parallel]\n    human_gate: true")
    paths = {"example": {"edit": ["hello.txt"], "read": []},
             "parallel": {"edit": ["independent.txt"], "read": []},
             "retire": {"edit": ["guide.md"], "read": ["hello.txt", "independent.txt"]}}
    root = state_root(tmp_path / "state", project)
    approval = approve(repo, tmp_path, Planner(candidate(text)), ["approve"])
    assert approval
    file = root / f"{approval}.json"
    scope_path = tmp_path / "scopes.json"
    scope_path.write_text(json.dumps(paths))
    model = tmp_path / "model.json"
    model.touch()
    args = SimpleNamespace(project=project, state_dir=root, approval=approval, branch=BRANCH, resume_ci=False,
                           resume_publication=False, sandbox=runner_fixture(tmp_path), model_config=model,
                           scopes=scope_path, openspec_package=None, title="Update fixture behavior",
                           opencode="unused", parallelism=2, ci_wait=0, pr_template_notes=None)
    return args, root / f"implement-{approval}" / "ledger.json", file


def execute(args, inference, remote, decisions):
    def confirm(gate, evidence):
        decisions.append((gate, evidence))
        return True

    return implement.run(args, runtime_factory=lambda *a, **k: inference,
                         remote_factory=lambda *a: remote, confirm=confirm)


@pytest.mark.slow
def test_parallel_dependencies_retry_scope_roles_and_single_pr(execution):
    args, ledger_file, _ = execution
    remote, inference, decisions = FakeGitHub(), Inference(), []
    pull, state = execute(args, inference, remote, decisions)
    ledger = json.loads(ledger_file.read_bytes())
    base, head = ledger["binding"]["base"], ledger["head"]
    assert state == "observed_complete" and pull.head == head
    assert inference.attempts == {"example": 2, "parallel": 2, "retire": 1}
    a, b, c = (ledger["phases"][name]["attempts"] for name in ("example", "parallel", "retire"))
    assert a[0]["base"] == b[0]["base"] == ledger["anchor"]
    assert a[0]["failure"] == "fast checks failed"
    assert b[0]["failure"] == "worker changed a path outside its approved scope"
    assert c[0]["base"] == b[-1]["integration"]
    assert all(row[-1]["implement_phase"]["passed"] for row in (a, b, c))
    assert {job.role.point for job in inference.calls if job.role} == {"implement_phase", "implement_final", "dod"}
    assert ledger["final"][0]["commit"] == head
    assert {row["gate"] for row in ledger["final"][0]["verification"]} == {"fast", "dod"}
    assert [gate for gate, _ in decisions] == ["manual-before", "phase approval", "DoD judgement", "publication"]
    assert [a[0] for a in remote.actions if a[0] != "checks"] == ["push", "create", "request_review"]
    assert all(action[1] == head for action in remote.actions if action[0] == "checks")
    assert git(args.project, "rev-parse", "HEAD") == base
    assert (args.project / "hello.txt").read_text() == "uncommitted\n"
    assert not (ledger_file.parent / "integration").exists()
    assert ledger["preserved_refs"] == [f"refs/heads/{BRANCH}--example"]
    assert git(args.project, "show", f"{BRANCH}:hello.txt") == "after"
    assert "outside.txt" not in git(args.project, "diff", "--name-only", base, head)

    args.resume_ci = True
    assert execute(args, Inference(), remote, [])[0] == pull
    assert [action[0] for action in remote.actions].count("create") == 1
    assert [action[0] for action in remote.actions].count("request_review") == 1


@pytest.mark.slow
def test_exhausted_retry_keeps_failed_refs_and_stops_dependents(execution):
    args, ledger_file, _ = execution
    remote, inference = FakeGitHub(), Inference(always_fail=True)
    with pytest.raises(Blocked, match="fast checks failed"):
        execute(args, inference, remote, [])
    ledger = json.loads(ledger_file.read_bytes())
    assert ledger["state"] == "blocked"
    assert len(ledger["phases"]["example"]["attempts"]) == 2
    assert ledger["phases"]["retire"]["state"] == "pending"
    assert not ledger["final"] and not remote.actions
    assert len(ledger["preserved_refs"]) == 2


@pytest.mark.slow
def test_final_scoped_repair_and_uncertain_create_reconcile_once(execution):
    args, ledger_file, _ = execution
    remote = FakeGitHub()
    remote.uncertain_create = True
    inference = Inference(finding={"phase": "parallel", "path": "independent.txt",
                                  "detail": "Clarify the independent fixture", "blocking": False})
    with pytest.raises(OSError, match="connection dropped"):
        execute(args, inference, remote, [])
    assert [action[0] for action in remote.actions] == ["push", "create"]
    assert json.loads(ledger_file.read_bytes())["state"] == "publishing"
    args.resume_publication = True
    pull, state = execute(args, Inference(), remote, [])
    assert state == "observed_complete" and pull == remote.pull
    assert [action[0] for action in remote.actions].count("create") == 1
    assert len(json.loads(ledger_file.read_bytes())["final"]) == 2


def test_rejects_tampered_approval_and_scope_before_workers(execution):
    args, ledger_file, file = execution
    scopes = json.loads(args.scopes.read_text())
    scopes["example"]["edit"].append("elsewhere.txt")
    args.scopes.write_text(json.dumps(scopes))
    with pytest.raises(Blocked, match="unauthorized literal scope"):
        execute(args, Inference(), FakeGitHub(), [])
    assert not ledger_file.exists()
    envelope = json.loads(file.read_text())
    envelope["record"]["decision"] = "denied"
    file.write_text(json.dumps(envelope))
    with pytest.raises(local.Invalid, match="unauthenticated"):
        execute(args, Inference(), FakeGitHub(), [])
    assert not ledger_file.exists()


def test_git_replay_rejects_conflict_and_proposal_with_wrong_parent(execution):
    args, _, _ = execution
    binding, profile = context(args.project, BRANCH, False, False)
    base = binding["base"]
    repo = Repository(args.project, profile)
    before = File(0o644, b"trusted\n")
    left = repo.stage(base, (Change("hello.txt", before, File(0o644, b"left")),), "left")
    right = repo.stage(base, (Change("hello.txt", before, File(0o644, b"right")),), "right")
    delta = local_git.validate(repo, base, left, {"hello.txt"}, parents=(base,))
    with pytest.raises(Blocked, match="overlap"):
        local_git.integrate(repo, right, base, left, delta, "integrate")
    with pytest.raises(Blocked, match="exact assigned commit"):
        local_git.validate(repo, left, right, {"hello.txt"}, parents=(left,))


@pytest.mark.parametrize(("observations", "state"), [
    ({}, "unreported"),
    ({"checks": [{"status": "queued", "conclusion": None}]}, "pending"),
    ({"checks": [{"status": "completed", "conclusion": "cancelled"}]}, "failed"),
    ({"statuses": [{"state": "error"}]}, "failed"),
])
def test_ci_states(observations, state):
    assert ci_state({"checks": [], "statuses": [], **observations}) == state


def test_lock_and_unresolved_pr_create_fail_closed(tmp_path):
    ident = "b" * 32
    with Ledger.open(tmp_path, ident) as ledger:
        with pytest.raises(Blocked, match="another controller"):
            with Ledger.open(tmp_path, ident):
                pass
        ledger.save(state="publishing", head="b" * 40, publication={"create_started": True})
        remote = FakeGitHub()
        remote.branch = ledger.data["head"]
        with pytest.raises(Blocked, match="creation is unresolved"):
            publish(ledger, remote, ["fixture-owner"])
        assert not remote.actions


def retirement_setup(execution, tmp_path):
    """An approved spec and model change in the project, and a fake OpenSpec tool that archives it."""
    from tld.implementation import finish
    from tld.sysml import change

    args, _, _ = execution
    project = args.project
    (project / "sysml/model").mkdir(parents=True)
    (project / "sysml/model/core.sysml").write_text(
        "package Fixture { part def First { doc /* First part. */ } }\n")
    sysml_folder = project / "sysml/changes/local-plan"
    change.new_change(project, "local-plan", ["core.sysml"], [])
    (sysml_folder / "model/core.sysml").write_text(
        "package Fixture { part def First { doc /* New part description. */ } }\n")
    (sysml_folder / "proposal.md").write_text(
        "## Why\nA fixture changes.\n\n## What Changes\nThe model documentation changes.\n\n## Impact\nNew document.\n")
    spec_folder = project / "openspec/changes/local-plan"
    spec_folder.mkdir(parents=True)
    (spec_folder / "proposal.md").write_text("Fixture spec change\n")
    files = {path.relative_to(project).as_posix(): path.read_text()
             for folder in (sysml_folder, spec_folder) for path in folder.rglob("*") if path.is_file()}
    for ident in ("local-plan", "other-local-plan"):
        archived = project / f"openspec/changes/archive/2026-01-01-{ident}"
        archived.mkdir(parents=True)
        (archived / "proposal.md").write_text("Previously archived proposal\n")
    git(project, "add", "sysml", "openspec")
    git(project, "commit", "-qm", "approved changes")
    base = git(project, "rev-parse", "HEAD")
    repo = Repository(project, {"docs": {}, "spec": {"version": "2.1.0"}})
    tool = tmp_path / "fake-openspec.py"
    tool.write_text("""
import sys
from pathlib import Path
if sys.argv[1:] == ['archive', 'local-plan', '--yes']:
    dest = Path('openspec/changes/archive')
    dest.mkdir(exist_ok=True)
    Path('openspec/changes/local-plan').rename(dest / '2026-12-11-local-plan')
else:
    assert sys.argv[1:] == ['validate', '--all', '--strict', '--no-interactive']
    assert Path('openspec/changes/archive/2026-12-11-local-plan/proposal.md').is_file()
""")
    argv = (sys.executable, str(tool))
    package = tmp_path / "openspec"
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"name": "@fission-ai/openspec", "version": "2.1.0"}))
    assert finish.openspec_tool(package, "2.1.0") == ("node", str(package / "bin/openspec.js"))
    data = {"spec_change": "local-plan", "sysml_change": "local-plan"}
    phase = SimpleNamespace(touches=["sysml/**", "openspec/**", "docs/architecture.md", "docs/architecture.svg"])
    return args, project, repo, base, files, data, phase, argv


def test_retirement_archives_sysml_and_validates_specs_in_the_offline_runner(execution, tmp_path):
    from tld.implementation import finish
    from tld.workers.local import Controller

    args, project, repo, base, files, data, phase, argv = retirement_setup(execution, tmp_path)
    with Controller(repo, Inference(), args.sandbox, parallelism=1) as workers:
        delta = finish.retire(workers, base, phase, data, {"approved_at": 1_786_000_000}, argv)
        assert any(row.path == "sysml/model/core.sysml" and b"New part" in row.after.data for row in delta)
        assert any(row.path.startswith("sysml/changes/archive/") for row in delta)
        head = repo.stage(base, delta, "retire specification and model")
        assert [row["check"] for row in finish.structural_checks(workers, base, head, data, {"files": files}, argv)] == [
            "OpenSpec archive and validation", "SysML archive, model and render"]
        with pytest.raises(Blocked, match="outside the approved retirement scope"):
            finish.retire(workers, base, SimpleNamespace(touches=["openspec/**"]), data,
                          {"approved_at": 1_786_000_000}, argv)
    assert (project / "openspec/changes/local-plan/proposal.md").is_file()


def test_cleanup_preserves_a_worktree_with_a_staged_index(execution, tmp_path):
    args, _, _ = execution
    binding, profile = context(args.project, BRANCH, False, False)
    base = binding["base"]
    repo = Repository(args.project, profile)
    path = tmp_path / "private-worktree"
    with local_git.integration_tree(repo, path, base) as worktree:
        worktree.git("read-tree", base)
    try:
        assert path.exists()
        assert str(path) in git(args.project, "worktree", "list", "--porcelain")
    finally:
        repo.git("worktree", "remove", "--force", str(path))


def test_github_transport_binds_pr_and_required_checks(execution, monkeypatch):
    from tld.guard.quick import Scope

    args, _, _ = execution
    binding, profile = context(args.project, BRANCH, False, False)
    head = binding["base"]
    scope = Scope(str(args.project), binding["main"], head, BRANCH, frozenset(), profile)
    github = implement.GitHub(args.project, scope)
    github.login = "fixture-bot"
    row = {"number": 1, "state": "open", "html_url": "https://github.com/example/fixture/pull/1",
           "user": {"login": github.login}, "head": {"sha": head, "ref": BRANCH,
                                                    "repo": {"full_name": "example/fixture"}},
           "base": {"ref": binding["main"], "repo": {"full_name": "example/fixture"}}}
    replies = {
        "/pulls/1": row,
        f"/commits/{head}/status?per_page=100": {"total_count": 0, "statuses": []},
        f"/commits/{head}/check-runs?per_page=100": {"total_count": 0, "check_runs": []},
        f"/rules/branches/{binding['main']}": [{"type": "required_status_checks",
                                              "parameters": {"required_status_checks": [{"context": "test"}]}}],
    }
    monkeypatch.setattr(github, "api", lambda endpoint: replies[endpoint])
    assert ci_state(github.checks(1, head)) == "pending"
    row["user"]["login"] = "different-author"
    with pytest.raises(Blocked, match="different repository or branch"):
        github.checks(1, head)


def test_a_runner_failure_in_retirement_and_final_validation_is_an_infrastructure_stop(execution, tmp_path):
    from tld.implementation import finish
    from tld.workers.local import Controller

    args, _, repo, base, files, data, phase, argv = retirement_setup(execution, tmp_path)
    record = {"approved_at": 1_786_000_000}
    with Controller(repo, Inference(), args.sandbox, parallelism=1) as workers:
        head = repo.stage(base, finish.retire(workers, base, phase, data, record, argv), "retire")
    runner = tmp_path / "failing-runner"
    runner.write_text("#!/bin/sh\nexit 197\n")
    runner.chmod(0o700)
    with Controller(repo, Inference(), runner, parallelism=1) as workers:
        for call in (lambda: finish.retire(workers, base, phase, data, record, argv),
                     lambda: finish.structural_checks(workers, base, head, data, {"files": files}, argv)):
            with pytest.raises(InfrastructureStop) as stopped:
                call()
            assert stopped.value.cause == "runner"
