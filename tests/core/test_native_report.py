"""`tld ops native-report` (plan 150, section 3.8): classes, usage and proposed limits from a synthetic state."""
import json
import os
import subprocess

import pytest

from conftest import tld_cmd

from tld.ops import native_report

OUTCOMES = {
    "completed": None,
    **dict.fromkeys(("no_progress", "limit_exceeded", "capability_violation", "rejected_capability", "rejected_scope",
                     "rejected_invariants", "compaction_failed", "unsettled", "timed_out", "stalled",
                     "output_limit"), "contained"),
    "abandoned": "interrupted", "cancelled": "interrupted",
    **dict.fromkeys(("failed", "incomplete", "session_missing", "session_invalid", "weird", ""), "failed"),
}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def snapshot(directory, label, requests=10, seconds=100.0, tokens=1000, compactions=0):
    write(directory / "supervision" / f"{label}.json",
          {"v": 1, "run": "abc", "label": label, "stage": "end", "own": {"requests": requests, "seconds": seconds,
                                                           "output_tokens": tokens},
           "counters": {"compactions": compactions}})


def attempt(phase, number, outcome, state="failed"):
    return {"number": number, "state": state, "outcome": outcome, "label": f"{phase}-{number}"}


def state_dir(tmp_path, attempts_by_phase, run_state="verified"):
    root = tmp_path / "implement-abc"
    write(root / "ledger.json", {"state": run_state,
                                 "phases": {p: {"attempts": rows} for p, rows in attempts_by_phase.items()}})
    return root


def classes(report):
    return [(row["label"], row["class"]) for row in report["attempts"]]


@pytest.mark.parametrize("outcome", sorted(OUTCOMES))
def test_every_outcome_maps_to_one_class(outcome):
    expected = OUTCOMES[outcome]
    if expected is None:
        assert native_report.classify("failed", outcome, "verified") == "failed"
        assert native_report.classify("integrated", outcome, "verified") == "delivered"
    else:
        assert native_report.classify("failed", outcome, "verified") == expected


@pytest.mark.parametrize("run_state,expected", [("verified", "delivered"), ("phase_verified", "delivered"),
                                                ("publishing", "delivered"), ("pr_open", "delivered"),
                                                ("implementing", "integrated_undelivered"),
                                                ("blocked", "integrated_undelivered")])
def test_an_integrated_attempt_is_delivered_only_in_a_delivered_run_state(run_state, expected):
    assert native_report.classify("integrated", "completed", run_state) == expected


def test_contained_is_not_delivered_even_when_a_later_attempt_was(tmp_path):
    root = state_dir(tmp_path, {"example": [attempt("example", 1, "timed_out"),
                                            attempt("example", 2, "completed", "integrated")]})
    report = native_report.build(root)
    assert classes(report) == [("example-1", "contained"), ("example-2", "delivered")]
    assert report["counts"]["contained"] == 1 and report["counts"]["delivered"] == 1


@pytest.mark.parametrize("change", [{"v": 2}, {"run": "other"}, {"stage": "running"}, {"stage": "start"},
                                    {"session": "ses_other"}, {"run": None}, {"stage": None}, {"v": None}])
def test_a_snapshot_of_another_run_attempt_or_stage_stays_unknown(tmp_path, change):
    root = state_dir(tmp_path, {"p": [{**attempt("p", 1, "completed", "integrated"), "session": "ses_a"}]})
    data = {"v": 1, "run": "abc", "label": "p-1", "stage": "end", "session": "ses_a",
            "own": {"requests": 10, "seconds": 100.0, "output_tokens": 1000}, "counters": {"compactions": 1}}
    data.update(change)
    write(root / "supervision" / "p-1.json", {key: value for key, value in data.items() if value is not None})
    report = native_report.build(root)
    assert report["attempts"][0]["class"] == "delivered" and report["attempts"][0]["usage"] is None
    assert report["proposal"]["limits"] == {}
    data.update({"v": 1, "run": "abc", "stage": "end", "session": "ses_a"})  # the same snapshot, matching, counts
    write(root / "supervision" / "p-1.json", data)
    assert native_report.build(root)["proposal"]["limits"]["phase_max_requests"] == 15


def test_a_phase_verified_ledger_delivers(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "completed", "integrated")]}, "phase_verified")
    assert classes(native_report.build(root)) == [("p-1", "delivered")]


def test_limits_come_from_delivered_attempts_only_and_warn_below_five(tmp_path):
    rows = [attempt("a", 1, "stalled"), attempt("a", 2, "completed", "integrated"),
            attempt("b", 1, "completed", "integrated"), attempt("c", 1, "completed", "integrated"),
            attempt("d", 1, "completed", "integrated")]
    root = state_dir(tmp_path, {"a": rows[:2], "b": [rows[2]], "c": [rows[3]], "d": [rows[4]]})
    snapshot(root, "a-1", requests=900, seconds=9000, tokens=90000, compactions=9)  # contained: never counted
    for label, requests in (("a-2", 100), ("b-1", 40), ("c-1", 20), ("d-1", 10)):
        snapshot(root, label, requests=requests, seconds=requests * 10, tokens=requests * 100, compactions=2)
    proposal = native_report.build(root)["proposal"]
    assert proposal["sample"] == 4 and "fewer than 5" in proposal["warning"]
    assert proposal["limits"] == {"phase_max_requests": 150, "phase_max_seconds": 1500,
                                  "phase_max_output_tokens": 15000, "inspect_compactions": 3}
    ledger = json.loads((root / "ledger.json").read_text())
    ledger["phases"]["e"] = {"attempts": [attempt("e", 1, "completed", "integrated")]}
    write(root / "ledger.json", ledger)
    snapshot(root, "e-1", requests=60)
    proposal = native_report.build(root)["proposal"]
    assert proposal["sample"] == 5 and proposal["warning"] == ""
    assert proposal["limits"]["phase_max_requests"] == 150


def test_usage_per_phase_sums_every_attempt(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "timed_out"), attempt("p", 2, "completed", "integrated")]})
    snapshot(root, "p-1", requests=3, seconds=30, tokens=300)
    snapshot(root, "p-2", requests=4, seconds=40, tokens=400)
    total = native_report.build(root)["phases"]["implement-abc/p"]
    assert (total["attempts"], total["requests"], total["seconds"], total["output_tokens"]) == (2, 7, 70, 700)


def test_untrusted_state_is_skipped_not_followed(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "completed", "integrated"),
                                      {"label": "../../etc/passwd", "state": "integrated", "outcome": "completed"},
                                      "not an attempt"]})
    outside = tmp_path / "outside.json"
    write(outside, {"v": 1, "run": "abc", "label": "p-1", "stage": "end",
                    "own": {"requests": 1, "seconds": 1, "output_tokens": 1}})
    (root / "supervision").mkdir()
    os.symlink(outside, root / "supervision" / "p-1.json")  # a link is never read
    (root / "supervision" / "x.json").write_text("{")
    report = native_report.build(root)
    assert [row["usage"] for row in report["attempts"]] == [None, None]
    snapshot(root, "p-2", requests=-1)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert native_report._supervision(fd, "p-2", "abc", None) is None
    finally:
        os.close(fd)


def test_a_symlinked_supervision_directory_is_not_followed(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "completed", "integrated")]})
    outside = tmp_path / "outside"
    snapshot(outside, "p-1", requests=7777)
    os.symlink(outside / "supervision", root / "supervision")
    assert native_report.build(root)["attempts"][0]["usage"] is None


@pytest.mark.parametrize("suffix", ["/", "//", "/."[:1] * 3])
def test_a_state_path_with_a_trailing_slash_never_follows_a_link(tmp_path, suffix):
    real = state_dir(tmp_path / "elsewhere", {"p": [attempt("p", 1, "completed", "integrated")]})
    link = tmp_path / "link"
    os.symlink(real, link)
    with pytest.raises(native_report.ReportError):
        native_report.build(str(link) + suffix)
    assert native_report.build(str(real) + suffix)["counts"]["delivered"] == 1  # a real directory still reads


def test_hostile_text_and_numbers_never_reach_the_output(tmp_path):
    evil = "\x1b]0;x\x07\nproposed limits: none\ud800"
    root = state_dir(tmp_path, {evil: [attempt("p", 1, "completed", "integrated")]}, "ver\x1bified")
    snapshot(root, "p-1", requests=10**400)
    ledger = json.loads((root / "ledger.json").read_text())
    ledger["phases"]["q"] = {"attempts": [attempt("q", 1, "completed", "integrated")]}
    write(root / "ledger.json", ledger)
    snapshot(root, "q-1", requests=1.7e308)
    report = native_report.build(root)
    text = native_report.render(report)
    text.encode("utf-8")
    assert "\x1b" not in text and text.count("proposed limits") == 1
    assert [row["usage"] for row in report["attempts"]] == [None, None]


def test_the_report_never_writes_under_state(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "completed", "integrated")]})
    snapshot(root, "p-1")
    before = sorted((str(p.relative_to(tmp_path)), p.read_bytes(), p.stat().st_mtime_ns)
                    for p in tmp_path.rglob("*") if p.is_file())
    for extra in ((), ("--json",)):
        done = subprocess.run([*tld_cmd("ops", "native-report"), "--state", str(root), *extra],
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    assert before == sorted((str(p.relative_to(tmp_path)), p.read_bytes(), p.stat().st_mtime_ns)
                            for p in tmp_path.rglob("*") if p.is_file())
    assert not [p for p in tmp_path.rglob("*") if p.name.endswith(".tmp")]


def test_json_output_and_a_missing_state(tmp_path):
    root = state_dir(tmp_path, {"p": [attempt("p", 1, "completed", "integrated")]})
    done = subprocess.run([*tld_cmd("ops", "native-report"), "--state", str(root), "--json"],
                          capture_output=True, text=True)
    assert json.loads(done.stdout)["counts"]["delivered"] == 1
    missing = subprocess.run([*tld_cmd("ops", "native-report"), "--state", str(tmp_path / "none")],
                             capture_output=True, text=True)
    assert missing.returncode == 1 and missing.stderr.startswith("native_report: ")


@pytest.mark.parametrize("count", [0, "unknown"])
def test_the_proposed_compaction_limit_is_never_below_one(tmp_path, count):
    """No compaction (0) or an unknown count never yields `inspect_compactions: 0`, which the config rejects."""
    root = state_dir(tmp_path, {"a": [attempt("a", 1, "completed", "integrated")]})
    snapshot(root, "a-1", compactions=count)
    limits = native_report.build(root)["proposal"]["limits"]
    if count == 0:
        assert limits["inspect_compactions"] == 1  # a floor of 1, never 0
    else:
        assert "inspect_compactions" not in limits  # an unknown count proposes nothing


def test_runs_beyond_the_cap_are_counted_as_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(native_report, "MAX_RUNS", 2)
    for name in ("implement-a", "implement-b", "implement-c", "implement-d"):
        write(tmp_path / name / "ledger.json", {"state": "verified", "phases": {
            "p": {"attempts": [attempt("p", 1, "completed", "integrated")]}}})
    report = native_report.build(tmp_path)
    assert [run["run"] for run in report["runs"]] == ["implement-a", "implement-b"]  # the first two, in name order
    assert report["unreadable_ledgers"] == 2


def test_attempts_beyond_the_cap_are_counted_as_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(native_report, "MAX_ATTEMPTS", 3)
    root = state_dir(tmp_path, {"p": [attempt("p", n, "completed", "integrated") for n in range(1, 8)]})
    report = native_report.build(root)
    assert len(report["attempts"]) == 3 and report["unreadable_ledgers"] == 4


def test_an_infrastructure_stop_has_its_own_class_and_proposes_nothing(tmp_path):
    def stopped(phase, number, outcome, cause, state="infrastructure"):
        return {**attempt(phase, number, outcome, state), "infrastructure": cause}

    root = state_dir(tmp_path, {
        "a": [stopped("a", 1, "completed", "runner")], "b": [stopped("b", 1, "failed", "timeout")],
        "c": [stopped("c", 1, "failed", "disk full", "failed")], "d": [attempt("d", 1, "completed", "running")],
        "e": [attempt("e", 1, "failed", "running")], "f": [attempt("f", 1, "completed", "integrated")]})
    snapshot(root, "f-1", requests=10, seconds=100, tokens=1000)
    snapshot(root, "a-1", requests=900, seconds=9000, tokens=90000)
    report = native_report.build(root)
    assert dict(classes(report)) == {"a-1": "infrastructure", "b-1": "infrastructure", "c-1": "failed",
                                     "d-1": "interrupted", "e-1": "failed", "f-1": "delivered"}
    assert {row["label"]: row["infrastructure"] for row in report["attempts"]} == {
        "a-1": "runner", "b-1": "timeout", "c-1": "", "d-1": "", "e-1": "", "f-1": ""}
    assert report["counts"]["infrastructure"] == 2 and report["counts"]["failed"] == 2
    assert report["proposal"]["sample"] == 1
    assert report["proposal"]["limits"] == {"phase_max_requests": 15, "phase_max_seconds": 150,
                                            "phase_max_output_tokens": 1500, "inspect_compactions": 1}
    text = native_report.render(report)
    assert "infrastructure 2" in text
    rows = {line.split()[0]: line.split() for line in text.splitlines() if line.startswith(("a ", "b "))}
    assert rows["a"][2:4] == ["infrastructure", "runner"] and rows["b"][2:4] == ["infrastructure", "timeout"]
