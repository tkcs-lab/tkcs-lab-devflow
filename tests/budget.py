"""The time budget of a test without the marker `slow` (imported by tests/conftest.py).

The end of every run lists the tests over REPORT_SECONDS that are not marked. With TLD_TEST_BUDGET=1 (CI) one over
FAIL_SECONDS also fails the run. A test's time is its setup, call and teardown together."""
from __future__ import annotations

import os

REPORT_SECONDS = 1.0
FAIL_SECONDS = 10.0
ENFORCE = os.environ.get("TLD_TEST_BUDGET") == "1"  # read before the fixtures remove the TLD_* variables

_spent: dict[str, float] = {}


def over(spent: dict[str, float], limit: float) -> list[tuple[str, float]]:
    """The tests over `limit`, the slowest first."""
    return sorted(((name, s) for name, s in spent.items() if s > limit), key=lambda row: (-row[1], row[0]))


def pytest_runtest_logreport(report):
    if "slow" not in report.keywords:
        _spent[report.nodeid] = _spent.get(report.nodeid, 0.0) + report.duration


def pytest_sessionfinish(session):
    if ENFORCE and not hasattr(session.config, "workerinput") and session.exitstatus == 0 and over(_spent, FAIL_SECONDS):
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    rows = over(_spent, REPORT_SECONDS)
    if rows:
        terminalreporter.section(f"{len(rows)} tests over {REPORT_SECONDS:g} s without the marker `slow`")
        for name, seconds in rows[:20]:
            terminalreporter.line(f"{seconds:6.1f} s  {name}")
        if ENFORCE and rows[0][1] > FAIL_SECONDS:
            terminalreporter.line(f"FAILED: over {FAIL_SECONDS:g} s. Make the test faster, or mark it `slow`.")
