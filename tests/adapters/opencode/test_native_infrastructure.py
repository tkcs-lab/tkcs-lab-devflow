"""Scenarios of `Infrastructure failures are not failures of the work` (spec change runner-infrastructure-stops).

A runner script written by the test counts its calls, fails where a shell condition holds and otherwise runs the
pass-through runner; `implement.run` drives the real `NativeController`, real Git and the fake `opencode`.
"""
import contextlib
import dataclasses
import json
import shlex

import pytest

from conftest import ROOT  # noqa: F401  (puts the adapters on the path)

from test_native_entry import FIXTURES, keep_sigint_disposition  # noqa: F401
from test_native_phase_eval import evaluation  # noqa: F401
from test_native_reliability import TOKEN, TWO, Joined, script
from test_implement import execution  # noqa: F401
from test_plan import git, repo  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

from tld.implementation import git as local_git
from tld.implementation.controller import Implementation
from tld.ops import native_report
from tld.workers import verify_seed
from tld.workers.native import NativeController
from tld.workers.repository import Blocked, InfrastructureStop

pytestmark = pytest.mark.slow

FINDING = {"phase": "example", "path": "hello.txt", "detail": "line 1: wrong, fix it", "blocking": True}


@pytest.fixture
def joined(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, seeded=False)


@pytest.fixture
def seeded(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request)


@pytest.fixture
def verified(execution, repo, monkeypatch, tmp_path, request):
    return Joined(execution, repo, monkeypatch, tmp_path, request, verify=TWO, seeded=False)


def runner(run, condition, action="exit 197"):
    """Put a counting runner in the run's configuration: `$n` is the number of the call, `$2` its project."""
    count = run.tmp / "runner-calls"
    path = run.tmp / "failing-runner"
    path.write_text("#!/bin/sh\n"
                    f"n=$(cat {count} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {count}\n"
                    f"if {condition}; then\n{action}\nfi\n"
                    f'exec {FIXTURES / "runner"} "$@"\n')
    path.chmod(0o700)
    run.data["runner"] = str(path)
    seed = {} if run.seed is None else {"verify_seed": str(run.seed),
                                        "verify_seed_sha256": verify_seed.digest(run.seed)}
    run.write_config(verify_path=run.path, **seed)
    return lambda: int(count.read_text())


def short_time_limit(run):
    """The configuration file refuses so small a limit, so the controller gets it directly."""
    run.factory = lambda repository, config, **kwargs: NativeController(
        repository, dataclasses.replace(config, verify_seconds=2), **kwargs)


def stopped(run, cause="runner", **options):
    """The run stops for the infrastructure: recorded so, and a resume is refused and changes nothing."""
    with pytest.raises(InfrastructureStop) as error:
        run.run(**options)
    assert error.value.cause == cause
    ledger = run.ledger()
    assert (ledger["state"], ledger["interrupted"], ledger["infrastructure"]) == ("blocked", False, cause)
    refused(run, "this run stopped for a human decision", **options)
    return str(error.value), ledger


def refused(run, message, **options):
    before, turns = run.ledger_file.read_bytes(), len(run.calls())
    with pytest.raises(Blocked, match=message):
        run.run(resume=True, **options)
    assert len(run.calls()) == turns and run.ledger_file.read_bytes() == before


def attempts(ledger, phase="example"):
    return ledger["phases"][phase]["attempts"]


def evidence(run):
    return run.ledger_file.read_text() + (run.dir / "native-journal.jsonl").read_text()


def report_classes(run):
    return {row["label"]: row["class"] for row in native_report.build(run.dir)["attempts"]}


@pytest.mark.parametrize("cause", ["runner", "timeout"])
def test_a_runner_failure_in_the_baseline_stores_no_baseline_and_starts_no_turn(joined, cause):
    if cause == "timeout":
        short_time_limit(joined)
    # status 197 with the runner's own reason line: also what it says when an earlier cleanup is not confirmed
    action = "exec sleep 60" if cause == "timeout" else "echo 'tld-verify-runner: cleanup unresolved' >&2; exit 197"
    calls = runner(joined, "true", action)
    message, ledger = stopped(joined, cause)
    assert "baseline" not in ledger["phases"]["example"] and attempts(ledger) == []
    assert calls() == 1 and joined.calls() == []
    assert ("cleanup unresolved" in message) == (cause == "runner")


@pytest.mark.parametrize(("action", "cause"), [
    (f"echo {shlex.quote(TOKEN)} >&2; exit 197", "runner"),
    ("kill -9 $$", "runner"),
    ("exec sleep 60", "timeout"),
], ids=["reserved", "killed", "timeout"])
def test_a_runner_failure_in_a_check_is_no_failed_attempt_and_no_retry(joined, action, cause):
    if cause == "timeout":
        short_time_limit(joined)
    runner(joined, "[ $n -eq 2 ]", action)  # call 1 is the baseline
    message, ledger = stopped(joined, cause)
    attempt, = attempts(ledger)
    assert (attempt["state"], attempt["infrastructure"]) == ("infrastructure", cause)
    assert ledger["phases"]["example"]["state"] == "infrastructure"
    assert attempt["verification"] == [] and len(joined.calls()) == 1
    assert report_classes(joined) == {"example-1": "infrastructure"}
    assert TOKEN not in message + evidence(joined)
    if "197" in action:
        assert "status 197" in ledger["reason"]


@pytest.mark.parametrize("code", [1, 126, 127])
def test_an_ordinary_status_is_still_a_failed_check_with_one_retry(joined, code):
    runner(joined, "[ $n -eq 2 ]", f"exit {code}")
    ledger = joined.declined()
    assert [attempt["state"] for attempt in attempts(ledger)] == ["failed", "integrated"]
    assert "infrastructure" not in ledger


def test_a_runner_failure_in_the_worktree_preparation_starts_no_turn(seeded):
    runner(seeded, f'case "$2" in {seeded.wt}/*) true ;; *) false ;; esac',
           f"echo {shlex.quote(TOKEN)} >&2; echo 'plain words' >&2; exit 197")
    message, ledger = stopped(seeded)
    assert message.endswith("prepare-env failed: verification runner: it failed with status 197")
    attempt, = attempts(ledger)
    assert (attempt["state"], attempt["infrastructure"]) == ("infrastructure", "runner")
    assert seeded.calls() == []
    for secret in (TOKEN, "plain words"):
        assert secret not in message + evidence(seeded)


def test_a_runner_failure_in_a_final_check_stores_no_result(joined, monkeypatch):
    marker = joined.tmp / "final"
    original = Implementation._finalize

    def finalize(self, *args, **kwargs):
        marker.write_text("1")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Implementation, "_finalize", finalize)
    runner(joined, f"[ -f {marker} ]")
    _, ledger = stopped(joined)
    assert ledger["final"][-1]["verification"] == []
    assert {row["state"] for row in ledger["phases"].values()} == {"integrated"}
    assert {a["state"] for row in ledger["phases"].values() for a in row["attempts"]} == {"integrated"}


def test_a_runner_failure_in_a_phase_evaluation_uses_no_second_attempt(evaluation):
    runner(evaluation, "[ $n -eq 2 ]")
    _, ledger = stopped(evaluation, phase_eval=True)
    attempt, = attempts(ledger)
    assert attempt["state"] == "infrastructure" and len(evaluation.calls()) == 1


def parallel(run):
    run.data["max_parallel"] = 2
    run.args.parallelism = 2


@pytest.mark.parametrize("where", ["preparation", "check"])
def test_an_infrastructure_stop_of_one_parallel_phase_starts_nothing_for_the_other(request, where):
    run = request.getfixturevalue("seeded" if where == "preparation" else "joined")
    parallel(run)
    if where == "preparation":
        script(run, "example-1", edit="bad\n")  # would fail its check and be retried
        runner(run, f'case "$2" in {run.wt}/*/parallel-1) true ;; *) false ;; esac')
    else:
        runner(run, "[ $n -eq 3 ]")  # calls 1 and 2 are the two baselines
    _, ledger = stopped(run)
    assert len(attempts(ledger)) == len(attempts(ledger, "parallel")) == 1
    if where == "preparation":
        assert [call["label"] for call in run.calls()] == ["example-1"]
        assert [a["state"] for a in attempts(ledger, "parallel")] == ["infrastructure"]
        assert [a["state"] for a in attempts(ledger)] == ["running"]
    else:
        assert sorted(call["label"] for call in run.calls()) == ["example-1", "parallel-1"]
        assert report_classes(run) == {"example-1": "infrastructure", "parallel-1": "interrupted"}


def test_a_runner_failure_in_the_final_repair_is_an_infrastructure_stop(joined):
    text = joined.exe.read_text()
    approve = 'json.dumps({"verdict": "approve", "findings": []})'
    assert text.count(approve) == 1
    joined.exe.write_text(text.replace(approve, repr(json.dumps({"verdict": "changes", "findings": [FINDING]}))))
    script(joined, "example-2", edit="after\nagain\n")
    runner(joined, f"grep -q '\"label\": \"example-2\"' {joined.tmp / 'calls.jsonl'} 2>/dev/null")
    _, ledger = stopped(joined)
    first, repair = attempts(ledger)
    assert first["state"] == "integrated"
    assert (repair["state"], repair["infrastructure"], repair["repair"]) == ("infrastructure", "runner", True)
    assert joined.calls()[-1]["label"] == "example-2"


def test_a_runner_failure_in_the_dod_of_a_phase_evaluation_stores_no_result(evaluation, monkeypatch):
    marker = evaluation.tmp / "dod"
    original = Implementation._conclude

    def conclude(self, *args, **kwargs):
        marker.write_text("1")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Implementation, "_conclude", conclude)
    runner(evaluation, f"[ -f {marker} ]")
    message, ledger = stopped(evaluation, phase_eval=True)
    assert "(dod: " in message and ledger["evaluation"]["verification"] == []
    assert [a["state"] for a in attempts(ledger)] == ["integrated"]


def test_a_runner_failure_stores_no_row_of_the_interrupted_gate(verified):
    # two baselines, the fast check of the proposal and of the merge, then the first and the second phase row
    runner(verified, "[ $n -eq 6 ]")
    message, ledger = stopped(verified)
    assert "(phase-verify: grep -q after hello.txt)" in message
    gates = [row["gate"] for row in attempts(ledger)[0]["verification"]]
    assert gates and set(gates) == {"fast"}


def test_a_resume_is_refused_when_the_controller_died_right_after_recording_the_stop(joined):
    runner(joined, "[ $n -eq 2 ]")
    with pytest.raises(InfrastructureStop):
        joined.run()
    ledger = joined.ledger()
    for key in ("reason", "infrastructure", "interrupted"):
        del ledger[key]
    ledger["state"] = "implementing"
    joined.ledger_file.write_text(json.dumps(ledger))
    refused(joined, "recorded a stop for a human")


def test_an_interrupt_on_the_way_out_keeps_the_stop_and_refuses_a_resume(joined, monkeypatch):
    original = local_git.integration_tree

    @contextlib.contextmanager
    def interrupted(*args, **kwargs):
        with original(*args, **kwargs) as tree:
            try:
                yield tree
            except InfrastructureStop:
                raise KeyboardInterrupt  # Ctrl-C while the integration tree is removed

    monkeypatch.setattr(local_git, "integration_tree", interrupted)
    runner(joined, "true")
    with pytest.raises(KeyboardInterrupt):
        joined.run()
    ledger = joined.ledger()
    assert (ledger["interrupted"], ledger["infrastructure"]) == (False, "runner")
    refused(joined, "this run stopped for a human decision")


@pytest.mark.parametrize("name", ["stop", "infrastructure"])
def test_a_phase_named_like_a_recorded_stop_does_not_look_stopped(joined, name):
    stub = object.__new__(Implementation)
    stub._journal_path = lambda: joined.tmp / "no-journal"
    assert not stub._stopped({"phases": {name: {"state": "pending", "attempts": []}}})

