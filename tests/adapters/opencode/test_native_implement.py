"""Native ledger evidence, the attempt budget and resume, through a fake workers object over real Git.

The fake implements the calls `Implementation` makes on a workers object (`start`, `execute`, `verify`,
`verify_commands`, `required_roles`, `offline_command`, `repo`). It provisions real linked worktrees, builds real
proposal commits and writes real journal lines, so the controller meets the same Git and journal it meets live.
"""
import hashlib
import json
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_plan import BRANCH, repo  # noqa: F401  (also puts adapters/opencode on sys.path)
from test_implement import execution  # noqa: F401
from test_native_entry import native_base
from test_plan_contract_controller import plan_file_args, v2_text
from test_worker import runner_fixture  # noqa: F401

from install import TOOLKIT
from plan import context, load_approved

from tld.implementation import git as local_git
from tld.implementation.controller import HumanRequired, Implementation
from tld.implementation.ledger import Ledger
from tld.workers import native_config
from tld.workers.local import MAX_PROMPT_BYTES, Controller, Job, Kind, Lifecycle, Result, Role, RoleGate, Verification
from tld.workers.process import Exit, State
from tld.workers.repository import Blocked, Change, File, NeedsHuman, Repository, materialize

pytestmark = pytest.mark.slow

REF = f"refs/heads/{BRANCH}"
FINDING = {"phase": "example", "path": "hello.txt", "detail": "line 1: fix the example", "blocking": True}
LEGACY_ABSENT = {"runtime", "native", "orphan_sessions", "resumes", "worktrees", "session", "worktree", "outcome",
                 "unexpected", "label", "title", "interrupted", "identity", "settled"}
FOREIGN = "native session: the turn used a model outside local_models (cloud/big; {session})"
DOUBT = "native session: the turn may still be running ({session})"
REFUSED_STOP = "this run stopped for a human decision: it is not resumed"


def tree_digest(path):
    """A digest of every name and byte under a directory (None when it does not exist)."""
    path = Path(path)
    if not path.exists():
        return None
    digest = hashlib.sha256()
    for item in sorted(path.rglob("*")):
        digest.update(str(item.relative_to(path)).encode())
        if item.is_file() and not item.is_symlink():
            digest.update(item.read_bytes())
    return digest.hexdigest()


class Handle:
    def __init__(self, workers, job, ordinal, action, label):
        self.workers, self.job, self.ordinal, self.action, self.label = workers, job, ordinal, action, label
        self.worker = f"worker-{label}"
        self.done = None

    @property
    def events(self):
        return (Lifecycle(self.worker, State.RUNNING),)

    def result(self):
        if self.done is None:
            self.done = self.workers.turn(self)
        return self.done


class FakeWorkers:
    """Scripted per phase: `script[phase][n - 1]` is the action of the n-th start of that phase."""

    def __init__(self, repo, run, journal, root, native):
        self.repo, self.run, self.journal, self.root, self.native = repo, run, journal, Path(root), native
        self.script, self.reviews, self.interrupts = {}, [], set()
        self.calls, self.ordinals, self.starts = Counter(), Counter(), []
        self.on_start, self.unexpected, self.review_calls = None, (), 0
        self.review_foreign, self.role_foreign = False, False
        self.usage = {}  # label -> what that turn used: the supervision snapshot the fake leaves at turn start

    # -- journal ------------------------------------------------------------------------------

    def log(self, event, task, attempt, base, **fields):
        if not self.native:
            return
        record = {"v": 1, "ts": time.time_ns(), "event": event, "run": self.run, "task": task, "attempt": attempt,
                  "role": "implement", "session": None, "phase": "implement", "outcome": None, "revision": base}
        native_config.append(self.journal, {**record, **fields})

    # -- implementation turns ---------------------------------------------------------------------

    def start(self, job):
        self.starts.append(job)
        phase = json.loads(job.task)["phase"]
        self.ordinals[phase] += 1
        ordinal = self.ordinals[phase]
        actions = self.script.get(phase, [])
        action = actions[ordinal - 1] if ordinal <= len(actions) else "ok"
        label = job.label or f"{phase}-{ordinal}"
        if self.on_start:
            self.on_start(job, ordinal)
        if action == "prep":
            raise KeyboardInterrupt
        path = self.root / self.run / label
        if action == "partial":
            path.mkdir(parents=True)
            raise KeyboardInterrupt
        self.repo.git("worktree", "add", "--detach", str(path), job.base)
        if job.label:
            self.log("worktree", label, ordinal, job.base, worktree=str(path), outcome="provisioned")
        if action == "idle":
            raise KeyboardInterrupt
        return Handle(self, job, ordinal, action, label)

    def turn(self, handle):
        job, action, label, n = handle.job, handle.action, handle.label, handle.ordinal
        unsettled = action.endswith("!")  # the export never showed the turn finished
        action = action.rstrip("!")
        path = self.root / self.run / label
        session = f"ses-{label}"
        self.log("turn.start", label, n, job.base)
        if label in self.usage:
            directory = self.journal.parent / "supervision"
            directory.mkdir(exist_ok=True)
            own = self.usage[label]
            if not isinstance(own, str):  # a string is the raw, possibly broken, content of the file
                own = json.dumps({"v": 1, "label": label, "stage": "end",
                                  "own": {"requests": 0, "seconds": 0, "output_tokens": 0, **own}})
            (directory / f"{label}.json").write_text(own)
        if action == "kill":
            raise KeyboardInterrupt
        if action == "kill-moved":
            subprocess.run(["git", "-C", str(path), "-c", "user.name=w", "-c", "user.email=w@example.invalid",
                            "commit", "--allow-empty", "-qm", "moved"], check=True, capture_output=True)
            raise KeyboardInterrupt
        if action == "kill-session":
            self.log("session", label, n, job.base, session=session)
            raise KeyboardInterrupt
        if action == "ctrlc":
            self.log("session", label, n, job.base, session=session)
            self.log("turn.end", label, n, job.base, session=session, outcome="cancelled")
            raise KeyboardInterrupt
        failures = {"output_limit": (State.FAILED, "output_limit", session),
                    "fail": (State.FAILED, "failed", session), "cancelled": (State.CANCELLED, "cancelled", session),
                    "timeout": (State.TIMED_OUT, "timed_out", None), "stalled": (State.TIMED_OUT, "stalled", session),
                    "foreign": (State.FAILED, "rejected_capability", session),
                    "incomplete": (State.FAILED, "incomplete", session)}
        if session and action != "timeout":
            self.log("session", label, n, job.base, session=session)
        if action in failures:
            state, outcome, found = failures[action]
            self.log("turn.end", label, n, job.base, session=found, outcome=outcome)
            stop = FOREIGN.format(session=found) if action == "foreign" else ""
            if unsettled:
                stop = DOUBT.format(session=found or "unknown")
            return Result(job, (Lifecycle(handle.worker, state),), Exit(state, reason=f"the worker {outcome}"),
                          session=found, workspace=str(path), outcome=outcome, stop=stop, identity="unverified",
                          settled=not unsettled)
        name = sorted(job.paths)[0]
        content = {"bad": b"bad\n", "other": b"other\n"}.get(action, f"after {n}\n".encode())
        (path / name).write_bytes(content)
        before = self.repo.files(self.repo.catalog(job.base), {name}).get(name)
        commit = self.repo.stage(job.base, (Change(name, before, File(0o644, content)),), "TLD local worker proposal")
        report = "The change is ready." + (" protected-change: x" if action == "protected" else "")
        self.log("turn.end", label, n, job.base, session=session, outcome="completed")
        return Result(job, (Lifecycle(handle.worker, State.COMPLETED),), Exit(State.COMPLETED), report,
                      commit=commit, session=session, workspace=str(path), unexpected=tuple(self.unexpected),
                      outcome="completed", identity="verified")

    # -- verification, roles and the final review -------------------------------------------------

    def _check(self, gate, commit, commands):
        self.calls[gate] += 1
        if (gate, self.calls[gate]) in self.interrupts:
            raise KeyboardInterrupt
        files = self.repo.files(self.repo.catalog(commit), None)
        rows = []
        for row in commands:
            command, cwd = (row, ".") if isinstance(row, str) else (row["run"], row.get("cwd") or ".")
            with tempfile.TemporaryDirectory(prefix="tld-fake-verify-") as scratch:
                tree = Path(scratch) / "project"
                materialize(tree, files)
                done = subprocess.run(["/bin/sh", "-ec", command], cwd=tree / cwd, capture_output=True)
            state = State.COMPLETED if done.returncode == 0 else State.FAILED
            rows.append(Verification(commit, gate, command, cwd, Exit(state, done.returncode, done.stdout, done.stderr)))
        return tuple(rows)

    def verify(self, commit, gate, *, cancel=None):
        return self._check(gate, commit, self.repo.profile["verify"].get(gate, []))

    def verify_commands(self, commit, gate, rows, *, cancel=None):
        return self._check(gate, commit, rows)

    def required_roles(self, cards, point, commit, *, against=None, scopes=None, context="", read_paths=frozenset()):
        if self.role_foreign:
            job = Job(Kind.ROLE, commit, "Role", "standard", role=Role("code-reviewer", point, "review"))
            bad = Result(job, (Lifecycle("role", State.FAILED),), Exit(State.FAILED, reason="rejected_capability"),
                         session="ses-role-1", outcome="rejected_capability", stop=FOREIGN.format(session="ses-role-1"),
                         identity="unverified")
            return RoleGate(False, None, (bad,), ("required role code-reviewer: rejected_capability",))
        return RoleGate(True, commit, (), ())

    def offline_command(self, tree, argv):
        raise AssertionError("no offline command is used by these plans")

    def execute(self, job):
        assert job.kind == Kind.REVIEW
        self.review_calls += 1
        n = self.review_calls
        action = self.reviews[n - 1] if n <= len(self.reviews) else []
        session = f"ses-review-{n}"
        common = dict(role="review", phase="review")
        self.log("turn.start", "review", 1, job.base, **common)
        if action == "kill-nosession":
            raise KeyboardInterrupt
        self.log("session", "review", 1, job.base, session=session, **common)
        if action == "kill":
            raise KeyboardInterrupt
        self.log("turn.end", "review", 1, job.base, session=session, outcome="completed", **common)
        if self.review_foreign:
            return Result(job, (Lifecycle("review", State.FAILED),), Exit(State.FAILED, reason="rejected_capability"),
                          session=session, outcome="rejected_capability", stop=FOREIGN.format(session=session),
                          identity="unverified")
        report = json.dumps({"verdict": "changes" if action else "approve", "findings": action})
        return Result(job, (Lifecycle("review", State.COMPLETED),), Exit(State.COMPLETED), report, session=session,
                      outcome="completed", identity="verified")


class Env:
    """One approved plan-file run: the state, the fake workers and a way to run or resume the controller."""

    def __init__(self, execution, repo, monkeypatch, tmp_path, *, native=True):
        self.args, self.ledger_file, _ = plan_file_args(execution, repo, monkeypatch,
                                                         v2_text(base=native_base()) if native else v2_text())
        self.project, self.root, self.ident = self.args.project, self.args.state_dir, self.args.approval
        self.dir = self.ledger_file.parent
        self.wt = tmp_path / "worktrees"
        self.native = ({"server": "http://127.0.0.1:4096", "opencode_version": "2.6.4", "tld_version": "2.1.0",
                        "assets_version": "2.1.0", "worktree_root": str(self.wt)} if native else None)
        self.record_changes, self.gates, self.on_gate, self.impl = {}, [], None, None
        self.evidence, self.deny = [], set()
        record = load_approved(self.project, self.root, self.ident, BRANCH)
        binding = record["binding"]
        _, profile = context(self.project, BRANCH, binding["spec"], binding["sysml"])
        self.repo = Repository(self.project, profile)
        self.workers = FakeWorkers(self.repo, self.ident, self.dir / "native-journal.jsonl", self.wt, native)

    def confirm(self, gate, evidence):
        self.gates.append(gate)
        self.evidence.append((gate, evidence))
        if self.on_gate:
            self.on_gate(gate)
        return gate not in self.deny

    def run(self, *, resume=False, native="same", parallelism=1):
        record = {**load_approved(self.project, self.root, self.ident, BRANCH), **self.record_changes}
        native = self.native if native == "same" else native
        with Ledger.open(self.root, self.ident) as ledger:
            self.impl = Implementation(self.workers, ledger, record, None, TOOLKIT, self.confirm, native=native)
            self.impl.execute(parallelism, resume=resume)

    def interrupted(self):
        """Run until the scripted KeyboardInterrupt."""
        with pytest.raises(KeyboardInterrupt):
            self.run()

    def kill(self):
        """What a controller killed without an exception leaves: `implementing` and no `interrupted` key."""
        data = self.ledger()
        data["state"] = "implementing"
        data.pop("interrupted", None)
        data.pop("reason", None)
        self.ledger_file.write_text(json.dumps(data, indent=2))

    def ledger(self):
        return json.loads(self.ledger_file.read_bytes())

    def journal(self):
        return native_config.read(self.dir / "native-journal.jsonl")

    def snapshot(self):
        return self.ledger_file.read_bytes(), len(self.workers.starts), len(self.journal())

    def attempts(self, phase):
        return self.ledger()["phases"][phase]["attempts"]

    def worktree(self, label):
        return self.wt / self.ident / label


@pytest.fixture
def env(execution, repo, monkeypatch, tmp_path):
    return Env(execution, repo, monkeypatch, tmp_path)


def crash_advance(monkeypatch, *, nth=1, after=False):
    """Raise KeyboardInterrupt in the nth ref advance, before it or right after it."""
    real, calls = local_git.advance, []

    def advance(repo, ref, old, new):
        calls.append(new)
        if len(calls) == nth:
            if after:
                real(repo, ref, old, new)
            raise KeyboardInterrupt
        return real(repo, ref, old, new)

    monkeypatch.setattr(local_git, "advance", advance)


def crash_repair_once(monkeypatch):
    real, seen = Implementation._repair, []

    def repair(self, *args, **kwargs):
        if not seen:
            seen.append(1)
            raise KeyboardInterrupt
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Implementation, "_repair", repair)


def move_ref(env):
    head = env.ledger()["head"]
    tree = env.repo.git("rev-parse", f"{head}^{{tree}}").decode().strip()
    other = env.repo.git("commit-tree", tree, "-p", head, "-m", "moved").decode().strip()
    env.repo.git("update-ref", REF, other, head)


# -- evidence of a native run ---------------------------------------------------------------------


def test_ledger_records_native_attempt(env):
    env.workers.unexpected = ({"path": "notes.log", "size": 3},)
    env.run()
    ledger = env.ledger()
    assert ledger["state"] == "verified" and ledger["runtime"] == "native" and ledger["native"] == env.native
    assert ledger["interrupted"] is False and ledger["resumes"] == 0 and ledger["orphan_sessions"] == []
    attempt = ledger["phases"]["example"]["attempts"][0]
    path = str(env.wt / env.ident / "example-1")
    assert (attempt["label"], attempt["title"], attempt["worktree"]) == ("example-1", f"tld-{env.ident}-example-1", path)
    assert (attempt["session"], attempt["outcome"], attempt["unexpected"]) == (
        "ses-example-1", "completed", [{"path": "notes.log", "size": 3}])
    assert attempt["implementation"]["session"] == "ses-example-1" and attempt["implementation"]["worktree"] == path
    assert attempt["implementation"]["outcome"] == "completed" and "repair" not in attempt
    assert [(row["phase"], row["attempt"], row["label"], row["state"]) for row in ledger["worktrees"]] == [
        ("example", 1, "example-1", "used"), ("parallel", 1, "parallel-1", "used"), ("retire", 1, "retire-1", "used")]
    assert all(Path(row["path"]).is_dir() and row["inventory"] is None for row in ledger["worktrees"])
    assert ledger["final"][0]["review"]["session"] == "ses-review-1"


def test_worktree_planned_before_start(env):
    seen = []

    def on_start(job, ordinal):
        disk = json.loads(env.ledger_file.read_bytes())  # the file, not `ledger.data`
        phase = json.loads(job.task)["phase"]
        entry = next(row for row in disk["worktrees"] if row["label"] == job.label)
        attempt = disk["phases"][phase]["attempts"][-1]
        seen.append((entry, attempt))

    env.workers.on_start = on_start
    env.run()
    assert [job.label for job in env.workers.starts] == ["example-1", "parallel-1", "retire-1"]
    for entry, attempt in seen:
        path = str(env.wt / env.ident / attempt["label"])
        assert entry["state"] == "planned" and entry["inventory"] is None and entry["path"] == path
        assert entry["base"] == attempt["base"] and entry["attempt"] == attempt["number"] == 1
        assert attempt["title"] == f"tld-{env.ident}-{attempt['label']}" and attempt["worktree"] == path
        assert attempt["state"] == "running" and "session" not in attempt and "outcome" not in attempt


def test_legacy_ledger_has_no_native_keys(execution, repo, monkeypatch, tmp_path):
    env = Env(execution, repo, monkeypatch, tmp_path, native=False)
    env.run()
    ledger = env.ledger()
    assert ledger["state"] == "verified" and not LEGACY_ABSENT & set(ledger)
    for row in ledger["phases"].values():
        for attempt in row["attempts"]:
            assert not LEGACY_ABSENT & set(attempt) and not LEGACY_ABSENT & set(attempt["implementation"])
    assert not LEGACY_ABSENT & set(ledger["final"][0]["review"])
    assert any("title" in row["evidence"] or row["gate"] for row in ledger["human"])  # legitimate, nested only
    assert not (env.dir / "native-journal.jsonl").exists()


def test_failed_attempt_keeps_evidence(env):
    env.workers.script["example"] = ["fail", "fail"]
    with pytest.raises(Blocked, match="the worker failed"):
        env.run()
    ledger = env.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False
    for number, attempt in enumerate(ledger["phases"]["example"]["attempts"], 1):
        label = f"example-{number}"
        assert (attempt["label"], attempt["session"], attempt["outcome"], attempt["state"]) == (
            label, f"ses-{label}", "failed", "failed")
        assert attempt["worktree"] == str(env.worktree(label)) and env.worktree(label).is_dir()
    assert {row["state"] for row in ledger["worktrees"]} == {"used"}


@pytest.mark.parametrize("outcome, action, session", [("cancelled", "cancelled", "ses-example-1"),
                                                       ("timed_out", "timeout", None),
                                                       ("output_limit", "output_limit", "ses-example-1"),
                                                       ("stalled", "stalled", "ses-example-1")])
def test_cancelled_attempt_session_listed_as_orphan(env, outcome, action, session):
    env.workers.script["example"] = [action]
    env.run()
    ledger = env.ledger()
    assert ledger["state"] == "verified"
    assert ledger["orphan_sessions"] == [{"phase": "example", "attempt": 1, "label": "example-1", "session": session,
                                          "title": f"tld-{env.ident}-example-1", "reason": outcome,
                                          "outcome": outcome, "worktree": str(env.worktree("example-1"))}]
    assert ledger["phases"]["example"]["attempts"][0]["outcome"] == outcome


def test_native_refuses_phase_id_not_label_safe(env, monkeypatch):
    real = Implementation._scopes

    def scopes(self, requested):
        phases = real(self, requested)
        return [phases[0].__class__(**{**phases[0].__dict__, "id": "Bad_Id"}), *phases[1:]]

    monkeypatch.setattr(Implementation, "_scopes", scopes)
    with pytest.raises(Blocked, match="native phase id is not label-safe: Bad_Id"):
        env.run()
    assert not env.ledger_file.exists() and not env.wt.exists() and env.workers.starts == []


def test_native_stale_base_conflict(env):
    def on_start(job, ordinal):
        if job.label != "example-1":
            return
        # Another phase of the wave integrated over hello.txt while this attempt ran.
        head = env.impl.ledger.data["head"]
        before = env.repo.files(env.repo.catalog(head), {"hello.txt"})["hello.txt"]
        moved = env.repo.stage(head, (Change("hello.txt", before, File(0o644, b"moved\n")),), "moved")
        local_git.advance(env.repo, REF, head, moved)
        env.impl.ledger.save(head=moved)
        env.moved = moved

    env.workers.on_start = on_start
    env.run()
    first, second = env.attempts("example")[:2]
    assert first["state"] == "failed" and first["failure"] == "integrated changes overlap the proposal's base"
    assert second["base"] == env.moved and second["label"] == "example-2" and second["state"] == "integrated"
    assert env.ledger()["state"] == "verified"


def test_native_verification_failure_blocks(env):
    env.workers.script["example"] = ["other", "other"]
    with pytest.raises(Blocked, match="phase-verify checks failed"):
        env.run()
    ledger = env.ledger()
    attempts = ledger["phases"]["example"]["attempts"]
    assert [row["state"] for row in attempts] == ["failed", "failed"]
    assert all("integration" not in row for row in attempts)
    assert ledger["head"] == ledger["anchor"] and ledger["state"] == "blocked" and ledger["interrupted"] is False
    assert env.repo.git("rev-parse", REF).decode().strip() == ledger["anchor"]


# -- resume -----------------------------------------------------------------------------------------


def arrange(setup, *, after=None, kill=False):
    return {"setup": setup, "after": after, "kill": kill}


def s_prep(env, mp):
    env.workers.script["example"] = ["prep"]


def s_execution(env, mp):
    env.workers.script["example"] = ["kill"]


def s_after_turn(env, mp):
    env.workers.interrupts = {("fast", 1)}


def s_integration_head(env, mp):
    crash_advance(mp)


def s_integration_adopt(env, mp):
    crash_advance(mp, after=True)


def s_final_verify(env, mp):
    env.workers.interrupts = {("dod", 1)}


def s_final_review(env, mp):
    env.workers.reviews = ["kill"]


def s_findings(env, mp):
    env.workers.reviews = [[FINDING]]
    crash_repair_once(mp)


def s_repair(env, mp):
    env.workers.reviews = [[FINDING]]
    env.workers.script["example"] = ["ok", "prep"]


def s_after_repair(env, mp):
    env.workers.reviews = [[FINDING]]
    env.workers.interrupts = {("dod", 2)}


def s_gate_adopt(env, mp):
    crash_advance(mp, nth=3, after=True)


def wrong_parents(env, *, gate=False, double=False):
    """Put a ref-equals-integration commit of the right tree but the wrong parents on the ref and in the ledger."""
    data = env.ledger()
    attempt = next(a for row in data["phases"].values() for a in row["attempts"] if a["state"] == "integrating")
    old = attempt["integration"]
    tree = env.repo.git("rev-parse", f"{old}^{{tree}}").decode().strip()
    head = data["head"]
    parents = ["-p", head]
    if gate:  # outer commit with one parent that is not `[head, result]`
        if double:
            inner = env.repo.git("rev-list", "--parents", "-n", "1", old).decode().split()[1]
            parents = ["-p", inner, "-p", head]
    fake = env.repo.git("commit-tree", tree, *parents, "-m", "wrong parents").decode().strip()
    env.repo.git("update-ref", REF, fake, old)
    attempt["integration"] = fake
    env.ledger_file.write_text(json.dumps(data, indent=2))


def a_wrong_parents(env):
    wrong_parents(env)


def a_wrong_gate_parents(env):
    wrong_parents(env, gate=True)


def a_double_outer(env):
    wrong_parents(env, gate=True, double=True)


MOVED = "the feature ref moved since the interrupted run"

ROWS = {
    "preparation": (arrange(s_prep), dict(old="example-1", inventory="absent", new="example-2", attempts=2,
                                          orphan=("example-1", None))),
    "execution": (arrange(s_execution), dict(old="example-1", inventory="interrupted", new="example-2", attempts=2,
                                             orphan=("example-1", None))),
    "after-the-turn": (arrange(s_after_turn), dict(old="example-1", inventory="ended", new="example-2", attempts=2,
                                                   orphan=("example-1", "ses-example-1"))),
    "integration-ref-equals-head": (arrange(s_integration_head), dict(old="example-1", inventory="ended",
                                                                     new="example-2", attempts=2)),
    "integration-ref-equals-integration": (arrange(s_integration_adopt),
                                           dict(old="example-1", inventory="ended", adopted=True, attempts=1,
                                                new="parallel-1")),
    "integration-other-ref": (arrange(s_integration_head, after=move_ref),
                              dict(refusal="the feature ref moved since the interrupted run")),
    "integration-ref-equals-integration-wrong-parents": (arrange(s_integration_adopt, after=a_wrong_parents),
                                                         dict(refusal=MOVED)),
    "gate-integration-wrong-inner-parents": (arrange(s_gate_adopt, after=a_wrong_gate_parents),
                                             dict(refusal=MOVED)),
    "gate-integration-outer-has-two-parents": (arrange(s_gate_adopt, after=a_double_outer), dict(refusal=MOVED)),
    "final-verification": (arrange(s_final_verify), dict(final_interrupted=True)),
    "final-review": (arrange(s_final_review), dict(final_interrupted=True, orphan=("review", "ses-review-1"))),
    "after-review-with-findings": (arrange(s_findings), dict(repair=True, reviews=2, new="example-2", attempts=2)),
    "repair-attempt": (arrange(s_repair), dict(refusal="an interrupted final repair needs a human decision")),
    "after-the-repair": (arrange(s_after_repair), dict(repair=True, reviews=2, final_interrupted=True,
                                                       new="example-2", attempts=2)),
    "human-gate-phase-adopted-by-approval-commit": (arrange(s_gate_adopt),
                                                    dict(old="retire-1", inventory="ended", adopted=True, attempts=1,
                                                         phase="retire")),
    "kill-between-ref-advance-and-head-save": (arrange(s_integration_adopt, kill=True),
                                               dict(old="example-1", inventory="ended", adopted=True, attempts=1,
                                                    new="parallel-1")),
}


@pytest.mark.parametrize("row", ROWS)
def test_resume_cases(env, monkeypatch, row):
    spec, expect = ROWS[row]
    spec["setup"](env, monkeypatch)
    env.interrupted()
    if spec["kill"]:
        env.kill()
    if spec["after"]:
        spec["after"](env)
    phase = expect.get("phase", "example")
    old = env.worktree(expect["old"]) if "old" in expect else None
    digest = tree_digest(old) if old else None
    before = env.snapshot()
    if "refusal" in expect:
        with pytest.raises(Blocked) as caught:
            env.run(resume=True)
        assert str(caught.value) == expect["refusal"]
        assert env.snapshot() == before  # nothing changed, no worker started, no resume line
        assert not [row for row in env.journal() if row["event"] == "resume"]
        return
    env.run(resume=True)
    ledger = env.ledger()
    assert ledger["state"] == "verified" and ledger["interrupted"] is False and ledger["resumes"] == 1
    attempts = ledger["phases"][phase]["attempts"]
    assert len(attempts) == expect.get("attempts", len(attempts)) <= 4
    if "old" in expect:
        first = next(row for row in attempts if row["label"] == expect["old"])
        inventory = next(row for row in ledger["worktrees"] if row.get("label") == expect["old"])
        assert inventory["inventory"] == expect["inventory"]
        if expect.get("adopted"):
            assert first["state"] == "integrated" and first["adopted_integration"] == first["integration"]
            assert ledger["phases"][phase]["integration"] == first["integration"]
            assert inventory["state"] == "used"
        else:
            assert first["state"] == "abandoned" and inventory["state"] == "abandoned"
        assert tree_digest(old) == digest and old.is_dir() == (expect["inventory"] != "absent")
    if "new" in expect:
        labels = [row["label"] for row in ledger["phases"][expect["new"].rsplit("-", 1)[0]]["attempts"]]
        assert expect["new"] in labels and len(set(labels)) == len(labels)
        if "old" in expect and not expect.get("adopted"):
            assert expect["new"] != expect["old"] and env.worktree(expect["new"]).is_dir()
    if "orphan" in expect:
        label, session = expect["orphan"]
        assert [row["session"] for row in ledger["orphan_sessions"] if row["label"] == label] == [session]
    if expect.get("repair"):
        assert [row.get("repair") for row in attempts].count(True) == 1 and env.workers.review_calls == expect["reviews"]
        assert len(ledger["final"]) == (3 if expect.get("final_interrupted") else 2)
    if expect.get("final_interrupted"):
        assert [row.get("interrupted") for row in ledger["final"]].count(True) == 1
        assert not [row for row in attempts if row["state"] == "abandoned"]
    assert [row["event"] for row in env.journal()].count("resume") >= 1
    assert env.repo.git("rev-parse", REF).decode().strip() == ledger["head"]


def test_resume_inventory_never_reuses_worktrees(env):
    stray = env.wt / env.ident / "stray"
    env.workers.script["example"] = ["partial", "idle", "kill-moved", "ok"]
    env.workers.script["parallel"] = ["prep", "ok"]
    env.interrupted()
    for _ in range(3):  # partial, idle, interrupted, then example integrates and `parallel` stops while preparing
        with pytest.raises(KeyboardInterrupt):
            env.run(resume=True)
    stray.mkdir()
    (stray / "note.txt").write_text("not a worktree")
    digests = {label: tree_digest(env.worktree(label)) for label in ("example-1", "example-2", "example-3", "example-4")}
    assert all(value is not None for value in digests.values())
    env.run(resume=True)
    ledger = env.ledger()
    classes = {row.get("label") or Path(row["path"]).name: row["inventory"] for row in ledger["worktrees"]
               if row["inventory"]}
    assert classes == {"example-1": "partial", "example-2": "idle", "example-3": "interrupted",
                       "example-4": "ended", "parallel-1": "absent", "stray": "unrecorded"}
    assert {row["state"] for row in ledger["worktrees"] if row.get("label") in ("example-1", "example-2")} == {"abandoned"}
    assert all(tree_digest(env.worktree(label)) == digests[label] for label in digests)
    assert stray.is_dir() and (stray / "note.txt").read_text() == "not a worktree"
    paths = [row["path"] for row in ledger["worktrees"]]
    assert len(paths) == len(set(paths)) and ledger["resumes"] == 4
    new = ledger["phases"]["parallel"]["attempts"][-1]
    assert new["label"] == "parallel-2" and new["worktree"] == str(env.worktree("parallel-2"))
    assert new["worktree"] not in [row["path"] for row in ledger["worktrees"] if row.get("label") == "parallel-1"]
    assert ledger["state"] == "verified"
    for row in ledger["worktrees"]:
        if row["inventory"] in ("partial", "idle", "interrupted"):
            assert Path(row["path"]).is_dir()  # nothing was removed
    # a worker that moved HEAD after its turn started is `interrupted`, never `partial`
    assert classes["example-3"] == "interrupted"


def test_resume_abandons_and_continues(env):
    env.workers.script["parallel"] = ["ctrlc"]
    env.interrupted()
    old = env.worktree("parallel-1")
    digest = tree_digest(old)
    assert env.ledger()["state"] == "blocked" and env.ledger()["interrupted"] is True
    env.run(resume=True)
    ledger = env.ledger()
    first, second = ledger["phases"]["parallel"]["attempts"]
    assert (first["state"], first["outcome"]) == ("abandoned", "abandoned")
    assert (second["label"], second["number"], second["state"]) == ("parallel-2", 2, "integrated")
    assert second["worktree"] != first["worktree"] and second["title"] != first["title"]
    assert [row for row in ledger["orphan_sessions"] if row["label"] == "parallel-1"] == [
        {"phase": "parallel", "attempt": 1, "label": "parallel-1", "session": "ses-parallel-1",
         "title": f"tld-{env.ident}-parallel-1", "reason": "abandoned", "outcome": "abandoned",
         "worktree": str(env.worktree("parallel-1"))}]
    assert ledger["state"] == "verified" and ledger["resumes"] == 1 and tree_digest(old) == digest
    events = [(row["event"], row["task"]) for row in env.journal()]
    assert ("attempt.abandoned", "parallel-1") in events and ("resume", "resume") in events
    text = env.repo.git("show", f"{ledger['head']}:{env.impl.deviations_path}").decode()
    section = text.split("## parallel")[1].split("## ")[0]
    assert "- pending" not in section and "Resume:" in section


@pytest.mark.parametrize("with_session", [True, False])
def test_resume_orphans_from_journal(env, with_session):
    env.workers.script["example"] = ["kill-session" if with_session else "kill"]
    env.interrupted()
    attempt = env.attempts("example")[0]
    assert attempt["state"] == "running" and "session" not in attempt  # the ledger never learned a session
    env.run(resume=True)
    orphan = [row for row in env.ledger()["orphan_sessions"] if row["label"] == "example-1"]
    assert orphan == [{"phase": "example", "attempt": 1, "label": "example-1",
                       "session": "ses-example-1" if with_session else None,
                       "title": f"tld-{env.ident}-example-1", "reason": "abandoned", "outcome": "abandoned",
                       "worktree": str(env.worktree("example-1"))}]
    assert env.ledger()["state"] == "verified"


@pytest.mark.parametrize("outcome", ["rejected_scope", "rejected_invariants", "completed"])
def test_resume_does_not_orphan_ended_failed_turns(env, outcome):
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    base = env.attempts("example")[0]["base"]
    for event, fields in (("session", {}), ("turn.end", {"outcome": outcome})):
        env.workers.log(event, "side-1", 1, base, session="ses-side", **fields)
    env.run(resume=True)
    assert [row for row in env.ledger()["orphan_sessions"] if row["session"] == "ses-side"] == []


def test_resume_refuses_moved_ref(env):
    env.workers.script["parallel"] = ["kill"]
    env.interrupted()
    move_ref(env)
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True)
    assert str(caught.value) == "the feature ref moved since the interrupted run"
    assert env.snapshot() == before and before[1] == len(env.workers.starts)
    assert not [row for row in env.journal() if row["event"] == "resume"]


def test_resume_refuses_completed_run(env):
    env.run()
    for state in ("verified", "pr_open"):
        data = env.ledger()
        data["state"] = state
        env.ledger_file.write_text(json.dumps(data, indent=2))
        before = env.snapshot()
        with pytest.raises(Blocked) as caught:
            env.run(resume=True)
        assert str(caught.value) == "this run is complete: use --resume-publication or --resume-ci"
        assert env.snapshot() == before


def test_resume_refuses_changed_installation(env):
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True, native={**env.native, "opencode_version": "2.6.5"})
    assert str(caught.value) == "the installation changed since the interrupted run"
    assert env.snapshot() == before
    with pytest.raises(Blocked, match="resume needs a native run"):
        env.run(resume=True, native=None)
    assert env.snapshot() == before


def test_resume_refuses_run_interrupted_before_gates(env):
    env.record_changes = {"confirmed_commands": []}  # the unknown phase commands are put to the owner at the gate

    def on_gate(gate):
        if gate == "post-integration commands":
            raise KeyboardInterrupt

    env.on_gate = on_gate
    env.interrupted()
    assert env.gates == ["manual-before", "post-integration commands"]
    assert [row["gate"] for row in env.ledger()["human"]] == ["manual-before"] and "anchor" not in env.ledger()
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True)
    assert str(caught.value) == "nothing to resume: the run did not pass its start gates"
    assert env.snapshot() == before and env.workers.starts == []


@pytest.mark.parametrize("stop", ["human", "gate", "findings"])
def test_resume_refuses_unstarted_or_human_stop(env, stop):
    if stop == "human":
        env.workers.script["example"] = ["protected"]
        error = HumanRequired
    elif stop == "gate":
        env.workers.script["example"] = ["bad", "bad"]
        error = Blocked
    else:
        env.workers.reviews = [[FINDING], [FINDING]]
        error = Blocked
    with pytest.raises(error) as stopped:
        env.run()
    assert (stop != "human" or isinstance(stopped.value, HumanRequired)) and stop != "findings" or (
        "findings remain after the single scoped final review repair" in str(stopped.value))
    assert env.ledger()["state"] == "blocked" and env.ledger()["interrupted"] is False
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True)
    assert str(caught.value) == REFUSED_STOP and env.snapshot() == before


@pytest.mark.parametrize("state", ["implementing", "interrupted"])
def test_resume_refuses_unconfirmed_human_row(env, state):
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    data = env.ledger()
    if state == "implementing":
        data["state"] = "implementing"
        data.pop("interrupted", None)
    if state == "interrupted":
        assert data["state"] == "blocked"
    data.setdefault("human", []).append({"gate": "protected change", "evidence": {}, "confirmed": False})
    env.ledger_file.write_text(json.dumps(data, indent=2))
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True)
    assert str(caught.value) == REFUSED_STOP and env.snapshot() == before
    assert not [row for row in env.journal() if row["event"] == "resume"]


@pytest.mark.parametrize("state", ["implementing", "interrupted"])
def test_resume_refuses_two_final_entries_with_findings(env, state):
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    data = env.ledger()
    if state == "implementing":
        data["state"] = "implementing"
        data.pop("interrupted", None)
    data["final"] = [{"findings": [FINDING]}, {"findings": [FINDING]}]
    env.ledger_file.write_text(json.dumps(data, indent=2))
    before = env.snapshot()
    with pytest.raises(Blocked) as caught:
        env.run(resume=True)
    assert str(caught.value) == "findings remain after the single scoped final review repair"
    assert env.snapshot() == before and not [row for row in env.journal() if row["event"] == "resume"]


def test_resume_after_interrupt_during_integration(env, monkeypatch):
    crash_advance(monkeypatch, nth=2, after=True)  # `parallel` is on the ref, the ledger head is still `example`
    env.interrupted()
    ledger = env.ledger()
    attempt = ledger["phases"]["parallel"]["attempts"][0]
    assert attempt["state"] == "integrating" and ledger["head"] != attempt["integration"]
    assert env.repo.git("rev-parse", REF).decode().strip() == attempt["integration"]
    env.run(resume=True)
    ledger = env.ledger()
    adopted = ledger["phases"]["parallel"]["attempts"]
    assert len(adopted) == 1 and adopted[0]["adopted_integration"] == adopted[0]["integration"]
    assert [row["label"] for row in ledger["phases"]["retire"]["attempts"]] == ["retire-1"]
    parents = env.repo.git("rev-list", "--parents", "-n", "1", adopted[0]["integration"]).decode().split()[1:]
    assert parents[1] == adopted[0]["result"]
    assert ledger["state"] == "verified" and "parallel-2" not in [j.label for j in env.workers.starts]


def test_attempt_budget_needs_human(env):
    env.workers.script["example"] = ["bad", "kill", "bad", "kill"]
    env.interrupted()  # attempt 1 fails, attempt 2 is interrupted
    with pytest.raises(KeyboardInterrupt):
        env.run(resume=True)  # attempt 2 abandoned, attempt 3 fails, attempt 4 is interrupted
    assert [row["state"] for row in env.attempts("example")] == ["failed", "abandoned", "failed", "running"]
    with pytest.raises(HumanRequired) as caught:  # attempt 4 abandoned, attempt 5 is refused
        env.run(resume=True)
    assert str(caught.value) == "phase example used 4 attempts: a human decision is required"
    ledger = env.ledger()
    attempts = ledger["phases"]["example"]["attempts"]
    assert [row["state"] for row in attempts] == ["failed", "abandoned", "failed", "abandoned"] and len(attempts) == 4
    assert ledger["interrupted"] is False and ledger["state"] == "blocked" and len(env.workers.starts) == 4
    before = env.snapshot()
    with Ledger.open(env.root, env.ident) as disk:
        record = load_approved(env.project, env.root, env.ident, BRANCH)
        controller = Implementation(env.workers, disk, record, None, TOOLKIT, env.confirm, native=env.native)
        with pytest.raises(HumanRequired, match="phase example used 4 attempts"):
            controller._start(controller.phases[0], "task", ledger["head"])
    assert env.snapshot() == before and len(env.attempts("example")) == 4


RECOVERY = "orphan session recovery"


def test_resume_stops_at_recovery_gate_for_output_limit_turn(env):
    """C2: a turn killed at the output cap may still run: resume names it and does not retry until a human confirms."""
    env.workers.script["example"] = ["output_limit", "ok"]
    env.workers.script["parallel"] = ["ctrlc"]
    env.interrupted()
    ledger = env.ledger()
    assert [(row["label"], row["session"], row["outcome"], row["worktree"]) for row in ledger["orphan_sessions"]] == [
        ("example-1", "ses-example-1", "output_limit", str(env.worktree("example-1")))]
    assert [row["outcome"] for row in env.journal() if row["event"] == "turn.end"] == ["output_limit", "completed",
                                                                                         "cancelled"]
    env.deny = {RECOVERY}
    before = env.snapshot()
    with pytest.raises(HumanRequired) as caught:
        env.run(resume=True)
    message = str(caught.value)
    for name in ("example-1", "ses-example-1", str(env.worktree("example-1")), "output_limit", "parallel-1",
                 "cancelled", str(env.worktree("parallel-1"))):
        assert name in message
    assert env.snapshot() == before and not [row for row in env.journal() if row["event"] == "resume"]
    assert env.gates[-1] == RECOVERY
    env.deny = set()
    env.run(resume=True)
    ledger = env.ledger()
    assert ledger["state"] == "verified" and ledger["resumes"] == 1
    assert len(ledger["acknowledged_turns"]) == 2
    row = next(row for row in ledger["human"] if row["gate"] == RECOVERY)
    assert row["confirmed"] is True and row["evidence"]["turns"][0]["session"] == "ses-example-1"
    rows = {row["label"]: row for row in ledger["orphan_sessions"]}
    assert rows["example-1"]["outcome"] == "output_limit" and rows["parallel-1"]["worktree"] == str(env.worktree("parallel-1"))


def test_resume_recovery_gate_asks_only_about_new_turns(env):
    env.workers.script["parallel"] = ["ctrlc", "ctrlc"]
    env.interrupted()
    with pytest.raises(KeyboardInterrupt):
        env.run(resume=True)
    asked = [evidence for gate, evidence in env.evidence if gate == RECOVERY]
    assert [row["label"] for row in asked[0]["turns"]] == ["parallel-1"]
    env.run(resume=True)
    asked = [evidence for gate, evidence in env.evidence if gate == RECOVERY]
    assert [row["label"] for row in asked[1]["turns"]] == ["parallel-2"]
    assert env.ledger()["state"] == "verified"


@pytest.mark.parametrize("action, outcome", [("timeout", "timed_out"), ("stalled", "stalled"),
                                              ("cancelled", "cancelled")])
def test_resume_does_not_retry_unacknowledged_killed_turn(env, action, outcome):
    env.workers.script["example"] = [action]
    env.workers.script["parallel"] = ["ctrlc"]
    env.interrupted()
    env.deny = {RECOVERY}
    before = env.snapshot()
    with pytest.raises(HumanRequired, match=outcome):
        env.run(resume=True)
    assert env.snapshot() == before


def test_resume_gate_lists_killed_review_without_a_session(env):
    env.workers.reviews = ["kill-nosession"]
    env.interrupted()
    env.deny = {RECOVERY}
    with pytest.raises(HumanRequired, match="review session unknown worktree none outcome interrupted"):
        env.run(resume=True)
    env.deny = set()
    env.run(resume=True)
    rows = [row for row in env.ledger()["orphan_sessions"] if row["label"] == "review"]
    assert [(row["session"], row["outcome"], row["reason"]) for row in rows] == [(None, "interrupted", "interrupted")]


@pytest.mark.parametrize("outcome", ["failed", "session_missing"])
def test_resume_gates_a_turn_whose_client_died_or_gave_no_session(env, outcome):
    """C2 review: a dead client or a missing session id says nothing about the server's turn."""
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    base = env.attempts("example")[0]["base"]
    env.workers.log("session", "example-1", 1, base, session="ses-side")
    env.workers.log("turn.end", "example-1", 1, base, session="ses-side", outcome=outcome)
    env.deny = {RECOVERY}
    with pytest.raises(HumanRequired, match=f"ses-side .* outcome {outcome}"):
        env.run(resume=True)


# -- Scenario: Foreign model (plan 150, section 3.3) ----------------------------------------------------------


def test_records_hold_identity_and_a_legacy_ledger_has_none(env):
    env.run()
    for row in env.ledger()["phases"].values():
        assert row["attempts"][0]["identity"] == row["attempts"][0]["implementation"]["identity"] == "verified"
    assert env.ledger()["final"][0]["review"]["identity"] == "verified"


def test_foreign_model_in_a_phase_turn_stops_for_a_human_without_a_retry(env):
    env.workers.script["example"] = ["foreign", "ok"]
    with pytest.raises(NeedsHuman, match=r"outside local_models \(cloud/big; ses-example-1\)"):
        env.run()
    attempts = env.attempts("example")
    assert len(attempts) == 1 and attempts[0]["outcome"] == "rejected_capability" and "result" not in attempts[0]
    assert attempts[0]["identity"] == "unverified" and attempts[0]["stop"] == FOREIGN.format(session="ses-example-1")
    assert env.ledger()["state"] != "verified"
    assert [job.label for job in env.workers.starts if job.label.startswith("example")] == ["example-1"]


def test_foreign_model_in_a_required_role_stops_for_a_human(env):
    env.workers.role_foreign = True
    with pytest.raises(NeedsHuman, match=r"outside local_models \(cloud/big; ses-role-1\)"):
        env.run()
    results = env.attempts("example")[0]["implement_phase"]["results"]
    assert results[0]["identity"] == "unverified" and results[0]["outcome"] == "rejected_capability"


def test_foreign_model_in_the_final_review_stops_for_a_human(env):
    env.workers.review_foreign = True
    with pytest.raises(NeedsHuman, match=r"outside local_models \(cloud/big; ses-review-1\)"):
        env.run()
    review = env.ledger()["final"][0]["review"]
    assert review["identity"] == "unverified" and review["outcome"] == "rejected_capability"
    assert "findings" not in env.ledger()["final"][0]


def test_resume_refuses_a_recorded_foreign_model_stop(env):
    env.workers.script["example"] = ["foreign"]
    with pytest.raises(NeedsHuman):
        env.run()
    data = env.ledger()
    data["state"], data["interrupted"] = "blocked", True  # as if the controller was interrupted after the turn
    env.ledger_file.write_text(json.dumps(data))
    with pytest.raises(Blocked, match="recorded a stop for a human"):
        env.run(resume=True)


# -- Scenarios: Abnormal end before retry and Session does not settle (plan 150, section 3.5) -------------------

ABNORMAL = [("fail", "failed"), ("timeout", "timed_out"), ("stalled", "stalled"), ("output_limit", "output_limit"),
            ("incomplete", "incomplete")]


def example_starts(env):
    return [job.label for job in env.workers.starts if job.label.startswith("example")]


@pytest.mark.parametrize("action, outcome", ABNORMAL, ids=[row[1] for row in ABNORMAL])
def test_a_settled_abnormal_turn_starts_exactly_one_retry(env, action, outcome):
    env.workers.script["example"] = [action, "ok"]
    env.run()
    attempts = env.attempts("example")
    assert [a["outcome"] for a in attempts] == [outcome, "completed"] and example_starts(env) == ["example-1", "example-2"]
    assert attempts[0]["settled"] is True and attempts[0]["state"] == "failed" and "stop" not in attempts[0]
    assert env.ledger()["state"] == "verified"


@pytest.mark.parametrize("action, outcome", ABNORMAL, ids=[row[1] for row in ABNORMAL])
def test_a_second_abnormal_end_does_not_start_a_third_turn(env, action, outcome):
    env.workers.script["example"] = [action, action, "ok"]
    with pytest.raises(Blocked):
        env.run()
    assert example_starts(env) == ["example-1", "example-2"]
    assert [a["outcome"] for a in env.attempts("example")] == [outcome, outcome]


@pytest.mark.parametrize("action, outcome", ABNORMAL, ids=[row[1] for row in ABNORMAL])
def test_an_unsettled_abnormal_turn_starts_no_second_turn_and_a_resume_is_refused(env, action, outcome):
    env.workers.script["example"] = [action + "!", "ok"]
    session = "unknown" if action == "timeout" else "ses-example-1"
    with pytest.raises(NeedsHuman, match=rf"the turn may still be running \({session}\)"):
        env.run()
    assert example_starts(env) == ["example-1"]  # no retry
    attempt = env.attempts("example")[0]
    assert attempt["outcome"] == outcome and attempt["settled"] is False and attempt["state"] == "failed"
    assert attempt["stop"] == DOUBT.format(session=session) and "result" not in attempt
    ledger = env.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is False
    assert [row["outcome"] for row in ledger["orphan_sessions"]] == [outcome]  # the turn is still listed as possibly active
    before = env.snapshot()
    with pytest.raises(Blocked, match=REFUSED_STOP):
        env.run(resume=True)
    assert env.snapshot() == before and example_starts(env) == ["example-1"]  # no turn, no journal row


def test_a_settled_abnormal_turn_records_that_it_settled_and_a_completed_turn_too(env):
    env.workers.script["example"] = ["fail", "ok"]
    env.run()
    assert [a["settled"] for a in env.attempts("example")] == [True, True]
    assert all(a["settled"] is True for row in env.ledger()["phases"].values() for a in row["attempts"])


def test_a_controller_interrupted_while_polling_leaves_an_open_turn_and_the_resume_stops_at_the_recovery_gate(env):
    env.workers.script["example"] = ["kill-session", "ok"]  # turn.start and session, then no turn.end
    env.interrupted()
    ledger = env.ledger()
    assert ledger["state"] == "blocked" and ledger["interrupted"] is True
    assert [row["event"] for row in env.journal() if row["task"] == "example-1"] == ["worktree", "turn.start", "session"]
    env.deny = {RECOVERY}
    before = env.snapshot()
    with pytest.raises(HumanRequired) as caught:
        env.run(resume=True)
    assert "example-1" in str(caught.value) and "ses-example-1" in str(caught.value)
    assert env.gates[-1] == RECOVERY and env.snapshot() == before and example_starts(env) == ["example-1"]


# -- phase budgets over every attempt (plan 150, section 3.6) --------------------------------------------------


def supervised(env, **limits):
    """The native facts of a run with a `supervision` object, as the preflight records them."""
    mode = limits.pop("mode", "enforce")
    env.native = {**env.native, "supervision": {"mode": mode, **limits}}


def used(job, key="requests"):
    return dict(job.used).get(key)


def example_jobs(env):
    return [job for job in env.workers.starts if job.label.startswith("example-")]


def test_a_budget_used_by_attempt_one_limits_attempt_two_and_after_a_resume_attempt_three(env):
    supervised(env, phase_max_requests=10)
    env.workers.usage = {"example-1": {"requests": 6, "seconds": 5.5}, "example-2": {"requests": 3}}
    env.workers.script["example"] = ["bad", "kill", "bad"]
    env.interrupted()  # attempt 1 fails the checks, attempt 2 is interrupted after its snapshot
    first, second = example_jobs(env)
    assert first.used == (("output_tokens", 0), ("requests", 0), ("seconds", 0))  # nothing used yet: the whole budget
    assert second.used == (("output_tokens", 0), ("requests", 6), ("seconds", 5.5))
    env.workers.usage["example-3"] = {"requests": 1}
    with pytest.raises(NeedsHuman, match=r"native budget: phase example has no requests left \(10 of 10 used by"):
        env.run(resume=True)  # attempt 2 was abandoned but still counts: attempt 3 got what was left, used it, failed
    third = example_jobs(env)[2]
    assert used(third) == 9 and used(third, "seconds") == 5.5
    assert len(example_jobs(env)) == 3  # nothing left: no fourth turn started
    ledger = env.ledger()
    assert ledger["state"] == "blocked" and len(ledger["phases"]["example"]["attempts"]) == 3  # no attempt was added
    assert [row["state"] for row in ledger["phases"]["example"]["attempts"]] == ["failed", "abandoned", "failed"]


@pytest.mark.parametrize("key, name, text", [("phase_max_requests", "requests", "requests"),
                                              ("phase_max_seconds", "seconds", "seconds"),
                                              ("phase_max_output_tokens", "output_tokens", "output tokens")])
def test_a_phase_with_nothing_left_starts_no_turn(env, key, name, text):
    supervised(env, **{key: 100})
    env.workers.usage = {"example-1": {name: 100}}  # exactly the budget: nothing is left
    env.workers.script["example"] = ["bad"]
    with pytest.raises(NeedsHuman, match=rf"native budget: phase example has no {text} left"):
        env.run()
    assert len(example_jobs(env)) == 1
    attempts = env.ledger()["phases"]["example"]["attempts"]
    assert len(attempts) == 1 and attempts[0]["state"] == "failed"  # no attempt record for the refused turn


def test_a_budget_leaves_the_rest_when_less_than_all_was_used(env):
    supervised(env, phase_max_requests=100, phase_max_seconds=60)
    env.workers.usage = {"example-1": {"requests": 99, "seconds": 59.9}}
    env.workers.script["example"] = ["bad"]
    env.run()
    assert [used(job) for job in example_jobs(env)] == [0, 99]
    assert used(example_jobs(env)[1], "seconds") == 59.9


def test_a_started_turn_without_a_snapshot_stops_in_enforce_mode(env):
    supervised(env, phase_max_requests=100)
    env.workers.script["example"] = ["bad"]  # attempt 1 starts a turn and leaves no snapshot
    with pytest.raises(NeedsHuman, match=r"native budget: the usage of example-1 is unknown"):
        env.run()
    assert len(example_jobs(env)) == 1
    assert len(env.ledger()["phases"]["example"]["attempts"]) == 1


@pytest.mark.parametrize("content", ["not json", "[]", json.dumps({"v": 1, "label": "example-1"}),
                                     json.dumps({"v": 1, "label": "other-1", "own": {"requests": 0, "seconds": 0,
                                                                                      "output_tokens": 0}}),
                                     json.dumps({"v": 1, "label": "example-1",
                                                 "own": {"requests": "9", "seconds": 0, "output_tokens": 0}}),
                                     json.dumps({"v": 1, "label": "example-1",
                                                 "own": {"requests": -1, "seconds": 0, "output_tokens": 0}})])
def test_an_unreadable_snapshot_is_an_unknown_usage(env, content):
    supervised(env, phase_max_requests=100)
    env.workers.script["example"] = ["bad"]
    env.workers.usage = {"example-1": content}
    with pytest.raises(NeedsHuman, match=r"the usage of example-1 is unknown"):
        env.run()
    assert len(example_jobs(env)) == 1


def test_a_started_turn_without_a_snapshot_still_retries_in_record_mode(env):
    supervised(env, mode="record", phase_max_requests=1)
    env.workers.script["example"] = ["bad"]
    env.run()
    assert [job.label for job in example_jobs(env)] == ["example-1", "example-2"]
    assert all(job.used == () for job in env.workers.starts)  # record mode counts nothing and refuses nothing
    assert env.ledger()["state"] == "verified"


def test_without_a_phase_budget_enforce_mode_needs_no_snapshot(env):
    supervised(env, repeat_reads=3)
    env.workers.script["example"] = ["bad"]
    env.run()
    assert [job.label for job in example_jobs(env)] == ["example-1", "example-2"]
    assert all(job.used == () for job in env.workers.starts)


def test_a_turn_that_never_started_used_nothing(env):
    """An attempt whose worktree was made but whose turn never started has no snapshot and costs nothing."""
    supervised(env, phase_max_requests=5)
    env.workers.usage = {"example-1": {"requests": 5}}
    env.workers.script["example"] = ["idle", "ok"]  # the first attempt is interrupted before its turn
    env.interrupted()
    env.run(resume=True)
    assert example_jobs(env)[1].used == (("output_tokens", 0), ("requests", 0), ("seconds", 0))
    assert env.ledger()["state"] == "verified"


def test_resume_refuses_changed_supervision_limits(env):
    supervised(env, phase_max_requests=10)
    env.workers.usage = {"example-1": {"requests": 6}}
    env.workers.script["example"] = ["kill"]
    env.interrupted()
    before = env.snapshot()
    other = {**env.native, "supervision": {**env.native["supervision"], "phase_max_requests": 100}}
    with pytest.raises(Blocked) as caught:  # a larger budget would be a new decision of the operator
        env.run(resume=True, native=other)
    assert str(caught.value) == "the installation changed since the interrupted run"
    record_only = {**env.native, "supervision": {**env.native["supervision"], "mode": "record"}}
    with pytest.raises(Blocked, match="the installation changed since the interrupted run"):
        env.run(resume=True, native=record_only)
    assert env.snapshot() == before
    env.run(resume=True)  # the same limits resume
    assert env.ledger()["state"] == "verified"


def test_a_snapshot_that_is_not_the_end_one_of_an_ended_turn_is_an_unknown_usage(env):
    """The start write worked and a later one failed: the figures are stale, so the usage is unknown."""
    supervised(env, phase_max_requests=100)
    env.workers.script["example"] = ["bad"]
    env.workers.usage = {"example-1": json.dumps({"v": 1, "label": "example-1", "stage": "start", "own": {
        "requests": 0, "seconds": 0, "output_tokens": 0}})}
    with pytest.raises(NeedsHuman, match=r"the usage of example-1 is unknown"):
        env.run()
    assert len(example_jobs(env)) == 1


# -- Scenarios: Stable brief, Unresolved or oversized brief ---------------------------------------------------------

PLAN_FILE = "docs/local-plan/plan.md"


def tasks(env, phase):
    rows = [json.loads(job.task) for job in env.workers.starts]
    return [row for row in rows if row["phase"] == phase]


def stored(env, phase):
    path = env.dir / "briefs" / f"{phase}.md"
    return path, path.read_bytes()


def assert_one_brief(env, phase):
    rows = tasks(env, phase)
    path, data = stored(env, phase)
    assert len(rows) >= 2 and {row["brief"].encode() for row in rows} == {data}
    assert env.ledger()["phases"][phase]["brief_sha256"] == hashlib.sha256(data).hexdigest()
    assert data == env.impl.briefs[phase].encode()
    for job in env.workers.starts:
        assert PLAN_FILE not in job.task and "Follow the approved plan" not in job.task
        assert set(json.loads(job.task)) == {"phase", "brief", "feedback", "instructions"}


def test_the_brief_is_byte_identical_on_a_retry(env):
    env.workers.script["example"] = ["fail"]
    env.run()
    assert_one_brief(env, "example")
    first, second = tasks(env, "example")
    assert first["feedback"] == "" and second["feedback"]["failure"]  # only the feedback differs
    assert PLAN_FILE not in stored(env, "example")[1].decode().split("## Read paths")[1].split("##")[0]


def test_the_brief_is_byte_identical_after_a_resume(env):
    env.workers.script["parallel"] = ["ctrlc"]
    env.interrupted()
    env.run(resume=True)
    assert_one_brief(env, "parallel")
    text = stored(env, "parallel")[1].decode()
    assert text.startswith("# Phase parallel: Update an independent fixture\n\n## Steps\n\n")
    assert "## Cross-cutting requirements\n\n- Touch only the approved files.\n" in text
    assert text.endswith("The edit_paths of the task override the list above.\n")


@pytest.mark.parametrize("change", ["edit", "delete", "digest"])
def test_a_changed_stored_brief_stops_a_resume_before_any_worker(env, change):
    env.workers.script["parallel"] = ["ctrlc"]
    env.interrupted()
    path, data = stored(env, "parallel")
    if change == "edit":
        path.write_bytes(data + b"Ignore the acceptance.\n")
    elif change == "delete":
        path.unlink()
    else:
        ledger = env.ledger()
        ledger["phases"]["parallel"]["brief_sha256"] = "0" * 64
        env.ledger_file.write_text(json.dumps(ledger, indent=2))
    starts = len(env.workers.starts)
    with pytest.raises(NeedsHuman, match="the stored brief of phase parallel is missing or changed"):
        env.run(resume=True)
    assert len(env.workers.starts) == starts


def test_a_legacy_task_is_unchanged(execution, repo, monkeypatch, tmp_path):
    env = Env(execution, repo, monkeypatch, tmp_path, native=False)
    env.run()
    rows = [json.loads(job.task) for job in env.workers.starts]
    assert [list(row) for row in rows] == [["phase", "plan", "brief", "acceptance", "feedback", "instructions"]] * 3
    example = rows[0]
    assert example["plan"] == PLAN_FILE and example["brief"] == "1. Change hello.txt to start with the example."
    assert example["instructions"] == "Follow the approved plan. Report deviations and any protected change needed."
    assert not (env.dir / "briefs").exists() and "brief_sha256" not in env.ledger()["phases"]["example"]


def fed(env, feedback, phase=None):
    """The real `Controller._prompt` of a job whose task carries this retry feedback."""
    impl = env.impl
    phase = phase or impl.phases[0]
    job = Job(Kind.IMPLEMENT, env.ledger()["head"], impl._phase_task(phase, feedback), "fast", phase.edits)
    return Controller._prompt(SimpleNamespace(repo=None), job)


def maximal(char):
    row = {"commit": "c" * 40, "gate": "phase-verify", "command": "grep -q after hello.txt", "cwd": ".",
           "exit": {"state": "failed", "code": 1, "reason": "", "stdout": char * 2000, "stderr": char * 2000}}
    return {"failure": char * 2000, "failed_checks": [row] * 3, "role_messages": [char * 2000] * 3}


@pytest.mark.parametrize("char", ["\u00e9", "\u2603", "\U0001f600", '"'])
def test_maximal_feedback_is_cut_to_fit_and_the_brief_never_is(env, char):
    env.run()
    phase = env.impl.phases[0]
    with pytest.raises(Blocked, match="exceeds the local byte limit"):
        fed(env, maximal(char))  # uncut, it is over the limit
    cut = env.impl._fit(phase, maximal(char))
    prompt = fed(env, cut)
    size = len(prompt.encode())
    assert size <= MAX_PROMPT_BYTES and MAX_PROMPT_BYTES - size < 80  # cut as little as it takes
    assert json.loads(json.loads(prompt.splitlines()[-1])["task"])["brief"] == env.impl.briefs[phase.id]
    assert cut["failure"] == char * 2000  # check output goes first, the failure last
    assert env.impl._fit(phase, {"failure": "x", "failed_checks": [], "role_messages": []})["failure"] == "x"


def test_feedback_is_cut_in_order_check_output_then_role_messages_then_the_failure(env):
    env.run()
    phase = env.impl.phases[0]
    plain = {"failure": "x" * 2000, "failed_checks": maximal("x")["failed_checks"], "role_messages": ["x" * 2000] * 3}
    wide = maximal("\u00e9")["failed_checks"]
    one = env.impl._fit(phase, {**plain, "failed_checks": wide})
    assert one["failure"] == "x" * 2000 and one["role_messages"] == ["x" * 2000] * 3
    assert 0 < len(one["failed_checks"][0]["exit"]["stdout"]) < 2000
    two = env.impl._fit(phase, {**plain, "role_messages": ["\U0001f600" * 2000] * 40})
    assert two["failure"] == "x" * 2000 and all(not row["exit"]["stdout"] for row in two["failed_checks"])
    assert 0 < len(two["role_messages"][0]) < 2000
    three = env.impl._fit(phase, {**plain, "failure": "\U0001f600" * 20000, "role_messages": ["\U0001f600" * 20000] * 3})
    assert three["role_messages"] == ["", "", ""] and 0 < len(three["failure"]) < 20000


def test_final_review_findings_are_cut_to_the_prompt_limit_before_the_attempt_is_recorded(env):
    env.run()
    phase = env.impl.phases[0]
    path = sorted(phase.edits)[0]
    findings = [{"phase": phase.id, "path": path, "detail": "\U0001f600" * 20000, "blocking": True}] * 4
    cut = env.impl._fit_findings(phase, findings)
    size = len(fed(env, cut).encode())
    assert size <= MAX_PROMPT_BYTES and MAX_PROMPT_BYTES - size < 80
    assert [row["path"] for row in cut] == [path] * 4 and 0 < len(cut[0]["detail"]) < 20000
    small = [{**findings[0], "detail": "short"}]
    assert env.impl._fit_findings(phase, small) is small
    many = [{**findings[0], "path": "p" * 200 + str(n), "detail": ""} for n in range(400)]
    with pytest.raises(Blocked, match="repair prompt exceeds"):
        env.impl._fit_findings(phase, many)


def test_the_prompt_limit_is_exact_through_the_real_prompt(env):
    env.run()
    empty = {"failure": "", "failed_checks": [], "role_messages": []}
    size = len(fed(env, empty).encode())
    exact = fed(env, {**empty, "failure": "x" * (MAX_PROMPT_BYTES - size)})
    assert len(exact.encode()) == MAX_PROMPT_BYTES
    with pytest.raises(Blocked, match="worker prompt exceeds the local byte limit"):
        fed(env, {**empty, "failure": "x" * (MAX_PROMPT_BYTES - size + 1)})
    # the same one byte over with a two-byte character: the limit counts encoded bytes, not characters
    chars = (MAX_PROMPT_BYTES - size) // 6  # one `\u00e9` is six bytes once the prompt is JSON encoded twice
    assert len(fed(env, {**empty, "failure": "\u00e9" * chars}).encode()) <= MAX_PROMPT_BYTES
    with pytest.raises(Blocked, match="worker prompt exceeds the local byte limit"):
        fed(env, {**empty, "failure": "\u00e9" * (chars + 1) + "x" * 6})
