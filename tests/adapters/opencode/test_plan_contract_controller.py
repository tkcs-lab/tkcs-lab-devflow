"""The controller with a plan-file approval: derived scopes, phase verify entries and the verification gate."""
import json
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from plan_contract_support import (Terminal, approve, commit_on, plan_only_commit, remote_head, reseal,
                                   spec_plan_commit)
from test_implement import FakeGitHub as BaseGitHub, Inference, execute, execution  # noqa: F401
from test_plan import BRANCH, PLAN, Inference as Planner, candidate, controller, git, repo, run as plan_session  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

import implement
import quick_git
import worker
from tld.guard.quick import Scope
from tld.implementation import finish
from tld.implementation.publication import PullRequest
from tld.implementation.controller import HumanRequired, Implementation
from tld.plan import manifest
from tld.workers.local import Controller
from tld.workers.repository import Blocked

pytestmark = pytest.mark.slow

SCOPES = {"example": {"edit": ["hello.txt"], "read": []},
          "parallel": {"edit": ["independent.txt"], "read": []},
          "retire": {"edit": ["guide.md"], "read": ["hello.txt", "independent.txt"]}}
VERIFY = {"example": [{"run": "grep -q after hello.txt"}],
          "parallel": [{"run": "grep -q after independent.txt"}],
          "retire": [{"run": "grep -q after guide.md"}]}
TRUSTED = "! grep -q '^bad$' hello.txt"  # the execution profile's fast entry


class FakeGitHub(BaseGitHub):
    """The remote of a plan-file approval starts at the plan commit (`start`, set by `plan_file_args`) and only
    accepts a fast-forward from it; the shared fake asserts an empty remote."""

    start = None

    def __init__(self):
        super().__init__()
        self.branch = self.start

    def push(self, head):
        if self.start is None:
            return super().push(head)
        assert subprocess.run(["git", "-C", str(self.project), "merge-base", "--is-ancestor", self.branch, head]
                              ).returncode == 0
        self.actions.append(("push", head))
        self.branch = head


def execution_text():
    """The text of the `execution` fixture's plan (the phase ids and files that `Inference` hard-codes)."""
    return PLAN.replace("  - id: retire\n", """  - id: parallel
    title: Update an independent fixture
    complexity: S
    touches: [independent.txt]
    brief: "1. Add the independent fixture."
    acceptance: ["The independent fixture exists"]
  - id: retire
""").replace("depends_on: [example]", "depends_on: [example, parallel]\n    human_gate: true")


def v2_text(verify=None, top="", scopes=SCOPES, base=None):
    """The same plan as a manifest_version 2 plan: edit, read and verify added to every phase."""
    text = (base or execution_text()).replace("plan_slug: local-plan\n", "plan_slug: local-plan\nmanifest_version: 2\n", 1)
    text = text.replace("feature_branch: feature/local-plan\n", "feature_branch: feature/local-plan\n" + top, 1)
    rows = {**VERIFY, **(verify or {})}
    for phase, touches in (("example", "hello.txt"), ("parallel", "independent.txt"), ("retire", "guide.md")):
        old = f"    touches: [{touches}]\n"
        assert text.count(old) == 1
        text = text.replace(old, old + f"    edit: {json.dumps(scopes[phase]['edit'])}\n"
                                     f"    read: {json.dumps(scopes[phase]['read'])}\n"
                                     f"    verify: {json.dumps(rows[phase])}\n")
    return text


def ledger_of(args, ident):
    return args.state_dir / f"implement-{ident}" / "ledger.json"


def plan_file_args(execution, repo, monkeypatch, text, *, scopes=False):
    """Approve `text` as a plan-file record (confirming its unknown commands) and return args for it."""
    args, _, _ = execution
    project, pin = repo
    sha, path = plan_only_commit(project, pin, text)
    remote_head(monkeypatch, sha)
    ident = approve(project, args.state_dir, path)
    assert ident
    monkeypatch.setattr(FakeGitHub, "start", sha, raising=False)
    monkeypatch.setattr(FakeGitHub, "project", project, raising=False)
    plan_args = SimpleNamespace(**{**vars(args), "approval": ident, "scopes": None})
    if scopes:
        plan_args.scopes = scopes
    return plan_args, ledger_of(args, ident), sha


def read_ledger(path):
    return json.loads(path.read_bytes())


def spy_verify(monkeypatch):
    calls = []
    original = Controller.verify_commands

    def spy(self, commit, gate, rows, **options):
        calls.append((gate, list(rows)))
        return original(self, commit, gate, rows, **options)

    monkeypatch.setattr(Controller, "verify_commands", spy)
    return calls


def test_plan_contract_controller_no_scope_file(execution, repo, monkeypatch):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    decisions = []
    pull, state = execute(args, Inference(), FakeGitHub(), decisions)
    assert state == "observed_complete"
    ledger = read_ledger(ledger_file)
    plan_path = "docs/local-plan/plan.md"
    docs = controller.context(args.project, BRANCH, False, False)[1]["docs"]
    always = set(docs.get("must_read", ())) | {plan_path} | ({docs["index"]} if docs.get("index") else set())
    derived = manifest.derive_scopes(controller.plan_manifest(v2_text()), None, plan_dir="docs")
    assert derived == SCOPES
    for phase, lists in derived.items():
        row = ledger["phases"][phase]
        assert row["edit"] == lists["edit"] and row["read"] == sorted(set(lists["read"]) | always)
    assert ledger["phases"]["example"]["attempts"][-1]["verification"][-1]["gate"] == "phase-verify"


@pytest.mark.parametrize("case", ["extra-read", "edit-outside-touches"])
def test_plan_contract_controller_no_scope_file_uses_derived_scopes(execution, repo, monkeypatch, case):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    real = manifest.derive_scopes
    seen = []

    def changed(*a, **k):
        seen.append(k)
        result = real(*a, **k)
        if case == "extra-read":
            result["retire"]["read"] = [*result["retire"]["read"], "guide.md.orig"]
        else:
            result["example"]["edit"] = ["hello.txt", "elsewhere.txt"]
        return result

    monkeypatch.setattr(manifest, "derive_scopes", changed)
    if case == "extra-read":
        # The extra path is not a tracked file: the worker preflight refuses it, which shows it was used.
        with pytest.raises(Blocked, match="explicit worker context needs visible regular Git files"):
            execute(args, Inference(), FakeGitHub(), [])
        assert "guide.md.orig" in read_ledger(ledger_file)["phases"]["retire"]["read"]
    else:
        with pytest.raises(Blocked, match="unauthorized literal scope for example"):
            execute(args, Inference(), FakeGitHub(), [])
        assert not ledger_file.exists()
    assert seen and seen[0]["plan_dir"] == "docs"


def test_plan_contract_controller_v1_record_requires_scopes_file(execution):
    args, ledger_file, _ = execution
    args.scopes = None
    with pytest.raises(Blocked) as caught:
        execute(args, Inference(), FakeGitHub(), [])
    assert str(caught.value) == "execution requires --scopes, --sandbox, --model-config and --title"
    assert not ledger_file.exists()


def test_plan_contract_controller_v1_glob_plan_manual_scopes(execution, repo, tmp_path, monkeypatch):
    args, _, _ = execution
    glob = execution_text().replace("touches: [hello.txt]", "touches: [hello.*]")
    ident = plan_session(repo, tmp_path, Planner(candidate(glob)), ["approve"])
    glob_args = SimpleNamespace(**{**vars(args), "approval": ident})

    def refuse(*a, **k):
        raise AssertionError("a version 1 record never derives scopes")

    monkeypatch.setattr(manifest, "derive_scopes", refuse)
    pull, state = execute(glob_args, Inference(), FakeGitHub(), [])
    ledger = read_ledger(ledger_of(args, ident))
    given = json.loads(args.scopes.read_text())
    assert state == "observed_complete" and ledger["state"] == "pr_open" and "source" not in ledger["binding"]
    assert {name: {"edit": row["edit"], "read": [p for p in row["read"] if p in given[name]["read"]]}
            for name, row in ledger["phases"].items()} == given


def test_plan_contract_controller_plan_file_v1_manifest_manual_scopes(execution, repo, monkeypatch):
    glob = execution_text().replace("touches: [hello.txt]", "touches: [hello.*]")
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, glob)
    with pytest.raises(Blocked) as caught:
        execute(args, Inference(), FakeGitHub(), [])
    assert str(caught.value) == ("phase 'example': touches 'hello.*' is not a literal path; use --scopes "
                                 "or rewrite the plan as manifest_version 2")
    assert not ledger_file.exists()
    args.scopes = execution[0].scopes
    pull, state = execute(args, Inference(), FakeGitHub(), [])
    assert state == "observed_complete"
    assert read_ledger(ledger_file)["phases"]["example"]["edit"] == ["hello.txt"]


@pytest.mark.parametrize("equal", [False, True])
def test_plan_contract_controller_scopes_file_must_equal_derived(execution, repo, monkeypatch, tmp_path, equal):
    scopes = json.loads(json.dumps(SCOPES))
    if not equal:
        scopes["example"]["read"] = ["hello.txt"]
    file = tmp_path / "given-scopes.json"
    file.write_text(json.dumps(scopes))
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text(), scopes=file)
    if equal:
        assert execute(args, Inference(), FakeGitHub(), [])[1] == "observed_complete"
    else:
        with pytest.raises(Blocked) as caught:
            execute(args, Inference(), FakeGitHub(), [])
        assert str(caught.value) == "the scope file differs from the derived scopes"
        assert not ledger_file.exists()


def test_plan_contract_controller_unsafe_verify_command(execution, repo, monkeypatch):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    # A control character cannot pass the approval, so the controller's own check is driven directly.
    unsafe = VERIFY["parallel"][0]["run"]
    real = implement.local.safe_text
    monkeypatch.setattr(implement.local, "safe_text", lambda text: text != unsafe and real(text))
    with pytest.raises(Blocked, match="unsafe verification command"):
        execute(args, Inference(), FakeGitHub(), [])
    assert not ledger_file.exists()


@pytest.mark.parametrize("confirmed", [True, False])
def test_plan_contract_controller_confirmed_commands_skip_the_gate(execution, repo, monkeypatch, confirmed):
    command = "test -f hello.txt"
    trusted = {phase: [{"run": TRUSTED}] for phase in VERIFY}
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch,
                                          v2_text(trusted, top=f"verify_after_merge: [{json.dumps(command)}]\n"))
    if not confirmed:
        reseal(args.state_dir, args.approval, lambda record: record.update(confirmed_commands=[]))
    decisions = []
    assert execute(args, Inference(), FakeGitHub(), decisions)[1] == "observed_complete"
    asked = [evidence["commands"] for gate, evidence in decisions if gate == "post-integration commands"]
    assert asked == ([] if confirmed else [[command]])


def test_plan_contract_controller_unconfirmed_unknown_command_never_runs(execution, repo, monkeypatch):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    reseal(args.state_dir, args.approval, lambda record: record.update(confirmed_commands=[]))
    calls = spy_verify(monkeypatch)
    with pytest.raises(HumanRequired):
        implement.run(args, runtime_factory=lambda *a, **k: Inference(), remote_factory=lambda *a: FakeGitHub(),
                      confirm=lambda gate, evidence: gate != "post-integration commands")
    ledger = read_ledger(ledger_file)
    assert ledger["state"] == "blocked" and not calls
    assert "phase-verify" not in json.dumps(ledger) and "grep -q after" not in json.dumps(ledger["phases"])


@pytest.mark.parametrize("confirmed", [True, False])
def test_plan_contract_controller_gate_confirmed_phase_verify_runs(execution, repo, monkeypatch, confirmed):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    reseal(args.state_dir, args.approval, lambda record: record.update(confirmed_commands=[]))
    calls = spy_verify(monkeypatch)

    def confirm(gate, evidence):
        return confirmed or gate != "post-integration commands"

    def run():
        return implement.run(args, runtime_factory=lambda *a, **k: Inference(),
                             remote_factory=lambda *a: FakeGitHub(), confirm=confirm)

    if confirmed:
        run()
        assert [rows for gate, rows in calls if gate == "phase-verify"] == [
            VERIFY[phase] for phase in ("example", "parallel", "retire")]
        return
    with pytest.raises(HumanRequired):
        run()
    assert not calls and read_ledger(ledger_file)["state"] == "blocked"


def test_plan_contract_controller_executed_commands_equal_approved(execution, repo, monkeypatch):
    after = "test -f hello.txt"
    verify = {"example": [{"run": TRUSTED}, {"run": "grep -q missing hello.txt", "expect_exit": 1}]}
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch,
                                          v2_text(verify, top=f"verify_after_merge: [{json.dumps(after)}]\n"))
    calls = spy_verify(monkeypatch)
    assert execute(args, Inference(), FakeGitHub(), [])[1] == "observed_complete"
    rows = {**VERIFY, **verify}
    expected = []
    for phase in ("example", "parallel", "retire"):
        expected.append(("after-merge", [after]))
        expected.append(("phase-verify", [{**row} for row in rows[phase]]))
    assert [call for call in calls if call[0] in ("after-merge", "phase-verify")] == expected
    fast = controller.context(args.project, BRANCH, False, False)[1]["verify"]["fast"]
    assert all(rows == fast for gate, rows in calls if gate == "fast")
    record = json.loads((args.state_dir / f"{args.approval}.json").read_text())["record"]
    assert set(record["confirmed_commands"]) == {after, "grep -q missing hello.txt", "grep -q after independent.txt",
                                                 "grep -q after guide.md"}
    ledger = read_ledger(ledger_file)
    row = ledger["phases"]["example"]["attempts"][-1]["verification"][-1]
    assert (row["gate"], row["command"], row["exit"]["state"]) == ("phase-verify", "grep -q missing hello.txt",
                                                                    "completed")


@pytest.mark.parametrize("expect", [None, 1])
def test_plan_contract_controller_phase_verify_failure_blocks(execution, repo, monkeypatch, expect):
    entry = {"run": "grep -q missing hello.txt", **({} if expect is None else {"expect_exit": expect})}
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text({"example": [entry]}))
    remote = FakeGitHub()
    if expect is not None:
        assert execute(args, Inference(), remote, [])[1] == "observed_complete"
        return
    with pytest.raises(Blocked) as caught:
        execute(args, Inference(), remote, [])
    assert str(caught.value) == "phase-verify checks failed"
    ledger = read_ledger(ledger_file)
    phase = ledger["phases"]["example"]
    assert phase["state"] == "failed" and "integration" not in phase and ledger["state"] == "blocked"
    assert all("integration" not in attempt for attempt in phase["attempts"])
    assert not remote.actions


@pytest.mark.parametrize("alter", [
    lambda row: {**row, "run": row["run"] + " "},
    lambda row: {**row, "run": row["run"].upper()},
    lambda row: {**row, "cwd": "sub"},
], ids=["trailing-space", "case", "other-cwd"])
def test_plan_contract_controller_unlisted_verify_row_blocked(execution, repo, monkeypatch, alter):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    initialize = Implementation.initialize

    def altered(self):
        initialize(self)
        self.phases = [replace(phase, verify=tuple(alter(dict(row)) for row in phase.verify)) for phase in self.phases]

    monkeypatch.setattr(Implementation, "initialize", altered)
    calls = spy_verify(monkeypatch)
    with pytest.raises(Blocked) as caught:
        execute(args, Inference(), FakeGitHub(), [])
    assert str(caught.value) == "verification command was not trusted or confirmed"
    assert not [call for call in calls if call[0] == "phase-verify"]


def test_plan_contract_controller_local_branch_exists(execution, repo, monkeypatch):
    args, ledger_file, sha = plan_file_args(execution, repo, monkeypatch, v2_text())
    git(args.project, "update-ref", f"refs/heads/{BRANCH}", sha)
    with pytest.raises(Blocked) as caught:
        execute(args, Inference(), FakeGitHub(), [])
    assert str(caught.value) == ("the feature branch exists in this checkout; delete the local branch (it stays "
                                 "on origin) and approve again")
    assert not ledger_file.exists() and not ledger_file.parent.joinpath("integration").exists()


def test_plan_contract_controller_worker_refuses_plan_file_record(execution, repo, monkeypatch):
    args, _, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    with pytest.raises(Blocked, match="plan-file approvals run only through implement.py"):
        worker.open_phase(args.project, args.state_dir, args.approval, BRANCH, "example", frozenset({"hello.txt"}))


def git_ok(project, *args):
    return subprocess.run(["git", "-C", str(project), *args], capture_output=True).returncode == 0


def test_plan_contract_controller_starts_from_plan_commit(execution, repo, monkeypatch):
    args, ledger_file, sha = plan_file_args(execution, repo, monkeypatch, v2_text())
    remote = FakeGitHub()
    assert remote.branch == sha
    pull, state = execute(args, Inference(), remote, [])
    ledger = read_ledger(ledger_file)
    base = ledger["binding"]["base"]
    anchor = ledger["anchor"]
    assert state == "observed_complete" and ledger["binding"]["plan_commit"] == sha
    assert git(args.project, "rev-parse", f"{anchor}^") == sha
    assert git(args.project, "rev-parse", f"{anchor}^{{tree}}") == git(args.project, "rev-parse", f"{sha}^{{tree}}")
    assert git_ok(args.project, "merge-base", "--is-ancestor", sha, ledger["head"])
    assert git_ok(args.project, "merge-base", "--is-ancestor", base, sha)
    assert [action[0] for action in remote.actions].count("push") == 1
    assert [action[0] for action in remote.actions].count("create") == 1
    assert remote.branch == ledger["head"] == pull.head


def test_plan_contract_controller_remote_branch_moved(execution, repo, monkeypatch):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    remote, inference = FakeGitHub(), Inference()
    remote.branch = "e" * 40
    with pytest.raises(Blocked, match="no longer equals the approved plan commit, or a pull request exists"):
        execute(args, inference, remote, [])
    assert not inference.calls and not remote.actions and not ledger_file.exists()


def test_plan_contract_controller_plan_commit_with_extra_file(execution, repo, monkeypatch):
    args, ledger_file, sha = plan_file_args(execution, repo, monkeypatch, v2_text())
    other = commit_on(args.project, sha, {"stray.txt": "extra\n"})
    reseal(args.state_dir, args.approval, lambda record: record["binding"].update(plan_commit=other))
    remote, inference = FakeGitHub(), Inference()
    remote.branch = other
    with pytest.raises(Blocked) as caught:
        execute(args, inference, remote, [])
    assert str(caught.value) == "the approved plan commit does not hold the approved bundle"
    assert not inference.calls and not remote.actions
    assert read_ledger(ledger_file)["state"] == "blocked" and "anchor" not in read_ledger(ledger_file)


def test_plan_contract_controller_openspec_marker_in_bundle(execution, repo, monkeypatch):
    args, _, _ = execution
    project, pin = repo
    sha, path = spec_plan_commit(project, pin)
    remote_head(monkeypatch, sha)
    ident = approve(project, args.state_dir, path)
    assert ident
    record = json.loads((args.state_dir / f"{ident}.json").read_text())["record"]
    assert "openspec/changes/local-plan/.openspec.yaml" in record["candidate"]["files"]
    monkeypatch.setattr(FakeGitHub, "start", sha, raising=False)
    monkeypatch.setattr(FakeGitHub, "project", project, raising=False)
    run_args = SimpleNamespace(**{**vars(args), "approval": ident, "scopes": None})
    # No OpenSpec package is installed here and the retirement is not under test: only the anchor is.
    monkeypatch.setattr(finish, "openspec_tool", lambda *a: object())

    class Stopping(Inference):
        @contextmanager
        def prepare(self, job, project, home, prompt):
            raise RuntimeError("stop after the anchor")
            yield

    with pytest.raises(Exception) as caught:
        execute(run_args, Stopping(), FakeGitHub(), [])
    assert str(caught.value) != "the approved plan commit does not hold the approved bundle"
    ledger = read_ledger(ledger_of(args, ident))
    assert git(project, "rev-parse", f"{ledger['anchor']}^") == sha


def test_plan_contract_controller_remote_moved_during_run(execution, repo, monkeypatch):
    args, ledger_file, _ = plan_file_args(execution, repo, monkeypatch, v2_text())
    remote = FakeGitHub()

    class Moving(Inference):
        @contextmanager
        def prepare(self, job, project, home, prompt):
            remote.branch = "d" * 40
            with super().prepare(job, project, home, prompt) as invocation:
                yield invocation

    with pytest.raises(Blocked, match="the remote feature branch no longer equals the approved plan commit"):
        execute(args, Moving(), remote, [])
    assert not remote.actions and remote.pull is None
    assert read_ledger(ledger_file)["state"] != "pr_open"


def test_plan_contract_controller_resume_publication_from_plan_commit(execution, repo, monkeypatch):
    args, ledger_file, sha = plan_file_args(execution, repo, monkeypatch, v2_text())

    class Crashing(FakeGitHub):
        crash = True

        def inspect(self):
            if self.crash and ("push", self.branch) in self.actions:
                self.crash = False
                raise OSError("the process died after the push")
            return super().inspect()

    remote = Crashing()
    with pytest.raises(OSError, match="died after the push"):
        execute(args, Inference(), remote, [])
    ledger = read_ledger(ledger_file)
    assert ledger["state"] == "publishing" and remote.branch == ledger["head"] and remote.pull is None
    args.resume_publication = True
    pull, state = execute(args, Inference(), remote, [])
    assert state == "observed_complete" and pull.head == remote.branch
    assert [action[0] for action in remote.actions].count("push") == 1
    assert [action[0] for action in remote.actions].count("create") == 1


def github_with(repo, expected, **options):
    """A real implement.GitHub (no network) bound to the fixture's origin."""
    project, pin = repo
    binding, profile = controller.context(project, BRANCH, False, False)
    scope = Scope(str(project), binding["main"], binding["base"], BRANCH, frozenset(), profile)
    github = implement.GitHub(project, scope)
    github.expected = expected
    return github


def test_plan_contract_controller_github_branch_available(repo, monkeypatch):
    sha = "a" * 40
    github = github_with(repo, sha)
    pull = PullRequest(1, "https://github.com/example/fixture/pull/1", sha)
    seen = {}
    monkeypatch.setattr(github, "inspect", lambda: seen["value"])
    seen["value"] = (sha, None)
    github.branch_available()
    for value in ((("b" * 40), None), (None, None), (sha, pull)):
        seen["value"] = value
        with pytest.raises(Blocked, match="the remote feature branch moved since approval"):
            github.branch_available()
    # The quick route: expected is None and the shared rule (an existing branch is refused) applies unchanged.
    quick = github_with(repo, None)
    monkeypatch.setattr(quick, "inspect", lambda: pytest.fail("the quick rule never inspects"))
    monkeypatch.setattr(quick_git, "output", lambda *a, **k: b"")
    quick.branch_available()
    monkeypatch.setattr(quick_git, "output", lambda *a, **k: f"{sha}\trefs/heads/{BRANCH}\n".encode())
    with pytest.raises(quick_git.Blocked, match="the run's feature branch already exists"):
        quick.branch_available()
