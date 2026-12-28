"""NativeController behind the Controller interface, against a real Git repository and a fake `opencode`."""
import fnmatch
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT
from tld.install import assets
from tld.workers import native_config, opencode_run
from tld.workers.local import Job, Kind, Role
from tld.workers.native import NativeController
from tld.workers.native_config import NativeConfig
from tld.workers.process import Exit, State
from tld.workers.repository import Blocked, InfrastructureStop, Repository

FIXTURE = ROOT / "tests" / "fixtures" / "opencode-native" / "run-events.jsonl"
EXPORT = ROOT / "tests" / "fixtures" / "opencode-native" / "session-export.json"
SESSION = "ses_d681ff110ffeSYpk0RVZ3q0wdv"  # docs/plans/143/evidence/summary.txt, probe a4
SERVER = "http://127.0.0.1:4096"
MODEL = "bifrost/local-coder"

# One fake `opencode`. The mode file holds `+`-joined flags: side effects first (edit, edit_out, commit, hook,
# branch, exportfail), then exactly one output flag (default: stream).
FAKE = r'''#!PYTHON
import json, os, subprocess, sys, time
HERE = HERE_DIR
FIXTURE = FIXTURE_FILE
EXPORT = EXPORT_FILE
flags = open(os.path.join(HERE, "mode")).read().strip().split("+")
label = os.path.basename(os.getcwd())
flags = [flag.split("@")[0] for flag in flags if "@" not in flag or flag.split("@")[1] == label] if any(
    "@" in flag for flag in flags) else flags  # `flag@label` applies to that worktree only
lines = open(FIXTURE).read().splitlines(True)
export = json.load(open(EXPORT))
SID = export["info"]["id"]


def out(text):
    sys.stdout.write(text)
    sys.stdout.flush()


def git(*args):
    return subprocess.run(["git", "-c", "user.name=w", "-c", "user.email=w@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


if sys.argv[1] == "session":
    with open(os.path.join(HERE, "exports.jsonl"), "a") as handle:
        handle.write(json.dumps({"cwd": os.getcwd()}) + "\n")
    if "exportfail" in flags or sys.argv[3] != SID:
        sys.stderr.write("Session not found\n")
        sys.exit(1)
    export["info"]["location"]["directory"] = os.getcwd()
    # what the export shows of the end of the turn (plan 150, section 3.5); the default is a finished turn
    if "exportunknown" in flags:
        export["messages"][-1]["outcome"] = "running"
    if "exportinterrupted" in flags:  # the captured export of a cancelled client
        export["messages"][-1]["outcome"] = "interrupted"
    if "exportidlebusy" in flags:
        export["info"]["time"]["idle"] = export["info"]["time"]["busy"] - 1
    if "exportopen" in flags:  # no idle message yet, or the captured export of a client killed by SIGKILL
        export["messages"] = export["messages"][:-1]
        export["info"].pop("outcome", None)
    if "exportlate" in flags:  # the idle message appears with the third export of the session
        count = os.path.join(HERE, "late-count")
        seen = int(open(count).read()) + 1 if os.path.exists(count) else 1
        open(count, "w").write(str(seen))
        if seen < 4:
            export["messages"] = export["messages"][:-1]
    if "noexportoutcome" in flags:
        del export["info"]["outcome"]
    if "foreign" in flags:  # a middle assistant message answered by another model; info.model and the last message stay local
        export["messages"][1]["model"] = {"id": "big", "providerID": "cloud", "variant": "default"}
    if "nomessages" in flags:
        export["messages"] = [m for m in export["messages"] if m["type"] != "assistant"]
    if "wrongdir" in flags:
        export["info"]["location"]["directory"] = "/elsewhere"
    if "otherid" in flags:
        export["info"]["id"] = "ses_other"
    json.dump(export, sys.stdout)
    sys.exit(0)

with open(os.path.join(HERE, "calls.jsonl"), "a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:], "cwd": os.path.realpath(os.getcwd()), "pid": os.getpid(),
                             "dot_git": os.path.exists(".git"),
                             "env": dict(os.environ)}) + "\n")
if "edit" in flags:
    open("a.txt", "w").write("after\n")
if "editx" in flags:
    open("pkg/x.txt", "w").write("after\n")
if "edit_out" in flags:
    open("outside.txt", "w").write("after\n")
if "commit" in flags:
    open("a.txt", "w").write("after\n")
    git("commit", "-qam", "worker commit")
if "hook" in flags:
    common = os.path.realpath(git("rev-parse", "--git-common-dir"))
    os.makedirs(os.path.join(common, "hooks"), exist_ok=True)
    open(os.path.join(common, "hooks", "pre-commit"), "w").write("#!/bin/sh\nexit 0\n")
if "branch" in flags:
    git("branch", "unrelated-branch")


def ready():
    open(os.path.join(HERE, "ready"), "w").write("1")
    open(os.path.join(HERE, "ready-" + label), "w").write("1")


if "hold" in flags:  # a turn blocked until the test releases it
    open(os.path.join(HERE, "held-" + label), "w").write("1")
    while not os.path.exists(os.path.join(HERE, "release-" + label)):
        time.sleep(0.02)
if "fail0" in flags:
    sys.exit(1)
if "exit3" in flags:
    out("".join(lines))
    sys.exit(3)
if "started" in flags:  # the shape of the captured cancelled run: one step_start, then the client exits 0
    out(lines[0])
    sys.exit(0)
if "toolcalls" in flags:  # an intermediate step finished (`tool-calls`), the stream stops there
    out("".join(lines[:3]))
    sys.exit(0)
if "truncated" in flags:  # the final `step_finish` line is missing
    out("".join(lines[:-1]))
    sys.exit(0)
if "partialline" in flags:  # the last line is cut in the middle
    out("".join(lines[:-1]) + lines[-1][:40])
    sys.exit(0)
if "first_sleep" in flags:
    out(lines[0])
    ready()
    time.sleep(120)
if "first_fail" in flags:
    out(lines[0])
    sys.exit(1)
if "sleep" in flags:
    ready()
    time.sleep(120)
if "nosession" in flags:
    out(json.dumps({"type": "text", "part": {"type": "text", "text": "done"}}) + "\n")
    sys.exit(0)
if "big" in flags:
    pad = json.dumps({"type": "text", "sessionID": SID, "part": {"type": "text", "text": "x" * 65536}}) + "\n"
    out(pad * 32)
if "report" in flags:
    agent = sys.argv[sys.argv.index("--agent") + 1][len("tld-"):]
    text = "Reviewed.\nAGENT-REPORT %s at=implement_phase verdict=pass blocking=0 non_blocking=0" % agent
    out(lines[0])
    out(json.dumps({"type": "text", "sessionID": SID, "part": {"type": "text", "sessionID": SID, "text": text}})
        + "\n")
    out(lines[-1])
    sys.exit(0)
out("".join(lines))
'''

DRIVER = r'''
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from tld.workers.local import Job, Kind
from tld.workers.native import NativeController
from tld.workers.native_config import NativeConfig
from tld.workers.repository import Repository
a = json.loads(sys.argv[1])
d = a["config"]
config = NativeConfig(**{**d, "executable": Path(d["executable"]), "worktree_root": Path(d["worktree_root"]),
                         "assets_dir": Path(d["assets_dir"]), "local_models": tuple(d["local_models"])})
repo = Repository(Path(a["project"]), {})
job = Job(Kind.IMPLEMENT, a["base"], "Edit a.txt", "standard", frozenset({"a.txt"}), label="p1-1")
with NativeController(repo, config, state=Path(a["state"]), run_id="run1", parallelism=1, feature="feature") as c:
    c.execute(job)
'''


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def build_config(data):
    return NativeConfig(**{**data, "executable": Path(data["executable"]),
                           "worktree_root": Path(data["worktree_root"]), "assets_dir": Path(data["assets_dir"]),
                           "local_models": tuple(data["local_models"]),
                           "runner": Path(data["runner"]) if data.get("runner") else None})


@pytest.fixture
def env(tmp_path, request):
    project = tmp_path / "source"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / "a.txt").write_text("before\n")
    (project / "outside.txt").write_text("before\n")
    (project / "pkg").mkdir()
    (project / "pkg" / "x.txt").write_text("before\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    exe = tmp_path / "opencode"
    exe.write_text(FAKE.replace("PYTHON", sys.executable).replace("HERE_DIR", repr(str(tmp_path)))
                   .replace("FIXTURE_FILE", repr(str(FIXTURE))).replace("EXPORT_FILE", repr(str(EXPORT))))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "mode").write_text("stream")
    state = tmp_path / "state"
    state.mkdir()
    data = dict(version=1, server=SERVER, executable=str(exe), opencode_version="2.6.4",
                models={level: MODEL for level in ("fast", "standard", "strong")}, local_models=[MODEL],
                agents={"implement": "tld-implementer", "review": "tld-code-reviewer"},
                worktree_root=str(tmp_path / "trees"), assets_dir=str(tmp_path / "assets"),
                verify_path="/usr/local/bin:/usr/bin:/bin", deadline_seconds=30, stall_seconds=30,
                verify_seconds=30, output_bytes=16 * 1024 * 1024, max_parallel=1, dir_flag=False,
                runner=str(ROOT / "tests" / "fixtures" / "opencode-native" / "runner"))
    repo = Repository(project, {"verify": {"fast": ["grep -qx before a.txt"]}})
    counter = iter(range(1, 100))

    def calls():
        path = tmp_path / "calls.jsonl"
        return [json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []

    def kill_children():
        for call in calls():
            try:
                os.kill(call["pid"], signal.SIGKILL)
            except ProcessLookupError:
                pass

    request.addfinalizer(kill_children)
    def exports():
        path = tmp_path / "exports.jsonl"
        return path.read_text().splitlines() if path.exists() else []

    # the settlement clock and sleep: a wait only moves this clock, so no test waits (plan 150, section 3.5)
    clock = SimpleNamespace(now=1000.0, waits=[])

    def sleep(cancel, seconds):
        clock.waits.append(seconds)
        clock.now += seconds

    def make(parallelism=1, **over):
        controller = NativeController(repo, build_config({**data, **over}), state=state, run_id="run1",
                                      parallelism=parallelism, feature="feature")
        controller._settle_clock, controller._settle_sleep = lambda: clock.now, sleep
        return controller

    ns = SimpleNamespace(tmp=tmp_path, project=project, base=base, state=state, repo=repo, data=data, calls=calls,
                         journal=lambda: native_config.read(state / "native-journal.jsonl"), exports=exports,
                         clock=clock)
    ns.mode = lambda text: (tmp_path / "mode").write_text(text)
    ns.make = make
    ns.job = lambda label=None, **kw: Job(Kind.IMPLEMENT, base, "Edit a.txt", "standard", frozenset({"a.txt"}),
                                          label=f"p1-{next(counter)}" if label is None else label, **kw)
    ns.review = lambda **kw: Job(Kind.REVIEW, base, "Review it", "standard", **kw)
    ns.events = lambda: [row["event"] for row in ns.journal()]
    return ns


def wait_for(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def run_one(env, mode, job=None, **over):
    env.mode(mode)
    with env.make(**over) as controller:
        return controller.execute(job or env.job())


@pytest.mark.parametrize("typed", ["rejected_capability", "capability_violation"])
def test_a_cancel_after_containment_does_not_retype_the_outcome(env, monkeypatch, typed):
    def work(self, run, job, at):
        at.typed = typed
        run.cancel.set()
        return Exit(State.FAILED, reason="contained")

    monkeypatch.setattr(NativeController, "_work", work)
    with env.make() as controller:
        result = controller.execute(env.job("p1-1"))
    assert result.outcome == typed and result.exit.state == State.CANCELLED


def test_the_time_figure_of_a_turn_is_taken_before_the_settlement(env, monkeypatch):
    seen = []
    settle = NativeController._settle

    def watching(self, job, run, at):
        seen.append(at.monitor._ended)
        settle(self, job, run, at)

    monkeypatch.setattr(NativeController, "_settle", watching)
    run_one(env, "edit")
    assert seen and seen[0] is not None


def test_native_invocation_in_linked_worktree(env):
    env.mode("edit")
    with env.make() as controller:
        result = controller.execute(env.job("p1-1"))
        assert result.outcome == "completed" and result.exit.state == State.COMPLETED
        call = env.calls()[0]
        argv = call["argv"]
        assert argv[:10] == ["run", "--server", SERVER, "--model", MODEL, "--agent", "tld-implementer",
                             "--format", "json", "--title"]
        assert argv[10] == "tld-run1-p1-1-1" and argv[11] == "--"
        assert argv[12].startswith(f"Run git rev-parse HEAD first and stop if it is not {env.base}.")
        worktree = Path(env.data["worktree_root"]) / "run1" / "p1-1"
        assert result.workspace == str(worktree) and call["cwd"] == os.path.realpath(worktree)
        assert call["dot_git"]
        assert git(env.project, "diff", "--name-only", env.base, result.commit).splitlines() == ["a.txt"]
        assert [change.path for change in result.changes] == ["a.txt"]
        assert result.session == SESSION
        assert env.events() == ["worktree", "turn.start", "session", "turn.end"]
        assert [row["session"] for row in env.journal()] == [None, None, SESSION, SESSION]
        assert env.journal()[-1]["outcome"] == "completed" and env.journal()[0]["worktree"] == str(worktree)
        # every turn of the run has its own title; the review turn edits nothing (an edit of its snapshot fails it)
        env.mode("stream")
        again = controller.execute(env.review())
        assert again.outcome == "completed"
        assert env.calls()[1]["argv"][10] == "tld-run1-review-2"


def test_native_refuses_unlisted_model(env):
    models = {"fast": MODEL, "standard": "bifrost/cloud-big", "strong": MODEL}
    result = run_one(env, "edit", models=models)
    assert result.outcome == "failed" and result.exit.state == State.FAILED
    assert result.exit.reason == "native config: model bifrost/cloud-big for level standard is not listed in local_models"
    assert env.calls() == [] and result.workspace is None and env.journal() == []


def test_native_evidence_completed_attempt(env):
    result = run_one(env, "edit", env.job("p1-1"))
    assert result.outcome == "completed" and result.session == SESSION
    assert Path(result.workspace).is_dir()
    assert env.events() == ["worktree", "turn.start", "session", "turn.end"]
    evidence = env.state / "evidence" / "p1-1"
    assert (evidence / "worker-index.txt").is_file() and (evidence / "refs.txt").is_file()


def test_native_evidence_symlinked_directory_is_refused(env):
    target = env.state.parent / "elsewhere"
    target.mkdir()
    (env.state / "evidence").mkdir(parents=True)
    (env.state / "evidence" / "p1-1").symlink_to(target)
    result = run_one(env, "edit", env.job("p1-1"))
    assert result.outcome == "failed" and result.commit is None
    assert "symlink" in result.exit.reason and list(target.iterdir()) == []


def test_native_worker_receives_only_the_allowlisted_environment(env, monkeypatch):
    for name in ("TLD_BOARD_TOKEN", "GH_TOKEN", "ANTHROPIC_API_KEY", "SSH_AUTH_SOCK"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("HOME", "/home/controller")
    run_one(env, "edit", env.job("p1-1"))
    received = env.calls()[0]["env"]
    assert received["HOME"] == "/home/controller" and (received["TERM"], received["CI"]) == ("dumb", "1")
    assert not {"TLD_BOARD_TOKEN", "GH_TOKEN", "ANTHROPIC_API_KEY", "SSH_AUTH_SOCK"} & set(received)
    assert set(received) <= set(opencode_run.ENVIRONMENT) | {"TERM", "NO_COLOR", "CI", "PWD", "SHLVL", "_", "LC_CTYPE"}


def test_native_title_counter_reads_the_journal_once(env, monkeypatch):
    reads, real = [], native_config.read
    monkeypatch.setattr(native_config, "read", lambda path: reads.append(path) or real(path))
    with env.make() as controller:
        assert [controller._reserve() for _ in range(3)] == [1, 2, 3] and len(reads) == 1
        controller._unreserve(3)
        assert controller._reserve() == 3 and len(reads) == 1


def test_native_evidence_failed_attempt_without_session(env):
    result = run_one(env, "fail0", env.job("p1-1"))
    assert result.outcome == "failed" and result.session is None and result.commit is None and result.report == ""
    assert Path(result.workspace).is_dir()
    assert env.events() == ["worktree", "turn.start", "turn.end"]
    assert env.journal()[-1]["outcome"] == "failed" and env.journal()[-1]["session"] is None


def test_native_failed_turn_keeps_evidence(env):
    result = run_one(env, "edit+first_fail")
    assert result.outcome == "failed" and result.session == SESSION and result.commit is None
    assert Path(result.workspace).is_dir() and not (env.state / "evidence").exists()
    assert env.events() == ["worktree", "turn.start", "session", "turn.end"]


@pytest.mark.slow
def test_native_timeout(env):
    result = run_one(env, "sleep", deadline_seconds=2)
    assert result.outcome == "timed_out" and result.exit.state == State.TIMED_OUT and result.commit is None
    assert Path(result.workspace).is_dir()


@pytest.mark.slow
def test_native_stall(env):
    result = run_one(env, "sleep", stall_seconds=1)
    assert result.outcome == "stalled" and result.exit.reason == "no output for the stall limit"
    assert env.journal()[-1]["outcome"] == "stalled"


def test_native_cancel_marks_orphan(env):
    env.mode("sleep")
    with env.make() as controller:
        handle = controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        handle.cancel()
        result = handle.result()
    assert result.outcome == "cancelled" and result.exit.state == State.CANCELLED and result.session is None
    assert Path(result.workspace).is_dir() and result.commit is None
    assert env.journal()[-1]["outcome"] == "cancelled"


def test_native_missing_session(env):
    result = run_one(env, "edit+nosession", env.job("p1-1"))
    assert {"session_missing", "failed"} <= set(native_config.POSSIBLY_ACTIVE)
    assert result.outcome == "session_missing" and result.session is None and result.commit is None
    assert result.exit.reason == "no session identifier in the run output"
    assert Path(result.workspace).is_dir()
    assert not (env.state / "evidence").exists()


@pytest.mark.slow
def test_native_unconfirmed_session(env):
    result = run_one(env, "edit+exportfail", env.job("p1-1"))
    assert result.outcome == "session_invalid" and result.session == SESSION and result.commit is None
    assert result.exit.reason == "the server did not confirm the session"
    assert Path(result.workspace).is_dir()
    assert env.events() == ["worktree", "turn.start", "session", "turn.end"]


# C1: an unsuccessful or incomplete turn never becomes a proposal, even with exit 0, a session and changed files.
# Only event shapes of the captured OpenCode 2.6.4 streams are used (docs/plans/143/evidence): the stream of a
# finished turn ends with `step_finish`/`stop`; the cancelled run ended after one `step_start`.
@pytest.mark.parametrize("mode", ["edit+started", "edit+toolcalls", "edit+truncated", "edit+partialline"])
def test_native_incomplete_turn_is_not_a_proposal(env, mode):
    result = run_one(env, mode, env.job("p1-1"))
    typed = "session_invalid" if mode.endswith("partialline") else "incomplete"  # a cut line is malformed output
    assert result.outcome == typed and result.session == SESSION
    assert result.commit is None and result.changes == () and result.report == ""
    assert result.exit.state == State.FAILED
    assert result.exit.reason == ("malformed OpenCode run output" if typed == "session_invalid"
                                  else "the turn did not end with a stop step")
    assert Path(result.workspace).is_dir() and not (env.state / "evidence").exists()
    assert env.journal()[-1]["outcome"] == typed and env.journal()[-1]["session"] == SESSION


def test_native_incomplete_review_turn_has_no_report(env):
    result = run_one(env, "toolcalls", env.review())
    assert result.outcome == "incomplete" and result.report == "" and result.exit.state == State.FAILED


def test_native_nonzero_exit_after_a_full_stream_is_not_a_proposal(env):
    result = run_one(env, "edit+exit3", env.job("p1-1"))
    assert result.outcome == "failed" and result.commit is None and result.exit.code == 3
    assert result.exit.state == State.FAILED


def test_native_export_without_a_succeeded_outcome_is_not_confirmed(env):
    result = run_one(env, "edit+noexportoutcome", env.job("p1-1"))
    assert result.outcome == "session_invalid" and result.commit is None
    assert result.exit.reason == "the server did not confirm the session"


def test_decode_marks_only_a_stop_step_as_complete():
    lines = FIXTURE.read_text().splitlines(True)
    assert opencode_run.decode("".join(lines).encode()).complete
    for cut in (1, 2, 3, 4, 5):
        assert not opencode_run.decode("".join(lines[:cut]).encode()).complete


def test_native_cancel_keeps_partial_session(env):
    env.mode("first_sleep")
    with env.make() as controller:
        handle = controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        time.sleep(0.5)
        handle.cancel()
        result = handle.result()
    assert result.outcome == "cancelled" and result.session == SESSION
    assert env.events() == ["worktree", "turn.start", "session", "turn.end"]
    assert env.journal()[-1]["outcome"] == "cancelled"


def test_native_killed_controller_leaves_turn_start_only(env):
    env.mode("first_sleep")
    args = json.dumps({"config": env.data, "project": str(env.project), "state": str(env.state), "base": env.base})
    proc = subprocess.Popen([sys.executable, "-c", DRIVER, args, str(ROOT / "src")], stdin=subprocess.DEVNULL)
    try:
        assert wait_for(lambda: "turn.start" in env.events())
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
        assert env.events() == ["worktree", "turn.start"]
        assert env.journal()[-1]["session"] is None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        # the fake runs in its own session and survives the kill: the fixture finalizer kills it by pid


def test_native_ctrl_c_journals_cancelled(env):
    env.mode("first_sleep")
    with env.make() as controller:
        controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        time.sleep(0.5)
    rows = env.journal()
    assert [row["event"] for row in rows] == ["worktree", "turn.start", "session", "turn.end"]
    assert rows[-1]["outcome"] == "cancelled" and rows[-1]["session"] == SESSION


@pytest.mark.slow
@pytest.mark.parametrize("mode,over,expected", [
    ("edit_out+fail0", {}, "failed"),
    ("edit_out+first_fail", {}, "failed"),
    ("edit_out+nosession", {}, "session_missing"),
    ("edit_out+exportfail", {}, "session_invalid"),
    ("edit_out+toolcalls", {}, "incomplete"),
    ("edit_out+exit3", {}, "failed"),
    ("edit_out+commit+stream", {}, "rejected_invariants"),
    ("edit_out+stream", {}, "rejected_scope"),
    ("edit+stream", {}, "completed"),
    ("sleep", {"stall_seconds": 1}, "stalled"),
    ("sleep", {"deadline_seconds": 2}, "timed_out"),
])
def test_native_outcome_precedence(env, mode, over, expected):
    result = run_one(env, mode, **over)
    assert result.outcome == expected
    assert (result.commit is not None) == (expected == "completed")


def test_native_executable_missing_is_unavailable(env):
    result = run_one(env, "edit", executable=str(env.tmp / "missing-opencode"))
    assert result.outcome == "unavailable" and result.session is None and Path(result.workspace).is_dir()
    assert env.events() == ["worktree"]


def test_native_scope_and_invariant_outcomes(env):
    scope = run_one(env, "edit_out", env.job("p1-1"))
    assert scope.outcome == "rejected_scope" and scope.commit is None and Path(scope.workspace).is_dir()
    assert scope.exit.reason == "worker changed a path outside its approved scope"
    assert env.journal()[-1]["outcome"] == "rejected_scope"
    commit = run_one(env, "commit", env.job("p1-2"))
    assert commit.outcome == "rejected_invariants" and commit.commit is None
    assert commit.exit.reason.startswith("native invariants:")
    hook = run_one(env, "edit+hook", env.job("p1-3"))
    assert hook.outcome == "rejected_invariants" and "hooks changed" in hook.exit.reason
    branch = run_one(env, "edit+branch", env.job("p1-4"))
    assert branch.outcome == "completed" and branch.commit is not None
    assert "unrelated-branch" in (env.state / "evidence" / "p1-4" / "refs.txt").read_text()


def test_native_implementation_without_label_or_change_fails(env):
    result = run_one(env, "edit", env.job(label=""))
    assert result.outcome == "failed" and "needs a label" in result.exit.reason and env.calls() == []
    result = run_one(env, "stream", env.job("p1-9"))
    assert result.outcome == "failed" and result.exit.reason == "implementation returned no authorized change"
    assert result.session == SESSION


def test_native_review_job_uses_scratch_snapshot_and_review_agent(env):
    result = run_one(env, "stream", env.review(read_paths=frozenset({"pkg/x.txt"})))
    assert result.outcome == "completed" and result.report == "done" and result.session == SESSION
    assert result.workspace is None and result.commit is None
    call = env.calls()[0]
    assert call["argv"][call["argv"].index("--agent") + 1] == "tld-code-reviewer"
    # was: outside the worktree root; the server sees only the shared workspace, so the snapshot is under
    # `<worktree_root>/.snapshots`, never in a run's worktree directory, and is removed after the turn (fix round 7)
    snapshots = (env.tmp / "trees" / ".snapshots").resolve()
    assert not call["dot_git"] and Path(call["cwd"]).is_relative_to(snapshots)
    assert not (env.tmp / "trees" / "run1").exists() and list(snapshots.iterdir()) == []
    assert Path(call["cwd"]).name == "project" and not Path(call["cwd"]).exists()
    assert env.events() == ["turn.start", "session", "turn.end"]


def test_native_refuses_edit_role(env):
    edit = Job(Kind.ROLE, env.base, "Write docs", "standard", frozenset({"a.txt"}),
               role=Role("tech-writer", "implement_phase", "edit"))
    result = run_one(env, "report", edit)
    assert result.outcome == "failed" and env.calls() == [] and result.workspace is None
    assert result.exit.reason == "required role is unavailable in native execution: tech-writer in edit mode"
    review = Job(Kind.ROLE, env.base, "Check docs", "standard", role=Role("tech-writer", "implement_phase", "review"))
    result = run_one(env, "report", review)
    assert result.outcome == "completed" and "AGENT-REPORT tech-writer" in result.report
    call = env.calls()[0]
    assert call["argv"][call["argv"].index("--agent") + 1] == "tld-tech-writer"
    assert call["argv"][call["argv"].index("--title") + 1] == "tld-run1-implement_phase-tech-writer-1"


def verify(env, rows, **over):
    with env.make(**over) as controller:
        return controller.verify_commands(env.base, "fast", rows)


@pytest.mark.slow
def test_native_verification_exact_commit_and_exit(env):
    (env.project / "a.txt").write_text("dirty checkout\n")  # the commit, not the checkout, is verified
    rows = verify(env, ["grep -qx before a.txt", "echo changed >> a.txt",
                        {"run": "exit 1", "expect_exit": 1}, {"run": "exit 3", "expect_exit": 1},
                        {"run": "test -f x.txt && pwd", "cwd": "pkg"}, "false"])
    states = [row.exit.state for row in rows]
    assert states == [State.COMPLETED, State.FAILED, State.COMPLETED, State.FAILED, State.COMPLETED, State.FAILED]
    assert rows[1].exit.reason == "verification changed its inputs"
    assert rows[3].exit.state == State.FAILED
    assert rows[4].cwd == "pkg" and rows[4].exit.stdout.decode().strip().endswith("/project/pkg")
    assert rows[5].command == "false" and all(row.commit == env.base for row in rows)
    with pytest.raises(InfrastructureStop) as stopped:
        verify(env, ["sleep 30"], verify_seconds=1)
    assert stopped.value.cause == "timeout"


def test_native_verification_failure_blocks(env):
    env.repo.profile["verify"]["fast"] = ["false"]
    with env.make() as controller:
        rows = controller.verify(env.base, "fast")
    assert rows and not all(row.exit.state == State.COMPLETED for row in rows)
    with env.make() as controller:
        with pytest.raises(Blocked):
            controller.verify_commands(env.base, "fast", [])


def test_native_verification_environment_scrubbed(env, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    monkeypatch.setenv("TLD_BOARD_TOKEN", "fixture-credential")
    rows = verify(env, ["env"])
    assert rows[0].exit.state == State.COMPLETED
    lines = rows[0].exit.stdout.decode().splitlines()
    assert f"PATH={env.data['verify_path']}" in lines
    assert "fixture-credential" not in rows[0].exit.stdout.decode()
    names = {line.split("=", 1)[0] for line in lines}
    assert {"HOME", "LANG", "TMPDIR", "GIT_ALLOW_PROTOCOL", "OPENSPEC_TELEMETRY", "CI"} <= names
    assert not {"GH_TOKEN", "TLD_BOARD_TOKEN"} & names


def test_native_offline_command_runs_in_tree(env, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    with env.make() as controller:
        done = controller.offline_command(tree, ["/bin/sh", "-c", "pwd > where.txt; echo $HOME"])
    assert done.state == State.COMPLETED
    assert (tree / "where.txt").read_text().strip() == str(tree.resolve())
    assert done.stdout.decode().strip() not in ("", str(tree))


def test_native_turn_stream_over_one_mib_completes(env):
    result = run_one(env, "big", env.review())
    assert result.outcome == "completed" and result.session == SESSION
    assert len(result.exit.stdout) > 2 * 1024 * 1024


def test_native_output_limit_is_an_orphan_candidate_with_its_session(env):
    result = run_one(env, "edit+big", env.job("p1-1"), output_bytes=256 * 1024)
    assert result.outcome == "output_limit" and result.commit is None and result.session == SESSION
    assert result.exit.state == State.FAILED and result.exit.reason == "worker output exceeded its byte limit"
    assert "output_limit" in native_config.POSSIBLY_ACTIVE and Path(result.workspace).is_dir()
    rows = env.journal()
    assert [row["event"] for row in rows] == ["worktree", "turn.start", "session", "turn.end"]
    assert rows[-1]["outcome"] == "output_limit" and rows[-1]["session"] == SESSION


DENIED = ["git commit -am x", "git push origin HEAD", "git stash pop", "git checkout main", "git config core.x y",
          "git worktree add ../x", "git update-ref refs/heads/x HEAD"]
# Documented residual risk 1: the deny list matches command text only, so these still pass it. A change that stops
# one of them is an improvement; update this list and the guide together.
BYPASSES = ["command git commit -am x", "/usr/bin/git commit -am x", "env git commit -am x",
            "sh -c 'git commit -am x'", "git -C /other branch x", "GIT_DIR=/other/.git git update-ref refs/heads/x HEAD",
            "git -c alias.x='!git commit -am x' x", "python3 -c \"import subprocess\"", "sh t.sh"]


def _denied(command):
    return any(fnmatch.fnmatchcase(command, pattern) for pattern in assets.IMPLEMENT_DENY)


def test_implement_deny_list_stops_only_the_literal_commands():
    assert all(_denied(command) for command in DENIED)
    assert not any(_denied(command) for command in BYPASSES)


def test_native_needs_human_sets_stop_and_is_never_delivery(env, monkeypatch):
    from tld.workers.repository import NeedsHuman
    message = "verification environment: prepare-env failed: boom"

    def stop(*args, **kwargs):
        raise NeedsHuman(message)

    with env.make() as controller:
        monkeypatch.setattr(controller, "_work", stop)
        result = controller.execute(env.job())
    assert result.stop == message and result.exit.state == State.FAILED and result.exit.reason == message
    assert result.commit is None and result.changes == () and result.outcome == "failed"
    assert env.calls() == []
    ordinary = run_one(env, "report", env.review())
    assert ordinary.stop == ""


def test_native_accept_phase_raises_the_recorded_stop():
    from tld.implementation.controller import Implementation
    from tld.workers.repository import NeedsHuman
    stub = object.__new__(Implementation)
    stub.ledger = SimpleNamespace(data={"head": "h"})
    with pytest.raises(NeedsHuman, match="verify seed: digest differs"):
        stub._accept_phase(None, None, {"base": "b", "stop": "verify seed: digest differs"})


# plan 150, section 3.3: which model answered, and whether the export is this turn's
def test_native_foreign_model_in_a_middle_message_stops_a_finished_phase_turn(env):
    result = run_one(env, "edit+foreign", env.job("p1-1"))
    assert result.outcome == "rejected_capability" and result.identity == "unverified"
    assert result.commit is None and result.changes == () and result.exit.state == State.FAILED
    assert result.stop == f"native session: the turn used a model outside local_models (cloud/big; {SESSION})"
    assert "rejected_capability" not in native_config.POSSIBLY_ACTIVE
    assert env.journal()[-1]["outcome"] == "rejected_capability"


@pytest.mark.parametrize("job", ["role", "review"])
def test_native_foreign_model_stops_a_role_and_the_final_review(env, job):
    from tld.workers.local import Job, Kind, Role
    work = (Job(Kind.ROLE, env.base, "Role", "standard", role=Role("code-reviewer", "implement_phase", "review"))
            if job == "role" else env.review())
    result = run_one(env, "report+foreign", work)
    assert result.outcome == "rejected_capability" and result.stop.endswith(f"(cloud/big; {SESSION})")
    assert result.report == "" and result.exit.state == State.FAILED


@pytest.mark.slow
def test_native_foreign_model_after_a_timed_out_turn_still_stops(env):
    result = run_one(env, "sleep+foreign", deadline_seconds=2)
    assert result.outcome == "timed_out" and result.session is None  # no session id was streamed
    # was `result.stop == ""`: a turn with no session id is unsettled, so it stops for a human (plan 150, section 3.5)
    assert result.stop == "native session: the turn may still be running (unknown)" and result.identity == "unverified"
    env.mode("first_sleep+foreign")
    with env.make(deadline_seconds=2) as controller:
        result = controller.execute(env.job("p1-2"))
    assert result.outcome == "timed_out" and result.session == SESSION and result.identity == "unverified"
    assert result.stop.endswith(f"(cloud/big; {SESSION})")


@pytest.mark.slow
@pytest.mark.parametrize("flag", ["wrongdir", "otherid"])
def test_native_export_of_another_directory_or_id_is_unverified(env, flag):
    result = run_one(env, f"edit+{flag}", env.job("p1-1"))
    assert result.outcome == "session_invalid" and result.identity == "unverified"
    # was `result.stop == ""`: an export that is not this turn's does not show it finished (plan 150, section 3.5)
    assert result.stop == f"native session: the turn may still be running ({SESSION})" and result.settled is False
    assert result.commit is None


@pytest.mark.slow
def test_native_local_models_are_verified_and_failed_export_is_unverified(env):
    done = run_one(env, "edit", env.job("p1-1"))
    assert done.outcome == "completed" and done.identity == "verified" and done.stop == ""
    assert run_one(env, "edit+exportfail", env.job("p1-2")).identity == "unverified"
    assert run_one(env, "edit+nosession", env.job("p1-3")).identity == "unverified"


def test_native_unconfirmed_export_is_never_used_for_a_stop():
    from tld.workers import opencode_run
    data = {"info": {"id": "ses_a", "location": {"directory": "/w"}}, "messages": [
        {"type": "assistant", "model": {"id": "a", "providerID": "p"}},
        {"type": "assistant", "model": {"id": "b", "providerID": "q"}},
        {"type": "assistant", "model": {"id": "a", "providerID": "p"}}, {"type": "assistant"}, {"type": "idle"}]}
    assert opencode_run.foreign_models(data, ["p/a"]) == ["q/b", "unknown"]
    assert opencode_run.foreign_models({}, ["p/a"]) == []
    assert not opencode_run.this_turn(data, "ses_b", "/w") and not opencode_run.this_turn(data, "ses_a", "/x")
    assert opencode_run.this_turn(data, "ses_a", "/w")


def test_native_export_without_assistant_messages_is_never_verified(env):
    result = run_one(env, "edit+nomessages", env.job("p1-1"))
    assert result.identity == "unverified" and result.outcome == "session_invalid" and result.commit is None
    assert opencode_run.foreign_models({"info": {"model": {"id": "big", "providerID": "cloud"}}}, [MODEL]) == ["cloud/big"]
    assert not opencode_run.shows_models({"messages": None}) and not opencode_run.shows_models({"messages": [1]})


# -- Scenario: Abnormal end before retry (plan 150, section 3.5) ---------------------------------------------

DOUBT = r"native session: the turn may still be running \(ses_[A-Za-z0-9]+\)"
# one abnormal end per typed outcome: the mode, the configuration it needs and the outcome it gives
ABNORMAL = [("failed", "edit+first_fail", {}), ("timed_out", "first_sleep", {"deadline_seconds": 2}),
            ("stalled", "first_sleep", {"stall_seconds": 1}), ("output_limit", "edit+big", {"output_bytes": 256 * 1024}),
            ("incomplete", "edit+toolcalls", {})]


def abnormal(env, outcome, mode, over, *flags):
    result = run_one(env, "+".join([mode, *flags]), env.job("p1-1"), **over)
    assert result.outcome == outcome and result.session == SESSION and result.commit is None
    return result


@pytest.mark.slow
@pytest.mark.parametrize("outcome, mode, over", ABNORMAL, ids=[row[0] for row in ABNORMAL])
def test_an_abnormal_turn_that_the_export_shows_finished_is_settled(env, outcome, mode, over):
    result = abnormal(env, outcome, mode, over)
    assert result.settled is True and result.stop == ""
    assert env.clock.waits == [] and len(env.exports()) == 1  # the export read for identity already showed it
    assert env.journal()[-1]["outcome"] == outcome
    assert (env.state / "supervision" / "p1-1.json").is_file()
    assert json.loads((env.state / "supervision" / "p1-1.json").read_text())["settled"] is True


@pytest.mark.slow
@pytest.mark.parametrize("outcome, mode, over", ABNORMAL, ids=[row[0] for row in ABNORMAL])
def test_an_abnormal_turn_that_never_settles_stops_for_a_human_after_30_seconds(env, outcome, mode, over):
    result = abnormal(env, outcome, mode, over, "exportopen")
    assert result.settled is False and result.exit.state != State.COMPLETED
    assert result.stop.startswith("native session: the turn may still be running (" + SESSION + ")")
    assert env.clock.waits == [2] * 15 and env.clock.now == 1030.0  # 30 s of the fake clock, not one more
    assert len(env.exports()) == 1 + 16  # identity, then a poll every 2 s
    # the cause stays visible: an outcome in POSSIBLY_ACTIVE is kept, and the journal ends the turn after the wait
    assert result.outcome == outcome and env.journal()[-1]["outcome"] == outcome
    assert env.events() == ["worktree", "turn.start", "session", "turn.end"]


@pytest.mark.slow
@pytest.mark.parametrize("flag", ["exportunknown", "exportidlebusy", "exportopen", "wrongdir", "otherid", "exportfail"])
def test_an_export_that_does_not_show_the_turn_finished_is_not_settled(env, flag):
    result = abnormal(env, "failed", "edit+first_fail", {}, flag)
    assert result.settled is False and result.stop.startswith("native session: the turn may still be running")
    assert sum(env.clock.waits) == 30


def test_a_turn_that_settles_while_polled_is_settled(env):
    result = abnormal(env, "failed", "edit+first_fail", {}, "exportlate")
    assert result.settled is True and result.stop == ""
    assert env.clock.waits == [2, 2] and len(env.exports()) == 4


@pytest.mark.slow
def test_a_failed_export_and_a_late_one_stop_at_the_same_30_seconds(env):
    # the export fails every time: nothing is shown, the wait is the same
    result = run_one(env, "edit+first_fail+exportfail", env.job("p1-1"))
    assert result.outcome == "failed" and result.settled is False and result.session == SESSION
    assert result.stop == "native session: the turn may still be running (" + SESSION + ")"
    assert sum(env.clock.waits) == 30 and set(env.clock.waits) == {2}


def test_a_turn_without_a_session_id_is_unsettled_and_never_polled(env):
    result = run_one(env, "fail0", env.job("p1-1"))
    assert result.outcome == "failed" and result.session is None
    assert result.settled is False and result.stop == "native session: the turn may still be running (unknown)"
    assert env.clock.waits == [] and env.exports() == []


@pytest.mark.slow
@pytest.mark.parametrize("outcome, mode, over", [("timed_out", "sleep", {"deadline_seconds": 2}),
                                                  ("session_missing", "edit+nosession", {})])
def test_an_abnormal_turn_with_no_session_in_its_output_is_unsettled(env, outcome, mode, over):
    result = run_one(env, mode, env.job("p1-1"), **over)
    assert result.outcome == outcome and result.settled is False and result.stop.endswith("(unknown)")
    assert env.clock.waits == [] and env.exports() == []


def cancelled(env, *flags):
    env.mode("+".join(["first_sleep", *flags]))
    with env.make() as controller:
        handle = controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        time.sleep(0.5)
        handle.cancel()
        return handle.result()


def test_a_cancelled_turn_keeps_its_outcome_and_is_settled_when_its_export_shows_it(env):
    result = cancelled(env, "exportinterrupted")  # the captured export of a client ended by SIGINT
    assert result.outcome == "cancelled" and result.session == SESSION and result.exit.state == State.CANCELLED
    assert result.settled is True and result.stop == ""
    assert env.journal()[-1]["outcome"] == "cancelled" and env.clock.waits == []


def test_a_cancelled_turn_keeps_its_outcome_and_is_unsettled_when_its_export_shows_no_end(env):
    result = cancelled(env, "exportopen")  # the captured export of a client killed with SIGKILL alone
    assert result.outcome == "cancelled" and result.exit.state == State.CANCELLED and result.session == SESSION
    assert result.settled is False and result.stop.startswith("native session: the turn may still be running (")
    assert env.clock.waits == []  # a cancel ends the wait at once: one sample, no polling
    assert len(env.exports()) == 2  # the identity export and that one sample
    assert env.journal()[-1]["outcome"] == "cancelled"


def test_a_cancelled_turn_without_a_session_is_unsettled(env):
    env.mode("sleep")
    with env.make() as controller:
        handle = controller.start(env.job("p1-1"))
        assert wait_for(lambda: (env.tmp / "ready").exists())
        handle.cancel()
        result = handle.result()
    assert result.outcome == "cancelled" and result.settled is False and result.stop.endswith("(unknown)")


def test_a_turn_that_ended_well_is_not_polled(env):
    result = run_one(env, "edit", env.job("p1-1"))
    assert result.outcome == "completed" and result.settled is True and result.stop == ""
    assert env.clock.waits == [] and len(env.exports()) == 1


def test_a_review_turn_is_not_a_settled_check(env):
    result = run_one(env, "toolcalls+exportopen", env.review())
    assert result.outcome == "incomplete" and result.settled is True and result.stop == ""
    assert env.clock.waits == []


@pytest.mark.parametrize("cause", ["no_progress", "limit_exceeded", "capability_violation", "compaction_failed"])
def test_a_stop_cause_that_is_not_shown_finished_becomes_unsettled(env, cause):
    from threading import Event
    from tld.workers.native import _Attempt
    env.mode("exportopen")
    with env.make() as controller:
        at, run = _Attempt(), SimpleNamespace(cancel=Event())
        at.started, at.typed, at.session, at.path = True, cause, SESSION, env.tmp
        controller._settle(env.job("p1-1"), run, at)
        assert at.settled is False and at.typed == "unsettled" and at.cause == cause
        assert "unsettled" in native_config.POSSIBLY_ACTIVE and at.stop.startswith("native session: the turn may")
        again = _Attempt()
        again.started, again.typed, again.session, again.path = True, cause, SESSION, env.tmp
        env.mode("edit")  # an export that shows it finished
        controller._settle(env.job("p1-2"), run, again)
        assert again.settled is True and again.typed == cause and again.cause == "" and again.stop == ""


def test_a_controller_interrupted_while_polling_leaves_an_open_turn(env):
    def interrupt(cancel, seconds):
        raise KeyboardInterrupt

    env.mode("edit+first_fail+exportopen")
    with env.make() as controller:
        controller._settle_sleep = interrupt
        with pytest.raises(KeyboardInterrupt):
            controller.execute(env.job("p1-1"))
    assert env.events() == ["worktree", "turn.start", "session"]  # no turn.end: the turn is open for the resume


# -- Scenario: Independent cancellation -----------------------------------------------------------------------


def test_two_workers_one_cancelled_while_the_other_is_blocked_the_other_completes_with_its_own_commit(env):
    env.mode("sleep@p1-1+hold@p1-2+editx@p1-2")
    one = env.job("p1-1")
    two = Job(Kind.IMPLEMENT, env.base, "Edit x", "standard", frozenset({"pkg/x.txt"}), label="p1-2")
    with env.make(parallelism=2, max_parallel=2) as controller:
        first, second = controller.start(one), controller.start(two)
        assert wait_for(lambda: (env.tmp / "ready-p1-1").exists() and (env.tmp / "held-p1-2").exists())
        first.cancel()  # the first worker is cancelled while the second is blocked in its turn
        cancelled_result = first.result()
        assert cancelled_result.outcome == "cancelled" and cancelled_result.commit is None
        assert second.events[-1].state == State.RUNNING  # still blocked: nothing of the cancel reached it
        (env.tmp / "release-p1-2").write_text("1")
        done = second.result()
    assert done.outcome == "completed" and done.exit.state == State.COMPLETED and done.settled is True
    assert [change.path for change in done.changes] == ["pkg/x.txt"] and done.commit
    assert git(env.project, "diff", "--name-only", env.base, done.commit).splitlines() == ["pkg/x.txt"]
    assert git(env.project, "show", f"{done.commit}:pkg/x.txt") == "after"
    assert done.workspace != cancelled_result.workspace
    ended = {row["task"]: row["outcome"] for row in env.journal() if row["event"] == "turn.end"}
    assert ended == {"p1-1": "cancelled", "p1-2": "completed"}
