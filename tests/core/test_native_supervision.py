"""Live records of a native implementation turn (plan 150, section 3.6): the monitor behind `process.run(watch=...)`.

A scripted fake `opencode` prints the recorded run events with extra tool events in between, in one write or
several, with or without a final newline, and can swap an edit path for a symlink and back.
"""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import ROOT
from tld.workers import native, native_config, progress
from tld.workers.local import Job, Kind
from tld.workers.native import NativeController
from tld.workers.native_config import NativeConfig
from tld.workers.repository import Blocked, Repository

FIXTURE = ROOT / "tests" / "fixtures" / "opencode-native" / "run-events.jsonl"
EXPORT = ROOT / "tests" / "fixtures" / "opencode-native" / "session-export.json"
SERVER = "http://127.0.0.1:4096"
MODEL = "bifrost/local-coder"
CHECK = "grep -q after a.txt"

# The script file `script.json` of one run: `events` (printed after the first recorded event), `late` (printed with
# the last recorded event, the stop step), `oneshot` (everything in one write), `newline` (end the output with a
# newline), `edit` (write a.txt), `swap` (a.txt is a symlink to outside; `"wait"`: until the controller digested the
# link, then the file is put back before `late` is printed), `await_snapshot` (wait for the start snapshot, which the
# controller writes after it started this process).
FAKE = r'''#!PYTHON
import json, os, sys, time
HERE = HERE_DIR
export = json.load(open(EXPORT_FILE))
SID = export["info"]["id"]
if sys.argv[1] == "session":
    export["info"]["location"]["directory"] = os.getcwd()
    if os.path.exists(os.path.join(HERE, "unsettled")):  # the export never shows an idle message
        export["messages"] = export["messages"][:-1]
    if os.path.exists(os.path.join(HERE, "compactions")):  # completed compaction messages, as the export of probe mb1 has
        for n in range(int(open(os.path.join(HERE, "compactions")).read())):
            export["messages"].insert(1, {"type": "compaction", "id": "msg_c%d" % n, "status": "completed", "reason": "auto"})
    if os.path.exists(os.path.join(HERE, "foreign")):  # a middle assistant message answered by another model
        export["messages"][1]["model"] = {"id": "big", "providerID": "cloud", "variant": "default"}
    if os.path.exists(os.path.join(HERE, "exportforbidden")):  # a completed tool part the stdout never showed
        export["messages"][1].setdefault("content", []).append({"type": "tool", "id": "call_x", "name": open(
            os.path.join(HERE, "exportforbidden")).read(), "state": {"status": "completed", "input": {}}})
    json.dump(export, sys.stdout)
    sys.exit(0)
script = json.load(open(os.path.join(HERE, "script.json")))
label = os.path.basename(os.getcwd())
snapshot = os.path.join(HERE, "state", "supervision", label + ".json")
if script.get("await_snapshot"):
    for _ in range(2000):
        if os.path.exists(snapshot):
            break
        time.sleep(0.01)
if os.path.exists(snapshot):  # what the controller wrote before this turn printed anything
    open(os.path.join(HERE, "at-start.json"), "w").write(open(snapshot).read())
lines = open(FIXTURE_FILE).read().splitlines(True)
if script.get("edit"):
    open("a.txt", "w").write("after\n")
if script.get("swap"):
    os.rename("a.txt", "aside.txt")
    os.symlink("/etc/hostname", "a.txt")


def render(events):
    return "".join((e if isinstance(e, str) else json.dumps(e)) + "\n" for e in events)


first = lines[0] + render(script["events"])
last = render(script.get("late", ())) + (lines[-1] if script.get("newline", True) else lines[-1].rstrip("\n"))
if script.get("oneshot"):
    sys.stdout.write(first + last)
    sys.stdout.flush()
else:
    sys.stdout.write(first)
    sys.stdout.flush()
    if script.get("swap") == "wait":  # until the controller has digested the link, then put the file back
        for _ in range(2000):
            if os.path.exists(os.path.join(HERE, "seen-link")):
                break
            time.sleep(0.01)
        os.remove("a.txt")  # the file is back before the stop step is printed: the controller cannot read the link then
        os.rename("aside.txt", "a.txt")
    sys.stdout.write(last)
    sys.stdout.flush()
'''


def git(where, *args):
    return subprocess.check_output(["git", "-C", str(where), *args], text=True).strip()


def tool(name, *, status="completed", exit=None, output="", ident="1", **input_):
    state = {"status": status, "input": input_, "output": output}
    if exit is not None:
        state["metadata"] = {"metadata": {"exit": exit}}
    return {"type": "tool_use", "sessionID": "ses_d681ff110ffeSYpk0RVZ3q0wdv",
            "part": {"partID": f"prt_{name}{ident}", "type": "tool", "tool": name, "state": state}}


def shell(command, exit=0):
    return tool("shell", command=command, exit=exit)


@pytest.fixture
def env(tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Fixture")
    git(project, "config", "user.email", "fixture@example.invalid")
    (project / "a.txt").write_text("before\n")
    (project / "pkg").mkdir()
    (project / "pkg" / "x.txt").write_text("before\n")
    git(project, "add", ".")
    git(project, "commit", "-qm", "base")
    base = git(project, "rev-parse", "HEAD")
    exe = tmp_path / "opencode"
    exe.write_text(FAKE.replace("PYTHON", sys.executable).replace("HERE_DIR", repr(str(tmp_path)))
                   .replace("FIXTURE_FILE", repr(str(FIXTURE))).replace("EXPORT_FILE", repr(str(EXPORT))))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state"
    state.mkdir()
    data = dict(version=1, server=SERVER, executable=str(exe), opencode_version="2.6.4",
                models={level: MODEL for level in ("fast", "standard", "strong")}, local_models=(MODEL,),
                agents={"implement": "tld-implementer", "review": "tld-code-reviewer"},
                worktree_root=tmp_path / "trees", assets_dir=tmp_path / "assets",
                verify_path="/usr/local/bin:/usr/bin:/bin", deadline_seconds=30, stall_seconds=30,
                verify_seconds=30, output_bytes=16 * 1024 * 1024, max_parallel=1, dir_flag=False,
                runner=ROOT / "tests" / "fixtures" / "opencode-native" / "runner")
    repo = Repository(project, {})
    counter = iter(range(1, 100))
    ns = SimpleNamespace(tmp=tmp_path, project=project, base=base, state=state, repo=repo, data=data)
    ns.script = lambda events=(), **over: (tmp_path / "script.json").write_text(
        json.dumps({"events": list(events), "edit": True, **over}))
    ns.run = lambda job=None, supervision=None, **kw: run(ns, job or ns.job(**kw), supervision)
    ns.job = lambda **kw: Job(Kind.IMPLEMENT, base, "Edit a.txt", "standard", frozenset({"a.txt"}),
                              label=f"p1-{next(counter)}", **kw)
    ns.snapshot = lambda label: json.loads((state / "supervision" / f"{label}.json").read_text())
    ns.journal = lambda: native_config.read(state / "native-journal.jsonl")
    return ns


def run(env, job, supervision):
    data = {**env.data, "supervision": None if supervision is None else progress.Limits(**supervision)}
    config = NativeConfig(**{**data, "executable": Path(data["executable"])})
    with NativeController(env.repo, config, state=env.state, run_id="run1", parallelism=1, feature="feature") as c:
        return c.execute(job)


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_forbidden_tool_and_a_foreign_model_in_one_turn_keep_both_reasons(env, cancelled):
    from tld.workers.native import _Attempt
    at = _Attempt()
    at.stop = "native session: the turn used a model outside local_models (cloud/big; ses_a)"
    at.provisional = False  # what `_identify` leaves behind
    at.session = "ses_a"
    from tld.workers.process import Exit, State
    out = NativeController._violation(NativeController.__new__(NativeController), at,
                                      Exit(State.CANCELLED if cancelled else State.COMPLETED), cancelled)
    assert "cloud/big" in at.stop and "forbidden action" in at.stop
    assert out.state == (State.CANCELLED if cancelled else State.FAILED)


def violation(result):
    assert result.outcome == "capability_violation" and result.exit.state.value == "failed"
    assert result.commit is None and result.changes == () and result.report == ""
    assert result.stop.startswith("native session: the turn completed a forbidden action (")


# -- Scenario: Forbidden completed action ---------------------------------------------------------------------


@pytest.mark.parametrize("newline", [True, False])
@pytest.mark.parametrize("supervision", [None, {}, {"repeat_reads": 3}], ids=["no-key", "empty", "limits"])
def test_forbidden_completed_action_in_one_write_before_exit_0(env, newline, supervision):
    """A forbidden tool and the stop step arrive in one write and the client exits 0: still no proposal."""
    env.script(late=[tool("webfetch", url="http://example.invalid")], oneshot=True, newline=newline)
    result = env.run(supervision=supervision)
    violation(result)
    assert "webfetch: forbidden tool completed" in result.stop and result.session
    snapshot = env.snapshot(result.job.label)
    assert snapshot["violation"] == {"tool": "webfetch", "why": "forbidden tool completed"}
    assert snapshot["outcome"] == "capability_violation" and snapshot["stage"] == "end"
    assert snapshot["would_stop"] and snapshot["rule"] == "capability"
    events = [(row["event"], row.get("outcome")) for row in env.journal()]
    assert ("turn.end", "capability_violation") in events and events.count(("supervision", "capability")) == 1


@pytest.mark.parametrize("name", ["webfetch", "mcp_lookup"])
def test_forbidden_completed_tool_only_in_the_export_still_stops(env, name):
    """The stdout never showed the tool (a rule stop or a kill cut it): the export of the turn still does."""
    (env.tmp / "exportforbidden").write_text(name)
    env.script()
    result = env.run()
    violation(result)
    assert f"{name}:" in result.stop


@pytest.mark.parametrize("newline", [True, False])
@pytest.mark.parametrize("event", [
    tool("task", description="x"), tool("subagent"), tool("websearch", query="x"),
    tool("edit", filePath="/etc/hostname"), tool("write", filePath="../outside.txt"),
    tool("edit", filePath="a.txt/../../escape"), tool("EDIT", filePath="/etc/hostname"),
], ids=["task", "subagent", "websearch", "edit-absolute", "write-dotdot", "edit-dotdot-in-file", "edit-uppercase"])
def test_forbidden_completed_action_subagent_and_edit_outside_the_worktree(env, newline, event):
    env.script(late=[event], oneshot=True, newline=newline)
    violation(env.run())


@pytest.mark.parametrize("newline", [True, False])
def test_forbidden_completed_action_after_a_swap_to_a_symlink_and_back(env, newline, monkeypatch):
    """The edit path is a link while the first events are digested and a file again when the stop arrives."""
    real = NativeController._digest

    def watching(cwd, paths):
        inner = real(cwd, paths)

        def digest():
            linked = os.path.islink(os.path.join(cwd, "a.txt"))
            value = inner()
            if linked:  # the marker only after the digest read the link: the fake CLI puts the file back on it
                (env.tmp / "seen-link").write_text("1")
            return value

        return digest

    monkeypatch.setattr(NativeController, "_digest", staticmethod(watching))
    env.script([shell("echo while a link")], late=[tool("webfetch", url="http://example.invalid")],
               swap="wait", newline=newline)
    result = env.run()
    violation(result)
    assert (env.tmp / "seen-link").exists()  # the controller digested the link, and did not follow it
    snapshot = env.snapshot(result.job.label)
    assert snapshot["counters"]["digest_errors"] == 0
    assert snapshot["measures"]["modification"] >= 2  # file, link, file again: each a state not seen before
    assert (Path(result.workspace) / "a.txt").read_text() == "after\n"
    assert not (Path(result.workspace) / "a.txt").is_symlink()


def test_forbidden_completed_action_write_through_a_link_that_points_out(env):
    env.script([tool("write", filePath="a.txt", content="x")], swap=True)
    result = env.run()
    violation(result)
    assert "write outside the worktree" in result.stop  # the path text is inside, the link behind it is not


def test_forbidden_completed_action_writes_inside_and_denied_calls_do_not_stop(env):
    env.script([tool("edit", filePath="a.txt"), tool("write", filePath="pkg/x.txt", ident="2"),
                tool("webfetch", status="error", ident="3"), tool("task", status="error", ident="4"),
                {"type": "something-new", "part": {}}], oneshot=True)
    result = env.run()
    assert result.outcome == "completed" and result.commit and result.stop == ""
    snapshot = env.snapshot(result.job.label)
    assert snapshot["violation"] is None and not snapshot["would_stop"]
    assert [row["tool"] for row in snapshot["denied"]] == ["webfetch", "task"]
    assert not [row for row in env.journal() if row["event"] == "supervision"]


def test_forbidden_completed_action_leaves_no_commit_and_keeps_the_worktree(env):
    env.script(late=[tool("websearch", query="x")], oneshot=True)
    result = env.run()
    violation(result)
    assert result.session and Path(result.workspace).is_dir()
    assert git(env.project, "rev-parse", "HEAD") == env.base


# -- record mode ------------------------------------------------------------------------------------------------


def test_record_mode_writes_would_stop_and_completes(env):
    env.script([tool("read", filePath="a.txt", output="x", ident=str(n)) for n in (1, 2, 3)])
    result = env.run(supervision={"repeat_reads": 1, "phase_max_requests": 1})
    # three identical reads (the ident differs, the input does not): one rule fired, the turn went on
    assert result.outcome == "completed" and result.commit and result.stop == ""
    snapshot = env.snapshot(result.job.label)
    assert snapshot["mode"] == "record" and snapshot["would_stop"] is True and snapshot["rule"] == "repeated_read"
    assert {row["rule"] for row in snapshot["fired"]} == {"repeated_read"}
    assert snapshot["stop"] == ""  # the monitor stopped nothing
    assert snapshot["counters"]["calls"] == {"read": 3}
    rows = [(row["phase"], row["outcome"]) for row in env.journal() if row["event"] == "supervision"]
    assert rows == [("rule", "repeated_read")]


def test_record_mode_names_every_rule_and_checkpoint_that_fired(env):
    env.script([tool("read", filePath="a.txt", output="x", ident=str(n)) for n in (1, 2)])
    result = env.run(supervision={"repeat_reads": 1, "inspect_requests": 1, "phase_max_requests": 1})
    assert result.outcome == "completed" and result.commit
    # one step_finish only: requests 1 is not above the limit of 1, so only the read rule fired
    snapshot = env.snapshot(result.job.label)
    assert [row["rule"] for row in snapshot["fired"]] == ["repeated_read"] and snapshot["checkpoints"] == []
    result = env.run(supervision={"phase_max_requests": 1, "inspect_requests": 1})
    assert not env.snapshot(result.job.label)["would_stop"]


def test_record_mode_still_stops_only_for_a_capability_violation(env):
    """In `record` mode a configured limit is only recorded, and a forbidden action still stops the turn."""
    env.script([tool("read", filePath="a.txt", output="x", ident=str(n)) for n in range(4)])
    result = env.run(supervision={"mode": "record", "repeat_reads": 1})
    assert result.outcome == "completed" and result.commit
    snapshot = env.snapshot(result.job.label)
    assert snapshot["would_stop"] and snapshot["mode"] == "record" and snapshot["configured_mode"] == "record"
    env.script([tool("read", filePath="a.txt", output="x")], late=[tool("webfetch", ident="2")], oneshot=True)
    violation(env.run(supervision={"mode": "record", "repeat_reads": 1}))


# -- enforce mode (plan 150, section 3.6) -------------------------------------------------------------------------

STEP = {"type": "step_finish", "part": {"reason": "tool-calls", "tokens": {"input": 10, "output": 5,
                                                                          "cache": {"read": 0}}}}
WINDOW = {"mode": "enforce", "no_progress_requests": 2, "no_progress_seconds": 0}
SLOW = [STEP, STEP, shell("true")]  # three requests with the fixture's last step, one completed call between


def stopped(result, outcome, rule):
    """A turn stopped by a rule of `enforce` mode: typed, no proposal, and nothing to ask a human."""
    assert result.outcome == outcome and result.exit.state.value == "failed"
    assert result.commit is None and result.changes == () and result.report == ""
    assert result.stop == "" and result.settled is True  # the server showed it finished: one retry is allowed
    assert result.exit.reason == f"native supervision: rule {rule} stopped the turn ({outcome})"


def test_a_nonproductive_worker_is_stopped_and_a_productive_slow_one_is_not(env):
    """The same events and limits: only the digests of the edit paths differ."""
    env.script(SLOW, edit=False)
    result = env.run(supervision=WINDOW)
    stopped(result, "no_progress", "no_progress")
    snapshot = env.snapshot(result.job.label)
    assert snapshot["mode"] == "enforce" and snapshot["stop"] == "no_progress" and snapshot["stop_rule"] == "no_progress"
    assert snapshot["measures"] == {"discovery": 0, "modification": 0, "verified": 0} and snapshot["outcome"] == "no_progress"
    assert snapshot["limits"]["no_progress_requests"] == 2  # the counters and the limits are recorded
    assert snapshot["fired"][0]["requests"] == 3 and snapshot["would_stop"]
    assert ("supervision", "no_progress") in [(r["event"], r["outcome"]) for r in env.journal() if r["phase"] == "rule"]
    assert [r["outcome"] for r in env.journal() if r["event"] == "turn.end"] == ["no_progress"]
    env.script(SLOW, edit=True)
    result = env.run(supervision=WINDOW)
    assert result.outcome == "completed" and result.commit and result.stop == ""
    snapshot = env.snapshot(result.job.label)
    assert snapshot["measures"]["modification"] == 1 and not snapshot["would_stop"] and snapshot["stop"] == ""


def test_a_read_loop_is_stopped(env):
    env.script([tool("read", filePath="pkg/x.txt", output="x", ident=str(n)) for n in range(4)])
    result = env.run(supervision={"mode": "enforce", "repeat_reads": 2})
    stopped(result, "no_progress", "repeated_read")
    assert env.snapshot(result.job.label)["rule"] == "repeated_read"


def test_a_repeated_failure_is_stopped_across_edits(env):
    """Three runs of one failing command, with a file edit before them: the edit does not reset the failure count."""
    env.script([shell("pytest -q", exit=1)] * 3)
    result = env.run(supervision={"mode": "enforce", "repeat_failures": 2})
    stopped(result, "no_progress", "repeated_failure")
    snapshot = env.snapshot(result.job.label)
    assert snapshot["measures"]["modification"] == 1  # the edit was progress, and did not hide the repetition
    assert snapshot["rule"] == "repeated_failure"


def test_a_phase_budget_stops_the_turn_with_limit_exceeded(env):
    env.script([STEP])
    result = env.run(supervision={"mode": "enforce", "phase_max_requests": 1})
    stopped(result, "limit_exceeded", "phase_max_requests")
    assert env.snapshot(result.job.label)["usage"]["requests"] == 2


def test_the_budget_of_earlier_attempts_is_added_to_this_turn(env):
    """`Job.used` goes to the monitor: the turn stops when earlier use plus its own crosses the budget."""
    env.script([STEP])  # two requests with the fixture's last step
    result = env.run(used=(("requests", 2),), supervision={"mode": "enforce", "phase_max_requests": 3})
    stopped(result, "limit_exceeded", "phase_max_requests")  # 2 earlier + 2 > 3
    snapshot = env.snapshot(result.job.label)
    assert snapshot["used"]["requests"] == 2 and snapshot["usage"]["requests"] == 4
    assert snapshot["own"]["requests"] == 2  # what the next attempt adds to its own `used`
    start = json.loads((env.tmp / "at-start.json").read_text())
    assert start["own"]["requests"] == 0 and start["own"]["output_tokens"] == 0 and start["used"] == {"requests": 2}
    result = env.run(used=(("requests", 1),), supervision={"mode": "enforce", "phase_max_requests": 3})
    assert result.outcome == "completed" and result.commit  # 1 earlier + 2 = 3, not above the budget


@pytest.mark.slow
def test_a_stopped_turn_that_is_not_shown_finished_is_unsettled_and_stops_for_a_human(env, settle):
    (env.tmp / "unsettled").write_text("1")
    env.script(SLOW, edit=False)
    result = env.run(supervision=WINDOW)
    assert result.outcome == "unsettled" and result.settled is False and result.commit is None
    assert result.stop == f"native session: the turn may still be running ({result.session})"
    assert env.snapshot(result.job.label)["cause"] == "no_progress"


def test_an_edit_tool_write_outside_the_worktree_stops_in_enforce_mode(env):
    env.script(late=[tool("edit", filePath="/etc/hostname")], oneshot=True)
    result = env.run(supervision={"mode": "enforce", "repeat_reads": 1})
    violation(result)
    assert "write outside the worktree" in result.stop


@pytest.mark.parametrize("mode, seconds, expected", [("enforce", 100, 30), ("enforce", 110, 20), ("enforce", 129.5, 1),
                                                     ("record", 110, 30)])
def test_the_turn_deadline_is_shortened_to_the_time_left_in_enforce_mode(mode, seconds, expected):
    config = SimpleNamespace(deadline_seconds=30, supervision=progress.Limits(mode=mode, phase_max_seconds=130))
    controller = SimpleNamespace(config=config)
    job = Job(Kind.IMPLEMENT, "x", "t", "standard", used=(("seconds", seconds),))
    assert NativeController._deadline(controller, job) == expected
    assert NativeController._deadline(controller, Job(Kind.REVIEW, "x", "t", "standard")) == 30  # not an implementation
    config.supervision = progress.Limits(mode="enforce")  # no time budget
    assert NativeController._deadline(controller, job) == 30
    config.supervision = None
    assert NativeController._deadline(controller, job) == 30


def test_the_preflight_records_the_supervision_limits_so_that_other_limits_refuse_a_resume(env, monkeypatch):
    from tld.workers import native_preflight
    import tld
    monkeypatch.setattr(native_preflight, "_assets", lambda config: tld.__version__)
    monkeypatch.setattr(native_preflight, "_opencode", lambda config: config.opencode_version)
    monkeypatch.setattr(native_preflight, "_server", lambda config: None)

    def facts(limits):
        config = NativeConfig(**{**env.data, "executable": Path(env.data["executable"]), "supervision": limits})
        return native_preflight.check(config, env.project)

    assert "supervision" not in facts(None)  # without the key the facts are what they were
    first = facts(progress.Limits(mode="enforce", phase_max_requests=300))["supervision"]
    assert first["mode"] == "enforce" and first["phase_max_requests"] == 300 and first["phase_max_seconds"] is None
    assert facts(progress.Limits(mode="enforce", phase_max_requests=301))["supervision"] != first
    assert facts(progress.Limits(mode="record", phase_max_requests=300))["supervision"] != first


def test_snapshots_exist_at_turn_start_and_end(env):
    env.script([shell("true")], await_snapshot=True)
    result = env.run()
    start = json.loads((env.tmp / "at-start.json").read_text())  # copied by the fake before it printed anything
    assert start["stage"] == "start" and start["outcome"] == "" and start["counters"]["requests"] == 0
    assert start["session"] is None and start["label"] == result.job.label and start["v"] == 1
    end = env.snapshot(result.job.label)
    assert end["stage"] == "end" and end["outcome"] == "completed" and end["session"] == result.session
    assert end["identity"] == "verified" and end["counters"]["completed_calls"] == 1
    assert end["usage"]["requests"] == 1  # the one step_finish the fake prints
    assert stat.S_IMODE((env.state / "supervision" / f"{result.job.label}.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((env.state / "supervision").stat().st_mode) == 0o700
    assert not [row for row in env.journal() if row["event"] == "supervision"]  # nothing fired: no journal event


def test_a_checkpoint_is_journaled_and_printed_when_it_fires_not_at_turn_end(env, capsys):
    env.script([shell("true")])
    result = env.run(supervision={"inspect_requests": 0})
    assert result.outcome == "completed" and result.commit  # a checkpoint never stops a turn
    rows = env.journal()
    names = [row["event"] for row in rows]
    fired = [i for i, row in enumerate(rows) if row["event"] == "supervision"]
    assert [(rows[i]["phase"], rows[i]["outcome"]) for i in fired] == [("checkpoint", "inspect")]  # once, not again at the end
    assert fired[0] < names.index("session") < names.index("turn.end")  # written while the stream was read
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 1 and err[0].startswith("tld: native checkpoint inspect:requests of p1-")
    assert "the turn goes on" in err[0] and "grep" not in err[0] and "a.txt" not in err[0]
    assert [c["name"] for c in env.snapshot(result.job.label)["checkpoints"]] == ["inspect"]


def test_a_checkpoint_whose_journal_write_failed_is_journalled_at_turn_end(env, monkeypatch, capsys):
    env.script([shell("true")])
    real, calls = native_config.append, []

    def append(path, record):
        if record.get("phase") == "checkpoint" and not calls:
            calls.append(record)
            raise Blocked("journal: write failed")
        return real(path, record)

    monkeypatch.setattr(native_config, "append", append)
    result = env.run(supervision={"inspect_requests": 0})
    assert calls and result.outcome == "completed"
    assert [(r["phase"], r["outcome"]) for r in env.journal() if r["event"] == "supervision"] == [("checkpoint", "inspect")]
    assert capsys.readouterr().err.count("native checkpoint inspect:requests") == 1  # told either way


def test_a_checkpoint_line_is_one_write_under_the_controller_lock(env, monkeypatch):
    env.script([shell("true")])
    writes = []

    class Stream:
        def write(self, text):
            writes.append(text)

        def flush(self):
            pass

    monkeypatch.setattr(native.sys, "stderr", Stream())
    env.run(supervision={"inspect_requests": 0})
    lines = [w for w in writes if "native checkpoint" in w]
    assert len(lines) == 1 and lines[0].startswith("tld: native checkpoint inspect:requests") and lines[0].endswith("\n")
    assert lines[0].count("\n") == 1


def test_one_helper_names_a_checkpoint():
    assert native._checkpoint_key({"name": "inspect", "reason": "compactions"}) == "inspect:compactions"
    assert native._checkpoint_key({"name": "assess"}) == "assess"
    assert native._checkpoint_key({"name": "assess", "reason": ""}) == "assess"


def test_compactions_of_the_export_are_counted_at_turn_end_and_fire_the_checkpoint(env, capsys):
    (env.tmp / "compactions").write_text("2")
    env.script([shell("true")])
    result = env.run(supervision={"inspect_compactions": 1})
    assert result.outcome == "completed" and result.commit
    snapshot = env.snapshot(result.job.label)
    assert snapshot["counters"]["compactions"] == 2
    assert [(c["name"], c["reason"]) for c in snapshot["checkpoints"]] == [("inspect", "compactions")]
    assert [(r["phase"], r["outcome"]) for r in env.journal() if r["event"] == "supervision"] == [("checkpoint", "inspect")]
    err = capsys.readouterr().err
    assert err.count("native checkpoint inspect:compactions") == 1
    line = next(row for row in err.splitlines() if "native checkpoint inspect:compactions" in row)
    assert "judged at turn end, the turn has ended" in line and "the turn goes on" not in line


def test_snapshot_is_refreshed_while_the_turn_runs(env, monkeypatch):
    env.script([shell("true")])
    monkeypatch.setattr(native, "SNAPSHOT_SECONDS", 0)  # every call of watch is due
    stages = []
    original = NativeController._snapshot

    def spy(self, job, at, stage):
        stages.append(stage)
        original(self, job, at, stage)

    monkeypatch.setattr(NativeController, "_snapshot", spy)
    env.run()
    assert stages[0] == "start" and stages[-1] == "end" and "running" in stages


def test_a_failing_snapshot_never_ends_a_turn(env):
    (env.state / "supervision").symlink_to(env.tmp)  # the directory is a link: refused
    env.script([shell("true")])
    result = env.run()
    assert result.outcome == "completed" and result.commit
    assert not (env.tmp / f"{result.job.label}.json").exists() and not (env.tmp / f".{result.job.label}.tmp").exists()


def test_a_baseline_check_counts_once_as_verified(env):
    """`Job.checks` and `Job.baseline` reach the monitor: a check that failed on the base and passes now counts."""
    env.script([shell(CHECK, exit=1), shell(CHECK, exit=0), shell(CHECK, exit=0)])
    result = env.run(checks=(CHECK,), baseline=((CHECK, 1),))
    assert env.snapshot(result.job.label)["measures"]["verified"] == 1
    env.script([shell(CHECK, exit=0)])
    result = env.run(checks=(CHECK,), baseline=((CHECK, 0),))  # it passed on the base: no progress
    assert env.snapshot(result.job.label)["measures"]["verified"] == 0
    result = env.run(checks=(CHECK,), baseline=((CHECK, "unknown"),))
    assert env.snapshot(result.job.label)["measures"]["verified"] == 0
    result = env.run(checks=(CHECK,))
    assert env.snapshot(result.job.label)["measures"]["verified"] == 0 and env.snapshot(result.job.label)["unverified"]


def test_modification_is_counted_from_the_edit_path_digest(env):
    env.script([shell("true")])
    result = env.run()
    assert env.snapshot(result.job.label)["measures"]["modification"] >= 1
    env.script([shell("true")], edit=False)
    result = env.run(supervision={})
    assert env.snapshot(result.job.label)["measures"]["modification"] == 0


# -- an exception from watch ------------------------------------------------------------------------------------


def test_an_exception_from_watch_is_recorded_and_ends_nothing(env, monkeypatch):
    env.script([shell("true")])
    real = progress.Monitor.feed
    seen = []

    def broken(self, chunk):
        seen.append(chunk)
        if len(seen) == 1:
            raise RuntimeError("monitor bug")
        return real(self, chunk)

    monkeypatch.setattr(progress.Monitor, "feed", broken)
    result = env.run()
    assert result.outcome == "completed" and result.commit and result.stop == ""
    snapshot = env.snapshot(result.job.label)
    assert snapshot["watch_errors"] == ["RuntimeError: monitor bug"]
    assert snapshot["stage"] == "end" and len(seen) >= 2  # the monitor keeps being fed
    assert [(r["phase"], r["outcome"]) for r in env.journal() if r["event"] == "supervision"] == [
        ("observer", "observer_failed")]  # a blind monitor leaves a trace beyond the snapshot


def test_a_monitor_that_always_raises_cannot_stop_the_turn(env, monkeypatch):
    env.script(late=[tool("webfetch", url="x")], oneshot=True)

    def broken(self, chunk):
        raise ValueError("always")

    monkeypatch.setattr(progress.Monitor, "feed", broken)
    result = env.run()
    assert result.outcome == "completed"  # nothing was seen: an observer failure ends nothing
    assert 1 <= len(env.snapshot(result.job.label)["watch_errors"]) <= 5  # recorded, and bounded


def test_a_digest_that_cannot_be_read_is_counted_not_fatal(env, monkeypatch):
    def boom():
        raise OSError("unreadable")

    monkeypatch.setattr(NativeController, "_digest", staticmethod(lambda cwd, paths: boom))
    env.script([shell("true")], late=[tool("webfetch", url="x", ident="2")], oneshot=True)
    result = env.run()
    violation(result)  # the capability rule still fires when the digest breaks
    assert env.snapshot(result.job.label)["counters"]["digest_errors"] >= 1


def test_the_digest_reads_regular_files_and_links_without_following(env, tmp_path):
    (env.project / "a.txt").write_text("one\n")
    digest = NativeController._digest(env.project, {"a.txt", "missing.txt", "pkg"})
    first = digest()
    assert digest() == first
    (env.project / "a.txt").write_text("two\n")
    second = digest()
    assert second != first
    (env.project / "a.txt").unlink()
    (env.project / "a.txt").symlink_to("/etc/hostname")
    third = digest()
    assert third not in (first, second)
    (env.project / "a.txt").unlink()
    (env.project / "a.txt").write_text("two\n")
    assert digest() == second  # back to the same bytes: a state already seen


def test_non_implementation_turns_have_no_monitor(env):
    env.script(late=[tool("webfetch", url="x")], oneshot=True)
    config = NativeConfig(**{**env.data, "executable": Path(env.data["executable"]), "supervision": None})
    with NativeController(env.repo, config, state=env.state, run_id="run1", parallelism=1, feature="feature") as c:
        result = c.execute(Job(Kind.REVIEW, env.base, "Review it", "standard"))
    assert result.outcome != "capability_violation"
    assert not (env.state / "supervision").exists()


def test_the_digest_never_reads_through_a_link_in_a_parent_directory(env, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "x.txt").write_text("one\n")
    (env.project / "pkg" / "x.txt").unlink()
    (env.project / "pkg").rmdir()
    (env.project / "pkg").symlink_to(outside)
    digest = NativeController._digest(env.project, {"pkg/x.txt"})
    first = digest()
    (outside / "x.txt").write_text("two\n")
    assert digest() == first  # a change behind the link is not progress


def test_a_violation_is_kept_when_the_turn_is_cancelled_and_a_resume_refuses_it(env):
    from tld.implementation.controller import Implementation
    from tld.workers.process import Exit, State
    at = SimpleNamespace(monitor=None, stop="native session: the turn completed a forbidden action (x; unknown session)",
                         provisional="native session: the turn completed a forbidden action (x; unknown session)",
                         session="ses_a", typed="")
    kept = NativeController._violation(NativeController.__new__(NativeController), at, Exit(State.CANCELLED), True)
    # was `at.typed == ""`: a violation is contained whatever else ended the turn (fix round 7); the exit stays cancelled
    assert kept.state == State.CANCELLED and at.stop and at.typed == "capability_violation"
    # the journal row written at detection is enough for a resume to refuse
    journal = env.state / "native-journal.jsonl"
    native_config.append(journal, {"v": 1, "ts": 1, "event": "supervision", "run": "run1", "task": "p1-1",
                                   "attempt": 1, "role": "implement", "phase": "rule", "outcome": "capability"})
    fake = SimpleNamespace(_journal_path=lambda: journal)
    assert Implementation._stopped(fake, {"phases": {}, "final": []}) is True


# -- settlement of a stopped turn (plan 150, section 3.5) -------------------------------------------------------


@pytest.fixture
def settle(monkeypatch):
    """The settlement clock and sleep of every controller: a wait only moves the clock."""
    clock = SimpleNamespace(now=0.0, waits=[])

    def sleep(cancel, seconds):
        clock.waits.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(NativeController, "_settle_clock", staticmethod(lambda: clock.now))
    monkeypatch.setattr(NativeController, "_settle_sleep", staticmethod(sleep))
    return clock


FORBIDDEN = tool("webfetch", url="http://example.invalid")


def test_a_settled_capability_violation_keeps_its_outcome(env, settle):
    env.script(late=[FORBIDDEN], oneshot=True)
    result = env.run()
    violation(result)
    snapshot = env.snapshot(result.job.label)
    assert result.settled is True and snapshot["settled"] is True and snapshot["cause"] == ""
    assert "the turn may still be running (" not in result.stop  # the doubt of an unsettled turn is not there
    assert settle.waits == [] and [row["outcome"] for row in env.journal() if row["event"] == "turn.end"] == [
        "capability_violation"]


@pytest.mark.slow
def test_a_capability_violation_that_is_not_shown_finished_becomes_unsettled_and_still_stops(env, settle):
    (env.tmp / "unsettled").write_text("1")
    env.script(late=[FORBIDDEN], oneshot=True)
    result = env.run()
    assert result.outcome == "unsettled" and result.settled is False and result.exit.state.value == "failed"
    assert result.commit is None and result.changes == () and result.report == ""
    # the violation stays in the stop, and the doubt about the turn is added to it
    assert result.stop.startswith("native session: the turn completed a forbidden action (webfetch: forbidden tool")
    assert result.stop.endswith(f"; native session: the turn may still be running ({result.session})")
    assert settle.waits == [2] * 15
    snapshot = env.snapshot(result.job.label)
    assert snapshot["outcome"] == "unsettled" and snapshot["cause"] == "capability_violation"
    assert snapshot["settled"] is False and snapshot["violation"]["tool"] == "webfetch" and snapshot["would_stop"]
    assert [row["outcome"] for row in env.journal() if row["event"] == "turn.end"] == ["unsettled"]
    assert ("supervision", "capability") in [(row["event"], row.get("outcome")) for row in env.journal()]


def test_a_foreign_model_stop_survives_a_rule_stop_in_the_journal(env):
    """A turn typed by a rule keeps the foreign-model stop durable: a resume after a crash refuses it."""
    from tld.implementation.controller import Implementation
    (env.tmp / "foreign").write_text("1")
    env.script(SLOW, edit=False)
    result = env.run(supervision=WINDOW)
    assert result.outcome == "no_progress" and "outside local_models" in result.stop
    fake = SimpleNamespace(_journal_path=lambda: env.state / "native-journal.jsonl")
    assert Implementation._stopped(fake, {"phases": {}, "final": []}) is True


def test_a_foreign_model_first_seen_in_a_polled_export_is_a_stop_too(env, settle, monkeypatch):
    """The first export fails; a later one settles and names another model: the rule stop still stops for a human."""
    from tld.workers import opencode_run
    real, calls = opencode_run.export, []

    def export(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise subprocess.SubprocessError("no export yet")
        return real(*args, **kwargs)

    monkeypatch.setattr(opencode_run, "export", export)
    (env.tmp / "foreign").write_text("1")
    env.script(SLOW, edit=False)
    result = env.run(supervision=WINDOW)
    assert result.outcome == "no_progress" and result.settled is True
    assert "outside local_models (cloud/big" in result.stop and result.identity == "unverified"
    assert any(r["event"] == "supervision" and r["outcome"] == "capability" for r in env.journal())
