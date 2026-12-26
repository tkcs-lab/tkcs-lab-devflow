"""Scenario `Phase evaluation never publishes` (plan 150, section 3.8), through `implement.run` and `main`.

A fake `opencode`, real Git and the real `NativeController`; the profile requires `reflektor` at `dod`, which the
native route cannot run, so only an evaluation (which checks the `implement_phase` roles alone) can accept it.
"""
import json
import re
import sys
from types import SimpleNamespace

import pytest
import yaml

from conftest import ROOT  # noqa: F401  (puts the adapters on the path)

import test_native_entry
from test_native_entry import keep_sigint_disposition  # noqa: F401
from test_native_reliability import Joined, script
from test_implement import execution  # noqa: F401
from test_plan import BRANCH, PLAN, git, repo  # noqa: F401
from test_plan_contract_controller import SCOPES, VERIFY
from test_worker import runner_fixture  # noqa: F401

import implement
from tld.workers.native import NativeController
from tld.workers.repository import Blocked, NeedsHuman

pytestmark = pytest.mark.slow

RECOVERY = "orphan session recovery"


def single_text(*, guide=True):
    """The plan's `example` phase alone (the manifest of an evaluation plan), editing guide.md too when `guide`: the
    profile's `dod` command needs that file."""
    text = PLAN.split("  - id: retire\n")[0] + "```\n"
    old = "Display the example first, with its description on the next line.\n"
    text = text.replace(old, old + test_native_entry.CROSS_CUTTING, 1)
    text = text.replace("plan_slug: local-plan\n", "plan_slug: local-plan\nmanifest_version: 2\n", 1)
    touches, edit = ("hello.txt, guide.md", ["hello.txt", "guide.md"]) if guide else ("hello.txt", ["hello.txt"])
    old = "    touches: [hello.txt]\n"
    assert text.count(old) == 1
    return text.replace(old, f"    touches: [{touches}]\n    edit: {json.dumps(edit)}\n    read: []\n"
                             f"    verify: {json.dumps(VERIFY['example'])}\n")


def two_text():
    """The two-phase plan: `retire` depends on `example`."""
    text = PLAN.replace("plan_slug: local-plan\n", "plan_slug: local-plan\nmanifest_version: 2\n", 1)
    old = "Display the example first, with its description on the next line.\n"
    text = text.replace(old, old + test_native_entry.CROSS_CUTTING, 1)
    for phase, touches in (("example", "hello.txt"), ("retire", "guide.md")):
        old = f"    touches: [{touches}]\n"
        assert text.count(old) == 1
        text = text.replace(old, old + f"    edit: {json.dumps(SCOPES[phase]['edit'])}\n"
                                       f"    read: {json.dumps(['hello.txt'] if phase == 'retire' else [])}\n"
                                       f"    verify: {json.dumps(VERIFY[phase])}\n")
    return text


def make(plan, execution, repo, monkeypatch, tmp_path, request):
    """A native run of `plan` under a profile that requires `reflektor` at `dod`."""
    project, pin = repo
    path = project / ".tld/toolkit.yaml"
    profile = yaml.safe_load(path.read_text())
    profile["roles"]["required"].append({"role": "reflektor", "at": ["dod"]})
    path.write_text(yaml.safe_dump(profile))
    git(project, "add", ".tld/toolkit.yaml")
    git(project, "commit", "-qm", "require reflektor at dod")
    pin[1] = git(project, "rev-parse", "HEAD")
    monkeypatch.setattr(test_native_entry, "v2_text", lambda *a, **k: plan)
    run = Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False)
    run.args.phase_eval = False
    return run


@pytest.fixture
def evaluation(execution, repo, monkeypatch, tmp_path, request):
    return make(single_text(), execution, repo, monkeypatch, tmp_path, request)


@pytest.fixture
def lacking(execution, repo, monkeypatch, tmp_path, request):
    """The phase does not create guide.md, so the `dod` command fails."""
    return make(single_text(guide=False), execution, repo, monkeypatch, tmp_path, request)


@pytest.fixture
def plan_of_two(execution, repo, monkeypatch, tmp_path, request):
    return make(two_text(), execution, repo, monkeypatch, tmp_path, request)


def untouched(run):
    """No remote write of any kind, and nothing a later publication could use."""
    assert run.github.actions == [] and run.github.branch == run.github.start and run.github.pull is None
    assert "publication" not in run.gates
    if run.ledger_file.exists():
        ledger = run.ledger()
        assert ledger["state"] != "verified" and ledger["publication"] == {}


def interrupt_on_settling(monkeypatch):
    def interrupt(cancel, seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(interrupt))


def interrupted_turn(run, label, monkeypatch):
    """A turn of `label` that failed and never settles, and the controller interrupted while it polls."""
    script(run, label, fail=True)
    (run.tmp / f"unsettled-{label}").write_text("1")
    interrupt_on_settling(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        run.run(phase_eval=True) if label == "example-1" else run.run(resume=True, phase_eval=True)
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(run.sleep))


# -- acceptance and refusal -------------------------------------------------------------------------------------


def test_the_profile_is_refused_without_the_flag_and_accepted_with_it(evaluation):
    with pytest.raises(Blocked, match=re.escape("native roles: unsupported at dod: reflektor")):
        evaluation.run()
    evaluation.no_ledger()
    assert evaluation.run(phase_eval=True) is None
    assert evaluation.ledger()["state"] == "phase_verified"


def test_a_manifest_with_two_phases_or_a_dependency_is_refused_before_any_ledger(plan_of_two, execution, monkeypatch):
    with pytest.raises(Blocked, match="exactly one phase with no depends_on"):
        plan_of_two.run(phase_eval=True)
    plan_of_two.no_ledger()
    assert plan_of_two.calls() == []


def test_the_flag_needs_the_native_runtime_and_never_goes_with_a_publication_resume(evaluation):
    with pytest.raises(Blocked, match="--phase-eval needs --runtime native"):
        evaluation.run(phase_eval=True, runtime="legacy", native_config=None)
    for flag in ("resume_publication", "resume_ci"):
        with pytest.raises(Blocked, match="never published"):
            evaluation.run(phase_eval=True, **{flag: True})
    evaluation.no_ledger()
    untouched(evaluation)


# -- success ------------------------------------------------------------------------------------------------------


def test_success_ends_phase_verified_with_dod_run_and_nothing_published(evaluation, monkeypatch):
    from test_plan_contract_controller import spy_verify
    calls = spy_verify(monkeypatch)
    assert evaluation.run(phase_eval=True) is None
    ledger = evaluation.ledger()
    assert ledger["state"] == "phase_verified" and ledger["phase_eval"] is True
    assert ledger["final"] == [] and ledger["publication"] == {}
    assert [row["state"] for row in ledger["phases"]["example"]["attempts"]] == ["integrated"]
    assert ledger["evaluation"]["commit"] == ledger["head"]
    assert any(gate == "dod" for gate, _ in calls)
    evidence = ledger["evaluation"]["verification"]
    assert evidence and all(row["exit"]["state"] == "completed" for row in evidence)
    tasks = [json.loads(line["argv"][-1].splitlines()[-1])["task"] for line in evaluation.calls()]
    assert not any(task.startswith("Review the complete") for task in tasks)  # no final review turn
    assert not any("implement_final" in task or " at dod" in task for task in tasks)
    untouched(evaluation)
    assert evaluation.factory_calls and evaluation.github.actions == []


def test_a_failing_dod_command_ends_blocked(lacking):
    with pytest.raises(Blocked, match="dod checks failed"):
        lacking.run(phase_eval=True)
    ledger = lacking.ledger()
    assert ledger["state"] == "blocked" and ledger["phase_eval"] is True
    untouched(lacking)


# -- publication -----------------------------------------------------------------------------------------------------


def test_publication_of_an_evaluation_refuses_with_and_without_the_flag(evaluation):
    evaluation.run(phase_eval=True)
    before = evaluation.ledger()
    for flag in ({"resume_publication": True}, {"resume_publication": True, "phase_eval": True},
                 {"resume_ci": True}, {"resume_ci": True, "phase_eval": True}):
        with pytest.raises(Blocked, match="never published"):
            evaluation.run(**flag)
    assert evaluation.ledger() == before
    untouched(evaluation)


def test_a_normal_run_does_not_become_an_evaluation_and_is_still_published(execution, repo, monkeypatch, tmp_path,
                                                                           request):
    normal = Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False)
    normal.args.phase_eval = False
    normal.declined()
    assert "phase_eval" not in normal.ledger()
    with pytest.raises(Blocked, match="--phase-eval needs --runtime native"):
        normal.run(phase_eval=True, runtime="legacy", native_config=None)


def test_an_evaluation_approval_is_refused_without_the_flag_and_on_the_legacy_runtime(evaluation):
    evaluation.run(phase_eval=True)
    before = evaluation.ledger()
    # refused by the roles preflight (this profile needs reflektor) or by the ledger guard: never run
    with pytest.raises(Blocked, match="unsupported at dod: reflektor|holds a phase evaluation"):
        evaluation.run()
    with pytest.raises(Blocked):
        evaluation.run(runtime="legacy", native_config=None)
    assert evaluation.ledger() == before
    untouched(evaluation)


# -- attempts and resumes ----------------------------------------------------------------------------------------


def test_a_resume_must_agree_with_the_flag_of_the_run(evaluation, monkeypatch):
    interrupted_turn(evaluation, "example-1", monkeypatch)
    assert evaluation.ledger()["interrupted"] is True
    calls = len(evaluation.calls())
    with pytest.raises(Blocked, match="--phase-eval setting"):
        evaluation.run(resume=True)  # without the flag
    assert len(evaluation.calls()) == calls and evaluation.ledger()["resumes"] == 0


def test_a_normal_run_resumed_with_the_flag_is_refused(execution, repo, monkeypatch, tmp_path, request):
    normal = Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False)
    normal.args.phase_eval = False
    script(normal, "example-1", fail=True)
    (normal.tmp / "unsettled-example-1").write_text("1")
    interrupt_on_settling(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        normal.run()
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(normal.sleep))
    calls = len(normal.calls())
    with pytest.raises(Blocked, match="--phase-eval setting"):
        normal.run(resume=True, phase_eval=True)
    assert len(normal.calls()) == calls and normal.ledger()["resumes"] == 0


def test_one_resume_is_allowed_and_a_second_is_refused(evaluation, monkeypatch):
    interrupted_turn(evaluation, "example-1", monkeypatch)
    evaluation.mode("ok")
    interrupted_turn(evaluation, "example-2", monkeypatch)  # the resume's attempt is interrupted too
    ledger = evaluation.ledger()
    assert ledger["resumes"] == 1 and ledger["interrupted"] is True
    calls = len(evaluation.calls())
    with pytest.raises(Blocked, match="allows 1 resume"):
        evaluation.run(resume=True, phase_eval=True)
    assert len(evaluation.calls()) == calls and evaluation.ledger()["resumes"] == 1
    untouched(evaluation)


def test_a_third_attempt_is_refused_also_for_a_resume(evaluation, monkeypatch):
    script(evaluation, "example-1", fail=True)  # attempt 1 fails and settles: the one automatic retry follows
    (evaluation.tmp / "unsettled-example-2").write_text("1")  # attempt 2 never settles: the controller is interrupted
    script(evaluation, "example-2", fail=True)
    interrupt_on_settling(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        evaluation.run(phase_eval=True)
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(evaluation.sleep))
    attempts = evaluation.ledger()["phases"]["example"]["attempts"]
    assert len(attempts) == 2
    calls = len(evaluation.calls())
    with pytest.raises(Blocked, match="allows 2 attempts"):
        evaluation.run(resume=True, phase_eval=True)
    assert len(evaluation.calls()) == calls
    untouched(evaluation)


def test_a_failed_second_attempt_after_a_resume_keeps_its_own_reason(evaluation, monkeypatch):
    interrupted_turn(evaluation, "example-1", monkeypatch)
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(evaluation.sleep))
    script(evaluation, "example-2", fail=True)  # the resume's attempt fails and settles: the attempts are used up
    with pytest.raises(Blocked) as stopped:
        evaluation.run(resume=True, phase_eval=True)
    assert "allows 2 attempts" not in str(stopped.value)
    ledger = evaluation.ledger()
    assert ledger["state"] == "blocked" and "allows 2 attempts" not in ledger["reason"]
    assert ledger["reason"] == ledger["phases"]["example"]["attempts"][-1]["failure"]
    untouched(evaluation)


def test_the_controller_itself_stops_a_third_attempt(evaluation):
    """`_start` is the one place an attempt begins: it refuses past two, whatever led there."""
    from tld.implementation.controller import Implementation
    seen = {}

    class Stop(Exception):
        pass

    original = Implementation._start

    def start(self, phase, task, base, **options):
        seen.setdefault("phase", phase)
        self.ledger.data["phases"][phase.id]["attempts"] += [{"state": "failed"}, {"state": "failed"}]
        return original(self, phase, task, base, **options)

    Implementation._start, backup = start, original
    try:
        with pytest.raises(Blocked, match="allows 2 attempts for its phase"):
            evaluation.run(phase_eval=True)
    finally:
        Implementation._start = backup
    assert evaluation.calls() == []


# -- the closing message -------------------------------------------------------------------------------------------


def test_main_reports_that_the_evaluation_ended_and_does_not_suggest_publishing(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(implement, "run", lambda args, **kw: seen.append(args) or None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    base = ["--project", "p", "--state-dir", "s", "--approval", "a" * 32, "--branch", BRANCH, "--runtime", "native"]
    assert implement.main([*base, "--phase-eval"]) == 0
    out = capsys.readouterr()
    assert "Phase evaluation ended" in out.out and "--resume-publication" not in out.out
    assert "Nothing was published" in out.out and seen[0].phase_eval is True
    assert implement.main([*base, "--resume", "--phase-eval"]) == 0
    assert "--resume-publication" not in capsys.readouterr().out
    assert implement.main(base) == 0  # a normal run keeps its message
    assert capsys.readouterr().out == "Run verified. Publish with --resume-publication.\n"
    assert seen[-1].phase_eval is False


def test_publish_itself_refuses_the_ledger_of_an_evaluation():
    from types import SimpleNamespace

    from tld.implementation import publication
    ledger = SimpleNamespace(data={"state": "verified", "phase_eval": True})
    with pytest.raises(Blocked, match="a phase evaluation is never published"):
        publication.publish(ledger, None, ["reviewer"])
