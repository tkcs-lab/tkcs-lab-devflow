"""The controller with a plan-file approval: derived scopes, phase verify entries and the verification gate."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from plan_contract_support import Terminal, approve, plan_only_commit, remote_head, reseal
from test_implement import FakeGitHub, Inference, execute, execution  # noqa: F401
from test_plan import BRANCH, PLAN, Inference as Planner, candidate, controller, git, repo, run as plan_session  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

import implement
import worker
from tld.implementation.controller import HumanRequired, Implementation
from tld.plan import manifest
from tld.workers.local import Controller
from tld.workers.repository import Blocked

SCOPES = {"example": {"edit": ["hello.txt"], "read": []},
          "parallel": {"edit": ["independent.txt"], "read": []},
          "retire": {"edit": ["guide.md"], "read": ["hello.txt", "independent.txt"]}}
VERIFY = {"example": [{"run": "grep -q after hello.txt"}],
          "parallel": [{"run": "grep -q after independent.txt"}],
          "retire": [{"run": "grep -q after guide.md"}]}
TRUSTED = "! grep -q '^bad$' hello.txt"  # the execution profile's fast entry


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
