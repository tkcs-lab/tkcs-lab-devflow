"""The parallel run (plan 155): the worker count of `-n auto`, the file-based check of the shared repositories and
the names of the generated tests."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import workers
from conftest import ROOT, _assert_unchanged, _shared_repo
from hooks_helpers import git


@pytest.mark.parametrize("affinity, cpu_max, override, expected", [
    (4, None, None, 4),
    (4, "max 100000\n", None, 4),
    (64, "max 100000", None, 8),
    (16, "400000 100000", None, 4),
    (16, "250000 100000", None, 2),
    (2, "800000 100000", None, 2),
    (16, "100000 100000", None, 0),
    (16, "50000 100000", None, 0),
    (1, None, None, 0),
    (4, "", None, 4),
    (4, "garbage", None, 4),
    (4, "100000 0", None, 4),
    (1, "100000 100000", "3", 3),
    (4, None, "0", 0),
    (4, None, "auto", 4),
    (4, None, "", 4),
])
def test_suite_speed_worker_count(affinity, cpu_max, override, expected):
    assert workers.worker_count(affinity, cpu_max, override) == expected


def _chmod(repo):
    (repo / "README.md").chmod(0o755)


def _same_size(repo):
    (repo / "README.md").write_text("DEMO\n")


def _head(repo):
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/other\n")


def _config(repo):
    with (repo / ".git" / "config").open("a") as f:
        f.write("[user]\n\tname = x\n")


def _tld_file(repo):
    (repo / ".git" / "tld").mkdir(exist_ok=True)
    (repo / ".git" / "tld" / "x.json").write_text("{}")


CHANGES = {
    "untracked_file": lambda r: (r / "new.txt").write_text("x\n"),
    "trusted_json_in_the_tree": lambda r: (r / "trusted.json").write_text("{}"),
    "same_size_content": _same_size,
    "deleted_tracked_file": lambda r: (r / "README.md").unlink(),
    "chmod": _chmod,
    "config": _config,
    "head": _head,
    "new_branch_ref": lambda r: (r / ".git" / "refs" / "heads" / "other").write_text(
        (r / ".git" / "refs" / "heads" / "main").read_text()),
    "tld_file": _tld_file,
    "index_only": lambda r: git(r, "rm", "--cached", "-q", "README.md"),
}


@pytest.mark.parametrize("change", list(CHANGES))
def test_suite_speed_shared_repo_check(tmp_path, change):
    shared = _shared_repo(tmp_path / "repo", "main")
    _assert_unchanged(shared, "feature_repo")
    CHANGES[change](shared["path"])
    with pytest.raises(AssertionError, match="a test changed the shared feature_repo: use fresh_repo"):
        _assert_unchanged(shared, "feature_repo")
    _assert_unchanged(shared, "feature_repo")


def test_suite_speed_shared_repo_message_of_main_repo(tmp_path):
    shared = _shared_repo(tmp_path / "repo", "main")
    (shared["path"] / "new.txt").write_text("x\n")
    with pytest.raises(AssertionError, match="a test changed the shared main_repo: use a function-scoped repo"):
        _assert_unchanged(shared, "main_repo")


def test_suite_speed_shared_repo_ignores_a_refresh(tmp_path):
    shared = _shared_repo(tmp_path / "repo", "main")
    readme = shared["path"] / "README.md"
    old = readme.stat().st_mtime_ns
    os.utime(readme, ns=(old - 10 * 10**9, old - 10 * 10**9))
    git(shared["path"], "status")
    os.utime(readme, ns=(old, old))
    assert (shared["path"] / ".git" / "index").read_bytes() != shared["index"]
    _assert_unchanged(shared, "feature_repo")
    (shared["path"] / ".git" / "tld").mkdir(exist_ok=True)
    (shared["path"] / ".git" / "tld" / "trusted.json").write_text("{}")
    _assert_unchanged(shared, "feature_repo")


def test_suite_speed_auto_uses_the_quota(pytestconfig, monkeypatch, tmp_path):
    assert workers.CPU_MAX == Path("/sys/fs/cgroup/cpu.max")
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(16)), raising=False)
    cpu_max = tmp_path / "cpu.max"
    monkeypatch.setattr(workers, "CPU_MAX", cpu_max)
    hook = pytestconfig.hook.pytest_xdist_auto_num_workers
    cpu_max.write_text("100000 100000\n")
    assert hook(config=pytestconfig) == 0
    cpu_max.write_text("400000 100000\n")
    assert hook(config=pytestconfig) == 4
    cpu_max.unlink()
    assert hook(config=pytestconfig) == 8


def test_suite_speed_same_names_in_every_process():
    def collect(seed):
        env = {**os.environ, "PYTHONHASHSEED": seed}
        out = subprocess.run([sys.executable, "-m", "pytest", "tests/core/test_guard_mutations.py",
                              "--collect-only", "-q", "-p", "no:cacheprovider"],
                             cwd=ROOT, env=env, capture_output=True, text=True, check=True).stdout
        return [line for line in out.splitlines() if "::" in line]

    first = collect("1")
    assert first
    assert first == collect("2")


def test_suite_speed_over_sorts_the_slowest_first():
    import budget
    spent = {"b": 2.0, "a": 2.0, "c": 5.0, "quick": 0.5, "edge": 1.0}
    assert budget.over(spent, 1.0) == [("c", 5.0), ("a", 2.0), ("b", 2.0)]
    assert budget.over(spent, 10.0) == []


_BUDGET_CONFTEST = """
import sys
sys.path.insert(0, {tests!r})
import budget
budget.REPORT_SECONDS = 0.2
budget.FAIL_SECONDS = 0.6
from budget import pytest_runtest_logreport, pytest_sessionfinish, pytest_terminal_summary  # noqa: F401
"""

_BUDGET_TESTS = """
import time

import pytest


@pytest.fixture
def naps():
    time.sleep(0.4)
    yield
    time.sleep(0.4)


def test_unmarked_nap(naps):
    pass


@pytest.mark.slow
def test_marked_nap(naps):
    pass


def test_quick():
    pass
"""


@pytest.mark.slow
@pytest.mark.parametrize("workers_flag", ["0", "2"])
def test_suite_speed_budget_fails_only_when_enforced(tmp_path, workers_flag):
    (tmp_path / "conftest.py").write_text(_BUDGET_CONFTEST.format(tests=str(ROOT / "tests")))
    (tmp_path / "test_naps.py").write_text(_BUDGET_TESTS)
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    slow: slow\n")

    def run(**extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_XDIST", "TLD_TEST_BUDGET"))}
        env.update(extra)
        return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", workers_flag,
                               "test_naps.py"], cwd=tmp_path, env=env, capture_output=True, text=True)

    loose = run()
    assert loose.returncode == 0, loose.stdout + loose.stderr
    assert "test_naps.py::test_unmarked_nap" in loose.stdout.split("without the marker")[-1]
    assert "test_marked_nap" not in loose.stdout.split("without the marker")[-1]
    assert "FAILED: over" not in loose.stdout
    strict = run(TLD_TEST_BUDGET="1")
    assert strict.returncode == 1, strict.stdout + strict.stderr
    assert "FAILED: over 0.6 s" in strict.stdout


def test_suite_speed_budget_is_registered():
    import budget
    import conftest
    for name in ("pytest_runtest_logreport", "pytest_sessionfinish", "pytest_terminal_summary"):
        assert getattr(conftest, name) is getattr(budget, name)
    assert budget.REPORT_SECONDS == 1.0
    assert budget.FAIL_SECONDS == 10.0
