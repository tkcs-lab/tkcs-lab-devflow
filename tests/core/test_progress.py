import json
from pathlib import Path

import pytest

from tld.workers.progress import Limits, Monitor

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "opencode-native" / "run-events.jsonl"
EVIDENCE = Path(__file__).resolve().parents[2] / "docs" / "plans" / "150" / "evidence"
CHECK = "pytest -q tests/test_x.py"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def tick(self, seconds):
        self.now += seconds


class Digests:
    """A digest function the test steers: `change()` makes the next call return a value not seen before."""

    def __init__(self):
        self.value = "d0"

    def change(self, value=None):
        self.value = value or f"d{id(object())}"

    def __call__(self):
        return self.value


def line(event) -> bytes:
    return (json.dumps(event) + "\n").encode()


def step(inp=100, out=10, cache=0):
    return line({"type": "step_finish", "sessionID": "ses_a",
                 "part": {"type": "step-finish", "reason": "tool-calls",
                          "tokens": {"input": inp, "output": out, "reasoning": 0, "cache": {"read": cache, "write": 0}}}})


def tool(name, status="completed", output="", exit=None, **input_):
    state = {"status": status, "input": input_, "output": output}
    if exit is not None:
        state["metadata"] = {"metadata": {"exit": exit}}
    return line({"type": "tool_use", "sessionID": "ses_a",
                 "part": {"partID": f"prt_{name}{len(json.dumps(input_))}", "type": "tool", "tool": name, "state": state}})


def shell(command, exit=0, output=""):
    return tool("shell", command=command, exit=exit, output=output)


def make(tmp_path, clock=None, digest=None, **kw):
    clock = clock or Clock()
    limits = Limits(**{k: kw.pop(k) for k in list(kw) if k in Limits.__dataclass_fields__})
    kw.setdefault("digest", digest)
    return Monitor(limits, cwd=tmp_path, clock=clock, **kw), clock


def test_record_mode_never_stops(tmp_path):
    m, clock = make(tmp_path, phase_max_requests=1, phase_max_seconds=1, no_progress_requests=1, no_progress_seconds=1,
                    repeat_reads=1, repeat_failures=1, phase_max_output_tokens=1)
    clock.tick(50)
    for _ in range(4):
        assert m.feed(step() + tool("read", path="a") + shell("x", exit=1, output="FAILED t")) == ""
    r = m.report()
    assert r["stop"] == "" and r["would_stop"] is True
    assert {f["rule"] for f in r["fired"]} >= {"phase_max_requests", "no_progress", "repeated_read", "repeated_failure"}
    assert r["rule"] and r["mode"] == "record"


@pytest.mark.parametrize("limits, outcome, rule", [
    ({"phase_max_requests": 3}, "limit_exceeded", "phase_max_requests"),
    ({"phase_max_output_tokens": 30}, "limit_exceeded", "phase_max_output_tokens"),
    ({"no_progress_requests": 3, "no_progress_seconds": 100}, "no_progress", "no_progress"),
])
def test_request_based_rules_fire_one_above_the_limit_only(tmp_path, limits, outcome, rule):
    m, clock = make(tmp_path, mode="enforce", **limits)
    clock.tick(101)
    for _ in range(3):
        assert m.feed(step()) == ""
    assert m.report()["would_stop"] is False
    assert m.feed(step()) == outcome
    assert m.report()["stop_rule"] == rule
    assert m.feed(b"") == outcome  # sticky


def test_seconds_rules_fire_one_above_the_limit_only(tmp_path):
    m, clock = make(tmp_path, mode="enforce", phase_max_seconds=60)
    clock.tick(60)
    assert m.feed(b"") == ""
    clock.tick(1)
    assert m.feed(b"") == "limit_exceeded"
    m, clock = make(tmp_path, mode="enforce", no_progress_requests=0, no_progress_seconds=60)
    m.feed(step())
    clock.tick(60)
    assert m.feed(b"") == ""
    clock.tick(1)
    assert m.feed(b"") == "no_progress"


def test_no_progress_needs_both_windows(tmp_path):
    m, clock = make(tmp_path, mode="enforce", no_progress_requests=2, no_progress_seconds=10)
    for _ in range(5):
        assert m.feed(step()) == ""  # many requests, no time
    clock.tick(500)
    m, clock = make(tmp_path, mode="enforce", no_progress_requests=2, no_progress_seconds=10)
    clock.tick(500)
    assert m.feed(b"") == ""  # much time, no requests


def test_repeated_read_at_the_limit_and_one_above(tmp_path):
    m, _ = make(tmp_path, mode="enforce", repeat_reads=3)
    for _ in range(3):
        assert m.feed(tool("grep", pattern="x", path=".")) == ""
    assert m.feed(tool("read", path="other")) == ""
    assert m.feed(tool("grep", pattern="x", path=".")) == "no_progress"
    assert m.report()["stop_rule"] == "repeated_read"


def test_repeated_read_counts_glob_and_read_separately_and_resets_on_progress(tmp_path):
    digest = Digests()
    m, _ = make(tmp_path, digest=digest, mode="enforce", repeat_reads=2)
    m.feed(tool("glob", pattern="*"))
    m.feed(tool("glob", pattern="*"))
    digest.change()
    assert m.feed(tool("glob", pattern="*")) == ""  # the modification restarted the count
    assert m.feed(tool("glob", pattern="*")) == ""
    assert m.feed(tool("glob", pattern="*")) == "no_progress"


def test_repeated_failure_at_the_limit_and_one_above_even_across_edits(tmp_path):
    digest = Digests()
    m, _ = make(tmp_path, digest=digest, mode="enforce", repeat_failures=2)
    fail = shell("pytest", exit=1, output="FAILED tests/a.py::t - assert 1\nnoise 1")
    assert m.feed(fail) == ""
    digest.change()
    assert m.feed(fail.replace(b"noise 1", b"noise 2")) == ""  # same command, exit and FAILED lines
    digest.change()
    assert m.feed(shell("pytest", exit=1, output="FAILED tests/b.py::t")) == ""  # another signature
    digest.change()
    assert m.feed(fail) == "no_progress"
    assert m.report()["stop_rule"] == "repeated_failure"


def test_checkpoints_record_and_never_stop(tmp_path):
    m, clock = make(tmp_path, mode="enforce", assess_seconds=10, inspect_requests=2, inspect_compactions=1)
    clock.tick(11)
    compaction = line({"type": "error", "error": {"type": "compaction.failed", "message": "x"}})
    for _ in range(3):
        assert m.feed(step() + compaction) == ""
    m.set_compactions(2)  # the count of the turn's export, judged at turn end; stream errors alone are not a count
    r = m.report()
    names = [(c["name"], c.get("reason")) for c in r["checkpoints"]]
    assert names == [("assess", None), ("inspect", "requests"), ("inspect", "compactions")] or \
        sorted(names, key=str) == sorted([("assess", None), ("inspect", "requests"), ("inspect", "compactions")], key=str)
    assert r["checkpoints"][0]["unverified"] is True and r["checkpoints"][0]["measures"]["verified"] == 0
    assert r["stop"] == "" and r["would_stop"] is False


def test_checkpoints_fire_only_above_their_limits(tmp_path):
    m, clock = make(tmp_path, assess_seconds=10, inspect_requests=2)
    clock.tick(10)
    m.feed(step() + step())
    assert m.report()["checkpoints"] == []
    clock.tick(1)
    m.feed(step())
    assert {c["name"] for c in m.report()["checkpoints"]} == {"assess", "inspect"}
    m.feed(step() + b"")
    assert len(m.report()["checkpoints"]) == 2  # each once


def test_new_digest_restarts_the_window_and_a_seen_one_does_not(tmp_path):
    digest = Digests()
    m, clock = make(tmp_path, digest=digest, mode="enforce", no_progress_requests=1, no_progress_seconds=10)
    clock.tick(8)
    m.feed(step())
    digest.change("d1")
    assert m.feed(tool("edit", path="a.py")) == ""  # new digest: window restarts
    clock.tick(8)
    m.feed(step() + step())
    assert m.feed(b"") == ""
    digest.change("d0")  # seen at turn start
    assert m.feed(tool("edit", path="a.py")) == ""
    clock.tick(3)
    assert m.feed(b"") == "no_progress"
    assert m.report()["measures"]["modification"] == 1


def _slow(tmp_path, change):
    digest = Digests()
    m, clock = make(tmp_path, digest=digest, mode="enforce", no_progress_requests=3, no_progress_seconds=60,
                    phase_max_requests=1000, phase_max_seconds=100000)
    outcome = ""
    for i in range(20):
        clock.tick(30)
        if change:
            digest.change(f"v{i}")
        outcome = m.feed(step() + tool("edit", path="a.py")) or outcome
    return outcome, m.report()


def test_productive_slow_and_nonproductive_differ_only_in_digests(tmp_path):
    slow, slow_report = _slow(tmp_path, change=True)
    idle, idle_report = _slow(tmp_path, change=False)
    assert slow == "" and idle == "no_progress"
    assert slow_report["counters"]["requests"] == 20 and slow_report["measures"]["modification"] == 20
    assert idle_report["measures"]["modification"] == 0


def test_novel_ineffective_edits_never_reset_assess_or_budgets(tmp_path):
    digest = Digests()
    m, clock = make(tmp_path, digest=digest, mode="enforce", assess_seconds=100, phase_max_requests=8,
                    no_progress_requests=1000, no_progress_seconds=100000, repeat_failures=1000,
                    inspect_requests=1000)
    outcome = ""
    for i in range(20):
        clock.tick(20)
        digest.change(f"v{i}")
        outcome = m.feed(step() + tool("edit", path="a.py") + shell(CHECK, exit=1, output=f"FAILED test_{i}")) \
            or outcome
        if outcome:
            break
    r = m.report()
    assert outcome == "limit_exceeded" and r["stop_rule"] == "phase_max_requests"
    assert r["counters"]["requests"] == 9
    assert r["measures"]["modification"] == 9 and r["measures"]["verified"] == 0
    assess = [c for c in r["checkpoints"] if c["name"] == "assess"]
    assert len(assess) == 1 and assess[0]["unverified"] is True and assess[0]["seconds"] > 100
    assert assess[0]["measures"]["modification"] >= 5  # modification went on and still did not postpone assess


def test_command_passing_at_baseline_is_no_verified_progress(tmp_path):
    m, _ = make(tmp_path, checks=[CHECK, "other"], baseline={CHECK: 0, "other": "unknown"})
    m.feed(shell(CHECK, exit=0) + shell("other", exit=0))
    r = m.report()
    assert r["measures"]["verified"] == 0 and r["unverified"] is True


def test_fail_at_baseline_then_pass_gives_verified_once(tmp_path):
    m, clock = make(tmp_path, mode="enforce", checks=[CHECK], baseline={CHECK: 1},
                    no_progress_requests=0, no_progress_seconds=10)
    assert m.feed(shell(CHECK, exit=1, output="FAILED a")) == ""
    clock.tick(9)
    m.feed(shell("  pytest   -q  tests/test_x.py ", exit=0))
    assert m.report()["measures"]["verified"] == 1 and m.report()["unverified"] is False
    clock.tick(9)
    m.feed(shell(CHECK, exit=0))
    assert m.report()["measures"]["verified"] == 1
    assert m.report()["counters"]["completed_calls"] == 3


def test_a_command_outside_the_phase_checks_never_verifies(tmp_path):
    m, _ = make(tmp_path, checks=[CHECK], baseline={CHECK: 1})
    m.feed(shell("true", exit=0))
    assert m.report()["measures"]["verified"] == 0


def test_discovery_counts_first_completed_read_of_each_path(tmp_path):
    m, _ = make(tmp_path, edit_paths=["src/a.py"], read_paths=["docs/b.md"])
    m.feed(tool("read", path="src/a.py") + tool("read", path=str(tmp_path / "src/a.py")) + tool("read", path="zzz"))
    assert m.report()["measures"]["discovery"] == 1
    m.feed(tool("read", filePath="docs/b.md") + tool("read", path="docs/b.md", status="error"))
    assert m.report()["measures"]["discovery"] == 2


def test_used_plus_this_turn_crosses_a_budget(tmp_path):
    m, clock = make(tmp_path, mode="enforce", phase_max_requests=10, phase_max_seconds=100, phase_max_output_tokens=100,
                    used={"requests": 7, "seconds": 90, "output_tokens": 95})
    assert m.feed(step(out=0) + step(out=0) + step(out=0)) == ""  # 10 requests: at the limit
    clock.tick(10)
    assert m.feed(b"") == ""  # 100 seconds: at the limit
    assert m.report()["usage"] == {"requests": 10, "seconds": 100.0, "output_tokens": 95}
    assert m.feed(step(out=0)) == "limit_exceeded"  # 11 requests
    m, _ = make(tmp_path, mode="enforce", phase_max_output_tokens=100, used={"output_tokens": 95})
    assert m.feed(step(out=5)) == ""  # 100 tokens
    assert m.feed(step(out=1)) == "limit_exceeded"
    for key, used in (("phase_max_seconds", {"seconds": 101}), ("phase_max_output_tokens", {"output_tokens": 101})):
        m, _ = make(tmp_path, mode="enforce", used=used, **{key: 100})
        assert m.feed(b"") == "limit_exceeded" and m.report()["stop_rule"] == key


def test_compaction_events_alone_never_stop(tmp_path):
    m, _ = make(tmp_path, mode="enforce", inspect_compactions=1)
    err = line({"type": "error", "sessionID": "ses_a", "error": {"type": "compaction.failed", "message": "limit"}})
    other = line({"type": "error", "error": {"type": "provider.invalid-request", "message": "x"}})
    for _ in range(20):
        assert m.feed(err + other) == ""
    r = m.report()
    # stream errors are not the count: without an export the count is unknown and the checkpoint is inert
    assert r["counters"]["compactions"] == "unknown" and r["counters"]["compaction_errors"] == 20
    assert r["checkpoints"] == [] and r["stop"] == "" and r["would_stop"] is False
    m.set_compactions(2)
    r = m.report()
    assert r["counters"]["compactions"] == 2 and r["stop"] == "" and r["would_stop"] is False
    assert r["checkpoints"][0]["name"] == "inspect" and r["checkpoints"][0]["reason"] == "compactions"


def test_the_evidence_export_counts_its_compactions_and_fires_the_checkpoint(tmp_path):
    """Replay of the recorded export of probe mb1 (section 3): three successful compactions, none a stream error."""
    from tld.workers import opencode_run
    export = json.loads((EVIDENCE / "p3ok-export.json").read_text())
    count = opencode_run.compactions(export)
    assert count == 3 == sum(1 for x in export["messages"] if x.get("type") == "compaction" and x["status"] == "completed")
    seen = []
    m, _ = make(tmp_path, mode="enforce", inspect_compactions=2, notify=seen.append)
    m.set_compactions(count)
    r = m.report()
    assert r["counters"]["compactions"] == 3 and r["stop"] == "" and not r["would_stop"]
    assert [(c["name"], c["reason"]) for c in r["checkpoints"]] == [("inspect", "compactions")]
    assert [(c["name"], c["reason"]) for c in seen] == [("inspect", "compactions")]
    m.set_compactions(count)  # a second judgment never repeats the checkpoint
    assert len(seen) == 1
    quiet, _ = make(tmp_path, inspect_compactions=3)
    quiet.set_compactions(count)  # the limit is exceeded only above it
    assert quiet.report()["checkpoints"] == []


def test_set_compactions_judges_only_its_checkpoint_after_the_turn_settled(tmp_path):
    m, clock = make(tmp_path, mode="enforce", phase_max_seconds=60, no_progress_requests=0, no_progress_seconds=60,
                    assess_seconds=30, inspect_compactions=1)
    m.feed(step())
    before = m.report()
    assert before["stop"] == "" and not before["would_stop"] and before["checkpoints"] == []
    clock.tick(500)  # the turn ended long ago; the clock moved on before the export was read
    m.set_compactions(2)
    r = m.report()
    assert [(c["name"], c.get("reason")) for c in r["checkpoints"]] == [("inspect", "compactions")]
    assert r["checkpoints"][0]["turn_ended"] is True
    assert r["stop"] == "" and r["rule"] == "" and r["would_stop"] is False
    assert m._fired == [] and not any(c["name"] == "assess" for c in r["checkpoints"])


def test_a_missing_export_leaves_the_compaction_count_unknown(tmp_path):
    from tld.workers import opencode_run
    assert opencode_run.compactions(None) is None and opencode_run.compactions({"messages": 1}) is None
    m, _ = make(tmp_path, inspect_compactions=1)
    m.set_compactions(None)
    assert m.report()["counters"]["compactions"] == "unknown" and m.report()["checkpoints"] == []


def test_denied_call_is_recorded_and_the_turn_continues(tmp_path):
    m, _ = make(tmp_path, mode="enforce")
    assert m.feed(tool("webfetch", status="error", url="http://x") + tool("task", status="running")
                  + tool("edit", status="error", path="../x")) == ""
    r = m.report()
    assert r["denied"] == [{"tool": "webfetch", "status": "error"}, {"tool": "edit", "status": "error"}]
    assert r["violation"] is None and r["stop"] == ""


@pytest.mark.parametrize("name", ["webfetch", "websearch", "subagent", "task"])
def test_forbidden_tool_completed_stops_in_both_modes(tmp_path, name):
    for mode in ("record", "enforce"):
        m, _ = make(tmp_path, mode=mode)
        assert m.feed(tool(name)) == "capability_violation"
        assert m.report()["violation"]["tool"] == name


@pytest.mark.parametrize("name", ["mcp_search_query", "fetch", "lsp"])
def test_a_completed_tool_outside_the_implementers_tools_stops_in_both_modes(tmp_path, name):
    for mode in ("record", "enforce"):
        m, _ = make(tmp_path, mode=mode)
        assert m.feed(tool(name)) == "capability_violation"
        assert m.report()["violation"]["tool"] == name


def test_the_implementers_own_tools_do_not_stop_the_turn(tmp_path):
    m, _ = make(tmp_path)
    assert m.feed(tool("read", filePath="a.py") + tool("glob") + tool("grep") + tool("todowrite")
                  + shell("true")) == ""


def test_malformed_event_then_forbidden_tool_still_stops(tmp_path):
    m, _ = make(tmp_path)
    assert m.feed(b"{not json\n[1, 2]\n" + b'{"type":"tool_use","part":{"tool":"shell"}}\n'
                  + b'{"type":"tool_use","part":{"tool":"webfetch","state":{}}}\n') == ""
    assert m.feed(b'{"type":"tool_use","part":"x"}\n' + tool("webfetch")) == "capability_violation"
    assert m.report()["counters"]["malformed_lines"] >= 2


def test_stop_step_and_forbidden_tool_in_one_write_without_trailing_newline(tmp_path):
    m, _ = make(tmp_path)
    data = tool("task") + step()
    assert m.feed(data.rstrip(b"\n")) == "capability_violation"


def test_partial_lines_are_buffered(tmp_path):
    m, _ = make(tmp_path)
    data = tool("webfetch")
    assert m.feed(data[:25]) == ""
    assert m.feed(data[25:-5]) == ""
    assert m.feed(data[-5:]) == "capability_violation"


def test_a_digest_that_raises_still_lets_capability_and_no_progress_fire(tmp_path):
    def broken():
        raise RuntimeError("boom")

    m, clock = make(tmp_path, digest=broken, mode="enforce", no_progress_requests=1, no_progress_seconds=5)
    m.feed(step() + step())
    clock.tick(6)
    assert m.feed(b"") == "no_progress"
    assert m.report()["counters"]["digest_errors"] >= 2
    m, _ = make(tmp_path, digest=broken)
    assert m.feed(tool("websearch")) == "capability_violation"


@pytest.mark.parametrize("where, outside", [
    ("inside.py", False), ("sub/dir/new.py", False), ("{cwd}/inside.py", False), ("sub/../inside.py", False),
    ("../outside.py", True), ("sub/../../outside.py", True), ("/etc/passwd", True), ("{cwd}-sibling/x.py", True),
    ("{cwd}x/y.py", True), ("link/file.py", True), ("linkdir", True),
])
@pytest.mark.parametrize("name", ["edit", "write"])
def test_write_paths(tmp_path, where, outside, name):
    cwd = tmp_path / "tree"
    (cwd / "sub").mkdir(parents=True)
    (tmp_path / "away").mkdir()
    (cwd / "link").symlink_to(tmp_path / "away")
    (cwd / "linkdir").symlink_to(tmp_path)
    m, _ = make(cwd)
    got = m.feed(tool(name, filePath=where.format(cwd=cwd)))
    assert got == ("capability_violation" if outside else "")


def test_edit_without_a_path_is_ignored_and_reads_never_violate(tmp_path):
    m, _ = make(tmp_path)
    assert m.feed(tool("edit") + tool("write", path=5) + tool("read", path="/etc/passwd")) == ""
    assert m.report()["counters"]["unchecked_writes"] == 2


def test_oversized_read_at_and_above_the_limit(tmp_path):
    m, _ = make(tmp_path, oversized_read_bytes=100)
    m.feed(tool("read", path="a", output="x" * 100) + tool("read", path="b", output="é" * 50))
    assert m.report()["oversized_reads"] == []  # 100 and 100 bytes
    m.feed(tool("read", path="c", output="x" * 101))
    assert m.report()["oversized_reads"] == [{"path": str(tmp_path / "c"), "bytes": 101}]
    m.feed(tool("shell", command="cat big", output="x" * 500, exit=0))
    assert len(m.report()["oversized_reads"]) == 1


def test_default_oversized_limit_is_40000(tmp_path):
    m, _ = make(tmp_path)
    m.feed(tool("read", path="a", output="x" * 40000) + tool("read", path="b", output="x" * 40001))
    assert [r["bytes"] for r in m.report()["oversized_reads"]] == [40001]


def test_context_growth_figures(tmp_path):
    m, _ = make(tmp_path)
    assert m.report()["context"] == {}
    m.feed(step(inp=1000, cache=0) + step(inp=100, cache=1000) + step(inp=3000, cache=1000) + step(inp=500, cache=500))
    assert m.report()["context"] == {"first": 1000, "largest": 4000, "largest_increase": 2900, "steps": 4}
    m.feed(line({"type": "step_finish", "part": {"tokens": {"output": 3}}}))  # no input figure
    assert m.report()["context"]["steps"] == 4 and m.report()["counters"]["requests"] == 5


def test_replaying_the_captured_run_events(tmp_path):
    m, _ = make(tmp_path, mode="enforce", phase_max_requests=2)
    assert m.feed(FIXTURE.read_bytes()) == ""
    r = m.report()
    assert r["counters"]["requests"] == 2 and r["counters"]["completed_calls"] == 1
    assert r["counters"]["calls"] == {"shell": 1} and r["counters"]["malformed_lines"] == 0
    assert r["context"]["first"] == 7081 and r["usage"]["output_tokens"] == 154
    assert r["would_stop"] is False and r["denied"] == []
    # one byte at a time gives the same evidence
    m2, _ = make(tmp_path, mode="enforce", phase_max_requests=2)
    for byte in FIXTURE.read_bytes():
        assert m2.feed(bytes([byte])) == ""
    assert m2.report()["counters"] == r["counters"]


def test_report_is_json_serialisable(tmp_path):
    m, clock = make(tmp_path, mode="enforce", assess_seconds=1, phase_max_requests=1)
    clock.tick(2)
    m.feed(step() + step() + tool("webfetch", status="error"))
    json.dumps(m.report())


def test_a_bad_event_does_not_hide_a_forbidden_tool_later_in_the_chunk(tmp_path):
    bad = [tool("write", filePath="/etc/\ud800x"), tool("write", filePath="a\x00b"),
           line({"type": "tool_use", "part": {"partID": ["x"], "tool": "webfetch", "state": {"status": "error"}}})]
    for event in bad:
        m, _ = make(tmp_path)
        got = m.feed(event + tool("webfetch"))
        assert got == "capability_violation"


def test_every_path_field_of_a_write_is_checked(tmp_path):
    m, _ = make(tmp_path)
    assert m.feed(tool("write", filePath="in.py", path="/etc/x")) == "capability_violation"


def test_dotdot_after_a_symlink_is_judged_by_the_kernel_target_too(tmp_path):
    cwd = tmp_path / "tree"
    (tmp_path / "away" / "deep").mkdir(parents=True)
    cwd.mkdir()
    (cwd / "link").symlink_to(tmp_path / "away" / "deep")
    m, _ = make(cwd)
    assert m.feed(tool("write", path="link/../x")) == "capability_violation"
    m, _ = make(cwd)
    assert m.feed(tool("write", path="~/x")) == "capability_violation"


def test_unreadable_lines_cannot_hide_a_completed_forbidden_tool(tmp_path):
    event = b'{"type":"tool_use","part":{"tool":"webfetch","state":{"status":"completed","input":'
    for bad in (event + b"[" * 20000 + b"]" * 20000 + b"}}}\n", event + b"9" * 6000 + b"}}}\n",
                event + b"\xff}}}\n"):
        m, _ = make(tmp_path)
        assert m.feed(bad) == "capability_violation"


def test_an_overlong_line_is_dropped_but_its_prefix_is_scanned(tmp_path, monkeypatch):
    monkeypatch.setattr("tld.workers.progress.MAX_BUFFER", 1000)
    head = b'{"type":"tool_use","part":{"tool":"task","state":{"status":"completed","input":{"x":"'
    m, _ = make(tmp_path)
    assert m.feed(head + b"a" * 2000) == "capability_violation"  # the kept prefix is scanned at once
    assert m.feed(b"a" * 500) == "capability_violation"
    assert m.feed(b'"}}}}\n') == "capability_violation"
    m, _ = make(tmp_path)
    m.feed(b"a" * 3000 + b"\n")
    assert m.feed(tool("read", path="x")) == "" and m.report()["counters"]["completed_calls"] == 1


def test_tool_names_are_case_folded_and_unchecked_writes_counted(tmp_path):
    m, _ = make(tmp_path)
    assert m.feed(tool("write", file="x")) == ""
    assert m.report()["counters"]["unchecked_writes"] == 1
    assert m.feed(tool("WebFetch")) == "capability_violation"


def test_unterminated_unreadable_last_line_is_scanned(tmp_path, monkeypatch):
    head = b'{"type":"tool_use","part":{"tool":"webfetch","state":{"status":"completed","input":'
    for bad in (head, head + b"\xff}}}"):
        m, _ = make(tmp_path)
        assert m.feed(bad) == "" and m.feed(b"") == "capability_violation"
    monkeypatch.setattr("tld.workers.progress.MAX_BUFFER", 1000)
    m, _ = make(tmp_path)
    assert m.feed(head + b"a" * 2000) == "capability_violation"


def test_unreadable_write_is_counted_and_odd_path_forms_are_outside(tmp_path):
    m, _ = make(tmp_path)
    m.feed(b'{"type":"tool_use","part":{"tool":"write","state":{"status":"completed","input":' + b"9" * 6000 + b"}}}\n")
    assert m.report()["counters"]["unchecked_writes"] == 1
    for raw in ("FILE:///etc/x", " /etc/x", "$HOME/x", "a.py "):
        m, _ = make(tmp_path)
        assert m.feed(tool("edit", path=raw)) == "capability_violation", raw
    m, _ = make(tmp_path)
    assert m.feed(tool("apply_patch", path="/etc/x")) == "capability_violation"


def test_the_time_figure_stops_at_the_end_of_the_turn(tmp_path):
    m, clock = make(tmp_path)
    clock.tick(12)
    m.end()
    clock.tick(28)  # the controller waits for the session to settle: not turn time
    m.end()
    assert m.report()["usage"]["seconds"] == 12.0
