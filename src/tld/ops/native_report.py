#!/usr/bin/env python3
"""Report the native attempts of an implementation run (plan 150, section 3.8).

Usage: native_report.py --state DIR [--json]

DIR is the ledger directory of one run (`implement-<id>`), or a directory that holds such directories. Read-only:
nothing is written under it. Every attempt is classed `delivered` (integrated, and the run state is `verified`,
`phase_verified`, `publishing` or `pr_open`), `integrated_undelivered`, `contained` (stopped by the controller),
`infrastructure` (a verification infrastructure stop ended it; the cause is `runner` or `timeout`), `interrupted`
(`abandoned`, `cancelled`, or a completed turn that was never judged) or `failed` (all else). A contained attempt stays
contained when a later attempt of the same phase was delivered. Usage per phase comes from `supervision/<label>.json`, and only from a
snapshot that is this attempt's final one: version 1, the run id of the ledger directory (`implement-<run>`), the
attempt's label and, when the ledger names one, its session, and stage `end`. Any other snapshot, missing or stale, is
`unknown` and never counts. Proposed limits are 1.5 times the maximum over delivered attempts with a known usage only
(what one turn used), with the sample size and a warning below 5.

Everything read below DIR is untrusted: entries must be regular, small and well typed; a link is never followed.
An unusable ledger or run, and any attempt or run beyond the caps, is counted as skipped. DIR itself is trusted.

Exit 0 ok; 1 DIR unusable (`native_report: <message>`).
"""
import argparse
import json
import math
import os
import re
import stat
import sys
from pathlib import Path

MAX_FILE = 16 * 1024 * 1024
MAX_SNAPSHOT = 256 * 1024
MAX_NUMBER = 10**12
MAX_RUNS = 50
MAX_ATTEMPTS = 5000
SNAPSHOT_VERSION = 1
TERMINAL_STAGE = "end"  # the snapshot written when the turn ended; `start` and `running` are not a turn's usage
DELIVERED_STATES = ("verified", "phase_verified", "publishing", "pr_open")
CONTAINED = ("no_progress", "limit_exceeded", "capability_violation", "rejected_capability", "rejected_scope",
             "rejected_invariants", "compaction_failed", "unsettled", "timed_out", "stalled", "output_limit")
INTERRUPTED = ("abandoned", "cancelled")
CLASSES = ("delivered", "integrated_undelivered", "contained", "interrupted", "infrastructure", "failed")
CAUSES = ("runner", "timeout")
USAGE_KEYS = ("requests", "seconds", "output_tokens")
LIMIT_NAMES = {"requests": "phase_max_requests", "seconds": "phase_max_seconds",
               "output_tokens": "phase_max_output_tokens"}
FACTOR = 1.5
MIN_SAMPLE = 5
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
WORD = re.compile(r"[a-z0-9_.-]{1,64}")


class ReportError(Exception):
    """The state directory cannot be reported (exit 1)."""


def _dir(name, dir_fd=None):
    """A directory descriptor; a symbolic link at any step is refused."""
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)


def _load(name, dir_fd, limit=MAX_FILE):
    """The JSON object in a regular file of bounded size inside an open directory, or `None`."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _number(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= MAX_NUMBER
    return value if ok else None


def _word(value):
    return value if isinstance(value, str) and WORD.fullmatch(value) else ""


def classify(attempt_state, outcome, run_state, infrastructure=""):
    """The class of one attempt."""
    if attempt_state == "integrated":
        return "delivered" if run_state in DELIVERED_STATES else "integrated_undelivered"
    if infrastructure:
        return "infrastructure"
    if attempt_state == "running" and outcome == "completed":  # never judged: another phase stopped the run
        return "interrupted"
    if outcome in CONTAINED:
        return "contained"
    if outcome in INTERRUPTED:
        return "interrupted"
    return "failed"


def _supervision(run_fd, label, run_id, session, cache=None):
    """`{requests, seconds, output_tokens, compactions}` of one turn from its snapshot, or `None` (unknown)."""
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        return None
    key = (label, session)
    if cache is not None and key in cache:
        return cache[key]
    found = _snapshot(run_fd, label, run_id, session)
    if cache is not None:
        cache[key] = found
    return found


def _snapshot(run_fd, label, run_id, session):
    try:
        directory = _dir("supervision", run_fd)
    except OSError:
        return None
    try:
        record = _load(f"{label}.json", directory, MAX_SNAPSHOT)
    finally:
        os.close(directory)
    if (record is None or record.get("label") != label or record.get("v") != SNAPSHOT_VERSION
            or not isinstance(record.get("v"), int) or isinstance(record.get("v"), bool)
            or run_id is None or record.get("run") != run_id or record.get("stage") != TERMINAL_STAGE
            or session is not None and record.get("session") != session):
        return None  # another run's, another attempt's or a turn that had not ended: unknown, never counted
    own = record.get("own")
    if not isinstance(own, dict):
        return None
    found = {key: _number(own.get(key)) for key in USAGE_KEYS}
    if any(value is None for value in found.values()):
        return None
    counters = record.get("counters")
    found["compactions"] = _number(counters.get("compactions")) if isinstance(counters, dict) else None
    return found


def _name(value):
    return value[:128] if isinstance(value, str) and LABEL.fullmatch(value[:128]) and len(value) <= 128 else "(invalid)"


def _run_id(name):
    """The run id of a ledger directory `implement-<run>`, or None: a snapshot then never counts."""
    return name[len("implement-"):] if isinstance(name, str) and name.startswith("implement-") and \
        len(name) > len("implement-") else None


def _ledger_rows(run_fd, ledger, run_id):
    state = ledger.get("state")
    run_state = _word(state)
    phases = ledger.get("phases")
    rows, cache, omitted = [], {}, 0
    for phase, row in (phases.items() if isinstance(phases, dict) else ()):
        attempts = row.get("attempts") if isinstance(row, dict) else None
        for attempt in (attempts if isinstance(attempts, list) else ()):
            if not isinstance(attempt, dict) or len(rows) >= MAX_ATTEMPTS:
                omitted += 1
                continue
            outcome = _word(attempt.get("outcome"))
            cause = _word(attempt.get("infrastructure"))
            cause = cause if cause in CAUSES else ""
            number = attempt.get("number")
            number = number if isinstance(number, int) and not isinstance(number, bool) and 0 <= number < 10**6 else 0
            label = attempt.get("label") if isinstance(attempt.get("label"), str) else ""
            session = attempt.get("session") if isinstance(attempt.get("session"), str) else None
            rows.append({"phase": _name(phase), "attempt": number, "label": label if LABEL.fullmatch(label) else "",
                         "outcome": outcome, "class": classify(attempt.get("state"), outcome, run_state, cause),
                         "infrastructure": cause,
                         "usage": _supervision(run_fd, label, run_id, session, cache)})
    return run_state, rows, omitted


def _ledgers(state):
    try:
        # a trailing separator makes the kernel follow a link at the last step: it is stripped (the root stays `/`)
        root = _dir(os.fspath(state).rstrip(os.sep) or os.sep)
    except OSError:
        raise ReportError("--state is not a readable directory") from None
    runs, skipped = [], 0
    try:
        if "ledger.json" in os.listdir(root):
            found = [(None, root)]
        else:
            found = []
            names = [n for n in sorted(os.listdir(root)) if n.startswith("implement-") and LABEL.fullmatch(n)]
            skipped += max(0, len(names) - MAX_RUNS)  # runs beyond the cap are counted, never silently dropped
            for name in names[:MAX_RUNS]:
                try:
                    found.append((name, _dir(name, root)))
                except OSError:
                    skipped += 1
        for name, run_fd in found:
            try:
                ledger = _load("ledger.json", run_fd)
                if ledger is None:
                    skipped += 1
                    continue
                run_name = name or _name(os.path.basename(os.path.abspath(str(state))))
                run_state, rows, omitted = _ledger_rows(run_fd, ledger, _run_id(run_name))
                skipped += omitted
                runs.append({"run": run_name, "state": run_state, "attempts": rows})
            finally:
                if run_fd != root:
                    os.close(run_fd)
    finally:
        os.close(root)
    if not runs:
        raise ReportError("no readable ledger.json under --state")
    return runs, skipped


def _propose(delivered):
    sample = len(delivered)
    limits = {}
    for key in USAGE_KEYS:
        values = [row["usage"][key] for row in delivered if row["usage"]]
        if values:
            limits[LIMIT_NAMES[key]] = math.ceil(max(values) * FACTOR)
    compactions = [row["usage"]["compactions"] for row in delivered
                   if row["usage"] and row["usage"]["compactions"] is not None]
    if compactions:
        limits["inspect_compactions"] = max(1, math.ceil(max(compactions) * FACTOR))
    warning = f"only {sample} delivered attempts: fewer than {MIN_SAMPLE}, treat these limits as provisional" \
        if sample < MIN_SAMPLE else ""
    return {"factor": FACTOR, "sample": sample, "limits": limits, "warning": warning}


def build(state):
    runs, skipped = _ledgers(state)
    attempts = [{**row, "run": run["run"]} for run in runs for row in run["attempts"]]
    counts = {name: sum(1 for row in attempts if row["class"] == name) for name in CLASSES}
    phases = {}
    for row in attempts:
        total = phases.setdefault(f"{row['run']}/{row['phase']}",
                                  {"attempts": 0, "known": 0, **dict.fromkeys(USAGE_KEYS, 0)})
        total["attempts"] += 1
        if row["usage"]:
            total["known"] += 1
            for key in USAGE_KEYS:
                total[key] = round(total[key] + row["usage"][key], 3)
    delivered = [row for row in attempts if row["class"] == "delivered"]
    return {"runs": [{"run": run["run"], "state": run["state"]} for run in runs], "unreadable_ledgers": skipped,
            "counts": counts, "attempts": attempts, "phases": phases, "proposal": _propose(delivered)}


def render(report):
    runs = ", ".join("{} ({})".format(r["run"], r["state"] or "unknown") for r in report["runs"])
    lines = [f"runs: {runs}"]
    if report["unreadable_ledgers"]:
        lines.append(f"unreadable or omitted entries (ledgers, runs, attempts) skipped: {report['unreadable_ledgers']}")
    lines.append("attempts: " + ", ".join(f"{name} {report['counts'][name]}" for name in CLASSES))
    lines.append("")
    lines.append(f"{'phase':<28} {'attempt':>7}  {'class':<22} {'outcome':<20} {'requests':>8} {'seconds':>8} {'tokens':>8}")
    for row in report["attempts"]:
        usage = row["usage"] or {}
        cells = [str(usage[key]) if usage else "-" for key in USAGE_KEYS]
        shown = row["infrastructure"] or row["outcome"] or "-"
        lines.append(f"{row['phase']:<28} {row['attempt']:>7}  {row['class']:<22} {shown:<20} "
                     f"{cells[0]:>8} {cells[1]:>8} {cells[2]:>8}")
    lines.append("")
    lines.append("usage per phase (every attempt, own usage):")
    for name, total in report["phases"].items():
        lines.append(f"  {name}: {total['attempts']} attempts, {total['requests']} requests, {total['seconds']} s, "
                     f"{total['output_tokens']} output tokens" + ("" if total["known"] == total["attempts"]
                                                                  else f" ({total['attempts'] - total['known']} unknown)"))
    proposal = report["proposal"]
    lines.append("")
    lines.append(f"proposed limits: {FACTOR} times the maximum of {proposal['sample']} delivered attempts")
    for key, value in proposal["limits"].items():
        lines.append(f"  {key}: {value}")
    if not proposal["limits"]:
        lines.append("  none: no delivered attempt has a usage snapshot")
    if proposal["warning"]:
        lines.append(f"warning: {proposal['warning']}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="native_report.py", description="Report the native attempts of a run.")
    parser.add_argument("--state", required=True, help="the ledger directory of a run, or its parent")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        report = build(args.state)
    except (ReportError, OSError) as error:
        print(f"native_report: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True) if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
