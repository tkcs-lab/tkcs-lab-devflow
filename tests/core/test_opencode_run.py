import json
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tld.workers import opencode_run
from tld.workers.process import State
from tld.workers.repository import Blocked

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "opencode-native"
STREAM = FIXTURES / "run-events.jsonl"
EXPORT = FIXTURES / "session-export.json"
SESSION = "ses_d681ff110ffeSYpk0RVZ3q0wdv"  # docs/plans/143/evidence/summary.txt, probe a4

SCRIPT = '''#!PYTHON
import json, os, sys
here = HERE
open(os.path.join(here, "argv.json"), "w").write(json.dumps(sys.argv[1:]))
open(os.path.join(here, "stdin_eof"), "w").write(str(sys.stdin.read() == ""))
stream = open(STREAM, "rb").read()
export = json.load(open(EXPORT))
if sys.argv[1] == "run":
    sys.stdout.buffer.write(stream)
    if os.environ.get("FAKE_PAD"):
        line = json.dumps({"type": "text", "sessionID": export["info"]["id"],
                           "part": {"type": "text", "text": "x" * 65536}}) + "\\n"
        sys.stdout.write(line * 32)
elif sys.argv[1:3] == ["session", "export"]:
    if os.environ.get("FAKE_FAIL") or sys.argv[3] != export["info"]["id"]:
        sys.stderr.write("Session not found: " + sys.argv[3] + "\\n")
        sys.exit(1)
    export["info"]["location"]["directory"] = os.environ.get("FAKE_DIR", os.getcwd())
    json.dump(export, sys.stdout)
'''


def fake(tmp_path, **extra):
    exe = tmp_path / "opencode"
    exe.write_text(SCRIPT.replace("PYTHON", sys.executable).replace("HERE", repr(str(tmp_path)))
                   .replace("STREAM", repr(str(STREAM))).replace("EXPORT", repr(str(EXPORT))))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    config = dict(executable=exe, server="http://127.0.0.1:4096", dir_flag=False, deadline_seconds=60,
                  stall_seconds=60, output_bytes=16 * 1024 * 1024)
    config.update(extra)
    return SimpleNamespace(**config)


def call(config, tmp_path, **kw):
    return opencode_run.argv(config, model="bifrost/local-coder", agent="tld-implementer", title="t",
                             prompt="do it", cwd=str(tmp_path), **kw)


def started():
    pass


def test_argv_shape_and_stdin_closed(tmp_path):
    config = fake(tmp_path)
    head = [str(config.executable), "run", "--server", "http://127.0.0.1:4096", "--model", "bifrost/local-coder",
            "--agent", "tld-implementer", "--format", "json", "--title", "t"]
    assert call(config, tmp_path) == head + ["--", "do it"]
    assert call(config, tmp_path, session=SESSION) == head + ["-s", SESSION, "--", "do it"]
    assert call(fake(tmp_path, dir_flag=True), tmp_path) == head + ["--dir", str(tmp_path), "--", "do it"]
    done = opencode_run.run_turn(config, argv=call(config, tmp_path), cwd=tmp_path, env=opencode_run.environment(config),
                                 cancel=threading.Event(), started=started)
    assert done.state == State.COMPLETED
    assert json.loads((tmp_path / "argv.json").read_text()) == call(config, tmp_path)[1:]
    assert (tmp_path / "stdin_eof").read_text() == "True"


def test_environment_allowlist(monkeypatch):
    for name in ("TLD_BOARD_TOKEN", "GH_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("HOME", "/home/x")
    monkeypatch.delenv("LC_ALL", raising=False)
    env = opencode_run.environment(None)
    assert env["HOME"] == "/home/x" and "LC_ALL" not in env
    assert not {"TLD_BOARD_TOKEN", "GH_TOKEN", "ANTHROPIC_API_KEY"} & set(env)
    assert (env["TERM"], env["NO_COLOR"], env["CI"]) == ("dumb", "1", "1")
    assert set(env) <= set(opencode_run.ENVIRONMENT) | {"TERM", "NO_COLOR", "CI"}


def test_decode_fixture_session():
    decoded = opencode_run.decode(STREAM.read_bytes())
    assert decoded == opencode_run.Decoded(SESSION, "done", True)


def test_decode_conflicting_missing_malformed():
    def line(**kw):
        return json.dumps(kw).encode() + b"\n"
    with pytest.raises(opencode_run.SessionMissing, match="no session identifier in the run output"):
        opencode_run.decode(line(type="text", part={"text": "hi"}))
    with pytest.raises(opencode_run.SessionMissing):
        opencode_run.decode(b"")
    for bad in (line(type="text", sessionID="ses_a") + line(type="text", sessionID="ses_b"),
                line(type="text", sessionID="ses_a", part={"sessionID": "ses_b"}),
                line(type="text", sessionID=7), line(type="text", sessionID="--server=x"),
                b'{"a":' * 100000 + b"\n", line(type="text", sessionID=""),
                b"not json\n", b"[1]\n", b"\xff\n", line(type="text", sessionID="ses_a", part={"text": 3})):
        with pytest.raises(Blocked, match="malformed OpenCode run output") as raised:
            opencode_run.decode(bad)
        assert not isinstance(raised.value, opencode_run.SessionMissing)


def test_run_turn_accepts_stream_over_one_mib(tmp_path):
    config = fake(tmp_path)
    env = {**opencode_run.environment(config), "FAKE_PAD": "1"}
    done = opencode_run.run_turn(config, argv=call(config, tmp_path), cwd=tmp_path, env=env,
                                 cancel=threading.Event(), started=started)
    assert done.state == State.COMPLETED and len(done.stdout) > 2 * 1024 * 1024
    assert opencode_run.decode(done.stdout).session == SESSION


def test_confirm_accepts_confirmed_session(tmp_path):
    config = fake(tmp_path)
    env = opencode_run.environment(config)
    opencode_run.confirm(config, SESSION, cwd=str(tmp_path), env=env)
    assert json.loads((tmp_path / "argv.json").read_text()) == ["session", "export", SESSION, "--server", config.server]
    link = tmp_path.parent / (tmp_path.name + "-link")
    os.symlink(tmp_path, link)
    opencode_run.confirm(config, SESSION, cwd=str(link), env={**env, "FAKE_DIR": str(tmp_path)})


def test_confirm_caps_export_output(tmp_path):
    config = fake(tmp_path, output_bytes=64)
    with pytest.raises(opencode_run.SessionInvalid, match="the server did not confirm the session"):
        opencode_run.confirm(config, SESSION, cwd=str(tmp_path), env=opencode_run.environment(config))


def test_confirm_refuses_unknown_session_or_failed_export(tmp_path):
    config = fake(tmp_path)
    env = opencode_run.environment(config)
    cases = [("ses_unknown", env, tmp_path), (SESSION, {**env, "FAKE_FAIL": "1"}, tmp_path),
             (SESSION, {**env, "FAKE_DIR": "/elsewhere"}, tmp_path)]
    for session, case_env, cwd in cases:
        with pytest.raises(opencode_run.SessionInvalid, match="the server did not confirm the session"):
            opencode_run.confirm(config, session, cwd=str(cwd), env=case_env)
    broken = SimpleNamespace(**{**vars(config), "executable": tmp_path / "missing"})
    with pytest.raises(opencode_run.SessionInvalid):
        opencode_run.confirm(broken, SESSION, cwd=str(tmp_path), env=env)


def test_export_returns_the_data_and_this_turn_is_decided_by_id_and_directory(tmp_path):
    config = fake(tmp_path)
    env = opencode_run.environment(config)
    data = opencode_run.export(config, SESSION, cwd=str(tmp_path), env=env, cancel=threading.Event())
    assert opencode_run.this_turn(data, SESSION, str(tmp_path))
    assert not opencode_run.this_turn(data, "ses_other", str(tmp_path))
    assert not opencode_run.this_turn(data, SESSION, "/elsewhere")
    assert not opencode_run.this_turn({"info": {"id": SESSION}}, SESSION, str(tmp_path))
    assert not opencode_run.this_turn([], SESSION, str(tmp_path))
    with pytest.raises(opencode_run.SessionInvalid):
        opencode_run.export(config, "ses_unknown", cwd=str(tmp_path), env=env, cancel=threading.Event())


def test_export_after_a_cancel_is_bounded_to_five_seconds(tmp_path, monkeypatch):
    seen = {}

    def run(argv, cwd, env, limits, cancel, started, **kw):
        seen.update(seconds=limits.seconds, cancelled=cancel.is_set())
        return opencode_run.Exit(State.COMPLETED, 0, b"{}", b"")

    monkeypatch.setattr(opencode_run.process, "run", run)
    cancel = threading.Event()
    cancel.set()
    opencode_run.export(fake(tmp_path), SESSION, cwd=str(tmp_path), env={}, cancel=cancel)
    assert seen == {"seconds": 5, "cancelled": False}
    opencode_run.export(fake(tmp_path), SESSION, cwd=str(tmp_path), env={}, cancel=threading.Event())
    assert seen == {"seconds": opencode_run.EXPORT_SECONDS, "cancelled": False}


def test_foreign_models_lists_every_assistant_message_outside_the_allowed_models():
    data = json.loads(EXPORT.read_text())
    local = ["bifrost/local-coder"]
    assert opencode_run.foreign_models(data, local) == []
    data["messages"][1]["model"] = {"id": "big", "providerID": "cloud", "variant": "default"}
    assert data["info"]["model"]["id"] == "local-coder" and data["messages"][-1]["type"] == "idle"
    assert opencode_run.foreign_models(data, local) == ["cloud/big"]
    data["messages"][2]["model"] = {"id": "big", "providerID": "cloud"}
    data["messages"].append({"type": "assistant", "model": {"id": "x"}})
    data["messages"].append({"type": "user", "model": {"id": "y", "providerID": "z"}})
    assert opencode_run.foreign_models(data, local) == ["cloud/big", "unknown"]
    assert opencode_run.foreign_models({"messages": "x"}, local) == []


def test_foreign_models_checks_a_compaction_that_names_a_model():
    data = json.loads(EXPORT.read_text())
    local = ["bifrost/local-coder"]
    data["messages"].insert(2, {"type": "compaction", "status": "failed", "reason": "auto"})  # no model: ignored
    assert opencode_run.foreign_models(data, local) == []
    data["messages"].insert(2, {"type": "compaction", "status": "completed",
                                "model": {"id": "big", "providerID": "cloud"}})
    assert opencode_run.foreign_models(data, local) == ["cloud/big"]


# -- settlement (plan 150, section 3.5) -----------------------------------------------------------------------

TERMINAL = json.loads((FIXTURES / "session-export-terminal.json").read_text())
WORKTREE = "/work/tree"


def at(export, directory=WORKTREE):
    """A captured export, shown as the server answers for the worktree `directory`."""
    data = json.loads(json.dumps(export))
    data["info"]["location"]["directory"] = directory
    return data


def is_settled(data, directory=WORKTREE):
    return opencode_run.settled(data, data["info"]["id"], directory)


def test_the_terminal_outcomes_are_only_those_a_captured_export_shows():
    shown = {row["messages"][-1].get("outcome") for row in TERMINAL.values()} - {None}
    assert set(opencode_run.TERMINAL_OUTCOMES) == shown == {"succeeded", "interrupted", "failed"}


@pytest.mark.parametrize("name, outcome", [("succeeded", "succeeded"), ("interrupted_generation", "interrupted"),
                                           ("interrupted_shell", "interrupted"), ("failed", "failed")])
def test_a_captured_terminal_export_is_settled(name, outcome):
    data = at(TERMINAL[name])
    assert data["messages"][-1]["type"] == "idle" and data["messages"][-1]["outcome"] == outcome
    assert is_settled(data)


def test_a_client_killed_with_sigkill_left_no_marker_and_is_not_settled():
    data = at(TERMINAL["killed"])
    assert data["messages"][-1]["type"] == "user" and "outcome" not in data["info"]
    assert not is_settled(data)


def test_an_unknown_outcome_is_not_settled():
    for value in ("running", "cancelled", "", None, 7, ["succeeded"], {"a": 1}):
        data = at(TERMINAL["succeeded"])
        data["messages"][-1]["outcome"] = value
        data["info"]["outcome"] = value
        assert not is_settled(data), value


def test_the_wrong_session_id_is_not_settled():
    data = at(TERMINAL["succeeded"])
    assert opencode_run.settled(data, "ses_other", WORKTREE) is False
    data["info"]["id"] = "ses_other"
    assert not opencode_run.settled(data, TERMINAL["succeeded"]["info"]["id"], WORKTREE)


def test_the_wrong_directory_is_not_settled():
    data = at(TERMINAL["succeeded"], "/elsewhere")
    assert not is_settled(data)
    assert is_settled(data, "/elsewhere") and not is_settled(data, WORKTREE)
    del data["info"]["location"]
    assert not is_settled(data, "/elsewhere")


def test_idle_before_busy_is_not_settled():
    data = at(TERMINAL["succeeded"])
    busy = data["info"]["time"]["busy"]
    data["info"]["time"]["idle"] = busy - 1
    assert not is_settled(data)
    data["info"]["time"]["idle"] = busy  # not earlier: settled
    assert is_settled(data)
    for missing in ("busy", "idle"):
        again = at(TERMINAL["succeeded"])
        del again["info"]["time"][missing]
        assert not is_settled(again)
    for wrong in ("1", None, True):
        again = at(TERMINAL["succeeded"])
        again["info"]["time"]["idle"] = wrong
        assert not is_settled(again)


def test_a_last_message_that_is_not_idle_is_not_settled():
    for kind in ("assistant", "user", "compaction", None):
        data = at(TERMINAL["succeeded"])
        data["messages"][-1]["type"] = kind
        assert not is_settled(data), kind
    data = at(TERMINAL["succeeded"])
    data["messages"].append({"type": "assistant", "id": "msg_later"})  # an idle message that is not the last
    assert not is_settled(data)
    for messages in ([], None, "idle", [None]):
        again = at(TERMINAL["succeeded"])
        again["messages"] = messages
        assert not is_settled(again)
    assert not opencode_run.settled(None, SESSION, WORKTREE) and not opencode_run.settled([], SESSION, WORKTREE)


def test_settled_data_and_confirm_still_need_a_succeeded_outcome():
    data = at(TERMINAL["failed"])
    assert is_settled(data) and not opencode_run.settled_data(data, data["info"]["id"], WORKTREE)
    data = at(TERMINAL["succeeded"])
    assert opencode_run.settled_data(data, data["info"]["id"], WORKTREE)


def test_a_directory_that_cannot_be_a_path_is_not_this_turn():
    for bad in ("/work/\x00tree", "/work/\ud800tree"):
        assert not is_settled(at(TERMINAL["succeeded"], bad))


# -- compaction_error (plan 150, section 3.7) ---------------------------------------------------------------

LIMIT = "Compaction summary reached the output token limit"


def _error(kind="compaction.failed", message=LIMIT, event="error"):
    return (json.dumps({"type": event, "sessionID": SESSION, "error": {"type": kind, "message": message}}) + "\n").encode()


def test_compaction_error_reads_the_message_of_the_captured_event():
    evidence = FIXTURES.parents[2] / "docs" / "plans" / "150" / "evidence" / "p3fail-401-events.jsonl"
    assert opencode_run.compaction_error(evidence.read_bytes()) == LIMIT  # the captured 2.6.4 stream
    assert opencode_run.compaction_error(STREAM.read_bytes() + _error()) == LIMIT


def test_compaction_error_takes_the_first_event_and_ignores_other_errors_and_lines():
    stream = b"not json\n[1]\n" + _error("other.error", "x") + _error(event="step_finish") + _error(message="one") \
        + _error(message="two")
    assert opencode_run.compaction_error(stream) == "one"
    assert opencode_run.compaction_error(STREAM.read_bytes()) is None
    assert opencode_run.compaction_error(b"") is None
    assert opencode_run.compaction_error(b'{"type": "error", "error": "compaction.failed"}\n') is None


def test_compaction_error_counts_whole_lines_only_and_names_a_message_that_is_not_text():
    assert opencode_run.compaction_error(_error()[:-1]) is None  # a client killed in the middle of the line
    assert opencode_run.compaction_error(b'{"type": "error"\n' + _error()) == LIMIT
    assert opencode_run.compaction_error(_error(message=7)) == "compaction.failed"
    assert opencode_run.compaction_error(_error(message=None)) == "compaction.failed"
