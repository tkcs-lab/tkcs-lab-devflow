"""`tld ops native-report` on the state of one run of the real fake path (plan 150, section 3.8)."""
import hashlib
import json

import pytest

from test_native_reliability import joined, script  # noqa: F401
from test_native_entry import SESSION, VERSION  # noqa: F401
from test_implement import execution  # noqa: F401
from test_plan import repo  # noqa: F401
from test_worker import runner_fixture  # noqa: F401

from tld.ops import native_report

pytestmark = pytest.mark.slow


def tree(root):
    return {str(p.relative_to(root)): (p.stat().st_mode, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_one_run_is_reported_and_the_state_is_unchanged(joined):
    script(joined, "example-1", fail=True)  # a failed turn that settled, then a delivered retry
    ledger = joined.declined()
    assert ledger["state"] == "verified"
    before = tree(joined.dir)
    report = native_report.build(joined.dir)
    text = native_report.render(report)
    assert tree(joined.dir) == before
    by_label = {row["label"]: row for row in report["attempts"]}
    assert by_label["example-1"]["class"] == "failed" and by_label["example-2"]["class"] == "delivered"
    assert {row["class"] for label, row in by_label.items() if label != "example-1"} == {"delivered"}
    assert report["counts"]["failed"] == 1 and report["counts"]["delivered"] == len(by_label) - 1
    assert all(row["usage"] is not None for row in report["attempts"])  # every turn left a snapshot
    assert report["proposal"]["sample"] == report["counts"]["delivered"] < 5
    assert "warning:" in text and "failed 1" in text and "delivered 3" in text
